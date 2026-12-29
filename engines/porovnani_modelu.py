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

Nic se nepřepisuje: výsledek je v prehled/klasifikace/modely/TIC_x.json a graf modelů v TIC_x.png (s klíčem fitu; jiný fit = zastaralé).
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


def model_table(F, data, result, drift, fits=None):
    """fits: slovník, do kterého se uloží fitované koeficienty hladkých modelů (jen pro graf)."""
    nuisance = data.nuisance_design(drift)
    N = len(data.rows)
    k0 = nuisance.shape[1]
    rows = []

    def add(model, popis, design, **extra):
        try:
            coef, chi = F.fit_linear(design, data.tau, data.W)
        except ValueError:
            return
        rows.append(dict(model=model, popis=popis, k=design.shape[1], chi2=chi, **extra))
        if fits is not None:
            fits[model] = (design, coef)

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


# ------------------------------------------------------------------ graf modelů

# vyšší stupeň užší čarou: když polynomy splynou, jsou pořád vidět všechny
PLOT_STYLE = {"přímka": ("Line", "#8a8a8a", "--", 1.6), "polynom 2": ("Polynomial, degree 2", "#257de0", "-", 4.4),
              "polynom 3": ("Polynomial, degree 3", "#f47230", "-", 2.8), "polynom 4": ("Polynomial, degree 4", "#00b894", "-", 1.4),
              "Kepler": ("Keplerian orbit", "#111111", "-", 2.2)}


def plot_models(F, data, result, table, fits, output, title):
    """Zpoždění a všechny modely v jednom grafu, pod ním zbytky po každém modelu. Jen kreslí spočtené fity.

    Od dat i křivek je odečten H0 (posun a trend každé série), aby šly módy položit přes sebe. Zbytky jsou
    přesné; křivka nahoře je průměr přes série (jejich posuny a trendy se u každého modelu mírně liší)."""
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    import anglicky
    import styl_grafu
    st = styl_grafu.current()
    output = Path(output)
    signed = f"{table['kepler_vs_poly']:+.1f}".replace("-", "−")
    rows = {r["model"]: r for r in table["models"]}
    shown = [m for m in PLOT_STYLE if m == "Kepler" or m in fits]
    h0 = next(r for r in table["models"] if r.get("h0"))
    h0_pred = fits[h0["model"]][0] @ fits[h0["model"]][1]
    grid = np.linspace(np.min(data.time), np.max(data.time), 2000)
    rel = grid - data.t_ref
    share = np.bincount(data.mode_index, minlength=len(data.modes)) / len(data.rows)
    scale = max(data.span / 2, 1e-9)

    def common_line(prediction):
        """Rozdíl posunů a trendů proti H0: přímka každé série, zprůměrovaná podle počtu měření."""
        total = np.zeros_like(grid)
        for j, weight in enumerate(share):
            at = data.mode_index == j
            x = data.time[at] - data.t_ref
            total += weight * np.polyval(np.polyfit(x, prediction[at], 1 if len(np.unique(x)) > 1 else 0), rel)
        return total

    curves, residuals = {}, {}
    for m in shown:
        if m == "Kepler":
            p = result.parameters
            pred = result.predict(data)
            smooth = pred - data.nuisance_design(result.drift) @ p[5:]
            curve = F.ltte_model(grid, *p[:5], 0., t_ref=data.t_ref)
        else:
            design, coef = fits[m]
            pred = design @ coef
            degree = rows[m].get("degree", 1)
            powers = range(2, degree + 1)
            own = coef[len(coef) - len(powers):] if len(powers) else np.zeros(0)
            smooth = design[:, len(coef) - len(powers):] @ own if len(powers) else np.zeros(len(data.rows))
            curve = sum((c * (rel / scale) ** q for c, q in zip(own, powers)), np.zeros_like(grid))
        curves[m] = curve + common_line(pred - smooth - h0_pred)
        residuals[m] = data.tau - pred

    # vážený průměr módů v segmentu: společné zpoždění je pak vidět i mezi rozptýlenými body
    weight = 1 / data.sigma ** 2
    times, at = np.unique(data.time, return_inverse=True)
    total = np.bincount(at, weight)
    mean = lambda y: np.bincount(at, weight * y) / total
    detrended = data.tau - h0_pred

    def points(ax, y):
        ax.plot(st.t(data.time), st.tau(y), "o", ms=2.6, color="#b9bec2", mew=0, label="Single modes", zorder=1)
        ax.errorbar(st.t(times), st.tau(mean(y)), yerr=st.tau(1 / np.sqrt(total)), fmt="o", ms=3.6, color="#5a6064", elinewidth=.7,
                    label="Mean of modes", zorder=2)

    def limits(ax, series):
        lo, hi = np.percentile(np.concatenate(series), [.5, 99.5])
        inner = np.concatenate([mean(y) for y in series])
        lo, hi = min(lo, inner.min()), max(hi, inner.max())
        pad = .12 * max(hi - lo, 1e-9)
        ax.set_ylim(st.tau(lo - pad), st.tau(hi + pad))

    with plt.rc_context({"font.size": st.font, "axes.spines.top": False, "axes.spines.right": False, "axes.edgecolor": "#8a8a8a"}):
        fig = plt.figure(figsize=(15, 8.6), constrained_layout=True)
        spec = fig.add_gridspec(2, len(shown), height_ratios=(1.55, 1))
        top = fig.add_subplot(spec[0, :])
        points(top, detrended)
        for m in shown:
            name, color, style, width = PLOT_STYLE[m]
            label = name + (" (H0)" if rows[m].get("h0") else "")
            top.plot(st.t(grid), st.tau(curves[m]), color=color, ls=style, lw=width, label=label, zorder=4 if m == "Kepler" else 3)
        limits(top, [detrended])
        removed = "zero point and trend" if h0.get("degree") == 1 else "zero point"
        top.set(xlabel=st.label("time", "time"), ylabel=st.label("orbit_delay", "delay", f"Delay − {removed} of each mode"))
        top.legend(fontsize=st.size(9), ncol=len(shown) + 2 if st.font <= 11 else 4, loc="lower center", bbox_to_anchor=(.5, 1), frameon=False)
        first = None
        for i, m in enumerate(shown):
            ax = fig.add_subplot(spec[1, i], sharex=top, sharey=first)
            points(ax, residuals[m])
            ax.axhline(0, color=PLOT_STYLE[m][1], ls=PLOT_STYLE[m][2], lw=1.6, zorder=3)
            gain = "H0" if rows[m].get("h0") else f"ΔBIC vs H0 = {rows[m]['delta_bic_vs_H0']:+.1f}".replace("-", "−")
            dof = len(data.rows) - rows[m]["k"]
            ax.set_title(f"{PLOT_STYLE[m][0]}\n{gain}" + (",  " if st.font <= 10 else "\n") + rf"$\chi^2_\nu$ = {rows[m]['chi2'] / max(dof, 1):.2f}", fontsize=st.size(9.5))
            ax.set_xlabel(st.label("time", "time"))
            st.ticks(ax, nbins=3 if st.time == "year" else 4)
            if first is None:
                first = ax
                ax.set_ylabel(st.label("residual", "delay", "Data − model"))
                limits(ax, [residuals[k] for k in shown])
            else:
                ax.tick_params(labelleft=False)
        for ax in fig.axes:
            ax.grid(alpha=.18)
        best = PLOT_STYLE.get(table["best_poly"], ("constant",))[0].lower()
        tic, _, cadence = str(title).partition("/")
        p = result.parameters
        heading = st.heading("orbit", f"{title} | orbit vs best smooth model ({best}): ΔBIC = {signed} (positive = orbit is better; formal errors)",
                             tic=tic.replace("_", " ").strip(), cadence=cadence.strip(), P=f"{p[0]:.4f} d", e=f"{p[2]:.3f}",
                             x=f"{p[1]:.2f} s", chi2=f"{rows['Kepler']['chi2'] / max(len(data.rows) - rows['Kepler']['k'], 1):.2f}")
        if heading:
            fig.suptitle(heading, fontsize=st.size(11.5))
        tmp = output.with_name(output.stem + ".tmp.png")
        fig.savefig(tmp, dpi=130, metadata=anglicky.png_metadata(st.note()))
        plt.close(fig)
    tmp.replace(output)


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


def analyse(F, data, result, payload, args, rules, fits=None):
    drift = bool(result.drift)
    out = dict(version=CODE_VERSION, created=datetime.now().astimezone().isoformat(timespec="seconds"),
               fit_key=payload.get("key"), N=len(data.rows), span_d=float(data.span), drift=drift)
    out.update(model_table(F, data, result, drift, fits))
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
    fits = {}
    out = analyse(F, timing, result, payload, args, rules, fits)
    out.update(tic=tic, fit=row["fit"]["id"])
    folder = models_dir(project)
    folder.mkdir(parents=True, exist_ok=True)
    import historie_fitu
    historie_fitu.keep_older(folder, tic, out["fit"])         # výsledek předchozího fitu zůstane pro porovnání
    try:
        plot_models(F, timing, result, out, fits, folder / f"{tic}.png", f"{tic} / {payload.get('cadence', '')}")
        out["plot"] = True
    except Exception as exc:                # bez grafu je výsledek pořád platný
        out["plot"] = False
        print(f"[MODELY] {tic}: graf nejde vykreslit: {exc}", flush=True)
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
    import styl_grafu
    styl_grafu.use(project)
    rules = K.load_rules(project)
    star_rows = knihovna.star_status(project)
    tics = fitted_stars(project) if a.all else [knihovna.tic_name(t) for t in a.tic]
    print(f"[MODELY] {len(tics)} hvězd s fitem.", flush=True)
    errors = 0
    for i, tic in enumerate(tics, 1):
        try:
            r = run_star(project, tic, rules, star_rows)
            ls = r.get("periodogram") or {}
            print(f"[MODELY] {i}/{len(tics)} {tic}: Kepler − nejlepší hladký model ({r['best_poly']}) ΔBIC = {K.fmt(r['kepler_vs_poly'], 4)}; "
                  f"LS {K.fmt(ls.get('P_LS'), 5)} d ({ls.get('relation', '—')})", flush=True)
        except Exception as exc:            # jedna hvězda nesmí ukončit celou dávku
            errors += 1
            print(f"[MODELY] {i}/{len(tics)} {tic}: nelze – {exc}", flush=True)
    print(f"[MODELY] Hotovo: {len(tics) - errors} hvězd, {errors} nelze. Výsledky: {models_dir(project)}", flush=True)
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
