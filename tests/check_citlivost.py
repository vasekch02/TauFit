"""Obecná citlivost metody (umělá data, bezrozměrné Q = x·√(N/2)/σ_τ a P/T):
šablony pozorování ze vzorku, opakovatelnost realizací (i se 2 pracovníky ve „spawn“), silná orbita se najde se
správnou periodou a slabá ne, práh Q₉₀ s interpolací, limit hvězdy x₉₀ = Q₉₀·σ_τ,ef/√(N/2) (i s přeškálováním
chyb), vlastnosti dat kadence a celý běh v projektu knihovny včetně pokračování. Rychlejší hledání než výchozí.
"""
from concurrent.futures import ProcessPoolExecutor
import csv, json, math, multiprocessing, sys, tempfile
from pathlib import Path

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


def main():
    # 1) šablony: souvislé pokrytí, bloky bez překryvu, pokrytí podle kvartilů vzorku, náhrada bez vzorku
    segs = C.layout(700, 10, 1.0)
    assert len(segs) == 70 and all(b[0] == a[1] for a, b in zip(segs, segs[1:]))
    segs = C.layout(700, 10, 0.25)
    assert abs(len(segs) * 10 - 175) <= 10 and all(b[0] >= a[1] - 1e-9 for a, b in zip(segs, segs[1:])) and segs[-1][1] <= 700 + 1e-6
    sample = [dict(status="ok", span_d=s, segment_d=10.0, n_modes=3, coverage=c) for s, c in
              ((690, 1.0), (720, 0.9), (705, 0.5), (700, 0.45), (710, 0.2), (695, 0.25)) ] + [dict(status="nelze")]
    tpls = C.templates_from_sample(sample, dict(C.DEFAULTS))
    assert {t["baseline_d"] for t in tpls} == {700.0} and {t["modes"] for t in tpls} == {3}
    assert len(tpls) == 3 and tpls[0]["coverage"] > tpls[-1]["coverage"], [t["coverage"] for t in tpls]
    covs = [t["coverage"] for t in C.templates_from_sample([], dict(C.DEFAULTS))]
    assert covs[:2] == [1.0, 0.5] and abs(covs[2] - 0.25) <= 0.02, covs
    # šablona nemá méně segmentů, než fit potřebuje (12); stejné pokrytí po zaokrouhlení se nezdvojí
    few = C.templates_from_sample([], dict(C.DEFAULTS, baseline_d=400, segment_d=10, coverages=[1.0, 0.25, 0.2]))
    assert [t["n_segments"] for t in few] == [40, 12] and few[1]["coverage"] == 0.3
    print("[1] templates: contiguous and block layouts, coverage quartiles of the sample, fallback")

    # 2) realizace: stejné semínko → stejné číslo; silná orbita nalezena se správnou periodou, slabá ne
    p = dict(C.DEFAULTS)
    tpl = C.templates_from_sample([], dict(p, baseline_d=400, segment_d=10, modes=2, coverages=[1.0]))
    cells = [(0, 40.0, 0.15, 0.0, 0), (0, 0.5, 0.15, 0.0, 0), (0, 40.0, 0.15, 0.0, 1)]
    args = fast_args()
    state = (F, tpl, cells, args, 7, p)
    strong, again, weak = C.realization(state, 0), C.realization(state, 0), C.realization(state, 1)
    assert strong["status"] == "ok" and strong["delta_chi2"] == again["delta_chi2"], (strong, again)
    assert strong["delta_bic"] > 100 and abs(strong["P"] - strong["inj_P"]) <= 0.05 * strong["inj_P"], strong
    assert math.isclose(strong["inj_x"], 40.0 * strong["sigma_ref"] / math.sqrt(strong["N"] / 2))
    assert strong["delta_chi2"] > 0.5 * 40.0 ** 2, "očekávané Δχ² ≈ Q²"
    assert weak["status"] == "failed" or weak["delta_bic"] < 6, weak
    with ProcessPoolExecutor(max_workers=2, initializer=C._init, initargs=((F.__name__,) + state[1:],),
                             mp_context=multiprocessing.get_context("spawn")) as pool:
        par = list(pool.map(C._work, [0, 2]))
    assert par[0]["delta_chi2"] == strong["delta_chi2"] and par[1]["delta_chi2"] != strong["delta_chi2"]
    print("[2] realizations: reproducible (also 2 spawned workers), Q = 40 found with the right period, Q = 0.5 not")

    # 3) práh Q90: interpolace v log Q, monotonizace, příznaky; neúspěšné hledání = nenalezeno
    rows = []
    for Q, hits in ((2, 0), (4, 2), (8, 9), (16, 10)):
        for i in range(10):
            rows.append(dict(template="t", Q=Q, PT=0.2, e=0.0, status="ok" if i < 9 or hits == 10 else "failed",
                             delta_bic=50 if i < hits else 0, P=100, inj_P=100))
    m = C.detection_map(rows, 6.0, 0.05)
    assert [c["detection"] for c in m] == [0.0, 0.2, 0.9, 1.0] and m[2]["failed"] == 1
    q, flag = C.threshold_q(m, 0.9)
    assert flag == "" and math.isclose(q, 8.0), q
    q, flag = C.threshold_q(m, 0.5)
    assert 4 < q < 8 and flag == ""
    assert C.threshold_q([dict(Q=3, detection=0.95)], 0.9) == (3, "≤")
    assert C.threshold_q([dict(Q=3, detection=0.1), dict(Q=9, detection=0.4)], 0.9) == (9, ">")
    qtab = [dict(template="t", e=0.0, PT=0.1, Q90=6.0, Q90_flag=""), dict(template="t", e=0.0, PT=0.4, Q90=12.0, Q90_flag="")]
    q, _ = C.q_at(qtab, "t", 0.2)
    assert math.isclose(q, 6.0 * 2 ** 0.5, rel_tol=1e-9) and C.q_at(qtab, "t", 0.5) == (None, "")
    print("[3] Q90 threshold: log interpolation, flags, failures count as not found; Q90 between grid points")

    # 4) limit hvězdy: x90 = Q90 · σ_τ,ef / √(N/2); s přeškálováním σ × √χ²_red (z fitu, jinak H0)
    templates = [dict(id="t", coverage=1.0), dict(id="u", coverage=0.25)]
    qtab2 = qtab + [dict(template="u", e=0.0, PT=x, Q90=20.0, Q90_flag="") for x in (0.1, 0.4)]
    pp = dict(C.DEFAULTS, pt_grid=[0.1, 0.4])
    star = dict(status="ok", tic="TIC_1", cadence="120s", N=200, n_segments=100, n_modes=2, span_d=1000.0, segment_d=10.0,
                coverage=0.9, sigma_med_s=10.0, chi2_red_H0=4.0)
    lim = C.star_limits([star], templates, qtab2, pp, {}, rescale=False)[0]
    assert lim["sablona"] == "t" and math.isclose(float(lim["x90_s_PT_0.1"]), 6.0 * 10 / math.sqrt(100), rel_tol=1e-3)
    assert lim["x90_s_P_200d"] != "" and lim["x90_s_P_50d"] == ""          # P/T = 0,05 je mimo mřížku
    lim = C.star_limits([star], templates, qtab2, pp, {"TIC_1": dict(final="D", chi2_red_1=None)}, rescale=True)[0]
    assert math.isclose(lim["faktor_chyb"], 2.0) and math.isclose(float(lim["x90_s_PT_0.1"]), 12.0, rel_tol=1e-3) and lim["trida"] == "D"
    gappy = dict(star, coverage=0.2)
    assert C.star_limits([gappy], templates, qtab2, pp, {}, rescale=False)[0]["sablona"] == "u"
    two = C.best_per_star([dict(lim, kadence="a", sigma_tau_ef_s=5.0, N=100), dict(lim, kadence="b", sigma_tau_ef_s=5.0, N=400)])
    assert len(two) == 1 and two[0]["kadence"] == "b"
    print("[4] star limits: x90 = Q90·σ/√(N/2), rescaled errors, nearest coverage template, most sensitive cadence")

    # 5) celý běh v knihovně: vlastnosti dat kadence (stejný výběr módů jako fit), výstupy, pokračování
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
            assert scanned[0]["status"] == "ok" and scanned[0]["N"] == len(demo.rows) and scanned[0]["n_modes"] == 3
            assert 0 < scanned[0]["coverage"] < 1 and math.isclose(scanned[0]["span_d"], demo.span)
            params = dict(q_grid=[0.5, 40.0], pt_grid=[0.15], e_grid=[0.0], reps=1, coverages=[1.0], modes=2,
                          baseline_d=400, segment_d=10, search=FAST)
            s = C.run(P, params, seed=3, workers=1, log=lambda m: None)
            assert s["complete"] and s["done"] == 2 and s["sample"]["hvezd"] == 1, s
            folder = Path(s["folder"])
            for f in ("souhrn.json", "realizace.csv", "mapa_detekce.csv", "prahy_Q.csv", "limity_hvezd.csv", "vlastnosti_dat.csv",
                      "mapa_detekce.png", "limity.png"):
                assert (folder / f).is_file(), f
            q = next(r for r in s["q_table"] if r["e"] == 0.0)
            assert q["Q90"] is not None and q["Q90_flag"] in ("", "≤"), q
            limits = list(csv.DictReader((folder / "limity_hvezd.csv").open(encoding="utf-8")))
            assert limits[0]["tic"] == "TIC_5" and limits[0]["x90_s_PT_0.15"], limits
            latest, _ = C.latest(P)
            assert latest["run"] == s["run"]
            again = C.run(P, params, seed=3, workers=1, log=lambda m: None)      # vše hotové → jen přepočet limitů
            assert again["run"] == s["run"] and again["done"] == 2 and again["seconds_per_realization"] is None
            rows = list(csv.DictReader((folder / "realizace.csv").open(encoding="utf-8")))
            assert len(rows) == 2
            pilot = C.run(P, dict(params, reps=2), seed=3, workers=1, pilot=1, log=lambda m: None)
            assert pilot["run"] != s["run"] and pilot["done"] == 1 and not pilot["complete"]
    finally:
        F.load_pipeline = original
    print("[5] project run: data properties per cadence, outputs and figures, resume without recomputation, pilot")
    print("Obecná citlivost metody ověřena.")


if __name__ == "__main__":
    main()
