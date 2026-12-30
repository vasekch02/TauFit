"""Obecná citlivost metody (umělá data, bezrozměrné Q = x·√(½Σ1/σ²) a P/T): šablony a náhodné mezery, vkládají se jen
periody, které hledání prochází, opakovatelnost realizací (i se 2 pracovníky ve „spawn“ a při zvýšení počtu opakování),
silná orbita se najde se správnou periodou, slabá a žádná ne, práh Q₉₀ z křivky úspěšnosti, převod na hvězdy a celý
běh v projektu knihovny včetně pokračování. Rychlejší hledání než výchozí.
"""
from concurrent.futures import ProcessPoolExecutor
import csv, json, math, multiprocessing, sys, tempfile
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "engines"))
import citlivost_obecna as C            # noqa: E402
import fittovani_orbit_kompaktni as F   # noqa: E402
import knihovna                         # noqa: E402

FAST = dict(starts_per_period=1, period_peaks=2)


def fast_args():
    _, args = C.fit_args(12)
    for k, v in FAST.items():
        setattr(args, k, v)
    return args


def prepared(p, args):
    tpls = C.make_templates([], p)
    for t in tpls:
        t["P_min"], t["P_max"], t["bins"] = C.searched_bins(F, t, args, p)
    return tpls


def main():
    args = fast_args()
    # 1) šablony a mezery: souvislé pokrytí, náhodné bloky bez překryvu přes celou základnu, mediány vzorku, náhrada
    segs = C.layout(700, 10, 70, np.random.default_rng(1))
    assert len(segs) == 70 and all(math.isclose(b[0], a[1]) for a, b in zip(segs, segs[1:]))
    seen = set()
    for seed in range(20):
        segs = C.layout(800, 10, 20, np.random.default_rng(seed))
        assert len(segs) == 20 and segs[0][0] == 0 and math.isclose(segs[-1][1], 800) and all(b[0] >= a[1] - 1e-9 for a, b in zip(segs, segs[1:]))
        seen.add(tuple(round(a, 3) for a, _ in segs))
    assert len(seen) == 20, "mezery mají být v každé realizaci jiné"
    sample = [dict(status="ok", span_d=s, segment_d=10.0, n_modes=3, coverage=c) for s, c in
              ((690, 1.0), (720, 0.9), (705, 0.5), (700, 0.45), (710, 0.2), (695, 0.25))] + [dict(status="nelze")]
    tpls = C.make_templates(sample, dict(C.DEFAULTS, shape="sample"))
    assert {t["baseline_d"] for t in tpls} == {700.0} and {t["modes"] for t in tpls} == {3} and len(tpls) == 3
    general = C.make_templates(sample, dict(C.DEFAULTS))                        # obecný tvar na vzorku nezávisí
    assert [t["coverage"] for t in general] == [0.75, 0.5, 0.25] and general[0]["baseline_d"] == 800 and general == C.make_templates([], dict(C.DEFAULTS))
    few = C.make_templates([], dict(C.DEFAULTS, baseline_d=400, segment_d=10, coverages=[1.0, 0.25, 0.2]))
    assert [t["n_segments"] for t in few] == [40, 12] and few[1]["coverage"] == 0.3        # fit potřebuje aspoň 12
    print("[1] templates: random gaps over the whole baseline, general shape independent of the sample")

    # 2) periody: jen část P/T, kterou hledání prochází; T = 400 d a segment 11 d → 44–195 d
    p = dict(C.DEFAULTS, pt_edges=[0.03, 0.06, 0.1, 0.17, 0.28, 0.45, 0.8], baseline_d=400, segment_d=11, modes=2, coverages=[0.5])
    tpl = prepared(p, args)
    assert tpl[0]["bins"] == [2, 3, 4], tpl
    state = (F, tpl, C.make_cells(tpl, p), args, 3, p)
    assert all(b in (None, 2, 3, 4) for _, _, b, _ in state[2]) and sum(b is None for _, _, b, _ in state[2]) == 5
    assert C.bin_limits([0.1, 0.17], 400, 44, 195) == (44, 68.0) and C.bin_limits([0.45, 0.8], 400, 44, 195) is None
    print("[2] injected periods stay inside the range the search really covers")

    # 3) realizace: stejný index = stejná data i po přidání opakování; silná orbita ano, slabá a žádná ne
    p = dict(C.DEFAULTS, q_grid=[0.5, 40.0], pt_edges=[0.12, 0.2], null_per_rep=1, baseline_d=400, segment_d=10, modes=2, coverages=[1.0])
    tpl = prepared(p, args)
    cells = C.make_cells(tpl, p)
    assert [(Q, b) for _, Q, b, _ in cells] == [(0.0, None), (0.5, 0), (40.0, 0)]
    state = (F, tpl, cells, args, 7, p)
    none, weak, strong, again, other = (C.realization(state, i) for i in (0, 1, 2, 2, 5))
    assert strong["status"] == "ok" and strong["delta_chi2"] == again["delta_chi2"] != other["delta_chi2"] and other["rep"] == 1
    for r in (strong, other):
        assert r["P_min"] <= r["inj_P"] <= r["P_max"] and 0.12 <= r["PT"] <= 0.2 and C.outcome(r, 6, 0.1) == (True, True), r
        assert math.isclose(r["inj_x"], 40.0 * r["sigma_ref"] / math.sqrt(r["N"] / 2))
        assert 0.6 * 1600 < r["expected_chi2"] < 1.3 * 1600 and abs(r["delta_chi2"] / r["expected_chi2"] - 1) < 0.2, r
    assert C.outcome(weak, 6, 0.1)[0] is False and C.outcome(none, 6, 0.1)[0] is False and "inj_P" not in none
    with ProcessPoolExecutor(max_workers=2, initializer=C._init, initargs=((F.__name__,) + state[1:],),
                             mp_context=multiprocessing.get_context("spawn")) as pool:
        par = list(pool.map(C._work, [2, 5]))
    assert [r["delta_chi2"] for r in par] == [strong["delta_chi2"], other["delta_chi2"]]
    print("[3] realizations: reproducible, Q = 40 found with the right period, expected Δχ² ≈ Q², Q = 0.5 and no orbit not found")

    # 4) práh Q90 z křivky úspěšnosti; příznaky; neúspěšné hledání = nenalezeno
    from scipy.stats import norm
    truth = [(Q, 4000, round(4000 * norm.cdf((Q - 7.0) / 1.2))) for Q in (4, 6, 8, 10, 12, 16)]
    t = C.threshold_q(truth, 0.9)
    want = 7.0 + 1.2 * norm.ppf(0.9)
    assert t["flag"] == "" and abs(t["q"] - want) < 0.1 and t["ci95"][0] <= want <= t["ci95"][1] and t["ci95"][1] - t["ci95"][0] < 0.4, t
    small = C.threshold_q([(Q, 10, round(k / 400)) for Q, _, k in truth], 0.9)
    assert small["ci95"][1] - small["ci95"][0] > 3 * (t["ci95"][1] - t["ci95"][0]) and small["ci95"][0] < want < small["ci95"][1], small
    assert C.threshold_q([(4, 20, 0), (8, 20, 2), (16, 20, 9)], 0.9)["flag"] == ">"
    assert C.threshold_q([(4, 40, 40), (8, 40, 40), (16, 40, 40)], 0.9)["flag"] == "≤"
    assert C.threshold_q([(4, 40, 40)], 0.9)["flag"] == "nespočteno"
    lo, hi = C.wilson(0, 150)
    assert lo == 0 and 0.02 < hi < 0.03
    rows = [dict(status="ok", delta_bic=50, P=100, inj_P=100), dict(status="ok", delta_bic=50, P=60, inj_P=100),
            dict(status="ok", delta_bic=1, P=100, inj_P=100), dict(status="failed", delta_bic="", P="", inj_P=100)]
    s = C.tally(rows, 6, 0.1)
    assert (s["n"], s["hits"], s["right"], s["failed"]) == (4, 2, 1, 1)
    print("[4] Q90 from the success curve with an interval, flags, wrong period and failed searches counted separately")

    # 5) převod na hvězdy: x90 = Q90 · σ_ef / √(N/2); s přeškálováním σ × √χ²_red (z fitu, jinak H0)
    templates = [dict(id="t", coverage=1.0), dict(id="u", coverage=0.25)]
    qtab = [dict(template="all", bin="", e=0.0, PT_min=None, PT_max=None, Q90=9.0, Q90_flag="")] + \
           [dict(template=i, bin=b, e=0.0, PT_min=lo, PT_max=hi, Q90=q, Q90_flag="") for i, q in (("t", 6.0), ("u", 20.0)) for b, (lo, hi) in enumerate(((0.08, 0.15), (0.15, 0.3)))]
    star = dict(status="ok", tic="TIC_1", cadence="120s", N=200, n_segments=100, n_modes=2, span_d=1000.0, segment_d=10.0,
                coverage=0.9, sigma_med_s=11.0, sigma_eff_s=10.0, chi2_red_H0=4.0)
    lim = C.star_limits([star], templates, qtab, {}, rescale=False)[0]
    assert lim["sablona"] == "t" and math.isclose(float(lim["x90_s_P_100d"]), 6.0, rel_tol=1e-3) and lim["x90_s_P_50d"] == "" and lim["x90_s_P_200d"] != ""
    lim = C.star_limits([star], templates, qtab, {"TIC_1": dict(final="D", chi2_red_1=None)}, rescale=True)[0]
    assert math.isclose(lim["faktor_chyb"], 2.0) and math.isclose(float(lim["x90_s_P_100d"]), 12.0, rel_tol=1e-3) and lim["trida"] == "D"
    assert C.star_limits([dict(star, coverage=0.2)], templates, qtab, {}, rescale=False)[0]["sablona"] == "u"
    two = C.best_per_star([dict(lim, kadence="a", sigma_tau_ef_s=5.0, N=100), dict(lim, kadence="b", sigma_tau_ef_s=5.0, N=400)])
    assert len(two) == 1 and two[0]["kadence"] == "b"
    print("[5] star limits: x90 = Q90·σ/√(N/2), rescaled errors, nearest coverage template, most sensitive cadence")

    # 6) celý běh: obecná simulace projekt nečte; převod na hvězdy běh jen doplní; víc opakování naváže; useknutý řádek
    demo = F.synthetic_data(3)
    original = F.load_pipeline
    F.load_pipeline = lambda folder, args, snapshot, selected_modes=None: demo
    try:
        with tempfile.TemporaryDirectory(prefix="taufit_citl_") as name:
            P = Path(name) / "knihovna"
            cad = P / "hvezdy" / "TIC_5" / "analyza" / "120s"
            cad.mkdir(parents=True)
            (cad / "pm.csv").write_text("mode\n", encoding="utf-8")
            (P / "hvezdy" / "TIC_6").mkdir(parents=True)
            scanned = C.scan_star(F, P / "hvezdy" / "TIC_5", fast_args())
            assert scanned[0]["status"] == "ok" and scanned[0]["N"] == len(demo.rows) and scanned[0]["n_modes"] == 3 and scanned[0]["sigma_eff_s"] > 0
            params = dict(q_grid=[0.5, 40.0], pt_edges=[0.12, 0.2], reps=1, null_per_rep=1, coverages=[1.0], modes=2,
                          baseline_d=400, segment_d=10, search=FAST)
            quiet = dict(seed=3, workers=1, log=lambda m: None)
            s = C.run(P, params, **quiet)
            assert s["complete"] and s["done"] == 3 and s["sample"] is None and s["classes"] == [] and not s["warnings"], s
            folder = Path(s["folder"])
            for f in ("souhrn.json", "realizace.csv", "mapa_detekce.csv", "prahy_Q.csv", "bez_orbity.csv", "krivka_detekce.png", "mapa_detekce.png", "prevod_na_sekundy.png"):
                assert (folder / f).is_file(), f
            assert not (folder / "limity_hvezd.csv").exists() and s["grafy"] == ["krivka_detekce.png", "mapa_detekce.png", "prevod_na_sekundy.png"]
            assert s["false_alarms"][0]["n"] == 1 and s["q_table"][0]["template"] == "all" and s["q_table"][0]["Q90"] is not None
            before = {r["index"]: r["delta_chi2"] for r in csv.DictReader((folder / "realizace.csv").open(encoding="utf-8"))}
            stars = C.run(P, dict(params, star_limits=True), **quiet)
            assert stars["run"] == s["run"] and stars["done"] == 3 and stars["sample"]["hvezd"] == 1 and (folder / "limity_hvezd.csv").is_file()
            with (folder / "realizace.csv").open("a", encoding="utf-8") as stream:
                stream.write("3,T400")                                             # výpadek uprostřed zápisu
            more = C.run(P, dict(params, reps=2), **quiet)
            after = {r["index"]: r["delta_chi2"] for r in csv.DictReader((folder / "realizace.csv").open(encoding="utf-8"))}
            assert more["run"] == s["run"] and more["done"] == 6 and more["complete"] and {k: after[k] for k in before} == before and len(after) == 6, after
            back = C.run(P, params, **quiet)                                       # menší počet opakování nic nezahodí
            assert back["done"] == back["planned"] == 6 and back["complete"] and C.latest(P)[0]["run"] == s["run"]
            pilot = C.run(P, dict(params, modes=1), pilot=1, **quiet)
            assert pilot["run"] != s["run"] and pilot["done"] == 1 and not pilot["complete"] and pilot["estimate_hours_left"] > 0
    finally:
        F.load_pipeline = original
    print("[6] project run: general without reading stars, optional star limits, more repetitions continue, cut line recomputed, pilot")
    print("Obecná citlivost metody ověřena.")


if __name__ == "__main__":
    main()
