"""Graf naměřených zpoždění (primka_a_orbita.py): body se neposouvají, přímka + orbita dá stejné χ² jako fit, sklon odpovídá
vložené změně frekvence, konkurenční periody se kreslí jen, když je data nevylučují, a aktuálnost hlídá fit, kontrola i vzhled.
"""
import contextlib
import io
import json
from pathlib import Path
import sys
import tempfile

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "engines"))
sys.path.insert(0, str(HERE))
import fittovani_orbit_kompaktni as F   # noqa: E402
import klasifikace_dvojhvezd as K       # noqa: E402
import knihovna                         # noqa: E402
import primka_a_orbita as L             # noqa: E402
import profil_periody as R              # noqa: E402
import styl_grafu                       # noqa: E402
from check_perioda import ARGS, make, payload_of   # noqa: E402


def main():
    spans = (("120s", 1500, 1900, 9.), ("600s", 1960, 2400, 13.))
    data = make(np.array([161., 100., .34, 1.2, 1510.]), spans, noise=1.)
    with contextlib.redirect_stdout(io.StringIO()):
        fit = F.fit_orbit(data, ARGS)
    payload = payload_of(fit, data)
    orbit = tuple(payload["parameters"][k]["value"] for k in ("P_orb_days", "a1_sini_c_s", "e", "omega_rad", "T0_days"))
    s = L.solution(F, data, True, orbit)
    assert np.isclose(s["chi2"], fit.chi2, rtol=1e-6), (s["chi2"], fit.chi2)
    truth = [.12 - .2 * c + .03 * j for c in range(2) for j in range(2)]        # sklony vložené v make()
    order = [data.modes.index(f"{c}:F{j}") for c in ("120s", "600s") for j in (1, 2)]
    assert np.allclose(np.array(s["slope"])[order], truth, atol=.01), (np.array(s["slope"])[order], truth)
    print("[1] line + orbit reproduces the fit χ²; slopes of the lines are recovered")

    groups = [dict(rows=[dict(series="120s:F1"), dict(series="600s:F1")]), dict(rows=[dict(series="600s:F2"), dict(series="x:F9")])]
    assert [[data.modes[i] for i in g] for g in L.pulsations(data, groups)] == [["120s:F1", "600s:F1"], ["600s:F2"], ["120s:F2"]]
    row = lambda P, d, rel="", inside=True: dict(P=P, x=80., e=.1, omega=1., T0=1510., chi2=fit.chi2 + d, delta_chi2=d, in_range=inside, relation=rel, cycles=900 / P, flags=[])
    saved = lambda *m, red=1.: dict(P_fit=161., reduced_chi2=red, range_fit=[20., 450.], minima=[row(161, 0, "uložená perioda"), *m])
    assert L.alternatives(saved()) == [] and L.alternatives(saved(row(300, 40))) == []
    assert [m["P"] for m in L.alternatives(saved(row(300, 4), row(90, 40), row(800, -30, inside=False)))] == [800, 300]
    print("[2] series grouped by pulsation; only periods the data cannot exclude are drawn")

    with tempfile.TemporaryDirectory(prefix="taufit_primka_") as name:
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
        before, original, tau = (folder / "fit_result.json").read_bytes(), knihovna.load_fit_data, data.tau.copy()
        knihovna.load_fit_data = lambda f, star: (F, payload, ARGS, data, True)
        star = [dict(tic="TIC_5", data="synthetic", analysis="synthetic", orbits=1)]
        try:
            meta = L.run_star(P, "5", star_rows=star)
            out = L.result_dir(P)
            assert {p.name for p in out.iterdir()} == {"TIC_5.json", "TIC_5.png"} and not meta["periods"] and len(meta["lines"]) == 4
            line = next(r for r in meta["lines"] if r["series"] == "120s:F1")
            assert np.isclose(line["delta_f"], -line["slope"] * line["frequency"] / 86400) and abs(line["slope"] - .12) < .01
            assert L.current(P, "TIC_5", "abc")["stamp"] == meta["stamp"] and L.current(P, "TIC_5", "jiny") is None
            assert L.current(P, "TIC_5", "abc", styl_grafu.Style(dict(delay="min"))) is None
            # po kontrole periody je graf zastaralý; nový přidá srovnání period, a když konkurent zmizí, srovnání se smaže
            R.result_dir(P).mkdir(parents=True)
            store = lambda s, when: (R.result_dir(P) / "TIC_5.json").write_text(json.dumps(dict(s, fit_key="abc", created=when)), encoding="utf-8")
            store(saved(row(300, 4)), "1")
            assert L.current(P, "TIC_5", "abc") is None and L.run_star(P, "5", star_rows=star)["periods"] and (out / "TIC_5_periody.png").is_file()
            store(saved(), "2")
            assert not L.run_star(P, "5", star_rows=star)["periods"] and not (out / "TIC_5_periody.png").exists()
        finally:
            knihovna.load_fit_data = original
        assert (folder / "fit_result.json").read_bytes() == before and np.array_equal(tau, data.tau)
        from PIL import Image
        assert "taufit" in " ".join(Image.open(out / "TIC_5.png").text.values()).lower()
    assert K.classification_dir(P) == out.parent
    print("[3] project run: only its own folder, fit and delays untouched, outdated after a new fit, period check or plot settings")
    print("Graf naměřených zpoždění ověřen.")


if __name__ == "__main__":
    main()
