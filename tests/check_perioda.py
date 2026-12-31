"""Rozšířená kontrola periody (profil_periody.py): známá orbita je jediné minimum, nezávislý profil dá stejné χ² jako
hlavní fit, špatně určený uložený fit se pozná, delší řešení mimo původní rozsah se ukáže, ale nepovýší, dvě kadence
s vlastními posuny a trendy, vypnutý trend a běh v projektu, který fit nezmění.
"""
import contextlib
import hashlib
import io
import json
from pathlib import Path
import sys
import tempfile

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "engines"))
import fittovani_orbit_kompaktni as F   # noqa: E402
import klasifikace_dvojhvezd as K       # noqa: E402
import knihovna                         # noqa: E402
import profil_periody as R              # noqa: E402

ARGS = F.build_parser().parse_args(["--demo", "--quiet", "--starts-per-period", "1", "--period-peaks", "3"])


def make(theta, spans, noise=3., seed=1, drift=True, modes=2):
    """Dvě pulsace; každá kadence má vlastní posun a trend."""
    rng, rows, blocks = np.random.default_rng(seed), [], []
    for c, (name, a, b, w) in enumerate(spans):
        for i, t in enumerate(np.arange(a + w / 2, b, w)):
            nodes = t + w / 2 * F.QUAD_NODES
            y = .5 * np.sum(F.ltte_model(nodes, *theta, 0.) * F.QUAD_WEIGHTS)
            for j in range(modes):
                line = (60 - 50 * c + 15 * j) + (.12 - .2 * c + .03 * j) * (t - 1900) * drift
                rows.append(dict(mode=f"{name}:F{j + 1}", segment=f"{name}:{i}", time=t, start=t - w / 2, end=t + w / 2,
                                 tau=y + line + noise * rng.normal(), sigma=noise, frequency=10. + j, source_flags=[]))
            blocks.append(np.eye(modes) * noise ** 2)
    data = F.TimingData(rows, blocks)
    data.initialize()
    return data


def payload_of(fit, data):
    return dict(parameters={n: dict(value=float(v), sigma=float(e)) for n, v, e in zip(fit.parameter_names, fit.parameters, fit.errors)},
                chi2=fit.chi2, key="k", modes=data.modes, cadence="synthetic")


def main():
    theta = np.array([161., 100., .34, 1.2, 1510.])
    spans = (("120s", 1500, 1900, 9.), ("600s", 1960, 2400, 13.))
    data = make(theta, spans)
    with contextlib.redirect_stdout(io.StringIO()):
        fit = F.fit_orbit(data, ARGS)
    before = json.dumps(payload_of(fit, data), sort_keys=True)
    payload = payload_of(fit, data)
    out, profile = R.analyse(F, data, ARGS, payload)
    best = out["minima"][0]
    assert out["state"] == "jednoznačná" and best["relation"] == "uložená perioda" and abs(best["P"] - 161) < 1, out
    # projekce pomocných parametrů je přesná: stejné χ² i chyba periody jako u hlavního fitu
    assert np.isclose(out["chi2_fit"], fit.chi2, rtol=1e-6) and abs(best["delta_chi2"]) < 1e-2, (out["chi2_fit"], fit.chi2, best)
    assert np.isclose(best["sigma_P"], fit.errors[0], rtol=.02), (best["sigma_P"], fit.errors[0])
    assert np.isclose(R.Projected(F, data, True).null, fit.diagnostics["null_ephemeris_chi2"], rtol=1e-8)
    assert out["range_fit"][1] == .5 * data.span and out["range_scan"][1] == data.span and json.dumps(payload, sort_keys=True) == before
    assert np.min(profile["delta_chi2"]) > -1 and len(profile["P"]) > 200
    print("[1] known orbit in two cadences: independent profile finds the same single minimum, χ² and σP as the main fit")

    # uložený fit ve špatném minimu (alias/2P) se pozná, a to i s vypnutým trendem
    flat_args = F.build_parser().parse_args(["--demo", "--quiet", "--no-drift"])
    flat = make(theta, spans, drift=False, seed=3)
    for d, a in ((data, ARGS), (flat, flat_args)):
        proj = R.Projected(F, d, not a.no_drift)
        q, _, _ = proj.refine(proj.start(290., .3, .2), 285., 300., a.e_max)
        wrong = json.loads(before)
        for k, v in zip(("P_orb_days", "a1_sini_c_s", "e", "omega_rad", "T0_days"), (*q[:4], q[4] + d.t_ref)):
            wrong["parameters"][k]["value"] = float(v)
        o, _ = R.analyse(F, d, a, wrong)
        assert o["state"] == "lepší minimum" and abs(o["minima"][0]["P"] - 161) < 1 and "nenašel nejlepší" in o["summary"][0], o["summary"]
    print("[2] a saved fit in a wrong minimum is reported, with and without linear trends")

    # skutečná perioda delší než původní rozsah: ukázat, ale nepovýšit
    slow = make(np.array([700., 150., .5, .8, 1700.]), spans, seed=5)
    with contextlib.redirect_stdout(io.StringIO()):
        short = F.fit_orbit(slow, ARGS)
    assert short.parameters[0] <= .5 * slow.span
    o, prof = R.analyse(F, slow, ARGS, payload_of(short, slow))
    long = o["minima"][0]
    assert not long["in_range"] and long["cycles"] < 2 and {"méně než 2 oběhy", "mimo původní rozsah"} <= set(long["flags"]), long
    assert o["state"] == "nejednoznačná" and any("Není to potvrzená orbita" in t for t in o["summary"]), o["summary"]
    capped, _ = R.analyse(F, slow, ARGS, payload_of(short, slow), min_cycles=2.0)
    assert all(m["in_range"] for m in capped["minima"]) and capped["range_scan"][1] == capped["range_fit"][1]
    for bad in (5 * slow.span, float("nan")):
        try:
            R.analyse(F, slow, ARGS, payload_of(short, slow), period_max=bad)
        except ValueError:
            pass
        else:
            raise AssertionError("neplatná mez periody prošla")
    # čistě slovní pravidla: srovnatelná perioda v rozsahu a slabší konkurence při velkém rozptylu
    m = lambda P, d, inside=True, rel="": dict(P=P, delta_chi2=d, in_range=inside, relation=rel, cycles=900 / P)
    base = dict(P_fit=100., reduced_chi2=1., range_fit=[20., 450.], minima=[m(100, 0, rel="uložená perioda"), m(137, 5)])
    assert R.judge(base)["state"] == "nejednoznačná"
    assert R.judge(dict(base, minima=[base["minima"][0], m(137, 30)]))["state"] == "jednoznačná"
    assert R.judge(dict(base, reduced_chi2=9., minima=[base["minima"][0], m(137, 30)]))["state"] == "nejistá při velkém rozptylu"
    spike = R.judge(dict(base, minima=[dict(m(366, -16), flags=["na mezi výstřednosti"]), base["minima"][0]]))
    assert spike["state"] == "nejednoznačná" and "úzkým hrotem" in spike["summary"][0], spike
    q = fit.parameters[:5].copy(); q[4] -= fit.t_ref
    assert np.isclose(R.Projected(F, data, True).exact_chi2(q), fit.chi2, rtol=1e-6)
    assert R.judge(dict(base, P_fit=449.9, minima=[m(449.9, 0, rel="uložená perioda")]))["state"] == "na mezi"
    print("[3] a longer solution outside the range is shown but never promoted; verdict rules")

    # stručný závěr do seznamu: stejná perioda není konkurent, „lépe“ až zřetelně nad rozptyl, hrot jen zpochybní
    s = lambda minima, red=1., P=100.: dict(P_fit=P, reduced_chi2=red, range_fit=[20., 450.], minima=minima)
    own = m(100, 0, rel="uložená perioda")
    spiky = dict(m(366, -60), flags=["na mezi výstřednosti"])
    for saved, code, P in ((None, "none", None), (dict(minima=[]), "stale", None), (s([own]), "ok", None), (s([own, m(137, 30)]), "ok", None),
                           (s([m(101, -20, rel="uložená perioda")]), "tune", None), (s([own, m(137, 5)]), "ambiguous", 137), (s([own, m(137, -5)]), "ambiguous", 137),
                           (s([own, m(137, -20)]), "better", 137), (s([own, m(137, -20)], red=4.), "ambiguous", 137),
                           (s([m(101, -20, rel="uložená perioda"), m(137, -25)]), "ambiguous", 137),        # po doladění stejné periody je rozdíl jen 5
                           (s([own, m(137, -20), m(800, -90, inside=False)]), "longer", 800), (s([own, spiky]), "ambiguous", 366),
                           (s([own, m(137, 30)], red=9.), "uncertain", 137), (s([own], P=449.9), "bound", None)):
        d = R.digest(saved)
        assert d["code"] == code and d["P"] == P and d["label"] == R.VERDICTS[code][0], (code, d)
    assert R.digest(s([m(101, -20, rel="uložená perioda"), m(137, -25)]))["delta_chi2"] == -5

    # běh v projektu: zapíše jen vlastní složku, fit nezmění; výsledek jiného fitu je zastaralý
    with tempfile.TemporaryDirectory(prefix="taufit_per_") as name:
        P = Path(name) / "knihovna"
        folder = P / "hvezdy" / "TIC_5" / "orbita" / "TIC_5" / "synthetic" / "fit_aaaaaaaaaaaa"
        folder.mkdir(parents=True)
        payload.update(target="TIC_5", cadence="synthetic", key="abc", mode_checks=F.mode_diagnostics(data, fit), n_measurements=len(data.rows),
                       diagnostics=fit.diagnostics, reduced_chi2=fit.chi2 / fit.dof, dof=fit.dof, notes=[])
        (folder / "fit_result.json").write_text(json.dumps(payload, default=float), encoding="utf-8")
        (folder / "hotovo.json").write_text("{}", encoding="utf-8")
        (folder / "orbita.png").write_bytes(b"\x89PNG\r\n")
        knihovna.write_csv(P / "hvezdy" / "TIC_5" / "orbita" / "souhrn_orbit.csv",
                           [dict(tic="TIC_5", cadence="synthetic", status="fitted_requires_review", result_folder=str(folder))])
        digest = lambda: hashlib.sha256((folder / "fit_result.json").read_bytes()).hexdigest()
        h, original = digest(), knihovna.load_fit_data
        knihovna.load_fit_data = lambda f, s: (F, payload, ARGS, data, True)
        try:
            with contextlib.redirect_stdout(io.StringIO()):
                R.run_star(P, "5", star_rows=[dict(tic="TIC_5", data="synthetic", analysis="synthetic", orbits=1)])
                assert R.main(["--project", str(P), "--tic", "99"]) == 1               # hvězda bez fitu nezastaví dávku pádem
        finally:
            knihovna.load_fit_data = original
        dest = R.result_dir(P)
        assert {p.name for p in dest.iterdir()} == {"TIC_5.json", "TIC_5.png", "TIC_5.csv"} and digest() == h
        assert R.current(P, "TIC_5", "abc")["state"] == "jednoznačná" and "zastaralé" in R.current(P, "TIC_5", "jiny")["state"]
        assert R.current(P, "TIC_6", "abc") is None
        # seznam a export čtou hotový výsledek; nový soubor se pozná, starý fit je zastaralý
        assert R.digest_star(P, "TIC_5", "abc")["code"] == "ok" and R.digest_star(P, "TIC_5", "jiny")["code"] == "stale" and R.digest_star(P, "TIC_6", "abc")["code"] == "none"
        rows = [dict(tic="TIC_5", final="B", fit=dict(id="f", key="abc")), dict(tic="TIC_6", final="C", fit=dict(id="g", key="x")), dict(tic="TIC_7", final="D", fit=None)]
        table = R.export_rows(P, rows)
        assert [r["TIC"] for r in table] == ["TIC_5"] and table[0]["verdict"] == "unique" and set(table[0]) == set(R.EXPORT_FIELDS)
        # víc hvězd najednou: chyba jedné hvězdy se vrátí jako text a ostatní doběhnou
        got = {tic: (out, err) for tic, out, err in R.run_many([(str(P), f"TIC_{i}", 1., None, [], {}) for i in (97, 98, 99)], 2)}
        assert set(got) == {"TIC_97", "TIC_98", "TIC_99"} and all(out is None and err for out, err in got.values()), got
        from PIL import Image
        assert "taufit" in " ".join(Image.open(dest / "TIC_5.png").text.values()).lower()
    print("[4] project run: writes only its own folder, the saved fit is untouched, results of another fit are outdated")
    print("Kontrola periody ověřena.")


if __name__ == "__main__":
    main()
