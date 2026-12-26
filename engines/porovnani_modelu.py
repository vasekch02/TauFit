#!/usr/bin/env python3
"""Porovnání modelů zpoždění u hotových orbitálních fitů (spouští se ručně, výsledky čte klasifikace).

Pro každý aktuální fit hvězdy se znovu načtou jeho podklady (ověřené shodou χ² s uloženými parametry) a spočte:

1. **Modely zpoždění se stejnými daty a vahami** (BIC = χ² + k ln N, menší je lepší):
   - konstanta: jen posun každé série;
   - přímka: posun + lineární trend každé série (= H0 fitu; u fitu bez trendů posuny + společná přímka);
   - přímka + společný polynom stupně 2, 3 a 4 (stejný pro všechny módy) – popisuje pomalou společnou změnu,
     aniž by bylo třeba vědět, co fyzikálně znamená;
   - Keplerova orbita (uložený fit).
   Když nejlepší z hladkých modelů vysvětlí zpoždění stejně dobře jako orbita (ΔBIC Kepler − hladký ≤ práh), orbita
   není prokázaná: jde o pomalou společnou změnu, např. dlouhoperiodickou dvojhvězdu delší než data.
2. **Perioda druhou metodou:** Lombův–Scargleův periodogram společného zpoždění (po odečtení trendů, módy v
   segmentu zprůměrované) a zvlášť každé série; vztah k periodě Keplerova fitu (shoda v rámci rozlišení 1/T,
   harmonická P/2 u výstředné orbity, 2P, roční alias ±1/rok, neshoda). Spektrální okno vzorkování (časy
   segmentů): hodnota okna na orbitální frekvenci a jeho vrcholy (např. roční cyklus pozorování TESS).

Nic se nepřepisuje: výsledek je v prehled/klasifikace/modely/TIC_x.json (s klíčem fitu; jiný fit = zastaralé).
"""
from __future__ import annotations

import argparse
from datetime import datetime
import json
import math
from pathlib import Path
import sys

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
import knihovna                         # noqa: E402
import klasifikace_dvojhvezd as K       # noqa: E402

CODE_VERSION = "modely-1"
YEAR = 365.25
DEGREES = (2, 3, 4)
DAY = 86400.0


def models_dir(project):
    return K.classification_dir(project) / "modely"


# ------------------------------------------------------------------ 1. modely

def poly_design(data, degree, drift=True):
    """Společný polynom průměrovaný přes PM segment (stejná kvadratura jako orbita); čas škálovaný na ±1."""
    import fittovani_orbit_kompaktni as F
    scale = max(data.span / 2, 1e-9)
    x = data.relative_samples / scale
    first = 2 if drift else 1
    cols = [.5 * np.sum((x ** p) * F.QUAD_WEIGHTS, axis=1) for p in range(first, degree + 1)]
    return np.column_stack(cols)


def model_table(F, data, result, drift):
    nuisance = data.nuisance_design(drift)
    N = len(data.rows)
    k0 = nuisance.shape[1]
    rows = []

    def add(model, popis, design, **extra):
        try:
            _, chi = F.fit_linear(design, data.tau, data.W)
        except ValueError:
            return
        rows.append(dict(model=model, popis=popis, k=design.shape[1], chi2=chi, **extra))

    offsets = data.nuisance_design(False)
    if drift:
        add("konstanta", "jen posun každé série", offsets)
        add("přímka", "posun + trend každé série (H0 fitu)", nuisance, h0=True, degree=1)
    else:
        add("konstanta", "jen posun každé série (H0 fitu)", offsets, h0=True)
        add("přímka", "posun každé série + společná přímka", np.column_stack([offsets, poly_design(data, 1, False)]), degree=1)
    base = nuisance if drift else np.column_stack([offsets, poly_design(data, 1, False)])
    for d in DEGREES:
        P = poly_design(data, d, True)          # stupně 2…d; lineární člen je už v přímce
        add(f"polynom {d}", f"přímka + společný polynom stupně {d}", np.column_stack([base, P]), degree=d)
    chi_k = float(np.sum((data.W @ (result.predict(data) - data.tau)) ** 2))
    rows.append(dict(model="Kepler", popis="H0 + Keplerova orbita (uložený fit)", k=k0 + 5, chi2=chi_k))
    h0 = next(r for r in rows if r.get("h0"))
    for r in rows:
        r["bic"] = r["chi2"] + r["k"] * math.log(N)
    for r in rows:
        r["delta_bic_vs_H0"] = h0["bic"] - r["bic"]
    smooth = [r for r in rows if r["model"] != "Kepler"]
    polys = [r for r in smooth if r["model"].startswith("polynom")]
    best = min(smooth, key=lambda r: r["bic"])
    return dict(N=N, models=rows, best_poly=best["model"], kepler_vs_poly=best["bic"] - rows[-1]["bic"],
                poly_vs_H0=max((r["delta_bic_vs_H0"] for r in polys), default=None))


# ------------------------------------------------------------------ 2. periodogram a okno

def relation(P_fit, P_other, span):
    """Vztah dvou period v rámci rozlišení 1/T: shoda, P/2 (harmonická), 2P, roční alias, neshoda."""
    if not (P_fit and P_other and span):
        return "nelze"
    f, g, res = 1 / P_fit, 1 / P_other, 1.5 / span
    if abs(f - g) <= res:
        return "shoda"
    if abs(2 * f - g) <= res:
        return "harmonická (P/2)"
    if abs(f / 2 - g) <= res:
        return "2P"
    if abs(abs(f - g) - 1 / YEAR) <= res:
        return "roční alias"
    return "neshoda"


def spectral_window(times, frequency):
    t = np.asarray(times, float)
    phase = 2 * np.pi * np.outer(frequency, t - t.mean())
    return (np.cos(phase).sum(axis=1) ** 2 + np.sin(phase).sum(axis=1) ** 2) / len(t) ** 2


def periodograms(F, data, result, args, drift):
    from astropy.timeseries import LombScargle
    nuisance = data.nuisance_design(drift)
    pmin, pmax = F.period_bounds(data, args)
    ls_period, _, frequency, power = F.estimate_periods(data, nuisance, pmin, pmax, args)
    P_fit = float(result.parameters[0])
    coef, _ = F.fit_linear(nuisance, data.tau, data.W)
    detrended = data.tau - nuisance @ coef
    per_mode = []
    for j, mode in enumerate(data.modes):
        idx = data.mode_index == j
        if idx.sum() < 6:
            continue
        p = np.asarray(LombScargle(data.time[idx], detrended[idx], dy=data.sigma[idx]).power(frequency))
        best = int(np.argmax(p))
        per_mode.append(dict(series=mode, P_LS=float(1 / frequency[best]), power=float(p[best]),
                             relation=relation(P_fit, 1 / frequency[best], data.span)))
    seg_times = sorted({float(r["time"]) for r in data.rows})
    window = spectral_window(seg_times, frequency)
    w_orbit = float(spectral_window(seg_times, np.array([1 / P_fit]))[0])
    peaks = [i for i in range(1, len(window) - 1) if window[i] >= window[i - 1] and window[i] >= window[i + 1] and window[i] > .3]
    order = np.argsort(power)[::-1]
    top = []
    for i in order:
        if all(abs(frequency[i] - frequency[j]) > 1 / data.span for j in top):
            top.append(int(i))
        if len(top) >= 3:
            break
    agree = sum(m["relation"] in ("shoda", "harmonická (P/2)") for m in per_mode)
    return dict(P_fit=P_fit, P_LS=float(ls_period), relation=relation(P_fit, ls_period, data.span),
                top=[dict(P=float(1 / frequency[i]), power=float(power[i])) for i in top],
                per_mode=per_mode, modes_agree=agree, modes_total=len(per_mode),
                window_at_orbit=w_orbit, window_peaks=[dict(P=float(1 / frequency[i]), window=float(window[i])) for i in peaks][:5],
                grid=[float(1 / frequency[-1]), float(1 / frequency[0])], resolution_d_inv=1 / data.span)


def analyse(F, data, result, payload, args, rules):
    drift = bool(result.drift)
    out = dict(version=CODE_VERSION, created=datetime.now().astimezone().isoformat(timespec="seconds"),
               fit_key=payload.get("key"), N=len(data.rows), span_d=float(data.span), drift=drift)
    out.update(model_table(F, data, result, drift))
    try:
        out["periodogram"] = periodograms(F, data, result, args, drift)
    except (ValueError, np.linalg.LinAlgError) as exc:
        out["periodogram"] = dict(error=str(exc)[:300])
    return out


def run_star(project, tic, rules=None, star_rows=None):
    project = Path(project)
    rules = rules or K.load_rules(project)
    tic = knihovna.tic_name(tic)
    star_rows = star_rows if star_rows is not None else knihovna.star_status(project)
    data = K.classify_project(project, [r for r in star_rows if r["tic"] == tic], rules)
    row = data["rows"][0] if data["rows"] else None
    if not row or not row.get("fit"):
        raise ValueError(f"{tic}: hvězda nemá aktuální orbitální fit")
    F, payload, args, timing, result = knihovna.load_fit_data(row["fit"]["folder"], knihovna.stars_dir(project) / tic)
    out = analyse(F, timing, result, payload, args, rules)
    out.update(tic=tic, fit=row["fit"]["id"])
    folder = models_dir(project)
    folder.mkdir(parents=True, exist_ok=True)
    with knihovna.atomic_output(folder / f"{tic}.json") as stream:
        json.dump(out, stream, ensure_ascii=False, indent=1, default=float, allow_nan=False)
    return out


def fitted_stars(project):
    data = K.classify_project(project)
    return [r["tic"] for r in data["rows"] if r.get("fit")]


def main(argv=None):
    p = argparse.ArgumentParser(description="Porovnání modelů zpoždění (přímka a polynomy vs. orbita, periodogram) pro hotové fity.")
    p.add_argument("--project", required=True)
    g = p.add_mutually_exclusive_group(required=True)
    g.add_argument("--tic", nargs="+")
    g.add_argument("--all", action="store_true", help="Všechny hvězdy s aktuálním orbitálním fitem")
    a = p.parse_args(argv)
    project = Path(a.project).resolve()
    rules = K.load_rules(project)
    star_rows = knihovna.star_status(project)
    tics = fitted_stars(project) if a.all else [knihovna.tic_name(t) for t in a.tic]
    print(f"[MODELY] {len(tics)} hvězd s fitem.", flush=True)
    errors = 0
    for i, tic in enumerate(tics, 1):
        try:
            r = run_star(project, tic, rules, star_rows)
            ls = r.get("periodogram") or {}
            print(f"[MODELY] {i}/{len(tics)} {tic}: Kepler − nejlepší hladký model ({r['best_poly']}) ΔBIC = {r['kepler_vs_poly']:.1f}; "
                  f"LS {ls.get('P_LS', float('nan')):.2f} d ({ls.get('relation', '—')})", flush=True)
        except (ValueError, OSError, KeyError, np.linalg.LinAlgError) as exc:
            errors += 1
            print(f"[MODELY] {i}/{len(tics)} {tic}: nelze – {exc}", flush=True)
    print(f"[MODELY] Hotovo: {len(tics) - errors} hvězd, {errors} nelze. Výsledky: {models_dir(project)}", flush=True)
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
