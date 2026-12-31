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
            assert char_rows and all("binary" in r["labels"] for r in char_rows if r["cadence"] == "1765s"), char_rows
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
            assert row["next"] == "rate" and not row["issues"], row     # only the manual rating of the fit is left
            done = call("/api/start", {"id": pid, "kind": "complete", "options": {"all_confirmed": True}})
            assert "dopocitat" in done["command"], done["command"]
            while time.time() < deadline:
                view = call(f"/api/job?job={done['id']}")
                if view["code"] is not None: break
                time.sleep(2)
            text = "\n".join(view["log"])
            assert view["code"] == 0 and "Stav vybraných hvězd: ohodnotit fit: 1" in text and "Orbitální fit:" not in text, text[-3000:]
            # remove a star from the project and bring it back (through the app)
            gone = call("/api/stars/remove", {"id": pid, "tics": [f"TIC_{ck.TIC}"]})
            assert gone["removed"] == [f"TIC_{ck.TIC}"] and not star.exists(), gone
            listed = call(f"/api/stars?id={pid}")
            assert listed["stars"] == [] and listed["removed_count"] == 1 and listed["selected"] == [], listed
            back = call("/api/stars/restore", {"id": pid})
            assert back["restored"] == [f"TIC_{ck.TIC}"] and (star / "orbita" / "souhrn_orbit.csv").is_file(), back
            assert call(f"/api/stars?id={pid}")["stars"][0]["next"] == "rate"
            # manual rating of fits on the Results page: good / to check / bad, kept per fit, reflected in the summaries
            orbits = quote(str(project / "prehled" / "orbity"))
            fit = next(i for i in call(f"/api/gallery?id={pid}&directory={orbits}")["items"] if i["current"])
            assert fit["rating_key"].startswith(f"TIC_{ck.TIC}/") and fit["rating"] == "", fit
            summary = project / "prehled" / "orbity" / "souhrn_orbit.csv"
            for value, step, label in (("dobry", "done", "dobrý"), ("kontrola", "check", "ke kontrole"), ("spatny", "rejected", "špatný")):
                call("/api/rating", {"id": pid, "key": fit["rating_key"], "value": value, "note": "test " + value})
                assert call(f"/api/stars?id={pid}")["stars"][0]["next"] == step
                rows = list(csv.DictReader(summary.open(encoding="utf-8")))
                assert [r["hodnoceni"] for r in rows] == [label], rows
            assert (summary.parent / "souhrn_orbit_spatne.csv").is_file() and not (summary.parent / "souhrn_orbit_dobre.csv").exists()
            again = next(i for i in call(f"/api/gallery?id={pid}&directory={orbits}")["items"] if i["current"])
            assert again["rating"] == "spatny" and again["rating_note"] == "test spatny", again
            # a rejected fit is not fitted again by "dopočítat"
            done = call("/api/start", {"id": pid, "kind": "complete", "options": {"all_confirmed": True}})
            while time.time() < deadline:
                view = call(f"/api/job?job={done['id']}")
                if view["code"] is not None: break
                time.sleep(2)
            text = "\n".join(view["log"])
            assert view["code"] == 0 and "fit zamítnut: 1" in text and "Orbitální fit:" not in text, text[-3000:]
            call("/api/rating", {"id": pid, "key": fit["rating_key"], "value": ""})
            assert call(f"/api/stars?id={pid}")["stars"][0]["next"] == "rate"
            assert [r["hodnoceni"] for r in csv.DictReader(summary.open(encoding="utf-8"))] == [""]
            # binary classification from the finished fit (read-only), leave-one-out job, manual verdict, export
            summary = call(f"/api/classification?id={pid}")
            assert len(summary["rows"]) == 1 and summary["rows"][0]["proposal"] in ("A", "B"), summary["rows"]
            detail = call(f"/api/classification/star?id={pid}&tic={ck.TIC}")
            assert detail["evaluation"]["comparison"]["stored_matches"] is True and detail["evaluation"]["independent"] >= 2, detail["proposal_reason"]
            rejected = list(csv.DictReader((Path(detail["fit"]["folder"]) / "vyrazena_pm.csv").open(encoding="utf-8-sig")))
            assert all(r["reason"] and r["reason_code"] for r in rejected), rejected[:3]
            assert not (project / "prehled" / "klasifikace").exists(), "opening the overview must not write anything"
            loo = call("/api/start", {"id": pid, "kind": "loo", "options": {"tics": [f"TIC_{ck.TIC}"]}})
            while time.time() < deadline + 1200:
                view = call(f"/api/job?job={loo['id']}")
                if view["code"] is not None: break
                time.sleep(3)
            text = "\n".join(view["log"])
            assert view["code"] == 0 and "stabilní" in text, text[-3000:]
            saved = json.loads((project / "prehled" / "klasifikace" / "vynechani_modu" / f"TIC_{ck.TIC}.json").read_text(encoding="utf-8"))
            assert saved["stable"] is True and saved["fit_key"] == json.loads(Path(detail["fit"]["folder"], "fit_result.json").read_text(encoding="utf-8"))["key"], saved["summary"]
            detail = call(f"/api/classification/star?id={pid}&tic={ck.TIC}")
            assert next(c for c in detail["evaluation"]["conditions"] if c["id"] == "loo")["vysledek"] == "ano"
            # chosen period: a full fit next to the main one; the main fit changes only on request and can be put back
            def job(kind, options):
                started = call("/api/start", {"id": pid, "kind": kind, "options": options})
                while time.time() < deadline + 1500:
                    v = call(f"/api/job?job={started['id']}")
                    if v["code"] is not None: break
                    time.sleep(1)
                return v, "\n".join(v["log"])
            star, main_id = project / "hvezdy" / f"TIC_{ck.TIC}", detail["fit"]["id"].split("/", 1)[1]
            frozen = {q: q.read_bytes() for q in (star / "orbita").rglob("*") if q.is_file()}
            main_P = detail["fit"]["payload"]["parameters"]["P_orb_days"]["value"] if "payload" in detail["fit"] else json.loads(Path(detail["fit"]["folder"], "fit_result.json").read_text(encoding="utf-8"))["parameters"]["P_orb_days"]["value"]
            v, text = job("period_fit", {"tic": ck.TIC, "fit": main_id, "period": main_P * 1.001})
            assert v["code"] == 0 and "Hlavní fit se nezměnil" in text, text[-3000:]
            v, text = job("period_fit", {"tic": ck.TIC, "fit": main_id, "period": main_P * .6})
            assert v["code"] == 0, text[-3000:]
            assert frozen == {q: q.read_bytes() for q in (star / "orbita").rglob("*") if q.is_file()}, "a chosen period must not touch the main fit"
            fits = call(f"/api/fits?id={pid}&tic={ck.TIC}")["fits"]
            trials = [f for f in fits if f["state"] == "zkoušená perioda"]
            same = next(f for f in trials if abs(f["P"] / main_P - 1) < .01)
            now = next(f for f in fits if f["state"] == "aktuální")
            assert len(trials) == 2 and abs(same["chi2"] - now["chi2"]) < .05 and not same["trial"]["edge"] and same["image"], trials
            v, text = job("period_use", {"tic": ck.TIC, "ref": same["ref"]})
            assert v["code"] == 0, text[-3000:]
            swapped = call(f"/api/classification/star?id={pid}&tic={ck.TIC}")
            assert swapped["fit"]["id"].endswith(same["fit"]) and not next(c for c in swapped["evaluation"]["conditions"] if c["id"] == "loo")["vysledek"] == "ano"
            # checks of a promoted fit search the whole original range, not the narrow window
            sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "engines"))
            import knihovna as lib
            args = lib.load_fit_data(swapped["fit"]["folder"], star)[2]
            assert args.period_min < main_P * .5 and args.period_max > main_P * 1.2 and args.period_guess is None, (args.period_min, args.period_max)
            old = next(f for f in call(f"/api/fits?id={pid}&tic={ck.TIC}")["fits"] if f["fit"] == now["fit"])
            assert old["state"] == "starší"
            v, text = job("period_use", {"tic": ck.TIC, "ref": old["ref"]})
            back = call(f"/api/classification/star?id={pid}&tic={ck.TIC}")
            assert v["code"] == 0 and back["fit"]["id"] == detail["fit"]["id"] and next(c for c in back["evaluation"]["conditions"] if c["id"] == "loo")["vysledek"] == "ano", text[-2000:]
            rest = [f["ref"] for f in call(f"/api/fits?id={pid}&tic={ck.TIC}")["fits"] if f["state"] == "zkoušená perioda"]
            call("/api/fits", {"id": pid, "tic": ck.TIC, "action": "delete_trial", "refs": rest})
            assert not (star / "zkousene_periody").exists()
            print("Chosen period: fit next to the main one, switched and put back through the app.")
            # model comparison (line and polynomials vs orbit, periodogram) through the app
            mj = call("/api/start", {"id": pid, "kind": "models", "options": {"tics": [f"TIC_{ck.TIC}"]}})
            while time.time() < deadline + 1500:
                view = call(f"/api/job?job={mj['id']}")
                if view["code"] is not None: break
                time.sleep(3)
            text = "\n".join(view["log"])
            assert view["code"] == 0 and "[MODELY] Hotovo: 1 hvězd, 0 nelze" in text, text[-3000:]
            detail = call(f"/api/classification/star?id={pid}&tic={ck.TIC}")
            mv = detail["evaluation"]["models"]
            assert detail["evaluation"]["models_state"] == "aktuální" and mv["table"] and mv["kepler_vs_poly"] is not None, mv
            assert next(c for c in detail["evaluation"]["conditions"] if c["id"] == "poly")["vysledek"] in ("ano", "ne")
            # optional period check through the app: a separate result; the class and the fit do not change
            before_class, fit_file = detail["proposal"], Path(detail["fit"]["folder"], "fit_result.json")
            before_fit = fit_file.read_bytes()
            assert call(f"/api/classification/period?id={pid}&tic={ck.TIC}")["period"] is None
            pj = call("/api/start", {"id": pid, "kind": "period", "options": {"tics": [f"TIC_{ck.TIC}"], "min_cycles": 1}})
            while time.time() < deadline + 1500:
                view = call(f"/api/job?job={pj['id']}")
                if view["code"] is not None: break
                time.sleep(3)
            text = "\n".join(view["log"])
            assert view["code"] == 0 and "[KONTROLA PERIODY] Hotovo: 1 hvězd, 0 nelze" in text, text[-3000:]
            period = call(f"/api/classification/period?id={pid}&tic={ck.TIC}")["period"]
            assert period["minima"] and period["minima"][0]["relation"] == "uložená perioda" and period["range_scan"][1] > period["range_fit"][1], period
            detail = call(f"/api/classification/star?id={pid}&tic={ck.TIC}")
            assert detail["proposal"] == before_class and fit_file.read_bytes() == before_fit
            # Monte Carlo calibration through the app: pilot (3), then the full run continues (4); results kept per realization
            def mc(n, pilot):
                job = call("/api/start", {"id": pid, "kind": "mc", "options": {"tics": [ck.TIC], "scenario": "bily", "n": n, "seed": 7,
                                                                                  "workers": 1, "pilot": pilot}})
                while time.time() < deadline + 2400:
                    v = call(f"/api/job?job={job['id']}")
                    if v["code"] is not None: return v
                    time.sleep(3)
            v = mc(10, 3)
            text = "\n".join(v["log"])
            assert v["code"] == 0 and "teď 3 realizací" in text and "celý běh (10 realizací" in text and "FAP = (r+1)/(B+1)" in text, text[-3000:]
            v = mc(4, 0)
            text = "\n".join(v["log"])
            assert v["code"] == 0 and "hotovo 3/4, teď 1" in text, text[-3000:]
            fap = list(csv.DictReader((project / "prehled" / "kalibrace" / "kalibrace_fap.csv").open(encoding="utf-8")))
            assert len(fap) == 1 and int(fap[0]["B"]) + int(fap[0]["failed"]) == 4 and float(fap[0]["FAP"]) >= 0.2 and fap[0]["test_family"] == "1", fap
            assert float(fap[0]["q_BH"]) == float(fap[0]["FAP"])
            detail = call(f"/api/classification/star?id={pid}&tic={ck.TIC}")
            assert detail["mc"]["bily"]["B"] == int(fap[0]["B"]) and detail["proposal"] == "A", detail["mc"]
            assert next(c for c in detail["evaluation"]["conditions"] if c["id"] == "fap")["vysledek"] in ("ne", "nevyhodnoceno")
            print("Monte Carlo: pilot + resumed run,", fap[0]["B"], "valid realizations, FAP", fap[0]["FAP"])
            call("/api/classification/verdict", {"id": pid, "tic": ck.TIC, "verdict": "B", "reason": "test", "method": "kontrola"})
            exported = call("/api/classification/export", {"id": pid})
            classes = list(csv.DictReader((Path(exported["run"]) / "klasifikace_dvojhvezd.csv").open(encoding="utf-8")))
            assert len(classes) == 1 and classes[0]["final_class"] == "B" and classes[0]["class_source"] == "manual verdict", classes
            print("Binary classification: proposal", detail["proposal"], "| leave-one-out:", saved["summary"], "| manual verdict and export through the app")
            # sample statistics job through the app; summary and a figure are served
            job = call("/api/start", {"id": pid, "kind": "stats", "options": {"bootstrap": 50}})
            while time.time() < deadline + 3000:
                v = call(f"/api/job?job={job['id']}")
                if v["code"] is not None: break
                time.sleep(2)
            assert v["code"] == 0, "\n".join(v["log"])[-3000:]
            stats = call(f"/api/statistics?id={pid}")["summary"]
            assert stats["pocet_TIC"] == 1 and stats["grafy"], stats
            png = urlopen(Request(url + f"/api/statistics/figure?id={pid}&name={stats['grafy'][0]}", headers=h), timeout=60).read()
            assert png[:4] == b"\x89PNG"
            print("Sample statistics through the app:", stats["pocet_rad_modu"], "mode rows,", len(stats["grafy"]), "figures")
            # generic sensitivity (synthetic data): pilot through the app reads the real PM data of the sample
            job = call("/api/start", {"id": pid, "kind": "sensitivity", "options": {"reps": 1, "workers": 1, "pilot": 1, "shape": "sample", "stars": True}})
            while time.time() < deadline + 3600:
                v = call(f"/api/job?job={job['id']}")
                if v["code"] is not None: break
                time.sleep(2)
            text = "\n".join(v["log"])
            assert v["code"] == 1 and v["status"] == "attention" and "neúplné" in text and "Vlastnosti dat" in text, text[-3000:]
            sens = call(f"/api/sensitivity?id={pid}")["summary"]
            assert sens["done"] == 1 and sens["sample"]["pouzitelnych"] >= 1 and sens["sample"]["hvezd"] == 1 and sens["grafy"], sens["sample"]
            data_rows = list(csv.DictReader((Path(sens["folder"]) / "vlastnosti_dat.csv").open(encoding="utf-8")))
            ok_rows = [r for r in data_rows if r["status"] == "ok"]
            assert ok_rows and all(int(r["N"]) >= 12 and float(r["sigma_med_s"]) > 0 for r in ok_rows), data_rows
            assert len(sens["templates"]) == 1 and abs(sens["templates"][0]["baseline_d"] - float(ok_rows[0]["span_d"])) <= 25, (sens["templates"], ok_rows)
            png = urlopen(Request(url + f"/api/sensitivity/figure?id={pid}&name={sens['grafy'][0]}", headers=h), timeout=60).read()
            assert png[:4] == b"\x89PNG"
            print("Generic sensitivity pilot through the app:", sens["templates"][0]["label"])
            print("Chain status, 'dopočítat' with nothing to do, remove/restore through the app verified.")
        finally:
            server.kill(); log.close()
    print("Automatický režim: stažení → analýza → automatické třídění → fit → galerie bez obsluhy ověřen.")


if __name__ == "__main__":
    main()
