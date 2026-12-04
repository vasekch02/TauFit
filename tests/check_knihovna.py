"""Knihovna hvězd end to end (engines only, synthetic Kepler binary on a surrogate archive).

1. new project: download → analysis → variability → automatic triage → per-star orbit fit;
   everything lands in hvezdy/TIC_…/{data,analyza,orbita} and prehled/;
2. re-analysis with other settings archives the previous analysis (nothing deleted);
3. an OLD-layout project (data/, analyza_usporna/, orbitalni_fity/, PM_grafy/revize with a
   manual decision) is imported by copying: data, analysis, orbits and the review decision
   (still current, still in the fit list), and a fit runs on the imported results.
"""
import csv, json, os, shutil, sqlite3, subprocess, sys, tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
BASE = HERE.parent
sys.path.insert(0, str(HERE)); sys.path.insert(0, str(BASE / "engines"))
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
        assert labels and all("dvojhvězda" in l for l in labels), labels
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

        # 2) re-analysis with other settings → archive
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
        run(["fittovani_orbit_kompaktni.py", "--root", str(old / "analyza_usporna"), "--out", str(old / "orbitalni_fity"),
             "--tic", str(ck.TIC), "--quiet"], env, 900)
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
    print("Knihovna hvězd: nový projekt, archivace a import starého projektu ověřeny.")


if __name__ == "__main__":
    main()
