"""Spouští výpočetní skript tak, jako by byl volán přímo z příkazové řádky.

Použití: python run_engine.py skript.py [argumenty...]

Navíc zajišťuje korektní zastavení ve Windows: TauFit tam nemůže poslat
Ctrl+C skupině procesů, proto vytvoří soubor, jehož cestu předá v proměnné
TAUFIT_STOP_FILE. Jakmile soubor vznikne, hlavní vlákno dostane
KeyboardInterrupt stejně jako po Ctrl+C a skript uloží rozpracovaný stav.
"""
from pathlib import Path
import os
import runpy
import sys
import threading
import time
import _thread

HERE = Path(__file__).resolve().parent


def watch(stop_file):
    while True:
        time.sleep(.4)
        if stop_file.exists():
            print("Studio požádalo o zastavení; ukládám rozpracovaný stav…", flush=True)
            _thread.interrupt_main()
            return


def patient_replace():
    """Windows: přejmenování selže, když soubor právě čte jiný proces (např. Studio
    čte PRUBEH.txt). Krátce to zkusíme znovu, místo aby výpočet spadl."""
    if os.name != "nt":
        return
    original = os.replace

    def replace(src, dst, *args, **kwargs):
        for attempt in range(40):
            try:
                return original(src, dst, *args, **kwargs)
            except PermissionError:
                if attempt == 39:
                    raise
                time.sleep(.05 * (1 + attempt // 10))
    os.replace = replace


def quiet_irrelevant_warnings():
    """Skryje opakovaná varování, která se výpočtů netýkají (výpis zůstane čitelný).

    - Lightkurve: chybí volitelný modul oktopus pro modelování PRF (nepoužíváme).
    - astroquery: stahování z cloudu AWS by potřebovalo boto3; data jdou přímo z MAST.
    Varování o kvalitě dat (quality mask) zůstávají, nesou užitečnou informaci.
    """
    import warnings
    warnings.filterwarnings("ignore", message=r".*tpfmodel submodule is not available.*")
    warnings.filterwarnings("ignore", message=r".*install the `boto3` and `botocore` packages.*")


def main():
    # Výpočty vždy v UTF-8 režimu (české texty v souborech i výpisech). Česká
    # Windows mají cp1250, GitHub Windows cp1252; bez -X utf8 by skript spadl
    # na prvním „č“ nebo zapsal soubory v jiném kódování než na Linuxu.
    if not sys.flags.utf8_mode:
        import subprocess
        cmd = [sys.executable, "-u", "-X", "utf8", str(Path(__file__).resolve()), *sys.argv[1:]]
        try:
            sys.exit(subprocess.call(cmd))
        except KeyboardInterrupt:
            sys.exit(130)
    if len(sys.argv) < 2:
        sys.exit("Použití: run_engine.py SKRIPT.py [argumenty]")
    script = (HERE / sys.argv[1]).resolve()
    if script.parent != HERE or script.suffix != ".py" or not script.is_file():
        sys.exit(f"Neznámý výpočetní skript: {sys.argv[1]}")
    patient_replace()
    quiet_irrelevant_warnings()
    if str(HERE) not in sys.path:
        sys.path.insert(0, str(HERE))
    stop = os.environ.get("TAUFIT_STOP_FILE")
    if stop:
        threading.Thread(target=watch, args=(Path(stop),), daemon=True).start()
    sys.argv = [str(script), *sys.argv[2:]]
    runpy.run_path(str(script), run_name="__main__")


if __name__ == "__main__":
    main()
