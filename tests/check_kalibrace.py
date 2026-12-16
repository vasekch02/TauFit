"""Monte Carlo kalibrace: opakovatelnost se stejným semínkem (i s více pracovníky), FAP = (r+1)/(B+1) nikdy nulová,
neúspěšné realizace zvlášť, Benjaminiho–Hochbergovy q-hodnoty, kalibrace šumu syntetické fotometrie
a citlivost (vložená silná orbita se najde se správnou periodou, slabá ne). Rychlejší nastavení hledání než výchozí.
"""
from concurrent.futures import ProcessPoolExecutor
import math, sys
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "engines")); sys.path.insert(0, str(HERE))
import fittovani_orbit_kompaktni as F   # noqa: E402
import kalibrace_mc as M                # noqa: E402
import klasifikace_dvojhvezd as K       # noqa: E402

FREQS = {"F1": 15.088, "F2": 12.299, "F3": 17.020}
ARGS = F.build_parser().parse_args(["--demo", "--quiet", "--starts-per-period", "1", "--period-peaks", "2"])


def make(x_orbit=0.0, seed=42):
    rng = np.random.default_rng(seed)
    times = 1500. + np.r_[np.arange(0, 210, 10.), np.arange(360, 580, 10.), np.arange(730, 1060, 10.)]
    widths = rng.uniform(5, 9, len(times))
    truth = np.array([167.4, x_orbit, .38, 1.13, 1532.])
    rows, blocks = [], []
    for i, (t, w) in enumerate(zip(times, widths)):
        sigma = rng.uniform(3, 6, 3); corr = np.full((3, 3), .25); np.fill_diagonal(corr, 1.)
        cov = sigma[:, None] * corr * sigma[None, :]
        orbit = .5 * np.sum(F.QUAD_WEIGHTS * F.ltte_model(t + .5 * w * F.QUAD_NODES, *truth, 0.)) if x_orbit else 0.
        obs = orbit + np.array([5., -8., 12.]) + rng.multivariate_normal(np.zeros(3), cov)
        for j, m in enumerate(FREQS):
            rows.append(dict(time=float(t), tau=float(obs[j]), sigma=float(sigma[j]), mode=m, segment=f"s{i}",
                             start=float(t - w / 2), end=float(t + w / 2), frequency=FREQS[m], source=dict(amplitude=1e-3)))
        blocks.append(cov)
    data = F.TimingData(rows, blocks, []); data.initialize(); return data


def main():
    data = make()
    base = M.h0_mean(F, data, True)
    p = dict(M.DEFAULTS)
    state = (F, data, ARGS, "bily", p, 11, base, None)
    # 1) same seed + index → identical result; other index differs; parallel workers give the same numbers
    #    (realizace 1 tohoto semínka pod H0 nekonverguje ani při rychlém hledání → počítá se jako neúspěšná)
    a, b, c = M.realization(state, 0), M.realization(state, 0), M.realization(state, 2)
    failed = M.realization(state, 1)
    assert failed["status"] == "failed" and "nekonvergoval" in failed["error"]
    assert a["status"] == "ok" and a["delta_chi2"] == b["delta_chi2"] and a["delta_chi2"] != c["delta_chi2"], (a, c)
    assert a["delta_chi2"] >= -1e-6, "nejlepší orbita nemůže být horší než H0 (vnořené modely)"
    # jako v aplikaci: pracovní procesy dostanou jen název modulu (ve Windows se procesy spouštějí znovu – „spawn“)
    import multiprocessing
    with ProcessPoolExecutor(max_workers=2, initializer=M._init, initargs=(M.portable_state(state),),
                             mp_context=multiprocessing.get_context("spawn")) as pool:
        parallel = list(pool.map(M._work, [0, 2]))
    assert [r["delta_chi2"] for r in parallel] == [a["delta_chi2"], c["delta_chi2"]]
    other = M.realization((F, data, ARGS, "bily", p, 12, base, None), 0)
    assert other.get("delta_chi2") != a["delta_chi2"]
    print("[1] seed reproducibility (also with 2 workers); non-converged search counted as a failed realization")

    # 2) FAP: never zero, r counted with ≥, failed realizations separate, resolution 1/(B+1)
    rows = [dict(status="ok", delta_chi2=v) for v in (1, 2, 3, 4, 5, 6, 7, 8, 9)] + [dict(status="failed", delta_chi2="")]
    s = M.fap_summary(rows, observed=100.0)
    assert s["B"] == 9 and s["r"] == 0 and s["failed"] == 1 and math.isclose(s["FAP"], 0.1) and s["FAP"] > 0
    assert math.isclose(s["FAP_if_failed_exceed"], 2 / 11)
    assert math.isclose(s["resolution"], 0.1) and s["p_CI95"][0] == 0.0 and 0.25 < s["p_CI95"][1] < 0.35
    s = M.fap_summary(rows, observed=5.0)
    assert s["r"] == 5 and math.isclose(s["FAP"], 0.6)
    q = M.bh_qvalues([0.01, 0.04, 0.03, 0.5])
    assert [round(v, 4) for v in q] == [0.04, 0.0533, 0.0533, 0.5], q
    assert M.critical_delta_chi2([dict(status="ok", delta_chi2=v) for v in range(10)]) is None   # too few for FAP 0.001
    print("[2] FAP = (r+1)/(B+1), never zero; failed runs separate; Clopper–Pearson; BH q-values")

    # 3) synthetic photometry: with effects switched off the measured delays have the real errors
    quiet = dict(p, beat_ratio_min=0.0, beat_ratio_max=1e-12, walk_cycles_per_sqrt_day=0.0, am_depth_max=0.0)
    for scenario in ("zazneje", "vlastni"):
        tau, sig, keep, _ = M.photometric(data, np.random.default_rng(3), quiet, scenario)
        ratio = float(np.median(sig[keep] / data.sigma[keep]))
        pull = float(np.std(tau[keep] / sig[keep]))
        assert 0.9 < ratio < 1.1 and 0.85 < pull < 1.15, (scenario, ratio, pull)
    tau, sig, keep, _ = M.photometric(data, np.random.default_rng(3), dict(p, beat_ratio_min=0.2, beat_ratio_max=0.3), "zazneje")
    assert np.std(tau[keep] / data.sigma[keep]) > 3, "zázněje mají zpoždění měřitelně měnit"
    print("[3] synthetic photometry: phase errors match the real delay errors; beating changes delays")

    # 4) sensitivity: strong injected orbit found with the right period, tiny orbit not detected
    grid = [(150.0, 40.0, 0.3), (150.0, 0.2, 0.0)]
    state = (F, data, ARGS, "citlivost", p, 5, base, grid)
    rows = [M.realization(state, i) for i in range(2)]
    table = M.sensitivity_table(rows, K.DEFAULT_RULES, None, float(np.ptp(data.time)), 0.05)
    strong = next(c for c in table if c["x_s"] == 40.0); weak = next(c for c in table if c["x_s"] == 0.2)
    assert strong["detection_rate"] == 1.0 and strong["period_correct_rate"] == 1.0, table
    assert weak["detection_rate"] == 0.0, table
    print("[4] sensitivity: injected orbit x = 40 s detected with correct P, x = 0.2 s not detected")
    print("Monte Carlo kalibrace ověřena.")


if __name__ == "__main__":
    main()
