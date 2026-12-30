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


CADENCE_COLORS = ("#5a6064", "#e2703a", "#7b52ab", "#2a9d8f")
PLOT_VERSION = 2          # 2: každý model nahoře se svými body (verze 1 kreslila křivky posunuté mimo body)


def own_view(F, data, result, model, fits, grid):
    """(body, křivka na grid, zbytky) v souřadnicích jednoho modelu.

    Posun a trend si každý model fituje u každé série zvlášť, a každému vyjdou jinak. Od bodů se proto odečtou
    právě přímky tohoto modelu; pak křivka prochází body i u kadencí, které se časově nepřekrývají."""
    if model == "Kepler":
        p = result.parameters
        own_lines = data.nuisance_design(result.drift) @ p[5:]
        residual = data.tau - result.predict(data)
        curve = F.ltte_model(grid, *p[:5], 0., t_ref=data.t_ref)
    else:
        design, coef = fits[model]
        n = min(len(coef), len(data.modes) * (2 if result.drift else 1))
        own_lines = design[:, :n] @ coef[:n]
        residual = data.tau - design @ coef
        x = (grid - data.t_ref) / max(data.span / 2, 1e-9)
        first = 2 if result.drift else 1
        curve = sum((c * x ** (first + i) for i, c in enumerate(coef[n:])), np.zeros_like(grid))
    points = data.tau - own_lines
    if model != "Kepler" and result.drift and np.any(curve):
        # Rozdělení „přímka série + polynom“ není jednoznačné: společnou přímku polynomu odečíst od bodů i křivky stejně.
        line = np.polyfit(data.time - data.t_ref, points - residual, 1)
        points = points - np.polyval(line, data.time - data.t_ref)
        curve = curve - np.polyval(line, grid - data.t_ref)
    return points, curve, residual


def plot_models(F, data, result, table, fits, output, title):
    """Nahoře orbita a nejlepší hladký model, každý se svými body; dole zbytky po každém modelu. Jen kreslí spočtené fity."""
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
    looks = dict(PLOT_STYLE, konstanta=("Constant", "#8a8a8a", ":", 1.6))
    h0 = next(r for r in table["models"] if r.get("h0"))
    grid = np.linspace(np.min(data.time), np.max(data.time), 2000)
    views = {m: own_view(F, data, result, m, fits, grid) for m in dict.fromkeys([*shown, table["best_poly"]])}

    # vážený průměr módů v segmentu (zvlášť v každé kadenci): společné zpoždění je vidět i mezi rozptýlenými body
    names = [str(m).partition(":")[0] if ":" in str(m) else "" for m in data.modes]
    cadences = list(dict.fromkeys(names))
    cadence = np.array([cadences.index(n) for n in names])[data.mode_index]
    weight = 1 / data.sigma ** 2
    keys, at = np.unique(np.column_stack([cadence, data.time]), axis=0, return_inverse=True)
    at = np.asarray(at).reshape(-1)
    total = np.bincount(at, weight)
    mean = lambda y: np.bincount(at, weight * y) / total

    def points(ax, y):
        average = mean(y)
        ax.plot(st.t(data.time), st.tau(y), "o", ms=2.6, color="#b9bec2", mew=0, label="Single modes", zorder=1)
        for i, name in enumerate(cadences):
            sel = keys[:, 0] == i
            ax.errorbar(st.t(keys[sel, 1]), st.tau(average[sel]), yerr=st.tau(1 / np.sqrt(total[sel])), fmt="o", ms=3.6, elinewidth=.7,
                        color=CADENCE_COLORS[i % len(CADENCE_COLORS)], label="Mean of modes" + (f", {name}" if len(cadences) > 1 else ""), zorder=2)

    def limits(ax, series, curve=None):
        lo, hi = np.percentile(np.concatenate(series), [.5, 99.5])
        inner = np.concatenate([mean(y) for y in series] + ([curve] if curve is not None else []))
        lo, hi = min(lo, inner.min()), max(hi, inner.max())
        pad = .08 * max(hi - lo, 1e-9)
        ax.set_ylim(st.tau(lo - pad), st.tau(hi + pad))

    def quality(m):
        gain = "H0" if rows[m].get("h0") else f"ΔBIC vs H0 = {rows[m]['delta_bic_vs_H0']:+.1f}".replace("-", "−")
        return gain, rf"$\chi^2_\nu$ = {rows[m]['chi2'] / max(len(data.rows) - rows[m]['k'], 1):.2f}"

    with plt.rc_context({"font.size": st.font, "axes.spines.top": False, "axes.spines.right": False, "axes.edgecolor": "#8a8a8a"}):
        fig = plt.figure(figsize=(15, 8.6), constrained_layout=True)
        upper, lower = fig.subfigures(2, 1, height_ratios=(1.45, 1))
        removed = "zero point and trend" if h0.get("degree") == 1 else "zero point"
        pair = upper.subplots(1, 2, sharex=True)
        for ax, m, lead in ((pair[0], "Kepler", ""), (pair[1], table["best_poly"], "Best smooth model: ")):
            values, curve, _ = views[m]
            name, color, style, width = looks[m]
            points(ax, values)
            ax.plot(st.t(grid), st.tau(curve), color=color, ls=style, lw=max(2.2, min(width, 2.8)), label=name, zorder=4)
            limits(ax, [values], curve)
            gain, chi = quality(m)
            ax.set_title(lead + (name.lower() if lead else name) + f"   ({gain},  {chi})", fontsize=st.size(10.5))
            ax.set_xlabel(st.label("time", "time"))
            ax.legend(fontsize=st.size(8.5), ncol=4, loc="upper center", bbox_to_anchor=(.5, -.12), frameon=False, columnspacing=1.2, handletextpad=.5)
        pair[0].set_ylabel(st.label("orbit_delay", "delay", f"Delay − {removed} of each mode"))
        below = lower.subplots(1, len(shown), sharex=True, sharey=True, squeeze=False)[0]
        for i, (ax, m) in enumerate(zip(below, shown)):
            points(ax, views[m][2])
            ax.axhline(0, color=PLOT_STYLE[m][1], ls=PLOT_STYLE[m][2], lw=1.6, zorder=3)
            gain, chi = quality(m)
            ax.set_title(f"{PLOT_STYLE[m][0]}\n{gain}" + (",  " if st.font <= 10 else "\n") + chi, fontsize=st.size(9.5))
            ax.set_xlabel(st.label("time", "time"))
            st.ticks(ax, nbins=3 if st.time == "year" else 4)
        below[0].set_ylabel(st.label("residual", "delay", "Data − model"))
        limits(below[0], [views[m][2] for m in shown])
        for ax in [*pair, *below]:
            ax.grid(alpha=.18)
        best = looks[table["best_poly"]][0].lower()
        tic, _, cad = str(title).partition("/")
        p = result.parameters
        heading = st.heading("orbit", f"{title} | orbit vs best smooth model ({best}): ΔBIC = {signed} (positive = orbit is better; formal errors)",
                             tic=tic.replace("_", " ").strip(), cadence=cad.strip(), P=f"{p[0]:.4f} d", e=f"{p[2]:.3f}",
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
        out.update(plot=True, plot_version=PLOT_VERSION)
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
