#!/usr/bin/env python3
"""Plný fit orbity se ZVOLENOU periodou vedle hlavního fitu (např. konkurenční perioda z kontroly periody).

Stejná data, módy, chyby, přímky sérií i fitter jako u hlavního fitu; perioda je volná, ale hledá se jen v okně
kolem zvolené hodnoty (±0,35/T ve frekvenci, T = délka pozorování). Výsledek se uloží do
hvezdy/TIC_…/zkousene_periody/<kadence>/fit_…; hlavní fit, třída, hodnocení ani verdikt se nemění.
Teprve volba „Použít jako hlavní“ (--use) z něj udělá hlavní fit hvězdy; dosavadní zůstane mezi staršími.
"""
from __future__ import annotations

import argparse
from contextlib import contextmanager
import copy
import math
from pathlib import Path
import sys

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
import historie_fitu                    # noqa: E402
import knihovna                         # noqa: E402

VERSION = "zvolena-perioda-1"
HALF_WIDTH = .35                        # polovina okna v jednotkách 1/T; sousední minima jsou od sebe aspoň 0,5/T
MAX_SPANS = 2.5


def window(P, span):
    f, step = 1 / P, HALF_WIDTH / span
    return 1 / (f + step), 1 / (f - step) if f - step > 1 / (3 * span) else 3 * span


@contextmanager
def known_start(F, data, found, drift):
    """Řešení nalezené kontrolou periody jako první start fitu; ostatní starty zůstávají."""
    original = F.initial_guesses
    if found:
        orbit = [found["P"], found["x"], found["e"], found["omega"], found["T0"] - data.t_ref]
        nuisance = data.nuisance_design(drift)
        coef, _ = F.fit_linear(nuisance, data.tau - F.orbit_average(data, np.array(orbit)), data.W)

        def guesses(data_, nuisance_, period, emax):
            orbit[2] = min(orbit[2], emax * .999999)
            return [np.r_[orbit, coef], *original(data_, nuisance_, period, emax)]
        F.initial_guesses = guesses
    try:
        yield
    finally:
        F.initial_guesses = original


def fit_period(project, tic, fit_id, P):
    """Nafituje zvolenou periodu na datech daného fitu a uloží ji stranou. Vrací (složka, fit_result, převzato)."""
    project, tic, P = Path(project), knihovna.tic_name(tic), float(P)
    star = knihovna.stars_dir(project) / tic
    cadence, _, name = str(fit_id).partition("/")
    source = historie_fitu.fit_folder(project, tic, f"orbita:{cadence}/{name}")
    F, payload, base, data, _, snapshot, job = knihovna.load_fit_inputs(source, star)
    pmin, pmax = F.period_bounds(data, base)
    if not (math.isfinite(P) and pmin <= P <= MAX_SPANS * data.span):
        raise ValueError(f"Perioda musí být {pmin:.0f} až {MAX_SPANS * data.span:.0f} d.")
    low, high = window(P, data.span)
    low = max(low, .5 * pmin)
    args = copy.copy(base)
    args.period_min, args.period_max, args.period_guess = low, high, P
    args.starts_per_period, args.show = max(4, int(base.starts_per_period)), False
    args.trial_period = dict(P=P, base_fit=f"{tic}/{fit_id}", search_min=min(pmin, low), search_max=max(pmax, high))
    key = F.digest([VERSION, F.VERSION, payload["key"], P, low, high, snapshot.hashes])
    output = star / historie_fitu.TRIALS / cadence / ("fit_" + key[:12])
    saved = F.cached_result(output, key)
    if saved:
        return output, saved, True
    import profil_periody
    checked = (profil_periody.current(project, tic, payload["key"]) or {}).get("minima") or []
    found = next((m for m in checked if abs(m["P"] / P - 1) < 1e-3), None)
    with known_start(F, data, found, not args.no_drift):
        result = F.fit_orbit(data, args)
    result.notes.append(f"Perioda zvolena ručně ({P:.5g} d); hledalo se jen mezi {low:.5g} a {high:.5g} d.")
    # periodogram v grafu přes celý rozsah, ne jen přes úzké okno
    wide = copy.copy(args)
    wide.period_guess = None
    result.ls_period, _, result.frequency, result.power = F.estimate_periods(
        data, data.nuisance_design(not args.no_drift), args.trial_period["search_min"], args.trial_period["search_max"], wide)
    result.diagnostics["trial_window_days"] = [low, high]
    result.diagnostics["period_bounds_days"] = [args.trial_period["search_min"], args.trial_period["search_max"]]
    return output, F.save_outputs(data, result, output, job, args, snapshot, key), False


def main(argv=None):
    p = argparse.ArgumentParser(description="Fit orbity se zvolenou periodou vedle hlavního fitu.")
    p.add_argument("--project", required=True)
    p.add_argument("--tic", required=True)
    p.add_argument("--fit", help="Hlavní fit, jehož data se použijí: <kadence>/fit_…")
    p.add_argument("--period", type=float, help="Zvolená perioda [d].")
    p.add_argument("--use", help="Místo fitování: tento fit (ref) použít jako hlavní.")
    a = p.parse_args(argv)
    import styl_grafu
    styl_grafu.use(a.project)
    try:
        tic = knihovna.tic_name(a.tic)
        if a.use:
            old, new = historie_fitu.promote(a.project, tic, a.use)
            print(f"[ZVOLENÁ PERIODA] {tic}: hlavní je teď fit P = {new['P']:.6g} d; předchozí (P = {old['P']:.6g} d) zůstal mezi staršími.", flush=True)
            return 0
        if not a.fit or a.period is None:
            p.error("Chybí --fit a --period.")
        print(f"[ZVOLENÁ PERIODA] {tic}: fit kolem P = {a.period:g} d", flush=True)
        output, payload, reused = fit_period(a.project, tic, a.fit, a.period)
        q = payload["parameters"]
        text = lambda k: f"{q[k]['value']:.5g} ± {q[k]['sigma']:.2g}" if q[k]["sigma"] is not None else f"{q[k]['value']:.5g}"
        print(("  Převzato hotové.\n" if reused else "") + f"  P = {text('P_orb_days')} d, x = {text('a1_sini_c_s')} s, e = {text('e')}, "
              f"χ² = {payload['chi2']:.1f}, oběhů {payload['diagnostics']['cycles_covered']:.1f}", flush=True)
        print("[ZVOLENÁ PERIODA] Hotovo. Hlavní fit se nezměnil.", flush=True)
        return 0
    except KeyboardInterrupt:
        print("Přerušeno, nic se neuložilo.", flush=True)
        return 130
    except Exception as exc:
        print(f"[ZVOLENÁ PERIODA] Nelze: {exc}", file=sys.stderr, flush=True)
        return 2


if __name__ == "__main__":
    sys.exit(main())
