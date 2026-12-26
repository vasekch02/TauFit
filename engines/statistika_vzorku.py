#!/usr/bin/env python3
"""Statistika časových změn amplitud a frekvencí pulsací vzorku (hvězdy δ Scuti, TESS) – spouští se ručně.

Čte HOTOVÉ výsledky analýzy (pm.csv = amplitudy při pevných frekvencích, track.csv = lokální volné fity
frekvencí, reference.json) a klasifikaci dvojhvězd. Nic nefituje znovu, nic nestahuje.

Pro každý mód a kadenci (statistika_modu.csv):
  medián, P10, P90 amplitudy; R_A = 100 (P90 − P10)/medián [%]; F_var = √max(0, var A − ⟨σ_A²⟩)/⟨A⟩;
  Δf = P90(f) − P10(f) [d⁻¹] a R_f = Δf/f_ref z TRACK (chybí-li TRACK: „frekvence nevyhodnocena“);
  test konstantnosti A a f proti váženému průměru (χ², stupně volnosti, formální p, Benjaminiho–Hochbergovo q
  v rodině všech testů dané veličiny), stabilita rozhodnutí po vynechání jednotlivých segmentů,
  df/dt váženou přímkou (jen při dostatečném pokrytí; bez přisouzení hvězdnému vývoji),
  vzdálenost nejbližšího píku reference vůči 1/T (T = medián délky segmentu): < 1/T, 1/T–2/T, ≥ 2/T.
  Nízké amplitudy a segmenty bez detekce (A/σ_A < 3) se NEvyřazují – počítají se a uvádějí.
  Hodnota „pod úrovní šumu“: rozpětí P90 − P10 nepřesahuje rozpětí čekané od samotného šumu (2,563·medián σ).
Pro hvězdu (statistika_hvezd.csv) – každé TIC jednou: primární kadence = nejvíc segmentů (při shodě kratší
kadence); ostatní kadence slouží ke kontrole rozporů (stejná frekvence ±0,002 d⁻¹). Kategorie změn
(A, f, obojí, žádná) podle dominantního módu (jeden test na hvězdu – srovnatelné mezi hvězdami s různým počtem
módů) i podle libovolného módu. Čtyřcestné rozdělení jen tam, kde jsou vyhodnotitelné obě veličiny.
Vzorky: hlavní = třída D (bez průkazné detekce binarity), citlivost = D + C, „vše“ = před vyloučením kandidátů.
Časové škály (statistika_casovych_skal.csv): dvojice nepřekrývajících se segmentů téhož módu a kadence,
|A_i − A_j|/medián(A) a |f_i − f_j| podle odstupu; agregace nejdřív po módech, pak po hvězdách (medián),
interval nejistoty bootstrapem po hvězdách; odhad šumu 0,6745·√(σ_i² + σ_j²) stejnou agregací.
"""
from __future__ import annotations

import argparse
from collections import defaultdict
from datetime import datetime
import json
import math
from pathlib import Path
import sys

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
import knihovna                         # noqa: E402
import klasifikace_dvojhvezd as K       # noqa: E402
import anglicky as EN                   # noqa: E402

CODE_VERSION = "statistika-1"
BINS = [(10, 30, "10–30 d"), (30, 100, "30–100 d"), (100, 365.25, "100–365 d"), (365.25, 730.5, "1–2 roky"),
        (730.5, 1461, "2–4 roky"), (1461, math.inf, "nad 4 roky")]
SETTINGS = dict(min_segments=6, q_alpha=0.05, low_snr=3.0, dfdt_min_segments=10, dfdt_min_span_days=100.0,
                same_mode_tolerance_d_inv=0.002, bootstrap=1000, seed=1)


def num(v):
    return K.num(v)


def wilson(k, n, z=1.96):
    if n == 0:
        return (None, None)
    p = k / n; d = 1 + z * z / n; c = (p + z * z / (2 * n)) / d
    h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return (max(0.0, c - h), min(1.0, c + h))


def bh(pvalues):
    m = len(pvalues)
    order = sorted(range(m), key=lambda i: pvalues[i])
    q, prev = [None] * m, 1.0
    for rank, i in reversed(list(enumerate(order, 1))):
        prev = min(prev, pvalues[i] * m / rank)
        q[i] = prev
    return q


def chi2_constant(y, s):
    from scipy.stats import chi2
    w = 1 / s ** 2
    mean = float(np.sum(w * y) / np.sum(w))
    c = float(np.sum(((y - mean) / s) ** 2))
    dof = len(y) - 1
    return c, dof, float(chi2.sf(c, dof)) if dof > 0 else None, mean


def jackknife_p(y, s):
    out = []
    for i in range(len(y)):
        m = np.ones(len(y), bool); m[i] = False
        out.append(chi2_constant(y[m], s[m])[2])
    return out


def spread(values):
    p10, p50, p90 = np.percentile(values, [10, 50, 90])
    return float(p10), float(p50), float(p90)


def weighted_slope(t, y, s):
    A = np.column_stack([np.ones_like(t), t - np.mean(t)]) / s[:, None]
    coef, *_ = np.linalg.lstsq(A, y / s, rcond=None)
    cov = np.linalg.inv(A.T @ A)
    resid = (y - (coef[0] + coef[1] * (t - np.mean(t)))) / s
    dof = len(t) - 2
    return float(coef[1]), float(math.sqrt(cov[1, 1])), float(resid @ resid / dof) if dof > 0 else None


# ------------------------------------------------------------------ jeden mód

def series(rows, mode, value, sigma):
    t, y, s, a, b = [], [], [], [], []
    for r in rows:
        if r.get("mode") != mode:
            continue
        v, e, tm = num(r.get(value)), num(r.get(sigma)), num(r.get("t_mid_btjd"))
        if v is None or e is None or e <= 0 or tm is None:
            continue
        start, end = num(r.get("t_start_btjd")), num(r.get("t_end_btjd"))
        if start is not None and end is not None and end < start:
            continue
        t.append(tm); y.append(v); s.append(e)
        a.append(start if start is not None else tm)
        b.append(end if end is not None else tm)
    order = np.argsort(t)
    arr = lambda x: np.asarray(x, float)[order]
    return arr(t), arr(y), arr(s), arr(a), arr(b)


def mode_stats(tic, cadence, mode, pm, track, ref_modes, settings):
    ref = ref_modes.get(mode, {})
    f_ref = num(ref.get("frequency_d_inv"))
    row = dict(tic=tic, cadence=cadence, mode=mode, f_ref_d_inv=f_ref, A_ref=num(ref.get("amplitude")),
               ref_snr=num(ref.get("amplitude_significance")))
    t, A, sA, a, b = series(pm, mode, "amplitude", "sigma_amplitude")
    row.update(n_segments=len(t), span_d=float(t[-1] - t[0]) if len(t) else None,
               T_segment_d=float(np.median(b - a)) if len(t) else None)
    # nejbližší pík reference vůči 1/T segmentu
    others = [num(m.get("frequency_d_inv")) for k, m in ref_modes.items() if k != mode]
    others = [g for g in others if g is not None]
    if f_ref is not None and others and row["T_segment_d"]:
        near = min(abs(f_ref - g) for g in others)
        x = near * row["T_segment_d"]
        row.update(nearest_peak_d_inv=near, nearest_peak_times_T=x,
                   peak_group="< 1/T" if x < 1 else "1/T–2/T" if x < 2 else "≥ 2/T", isolated=x >= 2)
    else:
        row.update(nearest_peak_d_inv=None, nearest_peak_times_T=None, peak_group="nevyhodnoceno", isolated=None)
    row["_pairs"] = dict(t=t, a=a, b=b, A=A, sA=sA)
    if len(t) < settings["min_segments"]:
        row.update(A_status=f"nevyhodnoceno (méně než {settings['min_segments']} segmentů)")
    else:
        p10, med, p90 = spread(A)
        noise = 2.563 * float(np.median(sA))
        c, dof, p, mean = chi2_constant(A, sA)
        row.update(A_status="vyhodnoceno", A_median=med, A_P10=p10, A_P90=p90,
                   R_A_pct=100 * (p90 - p10) / med if med > 0 else None, R_A_noise_pct=100 * noise / med if med > 0 else None,
                   A_below_noise=(p90 - p10) <= noise,
                   F_var=math.sqrt(max(0.0, float(np.var(A, ddof=1)) - float(np.mean(sA ** 2)))) / float(np.mean(A)) if np.mean(A) > 0 else None,
                   A_chi2=c, A_dof=dof, A_p=p, A_weighted_mean=mean, A_n_low_snr=int(np.sum(A / sA < settings["low_snr"])),
                   A_min=float(np.min(A)), _A_jack=jackknife_p(A, sA))
    tt, f, sf, ta, tb = series(track, mode, "frequency_d_inv", "sigma_frequency_d_inv")
    if len(tt) == 0:
        row.update(f_status="frekvence nevyhodnocena (chybí TRACK)")
    elif len(tt) < settings["min_segments"]:
        row.update(f_status=f"frekvence nevyhodnocena (méně než {settings['min_segments']} segmentů TRACK)")
    else:
        p10, med, p90 = spread(f)
        c, dof, p, mean = chi2_constant(f, sf)
        ref_f = f_ref or med
        row.update(f_status="vyhodnoceno", f_P10=p10, f_P90=p90, delta_f_d_inv=p90 - p10, R_f=(p90 - p10) / ref_f if ref_f else None,
                   f_noise_d_inv=2.563 * float(np.median(sf)), f_below_noise=(p90 - p10) <= 2.563 * float(np.median(sf)),
                   f_chi2=c, f_dof=dof, f_p=p, _f_jack=jackknife_p(f, sf), n_track=len(tt))
        span = float(tt[-1] - tt[0])
        if len(tt) >= settings["dfdt_min_segments"] and span >= settings["dfdt_min_span_days"]:
            slope, s_slope, red = weighted_slope(tt, f, sf)
            row.update(dfdt_d_inv_per_yr=slope * 365.25, sigma_dfdt_d_inv_per_yr=s_slope * 365.25, dfdt_reduced_chi2=red,
                       dfdt_note="formální chyba; χ²_red > 1 znamená, že přímka změny nepopisuje – nepřisuzovat hvězdnému vývoji")
        else:
            row.update(dfdt_note=f"nevyhodnoceno (potřeba ≥ {settings['dfdt_min_segments']} segmentů a ≥ {settings['dfdt_min_span_days']:g} d)")
        # amplitudy z TRACK pro srovnání tam, kde se frekvence mění
        tA = [num(r.get("amplitude")) for r in track if r.get("mode") == mode and num(r.get("amplitude"))]
        if tA:
            p10a, meda, p90a = spread(np.array(tA))
            row["R_A_track_pct"] = 100 * (p90a - p10a) / meda if meda > 0 else None
    row["_f_pairs"] = dict(t=tt, a=ta, b=tb, f=f, sf=sf)
    return row


# ------------------------------------------------------------------ celý projekt

def read_rows(folder, name):
    return knihovna.read_csv(Path(folder) / name)


def collect(project, star_rows, settings, log=print):
    stars = knihovna.stars_dir(project)
    modes, missing = [], []
    for i, r in enumerate(star_rows, 1):
        for cad in (r.get("analysis") or "").split():
            folder = knihovna.read_folder(stars / r["tic"] / "analyza" / cad)
            pm = read_rows(folder, "pm.csv")
            if not pm:
                missing.append((r["tic"], cad)); continue
            track = read_rows(folder, "track.csv")
            ref = K._json(folder / "reference.json") or {}
            ref_modes = {m.get("mode"): m for m in ref.get("modes", []) if m.get("mode")}
            dominant = max(ref_modes.values(), key=lambda m: num(m.get("amplitude")) or 0, default={}).get("mode")
            for mode in sorted({x.get("mode") for x in pm if x.get("mode")}, key=lambda m: (len(m), m)):
                row = mode_stats(r["tic"], cad, mode, pm, track, ref_modes, settings)
                row["dominant"] = mode == dominant
                row["cadence_s"] = knihovna.cadence_seconds(cad)
                modes.append(row)
        if i % 200 == 0:
            log(f"  načteno {i}/{len(star_rows)} hvězd")
    return modes, missing


def apply_bh(modes, settings):
    for key in ("A", "f"):
        idx = [i for i, m in enumerate(modes) if m.get(f"{key}_p") is not None]
        q = bh([modes[i][f"{key}_p"] for i in idx])
        crit = max((modes[i][f"{key}_p"] for i, qq in zip(idx, q) if qq <= settings["q_alpha"]), default=None)
        for i, qq in zip(idx, q):
            m = modes[i]
            m[f"{key}_q"] = qq
            m[f"{key}_variable"] = qq <= settings["q_alpha"]
            jack = m.pop(f"_{key}_jack", [])
            # rozhodnutí (p ≤ kritická p podle BH) se nesmí změnit po vynechání kteréhokoli segmentu
            limit = crit if crit is not None else -1.0
            stable = all(((p is not None and p <= limit) == m[f"{key}_variable"]) for p in jack)
            m[f"{key}_jackknife"] = "stabilní" if stable else "závisí na jednom segmentu"
        for m in modes:
            m.pop(f"_{key}_jack", None)
    return modes


def star_table(modes, classes, settings):
    by_star = defaultdict(list)
    for m in modes:
        by_star[m["tic"]].append(m)
    out = []
    for tic in sorted(classes, key=lambda t: int(t[4:])):
        items = by_star.get(tic, [])
        cls = classes[tic]
        row = dict(tic=tic, trida=cls["final"], zdroj_tridy=cls["final_source"],
                   vzorek_hlavni=cls["final"] == "D", vzorek_D_C=cls["final"] in ("D", "C"))
        if not items:
            row.update(stav="bez analýzy PM")
            out.append(row); continue
        per_cad = defaultdict(list)
        for m in items:
            per_cad[m["cadence"]].append(m)
        primary = max(per_cad, key=lambda c: (max(m["n_segments"] for m in per_cad[c]), -(per_cad[c][0]["cadence_s"] or 0)))
        for m in items:
            m["primary_cadence"] = m["cadence"] == primary
        prim = per_cad[primary]
        dom = next((m for m in prim if m["dominant"]), max(prim, key=lambda m: m.get("A_ref") or 0))
        A_eval = [m for m in prim if m.get("A_status") == "vyhodnoceno"]
        f_eval = [m for m in prim if m.get("f_status") == "vyhodnoceno"]
        def cat(a, f):
            if a is None:
                return "nevyhodnoceno"
            if f is None:
                return "změna A" if a else "bez změny A (f nevyhodnoceno)"
            return {(True, True): "A i f", (True, False): "jen A", (False, True): "jen f", (False, False): "žádná"}[(a, f)]
        dA = dom.get("A_variable") if dom.get("A_status") == "vyhodnoceno" else None
        dF = dom.get("f_variable") if dom.get("f_status") == "vyhodnoceno" else None
        anyA = any(m.get("A_variable") for m in A_eval) if A_eval else None
        anyF = any(m.get("f_variable") for m in f_eval) if f_eval else None
        # rozpory mezi kadencemi: stejná frekvence, jiné rozhodnutí o změně amplitudy
        conflicts = []
        for c, ms in per_cad.items():
            if c == primary:
                continue
            for m in ms:
                twin = next((p for p in prim if p.get("f_ref_d_inv") and m.get("f_ref_d_inv")
                             and abs(p["f_ref_d_inv"] - m["f_ref_d_inv"]) <= settings["same_mode_tolerance_d_inv"]), None)
                if twin and twin.get("A_variable") is not None and m.get("A_variable") is not None and twin["A_variable"] != m["A_variable"]:
                    conflicts.append(f"{twin['mode']}@{primary} vs {m['mode']}@{c}")
        row.update(stav="vyhodnoceno", primarni_kadence=primary, dalsi_kadence=" ".join(c for c in per_cad if c != primary),
                   pravidlo_kadenci="nejvíc segmentů, při shodě kratší kadence; ostatní jen kontrola rozporů",
                   n_mody=len(prim), n_mody_A_vyhodnoceno=len(A_eval), n_mody_A_zmena=sum(1 for m in A_eval if m.get("A_variable")),
                   n_mody_f_vyhodnoceno=len(f_eval), n_mody_f_zmena=sum(1 for m in f_eval if m.get("f_variable")),
                   dominantni_mod=dom["mode"], dominantni_f=dom.get("f_ref_d_inv"), dominantni_SN=dom.get("ref_snr"),
                   dominantni_R_A_pct=dom.get("R_A_pct"), dominantni_q_A=dom.get("A_q"), dominantni_R_f=dom.get("R_f"),
                   dominantni_q_f=dom.get("f_q"), kategorie_dominantni=cat(dA, dF), kategorie_libovolny_mod=cat(anyA, anyF),
                   n_segmentu=dom["n_segments"], zakladna_d=dom.get("span_d"), rozpory_kadenci="; ".join(conflicts))
        out.append(row)
    return out


def summary(stars, modes, settings):
    samples = {"hlavní (D)": lambda r: r["trida"] == "D", "citlivost (D + C)": lambda r: r["trida"] in ("D", "C"),
               "vše – před vyloučením kandidátů": lambda r: True}
    out = []
    for name, keep in samples.items():
        rows = [r for r in stars if keep(r)]
        evaluated = [r for r in rows if r.get("stav") == "vyhodnoceno"]
        A_ok = [r for r in evaluated if r.get("kategorie_dominantni") != "nevyhodnoceno"]
        both = [r for r in A_ok if r["kategorie_dominantni"] in ("A i f", "jen A", "jen f", "žádná")]
        entry = dict(vzorek=name, TIC=len(rows), bez_analyzy=len(rows) - len(evaluated),
                     vyrazeno_trida={k: sum(1 for r in stars if r["trida"] == k) for k in "ABCDEN" if not keep(dict(trida=k))},
                     dosud_nevyhodnoceno=sum(1 for r in rows if r["trida"] == "N"),
                     pouzitelne_A=len(A_ok), pouzitelne_f=len(both))
        cats = defaultdict(int)
        for r in A_ok:
            a = r["kategorie_dominantni"]
            cats["změna A" if a in ("A i f", "jen A", "změna A") else "bez změny A"] += 1
        for k, v in cats.items():
            lo, hi = wilson(v, len(A_ok))
            entry[f"dominantni: {k}"] = dict(n=v, podil=v / len(A_ok), CI95=[lo, hi])
        for k in ("A i f", "jen A", "jen f", "žádná"):
            v = sum(1 for r in both if r["kategorie_dominantni"] == k)
            lo, hi = wilson(v, len(both))
            entry[f"čtyřcestně (A i f vyhodnoceno): {k}"] = dict(n=v, podil=v / len(both) if both else None, CI95=[lo, hi])
        out.append(entry)
    return out


def summary_rows(summ):
    """Souhrn vzorků jako tabulka (anglicky): jeden řádek = vzorek a ukazatel."""
    out = []
    for s in summ:
        for k, v in s.items():
            if isinstance(v, dict) and "n" in v:
                lo, hi = v.get("CI95") or (None, None)
                out.append(dict(sample=s["vzorek"], n_stars=s["TIC"], n_evaluated_A=s["pouzitelne_A"], n_evaluated_A_and_f=s["pouzitelne_f"],
                                quantity=k, n=v["n"], fraction=v.get("podil"), CI95_low=lo, CI95_high=hi))
    return out


def pair_values(p, key, sigma_key, relative):
    t, a, b, y, s = p["t"], p["a"], p["b"], p[key], p[sigma_key]
    if len(t) < 2:
        return None
    i, j = np.triu_indices(len(t), 1)
    keep = (b[i] <= a[j] + 1e-9) | (b[j] <= a[i] + 1e-9)        # jen nepřekrývající se segmenty
    i, j = i[keep], j[keep]
    sep = np.abs(t[j] - t[i])
    scale = float(np.median(y)) if relative else 1.0
    if relative and scale <= 0:
        return None
    diff = np.abs(y[i] - y[j]) / scale
    noise = 0.6745 * np.sqrt(s[i] ** 2 + s[j] ** 2) / scale
    return sep, diff, noise


def timescales(modes, stars, settings):
    rng = np.random.default_rng(settings["seed"])
    members = {"hlavní (D)": {r["tic"] for r in stars if r["trida"] == "D"},
               "citlivost (D + C)": {r["tic"] for r in stars if r["trida"] in ("D", "C")},
               "vše – před vyloučením kandidátů": {r["tic"] for r in stars}}
    out = []
    for quantity, pairs_key, key, skey, rel in (("A", "_pairs", "A", "sA", True), ("f", "_f_pairs", "f", "sf", False)):
        per_star = defaultdict(lambda: defaultdict(list))      # bin → tic → [medián módu]
        per_star_noise = defaultdict(lambda: defaultdict(list))
        for m in modes:
            if not m.get("primary_cadence"):
                continue
            pv = pair_values(m[pairs_key], key, skey, rel)
            if pv is None:
                continue
            sep, diff, noise = pv
            for lo, hi, label in BINS:
                sel = (sep >= lo) & (sep < hi)
                if sel.any():
                    per_star[label][m["tic"]].append(float(np.median(diff[sel])))
                    per_star_noise[label][m["tic"]].append(float(np.median(noise[sel])))
        for sample, tics in members.items():
            for lo, hi, label in BINS:
                vals = [float(np.median(v)) for t, v in per_star[label].items() if t in tics]
                noise = [float(np.median(v)) for t, v in per_star_noise[label].items() if t in tics]
                row = dict(vzorek=sample, velicina="|ΔA|/medián(A)" if quantity == "A" else "|Δf| [d⁻¹]", interval=label, n_TIC=len(vals),
                           n_modu=sum(len(v) for t, v in per_star[label].items() if t in tics))
                if vals:
                    boots = [float(np.median(rng.choice(vals, len(vals)))) for _ in range(settings["bootstrap"])]
                    row.update(median=float(np.median(vals)), CI95_dolni=float(np.percentile(boots, 2.5)),
                               CI95_horni=float(np.percentile(boots, 97.5)), sum_median=float(np.median(noise)))
                out.append(row)
    return out


# ------------------------------------------------------------------ grafy

def beating_simulation(seed=1):
    """Ověření hranic 1/T: dva blízké módy (poměr amplitud 0,2), PM fit jednou pevnou frekvencí v segmentech délky T."""
    rng = np.random.default_rng(seed)
    T, f, r = 10.0, 12.0, 0.2
    rows = []
    for x in np.r_[np.linspace(0.05, 0.95, 10), np.linspace(1, 4, 13)]:
        df = x / T
        amps = []
        for k in range(int(max(4 / df, 200) // T)):
            t = k * T + np.linspace(0, T, 600)
            y = np.sin(2 * np.pi * f * t) + r * np.sin(2 * np.pi * (f + df) * t + 1.0) + rng.normal(0, 0.05, len(t))
            D = np.column_stack([np.ones_like(t), np.sin(2 * np.pi * f * t), np.cos(2 * np.pi * f * t)])
            c, *_ = np.linalg.lstsq(D, y, rcond=None)
            amps.append(math.hypot(c[1], c[2]))
        p10, med, p90 = np.percentile(amps, [10, 50, 90])
        rows.append(dict(delta_f_krat_T=float(x), R_A_pct=float(100 * (p90 - p10) / med)))
    return rows


def plots(folder, modes, stars, scales, sim, catalog):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    folder.mkdir(parents=True, exist_ok=True)
    cls = {r["tic"]: r["trida"] for r in stars}
    prim = [m for m in modes if m.get("primary_cadence")]
    groups = {"D": [m for m in prim if cls.get(m["tic"]) == "D"], "D + C": [m for m in prim if cls.get(m["tic"]) in ("D", "C")], "vše": prim}
    made = []

    def save(fig, name):
        fig.savefig(folder / name, dpi=130, metadata=EN.png_metadata()); plt.close(fig); made.append(name)

    fig, axs = plt.subplots(1, 2, figsize=(12, 4.2), constrained_layout=True)
    for ax, key, label in ((axs[0], "R_A_pct", "R_A = 100 (P90 − P10)/median A [%]"), (axs[1], "R_f", "R_f = Δf / f_ref")):
        for name, ms in groups.items():
            v = np.array([m[key] for m in ms if m.get(key) and m[key] > 0])
            if len(v):
                ax.hist(np.log10(v), bins=40, histtype="step", lw=1.5, label=f"{EN.translate(name)} (n = {len(v)})")
        ax.set(xlabel="log₁₀ " + label, ylabel="number of modes"); ax.legend(fontsize=8)
    fig.suptitle("Distribution of amplitude and frequency changes (primary cadence of each star)")
    save(fig, "rozdeleni_RA_Rf.png")

    fig, ax = plt.subplots(figsize=(6.5, 5), constrained_layout=True)
    both = [m for m in groups["vše"] if m.get("R_A_pct") and m.get("R_f")]
    if both:
        ax.scatter([m["R_A_pct"] for m in both], [m["R_f"] for m in both], s=8, alpha=.5,
                   c=["#c0392b" if cls.get(m["tic"]) in ("A", "B") else "#2c7fb8" for m in both])
        ax.set(xscale="log", yscale="log")
    ax.set(xlabel="R_A [%]", ylabel="R_f", title="Amplitude vs frequency changes (A/B candidates in red)")
    save(fig, "RA_vs_Rf.png")

    fig, axs = plt.subplots(1, 2, figsize=(12, 4.2), constrained_layout=True)
    for ax, q in zip(axs, ("|ΔA|/medián(A)", "|Δf| [d⁻¹]")):
        for sample in ("hlavní (D)", "vše – před vyloučením kandidátů"):
            rows = [r for r in scales if r["velicina"] == q and r["vzorek"] == sample and r.get("median") is not None]
            if rows:
                x = np.arange(len(rows))
                ax.errorbar(x, [r["median"] for r in rows], yerr=[[r["median"] - r["CI95_dolni"] for r in rows], [r["CI95_horni"] - r["median"] for r in rows]],
                            fmt="o-", capsize=3, label=EN.translate(sample))
                ax.plot(x, [r["sum_median"] for r in rows], "k:", lw=1, label="noise" if sample.startswith("hlav") else None)
                ax.set_xticks(x, [EN.translate(r["interval"]) for r in rows], rotation=30)
        ax.set(ylabel=EN.translate(q), title=f"Timescales of changes: {EN.translate(q)}", yscale="log"); ax.legend(fontsize=8)
    save(fig, "casove_skaly.png")

    fig, axs = plt.subplots(1, 2, figsize=(12, 4.2), constrained_layout=True)
    dom = [m["R_A_pct"] for m in prim if m.get("dominant") and m.get("R_A_pct")]
    oth = [m["R_A_pct"] for m in prim if not m.get("dominant") and m.get("R_A_pct")]
    if dom or oth:
        axs[0].boxplot([dom or [np.nan], oth or [np.nan]])
        axs[0].set_xticks([1, 2], [f"dominant (n={len(dom)})", f"other (n={len(oth)})"])
    axs[0].set(yscale="log", ylabel="R_A [%]", title="Mode rank")
    grp = {g: [m["R_A_pct"] for m in prim if m.get("peak_group") == g and m.get("R_A_pct")] for g in ("< 1/T", "1/T–2/T", "≥ 2/T")}
    axs[1].boxplot([v or [np.nan] for v in grp.values()])
    axs[1].set_xticks([1, 2, 3], [f"{g} (n={len(v)})" for g, v in grp.items()])
    axs[1].set(yscale="log", ylabel="R_A [%]", title="Distance to the nearest peak (T = segment length)")
    save(fig, "porovnani_modu.png")

    fig, ax = plt.subplots(figsize=(6.5, 4.5), constrained_layout=True)
    ax.plot([r["delta_f_krat_T"] for r in sim], [r["R_A_pct"] for r in sim], "o-")
    for x in (1, 2):
        ax.axvline(x, color="k", ls=":", lw=1)
    ax.set(xlabel="δf · T (T = segment length)", ylabel="R_A [%]", title="Beating simulation: amplitude ratio 0.2, one fixed frequency")
    save(fig, "simulace_zaznezu.png")

    if catalog:
        pts = []
        for m in prim:
            c = catalog.get(m["tic"])
            if c and m.get("dominant") and m.get("R_A_pct"):
                pts.append((c, m))
        if pts:
            fig, axs = plt.subplots(1, 3, figsize=(15, 4.4), constrained_layout=True)
            sc = axs[0].scatter([c.get("Teff") for c, _ in pts], [c.get("L") for c, _ in pts], c=np.log10([m["R_A_pct"] for _, m in pts]), s=14, cmap="viridis")
            axs[0].set(xlabel="Teff [K]", ylabel="L [L☉]", yscale="log", title="HR diagram (colour: log R_A of the dominant mode)")
            axs[0].invert_xaxis(); fig.colorbar(sc, ax=axs[0])
            axs[1].scatter([c.get("logg") for c, _ in pts], [m["R_A_pct"] for _, m in pts], s=10)
            axs[1].set(xlabel="log g [cgs]", ylabel="R_A [%]", yscale="log")
            axs[2].scatter([c.get("Q") for c, _ in pts], [m["R_A_pct"] for _, m in pts], s=10)
            axs[2].set(xlabel="Q = P·√(ρ/ρ☉) [d]", ylabel="R_A [%]", yscale="log")
            fig.suptitle(f"Catalogue data (TIC/MAST), {len(pts)} stars with values; missing ones omitted")
            save(fig, "katalog_HR.png")
    return made


def load_catalog(project):
    out = {}
    path = knihovna.overview_dir(project) / "orbity" / "vlastnosti_kandidatu.csv"
    for r in knihovna.read_csv(path):
        try:
            tic = knihovna.tic_name(r.get("tic", ""))
        except ValueError:
            continue
        T, L, R, M, g = (num(r.get(k)) for k in ("tic_Teff_K", "tic_L_Lsun", "tic_R_Rsun", "tic_mass_Msun", "tic_logg_cgs"))
        rho = M / R ** 3 if M and R else None
        out[tic] = dict(Teff=T, L=L, R=R, M=M, logg=g, rho=rho)
    return out, path


# ------------------------------------------------------------------ běh

MODE_FIELDS = ["tic", "cadence", "mode", "primary_cadence", "dominant", "f_ref_d_inv", "A_ref", "ref_snr", "n_segments", "span_d",
               "T_segment_d", "A_status", "A_median", "A_P10", "A_P90", "R_A_pct", "R_A_noise_pct", "A_below_noise", "F_var",
               "A_chi2", "A_dof", "A_p", "A_q", "A_variable", "A_jackknife", "A_n_low_snr", "A_min",
               "f_status", "n_track", "f_P10", "f_P90", "delta_f_d_inv", "R_f", "f_noise_d_inv", "f_below_noise", "f_chi2", "f_dof",
               "f_p", "f_q", "f_variable", "f_jackknife", "dfdt_d_inv_per_yr", "sigma_dfdt_d_inv_per_yr", "dfdt_reduced_chi2", "dfdt_note",
               "R_A_track_pct", "nearest_peak_d_inv", "nearest_peak_times_T", "peak_group", "isolated", "Q_d"]
UNITS = {"A": "jednotky amplitudy z pm.csv (relativní tok)", "R_A_pct": "% (100·(P90−P10)/medián A)", "F_var": "bezrozměrné",
         "f": "d⁻¹", "delta_f_d_inv": "d⁻¹ (P90 − P10)", "R_f": "bezrozměrné (Δf/f_ref)", "dfdt": "d⁻¹ za rok",
         "T_segment_d": "d (medián délky segmentu)", "nearest_peak_times_T": "bezrozměrné (Δf_nejbližší · T)",
         "casove_skaly": "|ΔA|/medián(A) bezrozměrné; |Δf| v d⁻¹; odstup středů segmentů v d", "Q_d": "d (P_puls·√(ρ/ρ☉), ρ = M/R³ v jednotkách Slunce)"}


def run(project, settings=None, log=print):
    project = Path(project)
    settings = dict(SETTINGS, **(settings or {}))
    log("[STATISTIKA] Stav hvězd a klasifikace…")
    star_rows = knihovna.star_status(project)
    classification = K.classify_project(project, star_rows)
    if classification.get("problems"):
        raise ValueError("Statistika zastavena – ruční záznamy klasifikace nejdou úplně přečíst: " + " | ".join(classification["problems"][:3]))
    classes = {r["tic"]: r for r in classification["rows"]}
    log(f"[STATISTIKA] Čtu hotové PM/TRACK výsledky {len(star_rows)} hvězd…")
    modes, missing = collect(project, star_rows, settings, log)
    apply_bh(modes, settings)
    catalog, catalog_path = load_catalog(project)
    for m in modes:
        c = catalog.get(m["tic"])
        if c and c.get("rho") and m.get("f_ref_d_inv"):
            c_q = (1 / m["f_ref_d_inv"]) * math.sqrt(c["rho"])
            m["Q_d"] = c_q
            if m.get("dominant"):
                c["Q"] = c_q
    stars = star_table(modes, classes, settings)
    summ = summary(stars, modes, settings)
    scales = timescales(modes, stars, settings)
    sim = beating_simulation(settings["seed"])
    if len({r["tic"] for r in stars}) != len(stars):
        raise ValueError("Duplicitní TIC ve statistice. Export zastaven.")
    folder = knihovna.new_run(knihovna.overview_dir(project) / "statistika" / "behy")
    figures = plots(folder / "grafy", modes, stars, scales, sim, catalog)
    clean = [{k: v for k, v in m.items() if not k.startswith("_")} for m in modes]
    meta = dict(verze_kodu=CODE_VERSION, verze_pravidel=classification["rules_version"],
                rezim_chyb_klasifikace=classification["error_mode"], pravidla_klasifikace=classification["rules"],
                vytvoreno=datetime.now().astimezone().isoformat(timespec="seconds"), nastaveni=settings,
                pocet_TIC=len(stars), pocet_rad_modu=len(clean), chybi_pm=len(missing), jednotky=UNITS,
                katalog=str(catalog_path) if catalog else "nedostupný (Parametry z katalogů zatím jen pro hvězdy s orbitou)",
                katalog_hvezd=len(catalog), souhrn=summ, grafy=figures, simulace_zaznezu=sim,
                poznamky=["Amplitudy primárně z PM při pevných frekvencích (stejná metoda napříč vzorkem); TRACK jen pro frekvence a srovnání amplitud.",
                          "FM orbitální multiplety se pro časové řady frekvencí nepoužívají.",
                          "Formální p-hodnoty předpokládají správné chyby; q je Benjaminiho–Hochbergova korekce v rodině všech testů dané veličiny.",
                          "Výběr hvězd podle PM (vyloučení kandidátů na dvojhvězdy) může potlačit některé typy vlastní proměnnosti – proto i vzorek „vše“.",
                          "df/dt se nepřisuzuje hvězdnému vývoji."])
    for target in (folder, knihovna.overview_dir(project) / "statistika"):
        EN.export_csv(target / "statistika_modu.csv", clean, MODE_FIELDS)
        EN.export_csv(target / "statistika_hvezd.csv", stars)
        EN.export_csv(target / "statistika_casovych_skal.csv", scales)
        EN.export_csv(target / "statistika_souhrn.csv", summary_rows(summ))
        if target != folder:
            for name in figures:
                with knihovna.atomic_output(target / "grafy" / name, binary=True) as stream:
                    stream.write((folder / "grafy" / name).read_bytes())
        with knihovna.atomic_output(target / "souhrn.json") as stream:
            json.dump(meta, stream, ensure_ascii=False, indent=1, default=float, allow_nan=False)
    log(f"[STATISTIKA] Hotovo: {len(stars)} hvězd, {len(clean)} řádků módů. Uloženo: {folder}")
    for s in summ:
        log(f"  {s['vzorek']}: {s['TIC']} TIC, použitelné A {s['pouzitelne_A']}, A i f {s['pouzitelne_f']}, dosud nevyhodnoceno {s['dosud_nevyhodnoceno']}")
    return folder, meta


def main(argv=None):
    p = argparse.ArgumentParser(description="Statistika časových změn amplitud a frekvencí vzorku (z hotových výsledků).")
    p.add_argument("--project", required=True)
    p.add_argument("--settings", default="{}", help="JSON: min_segments, q_alpha, low_snr, dfdt_min_segments, dfdt_min_span_days, bootstrap, seed")
    a = p.parse_args(argv)
    settings = {k: v for k, v in json.loads(a.settings).items() if k in SETTINGS}
    try:
        run(a.project, settings, log=lambda m: print(m, flush=True))
    except ValueError as exc:
        print(f"[STATISTIKA] {exc}", file=sys.stderr, flush=True)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
