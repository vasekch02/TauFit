"""Vlastní okno aplikace TauFit (pywebview).

Rozhraní zůstává stejné (HTML ze místního serveru), ale zobrazuje se ve
skutečném okně programu: ve Windows přes WebView2 (součást systému), na Linuxu
přes přibalené Qt WebEngine, na macOS přes WebKit. Žádný prohlížeč se neotevírá.

Když vlastní okno spustit nejde (chybí knihovna, starý systém), TauFit
pokračuje náhradou: okno aplikace v Edge/Chrome, případně karta prohlížeče.
"""
from __future__ import annotations

import base64
import os
from pathlib import Path
import subprocess
import sys
import threading
import webbrowser

TITLE = "TauFit"
# Značka v User-Agent: server podle ní povolí okně komunikaci se stránkou (eval).
USER_AGENT_MARK = "TauFitWindow/1"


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


_QT_PROBE = (
    "import sys\n"
    "from PyQt6.QtWidgets import QApplication\n"
    "from PyQt6 import QtWebEngineWidgets\n"
    "app = QApplication(sys.argv)\n"
    "print('taufit-okno-ok')\n"
)


def available():
    """Lze otevřít vlastní okno? Qt se zkouší v samostatném procesu: chybějící
    systémová knihovna by jinak shodila celý program bez možnosti zachytit chybu."""
    if os.environ.get("TAUFIT_WINDOW", "").lower() in {"browser", "app", "none"}:
        return False
    try:
        import webview  # noqa: F401
    except Exception:
        return False
    if backend() != "qt":
        return True
    prepare_environment()
    try:
        probe = subprocess.run([sys.executable, "-c", _QT_PROBE], capture_output=True, text=True,
                               timeout=60, env=os.environ)
    except (OSError, subprocess.SubprocessError):
        return False
    return probe.returncode == 0 and "taufit-okno-ok" in probe.stdout


def _user_agent():
    """Výchozí User-Agent daného enginu + naše značka."""
    base = {"edgechromium": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0 Safari/537.36 Edg/130.0",
            "qt": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) QtWebEngine Chrome/130.0 Safari/537.36",
            "cocoa": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko)"}[backend()]
    return f"{base} {USER_AGENT_MARK}"


CURRENT = {"window": None, "state": "none"}   # none | loading | loaded | failed

STATUS_FILE = "okno_stav.json"


def fingerprint():
    """Identita verze okna: při aktualizaci TauFitu nebo pywebview se vlastní okno zkusí znovu."""
    import hashlib
    import platform
    try:
        import webview
        lib = getattr(webview, "__version__", "") or ""
    except Exception:
        lib = "missing"
    own = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()[:12]
    return f"{own}|{lib}|{platform.system()} {platform.release()}"


def remember(state, status, detail=""):
    import json
    try:
        (Path(state) / STATUS_FILE).write_text(json.dumps(
            {"fingerprint": fingerprint(), "status": status, "detail": str(detail)[:500]},
            ensure_ascii=False), encoding="utf-8")
    except OSError:
        pass


def native_allowed(state):
    """Vlastní okno jen tam, kde na tomto počítači s touto verzí nezklamalo.

    status "trying" bez pozdějšího "ok" znamená, že předchozí pokus spadl nebo zamrzl
    (proces zabitý) – pak rovnou náhradní okno, bez opakovaného čekání.
    TAUFIT_WINDOW=native vynutí nový pokus.
    """
    import json
    if os.environ.get("TAUFIT_WINDOW", "").lower() == "native":
        return True
    try:
        saved = json.loads((Path(state) / STATUS_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return True
    if saved.get("fingerprint") != fingerprint():
        return True
    return saved.get("status") == "ok"


def focus():
    """Přenese otevřené okno TauFitu do popředí (při opakovaném spuštění z ikony)."""
    window = CURRENT["window"]
    if window is None or CURRENT["state"] != "loaded":
        return False           # okno se nenačetlo: volající otevře náhradní okno
    import time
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
    return True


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


def load_timeout():
    try:
        return float(os.environ.get("TAUFIT_WINDOW_TIMEOUT", "25"))
    except ValueError:
        return 25.


def run(address, stopped, busy, storage, on_timeout=None, state_dir=None):
    """Otevře okno a blokuje, dokud není zavřené.

    stopped: threading.Event, nastaví se po zastavení serveru (tlačítko Ukončit).
    busy(): True, pokud běží výpočet – zavření okna se pak potvrzuje.
    Vrací False, pokud okno vůbec nešlo otevřít (volající použije náhradu).
    """
    import webview
    prepare_environment()
    identify_window()
    api = Api()
    window = webview.create_window(TITLE, address, js_api=api, width=1440, height=920,
                                   min_size=(960, 620), text_select=True, background_color="#f0f4f3")
    api.window = window
    CURRENT.update(window=window, state="loading")
    if state_dir:
        remember(state_dir, "trying")

    def closing():
        try:
            if busy():
                return bool(window.create_confirmation_dialog(
                    "Ukončit TauFit?",
                    "Běží výpočet. Zavřením okna se korektně zastaví a rozpracovaný stav zůstane uložený, "
                    "takže ho později můžeš dokončit. Opravdu ukončit?"))
        except Exception as exc:   # dialog nesmí zablokovat zavření okna
            print(f"Potvrzení zavření selhalo: {exc}", flush=True)
        return True

    window.events.closing += closing

    def follow_server():
        stopped.wait()
        try:
            window.destroy()
        except Exception:
            pass

    threading.Thread(target=follow_server, daemon=True).start()

    def watchdog():
        """Když se okno do časového limitu nenačte (zaseklé WebView2/Qt), přejdeme na náhradu."""
        import time
        deadline = time.monotonic() + load_timeout()
        while time.monotonic() < deadline:
            if window.events.loaded.is_set():
                CURRENT["state"] = "loaded"
                print("Vlastní okno je načtené.", flush=True)
                if state_dir:
                    remember(state_dir, "ok")
                return
            if stopped.is_set():
                return
            time.sleep(.25)
        print(f"Vlastní okno se do {load_timeout():g} s nenačetlo; přecházím na náhradní okno. "
              "Příště se rovnou použije náhradní okno.", flush=True)
        CURRENT.update(window=None, state="failed")
        if state_dir:
            remember(state_dir, "failed", "timeout")
        if on_timeout:
            on_timeout()

    threading.Thread(target=watchdog, daemon=True).start()
    storage = Path(storage)
    storage.mkdir(parents=True, exist_ok=True)
    icon = Path(__file__).resolve().parent.parent / "web" / "taufit.png"
    selftest = None
    if os.environ.get("TAUFIT_WINDOW_SELFTEST"):
        def selftest():
            """Kontrola zevnitř skutečného okna (testy na GitHubu i ručně)."""
            import json
            import time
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
    try:
        webview.start(selftest, gui=backend(), private_mode=False, storage_path=str(storage),
                      user_agent=_user_agent(),
                      icon=str(icon) if icon.is_file() else None)
    except Exception as exc:  # WebView2/Qt se nepodařilo spustit
        import traceback
        print(f"Vlastní okno nelze otevřít ({exc}); použiji náhradní způsob.", flush=True)
        traceback.print_exc()
        CURRENT.update(window=None, state="failed")
        if state_dir:
            remember(state_dir, "failed", exc)
        return False
    CURRENT.update(window=None, state="none")
    return True
