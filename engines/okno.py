"""Vlastní okno aplikace TauFit (pywebview), běžící v SAMOSTATNÉM procesu.

Rozhraní zůstává stejné (HTML z místního serveru), ale zobrazuje se ve
skutečném okně programu: ve Windows přes WebView2 (součást systému), na Linuxu
přes přibalené Qt WebEngine, na macOS přes WebKit. Žádný prohlížeč se neotevírá.

Proč samostatný proces: ve Windows dokáže knihovna okna (WebView2 přes .NET)
zablokovat celý proces včetně všech vláken. Kdyby okno běželo v hlavním
procesu, nepomohla by žádná pojistka. Takto hlavní program okno spustí a hlídá;
když se do časového limitu nenačte nebo spadne, ukončí ho, zapamatuje si to a
otevře náhradní okno (Edge/Chrome v režimu aplikace, případně kartu prohlížeče).

Spuštění okna (dělá to TauFit sám):
    python okno.py --url=http://127.0.0.1:PORT/ --key=KLÍČ --storage=SLOŽKA
Okno se se serverem domlouvá přes /api/window (do popředí, ukončit, běží výpočet?).
"""
from __future__ import annotations

import argparse
import base64
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import time
import webbrowser

TITLE = "TauFit"
# Značka v User-Agent: server podle ní povolí okně komunikaci se stránkou (eval).
USER_AGENT_MARK = "TauFitWindow/1"
STATUS_FILE = "okno_stav.json"
HERE = Path(__file__).resolve().parent


def backend():
    if os.name == "nt":
        return "edgechromium"
    if sys.platform == "darwin":
        return "cocoa"
    return "qt"


def prepare_environment():
    if not sys.platform.startswith("linux"):
        return
    # Chromium v Qt WebEngine pod rootem (kontejnery, CI) vyžaduje --no-sandbox.
    if hasattr(os, "geteuid") and os.geteuid() == 0:
        flags = os.environ.get("QTWEBENGINE_CHROMIUM_FLAGS", "")
        if "--no-sandbox" not in flags:
            os.environ["QTWEBENGINE_CHROMIUM_FLAGS"] = (flags + " --no-sandbox").strip()
    os.environ.setdefault("QT_LOGGING_RULES", "qt.qpa.*=false;js=false")


def identify_window():
    """Linux: okno se představí jako „taufit“ (X11 WM_CLASS, Wayland app_id).
    Dock pak okno spojí se zástupcem taufit.desktop a ukáže ikonu TauFitu."""
    if not sys.platform.startswith("linux"):
        return
    try:
        from PyQt6.QtCore import QCoreApplication
        from PyQt6.QtGui import QGuiApplication
        QCoreApplication.setApplicationName("taufit")
        QGuiApplication.setDesktopFileName("taufit")
    except Exception:
        pass


def _user_agent():
    """Výchozí User-Agent daného enginu + naše značka."""
    base = {"edgechromium": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0 Safari/537.36 Edg/130.0",
            "qt": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) QtWebEngine Chrome/130.0 Safari/537.36",
            "cocoa": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko)"}[backend()]
    return f"{base} {USER_AGENT_MARK}"


# ---------------------------------------------------------------- hlavní proces

def test_mode():
    """Jen pro testy: TAUFIT_TEST_WINDOW=hang|crash|ok simuluje chování okna bez grafiky."""
    return os.environ.get("TAUFIT_TEST_WINDOW", "").lower()


def available():
    """Lze vůbec zkusit vlastní okno? (Zda opravdu funguje, ukáže až spuštění.)"""
    if test_mode():
        return True
    if os.environ.get("TAUFIT_WINDOW", "").lower() in {"browser", "app", "none"}:
        return False
    try:
        import importlib.util
        return importlib.util.find_spec("webview") is not None
    except Exception:
        return False


def fingerprint():
    """Identita verze okna: při aktualizaci TauFitu nebo pywebview se vlastní okno zkusí znovu."""
    import hashlib
    import platform
    try:
        from importlib.metadata import version
        lib = version("pywebview")
    except Exception:
        lib = "?"
    own = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()[:12]
    return f"{own}|{lib}|{platform.system()} {platform.release()}|{test_mode()}"


def remember(state, status, detail=""):
    try:
        (Path(state) / STATUS_FILE).write_text(json.dumps(
            {"fingerprint": fingerprint(), "status": status, "detail": str(detail)[:500]},
            ensure_ascii=False), encoding="utf-8")
    except OSError:
        pass


def native_allowed(state):
    """Vlastní okno jen tam, kde na tomto počítači s touto verzí nezklamalo.

    "trying" bez pozdějšího "ok" znamená, že předchozí pokus spadl nebo zamrzl
    (proces zabitý) – pak rovnou náhradní okno, bez opakovaného čekání.
    TAUFIT_WINDOW=native vynutí nový pokus.
    """
    if os.environ.get("TAUFIT_WINDOW", "").lower() == "native":
        return True
    try:
        saved = json.loads((Path(state) / STATUS_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return True
    if saved.get("fingerprint") != fingerprint():
        return True
    return saved.get("status") == "ok"


def load_timeout():
    try:
        return float(os.environ.get("TAUFIT_WINDOW_TIMEOUT", "25"))
    except ValueError:
        return 25.


def window_args(address, key, storage):
    """Argumenty procesu okna. Vždy ve tvaru --volba=hodnota: náhodný klíč může začínat „-“
    (secrets.token_urlsafe) a jako samostatné slovo by ho argparse považoval za další volbu."""
    return [f"--url={address}", f"--key={key}", f"--storage={storage}"]


def window_parser():
    p = argparse.ArgumentParser(description="Okno TauFitu (spouští ho TauFit sám).")
    p.add_argument("--url", required=True)
    p.add_argument("--key", required=True)
    p.add_argument("--storage", required=True)
    return p


def spawn(address, key, storage):
    """Spustí proces okna. Jeho výstup jde do stejného záznamu jako výstup TauFitu."""
    storage = Path(storage)
    storage.mkdir(parents=True, exist_ok=True)
    cmd = [sys.executable, "-X", "utf8", str(Path(__file__).resolve()), *window_args(address, key, storage)]
    out = sys.stdout if hasattr(sys.stdout, "fileno") else None
    try:
        out.fileno()
    except Exception:
        out = subprocess.DEVNULL
    options = dict(stdin=subprocess.DEVNULL, stdout=out, stderr=out)
    if os.name == "nt":
        options["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    return subprocess.Popen(cmd, **options)


class Manager:
    """Hlídá proces okna. Stav: loading → loaded, nebo failed (pak náhradní okno)."""

    def __init__(self, server, address, state):
        self.server, self.address, self.state = server, address, Path(state)
        self.process = None
        self.status = "loading"
        self.commands = {"focus": False, "quit": False}
        self.lock = threading.Lock()

    def command(self, name):
        with self.lock:
            self.commands[name] = True

    def take(self):
        with self.lock:
            taken = dict(self.commands)
            self.commands["focus"] = False
            return taken

    def focus(self):
        if self.status != "loaded" or not self.process or self.process.poll() is not None:
            return False
        self.command("focus")
        return True

    def run(self, stopped):
        """Blokuje. Vrátí "closed" (uživatel zavřel okno), "stopped" (tlačítko Ukončit)
        nebo "failed" (okno se nenačetlo – volající otevře náhradní okno)."""
        from portable import kill_process_tree
        remember(self.state, "trying")
        try:
            self.process = spawn(self.address, self.server.focus_key, self.state / "okno-data")
        except OSError as exc:
            print(f"Vlastní okno nelze spustit: {exc}", flush=True)
            self.status = "failed"
            remember(self.state, "failed", exc)
            return "failed"
        deadline = time.monotonic() + load_timeout()
        while self.status == "loading":
            if self.server.ui_seen:
                self.status = "loaded"
                remember(self.state, "ok")
                print("Vlastní okno je načtené.", flush=True)
                break
            code = self.process.poll()
            if code is not None:
                print(f"Proces vlastního okna skončil dřív, než se rozhraní načetlo (kód {code}); "
                      "přecházím na náhradní okno. Příště se rovnou použije náhradní okno.", flush=True)
                self.status = "failed"
                remember(self.state, "failed", f"exit {code}")
                return "failed"
            if stopped.is_set():
                self._end(kill_process_tree)
                return "stopped"
            if time.monotonic() > deadline:
                print(f"Vlastní okno se do {load_timeout():g} s nenačetlo; ukončuji ho a přecházím na náhradní "
                      "okno. Příště se rovnou použije náhradní okno.", flush=True)
                self.status = "failed"
                remember(self.state, "failed", "timeout")
                self._end(kill_process_tree, grace=0)
                return "failed"
            time.sleep(.2)
        while True:
            if self.process.poll() is not None:
                return "stopped" if stopped.is_set() else "closed"
            if stopped.is_set():
                self._end(kill_process_tree)
                return "stopped"
            time.sleep(.2)

    def _end(self, kill, grace=5.):
        self.command("quit")
        try:
            self.process.wait(timeout=grace)
        except subprocess.TimeoutExpired:
            try:
                kill(self.process.pid)
            except Exception:
                self.process.kill()


# ---------------------------------------------------------------- proces okna

class Api:
    """Funkce, které stránka volá přes window.pywebview.api."""

    def __init__(self):
        self.window = None

    def save_file(self, name, data_base64):
        import webview
        name = Path(str(name)).name or "vysledek"
        chosen = self.window.create_file_dialog(webview.SAVE_DIALOG, save_filename=name)
        if not chosen:
            return ""
        path = Path(chosen[0] if isinstance(chosen, (list, tuple)) else chosen)
        path.write_bytes(base64.b64decode(data_base64))
        return str(path)

    def open_external(self, url):
        if isinstance(url, str) and url.startswith(("http://127.0.0.1:", "https://")):
            webbrowser.open(url)

    def quit(self):
        threading.Timer(.3, self.window.destroy).start()


def ask(url, key, op, timeout=3):
    from urllib.request import Request, urlopen
    request = Request(url + "api/window?op=" + op, headers={"X-TauFit-Focus": key})
    with urlopen(request, timeout=timeout) as response:
        return json.loads(response.read())


def bring_to_front(window):
    for action in ("restore", "show"):
        try:
            getattr(window, action)()
        except Exception:
            pass
    try:  # krátké „vždy navrchu“ spolehlivě přenese okno dopředu ve Windows i Linuxu
        window.on_top = True
        time.sleep(.3)
        window.on_top = False
    except Exception:
        pass


def window_main(argv=None):
    a = window_parser().parse_args(argv)
    import faulthandler
    try:
        faulthandler.enable()
        # Kdyby okno zamrzlo, zapíše se do záznamu, kde přesně.
        faulthandler.dump_traceback_later(max(load_timeout() - 3, 5), exit=False)
    except Exception:
        pass
    print(f"Okno: spouštím ({backend()}).", flush=True)
    mode = test_mode()
    if mode == "hang":
        threading.Event().wait()
    if mode == "crash":
        os._exit(3)
    if mode == "ok":                               # bez grafiky: načte stránku jako okno
        from urllib.request import Request, urlopen
        page = urlopen(a.url, timeout=20).read()
        import re
        token = re.search(rb'tess-session" content="([^"]+)', page)[1].decode()
        urlopen(Request(a.url + "api/projects", headers={"X-Tess-Session": token}), timeout=20).read()
        while not ask(a.url, a.key, "poll").get("quit"):
            time.sleep(.3)
        return 0
    import webview
    prepare_environment()
    identify_window()
    api = Api()
    window = webview.create_window(TITLE, a.url, js_api=api, width=1440, height=920,
                                   min_size=(960, 620), text_select=True, background_color="#f0f4f3")
    api.window = window

    def closing():
        try:
            if ask(a.url, a.key, "busy").get("busy"):
                return bool(window.create_confirmation_dialog(
                    "Ukončit TauFit?",
                    "Běží výpočet. Zavřením okna se korektně zastaví a rozpracovaný stav zůstane uložený, "
                    "takže ho později můžeš dokončit. Opravdu ukončit?"))
        except Exception:
            pass                       # dialog ani spojení nesmí zablokovat zavření okna
        return True

    window.events.closing += closing

    def loaded():
        try:
            faulthandler.cancel_dump_traceback_later()
        except Exception:
            pass

    window.events.loaded += loaded

    def follow_server():
        missed = 0
        while True:
            time.sleep(.4)
            try:
                orders = ask(a.url, a.key, "poll")
                missed = 0
            except Exception:
                missed += 1
                if missed > 12:            # server už neběží: okno nemá smysl
                    orders = {"quit": True}
                else:
                    continue
            if orders.get("quit"):
                try:
                    window.destroy()
                except Exception:
                    pass
                return
            if orders.get("focus"):
                bring_to_front(window)

    def selftest():
        follow = threading.Thread(target=follow_server, daemon=True)
        follow.start()
        if not os.environ.get("TAUFIT_WINDOW_SELFTEST"):
            return
        result = {}
        for _ in range(120):
            time.sleep(.5)
            try:
                result = json.loads(window.evaluate_js(
                    "JSON.stringify({title: document.title, ui: !!document.getElementById('project'),"
                    " api: !!(window.pywebview && window.pywebview.api && window.pywebview.api.save_file),"
                    " welcome: !!document.querySelector('dialog#welcome[open]')})") or "{}")
            except Exception as exc:
                result = {"error": str(exc)}
            if result.get("api") and result.get("ui"):
                break
        print("TAUFIT-SELFTEST " + json.dumps(result, ensure_ascii=False), flush=True)
        window.destroy()

    icon = HERE.parent / "web" / "taufit.png"
    webview.start(selftest, gui=backend(), private_mode=False, storage_path=a.storage,
                  user_agent=_user_agent(), icon=str(icon) if icon.is_file() else None)
    print("Okno: zavřeno.", flush=True)
    return 0


if __name__ == "__main__":
    if str(HERE) not in sys.path:
        sys.path.insert(0, str(HERE))
    sys.exit(window_main())
