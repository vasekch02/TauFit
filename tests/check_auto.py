"""Automatic mode end to end through the TauFit server, no human step.

Synthetic delta Scuti binary (same star as check_kepler.py, Kepler long cadence),
served by a surrogate archive. The test starts the "auto" action via the API and
checks: automatic candidate list -> orbital fit recovers the known orbit.
"""
import csv, json, os, re, subprocess, sys, tempfile, time
from pathlib import Path
from urllib.parse import quote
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
        outage = base / "mast_down"          # while this file exists, the fake archive fails like MAST does
        down = ('\nimport os as _os\n'
                'def _down():\n'
                '    if _os.path.exists(_os.environ.get("FAKE_MAST_DOWN", "")):\n'
                '        raise RuntimeError("Request failed.  If this problem persists, please notify archive[at]stsci.edu.")\n')
        (fake / "lightkurve.py").write_text(ck.SURROGATE_LK + down +
            "_search = search_lightcurve\ndef search_lightcurve(*a, **k):\n    _down()\n    return _search(*a, **k)\n", encoding="utf-8")
        (fake / "astroquery" / "__init__.py").write_text("", encoding="utf-8")
        (fake / "astroquery" / "mast.py").write_text(ck.SURROGATE_ASTROQUERY + down +
            "_query = Catalogs.query_criteria\nCatalogs.query_criteria = staticmethod(lambda *a, **k: (_down(), _query(*a, **k))[1])\n",
            encoding="utf-8")
        (fake / "synthetic_star.py").write_text(ck.STAR.format(
            engines=str(STUDIO / "engines"), tic=ck.TIC, kic=ck.KIC, p=ck.P_ORB, x=ck.A1SINI_C, e=ck.ECC,
            w=ck.OMEGA, t0=ck.T0), encoding="utf-8")
        env = {**os.environ, "PYTHONPATH": str(fake) + os.pathsep + os.environ.get("PYTHONPATH", ""), "PYTHONUTF8": "1",
               "FAKE_MAST_DOWN": str(outage), "TAUFIT_RETRY_DELAYS": "0,0"}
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
            # 1) Archive outage: retries, then a clear stop before the analysis.
            outage.write_text("down")
            failed = call("/api/start", {"id": pid, "kind": "auto", "options": {
                "download": {"mission": "kepler", "kepler_cadence": "lc"},
                "analysis": {"modes": ["pm"], "nfreq": "3", "workers": "2"}, "joint": True}})
            for _ in range(200):
                view = call(f"/api/job?job={failed['id']}")
                if view["code"] is not None: break
                time.sleep(1)
            text = "\n".join(view["log"])
            assert "zkusím znovu" in text and "nejsou stažená žádná data" in text, text[-2500:]
            assert "Krok 2/5" not in text, "analysis must not start without data"
            print("Archive outage: retried, then stopped with a clear message.")
            outage.unlink()
            # 2) Archive back: the normal automatic run.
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
            chars = list((base / "disk").rglob("charakteristiky_modu.csv"))
            assert chars, "variability characterisation missing in automatic mode"
            char_rows = list(csv.DictReader(chars[0].open(encoding="utf-8")))
            assert char_rows and all("dvojhvězda" in r["labels"] for r in char_rows if r["cadence"] == "1765s"), char_rows
            print("Characterisation in automatic mode:", {r["mode"]: r["labels"] for r in char_rows})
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
            # Knihovna hvězd: everything about the star in its own folder, summaries in prehled/.
            project = base / "disk" / "data"
            star = project / "hvezdy" / f"TIC_{ck.TIC}"
            assert (star / "orbita" / "souhrn_orbit.csv").is_file() and results[-1].is_relative_to(star / "orbita"), results
            assert Path(view["output"]) == project / "prehled" / "orbity", view["output"]
            assert (project / "prehled" / "orbity" / "souhrn_orbit.csv").is_file()
            stars = call(f"/api/stars?id={pid}")["stars"]
            assert len(stars) == 1 and stars[0]["orbits"] and stars[0]["analysis"] == "1765s", stars
            runs = call(f"/api/runs?id={pid}")["runs"]
            # first the gallery over all stars, then each star on its own
            assert len(runs) == 2 and runs[0]["label"] == "Všechny hvězdy (1)" and Path(runs[0]["path"]) == project / "prehled" / "orbity", runs
            assert runs[1]["label"] == f"Orbity – TIC {ck.TIC}" and Path(runs[1]["path"]) == star / "orbita", runs
            gallery = call(f"/api/gallery?id={pid}&directory={quote(str(project / 'prehled' / 'orbity'))}")
            assert [i["kind"] for i in gallery["items"] if i["current"]] == ["fit"], gallery["items"]
            print("Star page:", stars[0]["tic"], "| data", stars[0]["data"], "| P =", stars[0]["P_orb_days"])
            # Second run: must continue/reuse the finished analysis instead of failing.
            again = call("/api/start", {"id": pid, "kind": "auto", "options": {
                "download": {"mission": "kepler", "kepler_cadence": "lc"},
                "analysis": {"modes": ["pm"], "nfreq": "3", "workers": "2", "nyquist": "resolve"}, "joint": True}})
            while time.time() < deadline:
                view = call(f"/api/job?job={again['id']}")
                if view["code"] is not None: break
                time.sleep(3)
            text = "\n".join(view["log"])
            assert view["code"] in (0, 1) and "[AUTO] Hotovo" in text, "\n".join(view["log"][-30:])
            assert "Navazuji na rozpracovanou analýzu" in text and "přesunuta do" not in text, text[-3000:]
            print("Second automatic run reused finished work.")
            # the chain status of a project done automatically: nothing missing, "dopočítat" has nothing to do
            row = call(f"/api/stars?id={pid}&refresh=1")["stars"][0]
            assert row["next"] == "done" and not row["issues"], row
            done = call("/api/start", {"id": pid, "kind": "complete", "options": {"all_confirmed": True}})
            assert "dopocitat" in done["command"], done["command"]
            while time.time() < deadline:
                view = call(f"/api/job?job={done['id']}")
                if view["code"] is not None: break
                time.sleep(2)
            text = "\n".join(view["log"])
            assert view["code"] == 0 and "Stav vybraných hvězd: hotovo: 1" in text and "Orbitální fit:" not in text, text[-3000:]
            # remove a star from the project and bring it back (through the app)
            gone = call("/api/stars/remove", {"id": pid, "tics": [f"TIC_{ck.TIC}"]})
            assert gone["removed"] == [f"TIC_{ck.TIC}"] and not star.exists(), gone
            listed = call(f"/api/stars?id={pid}")
            assert listed["stars"] == [] and listed["removed_count"] == 1 and listed["selected"] == [], listed
            back = call("/api/stars/restore", {"id": pid})
            assert back["restored"] == [f"TIC_{ck.TIC}"] and (star / "orbita" / "souhrn_orbit.csv").is_file(), back
            assert call(f"/api/stars?id={pid}")["stars"][0]["next"] == "done"
            print("Chain status, 'dopočítat' with nothing to do, remove/restore through the app verified.")
        finally:
            server.kill(); log.close()
    print("Automatický režim: stažení → analýza → automatické třídění → fit → galerie bez obsluhy ověřen.")


if __name__ == "__main__":
    main()
