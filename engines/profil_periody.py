#!/usr/bin/env python3
"""Rozšířený kontrolní běh periody (volitelný, spouští se ručně; hotový fit ani třídu nemění).

Hlavní fit začíná z vrcholů periodogramu a hledá jen periody do poloviny délky pozorování. Tady se χ² spočítá
nezávisle na těchto startech pro hustou řadu period, i delších:

  1. Stejná data, váhy (kovariance segmentů) a pomocné parametry (posun a trend každé série kadence:mód) jako uložený fit.
     Pomocné parametry se odečtou přesně projekcí, takže profil je skutečné minimum χ² přes ně.
  2. Pro každou periodu P na mřížce ve frekvenci (krok 1/(12 T)) se projde výstřednost a fáze průchodu periastrem;
     velikost a orientace dráhy jsou v modelu lineární a řeší se přesně.
  3. Z lokálních minim profilu, z uložené periody, P/2, 2P a obou ročních aliasů se minimum dohledá nelineárně
     (P, x, e, ω, T0 volné, stejný model i průměrování přes segment jako v hlavním fitu).
  4. Vypíšou se konkurenční minima: Δχ² proti uloženému fitu, počet pokrytých oběhů, mezera ve fázi, dosažené meze.

Nižší χ² u periody mimo původní rozsah NENÍ důkaz delší orbity: pod dva oběhy ji nejde odlišit od pomalé změny
a trendů. Znamená jen, že perioda není z těchto dat jednoznačná. Výsledek proto nic automaticky nepovyšuje.
"""
from __future__ import annotations

import argparse
from concurrent.futures import ProcessPoolExecutor, as_completed
from datetime import datetime
from functools import lru_cache
import json
import math
import os
from pathlib import Path
import signal
import sys
import time

import numpy as np
from scipy.optimize import least_squares

sys.path.insert(0, str(Path(__file__).resolve().parent))
import knihovna                         # noqa: E402
import klasifikace_dvojhvezd as K       # noqa: E402

YEAR = 365.25
CODE_VERSION = "profil-periody-1"
ECC = (0.0, 0.2, 0.4, 0.6, 0.75, 0.87)
PHASES = 24
OVERSAMPLE = 12
MAX_REFINED = 25


class Projected:
    """Data po odečtení pomocných parametrů: χ²(orbita) = |R (τ − orbita)|², R = (1 − QQᵀ) W."""

    def __init__(self, F, data, drift):
        self.F, self.data = F, data
        W = data.W.toarray() if hasattr(data.W, "toarray") else np.asarray(data.W)
        N = W @ data.nuisance_design(drift)
        q, r = np.linalg.qr(N / np.linalg.norm(N, axis=0))
        if np.min(np.abs(np.diag(r))) < 1e-9:
            raise ValueError("Posuny a trendy sérií nejde z dat určit.")
        self.R = W - q @ (q.T @ W)
        self.y = self.R @ data.tau
        self.null = float(self.y @ self.y)
        self.k_nuisance = N.shape[1]
        # Pro hrubou mřížku stačí méně uzlů přes segment; dohledání minim má přesnost hlavního fitu.
        nodes, self.weights = np.polynomial.legendre.leggauss(6)
        half = .5 * (data.window_samples[:, -1:] - data.window_samples[:, :1]) / F.QUAD_NODES[-1]
        self.coarse = .5 * (data.window_samples[:, -1:] + data.window_samples[:, :1]) + half * nodes
        self.sum = np.zeros((self.R.shape[0], len(data.window_samples)))       # R zúžené na jedinečná okna
        np.add.at(self.sum.T, data.window_of_row, self.R.T)

    def grid(self, period, emax):
        """Nejlepší (χ², e, fáze) kruhové až výstředné dráhy s pevnou periodou."""
        F = self.F
        phases = np.arange(PHASES) / PHASES
        best = (math.inf, 0.0, 0.0)
        for ecc in ECC:
            if ecc > emax:
                continue
            cols = []
            for phase in (phases if ecc else phases[:1]):
                E, _, _ = F.orbital_geometry(self.coarse, period, ecc, phase * period)
                cols += [.5 * (np.cos(E) - ecc) @ self.weights, .5 * math.sqrt(1 - ecc * ecc) * np.sin(E) @ self.weights]
            A = self.sum @ np.column_stack(cols)
            c, s = A[:, 0::2], A[:, 1::2]
            cc, ss, cs = np.sum(c * c, axis=0), np.sum(s * s, axis=0), np.sum(c * s, axis=0)
            cy, sy = c.T @ self.y, s.T @ self.y
            det = cc * ss - cs * cs
            with np.errstate(divide="ignore", invalid="ignore"):
                gain = np.where(det > 1e-10 * cc * ss, (ss * cy ** 2 - 2 * cs * cy * sy + cc * sy ** 2) / det, 0.0)
            i = int(np.argmax(gain))
            chi2 = self.null - float(gain[i])
            if chi2 < best[0]:
                best = (chi2, ecc, float(phases[i]) if ecc else 0.0)
        return best

    def start(self, period, ecc, phase):
        """x a ω pro start: lineární řešení při pevných P, e, T0 (T0 je vůči t_ref)."""
        F, d = self.F, self.data
        E, _, _ = F.orbital_geometry(d.window_samples, period, ecc, phase * period)
        c = .5 * np.sum((np.cos(E) - ecc) * F.QUAD_WEIGHTS, axis=1)[d.window_of_row]
        s = .5 * np.sum(math.sqrt(1 - ecc * ecc) * np.sin(E) * F.QUAD_WEIGHTS, axis=1)[d.window_of_row]
        a, b = np.linalg.lstsq(self.R @ np.column_stack([c, s]), self.y, rcond=None)[0]
        return np.array([period, max(math.hypot(a, b), 1e-6), ecc, math.atan2(-a, -b), phase * period])

    def refine(self, theta, pmin, pmax, emax, max_nfev=150):
        F, d = self.F, self.data
        theta = theta.copy()
        theta[0] = np.clip(theta[0], pmin * (1 + 1e-9), pmax * (1 - 1e-9))
        theta[2] = np.clip(theta[2], 1e-6, emax * (1 - 1e-6))
        fit = least_squares(lambda q: self.R @ F.orbit_average(d, q) - self.y, theta,
                            jac=lambda q: self.R @ F.orbit_average(d, q, jac=True),
                            bounds=([pmin, 1e-9, 0, -np.inf, -np.inf], [pmax, np.inf, emax, np.inf, np.inf]),
                            x_scale=[theta[0] * .1, max(theta[1], 1.0), .3, 1.0, theta[0]], ftol=1e-10, xtol=1e-10, gtol=1e-10, max_nfev=max_nfev)
        if not np.all(np.isfinite(fit.x)):
            raise ValueError("nekonečné parametry")
        return fit.x, float(np.sum(fit.fun ** 2)), fit.jac


    def exact_chi2(self, q, nodes=512):
        """χ² s jemným průměrováním přes segment: ostrý hrot u velké výstřednosti běžné uzly nemusí zachytit."""
        F, d = self.F, self.data
        x, w = np.polynomial.legendre.leggauss(nodes)
        half = .5 * (d.window_samples[:, -1:] - d.window_samples[:, :1]) / F.QUAD_NODES[-1]
        samples = .5 * (d.window_samples[:, -1:] + d.window_samples[:, :1]) + half * x
        orbit = .5 * np.sum(F.ltte_model(samples, *q, 0.) * w, axis=1)[d.window_of_row]
        return float(np.sum((self.R @ orbit - self.y) ** 2))


def yearly_aliases(P):
    out = [1 / (1 / P + 1 / YEAR)]
    if abs(1 / P - 1 / YEAR) > 1e-9:
        out.append(1 / abs(1 / P - 1 / YEAR))
    return out


def relation(P, ref):
    for label, value in (("uložená perioda", ref), ("P/2", ref / 2), ("2P", 2 * ref), *(("roční alias", a) for a in yearly_aliases(ref))):
        if abs(P - value) <= 0.03 * value:
            return label
    return ""


def analyse(F, data, args, payload, min_cycles=1.0, period_max=None, log=lambda text: None):
    """Profil a konkurenční minima pro načtená data; stored = uložený fit (jeho parametry se jen vyhodnotí a dohledají)."""
    params = payload["parameters"]
    stored = np.array([params[k]["value"] for k in ("P_orb_days", "a1_sini_c_s", "e", "omega_rad", "T0_days")], dtype=float)
    stored[4] -= data.t_ref
    P0, emax = float(stored[0]), float(args.e_max)
    pmin, pmax = F.period_bounds(data, args)
    top = float(period_max) if period_max else data.span / float(min_cycles)
    top = max(top, pmax)
    if not (math.isfinite(top) and pmin < top <= 3 * data.span):
        raise ValueError(f"Neplatná horní mez periody {top:g} d (nejvýš {3 * data.span:.0f} d).")
    proj = Projected(F, data, not args.no_drift)
    n = max(200, int(math.ceil((1 / pmin - 1 / top) * data.span * OVERSAMPLE)) + 1)
    if n > 60000:
        raise ValueError("Příliš mnoho zkoušených period; zuž rozsah.")
    periods = 1 / np.linspace(1 / top, 1 / pmin, n)
    log(f"  {n} period od {pmin:.0f} do {top:.0f} d (hlavní fit hledal do {pmax:.0f} d)")
    scan = [proj.grid(P, emax) for P in periods]
    chi = np.array([s[0] for s in scan])
    chi_stored = float(np.sum((proj.R @ F.orbit_average(data, stored) - proj.y) ** 2))
    left, right = np.r_[np.inf, chi[:-1]], np.r_[chi[1:], np.inf]
    minima = np.flatnonzero((chi <= left) & (chi <= right))
    minima = minima[np.argsort(chi[minima])][:MAX_REFINED]
    starts = [proj.start(periods[i], scan[i][1], scan[i][2]) for i in minima] + [stored]
    for P in (P0 / 2, 2 * P0, *yearly_aliases(P0)):
        if pmin <= P <= top:
            _, ecc, phase = proj.grid(P, emax)
            starts.append(proj.start(P, ecc, phase))
    found = []
    for theta in starts:
        try:
            q, value, jac = proj.refine(theta, pmin, top, emax)
        except (ValueError, np.linalg.LinAlgError, FloatingPointError):
            continue
        found.append((value, q, jac))
    if not found:
        raise ValueError("Žádné minimum se nepodařilo dohledat.")
    found.sort(key=lambda v: v[0])
    unique = []
    for value, q, jac in found:                     # stejné minimum = rozdíl frekvencí pod polovinu rozlišení
        if all(abs(1 / q[0] - 1 / u[1][0]) > .5 / data.span for u in unique):
            unique.append((value, q, jac))
    N, dof = len(data.time), len(data.time) - 5 - proj.k_nuisance
    rows = []
    for value, q, jac in unique:
        norms = np.linalg.norm(jac, axis=0); norms[norms == 0] = 1
        _, sv, vt = np.linalg.svd(jac / norms, full_matrices=False)
        cov = (vt.T / sv ** 2) @ vt / np.outer(norms, norms) if sv[-1] > sv[0] * 1e-9 else np.full((5, 5), np.nan)
        phase = np.sort(np.unique(((data.time - data.t_ref - q[4]) / q[0]) % 1))
        cycles = data.span / q[0]
        flags = []
        fine = proj.exact_chi2(q)
        if abs(fine - value) > 1.0:
            flags.append("nepřesný hrot dráhy")       # χ² níže je z jemného průměrování
        value = fine
        if q[0] < pmin * 1.002 or q[0] > top * .998:
            flags.append("na mezi periody")
        if q[2] > .97 * emax:
            flags.append("na mezi výstřednosti")
        if cycles < 2:
            flags.append("méně než 2 oběhy")
        if q[0] > pmax:
            flags.append("mimo původní rozsah")
        rows.append(dict(P=float(q[0]), sigma_P=K.num(math.sqrt(cov[0, 0]) if cov[0, 0] > 0 else None), x=float(q[1]),
                         sigma_x=K.num(math.sqrt(cov[1, 1]) if cov[1, 1] > 0 else None), e=float(q[2]), omega=float(q[3] % (2 * math.pi)),
                         T0=float(q[4] + data.t_ref), chi2=value, delta_chi2=value - chi_stored, cycles=float(cycles),
                         phase_gap=float(np.max(np.diff(np.r_[phase, phase[0] + 1]))), in_range=bool(q[0] <= pmax * (1 + 1e-9)),
                         relation=relation(float(q[0]), P0), flags=flags))
    red = chi_stored / dof if dof > 0 else None
    rows.sort(key=lambda r: r["chi2"])
    out = dict(version=CODE_VERSION, created=datetime.now().astimezone().isoformat(timespec="seconds"), fit_key=payload.get("key"),
               P_fit=P0, chi2_fit=chi_stored, chi2_fit_saved=payload.get("chi2"), reduced_chi2=red, N=N, span_d=data.span,
               range_fit=[pmin, pmax], range_scan=[pmin, top], minima=[r for r in rows if r["delta_chi2"] < max(100.0, 25.0 * (red or 1))][:12],
               covariance=data.covariance_kind)
    out.update(judge(out))
    profile = dict(P=periods, delta_chi2=chi - chi_stored)
    return out, profile


def judge(out, limit=9.0):
    """Slovní závěr. Rozlišuje selhání hledání, nejednoznačnou periodu a delší řešení, které data neumí ověřit."""
    P0, red = out["P_fit"], max(1.0, out.get("reduced_chi2") or 1.0)
    other = [m for m in out["minima"] if m["relation"] != "uložená perioda"]
    edge = lambda m: "na mezi výstřednosti" in (m.get("flags") or [])
    better = [m for m in out["minima"] if m["in_range"] and m["delta_chi2"] < -1.0 and not edge(m)]
    spikes = [m for m in other if m["in_range"] and m["delta_chi2"] < limit and edge(m)]
    longer = [m for m in other if not m["in_range"] and m["delta_chi2"] < limit]
    rivals = [m for m in other if m["in_range"] and -1.0 <= m["delta_chi2"] < limit and not edge(m)]
    weak = [m for m in other if limit <= m["delta_chi2"] < limit * red]
    texts = []
    if better:
        m = better[0]
        texts.append(f"V původním rozsahu existuje lepší řešení: P = {m['P']:.2f} d, Δχ² = {m['delta_chi2']:.1f}. Uložený fit nenašel nejlepší minimum.")
    if longer:
        m = longer[0]
        texts.append(f"Delší perioda {m['P']:.0f} d popisuje data {'lépe' if m['delta_chi2'] < 0 else 'stejně dobře'} (Δχ² = {m['delta_chi2']:.1f}), "
                     f"ale pokrývá jen {m['cycles']:.1f} oběhu. Není to potvrzená orbita; perioda z těchto dat není jednoznačná.")
    if rivals:
        texts.append("Srovnatelně dobré periody v původním rozsahu: " + ", ".join(f"{m['P']:.2f} d (Δχ² = {m['delta_chi2']:.1f})" for m in rivals[:4]) + ".")
    if spikes:
        texts.append("Periody s výstředností na horní mezi sedí stejně dobře nebo lépe: " + ", ".join(f"{m['P']:.2f} d (Δχ² = {m['delta_chi2']:.1f})" for m in spikes[:4])
                     + ". Takové řešení vysvětluje jen pár bodů úzkým hrotem a není věrohodné, ale ukazuje, že data periodu neurčují pevně.")
    if weak:
        texts.append("Při velkém rozptylu reziduí (χ²_red = " + f"{red:.1f}) nejde s jistotou vyloučit ani: "
                     + ", ".join(f"{m['P']:.2f} d (Δχ² = {m['delta_chi2']:.1f})" for m in weak[:4]) + ".")
    pmin, pmax = out["range_fit"]
    if P0 > pmax * .995 or P0 < pmin * 1.005:
        texts.append("Uložená perioda leží na mezi hledání; skutečné minimum může být za ní.")
    state = ("lepší minimum" if better else "nejednoznačná" if longer or rivals or spikes else "na mezi" if P0 > pmax * .995 or P0 < pmin * 1.005
             else "nejistá při velkém rozptylu" if weak else "jednoznačná")
    if state == "jednoznačná":
        texts.append("Uložená perioda je nejlepší minimum a žádná jiná zkoušená perioda se jí nevyrovná.")
    return dict(state=state, summary=texts)


def plot(out, profile, output, title):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib.ticker import FuncFormatter, LogLocator, NullFormatter
    import anglicky
    fig, ax = plt.subplots(figsize=(10, 4.4), constrained_layout=True)
    P, y = np.asarray(profile["P"]), np.asarray(profile["delta_chi2"])
    low = min(0.0, *(m["delta_chi2"] for m in out["minima"])) if out["minima"] else 0.0
    # symlog: hluboká minima i celý průběh
    ax.plot(P, y, color="#2a78d6", lw=1.0, zorder=2, label="profile (best orbit at each fixed period)")
    ax.axvspan(out["range_fit"][1], out["range_scan"][1], color="#eb6834", alpha=.09, lw=0, label="beyond the range of the main fit (< 2 cycles)")
    ax.axhline(0, color="0.55", lw=.8, ls=":")
    ax.axvline(out["P_fit"], color="k", lw=1.1, ls="--", label=f"saved fit, P = {out['P_fit']:.2f} d", zorder=1)
    marks = out["minima"][:6]
    ax.plot([m["P"] for m in marks], [m["delta_chi2"] for m in marks], "o", ms=5, mfc="w", mec="#c0392b", mew=1.4, zorder=4, label="refined minima")
    ax.set(xscale="log", yscale="symlog", xlabel="orbital period [d]", ylabel="Δχ² relative to the saved fit", title=title)
    ax.set_yscale("symlog", linthresh=30)
    ax.set_ylim(low * 1.6 - 12, max(float(np.max(y)) * 1.6, 60))
    ax.xaxis.set_major_locator(LogLocator(subs=(1, 2, 5))); ax.xaxis.set_major_formatter(FuncFormatter(lambda v, _: f"{v:g}")); ax.xaxis.set_minor_formatter(NullFormatter())
    ax.set_xlim(P.min(), P.max())
    ax.spines[["top", "right"]].set_visible(False); ax.grid(alpha=.18)
    fig.legend(loc="outside lower center", ncol=2, fontsize=8, frameon=False)
    tmp = Path(output).with_name(Path(output).stem + ".tmp.png")
    fig.savefig(tmp, dpi=130, metadata=anglicky.png_metadata()); plt.close(fig)
    tmp.replace(output)


def result_dir(project):
    return K.classification_dir(project) / "profil_periody"


def run_star(project, tic, min_cycles=1.0, period_max=None, star_rows=None, rules=None):
    project = Path(project)
    tic = knihovna.tic_name(tic)
    rows = star_rows if star_rows is not None else knihovna.star_status(project)
    data = K.classify_project(project, [r for r in rows if r["tic"] == tic], rules or K.load_rules(project))
    row = data["rows"][0] if data["rows"] else None
    if not row or not row.get("fit"):
        raise ValueError(f"{tic}: hvězda nemá aktuální orbitální fit")
    F, payload, args, timing, _ = knihovna.load_fit_data(row["fit"]["folder"], knihovna.stars_dir(project) / tic)
    out, profile = analyse(F, timing, args, payload, min_cycles, period_max, log=lambda text: print(f"  {tic}: {text.strip()}", flush=True))
    out.update(tic=tic, fit=row["fit"]["id"])
    folder = result_dir(project)
    folder.mkdir(parents=True, exist_ok=True)
    plot(out, profile, folder / f"{tic}.png", f"{tic} / {payload.get('cadence', '')}: period check")
    knihovna.write_csv(folder / f"{tic}.csv", [dict(P_d=f"{P:.6g}", delta_chi2=f"{c:.6g}") for P, c in zip(profile["P"], profile["delta_chi2"])])
    with knihovna.atomic_output(folder / f"{tic}.json") as stream:
        json.dump(out, stream, ensure_ascii=False, indent=1, default=float, allow_nan=False)
    return out


def current(project, tic, fit_key):
    """Uložený výsledek pro zobrazení; výsledek jiného fitu je zastaralý."""
    saved = K._json(result_dir(project) / f"{tic}.json")
    if not isinstance(saved, dict) or not saved.get("minima"):
        return None
    if saved.get("fit_key") != fit_key:
        return dict(state="zastaralé (jiný fit)", summary=["Kontrola periody byla spočtena pro jiný fit. Spusť ji znovu."], minima=[])
    return saved


# Stručný závěr pro seznam hvězd: kód → (česky, anglicky do exportu). Počítá se z uloženého výsledku, nic nového se nefituje.
VERDICTS = {
    "ok": ("jednoznačná", "unique"),
    "tune": ("platí, jde doladit", "unique (same period, slightly better minimum)"),
    "better": ("jiná sedí lépe", "another period fits better"),
    "longer": ("delší sedí lépe", "a longer period (< 2 cycles) fits better"),
    "ambiguous": ("nejednoznačná", "ambiguous"),
    "uncertain": ("nejistá (rozptyl)", "uncertain because of the large scatter"),
    "bound": ("na mezi", "at the search bound"),
    "stale": ("zastaralé", "outdated (another fit)"),
    "none": ("nespočteno", "not computed"),
}


def digest(saved, limit=9.0):
    """Závěr kontroly jedním slovem a konkurenční perioda, která o něm rozhodla.

    Konkurenti se srovnávají s nejlepším minimem u STEJNÉ periody, ne jen s uloženým fitem: když jde uložená perioda sama
    doladit, není to jiná perioda. „Sedí lépe“ znamená Δχ² pod −limit·max(1, χ²_red); mezi tím a +limit data nerozhodnou."""
    def out(code, m=None, delta=None):
        return dict(code=code, label=VERDICTS[code][0], P=m and m["P"], delta_chi2=m and delta, cycles=m and m.get("cycles"))
    if not saved:
        return out("none")
    if not saved.get("minima"):
        return out("stale")
    red, P0 = max(1.0, saved.get("reduced_chi2") or 1.0), saved["P_fit"]
    same = min([0.0, *(m["delta_chi2"] for m in saved["minima"] if m["relation"] == "uložená perioda")])
    other = sorted(((m["delta_chi2"] - same, m) for m in saved["minima"] if m["relation"] != "uložená perioda"), key=lambda x: x[0])
    spike = lambda m: "na mezi výstřednosti" in (m.get("flags") or [])
    # úzký hrot (e na mezi) v původním rozsahu periodu zpochybní, ale sám se nenabízí jako lepší řešení
    clear = [(d, m) for d, m in other if d < -limit * red and not (m["in_range"] and spike(m))]
    if clear:
        d, m = clear[0]
        return out("better" if m["in_range"] else "longer", m, d)
    if other and other[0][0] < limit:
        return out("ambiguous", other[0][1], other[0][0])
    pmin, pmax = saved["range_fit"]
    if P0 > pmax * .995 or P0 < pmin * 1.005:
        return out("bound")
    if other and other[0][0] < limit * red:
        return out("uncertain", other[0][1], other[0][0])
    return out("tune" if same < -1.0 else "ok")


@lru_cache(maxsize=4096)
def _digest_file(path, stamp, fit_key):
    return digest(current(Path(path).parents[3], Path(path).stem, fit_key))


def digest_star(project, tic, fit_key):
    """Závěr pro seznam; soubor se znovu čte, jen když se změnil."""
    path = result_dir(project) / f"{tic}.json"
    try:
        stat = path.stat()
    except OSError:
        return digest(None)
    return dict(_digest_file(str(path), (stat.st_mtime_ns, stat.st_size), fit_key))


EXPORT_FIELDS = ["TIC", "class", "fit", "verdict", "P_fit_d", "cycles", "chi2_red", "competing_P_d", "delta_chi2", "delta_chi2_scaled", "competing_cycles"]


def export_rows(project, rows):
    """Tabulka pro export klasifikace (anglicky): jen hvězdy s platným výsledkem kontroly."""
    result = []
    for r in rows:
        fit = r.get("fit") or {}
        saved = current(project, r["tic"], fit.get("key")) if fit else None
        if not saved or not saved.get("minima"):
            continue
        d, red = digest(saved), saved.get("reduced_chi2") or 0
        result.append(dict(zip(EXPORT_FIELDS, (r["tic"], r["final"], fit.get("id", ""), VERDICTS[d["code"]][1], saved["P_fit"], saved["span_d"] / saved["P_fit"],
                                               saved.get("reduced_chi2"), d["P"], d["delta_chi2"], d["delta_chi2"] / max(1.0, red) if d["P"] else None, d["cycles"]))))
    return result


def _quiet_worker():
    signal.signal(signal.SIGINT, signal.SIG_IGN)      # zastavení řídí hlavní proces


def _one(job):
    """Jedna hvězda; chyba nesmí ukončit celou dávku."""
    project, tic, cycles, period_max, rows, rules = job
    try:
        out = run_star(project, tic, cycles, period_max, rows, rules)
        return tic, dict(state=out["state"], summary=out["summary"]), ""
    except Exception as exc:
        return tic, None, f"{type(exc).__name__}: {exc}"


def run_many(jobs, workers):
    """Výsledky v pořadí, jak dobíhají. Každá hvězda se ukládá hned, přerušení ztratí jen rozpočítané."""
    if workers <= 1 or len(jobs) <= 1:
        for job in jobs:
            yield _one(job)
        return
    import profil_periody as module                   # při spuštění jako skript musí funkci najít i pracovní procesy
    pool = ProcessPoolExecutor(max_workers=min(workers, len(jobs)), initializer=module._quiet_worker)
    try:
        for done in as_completed([pool.submit(module._one, job) for job in jobs]):
            yield done.result()
    except BaseException:
        for process in list((pool._processes or {}).values()):
            process.terminate()
        raise
    finally:
        pool.shutdown(cancel_futures=True)


def main(argv=None):
    p = argparse.ArgumentParser(description="Rozšířená kontrola periody uloženého orbitálního fitu (nic v něm nemění).")
    p.add_argument("--project", required=True)
    p.add_argument("--tic", nargs="+", required=True)
    p.add_argument("--min-cycles", type=float, default=1.0, help="Nejdelší zkoušená perioda = délka pozorování / tohle číslo (výchozí 1 oběh).")
    p.add_argument("--period-max", type=float, help="Horní mez periody ve dnech místo --min-cycles.")
    p.add_argument("--workers", type=int, default=max(1, min(4, (os.cpu_count() or 2) // 2)), help="Kolik hvězd počítat najednou.")
    a = p.parse_args(argv)
    if not (math.isfinite(a.min_cycles) and .4 <= a.min_cycles <= 2) or (a.period_max is not None and not a.period_max > 0):
        p.error("Počet oběhů musí být 0,4–2 a perioda kladná.")
    status, rules, errors = {r["tic"]: r for r in knihovna.star_status(a.project)}, K.load_rules(a.project), 0
    jobs = []
    for tic in a.tic:
        name = knihovna.tic_name(tic)
        jobs.append((a.project, name, a.min_cycles, a.period_max, [status[name]] if name in status else [], rules))
    start = time.monotonic()
    for i, (tic, out, error) in enumerate(run_many(jobs, a.workers), 1):
        left = (time.monotonic() - start) / i * (len(jobs) - i) / 60
        print(f"[{i}/{len(jobs)}] {tic}: " + (f"perioda {out['state']}" if out else "NELZE") + (f"   (zbývá asi {max(1, round(left))} min)" if i < len(jobs) else ""), flush=True)
        if out:
            for text in out["summary"]:
                print("  " + text, flush=True)
        else:
            errors += 1
            print(f"  NELZE: {tic}: {error}", file=sys.stderr, flush=True)
    print(f"[KONTROLA PERIODY] Hotovo: {len(a.tic) - errors} hvězd, {errors} nelze.", flush=True)
    return 1 if errors else 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        print("Přerušeno. Hotové hvězdy zůstaly uložené, příště se přeskočí.", flush=True)
        sys.exit(130)
