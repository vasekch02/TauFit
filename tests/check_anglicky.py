"""Výstupy anglicky (verze 1.18): překlad textů, názvy sloupců a že se hotové soubory samy nemění.
- každý český text, který může jít do exportu (klasifikace, porovnání modelů, vynechání módu, kalibrace, statistika,
  poznámky fitteru), má překlad: texty se vyberou přímo ze zdrojového kódu, nový text bez překladu test shodí;
- názvy sloupců jsou anglické a jedinečné; tabulka FAP jde načíst zpět, stará česká i nová anglická;
- v grafech (matplotlib) nejsou české popisky;
- popisy proměnnosti jsou v souborech anglicky a v aplikaci česky.
"""
import ast, re, sys, tempfile
from pathlib import Path

ENGINES = Path(__file__).resolve().parents[1] / "engines"
sys.path.insert(0, str(ENGINES))
import anglicky as EN                   # noqa: E402

SKIP_CALLS = {"print", "log", "error", "add_argument", "ArgumentParser", "raise_", "ValueError", "Problem"}


def strings(name, functions=None):
    """Texty ze zdrojového kódu: f-řetězce se vzorem {}. Bez dokumentace, výpisů a chybových hlášek (raise)."""
    tree = ast.parse((ENGINES / name).read_text(encoding="utf-8"))
    skip, inner, out = set(), set(), set()
    for n in ast.walk(tree):
        body = getattr(n, "body", None)
        if isinstance(body, list) and body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant):
            skip.add(id(body[0].value))
        if isinstance(n, ast.Raise) or isinstance(n, ast.Call) and getattr(n.func, "id", getattr(n.func, "attr", "")) in SKIP_CALLS:
            skip.update(id(x) for x in ast.walk(n))
        if isinstance(n, ast.JoinedStr):
            inner.update(id(v) for v in n.values if isinstance(v, ast.Constant))
    roots = [n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name in functions] if functions else [tree]
    for root in roots:
        for n in ast.walk(root):
            if id(n) in skip or id(n) in inner:
                continue
            if isinstance(n, ast.JoinedStr):
                text = "".join(v.value if isinstance(v, ast.Constant) else "7" for v in n.values)
            elif isinstance(n, ast.Constant) and isinstance(n.value, str):
                text = n.value
            else:
                continue
            if EN.CZECH.search(text):
                out.add(text)
    return out


def main():
    # 1) pokrytí textů exportu
    sources = {
        "klasifikace_dvojhvezd.py": ("model_comparison", "harmonic_of", "mode_table", "orbit_quality", "model_checks", "current_loo", "prediction_state",
                                     "summarize_loo", "_evaluate", "evaluate_fit", "classify_project", "export_rows", "loo_rows"),
        "porovnani_modelu.py": ("model_table", "relation"),
        "vynechani_modu.py": ("alias_of", "run_fit", "run_star"),
        "statistika_vzorku.py": ("mode_stats", "apply_bh", "star_table", "summary", "timescales"),
        "fittovani_orbit_kompaktni.py": ("fit_orbit", "load_joint_pipeline", "load_pipeline", "save_outputs", "save_rejections", "synthetic_data", "load_generic")}
    # značka skupiny podmínek (neexportuje se) a dva kusy vět, které celé ověřuje část 2
    internal = {"důkaz", "x = a₁ sin i / c je určené (x/σx", "Hledání provedeno, ΔBIC7 ≤ 7 a žádný podporující mód."}
    total, missing = 0, []
    for name, functions in sources.items():
        for text in sorted(strings(name, functions)):
            if text in internal or re.search(r"mřížka počátečních|Keplerův fit$|načítání|\|", text):
                continue
            total += 1
            if EN.CZECH.search(EN.translate(text)):
                missing.append(f"{name}: {text!r} → {EN.translate(text)!r}")
    assert not missing, "Chybí překlad:\n" + "\n".join(missing)
    assert total > 120, total
    import kalibrace_mc, klasifikace_dvojhvezd as K, statistika_vzorku as S, citlivost_obecna as C
    for text in [*kalibrace_mc.SCENARIOS.values(), *K.CLASSES.values(), *K.QUALITY.values(), *K.ERROR_MODES.values(), *[b[2] for b in S.BINS]]:
        assert not EN.CZECH.search(EN.translate(text)) and "roky" not in EN.translate(text), text
    print(f"[1] {total} text templates of the exports have an English version")

    # 2) složené věty a hodnoty
    for cz, en in {
        "ne": "no", "ano": "yes", "stabilní (předpověď potvrzena: 3)": "stable (prediction confirmed: 3)",
        "nestabilní (v rozporu: 1, předpověď potvrzena: 2)": "unstable (conflict: 1, prediction confirmed: 2)",
        "120s: kandidát; 600s: bez změny": "120s: candidate; 600s: no change",
        "ΔBIC = BIC₀ − BIC₁ (třída A)": "ΔBIC = BIC₀ − BIC₁ (class A)",
        "P_LS = 260.7 d (shoda); módy 3/3": "P_LS = 260.7 d (agreement); modes 3/3",
        "Splněny podmínky třídy B; pro A zbývá: Stabilní predikce při vynechání módu, Prověřené zázněje (blízké píky u podporujících módů).":
            "Class B conditions are met; missing for class A: Stable prediction when a mode is left out, Beating checked (close peaks of the supporting modes).",
        "F1: slabý mód (A/σA = 3.2)": "F1: weak mode (A/σA = 3.2)", "F2 (protifáze), F3 (neshoda)": "F2 (antiphase), F3 (disagreement)",
        "Fit se nepodařil: Mód F1 má méně než 12 segmentů.": "The fit failed: Mode F1 has fewer than 12 segments.",
        "x = a₁ sin i / c je určené (x/σx)": "x = a₁ sin i / c is constrained (x/σx)",
        "x = a₁ sin i / c je určené (x/σx, přeškálované chyby)": "x = a₁ sin i / c is constrained (x/σx, rescaled errors)",
        "Hledání provedeno, ΔBIC ≤ 2.000 a žádný podporující mód.": "Search performed, ΔBIC ≤ 2.000 and no supporting mode.",
        "Hledání provedeno, ΔBIC (přeškálované chyby) ≤ 2.000 a žádný podporující mód.": "Search performed, ΔBIC (rescaled errors) ≤ 2.000 and no supporting mode.",
        "Hladký model (polynom 2) vysvětlí zpoždění stejně dobře jako orbita: pomalá společná změna všech módů (možná dlouhoperiodická dvojhvězda, perioda delší než data); orbita neprokázána.":
            "A smooth model (polynomial 2) explains the delays as well as the orbit: slow common change of all modes (possibly a long-period binary, period longer than the data); orbit not established.",
        "0 z 5": "0 z 5", "": "", "TIC_1/120s/fit_ab": "TIC_1/120s/fit_ab"}.items():
        assert EN.translate(cz) == en, (cz, EN.translate(cz))
    assert EN.translate(3.5) == 3.5 and EN.translate(None) is None
    print("[2] composed sentences translated, numbers and names kept")

    # 3) sloupce
    for fields in (K.CLASS_FIELDS, K.MODE_FIELDS, K.LOO_FIELDS, S.MODE_FIELDS):
        names = EN.export_rows([], fields)[1]
        assert len(set(names)) == len(names) and not any(EN.CZECH.search(n) for n in names)
        czech = {n for n in names if re.search(r"_(modu|mody|tridy|trida|chyb|chyby|orbity|pouzite|preskalovane|fitu)$|^(kadence|stav|serie|varovani|vzorek)$", n)}
        assert not czech, czech
    rows = [dict(rucni_duvod="podezřele blízko 1 roku", stav="ano", x=1)]
    assert EN.export_rows(rows)[0] == [dict(manual_reason="podezřele blízko 1 roku", status="yes", x=1)], "text uživatele se nepřekládá"
    print("[3] English unique column names; user's own text is left alone")

    # 4) tabulka FAP: nová anglická i stará česká
    with tempfile.TemporaryDirectory() as d:
        import knihovna
        row = dict(tic="TIC_1", scenar="bily", popis=kalibrace_mc.SCENARIOS["bily"], B=99, rodina_testu=4, q_BH=0.02)
        new, old = Path(d) / "new.csv", Path(d) / "old.csv"
        EN.export_csv(new, [row]); knihovna.write_csv(old, [row])
        assert "scenario" in new.read_text(encoding="utf-8").splitlines()[0] and "white noise" in new.read_text(encoding="utf-8")
        for path in (new, old):
            back = EN.read_export(path, kalibrace_mc.FAP_KEYS)[0]
            assert back["scenar"] == "bily" and back["rodina_testu"] == "4" and back["q_BH"] == "0.02", back
    print("[4] FAP table readable in both the old Czech and the new English form")

    # 5) grafy: v kreslicích funkcích nejsou české popisky
    plots = {"fittovani_orbit_kompaktni.py": ("plot_fit",), "fittovani_orbit_puvodni.py": ("plot_fit",), "citlivost_obecna.py": ("figures",),
             "charakterizace_pm.py": ("plot_group",), "porovnani_modelu.py": ("plot_models",),
             "tess_lombscargle_kompaktni.py": ("spectrum_plot", "neighbourhood_panels", "evolution_plot", "combined_evolution_plot", "fm_plot")}
    for name, functions in plots.items():
        assert not strings(name, functions), (name, strings(name, functions))
    allowed = {"vše", "hlavní (D)", "vše – před vyloučením kandidátů", "|ΔA|/medián(A)"}       # klíče dat, v grafu se překládají
    assert strings("statistika_vzorku.py", ("plots",)) <= allowed, strings("statistika_vzorku.py", ("plots",)) - allowed
    print("[5] no Czech labels in the plotting functions")

    # 6) proměnnost: soubor anglicky, aplikace česky; starý český popis zůstane
    import charakterizace_pm as V
    common = dict(common_delay=False, common_amplitude=False)
    mode = dict(n_segments=30, amp_variable=True, side_peak_offset_d_inv=0.0123, side_peak_snr=9, side_peak_symmetry=.1, amp_period_d=81.3)
    amp = dict(n_segments=30, amp_variable=True, amp_period_fap=1e-4, amp_period_d=55.5)
    cases = [(mode, common), (dict(n_segments=3), common), (dict(n_segments=30), common), (amp, common),
             (dict(amp, side_peak_snr=9, side_peak_symmetry=.8), common), (dict(n_segments=30, amp_variable=True, coupling_rho=-.8, coupling_p=1e-4), common),
             (dict(n_segments=30, delay_variable=True, delay_period_fap=1e-4, delay_period_d=70.2), common),
             (dict(n_segments=30, amp_variable=True, amp_trend_sigma=9, amp_trend_pct_per_year=-3.2), common),
             (dict(n_segments=30, amp_variable=True), common), (dict(n_segments=30, delay_variable=True), common),
             (dict(n_segments=30, delay_variable=True, amp_variable=True), dict(common_delay=True, common_amplitude=True))]
    for metrics, group in cases:
        cz = "; ".join(V.label_mode(metrics, group)); en = EN.translate(cz)
        assert not EN.CZECH.search(en) and EN.cesky(en) == cz and EN.cesky(cz) == cz, (cz, en, EN.cesky(en))
    print("[6] variability labels: English in files, Czech in the app")
    # 7) spojené podmínky: šablona „{} % od {} d“ smí zachytit už přeložený kus (dřív pád exportu nebo ztracený text)
    year = "Perioda není blízko ½, 1 nebo 2 let (cyklus pozorování TESS) [0.8 % od 365.25 d vs ≥ 5.000 %]"
    en = "Period is not close to ½, 1 or 2 years (TESS observing cycle) [0.8 % from 365.25 d vs ≥ 5.000 %]"
    others = ["x/σx (třída A) [132.5 vs ≥ 5.000]", "Bez nesouhlasu ruční kontroly (revize PM, hodnocení fitu) [žádný vs žádný]",
              "Nejdelší segment vůči orbitální periodě [12.5 % P vs ≤ 10.000 % P]", "Největší mezera v orbitální fázi [0.53 vs ≤ 0.350]"]
    for k in range(1, len(others) + 1):
        for text in ("; ".join([*others[:k], year]), "; ".join([year, *others[:k]]), "; ".join([others[k - 1], year])):
            out = EN.translate(text)
            assert en in out and not EN.CZECH.search(out) and not EN.HELD.search(out) and out.count("; ") == text.count("; "), (text, out)
    assert EN.translate("\ue005 x; třída A") == "\ue005 x; třída A"        # cizí zástupný znak nesmí shodit export
    print("[7] joined conditions with nested templates")
    print("Anglické výstupy ověřeny.")


if __name__ == "__main__":
    main()
