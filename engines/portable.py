"""Přenositelné pomůcky pro Linux, macOS i Windows.

Původní skripty používaly fcntl.flock a skupiny procesů POSIX. Tento modul nabízí
stejné chování na všech systémech, aby šlo TauFit spustit i ve Windows.
"""
from __future__ import annotations

from contextlib import contextmanager
import json
import os
from pathlib import Path
import string
import subprocess
import sys

WINDOWS = os.name == "nt"
STOP_ENV = "TAUFIT_STOP_FILE"


POINTER = "odkaz.json"


def pointer_info(folder):
    """Knihovna hvězd: složka s odkaz.json zastupuje složku staršího projektu, která se jen čte.

    Vrací None (není odkaz), nebo dict s klíčem "target" (Path, nebo None, když zdroj není dostupný,
    např. nepřipojený disk). Odkaz je obyčejný soubor, takže funguje na každém disku (i exFAT) a ve Windows
    bez práv správce. Relativní cesta přežije jiné připojení disku (Ubuntu /media/… vs. Windows E:\\)."""
    path = Path(folder) / POINTER
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or not data.get("zdroj"):
        return None
    candidates = []
    if data.get("relativne"):
        candidates.append(Path(os.path.normpath(os.path.join(str(folder), data["relativne"]))))
    candidates.append(Path(data["zdroj"]))
    data["target"] = next((c for c in candidates if c.is_dir()), None)
    return data


def read_folder(folder):
    """Kde se mají číst soubory složky: u odkazu jeho zdroj (i nedostupný), jinak složka sama."""
    info = pointer_info(folder)
    if info is None:
        return Path(folder)
    return info["target"] or Path(info["zdroj"])


def make_pointer(target, folder):
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    target = Path(target).resolve()
    try:
        relative = os.path.relpath(target, folder.resolve())
    except ValueError:          # Windows: jiný disk
        relative = None
    data = dict(zdroj=str(target), relativne=relative, poznamka="Výsledky staršího projektu: TauFit je jen čte, nikdy do nich nezapisuje.")
    (folder / POINTER).write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


@contextmanager
def exclusive_lock(path):
    """Neblokující výhradní zámek souboru.

    Při obsazeném zámku vyhodí BlockingIOError, stejně jako fcntl.flock s LOCK_NB.
    Operační systém zámek uvolní i po pádu procesu.
    """
    path = Path(path)
    stream = path.open("a+b")
    try:
        if WINDOWS:
            import msvcrt
            stream.seek(0)
            try:
                msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError:
                raise BlockingIOError(f"Zámek je obsazený: {path}") from None
            try:
                yield stream
            finally:
                try:
                    stream.seek(0)
                    msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
                except OSError:
                    pass
        else:
            import fcntl
            fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
            try:
                yield stream
            finally:
                fcntl.flock(stream, fcntl.LOCK_UN)
    finally:
        stream.close()


def config_dir(app="taufit"):
    """Místo pro nastavení aplikace (ne pro data)."""
    if WINDOWS:
        base = os.environ.get("APPDATA") or str(Path.home() / "AppData" / "Roaming")
        return Path(base) / "TauFit"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "TauFit"
    return Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / app


def legacy_config_dirs():
    """Kde ukládala nastavení dřívější verze pod názvem TESS Studio."""
    if WINDOWS:
        base = os.environ.get("APPDATA") or str(Path.home() / "AppData" / "Roaming")
        return [Path(base) / "TESS Studio"]
    if sys.platform == "darwin":
        return [Path.home() / "Library" / "Application Support" / "TESS Studio"]
    return [Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "tess-studio"]


def migrate_config(target):
    """Jednorázově převezme projekty z dřívější verze (TESS Studio); originál nechá beze změny."""
    import shutil
    target = Path(target)
    if target.exists():
        return None
    for old in legacy_config_dirs():
        if (old / "projekty.json").is_file():
            shutil.copytree(old, target, ignore=shutil.ignore_patterns(".studio.lock", "server.json"))
            return old
    return None


def engine_python(executable=None):
    """Python pro výpočetní procesy. Ve Windows nikdy pythonw.exe (ztrácí výpisy)."""
    exe = Path(executable or sys.executable)
    if WINDOWS and exe.name.lower() == "pythonw.exe":
        console = exe.with_name("python.exe")
        if console.is_file():
            return str(console)
    return str(exe)


def popen_options():
    """Spustí úlohu ve vlastní skupině procesů a ve Windows bez okna konzole."""
    if WINDOWS:
        flags = subprocess.CREATE_NEW_PROCESS_GROUP | getattr(subprocess, "CREATE_NO_WINDOW", 0)
        return {"creationflags": flags}
    return {"start_new_session": True}


def interrupt(process, stop_file=None):
    """Požádá úlohu o korektní ukončení (jako Ctrl+C)."""
    if process.poll() is not None:
        return
    if WINDOWS:
        if stop_file:
            try:
                Path(stop_file).touch()
            except OSError:
                pass
        return
    import signal
    try:
        os.killpg(process.pid, signal.SIGINT)
    except ProcessLookupError:
        pass


def terminate(process, force=False):
    """Ukončí úlohu i s jejími podprocesy."""
    if process.poll() is not None:
        return
    if WINDOWS:
        try:
            subprocess.run(["taskkill", "/PID", str(process.pid), "/T", "/F"],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), timeout=20)
        except (OSError, subprocess.SubprocessError):
            process.kill()
        return
    import signal
    try:
        os.killpg(process.pid, signal.SIGKILL if force else signal.SIGTERM)
    except ProcessLookupError:
        pass


def drives():
    """Kořeny disků pro výběr složky: písmena ve Windows, připojené svazky jinde."""
    found = []
    if WINDOWS:
        for letter in string.ascii_uppercase:
            root = f"{letter}:\\"
            if os.path.exists(root):
                found.append(root)
        return found
    user = os.environ.get("USER") or Path.home().name
    candidates = [Path("/media") / user, Path("/run/media") / user, Path("/media"), Path("/mnt"), Path("/Volumes")]
    for base in candidates:
        try:
            if not base.is_dir():
                continue
            for child in sorted(base.iterdir()):
                if child.is_dir() and not child.name.startswith(".") and str(child) not in found and child != Path("/media") / user:
                    found.append(str(child))
        except OSError:
            continue
    return found


def storage_status(path):
    """Rozliší chybějící složku od nepřipojeného disku.

    ok: složka existuje; missing_folder: disk je dostupný, složka zatím ne;
    missing_drive: neexistuje ani kořen svazku (typicky odpojený externí disk).
    """
    path = Path(path)
    if path.is_dir():
        return "ok"
    if WINDOWS:
        return "missing_folder" if Path(path.anchor).exists() else "missing_drive"
    parts = path.parts
    # /media/<user>/<disk>, /run/media/<user>/<disk>, /mnt/<disk>, /Volumes/<disk>
    # (začátek cesty, počet částí cesty ke kořeni svazku)
    for prefix, depth in ((("/", "run", "media"), 5), (("/", "media"), 4), (("/", "mnt"), 3), (("/", "Volumes"), 3)):
        if tuple(parts[:len(prefix)]) == prefix and len(parts) >= depth:
            mount = Path(*parts[:depth])
            return "missing_folder" if mount.is_dir() else "missing_drive"
    return "missing_folder"


def app_browser():
    """Prohlížeč, který umí okno aplikace (--app): Edge, Chrome, Chromium, Brave.

    TAUFIT_APP_BROWSER může určit vlastní cestu; hodnota "none" vynutí běžnou kartu.
    """
    import shutil
    forced = os.environ.get("TAUFIT_APP_BROWSER", "").strip()
    if forced.lower() == "none":
        return None
    if forced:
        return forced if Path(forced).is_file() or shutil.which(forced) else None
    if WINDOWS:
        roots = [os.environ.get(k, "") for k in ("ProgramFiles(x86)", "ProgramFiles", "LOCALAPPDATA")]
        tails = [r"Microsoft\Edge\Application\msedge.exe", r"Google\Chrome\Application\chrome.exe",
                 r"BraveSoftware\Brave-Browser\Application\brave.exe"]
        for tail in tails:                        # Edge má přednost: je v každých Windows 10/11
            for root in roots:
                if root and Path(root, tail).is_file():
                    return str(Path(root, tail))
        return shutil.which("msedge") or shutil.which("chrome")
    if sys.platform == "darwin":
        for app in ("Google Chrome", "Microsoft Edge", "Chromium", "Brave Browser"):
            exe = Path("/Applications") / f"{app}.app" / "Contents" / "MacOS" / app
            if exe.is_file():
                return str(exe)
        return None
    for name in ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser",
                 "microsoft-edge", "microsoft-edge-stable", "brave-browser", "brave"):
        found = shutil.which(name)
        if found:
            return found
    return None


def app_profile_dir(browser, state):
    """Vlastní profil prohlížeče = samostatné okno, jehož zavření TauFit pozná.

    Chromium ze Snapu smí zapisovat jen do ~/snap/…; skrytou ~/.config mu nedáme.
    """
    resolved = str(Path(browser).resolve()) if Path(browser).exists() else str(browser)
    if "/snap/" in resolved or resolved.startswith("/snap"):
        return Path.home() / "snap" / "chromium" / "common" / "taufit-okno"
    return Path(state) / "okno"


def external_env():
    """Prostředí pro cizí programy (prohlížeč): bez našich přibalených knihoven."""
    env = os.environ.copy()
    bundled = env.get("TAUFIT_BUNDLED_LIBS")
    if bundled and env.get("LD_LIBRARY_PATH"):
        kept = [p for p in env["LD_LIBRARY_PATH"].split(os.pathsep) if p and p != bundled]
        if kept:
            env["LD_LIBRARY_PATH"] = os.pathsep.join(kept)
        else:
            env.pop("LD_LIBRARY_PATH")
    return env


def open_in_browser(address):
    """Běžná karta prohlížeče (poslední náhrada), bez přibalených knihoven v prostředí."""
    import webbrowser
    if not os.environ.get("TAUFIT_BUNDLED_LIBS") or WINDOWS:
        return webbrowser.open(address)
    opener = "open" if sys.platform == "darwin" else "xdg-open"
    try:
        subprocess.Popen([opener, address], env=external_env(), stdin=subprocess.DEVNULL,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
        return True
    except OSError:
        return webbrowser.open(address)


def open_app_window(address, state):
    """Otevře TauFit jako samostatné okno. Vrátí proces okna, nebo None (pak běžná karta)."""
    browser = app_browser()
    if not browser:
        return None
    profile = app_profile_dir(browser, state)
    try:
        profile.mkdir(parents=True, exist_ok=True)
        args = [browser, f"--app={address}", f"--user-data-dir={profile}", "--window-size=1440,920",
                "--no-first-run", "--no-default-browser-check", "--disable-sync", "--disable-features=Translate"]
        options = {"stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL,
                   "env": external_env()}
        if not WINDOWS:
            options["start_new_session"] = True
        return subprocess.Popen(args, **options)
    except OSError:
        return None


def open_folder(path):
    """Otevře složku ve správci souborů (Průzkumník, Soubory, Finder)."""
    path = Path(path)
    if WINDOWS:
        os.startfile(str(path))  # noqa: S606 – místní aplikace, cesta ověřená volajícím
        return
    opener = "open" if sys.platform == "darwin" else "xdg-open"
    subprocess.Popen([opener, str(path)], env=external_env(), stdin=subprocess.DEVNULL,
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)


def process_alive(pid):
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return False
    if pid <= 0:
        return False
    if WINDOWS:
        try:
            out = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"], capture_output=True,
                                 text=True, timeout=15, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout
        except (OSError, subprocess.SubprocessError):
            return False
        return f'"{pid}"' in out
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def is_taufit_process(pid):
    """Patří proces TauFitu (Python spouštějící taufit.py)? Jiné procesy nikdy neukončujeme."""
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return False
    if WINDOWS:
        try:
            out = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"], capture_output=True,
                                 text=True, timeout=15, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout
        except (OSError, subprocess.SubprocessError):
            return False
        return f'"{pid}"' in out and "python" in out.lower()
    try:
        cmdline = Path(f"/proc/{pid}/cmdline").read_bytes().replace(b"\0", b" ").decode(errors="replace")
    except OSError:
        return process_alive(pid)          # macOS bez /proc: pid pochází z našeho souboru se zámkem
    return "taufit.py" in cmdline or "studio.py" in cmdline


def kill_process_tree(pid):
    """Natvrdo ukončí zaseknutý TauFit i jeho podprocesy."""
    pid = int(pid)
    if WINDOWS:
        subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], stdout=subprocess.DEVNULL,
                       stderr=subprocess.DEVNULL, timeout=30, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        return
    import signal
    for sig in (signal.SIGTERM, signal.SIGKILL):
        try:
            os.kill(pid, sig)
        except ProcessLookupError:
            return
        for _ in range(20):
            if not process_alive(pid):
                return
            import time
            time.sleep(.25)


def allow_foreground():
    """Windows: proces spuštěný kliknutím smí předat právo „dát okno do popředí“ běžícímu TauFitu."""
    if WINDOWS:
        try:
            import ctypes
            ctypes.windll.user32.AllowSetForegroundWindow(-1)   # ASFW_ANY
        except Exception:
            pass


def focus_window_of_pid(pid):
    """Windows: obnoví a přenese do popředí viditelné okno daného procesu (náhradní okno Edge)."""
    if not WINDOWS or not pid:
        return False
    try:
        import ctypes
        from ctypes import wintypes
        user32 = ctypes.windll.user32
        found = []

        @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        def visit(hwnd, _):
            owner = wintypes.DWORD()
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(owner))
            if owner.value == int(pid) and user32.IsWindowVisible(hwnd) and user32.GetWindowTextLengthW(hwnd) > 0:
                found.append(hwnd)
            return True

        user32.EnumWindows(visit, 0)
        for hwnd in found[:1]:
            user32.ShowWindow(hwnd, 9)          # SW_RESTORE
            user32.SetForegroundWindow(hwnd)
            return True
    except Exception:
        return False
    return False
