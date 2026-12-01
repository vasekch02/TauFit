"""Automatic mode end to end through the TauFit server, no human step.

Synthetic delta Scuti binary (same star as check_kepler.py, Kepler long cadence),
served by a surrogate archive. The test starts the "auto" action via the API and
checks: automatic candidate list -> orbital fit recovers the known orbit.
"""
import csv, json, os, re, subprocess, sys, tempfile, time
from pathlib import Path
from urllib.request import Request, urlopen

HERE = Path(__file__).resolve().parent
STUDIO = HERE.parent
sys.path.insert(0, str(HERE))
import check_kepler as ck  # surrogate archive + synthetic star


def main():
    with tempfile.TemporaryDirectory(prefix="taufit_auto_") as name:
        base = Path(name).resolve()
        fake = base / "fake"
        (fake / "astroquery").mkdir(parents=True)
        (fake / "lightkurve.py").write_text(ck.SURROGATE_LK, encoding="utf-8")
        (fake / "astroquery" / "__init__.py").write_text("", encoding="utf-8")
        (fake / "astroquery" / "mast.py").write_text(ck.SURROGATE_ASTROQUERY, encoding="utf-8")
        (fake / "synthetic_star.py").write_text(ck.STAR.format(
            engines=str(STUDIO / "engines"), tic=ck.TIC, kic=ck.KIC, p=ck.P_ORB, x=ck.A1SINI_C, e=ck.ECC,
            w=ck.OMEGA, t0=ck.T0), encoding="utf-8")
        env = {**os.environ, "PYTHONPATH": str(fake) + os.pathsep + os.environ.get("PYTHONPATH", ""), "PYTHONUTF8": "1"}
        log = (base / "server.log").open("w+", encoding="utf-8")
        server = subprocess.Popen([sys.executable, "-X", "utf8", str(STUDIO / "taufit.py"), "--port", "0", "--no-open",
                                   "--state-dir", str(base / "state")], stdout=log, stderr=subprocess.STDOUT, env=env)
        try:
            for _ in range(100):
                m = re.search(r"TauFit: (http://127\.0\.0\.1:\d+)", (base / "server.log").read_text(encoding="utf-8", errors="replace"))
                if m: break
                time.sleep(.2)
            url = m[1]
            token = re.search(rb'tess-session" content="([^"]+)', urlopen(url + "/").read())[1].decode()
            h = {"X-Tess-Session": token, "Origin": url, "Content-Type": "application/json"}
            call = lambda path, data=None: json.loads(urlopen(Request(url + path, headers=h, method="POST" if data is not None else "GET",
                                                                      data=None if data is None else json.dumps(data).encode()), timeout=60).read())
            pid = call("/api/projects/quick", {"name": "Automatika", "folder": str(base / "disk" / "data")})["id"]
            call("/api/targets", {"id": pid, "mode": "single", "text": str(ck.TIC)})
            job = call("/api/start", {"id": pid, "kind": "auto", "options": {
                "download": {"mission": "kepler", "kepler_cadence": "lc", "cadence_mode": "all", "format": "compact"},
                "analysis": {"modes": ["pm"], "nfreq": "3", "workers": "2", "plot_level": "summary", "nyquist": "resolve"},
                "joint": True}})
            deadline = time.time() + 1800
            while time.time() < deadline:
                view = call(f"/api/job?job={job['id']}")
                if view["code"] is not None: break
                time.sleep(3)
            lines = "\n".join(view["log"][-40:])
            assert view["code"] in (0, 1), lines
            assert "[AUTO] Hotovo" in "\n".join(view["log"]), lines
            lists = list((base / "disk").rglob("kandidati_automaticky.csv"))
            assert lists, lines
            rows = list(csv.DictReader(lists[0].open(encoding="utf-8")))
            assert any(r["tic"] == f"TIC_{ck.TIC}" and r["cadence_s"] == "1765" for r in rows), rows
            results = sorted((base / "disk").rglob("fit_result.json"))
            assert results, lines
            par = json.loads(results[-1].read_text(encoding="utf-8"))["parameters"]
            got = {k: par[k]["value"] for k in ("P_orb_days", "a1_sini_c_s", "e")}
            print("Automatic mode fit:", {k: round(v, 3) for k, v in got.items()}, "| modes:", rows[0]["pm_support_modes"])
            assert abs(got["P_orb_days"] - ck.P_ORB) < .03 * ck.P_ORB and abs(got["a1_sini_c_s"] - ck.A1SINI_C) < .08 * ck.A1SINI_C, got
            assert list((base / "disk").rglob("prehled_orbit*.html")), "gallery missing"
            # Second run: must continue/reuse the finished analysis instead of failing.
            again = call("/api/start", {"id": pid, "kind": "auto", "options": {
                "download": {"mission": "kepler", "kepler_cadence": "lc"},
                "analysis": {"modes": ["pm"], "nfreq": "3", "workers": "2", "nyquist": "resolve"}, "joint": True}})
            assert "--resume" in again["command"], again["command"][:300]
            while time.time() < deadline:
                view = call(f"/api/job?job={again['id']}")
                if view["code"] is not None: break
                time.sleep(3)
            assert view["code"] in (0, 1) and "[AUTO] Hotovo" in "\n".join(view["log"]), "\n".join(view["log"][-30:])
            print("Second automatic run reused finished work.")
        finally:
            server.kill(); log.close()
    print("Automatický režim: stažení → analýza → automatické třídění → fit → galerie bez obsluhy ověřen.")


if __name__ == "__main__":
    main()
