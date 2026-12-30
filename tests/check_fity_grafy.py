#!/usr/bin/env python3
"""Nastavení grafů (jednotky, popisky, štítky) a historie fitů (porovnání, odebrání, vrácení, smazání, export)."""
import copy, csv, json, math, os, re, sys, tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT)); sys.path.insert(0, str(ROOT / "engines"))
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import anglicky, knihovna, kombinace, styl_grafu as S
import historie_fitu as H
import klasifikace_dvojhvezd as K
import tess_lombscargle_kompaktni as E
import fittovani_orbit_kompaktni as F


def raises(fn, text=""):
    try:
        fn()
    except ValueError as exc:
        assert text in str(exc), exc
        return
    raise AssertionError("chyba se čekala")


def settings():
    st = S.Style()
    assert (st.t(5.), st.tau(60.), st.f(2.), round(st.amp(.002, .001), 6)) == (5., 60., 2., 200.), "výchozí jednotky"
    alt = S.Style(dict(amplitude="mmag", delay="min", time="year", frequency="uhz"))
    assert math.isclose(alt.t(2451544.5 - 2457000), 2000) and alt.tau(90.) == 1.5 and math.isclose(alt.f(1.), 11.574074, rel_tol=1e-6)
    assert math.isclose(alt.amp(.001), 1.0857, rel_tol=1e-4) and alt.label("time", "time") == "Time [year]"
    assert st.amp_kind(float("nan")) == "ppm" and math.isclose(st.amp(.001), 1000.), "bez střední amplitudy se % nepoužije"
    named = S.Style(dict(labels={"delay": " O − C $x$ ", "phase": ""}, title_orbit="{tic}: {P}", title_pm="{tic}"))
    assert named.label("delay", "delay") == r"O − C \$x\$ [s]" and named.label("phase") == S.LABELS["phase"]
    assert named.heading("orbit", "d", tic="TIC 1", P="5 d") == "TIC 1: 5 d" and named.heading("pm", "d", tic="TIC 1") == "TIC 1"
    assert st.heading("pm", "d") == "d" and S.Style(dict(title=False)).heading("pm", "d") == ""
    assert S.Style(dict(app_warnings=False)).key() == st.key() != S.Style(dict(tags=False)).key(), "upozornění v aplikaci obrázek nemění"
    for bad in (dict(amplitude="x"), dict(font=99), dict(font=True), dict(font=float("nan")), dict(title="ano"), dict(labels={"x": "y"}), dict(labels={"time": 1}), dict(neznamy=1), []):
        raises(lambda: S.validate(bad))
    with tempfile.TemporaryDirectory() as tmp:
        path = S.settings_path(tmp)
        assert S.load(path) == S.DEFAULTS
        S.save(path, dict(delay="min")); assert S.load(path)["delay"] == "min"
        path.write_text("{", encoding="utf-8"); assert S.load(path) == S.DEFAULTS, "vadný soubor nesmí zastavit výpočet"


class Kept:
    """Zachytí osy obrázku těsně před uložením."""
    def __enter__(self):
        self.real = matplotlib.figure.Figure.savefig
        keep = self
        def save(fig, *args, **kwargs):
            keep.axes = [dict(x=a.get_xlabel(), y=a.get_ylabel(), title=a.get_title(loc="left"), legend=[t.get_text() for t in a.get_legend().get_texts()] if a.get_legend() else [],
                              data=[c.lines[0].get_xydata().copy() for c in a.containers if hasattr(c, "lines") and c.lines[0] is not None],
                              lines=[l.get_xydata().copy() for l in a.lines]) for a in fig.axes]
            keep.title = fig.get_suptitle()
            return keep.real(fig, *args, **kwargs)
        matplotlib.figure.Figure.savefig = save
        return self
    def __exit__(self, *a):
        matplotlib.figure.Figure.savefig = self.real


def use(**values):
    os.environ[S.ENV] = json.dumps(values)


def plots():
    rng = np.random.default_rng(1)
    amps, freqs = {"F1": .002, "F2": .001}, [10., 20.0005]
    rows = [dict(mode=m, flags="", t_start_btjd=t - 5, t_end_btjd=t + 5, t_mid_btjd=t, time_delay_wrapped_s=30. + i, sigma_time_delay_conditional_s=2.,
                 amplitude=a * (1.1 if i % 2 else .9), sigma_amplitude=a * .01, frequency_d_inv=10., sigma_frequency_d_inv=1e-4)
            for m, a in amps.items() for i, t in enumerate(np.arange(1500., 1700., 10.))]
    t = np.arange(1500., 1700., .02)
    curve = type("C", (), dict(t=t, y=.002 * np.cos(2 * np.pi * 10 * t) + .001 * np.cos(2 * np.pi * freqs[1] * t) + rng.normal(0, 1e-5, len(t))))()
    ref = dict(frequencies=freqs, coefficients=[0, 0, 0, 0, 0], epoch=1600.)
    real = E.evaluate; E.evaluate = lambda c, f, k, e: np.zeros(len(c.t))
    try:
        with tempfile.TemporaryDirectory() as tmp, Kept() as kept:
            out = Path(tmp) / "pm.png"
            use(); E.evolution_plot(rows, "pm", out, "TIC_1/120s", curve=curve, reference=ref)
            delay, change, near = kept.axes[0], kept.axes[1], kept.axes[2]
            assert "[s]" in delay["y"] and "ΔA / Ā [%]" in change["y"] and "[% of Ā]" in near["y"] and "[ppm]" not in near["y"]
            assert abs(near["lines"][0][:, 1].max() - 100) < 3, "hlavní mód má v okolí frekvence 100 % své amplitudy"
            assert np.allclose(sorted(set(np.round(change["data"][0][:, 1], 6))), [-10, 10]) and "F2 ≈ 2×F1" in kept.axes[3]["title"]
            assert anglicky.is_english_plot(out, S.Style().note("multiples")) and not anglicky.is_english_plot(out, S.Style(dict(delay="min")).note("multiples"))
            before = plt.rcParams["font.size"]
            use(delay="min", time="year", amplitude="ppm", frequency="uhz", tags=False, title=False, font=14, labels={"delay": "Moje τ"})
            E.evolution_plot(rows, "pm", out, "TIC_1/120s", curve=curve, reference=ref)
            now, amp, near = kept.axes[0], kept.axes[1], kept.axes[2]
            assert "Moje τ [min]" in now["y"] and now["x"] == "Time [year]" and np.allclose(now["data"][0][:, 1] * 60, delay["data"][0][:, 1])
            assert "Amplitude [ppm]" in amp["y"] and np.allclose(sorted(set(np.round(amp["data"][0][:, 1], 6))), [1800, 2200])
            assert "[µHz]" in near["x"] and abs(near["lines"][0][:, 1].max() - 2000) < 60 and not kept.axes[3]["title"] and not kept.title
            assert plt.rcParams["font.size"] == before and anglicky.is_english_plot(out, S.current().note("multiples"))
            stamp = out.read_bytes()
            assert E.evolution_plot(rows, "pm", out, "TIC_1/120s", curve=curve, reference=ref) and out.read_bytes() == stamp
            use(amplitude="mmag"); E.combined_evolution_plot({"pm": rows}, out, "TIC_1/120s")
            assert "[mmag]" in kept.axes[1]["y"]
            use(); E.combined_evolution_plot({"pm": rows}, out, "TIC_1/120s"); assert "[%]" in kept.axes[1]["y"]
            # graf orbity: vztahy frekvencí v legendě, stejná orbita v jiných jednotkách
            import contextlib, io
            data = F.synthetic_data(3); args = F.build_parser().parse_args(["--demo", "--quiet", "--starts-per-period", "2"])
            with contextlib.redirect_stdout(io.StringIO()):
                res = F.fit_orbit(data, args)
            use(); F.plot_fit(data, res, out, "TIC_1 / 120s", relations={"F3": "F1+F2"})
            first = kept.axes; assert "F3 ≈ F1+F2" in first[0]["legend"] and "P=" in kept.title and anglicky.is_english_plot(out, S.current().note())
            use(delay="min", time="year", frequency="uhz", tags=False, title_orbit="{tic}, P = {P}")
            F.plot_fit(data, res, out, "TIC_1 / 120s", relations={"F3": "F1+F2"})
            assert "F3" in kept.axes[0]["legend"] and kept.title == f"TIC 1, P = {res.parameters[0]:.4f} d" and "[µHz]" in kept.axes[3]["x"]
            assert np.allclose(kept.axes[0]["data"][0][:, 1] * 60, first[0]["data"][0][:, 1])
    finally:
        E.evaluate = real; os.environ.pop(S.ENV, None)
    joint = dict(series=[dict(series="120s:F3", cadence="120s", original_mode="F3"), dict(series="600s:F3", cadence="600s", original_mode="F3")])
    refs = {"120s": {"frequencies": [10., 13., 20.]}, "600s": None}
    assert kombinace.for_series(joint, "spolecne", [], refs.get) == {"120s:F3": "2×F1"} and kombinace.for_series(None, "120s", ["F1", "F3"], refs.get) == {"F3": "2×F1"}


def payload(P, modes, chi2=90., created="2026-01-01T00:00:00+00:00"):
    n = 40 * len(modes)
    return dict(target="TIC_7", cadence="120s", created_utc=created, modes=modes, n_measurements=n, n_segments=40, chi2=chi2, dof=n - 9, reduced_chi2=chi2 / (n - 9),
                parameters={"P_orb_days": dict(value=P, sigma=1.), "a1_sini_c_s": dict(value=50., sigma=2.), "e": dict(value=.1, sigma=.05)},
                diagnostics=dict(null_ephemeris_chi2=1000., n_parameters=9), arguments={}, covariance_parameter_order=[])


def history():
    with tempfile.TemporaryDirectory() as tmp:
        P = Path(tmp); star = P / "hvezdy" / "TIC_7"; orbit = star / "orbita"
        def put(root, name, data):
            folder = root / "TIC_7" / "120s" / name; folder.mkdir(parents=True)
            (folder / "fit_result.json").write_text(json.dumps(data), encoding="utf-8"); (folder / "orbita.png").write_bytes(b"\x89PNG" + name.encode()); return folder
        old = put(orbit, "fit_aaa", payload(100., ["F1", "F2", "F4"])); new = put(orbit, "fit_bbb", payload(101., ["F1", "F2"], created="2026-02-01T00:00:00+00:00"))
        knihovna.write_csv(orbit / "souhrn_orbit.csv", [dict(tic="TIC_7", cadence="120s", status="fitted", result_folder=str(new))])
        override = orbit / knihovna.REPLOTS / "TIC_7/120s/fit_aaa/orbita.png"; override.parent.mkdir(parents=True); override.write_bytes(b"\x89PNG prekresleno")
        # kontrola starého fitu se při nové nepřepíše
        loo = K.classification_dir(P) / "vynechani_modu"; loo.mkdir(parents=True)
        (loo / "TIC_7.json").write_text(json.dumps(dict(fit="TIC_7/120s/fit_aaa", summary="stabilní (předpověď potvrzena: 3)")), encoding="utf-8")
        H.keep_older(loo, "TIC_7", "TIC_7/120s/fit_aaa"); assert not (loo / "starsi").exists()
        H.keep_older(loo, "TIC_7", "TIC_7/120s/fit_bbb"); (loo / "TIC_7.json").write_text(json.dumps(dict(fit="TIC_7/120s/fit_bbb", summary="nestabilní")), encoding="utf-8")
        knihovna.save_rating(knihovna.ratings_file(P), knihovna.fit_key("TIC_7", "120s", "fit_aaa"), "dobry", "")

        d = H.history(P, "7"); a, b = d["fits"]
        assert [(f["fit"], f["state"]) for f in d["fits"]] == [("fit_bbb", "aktuální"), ("fit_aaa", "starší")] and a["compare"] is None and b["rating"] == "dobry"
        assert b["loo"].startswith("stabilní") and a["loo"] == "nestabilní"
        # výsledek starší verze u pulsace ve dvou kadencích se neukazuje jako platný; z jediné série platí dál
        fresh = (loo / "TIC_7.json").read_text(encoding="utf-8")
        for series, expected in ((["120s:F1", "600s:F1"], "zastaralé"), (["120s:F1"], "nestabilní")):
            (loo / "TIC_7.json").write_text(json.dumps(dict(fit="TIC_7/120s/fit_bbb", summary="nestabilní", version="vynechani-1", groups=[dict(series=series)])), encoding="utf-8")
            assert H.history(P, "7")["fits"][0]["loo"].startswith(expected), series
        (loo / "TIC_7.json").write_text(fresh, encoding="utf-8")
        c = b["compare"]; assert c["removed"] == ["F4"] and c["added"] == [] and c["delta_P"] == 1. and math.isclose(c["delta_P_sigma"], 1 / math.sqrt(2)) and c["ref"] == a["ref"]
        assert b["delta_bic"] == K.model_comparison(payload(100., ["F1", "F2", "F4"]))["delta_bic"]
        assert H.image_path(P, "TIC_7", b["ref"]).read_bytes().endswith(b"prekresleno")
        for ref in ("orbita:../../x/fit_a", "orbita:../fit_aaa", "odebrane:..", "x", "archiv:../120s/fit_aaa"):
            raises(lambda: H.fit_folder(P, "TIC_7", ref), "Neplatný")
        raises(lambda: H.remove(P, "TIC_7", [a["ref"]]), "Odebrat jde jen starší"); raises(lambda: H.delete(P, "TIC_7", [b["ref"]]), "Smazat jde jen"); raises(lambda: H.remove(P, "TIC_7", []))
        content = {f.name: f.read_bytes() for f in old.iterdir()}

        assert H.cleanup(P, None, dry=True)["fits"] == 1 and old.is_dir() and H.cleanup(P, ["TIC_99"])["fits"] == 0
        assert H.cleanup(P) == dict(fits=1, stars=1, problems=[]) and not old.exists() and new.is_dir() and not override.exists()
        gone = H.list_fits(P, "TIC_7")[1]; assert gone["state"] == "odebraný" and H.image_path(P, "TIC_7", gone["ref"]).read_bytes().endswith(b"prekresleno")
        assert H.restore(P, "TIC_7", [gone["ref"]]) == 1 and {f.name: f.read_bytes() for f in old.iterdir()} == content and override.is_file(), "vrácení je beze ztráty"
        assert not (star / "archiv" / H.REMOVED).exists()
        H.remove(P, "TIC_7", ["orbita:120s/fit_aaa"]); H.delete(P, "TIC_7", ["odebrane:120s/fit_aaa"])
        assert [f["fit"] for f in H.list_fits(P, "TIC_7")] == ["fit_bbb"] and not list(star.rglob("fit_aaa"))
        path, n = H.export(P); row = next(csv.DictReader(path.open(encoding="utf-8")))
        assert n == 1 and row["state_old"] == "deleted" and row["modes_removed"] == "F4" and float(row["P_d_old"]) == 100. and float(row["delta_P_d"]) == 1. and row["fit_rating_old"] == "good"
        assert row["leave_one_mode_out_old"] == "stable (prediction confirmed: 3)" and not anglicky.CZECH.search(" ".join(row)), row
        # hvězda bez aktuálního fitu: nic se neodebere
        put(orbit, "fit_ccc", payload(99., ["F1"])); (orbit / "souhrn_orbit.csv").unlink(); assert H.cleanup(P)["fits"] == 0
        # orbity čtené ze staršího projektu se nemění
        other = P / "stary"; put(other, "fit_ddd", payload(98., ["F1", "F2"]))
        import shutil; shutil.rmtree(orbit)
        knihovna.make_pointer(other, orbit)
        only = H.list_fits(P, "TIC_7"); assert [f["state"] for f in only] == [H.IMPORTED]; raises(lambda: H.remove(P, "TIC_7", [only[0]["ref"]]), "Odebrat jde jen starší")


def version():
    code = re.search(r'^VERSION = "([\d.]+)"', (ROOT / "taufit.py").read_text(encoding="utf-8"), re.M)[1]
    newest = re.search(r"^- \*\*(\d+\.\d+\.\d+)", (ROOT / "CTI_ME.md").read_text(encoding="utf-8"), re.M)[1]
    assert code == newest, f"VERSION v taufit.py ({code}) neodpovídá CTI_ME.md ({newest})"


settings(); print("[1] nastavení grafů: jednotky, popisky, uložení")
plots(); print("[2] grafy PM a orbit v různých jednotkách, násobky v legendě")
history(); print("[3] historie fitů: porovnání, odebrání, vrácení, smazání, export")
version(); print("[4] číslo verze odpovídá CTI_ME.md")
print("Nastavení grafů a historie fitů ověřeny.")
