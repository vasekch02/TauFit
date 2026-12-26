"""Knihovna hvězd end to end (engines only, synthetic Kepler binary on a surrogate archive).

1. new project: download → analysis → variability → automatic triage → per-star orbit fit;
   everything lands in hvezdy/TIC_…/{data,analyza,orbita} and prehled/;
2. re-analysis with other settings archives the previous analysis (nothing deleted);
4. the same old project imported by LINKING (nothing copied): the whole flow works on it and
   not a single byte of the old project changes;
3. an OLD-layout project (data/, analyza_usporna/, orbitalni_fity/, PM_grafy/revize with a
   manual decision) is imported by copying: data, analysis, orbits and the review decision
   (still current, still in the fit list), and a fit runs on the imported results.
5. robustness, for a project computed from scratch and for one linked to an old project: every star
   knows its next step and what became stale; "dopočítat" runs only the missing steps of the chosen
   star and never touches another star; stars can be removed from the project and restored.
"""
import argparse, csv, json, os, shutil, sqlite3, subprocess, sys, tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
BASE = HERE.parent
sys.path.insert(0, str(HERE)); sys.path.insert(0, str(BASE / "engines")); sys.path.insert(0, str(BASE))
import check_kepler as ck

TIC = f"TIC_{ck.TIC}"


def run(args, env, timeout=1500, ok=(0, 1)):
    r = subprocess.run([sys.executable, "-X", "utf8", str(BASE / "engines" / "run_engine.py"), *args], env=env,
                       capture_output=True, text=True, encoding="utf-8", timeout=timeout)
    assert r.returncode in ok, (args[0], r.returncode, r.stdout[-3000:], r.stderr[-2000:])
    return r.stdout


def analyza(project, nfreq, tics_file):
    science = ["--mode", "pm", "--nfreq", str(nfreq), "--nyquist", "resolve"]
    extra = ["--plot-level", "summary", "--workers", "2", "--no-spectrum-cache"]
    return ["knihovna.py", "analyza", "--project", str(project), "--tic-list", str(tics_file),
            "--science", json.dumps(science), "--extra", json.dumps(extra)]


def snapshot(folder):
    """Every file of the old project: size, mtime and content hash (it must never change)."""
    import hashlib
    return {str(f.relative_to(folder)): (f.stat().st_size, f.stat().st_mtime_ns, hashlib.sha256(f.read_bytes()).hexdigest())
            for f in sorted(folder.rglob("*")) if f.is_file()}


def fitted_period(project):
    rows = list(csv.DictReader((project / "prehled" / "orbity" / "souhrn_orbit.csv").open(encoding="utf-8")))
    rows = [r for r in rows if r.get("P_orb_days")]
    assert rows, "no orbit in the project summary"
    return float(rows[0]["P_orb_days"])


def main():
    with tempfile.TemporaryDirectory(prefix="taufit_knihovna_", ignore_cleanup_errors=True) as name:
        work = Path(name).resolve(); fake = work / "fake"
        (fake / "astroquery").mkdir(parents=True)
        (fake / "lightkurve.py").write_text(ck.SURROGATE_LK, encoding="utf-8")
        (fake / "astroquery" / "__init__.py").write_text("", encoding="utf-8")
        (fake / "astroquery" / "mast.py").write_text(ck.SURROGATE_ASTROQUERY, encoding="utf-8")
        (fake / "synthetic_star.py").write_text(ck.STAR.format(engines=str(BASE / "engines"), tic=ck.TIC, kic=ck.KIC,
            p=ck.P_ORB, x=ck.A1SINI_C, e=ck.ECC, w=ck.OMEGA, t0=ck.T0), encoding="utf-8")
        env = {**os.environ, "PYTHONPATH": str(fake) + os.pathsep + os.environ.get("PYTHONPATH", ""), "PYTHONUTF8": "1"}
        tics = work / "cile.txt"; tics.write_text(f"{ck.TIC}\n", encoding="utf-8")
        P = work / "Nový projekt"

        # 1) new project
        run(["preparation_cli.py", "--list", str(tics), "--out", str(P / "hvezdy"), "--format", "compact",
             "--cadence", "2min", "--mission", "kepler", "--kepler-cadence", "lc", "--star-subdir", "data",
             "--summary-dir", str(P / "prehled" / "stahovani")], env, 300)
        star = P / "hvezdy" / TIC
        assert (star / "data" / "1765s" / "stitched.txt").is_file()
        assert (P / "prehled" / "stahovani" / "prehled.csv").is_file()
        assert sorted(x.name for x in (P / "hvezdy").iterdir()) == [TIC], list((P / "hvezdy").iterdir())
        run(analyza(P, 3, tics), env)
        assert (star / "analyza" / "1765s" / "pm.csv").is_file()
        run(["charakterizace_pm.py", "--root", str(P / "hvezdy"), "--out", str(P / "prehled" / "promennost")], env, 600)
        labels = [r["labels"] for r in csv.DictReader((P / "prehled/promennost/charakteristiky_modu.csv").open(encoding="utf-8"))]
        assert labels and all("binary" in l for l in labels), labels
        assert (star / "analyza" / "1765s" / "graphs" / "promennost.png").is_file()
        auto = P / "prehled" / "revize_automaticka"
        run(["trideni_pm_kompaktni.py", "--root", str(P / "hvezdy"), "--out", str(auto), "--jen-trideni", "--no-open",
             "--port", "0", "--automaticky-seznam", str(auto / "kandidati_automaticky.csv")], env, 600)
        out = run(["knihovna.py", "fit", "--project", str(P), "--candidates", str(auto / "kandidati_automaticky.csv"),
                   "--", "--joint-cadences", "--quiet"], env, 900)
        assert (star / "orbita" / "souhrn_orbit.csv").is_file(), out[-2000:]
        period = fitted_period(P)
        assert abs(period - ck.P_ORB) < .03 * ck.P_ORB, period
        import prohlizet_orbity
        gallery = prohlizet_orbity.collect(star / "orbita", star / "orbita" / "x.html")
        assert any(i["current"] and i["kind"] == "fit" for i in gallery["items"]), gallery["items"]
        print(f"[1] new project: data → analyza → proměnnost → třídění → orbita (P = {period:.1f} d)")

        # 2) re-analysis with other settings → archive (a fit is finished a while before; the synthetic one is instant)
        souhrn = star / "orbita" / "souhrn_orbit.csv"; os.utime(souhrn, (souhrn.stat().st_mtime - 30,) * 2)
        run(analyza(P, 2, tics), env)
        archived = sorted(star.glob("archiv/*/analyza_1765s/pm.csv"))
        assert archived and (star / "analyza" / "1765s" / "pm.csv").is_file(), list(star.rglob("pm.csv"))
        # same settings again → nothing archived, finished work reused
        out = run(analyza(P, 2, tics), env)
        assert "přesunuta do" not in out and len(list(star.glob("archiv/*"))) == 1, out[-1500:]
        # a new computation that gives no result keeps the previous result in place
        before = (star / "analyza" / "1765s" / "pm.csv").read_bytes()
        out = run(analyza(P, 5, tics), env, ok=(0, 1, 2))
        if "nový výpočet nedal výsledek" in out:
            assert (star / "analyza" / "1765s" / "pm.csv").read_bytes() == before
            assert list(star.glob("archiv/*/analyza_1765s_nepovedeny_pokus")), list(star.rglob("archiv/*/*"))
            restored = "failed run → previous result kept"
        else:
            restored = "(5 modes succeeded here; failure path not exercised)"
        print("[2] re-analysis: old result archived; same settings reuse without archiving;", restored)

        # 3) old-layout project → import by copying
        old = work / "STARÝ JIH"
        shutil.copytree(star / "data" / "1765s", old / TIC / "1765s")
        shutil.copytree(archived[0].parent, old / "analyza_usporna" / TIC / "1765s")
        # older analyses have a two-column PM plot (no frequency neighbourhood)
        import matplotlib; matplotlib.use("Agg"); import matplotlib.pyplot as plt
        fig, _ = plt.subplots(1, 2, figsize=(12, 3)); fig.savefig(old / "analyza_usporna" / TIC / "1765s" / "graphs" / "pm_evolution.png", dpi=140)
        plt.close(fig)
        run(["fittovani_orbit_kompaktni.py", "--root", str(old / "analyza_usporna"), "--out", str(old / "orbitalni_fity"),
             "--tic", str(ck.TIC), "--quiet"], env, 900)
        # the worked-out result: a joint fit of the cadences (SEVER keeps both folders)
        joint_dir = old / "analyza_usporna" / "orbitalni_fity_spolecne"
        run(["fittovani_orbit_kompaktni.py", "--root", str(old / "analyza_usporna"), "--out", str(joint_dir),
             "--tic", str(ck.TIC), "--quiet", "--joint-cadences"], env, 900)
        assert list(joint_dir.glob(f"{TIC}/*/fit_*/fit_result.json")), "joint fit missing"
        # the original fitter (as used for JIH): its plot has the periodogram in days → replot in frequency
        import knihovna
        legacy_out = work / "puvodni_orbity"
        run(["fittovani_orbit_puvodni.py", "--root", str(old / "analyza_usporna"), "--out", str(legacy_out),
             "--tic", str(ck.TIC), "--quiet", "--covariance", "diagonal"], env, 900)
        legacy_fit = next(legacy_out.glob(f"{TIC}/*/fit_*/fit_result.json")).parent
        assert (legacy_fit / "periodogram.csv").is_file()
        replot = knihovna.replot_orbit(legacy_fit, work / "puvodni_prekresleno.png")
        assert replot.is_file() and knihovna.png_width(replot) > 1500
        import revize_pm_kompaktni as review
        rev = old / "analyza_usporna" / "PM_grafy" / "revize"; rev.mkdir(parents=True)
        catalog, _ = review.scan(old / "analyza_usporna", rev)
        key = f"{TIC}@1765"
        app = review.Review(old / "analyza_usporna", rev, catalog)
        with app.db:
            app.db.execute("INSERT INTO reviews VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                           (key, TIC, "1765s", 1765.0, "candidate", json.dumps(["F1", "F2"]), "", "ruční poznámka", catalog[key].stamp,
                            "", "2026-01-01", 1, None))
        app.db.close()
        Q = work / "Importovaný projekt"
        out = run(["knihovna.py", "import", "--project", str(Q), "--source", str(old)], env, 600)
        qs = Q / "hvezdy" / TIC
        assert (qs / "data" / "1765s" / "stitched.txt").is_file(), out
        assert (qs / "analyza" / "1765s" / "pm.csv").is_file() and "imported_from" in json.loads((qs / "analyza/1765s/taufit.json").read_text())
        assert (qs / "orbita" / "souhrn_orbit.csv").is_file(), out
        gallery = prohlizet_orbity.collect(qs / "orbita", qs / "orbita" / "x.html")
        assert any(i["current"] and i["kind"] == "fit" for i in gallery["items"]), gallery["items"]
        db = sqlite3.connect(Q / "prehled/revize/revize.sqlite3")
        try:
            row = db.execute("SELECT status, note, stamp FROM reviews WHERE id=?", (key,)).fetchone()
        finally:
            db.close()   # Windows: an open file would block cleanup
        new_catalog, _ = review.scan(Q / "hvezdy", Q / "prehled/revize")
        assert row[0] == "candidate" and row[1] == "ruční poznámka" and row[2] == new_catalog[key].stamp, (row, out)
        fit_list = list(csv.DictReader((Q / "prehled/revize/kandidati_pro_fit.csv").open(encoding="utf-8-sig")))
        assert fit_list and fit_list[0]["pm_support_modes"] == "F1;F2", fit_list
        assert list(Q.glob("prehled/import_*.txt"))
        run(["knihovna.py", "fit", "--project", str(Q), "--candidates", str(Q / "prehled/revize/kandidati_pro_fit.csv"),
             "--", "--quiet", "--no-cache"], env, 900)
        assert abs(fitted_period(Q) - ck.P_ORB) < .03 * ck.P_ORB
        # importing again: nothing duplicated
        again = run(["knihovna.py", "import", "--project", str(Q), "--source", str(old)], env, 600)
        assert "v projektu už je" in again
        print("[3] import: data, analysis, orbit and the manual decision copied; decision stays current; fit works")

        # 4) import by linking (odkaz.json, works on any disk incl. exFAT): nothing copied, old project read only
        import knihovna
        from portable import pointer_info
        before = snapshot(old)
        R = work / "Projekt s odkazy"
        # an earlier import linked the per-cadence fits; importing the whole folder again prefers the joint fits
        run(["knihovna.py", "import", "--project", str(R), "--source", str(old / "orbitalni_fity"), "--odkazem"], env, 600)
        assert Path(pointer_info(R / "hvezdy" / TIC / "orbita")["zdroj"]).name == "orbitalni_fity"
        out = run(["knihovna.py", "import", "--project", str(R), "--source", str(old), "--odkazem"], env, 600)
        assert Path(pointer_info(R / "hvezdy" / TIC / "orbita")["zdroj"]).name == "orbitalni_fity_spolecne", out[-2500:]
        assert "přepojeny" in out and "vynecháno: orbitalni_fity" in out, out[-2500:]
        orbit_of = lambda: Path(pointer_info(R / "hvezdy" / TIC / "orbita")["zdroj"]).name
        # the user picks other orbit folders later: re-import with --orbity relinks, data/analysis untouched
        out = run(["knihovna.py", "import", "--project", str(R), "--source", str(old), "--odkazem", "--orbity", "orbitalni_fity"], env, 600)
        assert orbit_of() == "orbitalni_fity" and "přepojeny" in out, out[-2500:]
        out = run(["knihovna.py", "import", "--project", str(R), "--source", str(old), "--odkazem", "--orbity", "zadna_takova"], env, 600)
        assert pointer_info(R / "hvezdy" / TIC / "orbita") is None and "odebrány" in out, out[-2500:]
        run(["knihovna.py", "import", "--project", str(R), "--source", str(old), "--odkazem"], env, 600)
        assert orbit_of() == "orbitalni_fity_spolecne"
        rs = R / "hvezdy" / TIC
        for folder in (rs / "data" / "1765s", rs / "analyza" / "1765s", rs / "orbita"):
            assert pointer_info(folder) and pointer_info(folder)["target"], (folder, out[-2000:])
        assert sum(f.stat().st_size for f in R.rglob("*") if f.is_file()) < 200_000, "something was copied"
        status = knihovna.star_status(R)[0]
        assert status["linked"] and not status["offline"] and status["data"] == "1765s" and status["imported"] == "1765s" \
            and status["orbits"], status
        db = sqlite3.connect(R / "prehled/revize/revize.sqlite3")
        try:
            row = db.execute("SELECT status, note, stamp FROM reviews WHERE id=?", (key,)).fetchone()
        finally:
            db.close()
        assert row[:2] == ("candidate", "ruční poznámka") and row[2] == review.scan(R / "hvezdy", R / "prehled/revize")[0][key].stamp, row
        import taufit
        # one gallery over all stars (Results page), images routed to the star's own orbit folder
        profile = dict(layout="knihovna", data=str(R))
        everything = taufit.library_gallery(profile)
        joint_ids = [i["id"] for i in everything["items"] if i["kind"] == "fit"]
        assert joint_ids and taufit.library_orbit_dir(profile, taufit.library_all_orbits(profile), joint_ids[0]) == rs / "orbita"
        source = taufit.orbit_source(rs / "orbita")
        gallery = taufit.gallery(source, (str(ck.TIC),))
        fit_id = next(i["id"] for i in gallery["items"] if i["kind"] == "fit")
        assert taufit.artifact(source, {"fit": fit_id, "file": "orbita.png"}).is_file()
        assert taufit.analysis_path(rs / "analyza" / "1765s", "pm.csv").is_file()
        # variability: its plot goes into the project folder, not into the old analysis
        run(["charakterizace_pm.py", "--root", str(R / "hvezdy"), "--out", str(R / "prehled" / "promennost")], env, 600)
        assert (rs / "analyza" / "1765s" / "graphs" / "promennost.png").is_file()
        assert taufit.analysis_path(rs / "analyza" / "1765s", "graphs/promennost.png") == rs / "analyza/1765s/graphs/promennost.png"
        # PM plots of the old analysis get the third column (frequency neighbourhood) without recomputing
        out = run(["knihovna.py", "grafy-pm", "--project", str(R)], env, 600)
        new_plot = rs / "analyza" / "1765s" / "graphs" / "pm_okoli.png"
        assert "překresleno: 1" in out and knihovna.png_width(new_plot) >= 2400, out[-1500:]
        assert taufit.analysis_path(rs / "analyza" / "1765s", "graphs/pm_evolution.png") == new_plot
        entry = review.scan(R / "hvezdy", R / "prehled/revize")[0][key]
        assert entry.view == new_plot and entry.stamp == row[2], "review decision must stay current"
        assert "už překresleno: 1" in run(["knihovna.py", "grafy-pm", "--project", str(R)], env, 600)
        # --znovu: překreslí i hotové grafy (nový vzhled), rozhodnutí revize zůstává platné
        assert "překresleno: 1" in run(["knihovna.py", "grafy-pm", "--project", str(R), "--znovu"], env, 600)
        assert review.scan(R / "hvezdy", R / "prehled/revize")[0][key].stamp == row[2]
        # překreslení anglicky: starý graf (bez značky) se vykreslí znovu, jinak se nezmění ani jeden soubor
        import anglicky, hashlib
        snap = lambda: {str(f.relative_to(R)): hashlib.md5(f.read_bytes()).hexdigest() for f in R.rglob("*") if f.is_file() and ".taufit" not in f.parts}
        run(["knihovna.py", "prekreslit", "--project", str(R)], env, 900)
        state = snap()
        run(["knihovna.py", "prekreslit", "--project", str(R)], env, 900)
        assert snap() == state, "podruhé už není co překreslit"
        redrawn = next(R.rglob("pm_okoli.png"))
        redrawn.write_bytes(redrawn.read_bytes().replace(anglicky.STYLE.encode(), b"X" * len(anglicky.STYLE)))
        state = snap()
        run(["knihovna.py", "grafy-pm", "--project", str(R)], env, 600)
        assert snap() == state, "bez vyžádání se hotový graf nemění"
        run(["knihovna.py", "prekreslit", "--project", str(R)], env, 900)
        changed = {k for k, v in snap().items() if state.get(k) != v}
        assert anglicky.is_english_plot(redrawn) and changed and all("/graphs/" in k.replace("\\", "/") for k in changed), changed
        # násobky frekvencí: seznam hvězd je najde sám; graf bez jejich vyznačení (verze 1.18) se překreslí, jinak ne
        assert knihovna.star_status(R)[0]["multiples"] == ""
        cache = json.loads((R / ".taufit/nasobky.json").read_text(encoding="utf-8"))
        assert len(cache) == 1 and next(iter(cache.values()))[1] == "", cache
        import kombinace
        real, kombinace.from_reference = kombinace.from_reference, lambda ref, tol=0: {"F2": "2×F1"}
        try:
            (R / ".taufit/nasobky.json").unlink()
            assert knihovna.star_status(R)[0]["multiples"] == "1765s: F2 ≈ 2×F1"
            redo = argparse.Namespace(project=str(R), tic_list=None, redraw=True)
            assert not anglicky.is_english_plot(redrawn, "multiples")
            knihovna.cmd_pm_plots(redo)
            assert anglicky.is_english_plot(redrawn) and anglicky.is_english_plot(redrawn, "multiples")
            marked = redrawn.read_bytes(); knihovna.cmd_pm_plots(redo)
            assert redrawn.read_bytes() == marked, "vyznačený graf se už nepřekresluje"
        finally:
            kombinace.from_reference = real
            (R / ".taufit/nasobky.json").unlink()
        # the "external disk" is mounted elsewhere (Ubuntu /media/… vs Windows E:\): relative pointers still work
        disk = work / "jiny_disk"; disk.mkdir()
        old = Path(shutil.move(str(old), str(disk / old.name))); R = Path(shutil.move(str(R), str(disk / R.name)))
        rs = R / "hvezdy" / TIC
        status = knihovna.star_status(R)[0]
        assert not status["offline"] and status["data"] == "1765s" and status["analysis"] == "1765s", status
        # orbit plots with the periodogram in frequency: the saved fit is re-drawn (no refit); the old
        # absolute source path no longer exists here, the star's analysis pointer is used instead
        out = run(["knihovna.py", "grafy-orbit", "--project", str(R)], env, 600)
        assert "překresleno: 1" in out, out[-2000:]
        assert knihovna.replot_override(rs / "orbita", fit_id) is not None
        assert "už překresleno: 1" in run(["knihovna.py", "grafy-orbit", "--project", str(R)], env, 600)
        # adding candidates later: fitting "only new" keeps the worked-out (imported) orbit untouched
        out = run(["knihovna.py", "fit", "--project", str(R), "--candidates", str(R / "prehled/revize/kandidati_pro_fit.csv"),
                   "--jen-nove", "--", "--quiet"], env, 600)
        assert "už orbitu mají" in out and pointer_info(rs / "orbita") is not None, out[-1500:]
        # a star rejected in the review (B) disappears from the gallery of all stars, and comes back with K
        def set_status(status):
            db = sqlite3.connect(R / "prehled/revize/revize.sqlite3")
            try:
                with db:
                    db.execute("UPDATE reviews SET status=? WHERE id=?", (status, key))
            finally:
                db.close()
        set_status("none")
        profile = dict(layout="knihovna", data=str(R))   # the project moved together with the "disk"
        hidden = taufit.library_gallery(profile)
        assert not hidden["items"] and "vyřazených v ruční revizi" in hidden["issues"][0], hidden
        set_status("candidate")
        assert taufit.library_gallery(profile)["items"]
        # download: data of the old project are kept, nothing is written into them

        out = run(["preparation_cli.py", "--list", str(tics), "--out", str(R / "hvezdy"), "--format", "compact",
                   "--cadence", "2min", "--mission", "kepler", "--kepler-cadence", "lc", "--star-subdir", "data",
                   "--summary-dir", str(R / "prehled" / "stahovani")], env, 300)
        assert "stahování přeskočeno" in out and pointer_info(rs / "data" / "1765s"), out[-1500:]
        # fit on the old results: the old orbit pointer is archived, the new fit lives in the project
        run(["knihovna.py", "fit", "--project", str(R), "--candidates", str(R / "prehled/revize/kandidati_pro_fit.csv"),
             "--", "--quiet", "--no-cache"], env, 900)
        assert abs(fitted_period(R) - ck.P_ORB) < .03 * ck.P_ORB and not knihovna.has_pointers(rs / "orbita")
        # a new analysis reads the old data; the old analysis pointer is archived
        run(analyza(R, 3, tics), env)
        assert pointer_info(rs / "analyza" / "1765s") is None and (rs / "analyza" / "1765s" / "pm.csv").is_file()
        assert any(pointer_info(d) for d in rs.glob("archiv/*/analyza_1765s"))
        # disk disconnected → the star says so
        old = Path(shutil.move(str(old), str(work / "odpojeno")))
        assert knihovna.star_status(R)[0]["offline"]
        after = snapshot(old)
        assert after == before, sorted(set(after.items()) ^ set(before.items()))[:10]
        print("[4] import by linking: nothing copied; works after remounting; PM plots get the 3rd column; orbit periodograms re-drawn in frequency; variability, download, fit, re-analysis; old project untouched")

        # 5) robustness: chain status, "dopočítat" per star, isolation between stars, remove/restore
        science = json.dumps(["--mode", "pm", "--nfreq", "2", "--nyquist", "resolve"])
        extra = json.dumps(["--plot-level", "summary", "--workers", "2", "--no-spectrum-cache"])
        complete = lambda project, tic_file: ["knihovna.py", "dopocitat", "--project", str(project), "--tic-list",
                                              str(tic_file), "--science", science, "--extra", extra, "--", "--quiet", "--no-cache"]
        state = lambda project, tic: next(r for r in knihovna.star_status(project) if r["tic"] == tic)
        # a) project computed from scratch (automatic triage): the re-analysis of step 2 made the
        #    triage and the orbit outdated
        first = state(P, TIC)
        assert first["next"] == "review" and "orbita je ze starší analýzy" in first["issues"], first
        # a new star joins the project (only its data)
        T2 = f"TIC_{ck.TIC + 7}"
        two = P / "hvezdy" / T2
        shutil.copytree(star / "data", two / "data")
        assert state(P, T2)["next"] == "analysis"
        mine = snapshot(star)
        t2 = work / "druha.txt"; t2.write_text(T2[4:] + "\n", encoding="utf-8")
        out = run(complete(P, t2), env, 1800)
        assert (two / "analyza" / "1765s" / "pm.csv").is_file() and (two / "analyza/1765s/graphs/promennost.png").is_file(), out[-3000:]
        assert "už má třetí sloupec: 1" in out, out[-3000:]   # a new analysis draws the 3rd column itself
        assert (two / "orbita" / "souhrn_orbit.csv").is_file(), out[-3000:]
        second = state(P, T2)
        assert second["next"] == "rate" and not second["issues"], (second, out[-3000:])
        assert snapshot(star) == mine, "dopočítat on one star changed another star"
        groups = {(r["tic"].upper(), r["cadence"]) for r in csv.DictReader((P / "prehled/promennost/charakteristiky_skupin.csv").open(encoding="utf-8"))}
        assert {(TIC.upper(), "1765s"), (T2.upper(), "1765s")} <= groups, groups
        summary = {r["tic"] for r in csv.DictReader((P / "prehled/orbity/souhrn_orbit.csv").open(encoding="utf-8"))}
        assert {TIC, T2} <= {knihovna.tic_name(t) for t in summary}, summary
        # nothing left to do → nothing is rewritten
        done = snapshot(two)
        out = run(complete(P, t2), env, 900)
        assert snapshot(two) == done and "Analýza 1/" not in out and "Orbitální fit:" not in out, out[-2000:]
        # the first star: the new triage covers its newer analysis → it is a candidate with an outdated orbit
        first = state(P, TIC)
        assert first["next"] == "fit", first
        out = run(complete(P, tics), env, 1800)
        first = state(P, TIC)
        assert first["next"] == "rate" and not first["issues"], (first, out[-3000:])
        assert snapshot(two) == done, "refitting one star changed another star"
        # remove and restore
        moved, dest = knihovna.remove_stars(P, [T2])
        assert moved == [T2] and not two.exists() and (dest / T2 / "orbita").is_dir()
        assert [r["tic"] for r in csv.DictReader((P / "prehled/hvezdy.csv").open(encoding="utf-8"))] == [TIC]
        restored, skipped = knihovna.restore_stars(P)
        assert restored == [T2] and not skipped and snapshot(two) == done and not list((P / "odebrane").iterdir())
        # b) project linked to an old project: the decision imported from the old review is older than
        #    the re-analysis of step 4 → the star asks for a new look; after it, the orbit is refitted
        old = Path(shutil.move(str(old), str(disk / old.name)))
        before = snapshot(old)
        linked = state(R, TIC)
        assert linked["next"] == "review" and "rozhodnutí revize je starší" in linked["issues"], linked
        db = sqlite3.connect(R / "prehled/revize/revize.sqlite3")
        try:
            with db:
                db.execute("UPDATE reviews SET updated=? WHERE id=?", (__import__("datetime").datetime.now().astimezone().isoformat(), key))
        finally:
            db.close()
        linked = state(R, TIC)
        assert linked["next"] == "fit" and "orbita je ze starší analýzy" in linked["issues"], linked
        out = run(complete(R, tics), env, 1800)
        linked = state(R, TIC)
        assert linked["next"] == "rate" and not linked["issues"], (linked, out[-3000:])
        assert snapshot(old) == before, "dopočítat wrote into the old project"
        # manual rating of the fit (Results page) → the star is done, the summary carries the rating
        fitted = [r for r in knihovna.read_csv(R / "prehled/orbity/souhrn_orbit.csv") if r.get("status") != "not_fitted"]
        key = knihovna.fit_key(fitted[-1]["tic"], fitted[-1]["cadence"], fitted[-1]["result_folder"])
        knihovna.save_rating(knihovna.ratings_file(R), key, "dobry", "pěkná orbita")
        knihovna.apply_ratings(R)
        assert state(R, TIC)["next"] == "done" and state(R, TIC)["fit_rating"] == "dobrý"
        good = knihovna.read_csv(R / "prehled/orbity/souhrn_orbit_dobre.csv")
        assert [r["result_folder"] for r in good] == [fitted[-1]["result_folder"]] and good[0]["hodnoceni"] == "dobrý", good
        knihovna.rebuild_overview(R)        # a later job keeps the rating in the summary
        assert "dobrý" in {r["hodnoceni"] for r in knihovna.read_csv(R / "prehled/orbity/souhrn_orbit.csv")}
        assert snapshot(old) == before
        print("[5] robustness: next step and outdated steps per star (new and linked project); dopočítat runs only the missing steps of the chosen star, other stars untouched; remove/restore; manual rating of fits")
    print("Knihovna hvězd: nový projekt, archivace, import starého projektu a odolnost ověřeny.")


if __name__ == "__main__":
    main()
