"""App window: TauFit opens itself with --app=… and quits when that window closes.

A stand-in browser loads the page, stays open for a few seconds and exits, like a
user closing the window. Works on Linux and Windows (via a .cmd wrapper).
"""
import json, os, subprocess, sys, tempfile, time
from pathlib import Path

STUDIO = Path(__file__).resolve().parents[1]
FAKE = r'''
import json, os, sys, time
from urllib.request import urlopen
url = next(a.split("=", 1)[1] for a in sys.argv[1:] if a.startswith("--app="))
ok = b"TauFit" in urlopen(url, timeout=20).read()
json.dump({"args": sys.argv[1:], "page_ok": ok}, open(os.environ["FB_LOG"], "w"))
time.sleep(float(os.environ["FB_LIFE"]))
'''


def run(base, life, wait):
    fake = base / "fake_browser.py"
    fake.write_text(FAKE, encoding="utf-8")
    if os.name == "nt":
        browser = base / "browser.cmd"
        browser.write_text(f'@"{sys.executable}" "{fake}" %*\r\n', encoding="utf-8")
    else:
        browser = base / "browser.sh"
        browser.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{fake}" "$@"\n', encoding="utf-8")
        browser.chmod(0o755)
    log = base / f"log_{life}.json"
    # TAUFIT_WINDOW=app: test the browser-window fallback (the native window is tested by the build).
    env = {**os.environ, "TAUFIT_WINDOW": "app", "TAUFIT_APP_BROWSER": str(browser), "FB_LOG": str(log), "FB_LIFE": str(life)}
    proc = subprocess.Popen([sys.executable, "-X", "utf8", str(STUDIO / "taufit.py"), "--port", "0",
                             "--state-dir", str(base / f"state_{life}")], env=env,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8")
    try:
        proc.wait(timeout=wait)
        exited = True
    except subprocess.TimeoutExpired:
        exited = False
        proc.kill()
    out = proc.communicate()[0]
    info = json.loads(log.read_text(encoding="utf-8"))
    assert info["page_ok"], info
    assert any(a.startswith("--user-data-dir=") for a in info["args"]), info
    return exited, out


def main():
    with tempfile.TemporaryDirectory(prefix="taufit_okno_") as name:
        base = Path(name).resolve()
        exited, out = run(base, life=8, wait=40)
        assert exited and "Okno aplikace bylo zavřeno" in out, out
        exited, out = run(base, life=1, wait=12)       # browser handed off and exited at once
        assert not exited and "nelze sledovat" in out, out
    print("Okno aplikace: otevření, ukončení po zavření okna a bezpečné předání ověřeno.")


if __name__ == "__main__":
    main()
