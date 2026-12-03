"""A stuck TauFit from an older version (holds the lock, never answers) must not block
new launches: the new launch ends it and starts normally. A healthy running TauFit
must never be killed; a second launch just opens its window."""
import json, os, subprocess, sys, tempfile, time
from pathlib import Path

STUDIO = Path(__file__).resolve().parents[1]
ZOMBIE = r'''
import json, os, sys, time
sys.path.insert(0, {engines!r})
import portable
state = sys.argv[1]
with portable.exclusive_lock(os.path.join(state, ".studio.lock")):
    with open(os.path.join(state, "server.json"), "w") as f:
        json.dump({{"address": "http://127.0.0.1:9/", "pid": os.getpid(), "native": True}}, f)
    open(os.path.join(state, "zombie_ready"), "w").close()
    time.sleep(600)
'''
FAKE_BROWSER = r'''
import json, os, sys, time
from urllib.request import urlopen
url = next(a.split("=", 1)[1] for a in sys.argv[1:] if a.startswith("--app="))
ok = b"TauFit" in urlopen(url, timeout=20).read()
with open(os.environ["FB_LOG"], "a") as f: f.write(json.dumps({"ok": ok, "url": url}) + "\n")
time.sleep(float(os.environ["FB_LIFE"]))
'''


def main():
    with tempfile.TemporaryDirectory(prefix="taufit_zombie_") as name:
        base = Path(name).resolve(); state = base / "state"; state.mkdir()
        zdir = base / "old"; zdir.mkdir()
        (zdir / "taufit.py").write_text(ZOMBIE.format(engines=str(STUDIO / "engines")), encoding="utf-8")
        (base / "fb.py").write_text(FAKE_BROWSER, encoding="utf-8")
        if os.name == "nt":
            browser = base / "fb.cmd"; browser.write_text(f'@"{sys.executable}" "{base / "fb.py"}" %*\r\n')
        else:
            browser = base / "fb.sh"; browser.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{base / "fb.py"}" "$@"\n'); browser.chmod(0o755)
        log = base / "fb.log"
        env = {**os.environ, "TAUFIT_WINDOW": "app", "TAUFIT_APP_BROWSER": str(browser), "FB_LOG": str(log),
               "FB_LIFE": "12", "TAUFIT_STUCK_AFTER": "0"}
        zombie = subprocess.Popen([sys.executable, str(zdir / "taufit.py"), str(state)])
        for _ in range(50):
            if (state / "zombie_ready").exists(): break
            time.sleep(.2)
        cmd = [sys.executable, "-X", "utf8", str(STUDIO / "taufit.py"), "--port", "0", "--state-dir", str(state)]
        new = subprocess.Popen(cmd, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8")
        try:
            zombie.wait(timeout=60)
        except subprocess.TimeoutExpired:
            zombie.kill(); new.kill(); raise AssertionError("stuck old instance was not ended:\n" + new.communicate()[0])
        for _ in range(100):
            if log.exists() and log.read_text().strip(): break
            time.sleep(.2)
        assert log.exists(), "new TauFit did not open its window"
        # Healthy instance + second click: must NOT be killed; opens a window to the same address.
        second = subprocess.run(cmd, env=env, capture_output=True, text=True, encoding="utf-8", timeout=90)
        assert new.poll() is None, "healthy instance was killed by a second launch"
        assert "otevírám jeho okno" in second.stdout, second.stdout
        for _ in range(100):
            windows = [json.loads(l) for l in log.read_text().splitlines()]
            if len(windows) >= 2: break
            time.sleep(.2)
        assert len(windows) >= 2 and len({w["url"] for w in windows}) == 1 and all(w["ok"] for w in windows), windows
        new.wait(timeout=60)
        out = new.communicate()[0]
        assert "neodpovídá nebo je ze starší verze" in out, out
    print("Zaseklý starý TauFit ukončen a nahrazen; zdravý běžící TauFit při dalším kliknutí zůstal a jen otevřel okno.")


if __name__ == "__main__":
    main()
