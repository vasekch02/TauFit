"""Spouští výpočetní skript tak, jako by byl volán přímo z příkazové řádky.

Použití: python run_engine.py skript.py [argumenty...]

Navíc zajišťuje korektní zastavení ve Windows: TESS Studio tam nemůže poslat
Ctrl+C skupině procesů, proto vytvoří soubor, jehož cestu předá v proměnné
TESS_STUDIO_STOP_FILE. Jakmile soubor vznikne, hlavní vlákno dostane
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


def main():
    if len(sys.argv) < 2:
        sys.exit("Použití: run_engine.py SKRIPT.py [argumenty]")
    script = (HERE / sys.argv[1]).resolve()
    if script.parent != HERE or script.suffix != ".py" or not script.is_file():
        sys.exit(f"Neznámý výpočetní skript: {sys.argv[1]}")
    if str(HERE) not in sys.path:
        sys.path.insert(0, str(HERE))
    stop = os.environ.get("TESS_STUDIO_STOP_FILE")
    if stop:
        threading.Thread(target=watch, args=(Path(stop),), daemon=True).start()
    sys.argv = [str(script), *sys.argv[2:]]
    runpy.run_path(str(script), run_name="__main__")


if __name__ == "__main__":
    main()
