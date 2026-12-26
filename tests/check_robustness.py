"""Regrese RC. Všechny zápisy směřují do dočasného projektu."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import json
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import taufit as app
import knihovna as lib
import klasifikace_dvojhvezd as K
import kalibrace_mc as mc
import statistika_vzorku as stats
import prohlizet_orbity as gallery


class Robustness(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()

    def test_manual(self):
        with ThreadPoolExecutor(max_workers=5) as pool:
            list(pool.map(lambda i: K.save_verdict(self.root, i, "C", f"Důvod {i}"), range(1, 21)))
        self.assertEqual(len(K.load_verdicts(self.root)), 20)
        for file, save in [(K.verdicts_path(self.root), lambda: K.save_verdict(self.root, 22, "B", "ok")),
                           (lib.ratings_file(self.root), lambda: lib.save_rating(lib.ratings_file(self.root), "TIC_1/120s/fit_a", "dobry"))]:
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_bytes(b"tic,wrong\nTIC_1,B\n")
            with self.assertRaises(ValueError):
                save()
            self.assertEqual(file.read_bytes(), b"tic,wrong\nTIC_1,B\n")

    def test_damaged_manual_files_are_reported_not_fatal(self):
        """Vadný řádek: přehled se ukáže s varováním, zápis/export/statistika se zastaví, soubor zůstane."""
        K.save_verdict(self.root, 5, "B", "dobrý fit")
        path = K.verdicts_path(self.root)
        text = path.read_text(encoding="utf-8") + "TIC_6,Z,x,y,z,v,n,f\nnení TIC,B,,,,,,\n"
        path.write_text(text, encoding="utf-8")
        (self.root / "hvezdy" / "TIC_5").mkdir(parents=True)
        data = K.classify_project(self.root, [{"tic": "TIC_5"}])
        self.assertEqual(data["rows"][0]["final"], "B")                 # platný verdikt se použil
        self.assertEqual(len(data["problems"]), 2, data["problems"])
        with self.assertRaises(ValueError):
            K.export(self.root, [{"tic": "TIC_5"}])
        with self.assertRaises(ValueError):
            K.save_verdict(self.root, 7, "C", "důvod")
        self.assertEqual(path.read_text(encoding="utf-8"), text)
        with self.assertRaises(ValueError):
            stats.run(self.root, log=lambda m: None)
        # poškozená hlavička hodnocení: seznam hvězd i galerie dál fungují, uložení hodnocení se zastaví
        rating = lib.ratings_file(self.root)
        rating.parent.mkdir(parents=True, exist_ok=True)
        rating.write_text("tic,cadence,fit,hodnoceni\nTIC_5,120s,fit_a,dobry\n", encoding="utf-8")
        problems = []
        self.assertEqual(list(lib.load_ratings(rating, problems)), ["TIC_5/120s/fit_a"])
        self.assertTrue(problems)
        lib.star_status(self.root)
        self.assertIn("Hodnocení fitů", app.with_ratings({"items": []}, rating)["issues"][0])
        with self.assertRaises(ValueError):
            lib.save_rating(rating, "TIC_5/120s/fit_a", "spatny")

    def test_rejected_measurements_file(self):
        import fittovani_orbit_kompaktni as F
        from types import SimpleNamespace
        data = SimpleNamespace(rejected=[
            dict(mode="F1", segment="s1", t_mid_btjd=10, rejection_reason="mode_not_selected"),
            dict(mode="F1", segment="s2", t_mid_btjd=20, rejection_reason="mode_not_selected"),
            dict(mode="F2", segment="s3", t_start_btjd=25, t_mid_btjd=30, t_end_btjd=35, rejection_reason="low_segment_coverage;phase_outside_safe_wrapped_interval"),
            dict(source_cadence="200s", source_mode="F3", source_segment="x", t_mid_btjd=40,
                 rejection_reason="joint_overlap_prefer_shorter_cadence", overlap_with="120s:s9")],
            joint_info=dict(sources=[dict(cadence="2min", cadence_s=120.0, status="used", used_segments=5, used_modes=["F2"]),
                                     dict(cadence="200s", cadence_s=200.0, status="no_nonoverlapping_data_with_enough_segments",
                                          used_segments=0, excluded_overlap_segments=1)]))
        F.save_rejections(self.root, data, dict(cadence="2min"))
        import csv as _csv
        with (self.root / "vyrazena_pm.csv").open(encoding="utf-8-sig") as f:
            rows = {r["mode"]: r for r in _csv.DictReader(f)}
        self.assertEqual(len(rows), 3)
        self.assertEqual(rows["F1"]["segment"], "all 2 segments")
        self.assertIn("low data coverage", rows["F2"]["reason"])
        self.assertEqual((rows["F3"]["cadence"], rows["F3"]["overlaps_with"]), ("200s", "120s:s9"))
        with (self.root / "kontrola_kadenci.csv").open(encoding="utf-8-sig") as f:
            cad = list(_csv.DictReader(f))
        self.assertEqual([c["used_segments"] for c in cad], ["5", "0"])

    def test_time_estimate(self):
        rows = [dict(seconds="30"), dict(seconds="50"), dict(seconds="")]
        self.assertEqual(mc.mean_seconds(rows), 40)
        import citlivost_obecna as C
        self.assertEqual(C.mean_seconds(rows), 40)
        self.assertIsNone(C.mean_seconds([]))

    def test_disk(self):
        original = self.root / "table.csv"
        original.write_bytes(b"old")
        with patch.object(lib.os, "replace", side_effect=OSError("disk")):
            with self.assertRaises(OSError):
                lib.write_csv(original, [{"tic": "TIC_1"}])
        self.assertEqual(original.read_bytes(), b"old")
        self.assertEqual(list(self.root.iterdir()), [original])
        with patch.object(lib, "stamp", return_value="same"):
            a, _ = K.export(self.root, [])
            b, _ = K.export(self.root, [])
        self.assertNotEqual(a, b)

    def test_cache(self):
        file = app.StarCache._file(self.root)
        file.parent.mkdir()
        file.write_text('[{"tic":"TIC_222"}]')
        (self.root / "hvezdy" / "TIC_111").mkdir(parents=True)
        self.assertEqual([r["tic"] for r in app.ClassCache.get(self.root)["rows"]], ["TIC_111"])
        (self.root / "hvezdy" / "TIC_112").mkdir()
        app.StarCache.get(self.root, force=True)
        self.assertEqual(len(app.ClassCache.get(self.root)["rows"]), 2)

    def test_rules(self):
        for bad in [{"B": None}, {"A": {"x_snr_min": "1"}}, {"modes": {"min_segments": 1.5}},
                    {"orbit": {"phase_gap_max": 1.1}}, {"B": {"independent_modes_min": 3}}]:
            with self.assertRaises(ValueError):
                K.save_rules(self.root, bad)
        path = K.rules_path(self.root)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("{")
        with self.assertRaises(ValueError):
            K.load_rules(self.root)

    def test_models(self):
        payload = dict(n_measurements=110, chi2=400, diagnostics=dict(null_ephemeris_chi2=800, n_parameters=10))
        fit = K.model_comparison(payload)
        self.assertEqual(fit["sigma_factor"], 2)
        self.assertEqual(fit["delta_aic_scaled"], 90)
        for n in (10, 9, -1, "110", None):
            self.assertFalse(K.model_comparison(dict(payload, n_measurements=n))["available"])
        payload["chi2"] = 20
        self.assertEqual(K.model_comparison(payload)["sigma_factor"], 1)

    def test_loo(self):
        prev = dict(stable=True, groups=[dict(series=["F1"], scale=1, sigma_scale=.1, delta_P_sigma=1,
                                                delta_x_sigma=1, delta_chi2_pred=10)])
        groups = [dict(id="P1", rows=[dict(series="F1", combination="", supports=True)])]
        self.assertTrue(K.current_loo(prev, groups, K.DEFAULT_RULES)["stable"])
        strict = K.merge(K.DEFAULT_RULES, {"loo": {"prediction_delta_chi2_min": 11}})
        self.assertFalse(K.current_loo(prev, groups, strict)["stable"])
        self.assertIsNone(K.current_loo(prev, [], strict)["stable"])
        self.assertTrue(prev["stable"])

    def test_mc(self):
        for bad in [{"inj_periods": 0}, {"inj_e": [1.]}, {"inj_x_factors": []}, {"red_common_fraction": 1.1},
                    {"beat_ratio_min": .9, "beat_ratio_max": .1}, {"inj_periods": True}]:
            with self.assertRaises(ValueError):
                mc.validated_params(bad)
        path = self.root / "realizace.csv"
        row = dict(index=0, status="ok", delta_chi2=100, delta_bic=70, P=200, inj_P=200, inj_x=30, inj_e=.4)
        lib.write_csv(path, [row, dict(row, index=1)], mc.FIELDS)
        self.assertEqual(list(mc.read_checkpoint(path, 1, [(200, 30, .4)])), [0])
        with self.assertRaises(ValueError):
            mc.read_checkpoint(path, 1, [(200, 10, .4)])
        lib.write_csv(path, [row, row], mc.FIELDS)
        with self.assertRaises(ValueError):
            mc.read_checkpoint(path, 2)

    def test_calibration(self):
        settings = dict(fit_key="new", code="v", search={"min": 10})
        for key, n in [("old", 4), ("new", 1)]:
            p = mc.calibration_dir(self.root) / "bily" / "TIC_1" / key
            p.mkdir(parents=True)
            data = dict(tic="TIC_1", scenario="bily", run=key, fit_key=key, B=n, planned=n, settings=settings)
            (p / "souhrn.json").write_text(json.dumps(data))
            lib.write_csv(p / "realizace.csv", [dict(index=i, status="ok", delta_chi2=12, delta_bic=2, P=100)
                                               for i in range(n)], mc.FIELDS)
        rows, run = mc.white_reference(self.root, "TIC_1", settings)
        self.assertEqual((len(rows), run), (1, "new"))
        self.assertEqual(len(mc.latest_summaries(self.root, by_fit=True)), 2)

    def test_external_drive_and_broken_fit(self):
        with patch.object(gallery.os.path, "relpath", side_effect=ValueError("different drives")):
            self.assertEqual(gallery.link(self.root, self.root / "page.html"), self.root.as_uri())
        root = self.root / "hvezdy" / "TIC_1" / "orbita"
        fit = root / "TIC_1" / "120s" / "fit_one"
        fit.mkdir(parents=True)
        (fit / "fit_result.json").write_text('{"parameters":{},"diagnostics":"invalid"}')
        lib.write_csv(root / "souhrn_orbit.csv", [dict(tic="TIC_1", cadence="120s", result_folder=str(fit))])
        row = K.classify_project(self.root, [{"tic": "TIC_1", "orbits": 1}])["rows"][0]
        self.assertEqual(row["proposal"], "N")
        self.assertTrue(row["warnings"])

    def test_segment_limit(self):
        payload = dict(parameters={"P_orb_days": {"value": 100}, "a1_sini_c_s": {"value": 4}}, diagnostics={})

        def check(limit):
            rules = K.merge(K.DEFAULT_RULES, {"orbit": {"segment_fraction_max": limit}})
            q = K.orbit_quality(payload, {}, rules)
            return next(c["vysledek"] for c in q["checks"] if c["id"] == "segments")

        self.assertEqual(check(.05), K.UNKNOWN)
        payload["diagnostics"]["maximum_segment_days"] = 7
        self.assertEqual(check(.05), K.NO)
        self.assertEqual(check(.07), K.YES)
        self.assertEqual(check(.1), K.YES)

    def test_times(self):
        r = dict(mode="F1", t_start_btjd=0, t_mid_btjd=1, t_end_btjd=2, y=4, s=.2)
        result = stats.series([r, dict(r, t_end_btjd=-1)], "F1", "y", "s")
        self.assertEqual(result[3].tolist(), [0.])


if __name__ == "__main__":
    unittest.main()
