#!/usr/bin/env python3
"""Obecná citlivost metody: simulace na umělých datech v bezrozměrných veličinách (spouští se jen ručně).

Otázky: (1) Jak velkou orbitu by hledání v TauFitu našlo? (2) Najde přitom i správnou periodu?
(3) Jak často „najde“ orbitu tam, kde žádná není?

Jedna realizace: umělé segmenty a módy s náhodně rozmístěnými mezerami, náhodné nulové body a lineární trendy
módů, bílý (gaussovský) šum, vložená kruhová nebo výstředná orbita (ω, T0 a perioda náhodně) a STEJNÉ hledání
orbity jako u skutečných hvězd (fit_orbit s výchozím nastavením). Výsledek hledání se porovná s tím, co se vložilo.

Obecnost dávají bezrozměrné veličiny:

  Q   = x · √(½ Σ 1/σ²)     (x = a₁ sin i / c; při stejných chybách Q = x·√(N/2)/σ, N = počet měření zpoždění).
                            Q² je očekávané zlepšení χ² (Δχ²) u kruhové, dobře pokryté orbity.
  P/T = perioda / délka pozorování.

Proto výsledek nezávisí na konkrétních hvězdách; převod na sekundy je x₉₀ = Q₉₀ · σ/√(N/2).

Zásady (verze 2):
  • Vkládají se jen periody, které hledání opravdu prochází (period_bounds; výchozí 20 d nebo 4 segmenty až T/2).
    Verze 1 vkládala i periody mimo tento rozsah a nulová úspěšnost tam nic neříkala o citlivosti.
  • Perioda je náhodná uvnitř intervalu P/T (log-rovnoměrně), rozmístění mezer je v každé realizaci jiné.
  • Kontrola bez orbity (Q = 0) dává podíl falešných detekcí stejného kritéria.
  • Uvádí se zvlášť „detekce“ (ΔBIC nad prahem třídy B) a „detekce se správnou periodou“ (do 10 %).
  • Práh Q₉₀ a jeho 95% interval pocházejí z křivky úspěšnosti Φ((Q − a)/b), ne ze spojnice několika bodů.
  • Opakování jde přidávat: vyšší počet opakování pokračuje v hotovém běhu.

Omezení: šum je bílý (korelovaný šum a vlastní změny pulsací falešné detekce zvyšují a citlivost snižují –
to počítá kalibrace_mc.py na datech konkrétní hvězdy) a zkouší se kritérium ΔBIC, ne celá pravidla tříd A/B.

Volitelně (star_limits) se výsledek převede na skutečné hvězdy vzorku přes jejich N, σ, T a pokrytí.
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

CODE_VERSION = "citlivost-obecna-2"
FITTER = "fittovani_orbit_kompaktni"
# Obecný tvar pozorování; shape="sample" ho vezme z mediánů projektu. Pokrytí 0,75/0,5/0,25 = málo až hodně mezer.
GENERAL = dict(baseline_d=800.0, segment_d=10.0, modes=3, coverages=[0.75, 0.5, 0.25])
DEFAULTS = dict(shape="general", q_grid=[4.0, 6.0, 8.0, 10.0, 12.0, 16.0], pt_edges=[0.06, 0.1, 0.17, 0.28, 0.45],
                e_grid=[0.0], reps=10, null_per_rep=5, baseline_d=None, segment_d=None, modes=None, coverages=None,
                mode_correlation=0.0, sigma_scatter=0.3, delta_bic=None, period_tolerance=0.1, level=0.9,
                star_limits=False, search=None)
NOT_IN_ID = ("delta_bic", "reps", "star_limits")     # nemění realizace, jen jejich počet nebo vyhodnocení
FIXED_PERIODS = [50.0, 100.0, 200.0, 400.0]
FIELDS = ["index", "template", "Q", "bin", "PT", "e", "rep", "status", "delta_chi2", "expected_chi2", "delta_bic", "P", "x", "e_fit",
          "inj_P", "inj_x", "N", "sigma_ref", "P_min", "P_max", "seconds", "error"]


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
                       sigma_eff_s=math.sqrt(len(data.rows) / float(np.sum(1 / np.square(data.sigma)))),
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


def make_templates(sample, p):
    """Šablony pozorování: obecné, nebo mediány vzorku (zaokrouhlené, aby drobná změna vzorku nezahodila hotové simulace)."""
    ok = [r for r in sample if r.get("status") == "ok"] if p["shape"] == "sample" else []
    med = lambda k: float(np.median([r[k] for r in ok]))
    T = p["baseline_d"] or (round(med("span_d") / 50) * 50 if ok else GENERAL["baseline_d"])
    w = p["segment_d"] or (round(med("segment_d")) if ok else GENERAL["segment_d"])
    M = int(p["modes"] or (round(med("n_modes")) if ok else GENERAL["modes"]))
    if p["coverages"]:
        covs = [float(c) for c in p["coverages"]]
    elif ok:
        covs = sorted({round(float(np.quantile([r["coverage"] for r in ok], q)) / 0.05) * 0.05 for q in (0.75, 0.5, 0.25)}, reverse=True)
    else:
        covs = GENERAL["coverages"]
    T, w, M = max(50.0, float(T)), max(0.5, float(w)), max(1, min(8, M))
    out, seen = [], set()
    for c in covs:
        n = segment_count(T, w, min(1.0, max(0.02, c)))
        c = min(1.0, round(n * w / T, 2))                  # skutečné pokrytí šablony (po zaokrouhlení na celé segmenty)
        if c in seen:
            continue
        seen.add(c)
        out.append(dict(id=f"T{T:g}_w{w:g}_c{c:.2f}_M{M}", baseline_d=T, segment_d=w, coverage=c, modes=M,
                        n_segments=n, N=n * M,
                        label=f"pokrytí {round(100 * c)} % ({n} segmentů po {w:g} d × {M} módy, T = {T:g} d, N = {n * M})"))
    return out


def segment_count(T, w, c, min_n=12):
    """Nejméně min_n segmentů (jinak by fit nešel spustit – stejně jako u skutečných hvězd)."""
    return min(max(min_n, int(round(c * T / w))), max(min_n, int(T // w)))


def layout(T, w, n, rng):
    """n segmentů délky w v blocích dlouhých v průměru 2 sektory TESS; první začíná v 0, poslední končí v T.
    Délky bloků i mezer jsou náhodné – jediná pevná mezera by měřila aliasy jednoho konkrétního rozvrhu."""
    free = T - n * w
    nb = 1 if free < w else min(n, max(3, int(round(n * w / 54.0))))
    cuts = np.sort(rng.choice(np.arange(1, n), nb - 1, replace=False)) if nb > 1 else []
    per = [int(k) for k in np.diff([0, *cuts, n])]
    gaps = rng.dirichlet(np.ones(nb - 1)) * free if nb > 1 else []
    segs, t = [], 0.0
    for i, k in enumerate(per):
        segs += [(float(t + j * w), float(t + (j + 1) * w)) for j in range(k)]
        t += k * w + (gaps[i] if i < nb - 1 else 0.0)
    return segs


# ------------------------------------------------------------------ jedna realizace

def quadrature(F, n=32):
    if len(F.QUAD_NODES) != n:
        from numpy.polynomial.legendre import leggauss
        F.QUAD_NODES, F.QUAD_WEIGHTS = leggauss(n)


def make_data(F, tpl, args, p, rng):
    """Umělá data bez signálu a šumu: segmenty, módy, chyby a jejich kovariance."""
    M = tpl["modes"]
    corr = np.full((M, M), p["mode_correlation"]); np.fill_diagonal(corr, 1.0)
    rows, blocks = [], []
    for i, (a, b) in enumerate(layout(tpl["baseline_d"], tpl["segment_d"], tpl["n_segments"], rng)):
        sig = np.exp(rng.normal(0.0, p["sigma_scatter"], M))
        blocks.append(sig[:, None] * corr * sig[None, :])
        for j in range(M):
            rows.append(dict(time=0.5 * (a + b), tau=0.0, sigma=float(sig[j]), mode=f"F{j + 1}", segment=f"s{i:04d}",
                             start=a, end=b, frequency=10.0 + 1.7 * j, source_flags=[]))
    data = F.TimingData(rows, blocks, [], [], "simulace")
    data.initialize(args.min_segments)
    return data, rows, blocks


def bin_limits(edges, T, pmin, pmax):
    """Část intervalu P/T, kterou hledání opravdu prochází; méně než polovina (v log P) = interval se nesimuluje."""
    lo, hi = max(edges[0] * T, pmin), min(edges[1] * T, pmax)
    if hi <= lo or math.log(hi / lo) < 0.5 * math.log(edges[1] / edges[0]):
        return None
    return lo, hi


def searched_bins(F, tpl, args, p):
    """Rozsah period hledání u šablony a indexy intervalů P/T uvnitř něj."""
    data, _, _ = make_data(F, tpl, args, p, np.random.default_rng(0))
    pmin, pmax = F.period_bounds(data, args)
    edges = p["pt_edges"]
    return pmin, pmax, [i for i in range(len(edges) - 1) if bin_limits(edges[i:i + 2], tpl["baseline_d"], pmin, pmax)]


def make_cells(templates, p):
    """Buňky jednoho opakování: (šablona, Q, interval P/T, e); Q = 0 je kontrola bez orbity."""
    out = []
    for t, tpl in enumerate(templates):
        out += [(t, 0.0, None, 0.0)] * int(p["null_per_rep"])
        out += [(t, float(Q), b, float(e)) for b in tpl["bins"] for e in p["e_grid"] for Q in p["q_grid"]]
    return out


def realization(state, index):
    """Index = opakování · počet buněk + buňka: stejný index = stejná data, i když se opakování přidají později."""
    F, templates, cells, args, seed, p = state
    if isinstance(F, str):
        import importlib
        F = importlib.import_module(F)
    quadrature(F, int(getattr(args, "quadrature_points", 32) or 32))
    rep, cell = divmod(index, len(cells))
    tid, Q, b, e = cells[cell]
    tpl = templates[tid]
    rng = np.random.default_rng(np.random.SeedSequence([seed, index]))
    row = dict(index=index, template=tpl["id"], Q=Q, bin="" if b is None else b, e=e, rep=rep, status="ok", error="")
    t0 = time.perf_counter()
    try:
        data, rows, blocks = make_data(F, tpl, args, p, rng)
        M, N = tpl["modes"], len(rows)
        sref = math.sqrt(N / float(np.sum(1 / data.sigma ** 2)))      # Q = x·√(½Σ1/σ²) = x·√(N/2)/sref
        pmin, pmax = F.period_bounds(data, args)
        row.update(N=N, sigma_ref=sref, P_min=pmin, P_max=pmax)
        off = rng.normal(0, 10, M); slope = rng.normal(0, 0.01, M)
        tau = off[data.mode_index] + slope[data.mode_index] * (data.time - data.t_ref)
        k = 0
        for cov in blocks:
            n = len(cov)
            tau[k:k + n] += np.linalg.cholesky(cov) @ rng.standard_normal(n)
            k += n
        if Q > 0:
            limits = bin_limits(p["pt_edges"][b:b + 2], tpl["baseline_d"], pmin, pmax)
            if limits is None:
                raise ValueError("Interval period je mimo rozsah hledání.")
            P = math.exp(rng.uniform(math.log(limits[0]), math.log(limits[1])))
            x = Q * sref / math.sqrt(N / 2)
            signal = F.orbit_average(data, np.array([P, x, e, rng.uniform(0, 2 * np.pi), rng.uniform(-0.5, 0.5) * P]))
            _, expected = F.fit_linear(data.nuisance_design(True), signal, data.W)   # co z orbity nezmizí v trendech
            tau += signal
            row.update(PT=P / tpl["baseline_d"], inj_P=P, inj_x=x, expected_chi2=expected)
        for r, v in zip(rows, tau):
            r["tau"] = float(v)
        sim = F.TimingData(rows, blocks, [], [], "simulace")
        sim.initialize(args.min_segments)
        with contextlib.redirect_stdout(io.StringIO()):
            fit = F.fit_orbit(sim, args)
        row.update(delta_chi2=float(fit.diagnostics["null_ephemeris_chi2"] - fit.chi2),
                   delta_bic=float(fit.diagnostics["delta_BIC_null_minus_orbit"]),
                   P=float(fit.parameters[0]), x=float(fit.parameters[1]), e_fit=float(fit.parameters[2]))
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


def outcome(r, threshold, tol):
    """(detekce, detekce se správnou periodou); hledání, které nedoběhlo, orbitu nenašlo."""
    bic = K.num(r.get("delta_bic")) if r["status"] == "ok" else None
    hit = bic is not None and bic > threshold
    P, true = K.num(r.get("P")), K.num(r.get("inj_P"))
    return hit, bool(hit and P is not None and true and abs(P - true) <= tol * true)


def tally(rows, threshold, tol):
    n = len(rows)
    res = [outcome(r, threshold, tol) for r in rows]
    hit, right = sum(a for a, _ in res), sum(b for _, b in res)
    return dict(n=n, failed=sum(r["status"] != "ok" for r in rows), hits=hit, right=right,
                detection=hit / n if n else None, detection_ci95=list(wilson(hit, n)),
                period_correct=right / n if n else None, period_ci95=list(wilson(right, n)))


def detection_map(rows, templates, p, threshold):
    out = []
    for tpl in templates:
        for e in p["e_grid"]:
            for b in range(len(p["pt_edges"]) - 1):
                base = dict(template=tpl["id"], coverage=tpl["coverage"], e=float(e), bin=b, PT_min=p["pt_edges"][b], PT_max=p["pt_edges"][b + 1])
                for Q in p["q_grid"]:
                    mine = [r for r in rows if r["template"] == tpl["id"] and str(r["bin"]) == str(b)
                            and float(r["Q"]) == float(Q) and float(r["e"]) == float(e)]
                    out.append(dict(base, Q=float(Q), searched=b in tpl["bins"], **tally(mine, threshold, p["period_tolerance"])))
    return out


def false_alarms(rows, templates, threshold):
    """Kontrola bez orbity: jak často stejné kritérium „najde“ orbitu v čistém šumu."""
    out = []
    for tpl in [None, *templates]:
        mine = [r for r in rows if float(r["Q"]) == 0 and (tpl is None or r["template"] == tpl["id"])]
        if not mine:
            continue
        hit = sum(outcome(r, threshold, 0)[0] for r in mine)
        vals = [K.num(r["delta_bic"]) for r in mine if r["status"] == "ok" and K.num(r.get("delta_bic")) is not None]
        out.append(dict(template=tpl["id"] if tpl else "all", n=len(mine), failed=sum(r["status"] != "ok" for r in mine), hits=hit,
                        rate=hit / len(mine), rate_ci95=list(wilson(hit, len(mine))),
                        delta_bic_max=max(vals) if vals else None, delta_bic_median=float(np.median(vals)) if vals else None))
    return out


_A, _B = np.arange(0.0, 30.01, 0.1), np.geomspace(0.3, 12.0, 45)


def threshold_q(points, level=0.9):
    """Q, při kterém úspěšnost dosáhne dané úrovně: křivka Φ((Q − a)/b) proložená počty (Q, n, úspěchů).

    √Δχ² má u bílého šumu přibližně rozdělení N(Q, 1), takže úspěšnost je právě taková křivka. Vrací medián a 95%
    interval (mřížka věrohodnosti, a rovnoměrně, b logaritmicky). Příznak „>“ = nad největším, „≤“ = pod nejmenším Q."""
    from scipy.special import log_ndtr
    from scipy.stats import norm
    pts = [(float(Q), int(n), int(k)) for Q, n, k in points if n]
    if len({Q for Q, _, _ in pts}) < 2:
        return dict(q=None, ci95=None, flag="nespočteno", a=None, b=None)
    a, b = _A[:, None], _B[None, :]
    like = sum(k * log_ndtr((Q - a) / b) + (n - k) * log_ndtr(-(Q - a) / b) for Q, n, k in pts)
    weight = np.exp(like - like.max()).ravel()
    q = (a + b * norm.ppf(level)).ravel()
    order = np.argsort(q)
    cum = np.cumsum(weight[order]) / weight.sum()
    lo, mid, hi = (float(q[order][min(len(q) - 1, int(np.searchsorted(cum, c)))]) for c in (0.025, 0.5, 0.975))
    i, j = np.unravel_index(int(np.argmax(like)), like.shape)
    Qs = [Q for Q, _, _ in pts]
    flag = ">" if mid > max(Qs) else "≤" if mid < min(Qs) else ""
    return dict(q=max(Qs) if flag == ">" else min(Qs) if flag else mid, ci95=[max(0.0, lo), hi], flag=flag, a=float(_A[i]), b=float(_B[j]))


def _thresholds(cells, level):
    out = dict(n=sum(c["n"] for c in cells))
    for name, key in (("", "hits"), ("_period", "right")):
        t = threshold_q([(c["Q"], c["n"], c[key]) for c in cells], level)
        out.update({f"Q90{name}": t["q"], f"Q90{name}_flag": t["flag"], f"Q90{name}_ci95": t["ci95"], f"curve{name}": [t["a"], t["b"]]})
    return out


def q_table(det_map, templates, p):
    """Q₉₀ pro šablonu × interval P/T × e, pak pro šablonu přes všechny periody a pro všechno dohromady."""
    out = []
    det_map = [c for c in det_map if c["searched"]]
    for e in p["e_grid"]:
        mine = [c for c in det_map if c["e"] == float(e)]
        out.append(dict(template="all", bin="", e=float(e), PT_min=None, PT_max=None, **_thresholds(mine, p["level"])))
        for tpl in templates:
            cells = [c for c in mine if c["template"] == tpl["id"]]
            out.append(dict(template=tpl["id"], bin="", e=float(e), PT_min=None, PT_max=None, **_thresholds(cells, p["level"])))
            for b in tpl["bins"]:
                out.append(dict(template=tpl["id"], bin=b, e=float(e), PT_min=p["pt_edges"][b], PT_max=p["pt_edges"][b + 1],
                                **_thresholds([c for c in cells if c["bin"] == b], p["level"])))
    return out


def self_check(rows):
    """Souhlasí nalezené Δχ² s očekávaným (silné orbity)? Poměr má být blízko 1; pod 0,9 hledání nenachází minimum."""
    vals = [K.num(r["delta_chi2"]) / K.num(r["expected_chi2"]) for r in rows
            if r["status"] == "ok" and (K.num(r.get("expected_chi2")) or 0) > 60 and K.num(r.get("delta_chi2")) is not None]
    return dict(n=len(vals), ratio_median=float(np.median(vals)) if vals else None)


def q_at(qtab, tid, PT, e=0.0):
    """Q₉₀ intervalu, do kterého P/T patří; mimo simulované intervaly nic."""
    for r in qtab:
        if r["template"] == tid and r["e"] == e and r["bin"] != "" and r["PT_min"] <= PT < r["PT_max"] and r["Q90"] is not None:
            return r["Q90"], r["Q90_flag"]
    return None, ""


def star_limits(sample, templates, qtab, classes, rescale):
    out = []
    for r in sample:
        if r.get("status") != "ok":
            continue
        tpl = min(templates, key=lambda t: abs(math.log(max(r["coverage"], 1e-3)) - math.log(t["coverage"])))
        c = classes.get(r["tic"], {})
        red = c.get("chi2_red_1") if c.get("chi2_red_1") is not None else r["chi2_red_H0"]
        factor = math.sqrt(max(1.0, red)) if rescale and red is not None else 1.0
        s_eff = r.get("sigma_eff_s", r["sigma_med_s"]) * factor
        norm = s_eff / math.sqrt(r["N"] / 2)
        row = dict(tic=r["tic"], kadence=r["cadence"], trida=c.get("final", ""), N=r["N"], segmentu=r["n_segments"],
                   modu=r["n_modes"], zakladna_d=r["span_d"], segment_d=r["segment_d"], pokryti=r["coverage"],
                   sablona=tpl["id"], sigma_tau_s=r["sigma_med_s"], chi2_red=red, faktor_chyb=factor, sigma_tau_ef_s=s_eff)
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

COLORS = ("#2a78d6", "#eb6834", "#1baa79")


def figures(folder, templates, det_map, qtab, null, best, p, threshold):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib.ticker import FuncFormatter, LogLocator, NullFormatter
    from scipy.stats import norm
    names = []
    plain = FuncFormatter(lambda v, _: f"{v:g}")

    def save(fig, name):
        fig.savefig(folder / name, dpi=150, metadata=EN.png_metadata()); plt.close(fig); names.append(name)

    def log_axis(axis, subs=(1, 2, 5)):       # popisky jen 1, 2, 5 · 10ⁿ, ať se nepřekrývají
        axis.set_major_locator(LogLocator(subs=subs)); axis.set_major_formatter(plain); axis.set_minor_formatter(NullFormatter())
    Qs, edges = [float(q) for q in p["q_grid"]], p["pt_edges"]
    bins = [f"{a:g}–{b:g}" for a, b in zip(edges, edges[1:])]
    e0 = float(p["e_grid"][0])
    with plt.rc_context({"font.size": 9, "axes.spines.top": False, "axes.spines.right": False}):
        # 1) křivka úspěšnosti přes všechny periody a kontrola bez orbity
        fig, axs = plt.subplots(1, 2, figsize=(9.6, 3.9), constrained_layout=True, sharey=True)
        grid = np.linspace(0, max(Qs) * 1.03, 300)
        for ax, key, ci, curve, title in ((axs[0], "hits", "detection_ci95", "curve", f"Orbit detected (ΔBIC > {threshold:g})"),
                                          (axs[1], "right", "period_ci95", "curve_period", f"Detected with the correct period (±{100 * p['period_tolerance']:g} %)")):
            for i, tpl in enumerate(templates):
                ks, ns, lo, hi = [], [], [], []
                for Q in Qs:
                    cells = [c for c in det_map if c["template"] == tpl["id"] and c["e"] == e0 and c["Q"] == Q and c["searched"]]
                    n, k = sum(c["n"] for c in cells), sum(c[key] for c in cells)
                    a, b = wilson(k, n)
                    ks.append(k / n if n else np.nan); ns.append(n); lo.append(a); hi.append(b)
                ks = np.array(ks)
                x = np.array(Qs) + (i - (len(templates) - 1) / 2) * 0.12
                ax.errorbar(x, 100 * ks, yerr=100 * np.clip([ks - lo, hi - ks], 0, None), fmt="o", ms=4.5, lw=1.2, color=COLORS[i % 3],
                            label=f"coverage {round(100 * tpl['coverage'])} %, N = {tpl['N']}")
                row = next(r for r in qtab if r["template"] == tpl["id"] and r["bin"] == "" and r["e"] == e0)
                if row[curve][0] is not None:
                    ax.plot(grid, 100 * norm.cdf((grid - row[curve][0]) / row[curve][1]), "-", lw=1.4, color=COLORS[i % 3], alpha=.8)
            ax.axhline(100 * p["level"], color="0.6", lw=.8, ls=":")
            ax.set(xlabel="Q = x·√(N/2)/σ   (signal strength)", title=title, ylim=(-3, 104), xlim=(-0.6, max(Qs) * 1.05))
        every = next((r for r in null if r["template"] == "all"), None)
        if every:
            axs[0].errorbar([0], [100 * every["rate"]], yerr=100 * np.clip([[every["rate"] - every["rate_ci95"][0]], [every["rate_ci95"][1] - every["rate"]]], 0, None),
                            fmt="s", ms=5, color="0.35", label=f"no orbit injected (n = {every['n']})")
        axs[0].set_ylabel("fraction of simulations [%]"); axs[0].legend(fontsize=7.5, frameon=False, loc="lower right")
        save(fig, "krivka_detekce.png")

        # 2) mapa podle periody
        fig, axs = plt.subplots(2, len(templates), figsize=(3.4 * len(templates) + 1, 6.2), constrained_layout=True, squeeze=False, sharex=True, sharey=True)
        for r, (key, name) in enumerate((("detection", "detected"), ("period_correct", "correct period"))):
            for ax, tpl in zip(axs[r], templates):
                m = np.full((len(Qs), len(bins)), np.nan)
                for c in det_map:
                    if c["template"] == tpl["id"] and c["e"] == e0 and c["searched"] and c[key] is not None:
                        m[Qs.index(c["Q"]), c["bin"]] = 100 * c[key]
                ax.set_facecolor("0.9")
                im = ax.imshow(m, origin="lower", aspect="auto", vmin=0, vmax=100, cmap="Blues")
                for (i, j), v in np.ndenumerate(m):
                    if np.isfinite(v):
                        ax.text(j, i, f"{v:.0f}", ha="center", va="center", fontsize=8, color="w" if v > 60 else "0.15")
                    elif j not in tpl["bins"]:
                        ax.text(j, i, "not\nsearched" if i == len(Qs) // 2 else "", ha="center", va="center", fontsize=7, color="0.4")
                ax.set_xticks(range(len(bins)), bins, fontsize=7.5); ax.set_yticks(range(len(Qs)), [f"{q:g}" for q in Qs])
                ax.set_title(f"{name}, coverage {round(100 * tpl['coverage'])} %", fontsize=9)
                if r:
                    ax.set_xlabel("P / T")
            axs[r][0].set_ylabel("Q (signal strength)")
        fig.colorbar(im, ax=axs.ravel().tolist(), label="fraction of simulations [%]", shrink=.8)
        save(fig, "mapa_detekce.png")

        # 3) převod na sekundy
        row = next(r for r in qtab if r["template"] == "all" and r["e"] == e0)
        if row["Q90"] is not None and row["Q90_flag"] != ">":
            fig, ax = plt.subplots(figsize=(5.6, 4), constrained_layout=True)
            N = np.geomspace(20, 1000, 100)
            for sigma in (5, 10, 20, 50, 100):
                y = row["Q90"] * sigma / np.sqrt(N / 2)
                ax.plot(N, y, color=COLORS[0], lw=1.6)
                ax.text(N[-1] * 1.04, y[-1], f"σ = {sigma} s", va="center", fontsize=8, color="0.25")
            ax.set(xscale="log", yscale="log", xlabel="N (number of time-delay measurements)", ylabel="smallest a₁ sin i / c found in 90 % of cases [s]",
                   title=f"Detection limit (circular orbit, white noise, Q₉₀ = {row['Q90']:.1f})", xlim=(20, 1700))
            log_axis(ax.xaxis); log_axis(ax.yaxis); ax.grid(alpha=.25, lw=.6)
            save(fig, "prevod_na_sekundy.png")

        # 4) volitelně: limity skutečných hvězd
        groups = []
        for cls, color in (("D", "#2a78d6"), ("C", "#eb6834"), ("B", "#1baa79"), ("A", "#eda100")):
            vals = [numeric(r["x90_s_P_100d"]) for r in best if r["trida"] == cls and not str(r["x90_s_P_100d"]).startswith(">")]
            vals = [v for v in vals if v and v > 0]
            if vals:
                groups.append((cls, color, vals))
        if groups:
            fig, ax = plt.subplots(figsize=(5.6, 3.8), constrained_layout=True)
            every = [v for _, _, vals in groups for v in vals]
            lo, hi = min(every), max(every)
            edges_x = np.geomspace(lo / 1.05, hi * 1.05, 20) if hi > lo else np.geomspace(lo / 1.5, lo * 1.5, 5)
            ax.hist([vals for _, _, vals in groups], bins=edges_x, stacked=True, color=[c for _, c, _ in groups],
                    label=[f"class {cls} ({len(vals)})" for cls, _, vals in groups])
            ax.set(xscale="log", xlabel="x₉₀ at P = 100 d [s]", ylabel="number of stars", title="Detection limits of the sample stars")
            log_axis(ax.xaxis); ax.legend(fontsize=7.5, frameon=False)
            save(fig, "limity.png")
    return names


# ------------------------------------------------------------------ běh

def run(project, params=None, seed=1, workers=1, pilot=0, log=print):
    project = Path(project)
    rules = K.load_rules(project)
    p = dict(DEFAULTS, **{k: v for k, v in (params or {}).items() if k in DEFAULTS and v is not None})
    threshold = float(p["delta_bic"] if p["delta_bic"] is not None else rules["B"]["delta_bic_min"])
    want_stars = bool(p["star_limits"])
    sample = []
    if want_stars or p["shape"] == "sample":       # obecná simulace hvězdy projektu vůbec nečte
        log("[CITLIVOST] Vlastnosti dat hvězd vzorku (jen čtení)…")
        sample = scan_project(project, rules["modes"]["min_segments"], log)
    F, args = fit_args(12)
    for k, v in (p.get("search") or {}).items():       # jen pro testy: rychlejší hledání
        if hasattr(args, k):
            setattr(args, k, v)
    templates = make_templates(sample, p)
    for t in templates:
        t["P_min"], t["P_max"], t["bins"] = searched_bins(F, t, args, p)
    settings = dict(code=CODE_VERSION, seed=seed, threshold=threshold, params={k: v for k, v in p.items() if k not in NOT_IN_ID},
                    templates=[{k: v for k, v in t.items() if k != "label"} for t in templates],
                    search={k: getattr(args, k) for k in ("period_peaks", "samples_per_peak", "starts_per_period", "max_nfev", "e_max", "window")})
    run_id = hashlib.sha256(json.dumps(settings, sort_keys=True, default=str).encode()).hexdigest()[:12]
    folder = out_dir(project) / run_id
    folder.mkdir(parents=True, exist_ok=True)
    cells = make_cells(templates, p)
    results = folder / "realizace.csv"
    done = {}
    for r in knihovna.read_csv(results):               # useknutý poslední řádek po násilném ukončení se spočítá znovu
        if K.num(r.get("index")) is not None and r.get("status") in ("ok", "failed") and K.num(r.get("seconds")) is not None:
            done[int(r["index"])] = r
    total = len(cells) * int(p["reps"])
    # po celých opakováních, uvnitř opakování promíchaně: i nedokončený běh má body ve všech šablonách a periodách
    order = np.concatenate([r * len(cells) + np.random.default_rng([seed, r]).permutation(len(cells)) for r in range(int(p["reps"]))])
    todo = [int(i) for i in order if int(i) not in done]
    planned = max(total, len(done))
    left_all = len(todo)
    if pilot:
        todo = [int(i) for i in np.random.default_rng(0).permutation(todo)[:pilot]]      # náhodné buňky: odhad času není jen z jedné
    for t in templates:
        log(f"  šablona {t['label']}, hledají se periody {t['P_min']:.0f}–{t['P_max']:.0f} d")
    log(f"[CITLIVOST] Běh {run_id}: {total} realizací ({len(cells)} buněk × {p['reps']} opakování), hotovo {len(done)}, "
        f"teď {len(todo)}, pracovníků {workers}; detekce ΔBIC > {threshold:g}")
    state = (F, templates, cells, args, seed, p)
    new = []
    if done:                                           # přepsat čistě (bez případného useknutého řádku)
        knihovna.write_csv(results, [{k: r.get(k, "") for k in FIELDS} for r in done.values()], FIELDS)
    fresh = not done
    with results.open("w" if fresh else "a", encoding="utf-8", newline="") as stream:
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
                    left = (left_all - k) * mean_seconds(new) / max(1, workers)
                    log(f"  [{planned - left_all + k}/{planned}] zbývá odhadem " + (f"{left / 3600:.1f} h" if left > 5400 else f"{left / 60:.0f} min"))
        finally:
            if pool:
                pool.shutdown(cancel_futures=True)
    rows = [dict(r) for r in done.values()] + new
    per = mean_seconds(rows)      # trvání jedné realizace (měřené v pracovníkovi); celý běh = per · počet / pracovníci
    det_map = detection_map(rows, templates, p, threshold)
    qtab = q_table(det_map, templates, p)
    null = false_alarms(rows, templates, threshold)
    rescale, best = bool(rules.get("rescale_errors")), []
    ci = lambda v: "" if v is None else f"{v[0]:.3f}–{v[1]:.3f}"
    knihovna.write_csv(folder / "mapa_detekce.csv", [dict(c, detection_ci95=ci(c["detection_ci95"]), period_ci95=ci(c["period_ci95"])) for c in det_map])
    knihovna.write_csv(folder / "prahy_Q.csv", [{k: ci(v) if k.endswith("ci95") else v for k, v in r.items() if not k.startswith("curve")} for r in qtab])
    if null:
        knihovna.write_csv(folder / "bez_orbity.csv", [dict(r, rate_ci95=ci(r["rate_ci95"])) for r in null])
    if want_stars:
        data = K.classify_project(project, None, rules)
        classes = {r["tic"]: dict(final=r["final"], chi2_red_1=((r.get("evaluation") or {}).get("comparison") or {}).get("reduced_chi2_1"))
                   for r in data["rows"]}
        limits = star_limits(sample, templates, qtab, classes, rescale)
        best = best_per_star(limits)
        EN.export_csv(folder / "vlastnosti_dat.csv", sample, ["tic", "cadence", "status", "N", "n_segments", "n_modes", "span_d",
                                                              "segment_d", "coverage", "sigma_med_s", "sigma_eff_s", "chi2_red_H0", "error"])
        if limits:
            EN.export_csv(folder / "limity_hvezd_kadence.csv", limits)
            EN.export_csv(folder / "limity_hvezd.csv", sorted(best, key=lambda r: int(r["tic"][4:])))
    per_all = (per * planned / max(1, workers) / 3600) if per else None
    summary = dict(run=run_id, created=datetime.now().astimezone().isoformat(timespec="seconds"), code=CODE_VERSION,
                   planned=planned, done=len(rows), complete=len(rows) >= planned, failed=sum(1 for r in rows if r["status"] != "ok"),
                   seconds_per_realization=per, estimate_hours_all=per_all, workers=workers,
                   estimate_hours_left=(per * (planned - len(rows)) / max(1, workers) / 3600) if per else None,
                   threshold=threshold, level=p["level"], params={k: v for k, v in p.items() if k != "search"}, rescale_errors=rescale,
                   templates=templates, q_table=qtab, false_alarms=null, self_check=self_check(rows), folder=str(folder),
                   detection=[dict(c, detection_ci95=c["detection_ci95"], period_ci95=c["period_ci95"]) for c in det_map],
                   sample=dict(kadenci=len(sample), pouzitelnych=sum(r["status"] == "ok" for r in sample), hvezd=len(best)) if want_stars else None,
                   classes=class_summary(best) if want_stars else [],
                   definitions=dict(Q="x·√(½Σ1/σ²) = x·√(N/2)/σ; očekávané Δχ² ≈ Q² u kruhové, dobře pokryté orbity",
                                    PT="P/T, T = délka pozorování; simulují se jen periody, které hledání prochází",
                                    x90="nejmenší x = a₁ sin i / c [s] detekované v 90 % případů: Q₉₀·σ/√(N/2)",
                                    pozn="Bílý šum a kritérium ΔBIC; korelovaný šum viz Monte Carlo konkrétní hvězdy."))
    warnings = []
    for tpl in templates:
        mine = [r for r in rows if r["template"] == tpl["id"]]
        if mine and all(r["status"] != "ok" for r in mine):
            warnings.append(f"Šablona {tpl['label']}: všechny realizace selhaly ({mine[0].get('error', '')[:120]}).")
        if not tpl["bins"]:
            warnings.append(f"Šablona {tpl['label']}: žádný interval P/T neleží v prohledávaném rozsahu period.")
    ratio = summary["self_check"]["ratio_median"]
    if ratio is not None and summary["self_check"]["n"] >= 20 and not 0.9 <= ratio <= 1.3:
        warnings.append(f"Kontrola výpočtu: nalezené Δχ² je {ratio:.2f}násobek očekávaného (má být blízko 1).")
    summary["warnings"] = warnings
    summary["grafy"] = figures(folder, templates, det_map, qtab, null, best, p, threshold) if rows else []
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
    print(f"[CITLIVOST] Hotovo {s['done']}/{s['planned']} realizací{'' if s['complete'] else ' (neúplné – spusť znovu se stejným nastavením, pokračuje)'}: {s['folder']}", flush=True)
    for w in s.get("warnings", []):
        print(f"[CITLIVOST] POZOR: {w}", flush=True)
    total = next((r for r in s["q_table"] if r["template"] == "all"), None)
    if s["complete"] and total and total["Q90"] is not None:
        print(f"  orbita nalezena v 90 % případů od Q {total['Q90_flag'] or '='} {total['Q90']:.1f}; i se správnou periodou od "
              f"Q {total['Q90_period_flag'] or '='} {total['Q90_period']:.1f}", flush=True)
    for r in s["false_alarms"][:1]:
        print(f"  bez orbity: falešná detekce v {r['hits']} z {r['n']} případů", flush=True)
    return 0 if s["complete"] else 1


if __name__ == "__main__":
    sys.exit(main())
