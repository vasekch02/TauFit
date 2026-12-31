"""Klasifikace dvojhvězd z hotových fitů (bez nového fitování).

Základ je skutečný fit fitteru na syntetických datech se známou orbitou (tři módy, korelované chyby),
jeho fit_result.json se pak upravuje na typické případy:
  1. společná orbita ve více módech, stabilní hvězda, modulace jediného módu, zázněje, dvě skupiny v protifázi,
  2. silná společná modulace s jedním hlučným módem (vysoké χ² nesmí vyloučit binaritu),
  3. χ²_red ≈ 1,2, e u horní meze, x = 143 ± 687 s, perioda na hranici, ΔBIC > 200 → nikdy automaticky A,
  4. starší fit bez diagnostik, odpojený disk, TIC ve dvou kadencích, ruční verdikt po změně prahů,
  5. znaménko ΔBIC a počty unikátních TIC v exportu.
Pak celý projekt knihovny: jen čtení při vyhodnocení, export do samostatného běhu.
"""
import copy, csv, hashlib, json, math, os, subprocess, sys, tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
ENGINES = HERE.parent / "engines"
sys.path.insert(0, str(ENGINES))
import klasifikace_dvojhvezd as K   # noqa: E402
import knihovna                      # noqa: E402

RULES = K.validate_rules(copy.deepcopy(K.DEFAULT_RULES))
FREQS = {"F1": 15.088, "F2": 12.299, "F3": 17.020}


def demo_payload(work):
    out = work / "demo"
    r = subprocess.run([sys.executable, "-X", "utf8", str(ENGINES / "fittovani_orbit_kompaktni.py"), "--demo", "--out", str(out), "--quiet"],
                       capture_output=True, text=True, encoding="utf-8", timeout=900)
    assert r.returncode == 0, r.stdout[-2000:] + r.stderr[-2000:]
    return json.loads(next(out.rglob("fit_result.json")).read_text(encoding="utf-8"))


def analysis(folder, freqs=FREQS, width=7.0, flags=None):
    folder.mkdir(parents=True, exist_ok=True)
    modes = [dict(mode=m, frequency_d_inv=f, amplitude=1e-3, sigma_amplitude=2e-5, amplitude_significance=50.0,
                  flags=(flags or {}).get(m, [])) for m, f in freqs.items()]
    (folder / "reference.json").write_text(json.dumps(dict(modes=modes, epoch=1500.0)), encoding="utf-8")
    with (folder / "pm.csv").open("w", encoding="utf-8", newline="") as f:
        w = csv.writer(f); w.writerow(["mode", "t_start_btjd", "t_end_btjd"])
        for i in range(20):
            for m in freqs:
                w.writerow([m, 1500 + 10 * i, 1500 + 10 * i + width])


def set_checks(payload, values):
    """values: mód → (s, σ_s, χ²_red)."""
    for c in payload["mode_checks"]:
        if c["mode"] in values:
            s, ss, red = values[c["mode"]]
            c.update(scale_of_common_delay=s, sigma_scale_conditional=ss, reduced_chi2=red, chi2=red * c["dof"])


def by_id(ev):
    return {c["id"]: c["vysledek"] for c in ev["conditions"] + ev["quality"]["checks"]}


def unit_cases(base, work):
    star = work / "unit" / "analyza"
    analysis(star / "synthetic")
    stable_loo = dict(stable=True, summary="stabilní (test)")

    # 1a) known common orbit in three modes: B without the optional checks, A once leave-one-out is stable
    ev = K.evaluate_fit(copy.deepcopy(base), star, RULES)
    assert ev["proposal"] == "B" and ev["independent"] == 3 and ev["quality"]["state"] == "good", ev["reason"]
    assert by_id(ev)["beating"] == "ano" and by_id(ev)["loo"] == "nevyhodnoceno"
    ev = K.evaluate_fit(copy.deepcopy(base), star, RULES, loo=stable_loo)
    assert ev["proposal"] == "B" and by_id(ev)["poly"] == "nevyhodnoceno", ev["reason"]      # A potřebuje i porovnání modelů
    c = ev["comparison"]
    def fake_models(poly_chi2):
        k0 = c["k0"]
        return dict(fit_key=base.get("key"), N=c["N"], models=[
            dict(model="konstanta", k=k0 - 3, chi2=c["chi2_0"] + 1e5), dict(model="přímka", k=k0, chi2=c["chi2_0"], h0=True),
            dict(model="polynom 2", k=k0 + 1, chi2=poly_chi2),
            dict(model="Kepler", k=k0 + 5, chi2=c["chi2_1"])],
            periodogram=dict(relation="shoda", P_LS=167.0, P_fit=167.0, modes_agree=3, modes_total=3, window_at_orbit=0.1))
    ev = K.evaluate_fit(copy.deepcopy(base), star, RULES, loo=stable_loo, models=fake_models(c["chi2_0"] - 10))
    assert ev["proposal"] == "A" and by_id(ev)["poly"] == "ano" and not ev["long_period"], ev["reason"]
    assert ev["models"]["kepler_vs_poly"] > 100 and by_id(ev)["ls_agree"] == "ano" and "slip" not in by_id(ev)
    assert [r["model"] for r in ev["models"]["table"] if r["h0"]] == ["přímka"] and ev["models"]["best_poly"] == "polynom 2"
    # společný polynom vysvětlí data stejně dobře jako orbita → nejvýše C, kandidát na dlouhou periodu
    ev = K.evaluate_fit(copy.deepcopy(base), star, RULES, loo=stable_loo, models=fake_models(c["chi2_1"] + 1))
    assert ev["proposal"] == "C" and by_id(ev)["poly"] == "ne" and ev["long_period"] and "polynom" in ev["reason"], ev["reason"]
    bad = fake_models(c["chi2_0"] - 10)
    bad["periodogram"].update(relation="roční alias", window_at_orbit=0.8)
    ev = K.evaluate_fit(copy.deepcopy(base), star, RULES, models=bad)
    assert by_id(ev)["ls_agree"] == "ne" and by_id(ev)["window"] == "ne" and ev["quality"]["state"] == "ambiguous"
    year = copy.deepcopy(base); year["parameters"]["P_orb_days"]["value"] = 370.0
    ev = K.evaluate_fit(year, star, RULES)
    assert by_id(ev)["year_alias"] == "ne"
    # upozornění na falešnou periodu u ručního verdiktu: jen text, třída ani kontroly se nemění
    def risks(payload, models=None, folder=star):
        return K.evaluate_fit(payload, folder, RULES, models=models)["period_risks"]
    assert risks(base) == [] and len(ev["period_risks"]) == 1 and "jednomu roku" in ev["period_risks"][0], ev["period_risks"]
    for P, word in ((27.0, "sektoru"), (181.7, "půl roku"), (735.0, "dvěma rokům")):
        year["parameters"]["P_orb_days"]["value"] = P
        assert [word in r for r in risks(year)] == [True], (P, risks(year))
    text = " ".join(risks(base, bad))
    assert "spektrální okno 0.8" in text and "roční dvojici" in text, text
    modes = [dict(mode=m, observed_d_inv=f, best_d_inv=b, status=s) for m, f, b, s in (("F1", 15.088, 128.9, "super_nyquist"), ("F2", 12.299, 12.299, "ambiguous"), ("F3", 17.020, 17.020, "sub_nyquist"))]
    report = work / "unit_nyquist" / "analyza"
    analysis(report / "synthetic")
    (report / "synthetic" / "nyquist.json").write_text(json.dumps(dict(modes=modes)), encoding="utf-8")
    found = risks(base, folder=report)
    assert len(found) == 2 and "F1 (skutečná frekvence nejspíš 128.9" in found[0] and found[1].endswith("skutečná: F2."), found
    assert K.evaluate_fit(copy.deepcopy(base), report, RULES)["proposal"] == K.evaluate_fit(copy.deepcopy(base), star, RULES)["proposal"]
    (report / "synthetic" / "nyquist.json").write_text(json.dumps(dict(modes=[dict(modes[0], observed_d_inv=128.9, best_d_inv=15.088)])), encoding="utf-8")
    assert risks(base, folder=report) == []                       # odraz už byl v analýze nahrazen skutečnou frekvencí
    (report / "synthetic" / "nyquist.json").write_text("{poškozené", encoding="utf-8")
    assert risks(base, folder=report) == []
    groups = [dict(rows=[dict(series="a:F1", cadence="a"), dict(series="b:F1", cadence="b")])]     # potvrzeno druhou kadencí
    (report / "synthetic" / "nyquist.json").write_text(json.dumps(dict(modes=modes)), encoding="utf-8")
    assert K.nyquist_risks({}, {"a:F1": dict(cadence="synthetic", frequency=15.088)}, groups, report) == ([], [], [])
    lone = {"600s:F3": dict(cadence="10min", frequency=9.5), "200s:F3": dict(cadence="200s", frequency=9.5)}
    assert K.nyquist_risks({}, lone, [], report) == ([], [], ["600s:F3"])
    # 5) ΔBIC = BIC0 − BIC1 = Δχ² − 5 ln N, sign agrees with the fitter, positive favours the orbit
    assert c["k1"] - c["k0"] == 5 and math.isclose(c["delta_bic"], c["delta_chi2"] - 5 * math.log(c["N"]))
    assert c["stored_matches"] is True and c["delta_bic"] > 0
    flipped = copy.deepcopy(base); flipped["diagnostics"]["delta_BIC_null_minus_orbit"] *= -1
    assert K.model_comparison(flipped)["stored_matches"] is False

    # 1b) stable star: H0 as good as the orbit, no mode follows the orbit → D (search was done)
    p = copy.deepcopy(base)
    p["diagnostics"]["null_ephemeris_chi2"] = p["chi2"] + 3.0
    set_checks(p, {"F1": (0.2, 0.5, 1.0), "F2": (-0.3, 0.6, 1.1), "F3": (0.1, 0.4, 0.9)})
    ev = K.evaluate_fit(p, star, RULES)
    assert ev["proposal"] == "D" and ev["comparison"]["delta_bic"] < 0, ev["reason"]

    # 1c) modulation of a single mode: one supporting mode only → C (not B, not D)
    p = copy.deepcopy(base)
    set_checks(p, {"F2": (0.05, 0.1, 1.0), "F3": (0.1, 0.12, 1.0)})
    ev = K.evaluate_fit(p, star, RULES)
    assert ev["proposal"] == "C" and ev["independent"] == 1, ev["reason"]

    # 1d) beating: a close peak (< 1/T segment) next to a supporting mode blocks A even with stable leave-one-out
    beat = work / "unit_beat" / "analyza"
    analysis(beat / "synthetic", dict(FREQS, F4=15.088 + 0.05))
    ev = K.evaluate_fit(copy.deepcopy(base), beat, RULES, loo=stable_loo)
    assert ev["proposal"] == "B" and by_id(ev)["beating"] == "ne", ev["reason"]
    assert any("zázněj" in w for m in ev["modes"] for w in m["warnings"])

    # 1e) two consistent groups in antiphase → conflict, possible PB2, never A/B
    p = copy.deepcopy(base)
    set_checks(p, {"F3": (-1.02, 0.05, 1.0)})
    ev = K.evaluate_fit(p, star, RULES, loo=stable_loo)
    assert ev["proposal"] == "C" and ev["pb2"] and by_id(ev)["no_conflict"] == "ne", ev["reason"]

    # 2) strong common modulation + one noisy mode (huge χ², big σ): still B, residuals flagged, not excluded
    p = copy.deepcopy(base)
    set_checks(p, {"F3": (0.8, 0.6, 6.0)})
    ev = K.evaluate_fit(p, star, RULES, loo=stable_loo)
    assert ev["proposal"] == "B" and by_id(ev)["residuals"] == "ne" and ev["independent"] == 2, ev["reason"]

    # 3) χ²_red ≈ 1.2, e at the upper bound, x = 143 ± 687 s, period at the bound, ΔBIC > 200 → never A (here C)
    p = copy.deepcopy(base)
    lo, hi = p["diagnostics"]["period_bounds_days"]
    p["parameters"]["P_orb_days"].update(value=hi - 1e-6, sigma=40.0)
    p["parameters"]["e"].update(value=0.985, sigma=0.01)
    p["parameters"]["a1_sini_c_s"].update(value=143.0, sigma=687.0)
    p["chi2"] = 1.2 * p["dof"]
    p["diagnostics"]["null_ephemeris_chi2"] = p["chi2"] + 300.0
    ev = K.evaluate_fit(p, star, RULES, loo=stable_loo)
    assert ev["comparison"]["delta_bic"] > 200 and ev["proposal"] not in ("A", "B"), ev["reason"]
    assert ev["quality"]["state"] == "ambiguous"
    ids = by_id(ev)
    assert ids["e_bound"] == "ne" and ids["period_bound"] == "ne" and ids["x_snr"] == "ne", ids

    # harmonic: F2 = 2×F1 is not an independent pulsation
    harm = work / "unit_harm" / "analyza"
    analysis(harm / "synthetic", dict(F1=6.0, F2=12.0, F3=17.02))
    ev = K.evaluate_fit(copy.deepcopy(base), harm, RULES)
    assert ev["supporting"] == 3 and ev["independent"] == 2, (ev["supporting"], ev["independent"])

    # 4) old result without diagnostics → not evaluated (never D), reason given
    p = copy.deepcopy(base); del p["diagnostics"]["null_ephemeris_chi2"]
    ev = K.evaluate_fit(p, star, RULES)
    assert ev["proposal"] == "N" and "starší" in ev["reason"]
    rescale_cases(base, star)
    print("[1] cases: orbit B/A, stable D, single mode C, beating blocks A, antiphase PB2 C, noisy mode B, case 3 not A, harmonic, old fit N, ΔBIC sign, rescaled errors")


def rescale_cases(base, star):
    """Volitelné přeškálování chyb podle χ²_red: výchozí vypnuto (beze změny), oba režimy vždy spočtené."""
    assert K.DEFAULT_RULES["rescale_errors"] is False
    SCALED = K.validate_rules(K.merge(K.DEFAULT_RULES, {"rescale_errors": True}))
    assert K.rules_id(SCALED) != K.rules_id(RULES)
    try:
        K.validate_rules(K.merge(K.DEFAULT_RULES, {"rescale_errors": 1}))
        raise AssertionError("rescale_errors musí být true/false")
    except ValueError:
        pass
    # χ²_red ≤ 1: přeškálování nic nemění (chyby se nikdy nezmenšují)
    p = copy.deepcopy(base); p["chi2"] = 0.8 * p["dof"]
    c = K.model_comparison(p)
    assert c["chi2_scale"] == 1.0 and math.isclose(c["delta_bic_scaled"], c["delta_bic"])
    # silný signál, ale módy formálně v rozporu jen kvůli podhodnoceným chybám (s = 0,85 ± 0,03, χ²_red módu 6):
    # surové chyby → rozpor (C), přeškálované → σₛ × √6, |s − 1| ≈ 2σ → podporuje (B)
    p = copy.deepcopy(base)
    n, k1 = p["n_measurements"], p["diagnostics"]["n_parameters"]
    p["chi2"] = 4.0 * (n - k1)
    p["diagnostics"]["null_ephemeris_chi2"] = p["chi2"] + 4000.0
    set_checks(p, {m: (0.85, 0.03, 6.0) for m in ("F1", "F2", "F3")})
    raw = K.evaluate_fit(copy.deepcopy(p), star, RULES)
    scaled = K.evaluate_fit(copy.deepcopy(p), star, SCALED)
    c = raw["comparison"]
    assert math.isclose(c["chi2_scale"], 4.0) and math.isclose(c["delta_bic_scaled"], 4000.0 / 4 - 5 * math.log(n))
    assert math.isclose(c["delta_aic_scaled"], 1000.0 - 10) and math.isclose(c["sigma_factor"], 2.0)
    assert raw["proposal"] == "C" and by_id(raw)["no_conflict"] == "ne" and not raw["rescaled"], raw["reason"]
    assert scaled["proposal"] == "B" and by_id(scaled)["no_conflict"] == "ano" and scaled["rescaled"], scaled["reason"]
    assert raw["alternative"]["proposal"] == "B" and scaled["alternative"]["proposal"] == "C"
    m = scaled["modes"][0]
    assert math.isclose(m["sigma_scale"], 0.03) and math.isclose(m["sigma_scale_used"], 0.03 * math.sqrt(6)) and m["supports"]
    assert math.isclose(scaled["quality"]["xsnr"] * 2.0, raw["quality"]["xsnr"]) and math.isclose(raw["quality"]["xsnr_scaled"], scaled["quality"]["xsnr"])
    assert by_id(scaled)["residuals"] == "ne"         # rezidua vždy ze surových chyb: A ne automaticky
    # slabý signál, který obstojí jen díky podhodnoceným chybám: surově B, po přeškálování ne
    p = copy.deepcopy(base)
    p["chi2"] = 5.0 * (n - k1)
    p["diagnostics"]["null_ephemeris_chi2"] = p["chi2"] + 5 * math.log(n) + 40.0
    raw = K.evaluate_fit(copy.deepcopy(p), star, RULES)
    scaled = K.evaluate_fit(copy.deepcopy(p), star, SCALED)
    assert raw["comparison"]["delta_bic"] > 6 and raw["comparison"]["delta_bic_scaled"] < 0
    assert by_id(raw)["dbic_B"] == "ano" and by_id(scaled)["dbic_B"] == "ne" and scaled["proposal"] != "B", scaled["reason"]
    # konkurenční perioda: Δχ² se dělí stejným χ²_red
    p["alternatives"] = [dict(P_orb_days=123.0, e=0.1, delta_chi2=20.0)]
    assert by_id(K.evaluate_fit(copy.deepcopy(p), star, RULES))["alternatives"] == "ano"
    assert by_id(K.evaluate_fit(copy.deepcopy(p), star, SCALED))["alternatives"] == "ne"


def leave_one_out_cases():
    """Kontrola vynechání módu na syntetických datech: známá orbita ve třech módech → stabilní;
    třetí mód v protifázi → nestabilní (rozpor), nikdy „stabilní“. Rychlejší nastavení hledání než výchozí."""
    import numpy as np
    import fittovani_orbit_kompaktni as F, vynechani_modu as V
    args = F.build_parser().parse_args(["--demo", "--quiet", "--starts-per-period", "1", "--period-peaks", "2"])

    def make(signs, seed=42):
        rng = np.random.default_rng(seed)
        times = 1500. + np.r_[np.arange(0, 210, 10.), np.arange(360, 580, 10.), np.arange(730, 1060, 10.)]
        widths = rng.uniform(5, 9, len(times))
        truth = np.array([167.4, 110., .38, 1.13, 1532.]); t_ref = float(np.mean(times))
        offsets, slopes = np.array([5., -8., 12.]), np.array([.008, -.014, .003])
        rows, blocks = [], []
        for i, (t, w) in enumerate(zip(times, widths)):
            sigma = rng.uniform(3, 6, 3); corr = np.full((3, 3), .25); np.fill_diagonal(corr, 1.)
            cov = sigma[:, None] * corr * sigma[None, :]
            orbit = .5 * np.sum(F.QUAD_WEIGHTS * F.ltte_model(t + .5 * w * F.QUAD_NODES, *truth, 0.))
            obs = np.array(signs) * orbit + offsets + slopes * (t - t_ref) + rng.multivariate_normal(np.zeros(3), cov)
            for j, m in enumerate(("F1", "F2", "F3")):
                rows.append(dict(time=float(t), tau=float(obs[j]), sigma=float(sigma[j]), mode=m, segment=f"s{i}",
                                 start=float(t - w / 2), end=float(t + w / 2), frequency=list(FREQS.values())[j]))
            blocks.append(cov)
        data = F.TimingData(rows, blocks, []); data.initialize(); return data

    results = {}
    for name, signs in (("orbit", [1, 1, 1]), ("antiphase", [1, 1, -1])):
        data = make(signs)
        fit = F.fit_orbit(data, args)
        payload = dict(parameters={n: dict(value=float(v), sigma=float(e)) for n, v, e in zip(fit.parameter_names, fit.parameters, fit.errors)},
                       mode_checks=F.mode_diagnostics(data, fit), modes=data.modes, cadence="synthetic", key=name)
        _, groups = K.mode_table(payload, {}, RULES)
        results[name] = V.run_fit(F, data, args, RULES, groups, payload)
    good, bad = results["orbit"], results["antiphase"]
    assert good["stable"] is True and all(g["state"] == "předpověď potvrzena" for g in good["groups"]), good["summary"]
    assert all(g["delta_P_sigma"] < 3 and abs(g["scale"] - 1) < 3 * g["sigma_scale"] and g["prediction_uncertainty"] for g in good["groups"])
    # ΔBIC každé podmnožiny módů a úplného fitu (porovnání, kterou orbitu brát)
    assert all(g["delta_bic"] > 6 and g["N"] < len(make([1, 1, 1]).rows) and g["reduced_chi2"] > 0 for g in good["groups"])
    assert "delta_bic" in good["full"] and good["full"]["P"] > 0
    assert bad["stable"] is False and any(g["state"] == "v rozporu" for g in bad["groups"]), bad["summary"]
    one = V.run_fit(F, make([1, 1, 1]), args, RULES, [dict(id="P1", frequency=1.0, rows=[dict(series="F1", combination="", supports=True)])],
                    dict(parameters={"P_orb_days": dict(value=1, sigma=1), "a1_sini_c_s": dict(value=1, sigma=1)}, key="x"))
    assert one["stable"] is None and "nelze" in one["summary"]
    print("[3] leave-one-out: known orbit stable (prediction confirmed, P within 3σ), antiphase mode → unstable, one pulsation → cannot evaluate")


def loo_cadence_cases(work):
    """Vynechaná pulsace změřená ve více kadencích: každá série má vlastní posun a trend jako v hlavním fitu."""
    import numpy as np
    import fittovani_orbit_kompaktni as F, vynechani_modu as V
    theta, tref = np.array([161., 100., .34, 1.2, 1510.]), 1900.
    spans = (("120s:F1", 1500, 1900, 9.), ("600s:F2", 1950, 2400, 13.))       # oddělené úseky, konečné segmenty

    def rows(lines, sign=1., noise=0., seed=1, spans=spans):
        rng, out = np.random.default_rng(seed), []
        for (name, a, b, w), (offset, slope) in zip(spans, lines):
            for i, t in enumerate(np.arange(a + w / 2, b, w * 1.1)):
                y = V.segment_average(F, np.array([t - w / 2]), np.array([t + w / 2]), lambda x: F.ltte_model(x, *theta, 0.))[0]
                out.append(dict(mode=name, segment=f"{name}{i}", time=t, start=t - w / 2, end=t + w / 2, sigma=3.,
                                tau=sign * y + offset + slope * (t - tref) + noise * rng.normal()))
        return out
    tiny, lines = np.eye(5) * 1e-10, ((80., .3), (-60., -.2))
    exact = V.predict_left_out(F, rows(lines), theta, tiny, tref, drift=True)
    assert abs(exact["scale"] - 1) < 1e-9 and exact["chi2_pred"] < 1e-9 and exact["n_series"] == 2
    R = rows(lines, noise=3.)
    pred = V.predict_left_out(F, R, theta, tiny, tref, drift=True)
    assert abs(pred["scale"] - 1) < 3 * pred["sigma_scale"] and .6 < pred["reduced_chi2_pred"] < 1.5, pred
    assert pred["dof_pred"] == len(R) - 4 and pred["dof_scale"] == len(R) - 5 and np.isclose(pred["chi2_pred"] / pred["dof_pred"], pred["reduced_chi2_pred"])
    # dřívější model (jedna přímka přes obě kadence) by stejná data prohlásil za zcela neslučitelná s orbitou
    t, y = np.array([r["time"] for r in R]), np.array([r["tau"] for r in R])
    orbit = V.segment_average(F, np.array([r["start"] for r in R]), np.array([r["end"] for r in R]), lambda x: F.ltte_model(x, *theta, 0.))
    one_line = V.gls(np.column_stack([np.ones_like(t), t - tref]), y - orbit, np.diag(np.full(len(t), 9.)))[2]
    assert one_line > 100 * pred["chi2_pred"], (one_line, pred["chi2_pred"])
    # χ² předpovědi = χ² hlavního fitu při stejné orbitě, vahách a pomocných parametrech (s trendem i bez něj)
    for drift, L in ((True, lines), (False, ((80., 0.), (-60., 0.)))):
        R = rows(L, noise=3., seed=4)
        data = F.TimingData(R, [np.array([[9.]]) for _ in R]); data.initialize()
        main = F.fit_linear(data.nuisance_design(drift), data.tau - orbit, data.W)[1]
        for ref in (tref, data.t_ref, 0.):                                # volba časové reference výsledek nemění
            p = V.predict_left_out(F, R, theta, np.zeros((5, 5)), ref, drift=drift)
            assert np.isclose(p["chi2_pred"], main, rtol=1e-7) and p["dof_pred"] == len(R) - (4 if drift else 2), (drift, ref, p["chi2_pred"], main)
    # skutečná protifáze se pozná i přes různé přímky; nejistota orbity zvětší σ škály
    flipped = V.predict_left_out(F, rows(lines, sign=-1., noise=3.), theta, tiny, tref, drift=True)
    assert abs(flipped["scale"] + 1) < 3 * flipped["sigma_scale"] and flipped["delta_chi2_pred"] < 0, flipped
    loose = V.predict_left_out(F, R, theta, np.diag([4., 100., .01, .04, 25.]), tref, drift=False)
    assert loose["prediction_uncertainty"] and loose["sigma_scale"] > 2 * p["sigma_scale"]
    # jediná série: stejné vzorce jako dřív → starý výsledek zůstává platný
    single = [r for r in rows(lines, noise=3.) if r["mode"] == "120s:F1"]
    s1 = V.predict_left_out(F, single, theta, tiny, tref, drift=True)
    assert s1["dof_pred"] == len(single) - 2 and s1["n_series"] == 1
    # málo měření a neurčitelná škála: srozumitelná chyba, ne číslo
    for bad, orbit_theta, word in (([single[0], single[1], single[2]], theta, "málo měření"), (single, np.array([161., 0., .34, 1.2, 1510.]), "škálu nelze oddělit")):
        try:
            V.predict_left_out(F, bad, orbit_theta, tiny, tref, drift=True)
        except np.linalg.LinAlgError as exc:
            assert word in str(exc), exc
        else:
            raise AssertionError(word)

    # celý běh: dvě pulsace, každá ve dvou kadencích s různými přímkami → stabilní; protifáze jedné z nich → nestabilní
    args = F.build_parser().parse_args(["--demo", "--quiet", "--starts-per-period", "1", "--period-peaks", "2"])
    both = (("120s:F1", 1500, 1900, 9.), ("120s:F2", 1500, 1900, 9.), ("600s:F1", 1950, 2400, 13.), ("600s:F2", 1950, 2400, 13.))
    group = lambda i, names, comb="": dict(id=i, frequency=1., rows=[dict(series=n, combination=comb, supports=True) for n in names])

    def run(sign, groups, extra=()):
        R = rows(((80., .3), (-20., .1), (-60., -.2), (90., .25)), noise=3., spans=both)
        for r in R:
            if sign < 0 and r["mode"].endswith("F2"):
                r["tau"] -= 2 * V.segment_average(F, np.array([r["start"]]), np.array([r["end"]]), lambda x: F.ltte_model(x, *theta, 0.))[0]
        R.sort(key=lambda r: (r["time"], r["mode"]))
        for r in R:
            r["segment"] = f"{r['mode'][:4]}{r['time']:.3f}"
        pairs = [R[i:i + 2] for i in range(0, len(R), 2)]
        data = F.TimingData([r for g in pairs for r in g], [np.eye(2) * 9. for _ in pairs]); data.initialize()
        fit = F.fit_orbit(data, args)
        payload = dict(parameters={n: dict(value=float(v), sigma=float(e)) for n, v, e in zip(fit.parameter_names, fit.parameters, fit.errors)}, key="k")
        return V.run_fit(F, data, args, RULES, groups, payload)
    P1, P2 = group("P1", ("120s:F1", "600s:F1")), group("P2", ("120s:F2", "600s:F2"))
    good, bad = run(1, [P1, P2]), run(-1, [P1, P2])
    assert good["stable"] is True and good["version"] == K.LOO_VERSION, good["summary"]
    assert all(g["n_series"] == 2 and abs(g["scale"] - 1) < 3 * g["sigma_scale"] and g["reduced_chi2_pred"] < 1.6 for g in good["groups"]), good["groups"]
    assert bad["stable"] is False and any(g["scale"] < 0 for g in bad["groups"]), bad["summary"]
    # harmonická označená jen v jedné kadenci se vyřadí ve všech (jinak by vynechanou informaci vrátila)
    P2["rows"][0]["combination"] = "2×F1"
    assert K.dependent_series([P1, P2]) == {"120s:F2", "600s:F2"}
    alone = run(1, [P1, P2])
    assert alone["stable"] is None and alone["dependent_removed"] == ["120s:F2", "600s:F2"]

    # zastaralé výsledky: verze 1 neplatí u pulsace ve více sériích a bez trendu; jediná série s trendem platí dál
    P2["rows"][0]["combination"] = ""
    old = dict(copy.deepcopy(good), version="vynechani-1")
    stale = K.current_loo(old, [P1, P2], RULES)
    assert stale["stable"] is None and stale["summary"].startswith("zastaralé") and "znovu" in stale["note"] and not stale.get("groups")
    assert K.current_loo(good, [P1, P2], RULES)["stable"] is True and K.loo_outdated(dict(old, version=None))
    lone = [group("P1", ("120s:F1",)), group("P2", ("120s:F2",))]
    single_old = dict(old, groups=[dict(g, series=[s]) for g, s in zip(old["groups"], ("120s:F1", "120s:F2"))])
    assert K.current_loo(single_old, lone, RULES)["stable"] is True and K.current_loo(single_old, lone, RULES, drift=False)["stable"] is None
    assert "závislé" in K.current_loo(dict(good, dependent_removed=["120s:F9"]), [P1, P2], RULES)["summary"]
    # starý výsledek téhož fitu zůstane před přepsáním na disku
    folder = work / "loo_verze"; folder.mkdir()
    (folder / "TIC_1.json").write_text(json.dumps(dict(old, fit="orbita/TIC_1/x/fit_abc")), encoding="utf-8")
    V.keep_old_version(folder, "TIC_1")
    kept = list((folder / "starsi_vypocet").iterdir())
    assert [k.name for k in kept] == ["TIC_1__fit_abc__vynechani-1.json"] and json.loads(kept[0].read_text(encoding="utf-8"))["version"] == "vynechani-1"
    (folder / "TIC_1.json").write_text(json.dumps(dict(good, fit="x/fit_abc")), encoding="utf-8")
    V.keep_old_version(folder, "TIC_1"); V.keep_old_version(folder, "TIC_neni")
    assert len(list((folder / "starsi_vypocet").iterdir())) == 1
    print("[4] leave-one-out across cadences: own zero point and trend per series, same χ² as the main fit, antiphase, no drift, too few data, outdated results")


def put_fit(orbit_root, tic, cadence, payload, name):
    folder = orbit_root / tic / cadence / name
    folder.mkdir(parents=True, exist_ok=True)
    payload = dict(payload, target=tic, cadence=cadence, key=hashlib.sha256(name.encode()).hexdigest())
    (folder / "fit_result.json").write_text(json.dumps(payload), encoding="utf-8")
    (folder / "orbita.png").write_bytes(b"\x89PNG\r\n")
    (folder / "hotovo.json").write_text("{}", encoding="utf-8")
    return dict(tic=tic, cadence=cadence, status="fitted_requires_review", result_folder=str(folder))


def snapshot(root):
    return {str(p.relative_to(root)): (p.stat().st_size, p.stat().st_mtime_ns) for p in Path(root).rglob("*") if p.is_file()}


def project_case(base, work):
    P = work / "knihovna"
    stars = P / "hvezdy"
    rows = []
    # TIC_1: own joint-like fit + analysis → B
    orbit = stars / "TIC_1" / "orbita"
    analysis(stars / "TIC_1" / "analyza" / "synthetic")
    knihovna.write_csv(orbit / "souhrn_orbit.csv", [put_fit(orbit, "TIC_1", "synthetic", base, "fit_aaaaaaaaaaaa")])
    rows.append(dict(tic="TIC_1", data="synthetic", analysis="synthetic", orbits=1))
    # TIC_2: two current fits (120s, 600s) → one row
    orbit = stars / "TIC_2" / "orbita"
    weak = copy.deepcopy(base); weak["diagnostics"]["delta_BIC_null_minus_orbit"] = 1.0
    knihovna.write_csv(orbit / "souhrn_orbit.csv", [put_fit(orbit, "TIC_2", "120s", base, "fit_bbbbbbbbbbbb"),
                                                    put_fit(orbit, "TIC_2", "600s", weak, "fit_cccccccccccc")])
    rows.append(dict(tic="TIC_2", data="120s 600s", analysis="120s 600s", orbits=2))
    # TIC_3: orbit on a disconnected disk (pointer)
    (stars / "TIC_3").mkdir(parents=True)
    knihovna.make_pointer(work / "odpojeny_disk" / "orbitalni_fity_spolecne", stars / "TIC_3" / "orbita")
    rows.append(dict(tic="TIC_3", data="120s", analysis="120s", orbits=1))
    # TIC_4: no fit, documented negative manual review; TIC_7: K without fit
    db = P / "prehled" / "revize" / "revize.sqlite3"; db.parent.mkdir(parents=True)
    with knihovna.sql(db) as con:
        con.execute("CREATE TABLE reviews (id TEXT PRIMARY KEY, tic TEXT, cad TEXT, sec REAL, status TEXT, modes TEXT, reason TEXT, note TEXT, stamp TEXT, fit_problem TEXT, updated TEXT, rev INTEGER, snapshot TEXT)")
        con.execute("INSERT INTO reviews VALUES ('4','4','120s',120,'none','','','','','','2026-01-01T00:00:00+00:00',1,'')")
        con.execute("INSERT INTO reviews VALUES ('7','7','120s',120,'candidate','F1 F2','','','','','2026-01-01T00:00:00+00:00',1,'')")
    rows += [dict(tic="TIC_4", data="120s", analysis="120s", orbits=0), dict(tic="TIC_7", data="120s", analysis="120s", orbits=0)]
    # TIC_5: too few PM segments (variability table); TIC_6: failed fit with too few segments
    knihovna.write_csv(P / "prehled" / "promennost" / "charakteristiky_modu.csv",
                       [dict(tic="TIC_5", cadence="1800s", mode="F1", n_segments=6), dict(tic="TIC_4", cadence="120s", mode="F1", n_segments=30)])
    rows.append(dict(tic="TIC_5", data="1800s", analysis="1800s", orbits=0))
    orbit = stars / "TIC_6" / "orbita"
    knihovna.write_csv(orbit / "souhrn_orbit.csv", [dict(tic="TIC_6", cadence="120s", status="not_fitted", error="Mód F1 má méně než 12 segmentů.")])
    rows.append(dict(tic="TIC_6", data="120s", analysis="120s", orbits=0))
    for r in rows:
        (stars / r["tic"]).mkdir(parents=True, exist_ok=True)

    before = snapshot(P)
    data = K.classify_project(P, rows)          # opening the overview: reading only
    assert snapshot(P) == before, "vyhodnocení nesmí nic zapsat"
    got = {r["tic"]: r for r in data["rows"]}
    expect = {"TIC_1": "B", "TIC_2": "B", "TIC_3": "N", "TIC_4": "D", "TIC_5": "E", "TIC_6": "E", "TIC_7": "N"}
    # AIC for comparison: ΔAIC = Δχ² − 2(k1 − k0) = Δχ² − 10; AICc with the small-sample correction
    c = K.model_comparison(base)
    assert math.isclose(c["delta_aic"], c["delta_chi2"] - 10) and c["delta_aicc"] < c["delta_aic"]
    assert math.isclose(c["bic_0"] - c["bic_1"], c["delta_bic"]) and math.isclose(c["aic_0"] - c["aic_1"], c["delta_aic"])
    assert {t: got[t]["proposal"] for t in expect} == expect, {t: (got[t]["proposal"], got[t]["proposal_reason"]) for t in got}
    assert "nepřipojeném" in got["TIC_3"]["proposal_reason"] and "ruční revize" in got["TIC_4"]["proposal_reason"]
    assert got["TIC_2"]["fit"]["cadence"] == "120s" and any("2 aktuální fity" in w for w in got["TIC_2"]["warnings"])
    # catalog step in the library: fit details (errors of f(M), K1) are found in the star's own orbit folder
    # and through a pointer to an older project's orbit root
    import vlastnosti_kandidatu as V
    old = work / "stary_projekt" / "orbitalni_fity_spolecne"
    pointed = put_fit(old, "TIC_8", "synthetic", base, "fit_dddddddddddd")
    (stars / "TIC_8").mkdir(parents=True)
    knihovna.make_pointer(old, stars / "TIC_8" / "orbita")
    for row in (dict(knihovna.read_csv(stars / "TIC_1" / "orbita" / "souhrn_orbit.csv")[0]), pointed):
        folder = Path(row["result_folder"])
        raw = (folder / "fit_result.json").read_bytes()
        fit = json.loads(raw)
        (folder / "hotovo.json").write_text(json.dumps({"key": fit["key"], "files": {"fit_result.json": hashlib.sha256(raw).hexdigest()}}), encoding="utf-8")
        row.update({k: fit["parameters"][k]["value"] for k in ("P_orb_days", "e", "a1_sini_c_s")}, status="fitted_requires_review",
                   result_folder="/stary/disk/" + folder.name)      # absolutní cesta z jiného připojení
        rec = V.as_orbit_record(row["tic"][4:], row, (P / "prehled" / "orbity").resolve())
        assert rec["fit_json_status"] == "verified_against_summary" and rec.get("sigma_mass_function_Msun") not in (None, ""), rec
    # leave-one-out result for the used fit → A; for another fit → ignored as stale
    loo = P / "prehled" / "klasifikace" / "vynechani_modu"; loo.mkdir(parents=True)
    (loo / "TIC_1.json").write_text(json.dumps(dict(fit_key=got["TIC_1"]["fit"]["key"], stable=True, summary="stabilní")), encoding="utf-8")
    (loo / "TIC_2.json").write_text(json.dumps(dict(fit_key="jiny", stable=True, summary="stabilní")), encoding="utf-8")
    # porovnání modelů: aktuální pro TIC_1 (orbita výrazně lepší než polynom), pro TIC_2 jiný fit → zastaralé
    md = P / "prehled" / "klasifikace" / "modely"; md.mkdir(parents=True)
    cc = K.model_comparison(base)
    table = [dict(model="přímka", k=cc["k0"], chi2=cc["chi2_0"], h0=True), dict(model="polynom 2", k=cc["k0"] + 1, chi2=cc["chi2_0"] - 50),
             dict(model="Kepler", k=cc["k1"], chi2=cc["chi2_1"])]
    (md / "TIC_1.json").write_text(json.dumps(dict(fit_key=got["TIC_1"]["fit"]["key"], N=cc["N"], models=table)), encoding="utf-8")
    (md / "TIC_2.json").write_text(json.dumps(dict(fit_key="jiny", N=cc["N"], models=table)), encoding="utf-8")
    got = {r["tic"]: r for r in K.classify_project(P, rows)["rows"]}
    assert got["TIC_1"]["proposal"] == "A" and got["TIC_2"]["proposal"] == "B", got["TIC_1"]["proposal_reason"]
    assert got["TIC_1"]["evaluation"]["models_state"] == "aktuální" and got["TIC_2"]["evaluation"]["models_state"].startswith("zastaralé")
    assert any("Porovnání modelů je spočtené pro jiný fit" in w for w in got["TIC_2"]["warnings"])
    # manual verdict survives a change of thresholds; proposal follows the thresholds
    K.save_verdict(P, "TIC_2", "C", "Perioda podezřele blízko 1 roku.", "kontrola grafu", "B", got["TIC_2"]["fit"]["id"], data["rules_version"])
    strict = K.save_rules(P, {"B": {"delta_bic_min": 1e9}, "A": {"delta_bic_min": 1e9}})
    got = {r["tic"]: r for r in K.classify_project(P, rows)["rows"]}
    assert got["TIC_1"]["proposal"] == "C" and got["TIC_2"]["proposal"] == "C" and got["TIC_2"]["final"] == "C"
    assert got["TIC_2"]["final_source"] == "ruční verdikt" and got["TIC_2"]["manual"]["duvod"].startswith("Perioda")
    try:
        K.save_rules(P, {"A": {"delta_bic_min": 1}})   # A milder than B
        raise AssertionError("mírnější A než B musí být odmítnuto")
    except ValueError:
        pass
    # Dobrý v galerii → konečná třída B; návrh zůstane, ruční verdikt a návrh A mají přednost, jde vypnout i zrušit
    K.save_rules(P, {})
    ratings, keys = knihovna.ratings_file(P), {t: got[t]["fit"]["rating_key"] for t in ("TIC_1", "TIC_2")}
    see = lambda: {r["tic"]: r for r in K.classify_project(P, rows)["rows"]}
    for t in keys:
        knihovna.save_rating(ratings, keys[t], "dobry", "")
    got = see()
    assert got["TIC_1"]["final"] == "A" and not got["TIC_1"]["rated"], "návrh A zůstane A"
    assert got["TIC_2"]["final"] == "C" and got["TIC_2"]["final_source"] == "ruční verdikt", "ruční verdikt má přednost"
    K.save_rules(P, {"B": {"delta_bic_min": 1e9}, "A": {"delta_bic_min": 1e9}})
    data = K.classify_project(P, rows); got = {r["tic"]: r for r in data["rows"]}
    assert (got["TIC_1"]["proposal"], got["TIC_1"]["final"], got["TIC_1"]["final_source"]) == ("C", "B", "hodnocení fitu: Dobrý") and got["TIC_1"]["rated"]
    assert any("Třída B podle ručního hodnocení" in w for w in got["TIC_1"]["warnings"]) and data["counts"]["B"] == 1
    run, _ = K.export(P, rows)
    line = next(r for r in csv.DictReader((run / "klasifikace_dvojhvezd.csv").open(encoding="utf-8")) if r["tic"] == "TIC_1")
    assert (line["proposed_class"], line["final_class"], line["class_source"]) == ("C", "B", "fit rating: good") and "Class B from the manual fit rating" in line["warnings"], line
    assert "good_rating_as_B: on" in (run / "METODIKA.md").read_text(encoding="utf-8")
    K.save_rules(P, {"B": {"delta_bic_min": 1e9}, "A": {"delta_bic_min": 1e9}, "good_rating_as_B": False})
    assert see()["TIC_1"]["final"] == "C"
    K.save_rules(P, {"B": {"delta_bic_min": 1e9}, "A": {"delta_bic_min": 1e9}})
    knihovna.save_rating(ratings, keys["TIC_1"], "", "")
    assert see()["TIC_1"]["final"] == "C", "po zrušení hodnocení platí návrh"
    knihovna.save_rating(ratings, keys["TIC_2"], "", "")
    K.save_rules(P, {})
    # vynechání módu: chybějící nejistota ani chyba jedné hvězdy nezastaví dávku
    import contextlib, io
    import vynechani_modu as V
    bad = dict(group="P3", series=["120s:F3"], state="nelze vyhodnotit", P=891.58, delta_P_sigma=None, delta_x_sigma=None, delta_chi2_pred=12.3, scale=.9, sigma_scale=.1)
    good = dict(bad, group="P1", state="předpověď potvrzena", delta_P_sigma=.7, delta_x_sigma=.2)
    assert "(—σ)" in V.describe(bad) and "nemá určenou nejistotu" in V.describe(bad) and "(0.7σ)" in V.describe(good) and "nejistotu" not in V.describe(good)
    assert V.describe(dict(group="P2", series=["x"], state="nelze vyhodnotit", reason="málo dat")).endswith("; málo dat")
    real, done = V.run_star, []
    def fake(project, tic, *rest):
        done.append(tic)
        if tic == "TIC_2":
            raise TypeError("nečekaná chyba")
        return dict(summary="x", groups=[bad])
    V.run_star = fake
    try:
        with contextlib.redirect_stdout(io.StringIO()) as said, contextlib.redirect_stderr(io.StringIO()) as failed:
            assert V.main(["--project", str(P), "--tic", "TIC_1", "TIC_2", "TIC_3"]) == 1
    finally:
        V.run_star = real
    assert done == ["TIC_1", "TIC_2", "TIC_3"] and "Hotovo: 2 hvězd, 1 nelze" in said.getvalue() and "TypeError" in failed.getvalue()
    # export: one row per TIC, separate run folder, settings and methodology
    run, data = K.export(P, rows)
    classes = list(csv.DictReader((run / "klasifikace_dvojhvezd.csv").open(encoding="utf-8")))
    assert len(classes) == len({r["tic"] for r in classes}) == 7
    assert {r["tic"]: r["final_class"] for r in classes}["TIC_2"] == "C"
    modes = list(csv.DictReader((run / "kontrola_modu.csv").open(encoding="utf-8")))
    assert {m["tic"] for m in modes} == {"TIC_1", "TIC_2"} and all(m["s"] for m in modes)
    settings = json.loads((run / "nastaveni.json").read_text(encoding="utf-8"))
    assert settings["n_TIC"] == 7 and settings["rules_version"].startswith(K.CODE_VERSION) and (run / "METODIKA.md").is_file()
    assert (P / "prehled" / "klasifikace" / "klasifikace_dvojhvezd.csv").is_file()
    # porovnání modelů a vynechání módu v exportu
    by = {r["tic"]: r for r in classes}
    assert by["TIC_1"]["model_comparison"] == "current" and float(by["TIC_1"]["delta_BIC_orbit_vs_smooth"]) > 0
    assert by["TIC_1"]["best_smooth_model"] == "polynomial 2" and by["TIC_1"]["long_period_candidate"] == "no"
    assert by["TIC_2"]["model_comparison"].startswith("outdated") and by["TIC_2"]["delta_BIC_orbit_vs_smooth"] == ""
    assert (run / "kontrola_periody.csv").read_text(encoding="utf-8-sig").startswith("TIC,class,fit,verdict")
    assert (run / "vynechani_modu.csv").is_file() and "## Comparison with smooth models" in (run / "METODIKA.md").read_text(encoding="utf-8")
    # oba režimy chyb v exportu; výchozí = surové chyby (navrh_tridy = navrh_surove_chyby)
    assert all(r["error_mode"] == "raw errors" and r["proposed_class"] == r["proposal_raw_errors"] for r in classes)
    assert settings["error_mode"] == "raw errors" and "counts" in settings["proposal_counts_other_mode"]
    assert {m["error_factor"] for m in modes} == {"1.0"}
    K.save_rules(P, {"rescale_errors": True})
    run, data = K.export(P, rows)
    classes = list(csv.DictReader((run / "klasifikace_dvojhvezd.csv").open(encoding="utf-8")))
    assert all(r["proposed_class"] == r["proposal_rescaled_errors"] and r["error_mode"].startswith("rescaled") for r in classes)
    assert {r["tic"]: r["proposed_class"] for r in classes}["TIC_7"] == "N" and "Error mode: rescaled" in (run / "METODIKA.md").read_text(encoding="utf-8")
    K.save_rules(P, {})
    print("[2] project: read-only overview, one row per TIC, offline N, review-B D, few segments E, two fits → one row, leave-one-out → A, manual verdict kept after thresholds, export run")


def main():
    with tempfile.TemporaryDirectory(prefix="taufit_klas_") as name:
        work = Path(name)
        base = demo_payload(work)
        unit_cases(base, work)
        project_case(base, work)
        leave_one_out_cases()
        loo_cadence_cases(work)
    print("Klasifikace dvojhvězd ověřena.")


if __name__ == "__main__":
    main()
