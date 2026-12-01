"""Přenositelné pomůcky pro Linux, macOS i Windows.

Původní skripty používaly fcntl.flock a skupiny procesů POSIX. Tento modul nabízí
stejné chování na všech systémech, aby šlo TauFit spustit i ve Windows.
"""
from __future__ import annotations

from contextlib import contextmanager
import os
from pathlib import Path
import string
import subprocess
import sys

WINDOWS = os.name == "nt"
STOP_ENV = "TAUFIT_STOP_FILE"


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
