#!/usr/bin/env python3
"""Volitelná Monte Carlo kalibrace falešných detekcí a citlivosti orbitálního hledání (spouští se jen ručně).

Pro uložený fit se znovu načtou a ověří jeho podklady (skutečné časy, délky a mezery segmentů, chyby,
mezimódové kovariance). Každá realizace projde STEJNÝM hledáním jako původní fit (fit_orbit: rozsah period,
LS píky a jejich násobky, mřížka excentricit a počátečních řešení, stejný počet startů). Statistika je
nejlepší Δχ² = χ²(H0) − χ²(H1) z celého hledání. Výběr módů je převzatý z fitu (ruční předvýběr se
nereprodukuje), proto je FAP PODMÍNĚNÁ na tomto výběru módů.

Scénáře (co který obsahuje):
  bily         H0 + gaussovský šum se skutečnými kovariancemi segmentů (mezimódové korelace, žádný červený šum).
  korelovany   jako bily + korelovaný (červený) šum: exponenciální jádro v čase pro každou sérii zvlášť
               a společná složka pro všechny módy (napodobí systematiku sektorů); amplituda a časová škála
               jsou parametry modelu, ne odhad ze vzorku.
  zazneje      syntetická fotometrie v segmentech (skutečné hranice segmentů, frekvence a amplitudy módů):
               každá pulsace má nerozlišený blízký mód (δf mezi 1/základna a 1/(2·segment), poměr amplitud r);
               fáze se měří lineárním fitem při pevných frekvencích jako v PM analýze. Žádná orbita.
  vlastni      syntetická fotometrie: vlastní změny pulsací – náhodná procházka fáze a pomalá modulace
               amplitudy, nezávisle pro každou pulsaci. Žádná orbita.
  citlivost    vložené známé orbity (mřížka P, x, e; ω a T0 náhodně) do H0 se šumem (bílým nebo korelovaným):
               úspěšnost detekce (ΔBIC nad prahem třídy B, případně Δχ² nad kalibrovanou mezí) a správnosti periody.

FAP = (r + 1)/(B + 1): B platných realizací, r z nich s Δχ² ≥ pozorované. Nikdy nulová; mez rozlišení 1/(B + 1).
Neúspěšné realizace (hledání nekonvergovalo, fáze mimo bezpečný rozsah) se počítají zvlášť a do B nevstupují.
Realizace i se semínkem se ukládají průběžně: přerušený běh pokračuje, stejné semínko dá stejné výsledky
(nezávisle na počtu pracovníků). Literatura k významnosti keplerovského hledání: Baluev 2015 (arXiv:1409.6115);
prahy pro TauFit je třeba ověřit vlastními simulacemi, PM se od radiálních rychlostí liší (průměr přes segment).
"""
from __future__ import annotations

import argparse
import contextlib
import csv
from concurrent.futures import ProcessPoolExecutor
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

CODE_VERSION = "kalibrace-1"
SCENARIOS = {
    "bily": "H0 + gaussovský šum se skutečnými kovariancemi segmentů",
    "korelovany": "H0 + bílý šum + korelovaný šum (série i společná složka módů)",
    "zazneje": "syntetická fotometrie: nerozlišené blízké módy (zázněje), bez orbity",
    "vlastni": "syntetická fotometrie: vlastní změny fáze a amplitudy pulsací, bez orbity",
    "citlivost": "vložené známé orbity do H0 se šumem: úspěšnost detekce a určení periody",
}
DEFAULTS = dict(red_amplitude_s=None, red_timescale_d=30.0, red_common_fraction=0.5,
                beat_ratio_min=0.05, beat_ratio_max=0.3, walk_cycles_per_sqrt_day=0.0002,
                am_depth_max=0.3, am_period_min_d=50.0, am_period_max_d=500.0, points_per_segment=400,
                inj_periods=5, inj_x_factors=[0.5, 1.0, 2.0, 4.0, 8.0], inj_e=[0.0, 0.3, 0.6], inj_noise="bily",
                period_tolerance=0.05)
FIELDS = ["index", "status", "delta_chi2", "delta_bic", "P", "sigma_P", "x", "e", "inj_P", "inj_x", "inj_e", "seconds", "error"]


# ------------------------------------------------------------------ simulace jedné realizace

def _blocks(data):
    offset = 0
    for cov in data.blocks:
        n = len(cov)
        yield offset, n, np.asarray(cov)
        offset += n


def white(data, rng):
    out = np.empty(len(data.rows))
    for offset, n, cov in _blocks(data):
        out[offset:offset + n] = np.linalg.cholesky(cov) @ rng.standard_normal(n)
    return out


def exp_process(times, amp, scale, rng):
    if amp <= 0 or len(times) == 0:
        return np.zeros(len(times))
    d = np.abs(times[:, None] - times[None, :])
    C = amp ** 2 * np.exp(-d / scale) + 1e-12 * amp ** 2 * np.eye(len(times))
    return np.linalg.cholesky(C) @ rng.standard_normal(len(times))


def correlated(data, rng, p):
    amp, scale, common = p["red_amplitude_s"], p["red_timescale_d"], p["red_common_fraction"]
    out = np.zeros(len(data.rows))
    series = np.array([r["mode"] for r in data.rows])
    for s in np.unique(series):
        m = series == s
        out[m] += exp_process(data.time[m], amp * math.sqrt(1 - common), scale, rng)
    seg_times = sorted({r["time"] for r in data.rows})
    shared = dict(zip(seg_times, exp_process(np.array(seg_times), amp * math.sqrt(common), scale, rng)))
    out += np.array([shared[r["time"]] for r in data.rows])
    return out


def h0_mean(F, data, drift):
    nuisance = data.nuisance_design(drift)
    coef, _ = F.fit_linear(nuisance, data.tau, data.W)
    return nuisance @ coef


def pulsation_groups(data, tol=0.002):
    """Série → pulsace (stejná frekvence v různých kadencích je tatáž pulsace)."""
    freqs = {}
    for r in data.rows:
        freqs.setdefault(r["mode"], r.get("frequency"))
    groups, out = [], {}
    for s, f in freqs.items():
        g = next((i for i, h in enumerate(groups) if f is not None and h is not None and abs(f - h) <= tol), None)
        if g is None:
            groups.append(f); g = len(groups) - 1
        out[s] = g
    return out, groups


def photometric(data, rng, p, scenario):
    """Syntetická fotometrie v segmentech a fáze změřené lineárním fitem při pevných frekvencích (jako PM)."""
    series = [r["mode"] for r in data.rows]
    group_of, gfreq = pulsation_groups(data)
    amp = {}
    for r in data.rows:
        a = K.num((r.get("source") or {}).get("amplitude"))
        amp.setdefault(r["mode"], []).append(a if a else 1e-3)
    amp = {s: float(np.median(v)) for s, v in amp.items()}
    span = float(np.ptp(data.time)) or 1.0
    seg_len = float(np.median(data.widths)) or 10.0
    G = len(gfreq)
    if scenario == "zazneje":
        lo, hi = 1 / span, max(1 / span * 1.01, 1 / (2 * seg_len))
        beat_df = rng.uniform(lo, hi, G) * rng.choice([-1, 1], G)
        beat_r = rng.uniform(p["beat_ratio_min"], p["beat_ratio_max"], G)
        beat_ph = rng.uniform(0, 2 * np.pi, G)
    else:
        walk = p["walk_cycles_per_sqrt_day"]
        am_depth = rng.uniform(0, p["am_depth_max"], G)
        am_period = rng.uniform(p["am_period_min_d"], p["am_period_max_d"], G)
        am_phase = rng.uniform(0, 2 * np.pi, G)
        # náhodná procházka fáze v časech středů segmentů (uvnitř segmentu lineárně)
        mids = np.array(sorted({r["time"] for r in data.rows}))
        steps = np.diff(mids, prepend=mids[0])
        walks = np.cumsum(rng.standard_normal((G, len(mids))) * walk * np.sqrt(steps), axis=1)
    taus, sigmas, keep, blocks = np.full(len(series), np.nan), np.full(len(series), np.nan), np.zeros(len(series), bool), []
    for offset, n, cov in _blocks(data):
        rows = data.rows[offset:offset + n]
        t0, t1 = rows[0].get("start", rows[0]["time"]), rows[0].get("end", rows[0]["time"])
        npts = int(p["points_per_segment"])
        t = np.linspace(t0, t1, npts) if t1 > t0 else np.full(npts, rows[0]["time"])
        flux = np.zeros(npts)
        sig_t = np.sqrt(np.diag(cov))
        f = np.array([r.get("frequency") or 10.0 for r in rows])
        A = np.array([amp[r["mode"]] for r in rows])
        # šum fotometrie tak, aby chyba fáze odpovídala skutečné chybě zpoždění v segmentu
        sflux = float(np.median(sig_t * f / 86400 * 2 * np.pi * A * math.sqrt(npts / 2)))
        for k, r in enumerate(rows):
            g = group_of[r["mode"]]
            phase = np.zeros(npts); a = np.full(npts, A[k])
            if scenario == "zazneje":
                flux += beat_r[g] * A[k] * np.sin(2 * np.pi * (f[k] + beat_df[g]) * t + beat_ph[g])
            else:
                phase = 2 * np.pi * np.interp(t, mids, walks[g])
                a = A[k] * (1 + am_depth[g] * np.sin(2 * np.pi * t / am_period[g] + am_phase[g]))
            flux += a * np.sin(2 * np.pi * f[k] * t + phase)
        flux += rng.standard_normal(npts) * sflux
        design = np.column_stack([np.ones(npts)] + [fn(2 * np.pi * fk * t) for fk in f for fn in (np.sin, np.cos)])
        coef, *_ = np.linalg.lstsq(design, flux, rcond=None)
        resid = flux - design @ coef
        s2 = float(resid @ resid) / max(1, npts - design.shape[1])
        C = s2 * np.linalg.inv(design.T @ design)
        grads, ok = [], True
        for k in range(n):
            a_, b_ = coef[1 + 2 * k], coef[2 + 2 * k]
            phase = math.atan2(b_, a_) / (2 * np.pi)          # cykly; A sin(x) + B cos(x) = R sin(x + φ)
            g_ = np.zeros(len(coef)); g_[1 + 2 * k:3 + 2 * k] = np.array([-b_, a_]) / (2 * np.pi * (a_ * a_ + b_ * b_))
            grads.append(-86400 / f[k] * g_)
            taus[offset + k] = -86400 * phase / f[k]
            ok &= abs(phase) < 0.4                              # jako fitter: bezpečně zabalená fáze
        Gm = np.array(grads)
        block = Gm @ C @ Gm.T
        if ok:
            keep[offset:offset + n] = True
            blocks.append(block)
            sigmas[offset:offset + n] = np.sqrt(np.diag(block))
    if not keep.any():
        raise ValueError("fáze mimo bezpečný rozsah ve všech segmentech")
    return taus, sigmas, keep, blocks


def build(F, data, tau, sigma=None, keep=None, blocks=None, min_segments=12):
    rows, out_blocks = [], []
    if keep is None:
        for i, r in enumerate(data.rows):
            rows.append(dict(r, tau=float(tau[i]), source=None))
        out_blocks = [np.asarray(c) for c in data.blocks]
    else:
        it = iter(blocks)
        for offset, n, _ in _blocks(data):
            if keep[offset]:
                for i in range(offset, offset + n):
                    rows.append(dict(data.rows[i], tau=float(tau[i]), sigma=float(sigma[i]), source=None))
                out_blocks.append(next(it))
    sim = F.TimingData(rows, out_blocks, [], [], "simulace", data.joint_info)
    sim.initialize(min_segments)
    # stejné průměrování přes segment jako ve fitu
    return sim


def realization(state, index):
    """Jedna realizace: vlastní semínko z (semínko běhu, index) – výsledek nezávisí na pořadí ani pracovnících."""
    F, data, args, scenario, p, seed, base, injection = state
    if isinstance(F, str):          # pracovní proces: modul fitteru se nepředává (ve Windows nejde serializovat)
        import importlib
        F = importlib.import_module(F)
    quadrature(F, args)
    rng = np.random.default_rng(np.random.SeedSequence([seed, index]))
    t0 = time.perf_counter()
    row = dict(index=index, status="ok", error="")
    try:
        if scenario in ("zazneje", "vlastni"):
            tau, sigma, keep, blocks = photometric(data, rng, p, scenario)
            # nulový bod a trend z H0 skutečných dat (fyzikálně nepodstatné, jen realističtější vstup)
            sim = build(F, data, tau + base, sigma, keep, blocks, args.min_segments)
        else:
            tau = base.copy()
            noise = p.get("inj_noise", "bily") if scenario == "citlivost" else scenario
            tau += white(data, rng)
            if noise == "korelovany":
                tau += correlated(data, rng, p)
            if injection is not None:
                P, x, e = injection[index]
                omega, phase = rng.uniform(0, 2 * np.pi), rng.uniform(0, 1)
                T0 = float(data.t_ref + phase * P)
                tau += F.orbit_average(data, np.array([P, x, e, omega, T0 - data.t_ref]))
                row.update(inj_P=P, inj_x=x, inj_e=e)
            sim = build(F, data, tau, min_segments=args.min_segments)
        with contextlib.redirect_stdout(io.StringIO()):
            fit = F.fit_orbit(sim, args)
        null = fit.diagnostics["null_ephemeris_chi2"]
        row.update(delta_chi2=float(null - fit.chi2), delta_bic=float(fit.diagnostics["delta_BIC_null_minus_orbit"]),
                   P=float(fit.parameters[0]), sigma_P=float(fit.errors[0]), x=float(fit.parameters[1]), e=float(fit.parameters[2]))
    except (ValueError, np.linalg.LinAlgError, FloatingPointError, RuntimeError) as exc:
        row.update(status="failed", error=str(exc)[:200])
    row["seconds"] = round(time.perf_counter() - t0, 3)
    return row


_STATE = None


def quadrature(F, args):
    """Stejný počet bodů kvadratury PM okna jako původní fit (i v nově spuštěném pracovním procesu)."""
    n = int(getattr(args, "quadrature_points", 32) or 32)
    if len(F.QUAD_NODES) != n:
        from numpy.polynomial.legendre import leggauss
        F.QUAD_NODES, F.QUAD_WEIGHTS = leggauss(n)


def portable_state(state):
    """Stav pro pracovní procesy: místo modulu jen jeho název (Windows spouští procesy znovu a vše serializuje)."""
    F = state[0]
    return (F if isinstance(F, str) else F.__name__,) + tuple(state[1:])


def _init(state):
    global _STATE
    _STATE = state


def _work(index):
    return realization(_STATE, index)


def mean_seconds(rows):
    """Průměrné trvání jedné realizace z jejího vlastního měření (souběžní pracovníci se pak dělí zvlášť)."""
    vals = [float(r["seconds"]) for r in rows if K.num(r.get("seconds")) is not None]
    return sum(vals) / len(vals) if vals else None


# ------------------------------------------------------------------ statistika

def clopper_pearson(k, n, level=0.95):
    from scipy.stats import beta
    if n == 0:
        return (0.0, 1.0)
    a = (1 - level) / 2
    lo = 0.0 if k == 0 else float(beta.ppf(a, k, n - k + 1))
    hi = 1.0 if k == n else float(beta.ppf(1 - a, k + 1, n - k))
    return lo, hi


def fap_summary(rows, observed):
    ok = [r for r in rows if r["status"] == "ok" and K.num(r.get("delta_chi2")) is not None]
    B = len(ok)
    r = sum(1 for x in ok if float(x["delta_chi2"]) >= observed)
    lo, hi = clopper_pearson(r, B)
    failed = len(rows) - B
    return dict(B=B, r=r, failed=failed, FAP=(r + 1) / (B + 1),
                FAP_if_failed_exceed=(r + failed + 1) / (B + failed + 1),
                failed_fraction=failed / len(rows) if rows else None,
                p_CI95=[lo, hi], FAP_upper95=max(hi, 1 / (B + 1)), resolution=1 / (B + 1), observed_delta_chi2=observed,
                note="FAP = (r+1)/(B+1), nikdy nulová. Nejistota: 95% Clopperův–Pearsonův interval podílu r/B; "
                     "pod mezí rozlišení 1/(B+1) data nic neříkají. Neúspěšné realizace (hledání nekonvergovalo) nejsou v B; "
                     "konzervativní mez je FAP_if_failed_exceed = (r+f+1)/(B+f+1), jako by všechny překročily pozorované Δχ².")


def critical_delta_chi2(rows, fap=1e-3):
    ok = sorted(float(r["delta_chi2"]) for r in rows if r["status"] == "ok" and K.num(r.get("delta_chi2")) is not None)
    if len(ok) + 1 < 1 / fap:
        return None
    k = math.ceil((1 - fap) * (len(ok) + 1)) - 1
    return ok[min(k, len(ok) - 1)]


def wilson(k, n, z=1.96):
    if n == 0:
        return (0.0, 1.0)
    p = k / n
    d = 1 + z * z / n
    c = (p + z * z / (2 * n)) / d
    h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return max(0.0, c - h), min(1.0, c + h)


def sensitivity_table(rows, rules, crit, span, tol):
    cells = {}
    for r in rows:
        if r.get("inj_P") in (None, ""):
            continue
        key = (float(r["inj_P"]), float(r["inj_x"]), float(r["inj_e"]))
        cells.setdefault(key, []).append(r)
    out = []
    for (P, x, e), items in sorted(cells.items()):
        ok = [r for r in items if r["status"] == "ok"]
        det = [r for r in ok if float(r["delta_bic"]) > rules["B"]["delta_bic_min"] and (crit is None or float(r["delta_chi2"]) >= crit)]
        right = [r for r in det if abs(float(r["P"]) - P) <= tol * P]
        lo, hi = wilson(len(det), len(ok)); plo, phi = wilson(len(right), len(ok))
        out.append(dict(P_d=P, x_s=x, e=e, cycles=span / P, n=len(ok), failed=len(items) - len(ok),
                        detection_rate=len(det) / len(ok) if ok else None, detection_ci95=[lo, hi],
                        period_correct_rate=len(right) / len(ok) if ok else None, period_ci95=[plo, phi]))
    return out


def bh_qvalues(pvalues):
    """Benjaminiho–Hochbergovy q-hodnoty (monotónní, ≤ 1)."""
    m = len(pvalues)
    order = sorted(range(m), key=lambda i: pvalues[i])
    q = [0.0] * m
    prev = 1.0
    for rank, i in reversed(list(enumerate(order, 1))):
        prev = min(prev, pvalues[i] * m / rank)
        q[i] = prev
    return q


# ------------------------------------------------------------------ běh pro hvězdu

def calibration_dir(project):
    return knihovna.overview_dir(project) / "kalibrace"


def validated_params(params):
    """Stejné meze v rozhraní i v příkazové řádce, bez tichého krácení seznamů."""
    if not isinstance(params, dict):
        raise ValueError("Chybí parametry simulace.")
    clean = {}
    for key, value in params.items():
        if key not in DEFAULTS:
            raise ValueError(f"Neznámý parametr simulace {key}.")
        if value is None and key == "red_amplitude_s":
            continue
        if key == "inj_noise":
            if value not in ("bily", "korelovany"):
                raise ValueError("Neznámý druh šumu.")
            clean[key] = value
            continue
        multiple = isinstance(DEFAULTS[key], list)
        values = value if multiple else [value]
        if not isinstance(values, list) or not values:
            raise ValueError(f"Zadej neprázdný seznam hodnot pro {key}.")
        if any(type(x) not in (int, float) or K.num(x) is None or x < 0 for x in values):
            raise ValueError(f"Parametr {key} musí obsahovat konečná nezáporná čísla.")
        if multiple and len(set(values)) != len(values):
            raise ValueError(f"Duplicitní hodnoty v {key}. Použij desetinnou tečku.")
        clean[key] = [float(x) for x in values] if multiple else float(value)
    p = dict(DEFAULTS, **clean)
    if p["red_common_fraction"] > 1 or p["red_timescale_d"] <= 0:
        raise ValueError("Společná složka musí být mezi 0 a 1 a časová škála musí být kladná.")
    if p["beat_ratio_min"] > p["beat_ratio_max"] or not 0 < p["am_period_min_d"] <= p["am_period_max_d"]:
        raise ValueError("Zkontroluj pořadí mezí amplitud a period modulace.")
    if any(x >= 1 for x in p["inj_e"]):
        raise ValueError("Excentricita musí být v rozsahu 0 ≤ e < 1.")
    if any(p[k] < 1 or p[k] % 1 for k in ("inj_periods", "points_per_segment")):
        raise ValueError("Počty period a bodů musí být kladná celá čísla.")
    if p["inj_periods"] * len(p["inj_x_factors"]) * len(p["inj_e"]) > 1_000_000:
        raise ValueError("Počet buněk přesahuje limit jednoho milionu realizací.")
    return clean


def read_checkpoint(path, n, injection=None):
    """Změna délky běhu nesmí do souhrnu přimíchat další indexy ani jinou mřížku."""
    if not path.exists() or path.stat().st_size == 0:
        return {}
    with path.open("r", encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream, strict=True)
        if reader.fieldnames != FIELDS:
            raise ValueError(f"Nesouhlasí hlavička simulací v {path}. Soubor zůstal beze změny.")
        done = {}
        for r in reader:
            if None in r or None in r.values() or not r["index"].isdigit() or r["status"] not in ("ok", "failed"):
                raise ValueError(f"Poškozené simulace v {path} na řádku {reader.line_num}.")
            i = int(r["index"])
            if i >= n:
                continue
            if i in done:
                raise ValueError(f"Duplicitní realizace {i} v {path}.")
            if r["status"] == "ok":
                if any(K.num(r[k]) is None for k in ("delta_chi2", "delta_bic", "P")):
                    raise ValueError(f"Neplatný výsledek simulace {i} v {path}.")
                if injection is not None and tuple(K.num(r[k]) for k in ("inj_P", "inj_x", "inj_e")) != injection[i]:
                    raise ValueError(f"Realizace {i} patří k jiné injekci v {path}.")
            done[i] = r
    return done


def white_reference(project, tic, settings):
    """Jediný kompatibilní běh. Nesčítat opakování se stejným semínkem ani různé fity."""
    candidates = []
    for path in (calibration_dir(project) / "bily" / tic).glob("*/souhrn.json"):
        rec = K._json(path)
        if not isinstance(rec, dict) or rec.get("scenario") != "bily" or rec.get("tic") != tic:
            continue
        if not settings.get("fit_key") or rec.get("fit_key") != settings["fit_key"]:
            continue
        if any((rec.get("settings") or {}).get(k) != settings.get(k) for k in ("search", "code")):
            continue
        if rec.get("B") and rec.get("planned"):
            candidates.append((rec["B"], rec.get("created", ""), path, rec))
    if not candidates:
        return [], None
    _, _, path, rec = max(candidates, key=lambda x: x[:3])
    rows = read_checkpoint(path.with_name("realizace.csv"), rec["planned"])
    return list(rows.values()), rec["run"]


def run_star(project, tic, scenario, n, seed, workers, params, pilot=0, star_rows=None, log=print):
    project = Path(project)
    rules = K.load_rules(project)
    tic = knihovna.tic_name(tic)
    star_rows = star_rows if star_rows is not None else knihovna.star_status(project)
    data_row = K.classify_project(project, [r for r in star_rows if r["tic"] == tic], rules)["rows"]
    if not data_row or not data_row[0].get("fit"):
        raise ValueError(f"{tic}: hvězda nemá aktuální orbitální fit")
    row = data_row[0]
    F, payload, args, data, _ = knihovna.load_fit_data(row["fit"]["folder"], knihovna.stars_dir(project) / tic)
    args.quiet = True
    p = dict(DEFAULTS, **validated_params(params if params is not None else {}))
    drift = not getattr(args, "no_drift", False)
    observed = float(payload["diagnostics"]["null_ephemeris_chi2"] - payload["chi2"])
    base = h0_mean(F, data, drift)
    if scenario == "korelovany" or (scenario == "citlivost" and p["inj_noise"] == "korelovany"):
        if p["red_amplitude_s"] is None:
            # výchozí amplituda: nadbytek rozptylu reziduí orbitálního modelu nad chybami (konzervativně ≥ 0)
            fit = knihovna.load_fit_data(row["fit"]["folder"], knihovna.stars_dir(project) / tic)[4]
            res = data.tau - fit.predict(data)
            p["red_amplitude_s"] = float(math.sqrt(max(0.0, np.mean(res ** 2) - np.mean(data.sigma ** 2))))
    injection = None
    if scenario == "citlivost":
        pmin, pmax = F.period_bounds(data, args)
        periods = np.geomspace(pmin * 1.05, pmax * 0.95, int(p["inj_periods"]))
        sigma = float(np.median(data.sigma))
        xs = [float(k) * sigma for k in p["inj_x_factors"]]
        grid = [(float(P), x, float(e)) for P in periods for x in xs for e in p["inj_e"]]
        per = max(1, math.ceil(n / len(grid)))
        injection = [grid[i // per % len(grid)] for i in range(per * len(grid))]
        n = len(injection)
    settings = dict(scenario=scenario, seed=seed, params=p, fit_key=payload.get("key"), code=CODE_VERSION,
                    search={k: getattr(args, k, None) for k in ("period_min", "period_max", "period_peaks", "samples_per_peak",
                                                                 "starts_per_period", "max_nfev", "e_max", "no_drift", "window", "covariance")})
    if injection is not None:
        # Index i označuje jinou buňku, pokud se změní počet opakování na buňku.
        settings["grid_repetitions"] = per
        settings["grid"] = grid
    run_id = hashlib.sha256(json.dumps(settings, sort_keys=True, default=str).encode()).hexdigest()[:12]
    folder = calibration_dir(project) / scenario / tic / run_id
    folder.mkdir(parents=True, exist_ok=True)
    results = folder / "realizace.csv"
    done = read_checkpoint(results, n, injection)
    todo = [i for i in range(n) if i not in done]
    if pilot:
        todo = todo[:pilot]
    log(f"  {SCENARIOS[scenario]}; běh {run_id}; hotovo {len(done)}/{n}, teď {len(todo)} realizací, pracovníků {workers}"
        + (f"; Δχ²_obs = {observed:.3f}" if scenario != "citlivost" else f"; mřížka {len(set(injection))} buněk"))
    state = (F, data, args, scenario, p, seed, base, injection)
    new = []
    new_file = not results.is_file() or results.stat().st_size == 0
    if not new_file and todo:
        with results.open("rb") as stream:
            stream.seek(-1, 2)
            if stream.read(1) not in (b"\n", b"\r"):
                raise ValueError(f"Nedokončený poslední řádek simulací v {results}. Zápis zastaven.")
    with results.open("a", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=FIELDS, extrasaction="ignore")
        if new_file:
            writer.writeheader()
        pool = ProcessPoolExecutor(max_workers=workers, initializer=_init, initargs=(portable_state(state),)) if workers > 1 else None
        try:
            iterator = pool.map(_work, todo, chunksize=1) if pool else (realization(state, i) for i in todo)
            for k, r in enumerate(iterator, 1):
                writer.writerow(r); stream.flush()
                new.append(r)
                if k % max(1, min(50, len(todo) // 20 or 1)) == 0 or k == len(todo):
                    left = (n - len(done) - k) * mean_seconds(new) / max(1, workers)
                    log(f"  [{len(done) + k}/{n}] {k} nových; zbývá odhadem {left / 3600:.1f} h" if left > 600 else
                        f"  [{len(done) + k}/{n}] {k} nových; zbývá odhadem {left / 60:.1f} min")
        finally:
            if pool:
                pool.shutdown(cancel_futures=True)
    all_rows = list(done.values()) + new
    per = mean_seconds(new)      # trvání jedné realizace; celý běh ≈ per · n / pracovníci
    summary = dict(tic=tic, fit=row["fit"]["id"], fit_key=payload.get("key"), scenario=scenario, scenario_text=SCENARIOS[scenario],
                   run=run_id, seed=seed, planned=n, settings=settings, created=datetime.now().astimezone().isoformat(timespec="seconds"),
                   seconds_per_realization=per, estimate_hours_all=(per * n / max(1, workers) / 3600) if per else None,
                   conditional="FAP je podmíněná na ručním výběru módů (nereprodukuje se) a na nastavení hledání shodném s fitem.",
                   inputs_identical=payload.get("_inputs_identical", True))
    if scenario == "citlivost":
        white_rows, summary["white_run"] = white_reference(project, tic, settings)
        crit = critical_delta_chi2(white_rows)
        summary.update(critical_delta_chi2_fap_1e3=crit, criterion=f"ΔBIC > {rules['B']['delta_bic_min']}" + (f" a Δχ² ≥ {crit:.2f} (FAP 0,001 z bílého šumu)" if crit else " (kalibrovaná mez Δχ² zatím není – málo realizací bílého šumu)"),
                       table=sensitivity_table(all_rows, rules, crit, float(np.ptp(data.time)), p["period_tolerance"]),
                       noise=p["inj_noise"])
    else:
        summary.update(fap_summary(all_rows, observed))
    with knihovna.atomic_output(folder / "souhrn.json") as stream:
        json.dump(summary, stream, ensure_ascii=False, indent=1, default=float, allow_nan=False)
    write_overview(project)
    return summary


def latest_summaries(project, *, by_fit=False):
    out = {}
    for path in calibration_dir(project).glob("*/TIC_*/*/souhrn.json"):
        s = K._json(path)
        if not isinstance(s, dict) or not s.get("tic") or s.get("scenario") not in SCENARIOS:
            continue
        key = (s["tic"], s["scenario"], s.get("fit_key")) if by_fit else (s["tic"], s["scenario"])
        if key not in out or (s.get("B", 0), s.get("created", "")) > (out[key].get("B", 0), out[key].get("created", "")):
            out[key] = dict(s, path=str(path))
    return out


FAP_KEYS = ("tic", "scenar", "popis", "neuspesne", "podil_r_B_CI95_dolni", "podil_r_B_CI95_horni", "FAP_horni_mez_95",
            "FAP_neuspesne_jako_prekroceni", "mez_rozliseni", "rodina_testu", "pracovni_prah", "pod_prahem", "seminko", "beh", "podminena")


def write_overview(project):
    """prehled/kalibrace/kalibrace_fap.csv: FAP po hvězdách a scénářích, korekce na vícenásobné testování
    v rodině = všechny hvězdy s dokončenou kalibrací daného scénáře (ne celý vzorek)."""
    rows = []
    summaries = latest_summaries(project)
    for scenario in SCENARIOS:
        if scenario == "citlivost":
            continue
        fam = [s for (t, sc), s in sorted(summaries.items()) if sc == scenario and s.get("B")]
        q = bh_qvalues([s["FAP"] for s in fam]) if fam else []
        for s, qv in zip(fam, q):
            rows.append(dict(tic=s["tic"], scenar=scenario, popis=SCENARIOS[scenario], B=s["B"], r=s["r"], neuspesne=s["failed"],
                             FAP=s["FAP"], podil_r_B_CI95_dolni=s["p_CI95"][0], podil_r_B_CI95_horni=s["p_CI95"][1],
                             FAP_horni_mez_95=s["FAP_upper95"], FAP_neuspesne_jako_prekroceni=s.get("FAP_if_failed_exceed"),
                             mez_rozliseni=s["resolution"],
                             rodina_testu=len(fam), FAP_Bonferroni=min(1.0, s["FAP"] * len(fam)), q_BH=qv,
                             pracovni_prah=0.001, pod_prahem=s["FAP"] < 0.001, delta_chi2_obs=s["observed_delta_chi2"],
                             seminko=s["seed"], beh=s["run"], fit=s["fit"], podminena=s["conditional"]))
    if rows:
        EN.export_csv(calibration_dir(project) / "kalibrace_fap.csv", rows)
    return rows


def main(argv=None):
    p = argparse.ArgumentParser(description="Monte Carlo kalibrace falešných detekcí a citlivosti (jen vybrané hvězdy).")
    p.add_argument("--project", required=True)
    p.add_argument("--tic", nargs="+", required=True)
    p.add_argument("--scenario", choices=sorted(SCENARIOS), default="bily")
    p.add_argument("--n", type=int, default=1000, help="Počet realizací (u citlivosti celkem přes mřížku).")
    p.add_argument("--seed", type=int, default=1)
    p.add_argument("--workers", type=int, default=max(1, (os.cpu_count() or 2) - 1))
    p.add_argument("--pilot", type=int, default=0, help="Spočítat jen tolik realizací a odhadnout čas celého běhu.")
    p.add_argument("--params", default="{}", help="JSON: parametry scénáře (viz DEFAULTS).")
    a = p.parse_args(argv)
    if a.n < 1 or a.n > 1_000_000 or a.workers < 1 or a.pilot < 0:
        p.error("Neplatný počet realizací, pracovníků nebo pilotních realizací.")
    params = json.loads(a.params)
    rows = knihovna.star_status(a.project)
    errors = 0
    for i, tic in enumerate(a.tic, 1):
        print(f"[{i}/{len(a.tic)}] {tic}", flush=True)
        try:
            s = run_star(a.project, tic, a.scenario, a.n, a.seed, a.workers, params, a.pilot, rows,
                         log=lambda m: print(m, flush=True))
            if s.get("seconds_per_realization"):
                print(f"  Čas na realizaci {s['seconds_per_realization']:.1f} s → celý běh ({s['planned']} realizací, {a.workers} pracovníků) "
                      f"≈ {s['estimate_hours_all']:.1f} h", flush=True)
            if "FAP" in s:
                print(f"  FAP = (r+1)/(B+1) = ({s['r']}+1)/({s['B']}+1) = {s['FAP']:.3g}; horní 95% mez {s['FAP_upper95']:.3g}; "
                      f"neúspěšných {s['failed']}; mez rozlišení {s['resolution']:.2g}", flush=True)
            elif s.get("table"):
                for c in s["table"]:
                    print(f"  P={c['P_d']:.1f} d x={c['x_s']:.1f} s e={c['e']:.1f}: detekce {c['detection_rate']}, perioda {c['period_correct_rate']} (n={c['n']})", flush=True)
        except (ValueError, OSError, KeyError) as exc:
            errors += 1
            print(f"  NELZE: {exc}", file=sys.stderr, flush=True)
    print(f"[KALIBRACE] Hotovo: {len(a.tic) - errors} hvězd, {errors} nelze.", flush=True)
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
