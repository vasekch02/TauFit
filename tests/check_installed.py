"""Test of the INSTALLED app, started exactly like the Start-menu shortcut.

Usage (CI, after a silent install):  python tests/check_installed.py --app-dir C:\\TauFitTest

Checks, with an isolated settings folder:
  1. one click: the user interface loads in a window and talks to the program
     (native WebView2 window, or the Edge fallback window);
  2. more clicks: no second program, no blind "focus" of an invisible window;
  3. "Ukončit": the program ends and releases its lock;
  4. the next start after that works again.
Always prints taufit.log, so a failure shows its exact cause.
"""
import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time
from urllib.request import Request, urlopen

LOAD_TIMEOUT = 240


def launch(app, env):
    exe = app / "python" / ("pythonw.exe" if os.name == "nt" else "python3")
    if not exe.is_file():
        exe = Path(sys.executable)
    return subprocess.Popen([str(exe), "-X", "utf8", str(app / "taufit.py")], env=env, cwd=str(app),
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL)


def wait_log(log, pattern, timeout):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        text = log.read_text(encoding="utf-8", errors="replace") if log.exists() else ""
        if re.search(pattern, text):
            return text
        time.sleep(1)
    return None


def quit_app(state):
    info = json.loads((state / "server.json").read_text(encoding="utf-8"))
    url = info["address"]
    token = re.search(rb'tess-session" content="([^"]+)', urlopen(url, timeout=20).read())[1].decode()
    headers = {"X-Tess-Session": token, "Origin": url.rstrip("/"), "Content-Type": "application/json"}
    urlopen(Request(url + "api/quit", data=b'{"force": true}', headers=headers, method="POST"), timeout=20).read()


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--app-dir", type=Path, required=True)
    a = p.parse_args()
    app = a.app_dir.resolve()
    assert (app / "taufit.py").is_file(), f"No installed TauFit in {app}"
    home = Path(tempfile.mkdtemp(prefix="taufit_installed_"))
    env = {**os.environ, "APPDATA": str(home), "XDG_CONFIG_HOME": str(home), "TAUFIT_LOG": "1"}
    env.pop("PYTHONPATH", None)
    state = Path(subprocess.run([sys.executable, "-c", "import sys; sys.path.insert(0, sys.argv[1]); import portable; "
                                 "print(portable.config_dir())", str(app / "engines")], env=env,
                                capture_output=True, text=True).stdout.strip())
    log = state / "taufit.log"
    failures = []
    first = None
    try:
        started = time.monotonic()
        first = launch(app, env)
        text = wait_log(log, r"Rozhraní načteno", LOAD_TIMEOUT)
        if text is None:
            failures.append(f"UI did not load within {LOAD_TIMEOUT} s after the first click")
        else:
            took = time.monotonic() - started
            mode = "native window" if "Vlastní okno je načtené" in text else "fallback (Edge) window"
            print(f"[1] UI loaded after {took:.0f} s in the {mode}.")
            if mode != "native window":
                print("::warning::Native WebView2 window did not load on this machine; fallback window used.")
            # [2] three more clicks
            for _ in range(3):
                launch(app, env).wait(timeout=180)
            text = log.read_text(encoding="utf-8", errors="replace")
            replies = re.findall(r"TauFit už běží[^\n]*", text)
            print("[2] repeated clicks:", replies)
            if len(replies) < 3:
                failures.append("repeated clicks were not handled by the running TauFit")
            if "neodpovídá nebo je ze starší verze" in text:
                failures.append("a healthy instance was treated as stuck")
            # [3] quit
            quit_app(state)
            try:
                first.wait(timeout=60)
                print("[3] Ukončit: program ended.")
            except subprocess.TimeoutExpired:
                failures.append("program did not end after Ukončit")
            # [4] start again
            second = launch(app, env)
            again = wait_log(log, r"(?s)Ukončuji TauFit.*Rozhraní načteno", 180)
            if again is None:
                failures.append("second start after quitting did not load the UI")
            else:
                print("[4] next start loaded the UI again.")
                quit_app(state)
                try:
                    second.wait(timeout=60)
                except subprocess.TimeoutExpired:
                    failures.append("second instance did not end after Ukončit")
    finally:
        for proc in (first,):
            if proc and proc.poll() is None:
                proc.kill()
        if os.name == "nt":   # leftover Edge fallback windows of the isolated profile
            subprocess.run(["taskkill", "/F", "/T", "/IM", "pythonw.exe"], capture_output=True)
        print("\n----- taufit.log -----")
        print(log.read_text(encoding="utf-8", errors="replace") if log.exists() else "(no log written)")
        status = state / "okno_stav.json"
        if status.exists():
            print("okno_stav.json:", status.read_text(encoding="utf-8"))
    if failures:
        print("\nFAILED: " + "; ".join(failures))
        sys.exit(1)
    print("\nInstalled TauFit: start, repeated clicks, quit and restart verified.")


if __name__ == "__main__":
    main()
