"""Porovnání modelů a doplňky (verze 1.16):
- konstanta, přímka a polynomy vs. orbita (BIC): skutečná orbita výrazně lepší než hladké modely; čistá parabola
  (dlouhá perioda) → polynom stačí a fit orbity ustřelí k mezi (e ≈ 0,99) jako u skutečných hvězd; čistý trend →
  vyhraje přímka; fit bez trendů → přímka je společná;
- perioda z periodogramu jako druhá metoda (shoda/P/2/2P/roční alias/neshoda) a spektrální okno;
- násobky frekvencí (2–5×);
- graf PM: amplituda jako relativní změna.
"""
import contextlib, copy, io, json, math, sys, tempfile
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "engines"))
import fittovani_orbit_kompaktni as F   # noqa: E402
import klasifikace_dvojhvezd as K       # noqa: E402
import kombinace                        # noqa: E402
import porovnani_modelu as M            # noqa: E402

ARGS = F.build_parser().parse_args(["--demo", "--quiet", "--starts-per-period", "2"])


def fit(data):
    with contextlib.redirect_stdout(io.StringIO()):
        return F.fit_orbit(data, ARGS)


def main():
    rules = K.DEFAULT_RULES
    data = F.synthetic_data(3)
    res = fit(data)

    # 1) skutečná orbita: Kepler ≫ přímka i polynomy, periodogram souhlasí
    a = M.analyse(F, data, res, {"key": "x"}, ARGS, rules)
    names = [m["model"] for m in a["models"]]
    assert names == ["konstanta", "přímka", "polynom 2", "polynom 3", "polynom 4", "Kepler"], names
    assert [m["model"] for m in a["models"] if m.get("h0")] == ["přímka"] and a["models"][1]["delta_bic_vs_H0"] == 0
    assert a["kepler_vs_poly"] > 1000 and a["models"][0]["delta_bic_vs_H0"] < 0, (a["kepler_vs_poly"], a["models"][0])
    assert math.isclose(a["models"][-1]["chi2"], res.chi2, rel_tol=1e-6)
    ls = a["periodogram"]
    assert ls["relation"] == "shoda" and ls["modes_agree"] == 3 and 0 <= ls["window_at_orbit"] < .5, ls
    assert "slip" not in a and "outliers" not in a
    print("[1] real orbit: Kepler ≫ line and polynomials, LS agrees")

    # 2) parabola (perioda delší než data): polynom stačí, orbita ustřelí k mezi
    def smooth_data(curve, drift_slopes=True):
        rows = copy.deepcopy(data.rows); rng = np.random.default_rng(1)
        tref = np.mean([r["time"] for r in rows])
        for r in rows:
            r["tau"] = curve(r["time"] - tref) + rng.normal(0, r["sigma"]) + {"F1": 5, "F2": -8, "F3": 12}[r["mode"]]
        d = F.TimingData(rows, [np.diag(np.diag(blk)) for blk in data.blocks], [], [], "test"); d.initialize()
        return d
    par = smooth_data(lambda t: 3e-4 * t ** 2)
    rp = fit(par)
    c = M.analyse(F, par, rp, {"key": "x"}, ARGS, rules)
    assert c["kepler_vs_poly"] < 0 and c["best_poly"] == "polynom 2" and c["poly_vs_H0"] > 100, (c["kepler_vs_poly"], c["best_poly"])
    assert rp.parameters[2] > .9 or rp.parameters[0] > .4 * par.span, rp.parameters[:3]
    print(f"[2] parabola: polynomial wins by ΔBIC {-c['kepler_vs_poly']:.0f}; Kepler runs to P = {rp.parameters[0]:.0f} d, e = {rp.parameters[2]:.2f}")

    # 3) jen společný trend: vyhraje přímka (H0), polynom nic nepřidá; fit bez trendů → společná přímka
    lin = smooth_data(lambda t: 0.05 * t)
    rl = fit(lin)
    d = M.analyse(F, lin, rl, {"key": "x"}, ARGS, rules)
    assert d["best_poly"] == "přímka" and d["poly_vs_H0"] < 0 and d["kepler_vs_poly"] < 0, (d["best_poly"], d["poly_vs_H0"], d["kepler_vs_poly"])
    nd_args = F.build_parser().parse_args(["--demo", "--quiet", "--starts-per-period", "2", "--no-drift"])
    with contextlib.redirect_stdout(io.StringIO()):
        rn = F.fit_orbit(lin, nd_args)
    e = M.analyse(F, lin, rn, {"key": "x"}, nd_args, rules)
    rows = {m["model"]: m for m in e["models"]}
    assert rows["konstanta"].get("h0") and rows["přímka"]["k"] == rows["konstanta"]["k"] + 1 and rows["přímka"]["delta_bic_vs_H0"] > 100, rows
    # graf modelů: jen kreslí, výsledek se s ním nezmění
    import anglicky
    with tempfile.TemporaryDirectory() as folder:
        for name, (dat, fitted, arg, table) in dict(orbit=(data, res, ARGS, a), parabola=(par, rp, ARGS, c), line=(lin, rn, nd_args, e)).items():
            fits = {}
            again = M.analyse(F, dat, fitted, {"key": "x"}, arg, rules, fits)
            assert again["models"] == table["models"] and set(fits) == {m["model"] for m in table["models"]} - {"Kepler"}
            json.dumps(again)
            image = Path(folder) / f"{name}.png"
            M.plot_models(F, dat, fitted, again, fits, image, name)
            assert anglicky.is_english_plot(image) and image.stat().st_size > 30000 and len(list(Path(folder).glob("*.tmp*"))) == 0
        # dvě kadence, které se časově nepřekrývají, každá se svým posunem a trendem: křivka každého modelu
        # musí procházet svými body, tj. body − křivka = zbytky (dřív byla křivka posunutá i o stovky sekund)
        rng = np.random.default_rng(2); rows, blocks = [], []
        for cad, times, off, slope in (("600s", np.arange(2590., 2822, 12), 40, .3), ("200s", np.arange(2834., 3300, 12), -70, -.2)):
            for i, t in enumerate(times):
                for j, sg in enumerate((9., 14.)):
                    signal = F.ltte_model(np.array([t]), 330., 110., .2, 1., 2700., 0.)[0]
                    rows.append(dict(time=t, start=t - 6, end=t + 6, tau=signal + (off + slope * (t - 2900)) * (1 + .3 * j) + rng.normal(0, sg), sigma=sg,
                                     mode=f"{cad}:F{j + 1}", segment=f"{cad}_{i}", frequency=10. + j, source_flags=[]))
                blocks.append(np.diag([81., 196.]))
        two = F.TimingData(rows, blocks, [], [], "test"); two.initialize()
        r2, fits = fit(two), {}
        t2 = M.analyse(F, two, r2, {"key": "x"}, ARGS, rules, fits)
        grid = np.linspace(two.time.min(), two.time.max(), 5000)
        for model in ["Kepler", *fits]:
            points, curve, left = M.own_view(F, two, r2, model, fits, grid)
            assert np.max(np.abs(points - np.interp(two.time, grid, curve) - left)) < 1, model
        M.plot_models(F, two, r2, t2, fits, Path(folder) / "two.png", "TIC_1 / joint_200s_600s")
        assert t2["kepler_vs_poly"] > 0 and (Path(folder) / "two.png").stat().st_size > 30000
    print("[3] pure trend: the line wins; without drifts the line is a common one; every curve passes through its own points")

    # 4) vztah period a spektrální okno
    T = 1000.0
    assert M.relation(100, 100.05, T) == "shoda" and M.relation(100, 50, T) == "harmonická (P/2)"
    assert M.relation(100, 200, T) == "2P" and M.relation(100, 1 / (1 / 100 + 1 / 365.25), T) == "roční alias"
    assert M.relation(100, 60, T) == "neshoda"
    t = np.arange(0, 2000, 365.25)
    w = M.spectral_window(t, np.array([1 / 365.25, 1 / 500]))
    assert w[0] > .99 and w[1] < .5
    print("[4] period relations and spectral window")

    # 5) násobky frekvencí
    labels = kombinace.label_modes({"F1": 10.0, "F2": 13.0, "F3": 20.001, "F4": 30.0, "F5": 23.0, "F6": 50.0}, .002)
    assert labels == {"F1": "", "F2": "", "F3": "2×F1", "F4": "3×F1", "F5": "F1+F2", "F6": "5×F1"}, labels
    assert kombinace.multiple_of(26.0, [("F1", 10.0), ("F2", 13.0)], .002) == "2×F2"
    assert kombinace.from_reference({"frequencies": [10.0, 13.0, 20.001, 30.0]}) == {"F3": "2×F1", "F4": "3×F1"}
    assert kombinace.from_reference({"frequencies": [10.0, 13.0]}) == {} == kombinace.from_reference({}) == kombinace.from_reference([1])
    assert kombinace.describe({"F3": "2×F1", "F4": "3×F1"}) == "F3 ≈ 2×F1, F4 ≈ 3×F1"
    import random
    sums = {"F1": 10.0, "F2": 13.5, "F3": 23.5005, "F4": 20.0, "F5": 41.0, "F6": 3.5}
    assert kombinace.label_modes(sums, .002) == {"F1": "", "F2": "F1+F6", "F3": "F1+F2", "F4": "2×F1", "F5": "", "F6": ""}, "3,5 = 13,5 − 10 se neoznačí"
    assert [kombinace.plot_note(x) for x in ({}, {"F3": "2×F1"}, {"F3": "F1+F2"})] == ["", "multiples", "multiples+sums"]
    rng = random.Random(3)                       # stejné označení jako v klasifikaci
    for _ in range(300):
        modes = {f"F{i + 1}": round(rng.uniform(4, 40), 1) for i in range(8)}
        labels = kombinace.label_modes(modes, .002)
        for name, f in modes.items():
            assert labels[name] == K.harmonic_of(f, [(k, g) for k, g in modes.items() if k != name and g < f], .002), (name, modes)
    assert kombinace.multiple_of(None, [("F1", 1.0)], .002) == "" and kombinace.multiple_of(12.0, [("F1", 6.1)], .002) == ""
    import klasifikace_dvojhvezd as KK
    assert KK.harmonic_of(23.0, [("F1", 10.0), ("F2", 13.0)], .002) == "F1+F2"      # součty jako dřív
    print("[5] multiples of frequencies (2–5×)")

    # 6) graf PM: amplituda relativně
    import tess_lombscargle_kompaktni as E
    rows = [dict(mode=m, flags="", t_start_btjd=t - 5, t_end_btjd=t + 5, t_mid_btjd=t, time_delay_wrapped_s=0.0,
                 sigma_time_delay_conditional_s=5.0, amplitude=A * (1 + .05 * math.sin(t / 40)), sigma_amplitude=A * .01)
            for m, A in (("F1", .012), ("F2", .003)) for t in range(2800, 3100, 10)]
    with tempfile.TemporaryDirectory() as d:
        out = Path(d) / "pm.png"
        assert E.evolution_plot(rows, "pm", out, "test") and out.stat().st_size > 10000
    print("[6] PM plot with relative amplitude change")

    print("Porovnání modelů (konstanta, přímka, polynomy, orbita), periodogram, násobky frekvencí a relativní amplitudy ověřeny.")


if __name__ == "__main__":
    main()
