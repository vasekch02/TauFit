#!/usr/bin/env python3
"""Obecná citlivost metody: simulace na umělých datech v bezrozměrných veličinách (spouští se jen ručně).

Otázka: jak velkou orbitu by hledání v TauFitu našlo – obecně, ne jen u jedné hvězdy?
Citlivost závisí hlavně na poměru signálu a šumu a na periodě vůči délce pozorování. Proto se simuluje
v bezrozměrných veličinách:

  Q   = x · √(N/2) / σ_τ    (x = a₁ sin i / c, N = počet měření zpoždění, σ_τ = medián chyby zpoždění);
                            u kruhové, dobře pokryté orbity je očekávané Δχ² ≈ Q²,
  P/T = perioda / délka pozorování (časová základna).

Šablony pozorování (délka základny T, délka PM segmentu, pokrytí základny daty, počet módů) se berou ze
vzorku projektu (mediány; pokrytí v kvartilech vzorku), aby simulace odpovídala skutečným datům. Každá
realizace: umělé segmenty a módy, chyby s rozptylem a mezimódovou korelací, náhodné nulové body a trendy,
gaussovský šum, vložená orbita (P, x, e; ω a T0 náhodně) a STEJNÉ hledání orbity jako fit (fit_orbit
s výchozím nastavením). Detekce: ΔBIC nad prahem třídy B; zvlášť se uvádí i správně nalezená perioda.
Hledání, které nekonvergovalo, se počítá jako nenalezená orbita (konzervativně).

Výsledek: úspěšnost detekce v mřížce (šablona, P/T, e, Q), práh Q₉₀ (90% detekce) a pro každou hvězdu
a kadenci vzorku limit x₉₀(P) = Q₉₀(P/T) · σ_τ,ef / √(N/2) z jejích skutečných N, σ_τ, T a pokrytí
(nejbližší šablona). V režimu přeškálovaných chyb je σ_τ,ef = σ_τ · √max(1, χ²_red). Je to přiblížení:
skutečné mezery a rozdělení chyb se liší od šablon; ověř je simulací citlivosti na datech několika
konkrétních hvězd (kalibrace_mc.py, scénář citlivost). Bílý šum: v korelovaném šumu bývá citlivost horší.
"""
from __future__ import annotations

import argparse
import contextlib
from concurrent.futures import ProcessPoolExecutor
import csv
from datetime import datetime
import hashlib
import io
import json
import math
import os
from pathlib import Path
import sys
import time

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
import anglicky as EN                   # noqa: E402
import knihovna                         # noqa: E402
import klasifikace_dvojhvezd as K       # noqa: E402
from portable import read_folder        # noqa: E402

CODE_VERSION = "citlivost-obecna-1"
FITTER = "fittovani_orbit_kompaktni"
DEFAULTS = dict(q_grid=[2.0, 4.0, 6.0, 8.0, 12.0, 16.0], pt_grid=[0.05, 0.1, 0.2, 0.35, 0.5, 0.75],
                e_grid=[0.0, 0.5], reps=6, baseline_d=None, segment_d=None, modes=None, coverages=None,
                mode_correlation=0.25, sigma_scatter=0.3, delta_bic=None, period_tolerance=0.05, level=0.9, search=None)
FIXED_PERIODS = [50.0, 100.0, 200.0, 400.0]
FIELDS = ["index", "template", "Q", "PT", "e", "rep", "status", "delta_chi2", "delta_bic", "P", "x", "e_fit",
          "inj_P", "inj_x", "N", "sigma_ref", "seconds", "error"]
FALLBACK = dict(baseline_d=700.0, segment_d=10.0, modes=3, coverages=[1.0, 0.5, 0.25])


def out_dir(project):
    return knihovna.overview_dir(project) / "kalibrace" / "obecna"


# ------------------------------------------------------------------ vlastnosti dat vzorku

def fit_args(min_segments=12):
    import importlib
    F = importlib.import_module(FITTER)
    args = F.build_parser().parse_args([])
    args.quiet = True
    args.covariance = "diagonal"         # jen počty a chyby měření; kovariance tu nehraje roli
    args.min_segments = int(min_segments)
    return F, args


def scan_star(F, star_dir, args):
    """Každá kadence hvězdy: N, σ_τ, základna, pokrytí, χ²_red H0 – se stejným výběrem módů jako fit bez revize."""
    out = []
    for cad in sorted((Path(star_dir) / "analyza").glob("*"), key=lambda p: knihovna._cad_key(p.name)):
        if not cad.is_dir():
            continue
        folder = read_folder(cad)
        if not (folder / "pm.csv").is_file():
            continue
        row = dict(tic=Path(star_dir).name, cadence=cad.name)
        try:
            with contextlib.redirect_stdout(io.StringIO()):
                data = F.load_pipeline(folder, args, F.Snapshot())
            nuisance = data.nuisance_design(True)
            _, chi0 = F.fit_linear(nuisance, data.tau, data.W)
            seg = {}
            for r in data.rows:
                seg[r["segment"]] = (r.get("start", r["time"]), r.get("end", r["time"]))
            widths = [b - a for a, b in seg.values()]
            span = float(data.span)
            row.update(status="ok", N=len(data.rows), n_segments=data.n_segments, n_modes=len(data.modes),
                       span_d=span, segment_d=float(np.median(widths)) if widths else None,
                       coverage=min(1.0, sum(widths) / span) if span > 0 else None,
                       sigma_med_s=float(np.median(data.sigma)),
                       chi2_red_H0=chi0 / max(1, len(data.rows) - nuisance.shape[1]))
        except (ValueError, OSError, KeyError, TypeError, np.linalg.LinAlgError) as exc:
            row.update(status="nelze", error=str(exc)[:200])
        out.append(row)
    return out


def scan_project(project, min_segments=12, log=print):
    F, args = fit_args(min_segments)
    stars = sorted(knihovna.stars_dir(project).glob("TIC_*"), key=lambda p: int(p.name[4:]) if p.name[4:].isdigit() else 0)
    rows = []
    for i, star in enumerate(stars, 1):
        rows += scan_star(F, star, args)
        if i % 100 == 0 or i == len(stars):
            log(f"  vlastnosti dat: {i}/{len(stars)} hvězd, {sum(r['status'] == 'ok' for r in rows)} použitelných kadencí")
    return rows


def templates_from_sample(sample, p):
    """Šablony pozorování: mediány vzorku (zaokrouhlené, aby drobná změna vzorku nezahodila hotové simulace)."""
    ok = [r for r in sample if r.get("status") == "ok"]
    med = lambda k: float(np.median([r[k] for r in ok])) if ok else None
    T = p["baseline_d"] or (round(med("span_d") / 50) * 50 if ok else FALLBACK["baseline_d"])
    w = p["segment_d"] or (round(med("segment_d")) if ok else FALLBACK["segment_d"])
    M = int(p["modes"] or (round(med("n_modes")) if ok else FALLBACK["modes"]))
    if p["coverages"]:
        covs = [float(c) for c in p["coverages"]]
    elif ok:
        covs = sorted({round(float(np.quantile([r["coverage"] for r in ok], q)) / 0.05) * 0.05 for q in (0.75, 0.5, 0.25)}, reverse=True)
    else:
        covs = FALLBACK["coverages"]
    T, w, M = max(50.0, float(T)), max(0.5, float(w)), max(1, min(8, M))
    out = []
    seen = set()
    for c in covs:
        c = min(1.0, max(0.02, c))
        segs = layout(T, w, c)
        c = min(1.0, round(len(segs) * w / T, 2))          # skutečné pokrytí šablony (po zaokrouhlení na celé segmenty)
        if c in seen:
            continue
        seen.add(c)
        out.append(dict(id=f"T{T:g}_w{w:g}_c{c:.2f}_M{M}", baseline_d=T, segment_d=w, coverage=c, modes=M,
                        n_segments=len(segs), N=len(segs) * M, segments=segs,
                        label=f"pokrytí {round(100 * c)} % ({len(segs)} segmentů × {M} módy, T = {T:g} d, segment {w:g} d)"))
    return out


def layout(T, w, c, min_n=12):
    """Segmenty délky w v blocích (souvislé pozorování, nebo bloky po ~3 sektorech TESS rovnoměrně v základně).
    Nejméně min_n segmentů (jinak by fit nešel spustit – stejně jako u skutečných hvězd)."""
    n = min(max(min_n, int(round(c * T / w))), max(min_n, int(T // w)))
    nb = 1 if c >= 0.95 else max(2, int(round(c * T / 81.0)))
    nb = min(nb, n)
    per = [n // nb + (1 if i < n % nb else 0) for i in range(nb)]
    lengths = [k * w for k in per]
    starts = [0.0] if nb == 1 else list(np.linspace(0.0, max(0.0, T - lengths[-1]), nb))
    segs, last = [], -math.inf
    for s0, k in zip(starts, per):
        s0 = max(s0, last)
        for j in range(k):
            segs.append((float(s0 + j * w), float(s0 + (j + 1) * w)))
        last = segs[-1][1]
    return segs


# ------------------------------------------------------------------ jedna realizace

def quadrature(F, n=32):
    if len(F.QUAD_NODES) != n:
        from numpy.polynomial.legendre import leggauss
        F.QUAD_NODES, F.QUAD_WEIGHTS = leggauss(n)


def realization(state, index):
    F, templates, cells, args, seed, p = state
    if isinstance(F, str):
        import importlib
        F = importlib.import_module(F)
    quadrature(F, int(getattr(args, "quadrature_points", 32) or 32))
    tid, Q, PT, e, rep = cells[index]
    tpl = templates[tid]
    rng = np.random.default_rng(np.random.SeedSequence([seed, index]))
    row = dict(index=index, template=tpl["id"], Q=Q, PT=PT, e=e, rep=rep, status="ok", error="")
    t0 = time.perf_counter()
    try:
        M = tpl["modes"]
        corr = np.full((M, M), p["mode_correlation"]); np.fill_diagonal(corr, 1.0)
        rows, blocks = [], []
        for i, (a, b) in enumerate(tpl["segments"]):
            sig = np.exp(rng.normal(0.0, p["sigma_scatter"], M))
            blocks.append(sig[:, None] * corr * sig[None, :])
            for j in range(M):
                rows.append(dict(time=0.5 * (a + b), tau=0.0, sigma=float(sig[j]), mode=f"F{j + 1}", segment=f"s{i:04d}",
                                 start=a, end=b, frequency=10.0 + 1.7 * j, source_flags=[]))
        data = F.TimingData(rows, blocks, [], [], "simulace")
        data.initialize(args.min_segments)
        N = len(rows)
        sref = float(np.median(data.sigma))
        P = PT * tpl["baseline_d"]
        x = Q * sref / math.sqrt(N / 2)
        omega, T0 = rng.uniform(0, 2 * np.pi), rng.uniform(-0.5, 0.5) * P
        tau = np.zeros(N)
        off = rng.normal(0, 10, M); slope = rng.normal(0, 0.01, M)
        tau += off[data.mode_index] + slope[data.mode_index] * (data.time - data.t_ref)
        k = 0
        for cov in blocks:
            n = len(cov)
            tau[k:k + n] += np.linalg.cholesky(cov) @ rng.standard_normal(n)
            k += n
        tau += F.orbit_average(data, np.array([P, x, e, omega, T0]))
        for r, v in zip(rows, tau):
            r["tau"] = float(v)
        sim = F.TimingData(rows, blocks, [], [], "simulace")
        sim.initialize(args.min_segments)
        with contextlib.redirect_stdout(io.StringIO()):
            fit = F.fit_orbit(sim, args)
        row.update(delta_chi2=float(fit.diagnostics["null_ephemeris_chi2"] - fit.chi2),
                   delta_bic=float(fit.diagnostics["delta_BIC_null_minus_orbit"]),
                   P=float(fit.parameters[0]), x=float(fit.parameters[1]), e_fit=float(fit.parameters[2]),
                   inj_P=P, inj_x=x, N=N, sigma_ref=sref)
    except (ValueError, np.linalg.LinAlgError, FloatingPointError, RuntimeError) as exc:
        row.update(status="failed", error=str(exc)[:200])
    row["seconds"] = round(time.perf_counter() - t0, 3)
    return row


_STATE = None


def _init(state):
    global _STATE
    _STATE = state


def _work(index):
    return realization(_STATE, index)


def mean_seconds(rows):
    """Průměrné trvání jedné realizace z jejího vlastního měření. Pracovníci běží souběžně, proto se
    odhad zbývajícího času dělí jejich počtem (dřív se paralelní běh započítal dvakrát nebo vůbec)."""
    vals = [float(r["seconds"]) for r in rows if K.num(r.get("seconds")) is not None]
    return sum(vals) / len(vals) if vals else None


# ------------------------------------------------------------------ vyhodnocení

def wilson(k, n, z=1.96):
    if n == 0:
        return (0.0, 1.0)
    q = k / n
    d = 1 + z * z / n
    c = (q + z * z / (2 * n)) / d
    h = z * math.sqrt(q * (1 - q) / n + z * z / (4 * n * n)) / d
    return max(0.0, c - h), min(1.0, c + h)


def detection_map(rows, threshold, tol):
    cells = {}
    for r in rows:
        cells.setdefault((r["template"], float(r["Q"]), float(r["PT"]), float(r["e"])), []).append(r)
    out = []
    for (tid, Q, PT, e), items in sorted(cells.items()):
        # neúspěšné hledání (nekonvergovalo) na datech s vloženou orbitou = orbita nenalezena (konzervativně)
        ok = [r for r in items if r["status"] == "ok" and K.num(r.get("delta_bic")) is not None]
        det = [r for r in ok if float(r["delta_bic"]) > threshold]
        right = [r for r in det if abs(float(r["P"]) - float(r["inj_P"])) <= tol * float(r["inj_P"])]
        n = len(items)
        lo, hi = wilson(len(det), n)
        out.append(dict(template=tid, Q=Q, PT=PT, e=e, n=n, failed=n - len(ok),
                        detection=len(det) / n if n else None, detection_ci95=[lo, hi],
                        period_correct=len(right) / n if n else None))
    return out


def threshold_q(cells, level):
    """Q, při kterém úspěšnost detekce poprvé dosáhne úrovně (interpolace v log Q; úspěšnost zmonotonizovaná
    kumulativním maximem). (hodnota, příznak): '≤' už při nejmenším Q, '>' ani při největším."""
    pts = sorted((c["Q"], c["detection"]) for c in cells if c["detection"] is not None)
    if not pts:
        return None, "nespočteno"
    best, prev = -1.0, None
    for Q, d in pts:
        best = max(best, d)
        if best >= level:
            if prev is None:
                return Q, "≤"
            q0, d0 = prev
            if best == d0:
                return Q, ""
            f = (level - d0) / (best - d0)
            return float(math.exp(math.log(q0) + f * (math.log(Q) - math.log(q0)))), ""
        prev = (Q, best)
    return pts[-1][0], ">"


def q_table(det_map, templates, p):
    out = []
    for tpl in templates:
        for e in p["e_grid"]:
            for PT in p["pt_grid"]:
                cells = [c for c in det_map if c["template"] == tpl["id"] and c["e"] == float(e) and c["PT"] == float(PT)]
                q90, flag = threshold_q(cells, p["level"])
                q50, flag50 = threshold_q(cells, 0.5)
                out.append(dict(template=tpl["id"], coverage=tpl["coverage"], e=float(e), PT=float(PT), Q90=q90, Q90_flag=flag,
                                Q50=q50, Q50_flag=flag50, n=sum(c["n"] for c in cells)))
    return out


def q_at(qtab, tid, PT, e=0.0):
    """Q₉₀ pro libovolné P/T: lineárně v log P/T mezi body mřížky; mimo mřížku nic. '>' = nedosaženo."""
    pts = sorted((r["PT"], r["Q90"], r["Q90_flag"]) for r in qtab if r["template"] == tid and r["e"] == e)
    pts = [x for x in pts if x[1] is not None]
    if not pts or PT < pts[0][0] or PT > pts[-1][0]:
        return None, ""
    for (a, qa, fa), (b, qb, fb) in zip(pts, pts[1:]):
        if a <= PT <= b:
            if ">" in (fa, fb):
                return (qa if fa != ">" else qb), ">"
            f = (math.log(PT) - math.log(a)) / (math.log(b) - math.log(a)) if b > a else 0.0
            return float(math.exp(math.log(qa) + f * (math.log(qb) - math.log(qa)))), fa or fb
    a, qa, fa = pts[-1]
    return (qa, fa) if PT == a else (None, "")


def star_limits(sample, templates, qtab, p, classes, rescale):
    out = []
    for r in sample:
        if r.get("status") != "ok":
            continue
        tpl = min(templates, key=lambda t: abs(math.log(max(r["coverage"], 1e-3)) - math.log(t["coverage"])))
        c = classes.get(r["tic"], {})
        red = c.get("chi2_red_1") if c.get("chi2_red_1") is not None else r["chi2_red_H0"]
        factor = math.sqrt(max(1.0, red)) if rescale and red is not None else 1.0
        s_eff = r["sigma_med_s"] * factor
        norm = s_eff / math.sqrt(r["N"] / 2)
        row = dict(tic=r["tic"], kadence=r["cadence"], trida=c.get("final", ""), N=r["N"], segmentu=r["n_segments"],
                   modu=r["n_modes"], zakladna_d=r["span_d"], segment_d=r["segment_d"], pokryti=r["coverage"],
                   sablona=tpl["id"], sigma_tau_s=r["sigma_med_s"], chi2_red=red, faktor_chyb=factor, sigma_tau_ef_s=s_eff)
        for PT in p["pt_grid"]:
            q, flag = q_at(qtab, tpl["id"], float(PT))
            row[f"x90_s_PT_{PT:g}"] = (flag if flag in (">", "≤") else "") + (f"{q * norm:.4g}" if q is not None else "")
        for P in FIXED_PERIODS:
            q, flag = q_at(qtab, tpl["id"], P / r["span_d"])
            row[f"x90_s_P_{P:g}d"] = "" if q is None else (flag if flag in (">", "≤") else "") + f"{q * norm:.4g}"
        out.append(row)
    return out


def best_per_star(limits):
    """Za hvězdu kadence s nejmenším σ_τ,ef/√(N/2) (nejcitlivější); společný fit kadencí by byl o něco lepší."""
    best = {}
    for r in limits:
        key = r["sigma_tau_ef_s"] / math.sqrt(r["N"] / 2)
        if r["tic"] not in best or key < best[r["tic"]][0]:
            best[r["tic"]] = (key, r)
    return [v[1] for v in best.values()]


def numeric(v):
    try:
        return float(str(v).lstrip("≤>"))
    except (TypeError, ValueError):
        return None


def class_summary(best):
    out = []
    groups = {}
    for r in best:
        groups.setdefault(r["trida"] or "—", []).append(r)
    for cls in sorted(groups):
        items = groups[cls]
        entry = dict(trida=cls, hvezd=len(items))
        for P in (100.0, 200.0):
            vals = [numeric(r[f"x90_s_P_{P:g}d"]) for r in items if not str(r[f"x90_s_P_{P:g}d"]).startswith(">")]
            vals = [v for v in vals if v is not None]
            entry[f"x90_P{P:g}d_median_s"] = float(np.median(vals)) if vals else None
            entry[f"x90_P{P:g}d_kvartily_s"] = [float(np.quantile(vals, 0.25)), float(np.quantile(vals, 0.75))] if vals else None
            entry[f"x90_P{P:g}d_n"] = len(vals)
        out.append(entry)
    return out


# ------------------------------------------------------------------ grafy

def figures(folder, templates, det_map, qtab, best, p):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    names = []
    Qs, PTs = sorted({float(q) for q in p["q_grid"]}), sorted({float(x) for x in p["pt_grid"]})
    with plt.rc_context({"font.size": 9, "axes.spines.top": False, "axes.spines.right": False}):
        fig, axs = plt.subplots(1, len(templates), figsize=(4.2 * len(templates), 3.8), constrained_layout=True, squeeze=False)
        for ax, tpl in zip(axs[0], templates):
            grid = np.full((len(Qs), len(PTs)), np.nan)
            for c in det_map:
                if c["template"] == tpl["id"] and c["e"] == 0.0 and c["detection"] is not None:
                    grid[Qs.index(c["Q"]), PTs.index(c["PT"])] = c["detection"]
            im = ax.imshow(grid, origin="lower", aspect="auto", vmin=0, vmax=1, cmap="viridis",
                           extent=(-0.5, len(PTs) - 0.5, -0.5, len(Qs) - 0.5))
            for (i, j), v in np.ndenumerate(grid):
                if np.isfinite(v):
                    ax.text(j, i, f"{round(100 * v)}", ha="center", va="center", fontsize=7, color="k" if v > 0.6 else "w")
            ax.set_xticks(range(len(PTs)), [f"{x:g}" for x in PTs]); ax.set_yticks(range(len(Qs)), [f"{q:g}" for q in Qs])
            ax.set(xlabel="P / T", ylabel="Q = x·√(N/2)/σ_τ", title=f"coverage {round(100 * tpl['coverage'])} %, e = 0")
        fig.colorbar(im, ax=axs[0].tolist(), label="detection fraction (ΔBIC above threshold)")
        fig.savefig(folder / "mapa_detekce.png", dpi=150, metadata=EN.png_metadata()); plt.close(fig); names.append("mapa_detekce.png")

        fig, axs = plt.subplots(1, 2, figsize=(10, 3.8), constrained_layout=True)
        for i, tpl in enumerate(templates):
            for e, ls in zip(p["e_grid"], ("-", "--", ":")):
                pts = [(r["PT"], r["Q90"]) for r in qtab if r["template"] == tpl["id"] and r["e"] == float(e) and r["Q90_flag"] != ">" and r["Q90"]]
                if pts:
                    axs[0].plot(*zip(*pts), ls, marker="o", ms=3, color=f"C{i}",
                                label=f"coverage {round(100 * tpl['coverage'])} %, e = {e:g}")
        axs[0].set(xscale="log", yscale="log", xlabel="P / T", ylabel=f"Q for {round(100 * p['level'])}% detection",
                   title="Required signal strength (lower = more sensitive)")
        from matplotlib.ticker import FormatStrFormatter
        for axis in (axs[0].xaxis, axs[0].yaxis):
            axis.set_major_formatter(FormatStrFormatter("%g")); axis.set_minor_formatter(FormatStrFormatter("%g"))
        if axs[0].get_legend_handles_labels()[0]:
            axs[0].legend(fontsize=7)
        groups = []
        for cls, color in (("D", "C0"), ("C", "C1"), ("B", "C2"), ("A", "C3")):
            vals = [numeric(r["x90_s_P_100d"]) for r in best if r["trida"] == cls and not str(r["x90_s_P_100d"]).startswith(">")]
            vals = [v for v in vals if v and v > 0]
            if vals:
                groups.append((cls, color, vals))
        if groups:
            every = [v for _, _, vals in groups for v in vals]
            lo, hi = min(every), max(every)
            bins = np.geomspace(lo / 1.05, hi * 1.05, 20) if hi > lo else np.geomspace(lo / 1.5, lo * 1.5, 5)
            axs[1].hist([vals for _, _, vals in groups], bins=bins, stacked=True, color=[c for _, c, _ in groups],
                        label=[f"{cls} ({len(vals)})" for cls, _, vals in groups])
        axs[1].set(xlabel="x₉₀ at P = 100 d [s]", ylabel="number of stars", title="Smallest reliably detectable orbit")
        if axs[1].has_data():
            axs[1].set_xscale("log"); axs[1].xaxis.set_major_formatter(FormatStrFormatter("%g")); axs[1].xaxis.set_minor_formatter(FormatStrFormatter("%g"))
        else:
            axs[1].text(0.5, 0.5, "No stars with a limit at P = 100 d yet", ha="center", va="center", transform=axs[1].transAxes)
        if axs[1].get_legend_handles_labels()[0]:
            axs[1].legend(fontsize=7)
        fig.savefig(folder / "limity.png", dpi=150, metadata=EN.png_metadata()); plt.close(fig); names.append("limity.png")
    return names


# ------------------------------------------------------------------ běh

def run(project, params=None, seed=1, workers=1, pilot=0, log=print):
    project = Path(project)
    rules = K.load_rules(project)
    p = dict(DEFAULTS, **{k: v for k, v in (params or {}).items() if k in DEFAULTS and v is not None})
    threshold = float(p["delta_bic"] if p["delta_bic"] is not None else rules["B"]["delta_bic_min"])
    log("[CITLIVOST] Vlastnosti dat hvězd vzorku (jen čtení)…")
    sample = scan_project(project, rules["modes"]["min_segments"], log)
    templates = templates_from_sample(sample, p)
    F, args = fit_args(12)
    for k, v in (p.get("search") or {}).items():       # jen pro testy: rychlejší hledání
        if hasattr(args, k):
            setattr(args, k, v)
    settings = dict(code=CODE_VERSION, seed=seed, threshold=threshold,
                    params={k: v for k, v in p.items() if k not in ("delta_bic",)},
                    templates=[{k: v for k, v in t.items() if k not in ("segments", "label")} for t in templates],
                    search={k: getattr(args, k) for k in ("period_peaks", "samples_per_peak", "starts_per_period", "max_nfev", "e_max", "window")})
    run_id = hashlib.sha256(json.dumps(settings, sort_keys=True, default=str).encode()).hexdigest()[:12]
    folder = out_dir(project) / run_id
    folder.mkdir(parents=True, exist_ok=True)
    cells = [(ti, float(Q), float(PT), float(e), rep) for ti in range(len(templates)) for PT in p["pt_grid"]
             for e in p["e_grid"] for Q in p["q_grid"] for rep in range(int(p["reps"]))]
    results = folder / "realizace.csv"
    done = {int(r["index"]): r for r in knihovna.read_csv(results)}
    todo = [i for i in range(len(cells)) if i not in done]
    if pilot:
        todo = todo[:pilot]
    for t in templates:
        log(f"  šablona {t['label']}")
    log(f"[CITLIVOST] Běh {run_id}: {len(cells)} realizací ({len(templates)} šablony × {len(p['pt_grid'])} P/T × {len(p['e_grid'])} e × "
        f"{len(p['q_grid'])} Q × {p['reps']}), hotovo {len(done)}, teď {len(todo)}, pracovníků {workers}; detekce ΔBIC > {threshold:g}")
    state = (F, templates, cells, args, seed, p)
    new = []
    fresh = not results.is_file()
    with results.open("a", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=FIELDS, extrasaction="ignore")
        if fresh:
            writer.writeheader()
        pool = (ProcessPoolExecutor(max_workers=workers, initializer=_init, initargs=((F.__name__,) + state[1:],))
                if workers > 1 and len(todo) > 1 else None)
        try:
            it = pool.map(_work, todo, chunksize=1) if pool else (realization(state, i) for i in todo)
            for k, r in enumerate(it, 1):
                writer.writerow(r); stream.flush()
                new.append(r)
                if k % max(1, min(50, len(todo) // 20 or 1)) == 0 or k == len(todo):
                    left = (len(cells) - len(done) - k) * mean_seconds(new) / max(1, workers)
                    log(f"  [{len(done) + k}/{len(cells)}] zbývá odhadem " + (f"{left / 3600:.1f} h" if left > 600 else f"{left / 60:.1f} min"))
        finally:
            if pool:
                pool.shutdown(cancel_futures=True)
    rows = [dict(r) for r in done.values()] + new
    per = mean_seconds(new)      # trvání jedné realizace (měřené v pracovníkovi); celý běh = per · počet / pracovníci
    det_map = detection_map(rows, threshold, p["period_tolerance"])
    qtab = q_table(det_map, templates, p)
    data = K.classify_project(project, None, rules)
    classes = {r["tic"]: dict(final=r["final"], chi2_red_1=((r.get("evaluation") or {}).get("comparison") or {}).get("reduced_chi2_1"))
               for r in data["rows"]}
    rescale = bool(rules.get("rescale_errors"))
    limits = star_limits(sample, templates, qtab, p, classes, rescale)
    best = best_per_star(limits)
    EN.export_csv(folder / "vlastnosti_dat.csv", sample, ["tic", "cadence", "status", "N", "n_segments", "n_modes", "span_d",
                                                                 "segment_d", "coverage", "sigma_med_s", "chi2_red_H0", "error"])
    knihovna.write_csv(folder / "mapa_detekce.csv", [dict(c, detection_ci95=f"{c['detection_ci95'][0]:.3f}–{c['detection_ci95'][1]:.3f}") for c in det_map])
    knihovna.write_csv(folder / "prahy_Q.csv", qtab)
    if limits:
        EN.export_csv(folder / "limity_hvezd_kadence.csv", limits)
        EN.export_csv(folder / "limity_hvezd.csv", sorted(best, key=lambda r: int(r["tic"][4:])))
    complete = len(rows) >= len(cells)
    summary = dict(run=run_id, created=datetime.now().astimezone().isoformat(timespec="seconds"), code=CODE_VERSION,
                   planned=len(cells), done=len(rows), complete=complete, failed=sum(1 for r in rows if r["status"] != "ok"),
                   seconds_per_realization=per, estimate_hours_all=(per * len(cells) / max(1, workers) / 3600) if per else None,
                   threshold=threshold, level=p["level"], params=settings["params"], rescale_errors=rescale,
                   templates=[{k: v for k, v in t.items() if k != "segments"} for t in templates],
                   sample=dict(kadenci=len(sample), pouzitelnych=sum(r["status"] == "ok" for r in sample), hvezd=len(best)),
                   q_table=qtab, classes=class_summary(best), folder=str(folder),
                   definitions=dict(Q="x·√(N/2)/σ_τ (σ_τ = medián chyby zpoždění; očekávané Δχ² ≈ Q² u kruhové orbity)",
                                    PT="P/T, T = časová základna dat kadence",
                                    x90="nejmenší x = a₁ sin i / c [s] detekované v 90 % případů (ΔBIC > práh třídy B)",
                                    pozn="Bílý šum a šablony pozorování ze vzorku; ověř simulací citlivosti na datech konkrétních hvězd."))
    warnings = []
    for tpl in templates:
        mine = [r for r in rows if r["template"] == tpl["id"]]
        if mine and all(r["status"] != "ok" for r in mine):
            warnings.append(f"Šablona {tpl['label']}: všechny realizace selhaly ({mine[0].get('error', '')[:120]}).")
    summary["warnings"] = warnings
    summary["grafy"] = figures(folder, templates, det_map, qtab, best, p) if rows else []
    text = json.dumps(summary, ensure_ascii=False, indent=1, default=float)
    (folder / "souhrn.json").write_text(text, encoding="utf-8")
    (out_dir(project) / "posledni.json").write_text(json.dumps(dict(run=run_id, folder=str(folder)), ensure_ascii=False), encoding="utf-8")
    return summary


def latest(project):
    pointer = K._json(out_dir(project) / "posledni.json") or {}
    folder = out_dir(project) / str(pointer.get("run", ""))
    if pointer.get("run") and (folder / "souhrn.json").is_file():
        return K._json(folder / "souhrn.json"), folder
    return None, out_dir(project)


def main(argv=None):
    ap = argparse.ArgumentParser(description="Obecná citlivost orbitálního hledání na umělých datech (bezrozměrně).")
    ap.add_argument("--project", required=True)
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--workers", type=int, default=max(1, (os.cpu_count() or 2) - 1))
    ap.add_argument("--pilot", type=int, default=0)
    ap.add_argument("--params", default="{}", help="JSON: viz DEFAULTS")
    a = ap.parse_args(argv)
    if a.workers < 1 or a.pilot < 0:
        ap.error("Neplatný počet pracovníků nebo pilotních realizací.")
    s = run(a.project, json.loads(a.params), a.seed, a.workers, a.pilot, log=lambda m: print(m, flush=True))
    if s.get("seconds_per_realization"):
        print(f"[CITLIVOST] {s['seconds_per_realization']:.1f} s na realizaci → celý běh ({s['planned']} realizací, {a.workers} pracovníků) "
              f"≈ {s['estimate_hours_all']:.1f} h", flush=True)
    print(f"[CITLIVOST] Hotovo {s['done']}/{s['planned']} realizací{'' if s['complete'] else ' (neúplné – spusť znovu se stejným nastavením, pokračuje)'}; "
          f"limity pro {s['sample']['hvezd']} hvězd: {s['folder']}", flush=True)
    for w in s.get("warnings", []):
        print(f"[CITLIVOST] POZOR: {w}", flush=True)
    for c in s["classes"]:
        if c.get("x90_P100d_median_s") is not None:
            print(f"  třída {c['trida']}: {c['hvezd']} hvězd, medián x₉₀ při P = 100 d: {c['x90_P100d_median_s']:.3g} s", flush=True)
    return 0 if s["complete"] else 1


if __name__ == "__main__":
    sys.exit(main())
