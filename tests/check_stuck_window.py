"""The native window runs in its own process and is supervised.

Simulated window behaviour (TAUFIT_TEST_WINDOW, no graphics needed, works on Windows CI):
  hang  – the window freezes (what WebView2 did on Windows): after the timeout TauFit
          kills it, opens the fallback window and remembers the failure;
  crash – the window process dies at once: fallback without waiting;
  ok    – the window loads: second click only brings it forward, "Ukončit" ends everything.
"""
import json, os, re, subprocess, sys, tempfile, time
from pathlib import Path
from urllib.request import Request, urlopen

STUDIO = Path(__file__).resolve().parents[1]
FAKE_BROWSER = r'''
import json, os, sys, time
from urllib.request import urlopen
url = next(a.split("=", 1)[1] for a in sys.argv[1:] if a.startswith("--app="))
ok = b"TauFit" in urlopen(url, timeout=20).read()
with open(os.environ["FB_LOG"], "a") as f: f.write(json.dumps({"ok": ok}) + "\n")
time.sleep(float(os.environ["FB_LIFE"]))
'''


def setup(base):
    (base / "fb.py").write_text(FAKE_BROWSER, encoding="utf-8")
    if os.name == "nt":
        browser = base / "fb.cmd"; browser.write_text(f'@"{sys.executable}" "{base / "fb.py"}" %*\r\n')
    else:
        browser = base / "fb.sh"; browser.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{base / "fb.py"}" "$@"\n'); browser.chmod(0o755)
    return browser


def opened(log):
    return [json.loads(l) for l in log.read_text().splitlines()] if log.exists() else []


def run_case(base, mode, browser):
    state = base / f"state_{mode}"
    log = base / f"fb_{mode}.log"
    env = {**os.environ, "TAUFIT_TEST_WINDOW": mode, "TAUFIT_WINDOW_TIMEOUT": "4", "TAUFIT_APP_BROWSER": str(browser),
           "FB_LOG": str(log), "FB_LIFE": "8"}
    env.pop("TAUFIT_WINDOW", None)
    cmd = [sys.executable, "-X", "utf8", str(STUDIO / "taufit.py"), "--port", "0", "--state-dir", str(state)]
    started = time.monotonic()
    first = subprocess.Popen(cmd, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8")
    time.sleep(1.5)
    second = subprocess.run(cmd, env=env, capture_output=True, text=True, encoding="utf-8", timeout=90)
    if mode == "ok":
        info = json.loads((state / "server.json").read_text(encoding="utf-8"))
        token = re.search(rb'tess-session" content="([^"]+)', urlopen(info["address"], timeout=20).read())[1].decode()
        urlopen(Request(info["address"] + "api/quit", data=b'{"force": true}', method="POST",
                        headers={"X-Tess-Session": token, "Origin": info["address"].rstrip("/"),
                                 "Content-Type": "application/json"}), timeout=20).read()
    try:
        out = first.communicate(timeout=90)[0]
    except subprocess.TimeoutExpired:
        first.kill(); raise AssertionError(f"{mode}: TauFit did not end:\n" + first.communicate()[0])
    took = time.monotonic() - started
    status = json.loads((state / "okno_stav.json").read_text(encoding="utf-8"))["status"]
    return out, second.stdout, opened(log), status, took, cmd, env


def check_arguments():
    """The random focus key can start with "-" (about 1 launch in 64): it must still reach the window process."""
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "engines"))
    import okno
    for key in ("-abcDEF_123", "--x", "_y-", "plain"):
        args = okno.window_parser().parse_args(okno.window_args("http://127.0.0.1:1/", key, "/tmp/okno data"))
        assert (args.key, args.url, args.storage) == (key, "http://127.0.0.1:1/", "/tmp/okno data"), args


def main():
    check_arguments()
    with tempfile.TemporaryDirectory(prefix="taufit_window_") as name:
        base = Path(name).resolve(); browser = setup(base)

        out, second, windows, status, took, cmd, env = run_case(base, "hang", browser)
        assert "nenačetlo; ukončuji ho a přecházím na náhradní okno" in out, out
        assert windows and all(w["ok"] for w in windows), (windows, out)
        assert status == "failed", status
        assert "TauFit už běží" in second, second
        # remembered: next start goes straight to the fallback window
        started = time.monotonic()
        nxt = subprocess.run(cmd, env=env, capture_output=True, text=True, encoding="utf-8", timeout=90).stdout
        assert "Vlastní okno se nepoužije" in nxt and "ukončuji ho" not in nxt, nxt
        print(f"hang : fallback after timeout, failure remembered (next start {time.monotonic() - started:.0f} s incl. window life)")

        out, second, windows, status, took, *_ = run_case(base, "crash", browser)
        assert "skončil dřív" in out and windows and status == "failed", (out, windows, status)
        print("crash: fallback at once")

        out, second, windows, status, took, *_ = run_case(base, "ok", browser)
        assert "Vlastní okno je načtené" in out and status == "ok" and not windows, (out, windows, status)
        assert "v popředí" in second, second
        print("ok   : native window loaded, second click brought it forward, Ukončit ended it")
    print("Vlastní okno v samostatném procesu: zamrznutí, pád i normální běh ošetřeny.")


if __name__ == "__main__":
    main()
