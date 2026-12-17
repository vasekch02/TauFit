#!/usr/bin/env python3
"""Klasifikace kandidátů na dvojhvězdy z HOTOVÝCH orbitálních fitů knihovny hvězd.

Nic nefituje, nestahuje ani nesimuluje: čte fit_result.json (H0/H1, kontrola módů,
alternativní periody), reference.json analýzy (frekvence, příznaky módů), tabulku
proměnnosti, ruční revizi PM (K/P/B) a ruční hodnocení fitů. Výsledek odděluje:

  * sílu důkazů pro společný orbitální signál (třídy A–E, „dosud nevyhodnoceno“),
  * spolehlivost určených parametrů orbity („dobře určená“ / „nejednoznačná“ / „nelze posoudit“).

Porovnání modelů (stejná měření, stejná kovariance, stejné trendy; viz fitter):
  H0: τ_j(t) = b_j + c_j (t − t_ref)
  H1: τ_j(t) = b_j + c_j (t − t_ref) + τ_orb(t)
  Δχ² = χ²₀ − χ²₁,  ΔBIC = BIC₀ − BIC₁ = Δχ² − (k₁ − k₀) ln N   (k₁ − k₀ = 5 orbitálních parametrů).
  Kladné ΔBIC favorizuje orbitu oproti H0. Není to pravděpodobnost binarity ani kalibrovaný test:
  při nulové amplitudě orbity nejsou P, e, ω, T0 určeny (Δχ² nemá rozdělení χ²₅), viz Baluev 2015.

Prahy tříd jsou PRACOVNÍ NÁVRH uživatele pro předvýběr (konfigurovatelné, verze pravidel se ukládá),
nejsou to publikovaná kritéria ani výsledek kalibrace. Ruční verdikt má přednost a ukládá se zvlášť.
Každá hvězda (TIC) je ve výstupu právě jednou.
"""
from __future__ import annotations

import argparse
import copy
from collections import Counter, defaultdict
from datetime import datetime
import hashlib
import json
import math
from pathlib import Path
import re
import sqlite3
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
import knihovna                                    # noqa: E402
from portable import pointer_info, read_folder     # noqa: E402
import prohlizet_orbity                            # noqa: E402

CODE_VERSION = "klasifikace-2"
ORBIT_PARAMETERS = 5                     # P, x, e, ω, T0

CLASSES = {"A": "velmi silný kandidát", "B": "pravděpodobný kandidát", "C": "nejednoznačný případ",
           "D": "bez průkazné detekce", "E": "nedostatečná data", "N": "dosud nevyhodnoceno"}
QUALITY = {"good": "dobře určená", "ambiguous": "nejednoznačná", "unknown": "nelze posoudit"}
YES, NO, UNKNOWN = "ano", "ne", "nevyhodnoceno"

DEFAULT_RULES = {
    "popis": "Pracovní prahy uživatele pro předvýběr. Nejsou to publikovaná kritéria ani výsledek kalibrace.",
    "A": {"delta_bic_min": 10.0, "x_snr_min": 5.0, "independent_modes_min": 2},
    "B": {"delta_bic_min": 6.0, "x_snr_min": 3.0, "independent_modes_min": 2},
    "D": {"delta_bic_max": 2.0},
    "support": {"scale_sigma_k": 3.0, "scale_snr_min": 3.0},
    "residuals": {"reduced_chi2_max": 2.0},
    "orbit": {"alternative_delta_chi2_min": 9.0, "phase_gap_max": 0.35, "cycles_min": 2.0,
              "segment_fraction_max": 0.10, "bound_fraction": 0.002},
    "modes": {"same_mode_tolerance_d_inv": 0.002, "combination_tolerance_d_inv": 0.002,
              "weak_significance": 10.0, "close_peak_rayleigh_factor": 1.0, "min_segments": 12},
    "loo": {"prediction_delta_chi2_min": 9.0, "parameter_sigma_max": 3.0},
    "manual_negative_review_as_D": True,
    # Volitelné: chyby zpoždění přeškálované podle χ²_red (výchozí vypnuto = surové chyby z fitu, jako dřív).
    "rescale_errors": False,
}
ERROR_MODES = {False: "surové chyby", True: "přeškálované chyby (√χ²_red)"}

# Upozornění z poznámek fitteru (starší fity nemají všechna čísla, jen tyto věty).
NOTE_FLAGS = {
    "Některé segmenty přesahují 10 % orbity": "segment_longer_than_10pct",
    "Perioda u hranice prohledávaného intervalu": "period_at_bound",
    "Excentricita blízko horní meze": "e_at_bound",
    "Degenerovaný fit": "degenerate",
    "Špatně podmíněný Jacobian": "ill_conditioned",
    "Excentricita slučitelná s nulou": "e_compatible_zero",
}
REFERENCE_FLAGS = {
    "close_modes_below_segment_rayleigh": "blízký pík pod rozlišením reference",
    "weak_amplitude_formal_significance": "slabý mód",
    "phase_poorly_constrained": "špatně určená fáze",
    "ill_conditioned_model": "špatně podmíněná reference",
    "frequency_at_refinement_bound": "frekvence na mezi zpřesnění",
}
INSUFFICIENT = re.compile(r"méně než|Nedostatek|nezůstala použitelná|Málo měření|too few|Pouze \d+ různých segmentů", re.I)


# ------------------------------------------------------------------ pomocné

def num(value):
    try:
        v = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return v if math.isfinite(v) else None


def fmt(value, digits=3):
    if value is None:
        return "—"
    if isinstance(value, bool):
        return YES if value else NO
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        if value == 0:
            return "0"
        if abs(value) >= 1e5 or abs(value) < 1e-3:
            return f"{value:.{digits}g}"
        return f"{value:.{digits}f}" if abs(value) < 100 else f"{value:.1f}"
    return str(value)


def _json(path):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return None


def classification_dir(project):
    return knihovna.overview_dir(project) / "klasifikace"


def rules_path(project):
    return classification_dir(project) / "pravidla.json"


def verdicts_path(project):
    return classification_dir(project) / "rucni_verdikty.csv"


def merge(base, extra):
    out = copy.deepcopy(base)
    for key, value in (extra or {}).items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = merge(out[key], value)
        elif key in out:
            out[key] = value
    return out


def validate_rules(rules):
    """Prahy musí být konečná nezáporná čísla (manual_negative_review_as_D je ano/ne)."""
    for section, defaults in DEFAULT_RULES.items():
        if not isinstance(defaults, dict):
            continue
        values = rules.get(section)
        if not isinstance(values, dict):
            raise ValueError(f"Chybí skupina prahů {section}.")
        for key in defaults:
            value = values.get(key)
            if type(value) not in (int, float) or num(value) is None or value < 0:
                raise ValueError(f"Neplatný práh {section}.{key}: {value!r}")
            if key in ("independent_modes_min", "min_segments") and (value < 1 or value % 1):
                raise ValueError(f"{section}.{key} musí být kladné celé číslo.")
            if key in ("phase_gap_max", "segment_fraction_max", "bound_fraction") and value > 1:
                raise ValueError(f"{section}.{key} je podíl v rozsahu 0 až 1.")
    if not isinstance(rules.get("manual_negative_review_as_D"), bool):
        raise ValueError("manual_negative_review_as_D musí být true/false.")
    if not isinstance(rules.get("rescale_errors"), bool):
        raise ValueError("rescale_errors musí být true/false.")
    if any(rules["A"][k] < rules["B"][k] for k in ("delta_bic_min", "x_snr_min", "independent_modes_min")):
        raise ValueError("Prahy třídy A nesmí být mírnější než prahy třídy B.")
    return rules


def load_rules(project):
    path = rules_path(project)
    try:
        saved = json.loads(path.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        return copy.deepcopy(DEFAULT_RULES)
    except ValueError as exc:
        raise ValueError(f"Poškozený soubor pravidel {path}. Oprav JSON nebo obnov zálohu.") from exc
    if not isinstance(saved, dict) or not isinstance(saved.get("pravidla", saved), dict):
        raise ValueError(f"Neplatný formát pravidel v {path}.")
    return validate_rules(merge(DEFAULT_RULES, saved.get("pravidla", saved)))


def rules_id(rules):
    text = json.dumps(rules, sort_keys=True, ensure_ascii=False)
    return f"{CODE_VERSION}/{hashlib.sha256(text.encode()).hexdigest()[:10]}"


def save_rules(project, values):
    rules = validate_rules(merge(DEFAULT_RULES, values))
    path = rules_path(project)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = dict(pravidla=rules, verze=rules_id(rules), zmeneno=datetime.now().astimezone().isoformat(timespec="seconds"))
    with knihovna.atomic_output(path) as stream:
        json.dump(payload, stream, ensure_ascii=False, indent=2, allow_nan=False)
    return rules


# ------------------------------------------------------------------ ruční verdikty

VERDICT_FIELDS = ["tic", "verdikt", "duvod", "metoda", "zmeneno", "verze_pravidel", "navrh_aplikace", "fit"]


def load_verdicts(project, problems=None):
    """problems=None: přísně (před zápisem). Se seznamem: vadné řádky přeskočí a nahlásí (jen čtení)."""
    out = {}
    path = verdicts_path(project)
    for row in knihovna.manual_rows(path, VERDICT_FIELDS, problems):
        try:
            tic = knihovna.tic_name(row["tic"])
        except ValueError:
            tic = None
        if tic is None or tic in out or row["verdikt"] not in CLASSES:
            message = f"Neplatný nebo duplicitní verdikt {tic or row.get('tic')} v {path}."
            if problems is None:
                raise ValueError(message)
            problems.append(message + " Řádek přeskočen.")
            continue
        out[tic] = row
    return out


def save_verdict(project, tic, verdict, reason="", method="", proposal="", fit="", rules_version=""):
    """verdict '' = zrušit ruční verdikt. Ruční verdikt se při změně prahů nemění."""
    tic = knihovna.tic_name(tic)
    if verdict and verdict not in CLASSES:
        raise ValueError("Neznámá třída.")
    if verdict and not str(reason).strip():
        raise ValueError("Ruční verdikt potřebuje důvod.")
    with knihovna.manual_lock:
        return _update_verdict(project, tic, verdict, reason, method, proposal, fit, rules_version)


def _update_verdict(project, tic, verdict, reason, method, proposal, fit, rules_version):
    rows = load_verdicts(project)
    rows.pop(tic, None)
    if verdict:
        rows[tic] = dict(tic=tic, verdikt=verdict, duvod=str(reason)[:1000], metoda=str(method)[:200] or "ruční kontrola v TauFitu",
                         zmeneno=datetime.now().astimezone().isoformat(timespec="seconds"),
                         verze_pravidel=rules_version, navrh_aplikace=proposal, fit=fit)
    ordered = sorted(rows.values(), key=lambda r: int(r["tic"][4:]))
    knihovna.write_csv(verdicts_path(project), ordered, VERDICT_FIELDS)
    return rows.get(tic)


def load_review_rows(project, problems=None):
    """Ruční revize PM: K/P/B a vybrané módy po kadencích (jen čtení). Chyba databáze: bez seznamu problems
    výjimka, jinak varování (přehled se ukáže, export a statistika se zastaví)."""
    path = knihovna.overview_dir(project) / "revize" / "revize.sqlite3"
    out = defaultdict(dict)
    if not path.is_file():
        return out
    try:
        with knihovna.sql(path.as_uri() + "?mode=ro", uri=True) as db:
            for tic, cad, status, modes, reason, note, updated in db.execute(
                    "SELECT tic, cad, status, modes, reason, note, updated FROM reviews"):
                out[knihovna.norm_tic(tic)][cad] = dict(status=status, modes=modes or "", reason=reason or "",
                                                        note=note or "", updated=updated or "")
    except sqlite3.Error as exc:
        message = f"Ruční revize nelze načíst z {path} ({exc}). Hvězdy bez fitu se proto zobrazují jako nevyhodnocené; zavři revizi nebo zkontroluj databázi a obnov přehled."
        if problems is None:
            raise ValueError(message) from exc
        problems.append(message)
        return defaultdict(dict)
    return out


# ------------------------------------------------------------------ podklady fitu

def reference_modes(folder):
    """{mód: řádek reference.json} a medián délky PM segmentu z pm.csv; None, když složka není dostupná."""
    if not folder:
        return None, None
    folder = Path(folder)
    if (folder / "odkaz.json").is_file():
        folder = read_folder(folder)
    ref = _json(folder / "reference.json")
    widths = []
    for row in knihovna.read_csv(folder / "pm.csv"):
        a, b = num(row.get("t_start_btjd")), num(row.get("t_end_btjd"))
        if a is not None and b is not None and b > a:
            widths.append(b - a)
    modes = {m.get("mode"): m for m in (ref or {}).get("modes", []) if m.get("mode")} if ref else None
    widths.sort()
    return modes, (widths[len(widths) // 2] if widths else None)


def series_info(payload, star_analysis):
    """Série fitu (kadence:mód) → kadence, původní mód, frekvence, reference všech módů dané kadence."""
    out = {}
    joint = payload.get("joint_cadences") or {}
    cache = {}

    def ref_for(cadence, source):
        if cadence not in cache:
            modes, width = reference_modes(source)
            if modes is None:      # zdroj z doby fitu není dostupný → analýza v projektu (i přes odkaz)
                local = star_analysis / str(cadence)
                if local.is_dir():
                    modes, width = reference_modes(local)
            cache[cadence] = (modes, width)
        return cache[cadence]

    if joint.get("series"):
        folders = {str(s.get("cadence")): s.get("source_folder") for s in joint.get("sources", [])}
        for s in joint["series"]:
            cadence = str(s.get("cadence"))
            modes, width = ref_for(cadence, folders.get(cadence))
            freqs = [num(f) for f in s.get("frequencies_d_inv") or [] if num(f) is not None]
            original = s.get("original_mode")
            if not freqs and modes and original in modes:
                freqs = [num(modes[original].get("frequency_d_inv"))]
            out[s.get("series")] = dict(cadence=cadence, mode=original, frequency=freqs[0] if freqs else None,
                                        reference=modes, segment_days=width)
    else:
        cadence = str(payload.get("cadence"))
        modes, width = ref_for(cadence, payload.get("source_folder"))
        for mode in payload.get("modes") or []:
            f = num(modes[mode].get("frequency_d_inv")) if modes and mode in modes else None
            out[mode] = dict(cadence=cadence, mode=mode, frequency=f, reference=modes, segment_days=width)
    return out


# ------------------------------------------------------------------ vyhodnocení jednoho fitu

def condition(cid, group, text, value, limit, result, note=""):
    return dict(id=cid, skupina=group, podminka=text, hodnota=value, mez=limit, vysledek=result, poznamka=note)


def model_comparison(payload):
    """H0 vs H1 na stejných měřeních se stejnou kovariancí; vlastní přepočet ΔBIC a kontrola uloženého znaménka."""
    d = payload.get("diagnostics") or {}
    chi1, chi0 = num(payload.get("chi2")), num(d.get("null_ephemeris_chi2"))
    n = payload.get("n_measurements")
    k1 = d.get("n_parameters") or len(payload.get("covariance_parameter_order") or []) or None
    args = payload.get("arguments") or {}
    out = dict(N=n, k1=k1, chi2_1=chi1, chi2_0=chi0, drift=not args.get("no_drift", False),
               covariance=payload.get("covariance_kind"), stored_delta_bic=num(d.get("delta_BIC_null_minus_orbit")))
    if chi0 is None:
        out.update(available=False, reason="Fit neobsahuje χ² modelu bez orbity (starší výsledek bez diagnostik).")
        return out
    if (chi1 is None or type(n) is not int or type(k1) is not int
            or not n > k1 >= ORBIT_PARAMETERS or min(chi1, chi0) < 0):
        out.update(available=False, reason="Neúplné nebo neplatné χ², N či počet parametrů. Porovnání vyžaduje N > k₁ ≥ 5 a nezáporná χ².")
        return out
    k0 = k1 - ORBIT_PARAMETERS
    dchi = chi0 - chi1
    dbic = dchi - (k1 - k0) * math.log(n)
    # Pro gaussovské chyby se známou kovariancí je −2 ln L = χ² + konstanta (stejná pro oba modely):
    # BIC = χ² + k ln N, AIC = χ² + 2k, AICc = AIC + 2k(k+1)/(N − k − 1). Absolutní hodnoty jen do společné konstanty.
    corr = lambda k: 2 * k * (k + 1) / (n - k - 1) if n - k - 1 > 0 else None
    aic0, aic1 = chi0 + 2 * k0, chi1 + 2 * k1
    aicc0 = aic0 + corr(k0) if corr(k0) is not None else None
    aicc1 = aic1 + corr(k1) if corr(k1) is not None else None
    out.update(available=True, k0=k0, dof_1=n - k1, dof_0=n - k0,
               reduced_chi2_1=chi1 / (n - k1) if n > k1 else None, reduced_chi2_0=chi0 / (n - k0) if n > k0 else None,
               delta_chi2=dchi, delta_bic=dbic, penalty=(k1 - k0) * math.log(n),
               bic_0=chi0 + k0 * math.log(n), bic_1=chi1 + k1 * math.log(n), aic_0=aic0, aic_1=aic1,
               delta_aic=aic0 - aic1, aic_penalty=2 * (k1 - k0),
               aicc_0=aicc0, aicc_1=aicc1, delta_aicc=aicc0 - aicc1 if None not in (aicc0, aicc1) else None)
    # Volitelné přeškálování chyb: σ → σ·√max(1, χ²_red,1) pro obě hypotézy (stejná data) ⇒ Δχ² / max(1, χ²_red,1).
    # Chyby se nikdy nezmenšují. Ekvivalentně: práh ΔBIC škálovaný hvězdu po hvězdě, Δχ² > χ²_red·(práh + 5 ln N).
    red1 = out["reduced_chi2_1"]
    scale = max(1.0, red1) if red1 is not None else 1.0
    out.update(chi2_scale=scale, sigma_factor=math.sqrt(scale), delta_chi2_scaled=dchi / scale,
               delta_bic_scaled=dchi / scale - (k1 - k0) * math.log(n), delta_aic_scaled=dchi / scale - 2 * (k1 - k0))
    stored = out["stored_delta_bic"]
    out["stored_matches"] = None if stored is None else abs(stored - dbic) <= 1e-6 * max(1.0, abs(dbic))
    return out


def harmonic_of(f, others, tol):
    """Je f harmonickou (2–4×) nebo kombinací (f_i ± f_j) jiných frekvencí? Vrací popis nebo ''."""
    for name, g in others:
        for n in (2, 3, 4):
            if abs(f - n * g) <= tol:
                return f"{n}×{name}"
    items = list(others)
    for i, (a, fa) in enumerate(items):
        for b, fb in items[i:]:
            if abs(f - (fa + fb)) <= tol:
                return f"{a}+{b}"
            if abs(f - abs(fa - fb)) <= tol:
                return f"|{a}−{b}|"
    return ""


def mode_table(payload, info, rules, rescale=False):
    """Shoda módů: škála s_j společného zpoždění (podmíněná kontrola při fixní orbitě).
    rescale: chyba σₛ módu × √max(1, χ²_red módu) – přesné pro tuto kontrolu (vážená regrese jednoho módu)."""
    sup, mrules, rmax = rules["support"], rules["modes"], rules["residuals"]["reduced_chi2_max"]
    rows = []
    for check in payload.get("mode_checks") or []:
        series = check.get("mode")
        meta = info.get(series, {})
        s, ss_raw = num(check.get("scale_of_common_delay")), num(check.get("sigma_scale_conditional"))
        red = num(check.get("reduced_chi2"))
        factor = math.sqrt(max(1.0, red)) if red is not None else 1.0
        ss = ss_raw * factor if rescale and ss_raw is not None else ss_raw
        valid = s is not None and ss is not None and ss > 0
        snr = s / ss if valid else None
        dev = abs(s - 1) / ss if valid else None
        support = bool(valid and dev <= sup["scale_sigma_k"] and snr >= sup["scale_snr_min"])
        significant = bool(valid and abs(snr) >= sup["scale_snr_min"])
        antiphase = bool(valid and s + sup["scale_sigma_k"] * ss < 0)
        warnings = []
        if not valid:
            warnings.append("neplatná nebo chybějící chyba škály")
        if rescale and red is None:
            warnings.append("χ²_red módu chybí: chyba nepřeškálována")
        if red is not None and red > rmax:
            warnings.append(f"rezidua: χ²_red = {fmt(red, 2)} > {fmt(rmax)}")
        ref = meta.get("reference") or {}
        own = ref.get(meta.get("mode")) if meta.get("mode") else None
        for flag in (own or {}).get("flags", []):
            if flag in REFERENCE_FLAGS:
                warnings.append(REFERENCE_FLAGS[flag])
        significance = num((own or {}).get("amplitude_significance"))
        if significance is not None and significance < mrules["weak_significance"] and "slabý mód" not in warnings:
            warnings.append(f"slabý mód (A/σA = {fmt(significance, 1)})")
        close, close_text = None, ""
        f = meta.get("frequency")
        width = meta.get("segment_days")
        if f is not None and ref:
            others = [num(m.get("frequency_d_inv")) for k, m in ref.items() if k != meta.get("mode")]
            others = [g for g in others if g is not None]
            if others and width:
                nearest = min(abs(f - g) for g in others)
                limit = mrules["close_peak_rayleigh_factor"] / width
                close = nearest < limit
                close_text = f"nejbližší pík {fmt(nearest, 4)} d⁻¹, 1/T segmentu {fmt(1 / width, 4)} d⁻¹"
                if close:
                    warnings.append("blízký pík pod 1/T segmentu (riziko záznějů)")
        combination = ""
        if f is not None and ref:
            others = [(k, num(m.get("frequency_d_inv"))) for k, m in ref.items() if k != meta.get("mode")]
            combination = harmonic_of(f, [(k, g) for k, g in others if g is not None and g < f],
                                      mrules["combination_tolerance_d_inv"])
            if combination:
                warnings.append(f"harmonická/kombinační frekvence ({combination})")
        status = ("podporuje" if support else "protifáze" if antiphase
                  else "neshoda" if significant else "slabý signál" if valid else "nelze vyhodnotit")
        rows.append(dict(series=series, cadence=meta.get("cadence") or str(payload.get("cadence")), mode=meta.get("mode") or series,
                         frequency=f, n_segments=check.get("n_segments"), scale=s, sigma_scale=ss_raw, sigma_scale_used=ss,
                         error_factor=factor if rescale else 1.0, mode_error_factor=factor, rescaled=rescale, scale_snr=snr,
                         deviation_sigma=dev, reduced_chi2=red, supports=support, significant=significant,
                         antiphase=antiphase, close_peak=close, close_text=close_text, combination=combination,
                         reference_available=bool(ref), status=status, fitter_status=check.get("status", ""),
                         warnings=warnings, note="Podmíněná kontrola při fixní společné orbitě; chyby orbity nejsou zahrnuty."))
    # Nezávislé pulsace: stejná frekvence v různých kadencích = stejný mód změřený vícekrát.
    tol = rules["modes"]["same_mode_tolerance_d_inv"]
    groups = []
    for row in rows:
        key = None
        for g in groups:
            if row["frequency"] is not None and g["frequency"] is not None and abs(row["frequency"] - g["frequency"]) <= tol:
                key = g
            elif row["frequency"] is None and g["frequency"] is None and row["mode"] == g["mode"]:
                key = g     # bez frekvencí konzervativně: stejný název módu v různých kadencích = možná stejný mód
            if key:
                break
        if key is None:
            key = dict(id=f"P{len(groups) + 1}", frequency=row["frequency"], mode=row["mode"], rows=[])
            groups.append(key)
        key["rows"].append(row)
        row["group"] = key["id"]
    return rows, groups


def orbit_quality(payload, comparison, rules, rescale=False):
    o = rules["orbit"]
    # Přeškálování: kovariance parametrů × χ²_red (σ × √χ²_red), Δχ² konkurenčních period ÷ χ²_red.
    chi_scale = comparison.get("chi2_scale", 1.0) if rescale and comparison.get("available") else 1.0
    sig_f = math.sqrt(chi_scale)
    params = payload.get("parameters") or {}
    d = payload.get("diagnostics") or {}
    args = payload.get("arguments") or {}
    notes = " ".join(prohlizet_orbity.note_list(payload.get("notes")))
    note_flags = {flag for text, flag in NOTE_FLAGS.items() if text in notes}
    value = lambda k: num((params.get(k) or {}).get("value"))
    sigma = lambda k: num((params.get(k) or {}).get("sigma"))
    P, sP, x, sx, e, se = value("P_orb_days"), sigma("P_orb_days"), value("a1_sini_c_s"), sigma("a1_sini_c_s"), value("e"), sigma("e")
    checks = []
    if P is None or P <= 0 or x is None or x < 0:
        return dict(state="unknown", checks=[condition("orbit_params", "kvalita", "Parametry orbity", "chybí", "", UNKNOWN)],
                    warnings=["fit nemá parametry orbity"])
    xsnr_raw = x / sx if sx and sx > 0 else None
    xsnr_scaled = xsnr_raw / math.sqrt(comparison["chi2_scale"]) if xsnr_raw is not None and comparison.get("available") else xsnr_raw
    xsnr = xsnr_raw / sig_f if xsnr_raw is not None else None
    checks.append(condition("x_snr", "kvalita", "x = a₁ sin i / c je určené (x/σx" + (", přeškálované chyby)" if rescale else ")"),
                            fmt(xsnr, 2), f"≥ {fmt(rules['B']['x_snr_min'])}",
                            UNKNOWN if xsnr is None else YES if xsnr >= rules["B"]["x_snr_min"] else NO,
                            f"surové x/σx = {fmt(xsnr_raw, 2)}, σ × {fmt(sig_f, 3)}" if rescale and sig_f > 1 else ""))
    cycles = num(d.get("cycles_covered"))
    checks.append(condition("cycles", "kvalita", "Časová základna / perioda (počet orbit)", fmt(cycles, 2), f"≥ {fmt(o['cycles_min'])}",
                            UNKNOWN if cycles is None else YES if cycles >= o["cycles_min"] else NO))
    gap = num(d.get("maximum_orbital_phase_gap"))
    checks.append(condition("phase_gap", "kvalita", "Největší mezera v orbitální fázi", fmt(gap, 2), f"≤ {fmt(o['phase_gap_max'])}",
                            UNKNOWN if gap is None else YES if gap <= o["phase_gap_max"] else NO))
    alts = [a for a in payload.get("alternatives") or [] if isinstance(a, dict) and num(a.get("delta_chi2")) is not None]
    rival = min((num(a["delta_chi2"]) / chi_scale for a in alts), default=None)
    checks.append(condition("alternatives", "kvalita", "Konkurenční perioda (nejmenší Δχ² proti nejlepší)", fmt(rival, 2) if alts else "žádná",
                            f"≥ {fmt(o['alternative_delta_chi2_min'])}",
                            YES if rival is None or rival >= o["alternative_delta_chi2_min"] else NO,
                            ("Δχ² ÷ χ²_red = " + fmt(chi_scale, 3) + ". " if rescale and chi_scale > 1 else "") + "; ".join(f"P = {fmt(num(a.get('P_orb_days')), 4)} d, Δχ² = {fmt(num(a.get('delta_chi2')), 2)}" for a in alts[:5])))
    bounds = d.get("period_bounds_days") or []
    at_bound, bound_note = None, ""
    if len(bounds) == 2 and num(bounds[0]) and num(bounds[1]):
        lo, hi = float(bounds[0]), float(bounds[1])
        tol = max(o["bound_fraction"] * (hi - lo), sP or 0)
        at_bound = P - lo < tol or hi - P < tol
        if at_bound and hi - P < tol:
            span = cycles * P if cycles else None
            if span and abs(hi - span / 2) <= 0.01 * hi:
                bound_note = "P_max = základna/2: perioda na mezi je vynucena nastavením (dvě orbity)."
    elif "period_at_bound" in note_flags:
        at_bound = True
    checks.append(condition("period_bound", "kvalita", "Perioda není na hranici hledání", fmt(P, 4) + (f" ∈ [{fmt(num(bounds[0]), 4)}, {fmt(num(bounds[1]), 4)}]" if len(bounds) == 2 else ""),
                            "ne na mezi", UNKNOWN if at_bound is None else NO if at_bound else YES, bound_note))
    emax = num(args.get("e_max"))
    e_bound = None
    if e is not None and emax:
        e_bound = e > 0.97 * emax or (se is not None and e + 3 * se >= emax)
    elif "e_at_bound" in note_flags:
        e_bound = True
    checks.append(condition("e_bound", "kvalita", "Excentricita není u horní meze", fmt(e, 3) + (f" ± {fmt(se, 3)}" if se else ""),
                            f"< 0,97·e_max ({fmt(emax)})" if emax else "e_max neznámé", UNKNOWN if e_bound is None else NO if e_bound else YES))
    rank, npar = num(d.get("covariance_rank")), num(d.get("n_parameters"))
    degenerate = None
    if rank is not None and npar:
        degenerate = rank < npar
    if "degenerate" in note_flags or "ill_conditioned" in note_flags:
        degenerate = True
    checks.append(condition("degenerate", "kvalita", "Kovariance parametrů je úplná (bez degenerace)",
                            f"hodnost {rank}/{npar}" if rank is not None else "—", "plná hodnost",
                            UNKNOWN if degenerate is None else NO if degenerate else YES))
    red = comparison.get("reduced_chi2_1") if comparison.get("available") else num(payload.get("reduced_chi2"))
    rmax = rules["residuals"]["reduced_chi2_max"]
    checks.append(condition("red_chi2", "kvalita", "Redukované χ² orbitálního modelu", fmt(red, 2), f"≤ {fmt(rmax)}",
                            UNKNOWN if red is None else YES if red <= rmax else NO))
    limit = o["segment_fraction_max"]
    width = num(d.get("maximum_segment_days"))
    if width is not None and width >= 0:
        fraction = width / P
        segment_state = YES if fraction <= limit else NO
        segment_value = f"{fmt(100 * fraction, 3)} % P"
        note = f"Nejdelší použitý segment má {fmt(width, 4)} d."
    else:
        # Starší fitter ukládal jen informaci, zda některý segment překročil 10 % P.
        long = "segment_longer_than_10pct" in note_flags
        segment_state = (NO if long and limit <= .1 else YES if not long and limit >= .1 else UNKNOWN)
        segment_value = "> 10 % P" if long else "≤ 10 % P"
        note = "Starší fit rozlišuje jen mez 10 % P."
        if segment_state == UNKNOWN:
            note += " Pro zvolený práh je potřeba nový fit se záznamem délky segmentů."
    checks.append(condition("segments", "kvalita", "Nejdelší segment vůči orbitální periodě", segment_value,
                            f"≤ {fmt(limit * 100)} % P", segment_state, note))
    warnings = []
    if e is not None and (e < 0.02 or (se is not None and e < 3 * se)):
        warnings.append("Téměř kruhová orbita: ω a T₀ nejsou spolehlivě určeny (perioda může být dobrá).")
    if any(c["vysledek"] == NO and c["id"] in ("alternatives", "period_bound") for c in checks):
        warnings.append("Nejistá perioda sama o sobě nevyvrací společnou modulaci.")
    results = [c["vysledek"] for c in checks]
    state = "ambiguous" if NO in results else "good" if UNKNOWN not in results else "unknown"
    if state == "unknown" and results.count(UNKNOWN) <= 2 and NO not in results:
        state = "good" if all(c["vysledek"] != UNKNOWN for c in checks if c["id"] in ("x_snr", "alternatives", "period_bound", "segments")) else "unknown"
    return dict(state=state, checks=checks, warnings=warnings, P=P, sP=sP, x=x, sx=sx, xsnr=xsnr, xsnr_raw=xsnr_raw,
                xsnr_scaled=xsnr_scaled, rescaled=rescale, e=e, se=se,
                omega=num((params.get("omega_rad") or {}).get("value")), somega=num((params.get("omega_rad") or {}).get("sigma")),
                T0=num((params.get("T0_days") or {}).get("value")), sT0=num((params.get("T0_days") or {}).get("sigma")),
                fm=num(((payload.get("derived") or {}).get("mass_function") or {}).get("value")),
                sfm=num(((payload.get("derived") or {}).get("mass_function") or {}).get("sigma")),
                alternatives=alts)


def K_num(value):
    return num(value)


def current_loo(loo, groups, rules):
    """Znovu posuď uložené predikce pro aktuální prahy a podporující série bez nového fitu."""
    if not loo or not loo.get("groups"):
        return loo
    independent = {tuple(sorted(m["series"] for m in g["rows"])): g for g in groups
                   if not any(m["combination"] for m in g["rows"])}
    entries = copy.deepcopy(loo["groups"])
    if len(entries) != len(independent) or {tuple(sorted(e["series"])) for e in entries} != set(independent):
        return dict(stable=None, summary="zastaralé (jiné skupiny módů)",
                    note="Skupiny pulsací se změnily. Spusť kontrolu vynechání módu znovu.")
    for e in entries:
        group = independent[tuple(sorted(e["series"]))]
        e["supports"] = any(m["supports"] for m in group["rows"])
        e["group"] = group["id"]
        e["state"] = prediction_state(e, rules)
    return summarize_loo(dict(loo, groups=entries))


def prediction_state(entry, rules):
    s, sigma, dchi, dp, dx = (num(entry.get(k)) for k in ("scale", "sigma_scale", "delta_chi2_pred", "delta_P_sigma", "delta_x_sigma"))
    if None in (s, sigma, dchi, dp, dx) or sigma <= 0:
        return "nelze vyhodnotit"
    consistent = abs(s - 1) <= rules["support"]["scale_sigma_k"] * sigma
    informative = abs(s) / sigma >= rules["support"]["scale_snr_min"]
    params_ok = max(dp, dx) <= rules["loo"]["parameter_sigma_max"]
    if informative and (not consistent or not params_ok):
        return "v rozporu"
    if not params_ok:
        return "nestabilní parametry"
    if informative and dchi >= rules["loo"]["prediction_delta_chi2_min"]:
        return "předpověď potvrzena"
    return "neinformativní (slabá série)"


def summarize_loo(out):
    groups = out["groups"]
    supporting = [e for e in groups if e["supports"]]
    if any(e["state"] in ("v rozporu", "nestabilní parametry") for e in groups):
        stable = False
    elif not supporting or any(e["state"] == "nelze vyhodnotit" for e in supporting):
        stable = None
    else:
        stable = all(e["state"] == "předpověď potvrzena" for e in supporting)
    counts = Counter(e["state"] for e in groups)
    title = "stabilní" if stable else "nestabilní" if stable is False else "nelze vyhodnotit"
    return dict(out, stable=stable, summary=title + " (" + ", ".join(f"{k}: {v}" for k, v in counts.items()) + ")")


def evaluate_fit(payload, star_analysis, rules, loo=None, review_negative=False, fit_rating=""):
    """Důkazy pro společnou orbitu (třída) a kvalita orbity – odděleně. Nic se nepočítá znovu z dat.
    Vyhodnotí se v režimu chyb podle pravidel (rescale_errors) a pro srovnání i v druhém režimu (jen návrh)."""
    info = series_info(payload, star_analysis)
    comparison = model_comparison(payload)
    active = bool(rules.get("rescale_errors"))
    ev = _evaluate(payload, info, comparison, rules, active, loo, review_negative, fit_rating)
    other = _evaluate(payload, info, comparison, rules, not active, loo, review_negative, fit_rating)
    factor = comparison.get("sigma_factor")
    q = ev["quality"]
    q["scaled_errors"] = {key: q[key] * factor if factor is not None and q.get(key) is not None else None
                          for key in ("sP", "sx", "se", "somega", "sT0", "sfm")}
    ev["error_mode"] = ERROR_MODES[active]
    ev["rescaled"] = active
    ev["alternative"] = dict(rescaled=not active, error_mode=ERROR_MODES[not active], proposal=other["proposal"],
                             reason=other["reason"], independent=other["independent"], supporting=other["supporting"],
                             quality=other["quality"]["state"], xsnr=other["quality"].get("xsnr"))
    return ev


def _evaluate(payload, info, comparison, rules, rescale, loo, review_negative, fit_rating):
    modes, groups = mode_table(payload, info, rules, rescale)
    quality = orbit_quality(payload, comparison, rules, rescale)
    A, B = rules["A"], rules["B"]
    supporting = [g for g in groups if any(r["supports"] for r in g["rows"])]
    independent = [g for g in supporting if not any(r["combination"] for r in g["rows"])]
    freq_known = all(g["frequency"] is not None for g in supporting)
    antiphase_groups = [g for g in groups if any(r["antiphase"] for r in g["rows"])]
    conflicts = [r for r in modes if r["significant"] and not r["supports"]]
    pb2 = bool(supporting and any(any(r["antiphase"] and r["sigma_scale_used"] and abs(r["scale"] + 1) <= rules["support"]["scale_sigma_k"] * r["sigma_scale_used"]
                                          for r in g["rows"]) for g in antiphase_groups))
    conds = []
    raw_dbic, scaled_dbic = comparison.get("delta_bic"), comparison.get("delta_bic_scaled")
    dbic = scaled_dbic if rescale else raw_dbic
    chi_scale = comparison.get("chi2_scale")
    if rescale:
        bic_text, bic_note = "ΔBIC s přeškálovanými chybami = Δχ²/max(1, χ²_red) − 5 ln N", f"max(1, χ²_red) = {fmt(chi_scale, 3)}; surové ΔBIC = {fmt(raw_dbic, 2)}"
    else:
        bic_text = "ΔBIC = BIC₀ − BIC₁"
        bic_note = f"S přeškálovanými chybami (χ²_red = {fmt(chi_scale, 3)}): {fmt(scaled_dbic, 2)}" if chi_scale and chi_scale > 1 else ""
    for cls in ("A", "B"):
        conds.append(condition(f"dbic_{cls}", "důkaz", f"{bic_text} (třída {cls})", fmt(dbic, 2), f"> {fmt(rules[cls]['delta_bic_min'])}",
                               UNKNOWN if dbic is None else YES if dbic > rules[cls]["delta_bic_min"] else NO, bic_note))
        xs = quality.get("xsnr")
        conds.append(condition(f"x_{cls}", "důkaz", f"x/σx{' (přeškálované chyby)' if rescale else ''} (třída {cls})", fmt(xs, 2), f"≥ {fmt(rules[cls]['x_snr_min'])}",
                               UNKNOWN if xs is None else YES if xs >= rules[cls]["x_snr_min"] else NO))
        need = rules[cls]["independent_modes_min"]
        conds.append(condition(f"modes_{cls}", "důkaz", f"Nezávislé podporující módy (třída {cls})", str(len(independent)),
                               f"≥ {need}", (YES if len(independent) >= need else NO) if modes else UNKNOWN,
                               "" if freq_known else "Chybí frekvence některých módů: nezávislost odhadnuta konzervativně podle názvu módu."))
    conds.append(condition("no_conflict", "důkaz", "Bez zásadního rozporu módů (protifáze, odlišná amplituda zpoždění)",
                           ", ".join(f"{r['series']} ({r['status']})" for r in conflicts) or "žádný", "žádný významný nesouhlasný mód",
                           (NO if conflicts else YES) if modes else UNKNOWN,
                           ("Dvě konzistentní skupiny v protifázi: možný systém se dvěma pulsujícími složkami (PB2) – k prověření. " if pb2 else "")
                           + ("σₛ každého módu × √max(1, χ²_red módu)." if rescale else "")))
    loo = current_loo(loo, groups, rules)
    loo_state = (loo or {}).get("stable")
    conds.append(condition("loo", "důkaz", "Stabilní predikce při vynechání módu", (loo or {}).get("summary", "nespuštěno"),
                           "stabilní", UNKNOWN if loo_state is None else YES if loo_state else NO,
                           (loo or {}).get("note", "Volitelná kontrola; spouští se zvlášť.")))
    bad_res = [r["series"] for r in modes if r["reduced_chi2"] is not None and r["reduced_chi2"] > rules["residuals"]["reduced_chi2_max"]]
    red = comparison.get("reduced_chi2_1")
    res_ok = None if red is None else (red <= rules["residuals"]["reduced_chi2_max"] and not bad_res)
    conds.append(condition("residuals", "důkaz", "Prověřená rezidua (celkové i po módech χ²_red)",
                           f"{fmt(red, 2)}" + (f"; vysoká: {', '.join(bad_res)}" if bad_res else ""), f"≤ {fmt(rules['residuals']['reduced_chi2_max'])}",
                           UNKNOWN if res_ok is None else YES if res_ok else NO,
                           "Vysoké χ² samo binaritu nevylučuje (hlučný mód, podhodnocené chyby)."
                           + (" Hodnoceno vždy ze surových chyb: přeškálování nadbytek reziduí jen zohlední, nevysvětlí." if rescale else "")))
    sup_rows = [r for g in supporting for r in g["rows"] if r["supports"]]
    beat_known = sup_rows and all(r["close_peak"] is not None for r in sup_rows)
    beating = [r["series"] for r in sup_rows if r["close_peak"] or "blízký pík pod rozlišením reference" in r["warnings"]]
    conds.append(condition("beating", "důkaz", "Prověřené zázněje (blízké píky u podporujících módů)", ", ".join(beating) or ("žádné" if beat_known else "—"),
                           "žádný pík pod 1/T segmentu", (NO if beating else YES if beat_known else UNKNOWN),
                           "" if beat_known else "Chybí reference.json nebo délka segmentů (nepřipojený disk?)."))
    manual_bad = review_negative or fit_rating == "spatny"
    conds.append(condition("manual", "důkaz", "Bez nesouhlasu ruční kontroly (revize PM, hodnocení fitu)", "nesouhlas" if manual_bad else "žádný", "žádný",
                           NO if manual_bad else YES,
                           ("Ruční revize PM: bez změny (B). " if review_negative else "") + ("Fit ručně ohodnocen jako špatný." if fit_rating == "spatny" else "")))
    by = {c["id"]: c["vysledek"] for c in conds}
    need_A = ["dbic_A", "x_A", "modes_A", "no_conflict", "loo", "residuals", "beating", "manual"]
    need_B = ["dbic_B", "x_B", "modes_B", "no_conflict", "manual"]
    if not comparison.get("available"):
        cls, why = "N", comparison.get("reason")
    elif all(by[k] == YES for k in need_A):
        cls, why = "A", "Splněny všechny podmínky třídy A."
    elif all(by[k] == YES for k in need_B):
        missing = [k for k in need_A if by[k] != YES]
        cls, why = "B", "Splněny podmínky třídy B; pro A zbývá: " + ", ".join(next(c["podminka"] for c in conds if c["id"] == k) for k in missing) + "."
    elif dbic is not None and dbic <= rules["D"]["delta_bic_max"] and not supporting:
        cls, why = "D", f"Hledání provedeno, ΔBIC{' (přeškálované chyby)' if rescale else ''} ≤ {fmt(rules['D']['delta_bic_max'])} a žádný podporující mód."
    else:
        failed = [c["podminka"] for c in conds if c["id"] in need_B and c["vysledek"] != YES]
        cls, why = "C", "Nejednoznačné: nesplněno " + "; ".join(failed) + "."
    return dict(proposal=cls, reason=why, loo=loo, conditions=conds, comparison=comparison, modes=modes, groups=groups,
                independent=len(independent), supporting=len(supporting), pb2=pb2, quality=quality)


# ------------------------------------------------------------------ celý projekt

def star_fits(project, star_rows):
    """Aktuální fity hvězd (každá složka orbit se projde jen jednou, i u odkazů na starší projekt)."""
    stars = knihovna.stars_dir(project)
    by_source = {}
    offline = set()
    for r in star_rows:
        orbit = stars / r["tic"] / "orbita"
        if not r.get("orbits") and not orbit.is_dir():     # i neúspěšné fity (not_fitted) mají souhrn
            continue
        info = pointer_info(orbit)
        if info is not None:
            if info["target"] is None:
                offline.add(r["tic"]); continue
            source = Path(info["target"])
            # odkaz vede na složku hvězdy uvnitř orbitalni_fity_* → kořen je o úroveň výš
            if source.name.upper() == r["tic"].upper():
                source = source.parent
        else:
            source = orbit
        by_source.setdefault(str(source), (source, []))[1].append(r["tic"])
    out = defaultdict(list)
    for source, tics in by_source.values():
        try:
            part = prohlizet_orbity.collect(source, Path(project) / ".taufit" / "klasifikace.html", tics)
        except OSError:
            offline.update(tics); continue
        for item in part["items"]:
            if item.get("current"):
                item["folder"] = str(source / item["id"]) if "/fit_" in item["id"] else ""
                out[knihovna.norm_tic(item["tic"])].append(item)
    return out, offline


def insufficient_from_variability(project):
    """TIC → největší počet PM segmentů módu přes kadence (z tabulky proměnnosti; nic se nepočítá)."""
    best = {}
    for row in knihovna.read_csv(knihovna.overview_dir(project) / "promennost" / "charakteristiky_modu.csv"):
        tic = knihovna.norm_tic(row.get("tic"))
        n = num(row.get("n_segments"))
        if n is not None:
            best[tic] = max(best.get(tic, 0), n)
    return best


def choose_fit(items, payloads, ratings):
    def key(item):
        p = payloads.get(item["id"]) or {}
        rating = (ratings.get(item.get("rating_key", "")) or {}).get("hodnoceni", "")
        n_cad = num((p.get("joint_cadences") or {}).get("n_cadences_used")) or 1
        dbic = num((p.get("diagnostics") or {}).get("delta_BIC_null_minus_orbit"))
        if dbic is None:
            dbic = -math.inf
        return ({"dobry": 0, "": 1, "kontrola": 1, "spatny": 3}.get(rating, 1), -n_cad, -dbic)
    return sorted(items, key=key)[0] if items else None


def classify_project(project, star_rows=None, rules=None):
    project = Path(project)
    rules = rules or load_rules(project)
    version = rules_id(rules)
    star_rows = star_rows if star_rows is not None else knihovna.star_status(project)
    problems = []      # vadné ruční soubory: přehled se ukáže s varováním, export a statistika se zastaví
    reviews = load_review_rows(project, problems)
    verdicts = load_verdicts(project, problems)
    ratings = knihovna.load_ratings(knihovna.ratings_file(project), problems)
    fits, offline = star_fits(project, star_rows)
    segments = insufficient_from_variability(project)
    loo_dir = classification_dir(project) / "vynechani_modu"
    import kalibrace_mc                     # až tady: kalibrace sama klasifikaci používá
    calibrations = kalibrace_mc.latest_summaries(project, by_fit=True)
    fap_rows = {(r["tic"], r["scenar"]): r for r in knihovna.read_csv(kalibrace_mc.calibration_dir(project) / "kalibrace_fap.csv")}
    result = []
    for r in star_rows:
        tic = r["tic"]
        T = knihovna.norm_tic(tic)
        review = reviews.get(T, {})
        states = Counter(v["status"] for v in review.values())
        review_negative = bool(states.get("none")) and not states.get("candidate")
        items = fits.get(T, [])
        fitted = [i for i in items if i.get("kind") == "fit" and i.get("folder")]
        failed = [i for i in items if i.get("kind") in ("failed", "error") and not i.get("folder")]
        payloads = {}
        for item in fitted:
            payloads[item["id"]] = _json(Path(item["folder"]) / "fit_result.json")
            item["rating_key"] = knihovna.fit_key(item["tic"], item["cadence"], item["id"].rsplit("/", 1)[-1])
        unreadable = [i["id"] for i in fitted if not isinstance(payloads.get(i["id"]), dict)]
        unreadable.extend(i["id"] for i in items if i.get("kind") in ("error", "partial") and i.get("folder"))
        fitted = [i for i in fitted if i["id"] not in unreadable]
        row = dict(tic=tic, review=", ".join(f"{c}: {knihovna.REVIEW_LABELS.get(v['status'], v['status'])}" for c, v in sorted(review.items())),
                   review_modes="; ".join(f"{c}: {v['modes']}" for c, v in sorted(review.items()) if v["modes"]),
                   rules_version=version, warnings=[], fit=None)
        if unreadable:
            row["warnings"].append("Neúplný nebo nečitelný výstup fitu " + ", ".join(unreadable))
        if fitted:
            item = choose_fit(fitted, payloads, ratings)
            payload = payloads[item["id"]]
            rating = (ratings.get(item["rating_key"]) or {}).get("hodnoceni", "")
            loo = _json(loo_dir / f"{T}.json")
            if loo is not None and not isinstance(loo, dict):
                row["warnings"].append("Neplatný výsledek kontroly vynechání módu.")
                loo = None
            if loo and loo.get("fit_key") != payload.get("key"):
                loo = dict(stable=None, summary="zastaralé (jiný fit)", note="Kontrola vynechání módu byla spočtena pro jiný fit.")
            ev = evaluate_fit(payload, knihovna.stars_dir(project) / tic / "analyza", rules, loo, review_negative, rating)
            white = calibrations.get((tic, "bily", payload.get("key")))
            ev["conditions"].append(condition(
                "fap", "kalibrace", "Kalibrovaná FAP (bílý šum H0, informativní – třídu nemění)",
                f"{fmt(white['FAP'], 3)} (B = {white['B']}, r = {white['r']})" if white and white.get("B") else "nespuštěno",
                "< 0.001 (pracovní)", UNKNOWN if not white or not white.get("B") else YES if white["FAP"] < 0.001 else NO,
                "Podmíněná na ručním výběru módů; korekce na vícenásobné testování v kalibrace_fap.csv." if white else
                "Volitelná Monte Carlo kalibrace se spouští zvlášť."))
            row["loo"] = ev.pop("loo", None)
            mc = {}
            for scenario in kalibrace_mc.SCENARIOS:
                s = calibrations.get((tic, scenario, payload.get("key")))
                if s:
                    q = fap_rows.get((tic, scenario), {})
                    if q.get("beh") != s.get("run") or num(q.get("B")) != s.get("B"):
                        q = {}
                    mc[scenario] = {k: s.get(k) for k in ("scenario_text", "B", "r", "failed", "FAP", "FAP_upper95", "resolution",
                                                          "observed_delta_chi2", "seed", "run", "created", "conditional", "planned",
                                                          "seconds_per_realization", "estimate_hours_all", "criterion", "table",
                                                          "critical_delta_chi2_fap_1e3", "noise")}
                    mc[scenario].update(q_BH=K_num(q.get("q_BH")), family=q.get("rodina_testu"))
            row["mc"] = mc
            row.update(proposal=ev["proposal"], proposal_reason=ev["reason"], evaluation=ev, proposal_alt=ev["alternative"]["proposal"],
                       quality=ev["quality"]["state"], fit=dict(id=item["id"], folder=item["folder"], key=payload.get("key"),
                       created=payload.get("created_utc"), version=payload.get("version"), cadence=payload.get("cadence"),
                       kind=payload.get("fit_kind", "single_dataset"), rating=rating, rating_key=item["rating_key"],
                       modes=payload.get("modes") or [], others=len(fitted) - 1,
                       cadences_used=(payload.get("joint_cadences") or {}).get("used_cadences_s") or [payload.get("cadence")]))
            if len(fitted) > 1:
                row["warnings"].append(f"Hvězda má {len(fitted)} aktuální fity; použit {item['id'].rsplit('/', 2)[-2]} (pravidlo: ručně dobrý, víc kadencí, vyšší ΔBIC).")
            for m in ev["modes"]:
                for w in m["warnings"]:
                    row["warnings"].append(f"{m['series']}: {w}")
            row["warnings"] += ev["quality"]["warnings"]
            if ev["comparison"].get("stored_matches") is False:
                row["warnings"].append("Uložené ΔBIC ve fitu nesouhlasí s přepočtem; použit přepočet Δχ² − (k₁−k₀) ln N.")
        else:
            row.update(quality="unknown", evaluation=None)
            most = segments.get(T)
            reasons = "; ".join(i.get("error", "") for i in failed)
            if tic in offline:
                row.update(proposal="N", proposal_reason="Orbity hvězdy jsou na nepřipojeném disku – nelze vyhodnotit.")
            elif unreadable:
                row.update(proposal="N", proposal_reason="Uložený fit nelze přečíst. Zkontroluj soubory a připojení disku.")
            elif failed and INSUFFICIENT.search(reasons):
                row.update(proposal="E", proposal_reason="Fit nemá dost použitelných měření: " + reasons[:300])
            elif not r.get("analysis"):
                row.update(proposal="N" if r.get("data") else "E",
                           proposal_reason="Hvězda zatím nemá analýzu." if r.get("data") else "Hvězda nemá data.")
            elif most is not None and most < rules["modes"]["min_segments"]:
                row.update(proposal="E", proposal_reason=f"Nejvýše {int(most)} PM segmentů na mód (< {rules['modes']['min_segments']}): binaritu nelze smysluplně testovat.")
            elif review_negative and rules["manual_negative_review_as_D"]:
                row.update(proposal="D", proposal_reason="Doložená negativní ruční revize PM grafů (B – bez změny), metoda: vizuální revize zpoždění v TauFitu. Orbitální hledání neproběhlo.")
            elif failed:
                row.update(proposal="N", proposal_reason="Fit se nepodařil: " + reasons[:300])
            elif states.get("candidate"):
                row.update(proposal="N", proposal_reason="Kandidát (K) bez orbitálního fitu – čeká na fit.")
            else:
                row.update(proposal="N", proposal_reason="Bez orbitálního fitu a bez ručního rozhodnutí.")
        row.setdefault("proposal_alt", row["proposal"])     # bez fitu režim chyb návrh nemění
        manual = verdicts.get(T)
        row["manual"] = manual
        row["final"] = manual["verdikt"] if manual else row["proposal"]
        row["final_source"] = "ruční verdikt" if manual else "návrh aplikace"
        if manual and manual.get("fit") and manual["fit"] != (row["fit"] or {}).get("id"):
            row["warnings"].append("Ruční verdikt patří k jinému fitu. Zkontroluj ho před použitím výsledků.")
        if manual and manual["verdikt"] != row["proposal"]:
            row["warnings"].append(f"Ruční verdikt {manual['verdikt']} se liší od návrhu {row['proposal']} (platí ruční).")
        result.append(row)
    return dict(rows=result, rules=rules, rules_version=version, offline=sorted(offline), project=str(project),
                counts=dict(Counter(r["final"] for r in result)), proposals=dict(Counter(r["proposal"] for r in result)),
                error_mode=ERROR_MODES[bool(rules.get("rescale_errors"))], alt_error_mode=ERROR_MODES[not rules.get("rescale_errors")],
                proposals_alt=dict(Counter(r["proposal_alt"] for r in result)), problems=list(dict.fromkeys(problems)))


# ------------------------------------------------------------------ export

CLASS_FIELDS = ["tic", "navrh_tridy", "navrh_popis", "konecna_trida", "zdroj_verdiktu", "rucni_duvod", "rucni_metoda", "rucni_zmeneno",
                "kvalita_orbity", "zduvodneni", "N", "k0", "k1", "dof0", "dof1", "chi2_0", "chi2_1", "chi2_red_0", "chi2_red_1",
                "delta_chi2", "delta_BIC", "delta_BIC_ulozene", "delta_AIC", "delta_AICc", "BIC_0", "BIC_1", "AIC_0", "AIC_1",
                "rezim_chyb", "chi2_red_faktor", "delta_BIC_preskalovane", "delta_AIC_preskalovane", "x_snr_preskalovane",
                "navrh_surove_chyby", "navrh_preskalovane_chyby",
                "trend", "kovariance",
                "P_d", "sigma_P_d", "x_s", "sigma_x_s", "x_snr", "e", "sigma_e", "omega_rad", "sigma_omega_rad", "T0_btjd", "sigma_T0_d",
                "f_M_Msun", "sigma_f_M_Msun", "alternativni_periody", "podporujici_mody", "nezavisle_podporujici_mody", "pb2_k_provereni",
                "podminky_nesplnene", "podminky_nevyhodnocene", "FAP_bily", "B_bily", "q_BH_bily", "FAP_korelovany", "FAP_zazneje",
                "FAP_vlastni", "varovani", "revize_PM", "revize_mody", "hodnoceni_fitu",
                "fit", "fit_klic", "fit_vytvoren", "fit_verze", "fit_druh", "kadence_fitu", "dalsi_aktualni_fity", "verze_pravidel"]
SCALED_FIELDS = dict(sigma_P_d_preskalovane="sP", sigma_x_s_preskalovane="sx", sigma_e_preskalovane="se",
                     sigma_omega_rad_preskalovane="somega", sigma_T0_d_preskalovane="sT0", sigma_f_M_Msun_preskalovane="sfm")
CLASS_FIELDS += ["faktor_sigma", *SCALED_FIELDS, "delta_BIC_pouzite", "delta_AIC_pouzite", "x_snr_pouzite", "zmena_navrhu"]
MODE_FIELDS = ["tic", "fit", "serie", "kadence", "mod", "frekvence_d_inv", "nezavisla_pulsace", "n_segmentu", "s", "sigma_s", "s_snr",
               "odchylka_od_1_sigma", "chi2_red", "faktor_chyb", "sigma_s_pouzita", "podporuje", "stav", "stav_fitteru", "harmonicka_kombinace", "blizky_pik", "varovani"]


def export_rows(data):
    classes, modes = [], []
    rescaled = bool(data["rules"].get("rescale_errors"))
    for r in data["rows"]:
        ev = r.get("evaluation") or {}
        c = ev.get("comparison") or {}
        q = ev.get("quality") or {}
        conds = ev.get("conditions") or []
        f = r.get("fit") or {}
        m = r.get("manual") or {}
        classes.append(dict(
            tic=r["tic"], navrh_tridy=r["proposal"], navrh_popis=CLASSES[r["proposal"]], konecna_trida=r["final"],
            zdroj_verdiktu=r["final_source"], rucni_duvod=m.get("duvod", ""), rucni_metoda=m.get("metoda", ""), rucni_zmeneno=m.get("zmeneno", ""),
            kvalita_orbity=QUALITY[r["quality"]], zduvodneni=r.get("proposal_reason", ""),
            N=c.get("N"), k0=c.get("k0"), k1=c.get("k1"), dof0=c.get("dof_0"), dof1=c.get("dof_1"), chi2_0=c.get("chi2_0"), chi2_1=c.get("chi2_1"),
            chi2_red_0=c.get("reduced_chi2_0"), chi2_red_1=c.get("reduced_chi2_1"), delta_chi2=c.get("delta_chi2"), delta_BIC=c.get("delta_bic"),
            delta_BIC_ulozene=c.get("stored_delta_bic"), delta_AIC=c.get("delta_aic"), delta_AICc=c.get("delta_aicc"),
            BIC_0=c.get("bic_0"), BIC_1=c.get("bic_1"), AIC_0=c.get("aic_0"), AIC_1=c.get("aic_1"),
            rezim_chyb=data["error_mode"], chi2_red_faktor=c.get("chi2_scale"), delta_BIC_preskalovane=c.get("delta_bic_scaled"),
            delta_AIC_preskalovane=c.get("delta_aic_scaled"), x_snr_preskalovane=q.get("xsnr_scaled"),
            navrh_surove_chyby=(r["proposal_alt"] if rescaled else r["proposal"]),
            navrh_preskalovane_chyby=(r["proposal"] if rescaled else r["proposal_alt"]), trend=("lineární trend každé série" if c.get("drift") else "bez trendu") if c else "",
            kovariance=c.get("covariance", ""),
            P_d=q.get("P"), sigma_P_d=q.get("sP"), x_s=q.get("x"), sigma_x_s=q.get("sx"), x_snr=q.get("xsnr_raw"), e=q.get("e"), sigma_e=q.get("se"),
            omega_rad=q.get("omega"), sigma_omega_rad=q.get("somega"), T0_btjd=q.get("T0"), sigma_T0_d=q.get("sT0"),
            f_M_Msun=q.get("fm"), sigma_f_M_Msun=q.get("sfm"),
            alternativni_periody="; ".join(f"{fmt(num(a.get('P_orb_days')), 5)} d (Δχ²={fmt(num(a.get('delta_chi2')), 2)})" for a in q.get("alternatives") or []),
            podporujici_mody=ev.get("supporting"), nezavisle_podporujici_mody=ev.get("independent"), pb2_k_provereni=ev.get("pb2"),
            podminky_nesplnene="; ".join(f"{x['podminka']} [{x['hodnota']} vs {x['mez']}]" for x in conds + q.get("checks", []) if x["vysledek"] == NO),
            podminky_nevyhodnocene="; ".join(x["podminka"] for x in conds + q.get("checks", []) if x["vysledek"] == UNKNOWN),
            FAP_bily=(r.get("mc") or {}).get("bily", {}).get("FAP"), B_bily=(r.get("mc") or {}).get("bily", {}).get("B"),
            q_BH_bily=(r.get("mc") or {}).get("bily", {}).get("q_BH"),
            FAP_korelovany=(r.get("mc") or {}).get("korelovany", {}).get("FAP"), FAP_zazneje=(r.get("mc") or {}).get("zazneje", {}).get("FAP"),
            FAP_vlastni=(r.get("mc") or {}).get("vlastni", {}).get("FAP"),
            varovani=" | ".join(dict.fromkeys(r["warnings"])), revize_PM=r.get("review", ""), revize_mody=r.get("review_modes", ""),
            hodnoceni_fitu=knihovna.RATINGS.get(f.get("rating", ""), ""), fit=f.get("id", ""), fit_klic=f.get("key", ""),
            fit_vytvoren=f.get("created", ""), fit_verze=f.get("version", ""), fit_druh=f.get("kind", ""),
            kadence_fitu=" ".join(str(x) for x in f.get("cadences_used") or []), dalsi_aktualni_fity=f.get("others", ""),
            verze_pravidel=r["rules_version"]))
        classes[-1].update(faktor_sigma=c.get("sigma_factor"), zmena_navrhu=YES if r["proposal_alt"] != r["proposal"] else NO,
                           delta_BIC_pouzite=c.get("delta_bic_scaled" if rescaled else "delta_bic"),
                           delta_AIC_pouzite=c.get("delta_aic_scaled" if rescaled else "delta_aic"),
                           x_snr_pouzite=q.get("xsnr"),
                           **{name: q.get("scaled_errors", {}).get(key) for name, key in SCALED_FIELDS.items()})
        for m_ in ev.get("modes") or []:
            modes.append(dict(tic=r["tic"], fit=f.get("id", ""), serie=m_["series"], kadence=m_["cadence"], mod=m_["mode"],
                              frekvence_d_inv=m_["frequency"], nezavisla_pulsace=m_.get("group"), n_segmentu=m_["n_segments"],
                              s=m_["scale"], sigma_s=m_["sigma_scale"], s_snr=m_["scale_snr"], odchylka_od_1_sigma=m_["deviation_sigma"],
                              chi2_red=m_["reduced_chi2"], faktor_chyb=m_["error_factor"], sigma_s_pouzita=m_["sigma_scale_used"], podporuje=YES if m_["supports"] else NO, stav=m_["status"],
                              stav_fitteru=m_["fitter_status"], harmonicka_kombinace=m_["combination"],
                              blizky_pik=m_["close_text"], varovani="; ".join(m_["warnings"])))
    return classes, modes


METHODS = """# Klasifikace kandidátů na dvojhvězdy – metodika (TauFit)

Verze kódu: {code}; verze pravidel: {rules}.

## Data
Vstupem jsou HOTOVÉ orbitální fity (fit_result.json) z TESS SPOC fotometrie analyzované metodou fázové
modulace (PM): časové zpoždění τ [s] pulsačních módů v segmentech (typicky ~10 d). Kladné τ znamená pozdější
příchod světla. Kadence se analyzují zvlášť; společný fit více kadencí má pro každou sérii kadence:mód vlastní
nulový bod a trend a do věrohodnosti vstupují jen nepřekrývající se segmenty (přednost má kratší kadence).
Stejná pulsace změřená ve dvou kadencích není dvojí nezávislé potvrzení: série se slučují podle frekvence
(tolerance {same} d⁻¹). Každé TIC je ve výstupu jednou; má-li hvězda víc aktuálních fitů, použije se ručně
ohodnocený jako dobrý, jinak ten s více kadencemi, jinak s vyšším ΔBIC (použitý fit je uveden).

## Porovnání modelů
H0: τ_j(t) = b_j + c_j (t − t_ref); H1: navíc společná Keplerova orbita τ_orb(t) průměrovaná přes délku segmentu.
Obě hypotézy na stejných měřeních, se stejnou kovariancí (mezimódové kovariance segmentů) a stejnými trendy.
Δχ² = χ²₀ − χ²₁; ΔBIC = BIC₀ − BIC₁ = Δχ² − (k₁ − k₀) ln N, k₁ − k₀ = 5. Kladné ΔBIC favorizuje orbitu.
Pro srovnání (informativně, třídy se řídí ΔBIC): ΔAIC = AIC₀ − AIC₁ = Δχ² − 2(k₁ − k₀) = Δχ² − 10 a ΔAICc
s opravou na konečný počet měření, AICc = AIC + 2k(k + 1)/(N − k − 1). BIC penalizuje 5 ln N (≈ 23 při N = 100,
≈ 35 při N = 1000), AIC jen 10: BIC je pro rozhodnutí o detekci přísnější. Absolutní BIC a AIC jsou dány jen
do konstanty společné oběma modelům (−2 ln L = χ² + konst.); smysl mají jen rozdíly.
Nejde o pravděpodobnost binarity; Δχ² nemá při nulové amplitudě rozdělení χ²₅ (perioda a tvar nejsou určeny).
Nejistoty jsou lokální a podmíněné referenčním fitem pulsací (bez mezisegmentové kovariance reference).

## Režim chyb: {mode}
Původní sloupce sigma_* obsahují formální nejistoty. Sloupce s příponou _preskalovane uvádějí
orientační přepočet při společném násobku všech chyb. faktor_sigma = √chi2_red_faktor.
Sloupce s příponou _pouzite odpovídají aktivnímu režimu. Při změně návrhu zkontroluj oba režimy.
Tento test citlivosti sám o sobě neověřuje model šumu ani správnost orbity.

Výchozí jsou surové chyby zpoždění z fitu. Volitelně (pravidlo rescale_errors) se chyby přeškálují podle
reziduí modelu s orbitou, protože formální chyby fáze předpokládají bílý šum (červený šum, nerozlišené blízké
frekvence a změny amplitudy uvnitř segmentu rozptyl zvětšují). Chyby se nikdy nezmenšují:
- ΔBIC, ΔAIC a Δχ² konkurenčních period: Δχ² ÷ max(1, χ²_red,1) (stejný faktor pro H0 i H1 – stejná data).
  Ekvivalentně: práh ΔBIC škálovaný hvězdu po hvězdě, Δχ² > χ²_red·(práh + 5 ln N).
- x/σx: σx × √max(1, χ²_red,1) (kovariance parametrů × χ²_red).
- Shoda módů: σₛ každého módu × √max(1, χ²_red módu) (přesné pro tuto váženou regresi jednoho módu).
- Podmínka reziduí (χ²_red ≤ {red}) se hodnotí vždy ze surových chyb.
Jde o přibližnou korekci (počet stupňů volnosti nelineárního modelu je jen přibližný, Andrae et al. 2010) a
předpokládá správný model s orbitou; nepřesnost modelu v reziduích vede k nižší, ne vyšší významnosti.
Orbita se znovu nefituje (váhy módů se nemění). Export obsahuje oba režimy: surové sloupce delta_BIC a x_snr,
přeškálované *_preskalovane a návrhy tříd v obou režimech (navrh_surove_chyby, navrh_preskalovane_chyby).

## Shoda módů
Pro každou sérii j: τ_j = b_j + c_j (t − t_ref) + s_j τ_orb při FIXNÍ společné orbitě (podmíněná kontrola).
Podporující mód: |s_j − 1| ≤ {k}·σ_s a s_j/σ_s ≥ {snr} (σ_s podle režimu chyb), s platnou kladnou chybou. Významný mód, který tuto
podmínku nesplní, je rozpor (protifáze: s_j + {k}σ_s < 0). Dvě konzistentní skupiny v protifázi → možný PB2.
Harmonické (2–4×) a kombinační frekvence (f_i ± f_j, tolerance {combo} d⁻¹) se nepočítají jako nezávislé módy.
Blízký pík: jiná frekvence reference blíž než {rayleigh}/T segmentu (riziko záznějů).

## Třídy (pracovní návrh, ne publikovaná kritéria, nekalibrováno)
A: ΔBIC > {a_bic}, x/σx ≥ {a_x}, ≥ {a_m} nezávislé podporující módy, bez rozporu, stabilní vynechání módu,
   rezidua (χ²_red ≤ {red}) a zázněje prověřeny, bez nesouhlasu ruční kontroly.
B: ΔBIC > {b_bic}, x/σx ≥ {b_x}, ≥ {b_m} nezávislé podporující módy, bez rozporu, bez nesouhlasu ruční kontroly.
C: ostatní případy s fitem (náznak v jednom módu, rozpory, zázněje, nestabilita, protifáze).
D: hledání provedeno, ΔBIC ≤ {d_bic} a žádný podporující mód; nebo doložená negativní ruční revize PM grafů
   (uvedeno v důvodu). D neznamená prokazatelně osamocenou hvězdu.
E: binaritu nelze dostupnými daty testovat (málo segmentů, chybí data).
„Dosud nevyhodnoceno“: chybí fit, porovnání s H0, nebo je disk odpojen. Chybějící fit NENÍ D.
Nevyhodnotitelná podmínka se nepočítá jako splněná. Ruční verdikt (s důvodem a metodou) má přednost a při změně
prahů se nemění; výběr K/P/B pro fit je uložen zvlášť.

## Kvalita orbity (varování, nezávislé na třídě)
dobře určená / nejednoznačná / nelze posoudit podle: x/σx ≥ {b_x}; základna/perioda ≥ {cycles}; mezera ve fázi
≤ {gap}; konkurenční perioda Δχ² ≥ {alt}; P ani e na mezích; plná hodnost kovariance; χ²_red ≤ {red};
segmenty ≤ {seg} % P. Při P_max = základna/2 je perioda na mezi vynucena nastavením. U téměř kruhové orbity
mohou být ω a T₀ špatně určeny i při dobré periodě. Nejistá perioda sama nevyvrací společnou modulaci.

Literatura: Murphy et al. 2018 (MNRAS 474, 4322); Dholakia et al. 2025 (MNRAS); Bowman et al. 2016
(MNRAS 460, 1970); Baluev 2015 (arXiv:1409.6115); Kass & Raftery 1995 (JASA 90, 773);
Andrae, Schulze-Hartung & Melchior 2010 (arXiv:1012.3754).
"""


def export(project, star_rows=None, rules=None):
    """Zapíše nový běh do prehled/klasifikace/behy/<čas>_<pravidla>/ a jeho kopii jako aktuální výstup."""
    project = Path(project)
    data = classify_project(project, star_rows, rules)
    if data["problems"]:
        raise ValueError("Export zastaven – ruční záznamy nejdou úplně přečíst: " + " | ".join(data["problems"][:3]))
    classes, modes = export_rows(data)
    if len({x["tic"] for x in classes}) != len(classes):
        raise ValueError("Duplicitní TIC v klasifikaci. Export zastaven.")
    run = knihovna.new_run(classification_dir(project) / "behy", "_" + data["rules_version"].split("/")[-1])
    r = data["rules"]
    methods = METHODS.format(code=CODE_VERSION, rules=data["rules_version"], mode=data["error_mode"], same=r["modes"]["same_mode_tolerance_d_inv"],
                             k=r["support"]["scale_sigma_k"], snr=r["support"]["scale_snr_min"],
                             combo=r["modes"]["combination_tolerance_d_inv"], rayleigh=r["modes"]["close_peak_rayleigh_factor"],
                             a_bic=r["A"]["delta_bic_min"], a_x=r["A"]["x_snr_min"], a_m=r["A"]["independent_modes_min"],
                             b_bic=r["B"]["delta_bic_min"], b_x=r["B"]["x_snr_min"], b_m=r["B"]["independent_modes_min"],
                             d_bic=r["D"]["delta_bic_max"], red=r["residuals"]["reduced_chi2_max"],
                             cycles=r["orbit"]["cycles_min"], gap=r["orbit"]["phase_gap_max"],
                             alt=r["orbit"]["alternative_delta_chi2_min"], seg=r["orbit"]["segment_fraction_max"] * 100)
    settings = dict(verze_kodu=CODE_VERSION, verze_pravidel=data["rules_version"], pravidla=r, vytvoreno=datetime.now().astimezone().isoformat(timespec="seconds"),
                    projekt=str(project), pocet_TIC=len(classes), pocty_konecnych_trid=data["counts"], pocty_navrhu=data["proposals"],
                    rezim_chyb=data["error_mode"], pocty_navrhu_druhy_rezim=dict(rezim=data["alt_error_mode"], pocty=data["proposals_alt"]),
                    nepripojene_orbity=data["offline"],
                    vstupy=[dict(tic=x["tic"], fit=x["fit"], fit_klic=x["fit_klic"], fit_vytvoren=x["fit_vytvoren"]) for x in classes if x["fit"]],
                    jednotky=dict(tau="s", P="d", x="s (a1 sin i / c)", T0="BTJD (BJD_TDB − 2457000)", omega="rad", f_M="M_sun",
                                  frekvence="d⁻¹", s="bezrozměrné (1 = stejné zpoždění v sekundách jako společná orbita)"))
    for folder in (run, classification_dir(project)):
        knihovna.write_csv(folder / "klasifikace_dvojhvezd.csv", classes, CLASS_FIELDS)
        knihovna.write_csv(folder / "kontrola_modu.csv", modes, MODE_FIELDS)
        with knihovna.atomic_output(folder / "METODIKA.md") as stream:
            stream.write(methods)
        with knihovna.atomic_output(folder / "nastaveni.json") as stream:
            json.dump(settings, stream, ensure_ascii=False, indent=2, allow_nan=False)
    return run, data


def main(argv=None):
    p = argparse.ArgumentParser(description="Klasifikace kandidátů na dvojhvězdy z hotových fitů knihovny (nic nefituje).")
    p.add_argument("--project", required=True)
    p.add_argument("--export", action="store_true", help="Zapsat nový běh do prehled/klasifikace/behy/")
    a = p.parse_args(argv)
    project = Path(a.project).resolve()
    if a.export:
        run, data = export(project)
        print(f"[KLASIFIKACE] Uloženo: {run}", flush=True)
    else:
        data = classify_project(project)
    print("[KLASIFIKACE] Hvězd: {} · režim: {} · konečné třídy: {}".format(
        len(data["rows"]), data["error_mode"], ", ".join(f"{k} {v}" for k, v in sorted(data["counts"].items()))), flush=True)
    print("[KLASIFIKACE] Návrhy v druhém režimu ({}): {}".format(
        data["alt_error_mode"], ", ".join(f"{k} {v}" for k, v in sorted(data["proposals_alt"].items()))), flush=True)
    if data["offline"]:
        print(f"[KLASIFIKACE] Nepřipojené orbity: {len(data['offline'])} hvězd (nevyhodnoceno).", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
