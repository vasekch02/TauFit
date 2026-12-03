"""Stuck native window (WebView2/Qt never loads): TauFit must open the fallback window
after the timeout, a second launch must not just silently "focus" nothing, and closing
the fallback window must end the process."""
import json, os, subprocess, sys, tempfile, time
from pathlib import Path

STUDIO = Path(__file__).resolve().parents[1]
HARNESS = r'''
import sys, threading, types
sys.path.insert(0, {engines!r}); sys.path.insert(0, {studio!r})
class Ev:
    def __init__(self): self.loaded = threading.Event(); self.closing = self
    def __iadd__(self, f): return self
class Win:
    def __init__(self): self.events = Ev()
    def destroy(self): pass
fake = types.ModuleType("webview")
fake.create_window = lambda *a, **k: Win()
fake.start = lambda *a, **k: threading.Event().wait()      # never loads, never returns
sys.modules["webview"] = fake
import okno
okno.available = lambda: True
sys.argv = ["taufit.py"] + sys.argv[1:]
import taufit
taufit.cli()
'''
FAKE_BROWSER = r'''
import json, os, sys, time
from urllib.request import urlopen
url = next(a.split("=", 1)[1] for a in sys.argv[1:] if a.startswith("--app="))
ok = b"TauFit" in urlopen(url, timeout=20).read()
with open(os.environ["FB_LOG"], "a") as f: f.write(json.dumps({"ok": ok}) + "\n")
time.sleep(float(os.environ["FB_LIFE"]))
'''


def main():
    with tempfile.TemporaryDirectory(prefix="taufit_stuck_") as name:
        base = Path(name).resolve()
        (base / "h.py").write_text(HARNESS.format(engines=str(STUDIO / "engines"), studio=str(STUDIO)), encoding="utf-8")
        (base / "fb.py").write_text(FAKE_BROWSER, encoding="utf-8")
        if os.name == "nt":
            browser = base / "fb.cmd"; browser.write_text(f'@"{sys.executable}" "{base / "fb.py"}" %*\r\n')
        else:
            browser = base / "fb.sh"; browser.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{base / "fb.py"}" "$@"\n'); browser.chmod(0o755)
        log = base / "fb.log"
        env = {**os.environ, "TAUFIT_WINDOW_TIMEOUT": "3", "TAUFIT_APP_BROWSER": str(browser),
               "FB_LOG": str(log), "FB_LIFE": "10"}
        cmd = [sys.executable, "-X", "utf8", str(base / "h.py"), "--port", "0", "--state-dir", str(base / "state")]
        first = subprocess.Popen(cmd, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8")
        time.sleep(1)
        # second click while the first one is stuck: must not hang or silently do nothing
        second = subprocess.run(cmd, env=env, capture_output=True, text=True, encoding="utf-8", timeout=60)
        time.sleep(4)   # past the 3 s timeout: native window declared stuck
        third = subprocess.run(cmd, env={**env, "FB_LIFE": "1"}, capture_output=True, text=True, encoding="utf-8", timeout=60)
        try:
            first.wait(timeout=60)
        except subprocess.TimeoutExpired:
            first.kill(); raise AssertionError("TauFit did not exit after the fallback window closed:\n" + first.communicate()[0])
        out = first.communicate()[0]
        assert "přecházím na náhradní okno" in out, out
        opened = [json.loads(l) for l in log.read_text().splitlines()]
        assert opened and all(o["ok"] for o in opened), opened
        assert "otevírám jeho okno" in second.stdout, second.stdout
        # Next launch remembers the failure: no native attempt, no waiting.
        started = time.monotonic()
        nxt = subprocess.Popen(cmd, env={**env, "FB_LIFE": "6"}, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                               text=True, encoding="utf-8")
        out2 = nxt.communicate(timeout=60)[0]
        assert "Vlastní okno se nepoužije" in out2 and "přecházím" not in out2, out2
        assert time.monotonic() - started < 20, "remembered failure should open the fallback window immediately"
        assert len(opened) >= 2, ("click after timeout must open the fallback window", third.stdout)
        assert not (base / "state" / "server.json").exists()
        print(f"Zaseknuté okno: náhradní okno otevřeno ({len(opened)}×); další spuštění rovnou náhradní okno"
              f" za {time.monotonic() - started:.0f} s.")


if __name__ == "__main__":
    main()
