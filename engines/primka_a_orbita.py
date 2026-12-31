#!/usr/bin/env python3
"""Naměřená zpoždění tak, jak jsou, a přes ně model uloženého fitu: přímka každé série + společná orbita.

Ostatní grafy orbity přímku od bodů odečítají, takže se s orbitou posouvají i body. Tady zůstávají naměřené hodnoty:
  1. TIC_….png          – uložený fit, každá pulsace zvlášť: body, samotná přímka (čárkovaně), přímka + orbita (plně);
  2. TIC_…_periody.png  – když kontrola periody našla konkurenční periody: tatáž data ve stejném měřítku pro každou z nich.
     Ukazuje, jak velkou část dlouhé orbity vyrovná přímka, a proč se s periodou mění i velikost orbity.
Orbity se nehledají znovu; dopočítají se jen přímky (přesně, lineárně) k uložené nebo už nalezené orbitě. Fit se nemění.
"""
from __future__ import annotations

import argparse
from datetime import datetime
import json
from pathlib import Path
import sys

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
import knihovna                         # noqa: E402
import klasifikace_dvojhvezd as K       # noqa: E402
import profil_periody as R              # noqa: E402

VERSION = "primka-1"
COLORS = ("#2a78d6", "#eb6834", "#1baf7a", "#eda100")
INK, LINE = "#1f2a27", "#4a3aa7"
MAX_PERIODS = 4


def result_dir(project):
    return K.classification_dir(project) / "primka_a_orbita"


def solution(F, data, drift, orbit):
    """Orbita (P, x, e, ω, T0 v BTJD) → posun a sklon přímky každé série, model v bodech a χ²."""
    values = .5 * np.sum(F.ltte_model(data.sample_times, *orbit, 0., t_ref=data.t_ref) * F.QUAD_WEIGHTS, axis=1)
    design = data.nuisance_design(drift)
    coef, chi2 = F.fit_linear(design, data.tau - values, data.W)
    n = len(data.modes)
    return dict(orbit=orbit, offset=coef[:n], slope=coef[n:2 * n] if drift else np.zeros(n), model=values + design @ coef, chi2=float(chi2))


def pulsations(data, groups):
    """Série stejné pulsace z různých kadencí k sobě (stejné skupiny jako v klasifikaci)."""
    known = {s: i for i, s in enumerate(data.modes)}
    out = [[known[r["series"]] for r in g["rows"] if r["series"] in known] for g in groups]
    out = [g for g in out if g]
    missing = [i for i in range(len(data.modes)) if not any(i in g for g in out)]
    return out + [[i] for i in missing]


def alternatives(saved):
    """Konkurenční periody z kontroly periody, které data nevylučují (stejné pravidlo jako závěr v seznamu)."""
    code = R.digest(saved)["code"]
    if code not in ("better", "longer", "ambiguous", "uncertain"):
        return []
    red = max(1.0, saved.get("reduced_chi2") or 1.0)
    same = min([0.0, *(m["delta_chi2"] for m in saved["minima"] if m["relation"] == "uložená perioda")])
    found = [m for m in saved["minima"] if m["relation"] != "uložená perioda" and m["delta_chi2"] - same < 9.0 * red]
    return sorted(found, key=lambda m: m["chi2"])[:MAX_PERIODS - 1]


def _panel(ax, F, data, st, sol, series, colors, cadence):
    """Jedna pulsace: naměřené body všech jejích kadencí, přímka a přímka + orbita."""
    names = lambda text: None if text in ax.get_legend_handles_labels()[1] else text
    low, high = [], []
    for s in series:
        own = data.mode_index == s
        t, y, err = data.time[own], data.tau[own], data.sigma[own]
        ax.errorbar(st.t(t), st.tau(y), yerr=st.tau(err), fmt="o", ms=3.8, mec="w", mew=.4, elinewidth=.7, alpha=.85, zorder=3,
                    color=colors[cadence[s]], label=f"Measured, {cadence[s]}" if cadence[s] else "Measured")
        pad = .02 * max(np.ptp(t), 1.)
        grid = np.linspace(t.min() - pad, t.max() + pad, 800)
        line = sol["offset"][s] + sol["slope"][s] * (grid - data.t_ref)
        full = line + F.ltte_model(grid, *sol["orbit"], 0., t_ref=data.t_ref)
        ax.plot(st.t(grid), st.tau(line), color=LINE, lw=1.6, ls="--", zorder=2, label=names("Line only"))
        ax.plot(st.t(grid), st.tau(full), color=INK, lw=1.8, zorder=4, label=names("Line + orbit"))
        low += [np.min(y - err), line.min(), full.min()]
        high += [np.max(y + err), line.max(), full.max()]
    return min(low), max(high)


def _finish(fig, axes, st, title, output, ylabel):
    import anglicky
    handles = {}
    for ax in axes:
        ax.grid(alpha=.18)
        ax.set_ylabel(ylabel)
        for h, name in zip(*ax.get_legend_handles_labels()):
            handles.setdefault(name, h)
    axes[-1].set_xlabel(st.label("time", "time"))
    st.ticks(axes[-1])
    order = sorted(handles, key=lambda n: (n.startswith("Measured"), n != "Line + orbit", n))
    fig.legend([handles[n] for n in order], order, loc="outside lower center", ncol=6, frameon=False, fontsize=st.size(9))
    if st.title:
        fig.suptitle(title, x=.01, ha="left", fontsize=st.size(12.5), fontweight="bold", color=INK)
    tmp = Path(output).with_name(Path(output).stem + ".tmp.png")
    fig.savefig(tmp, dpi=130, metadata=anglicky.png_metadata(st.note()))
    tmp.replace(output)


def draw(F, data, payload, args, groups, saved, folder, tic):
    """Nakreslí oba grafy a vrátí tabulku přímek uloženého fitu."""
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    import styl_grafu
    st = styl_grafu.current()
    params, drift = payload["parameters"], not getattr(args, "no_drift", False)
    stored = tuple(float(params[k]["value"]) for k in ("P_orb_days", "a1_sini_c_s", "e", "omega_rad", "T0_days"))
    main = solution(F, data, drift, stored)
    series = pulsations(data, groups)
    text = {i: (str(m).rpartition(":")[0] or str(payload.get("cadence") or "")) for i, m in enumerate(data.modes)}
    colors = {c: COLORS[i % len(COLORS)] for i, c in enumerate(dict.fromkeys(text.values()))}
    freq = {i: float(np.mean([r["frequency"] for r in data.rows if r["mode"] == m])) for i, m in enumerate(data.modes)}
    # číslo módu může být v každé kadenci jiné, proto jsou v nadpisu celá jména sérií
    mode_name = lambda g: f"{st.f(freq[g[0]]):.4f} {st.unit('frequency')}  ({', '.join(str(data.modes[i]) for i in g)})"
    size = lambda x: f"{st.tau(x):.3g} {st.unit('delay')}"
    ylabel = st.label("delay", "delay")
    rc = {"font.size": st.font, "axes.spines.top": False, "axes.spines.right": False, "axes.edgecolor": "#8a8a8a"}
    name = tic.replace("_", " ")
    second = folder / f"{tic}_periody.png"
    with plt.rc_context(rc):
        fig, axes = plt.subplots(len(series), 1, figsize=(11, 1.1 + 2.3 * len(series)), sharex=True, layout="constrained", squeeze=False)
        for ax, g in zip(axes[:, 0], series):
            lo, hi = _panel(ax, F, data, st, main, g, colors, text)
            pad = .07 * max(hi - lo, 1e-9)
            ax.set_ylim(st.tau(lo - pad), st.tau(hi + pad))
            ax.set_title(mode_name(g), loc="left", fontsize=st.size(10.5), color=INK)
        _finish(fig, list(axes[:, 0]), st, f"{name}: measured delays, P = {stored[0]:.5g} d, x = {size(stored[1])}", folder / f"{tic}.png", ylabel)
        plt.close(fig)

        rivals = alternatives(saved) if saved and saved.get("minima") else []
        if rivals:
            # nejpřesněji změřená pulsace; stejná osa pro všechny periody, aby bylo vidět, že data jsou stejná
            best = max(series, key=lambda g: float(np.sum(1 / data.sigma[np.isin(data.mode_index, g)] ** 2)))
            rows = [(stored, 0.0, True)] + [((m["P"], m["x"], m["e"], m["omega"], m["T0"]), m["delta_chi2"], False) for m in rivals]
            rows.sort(key=lambda r: r[0][0])
            fig, axes = plt.subplots(len(rows), 1, figsize=(11, 1.1 + 2.5 * len(rows)), sharex=True, sharey=True, layout="constrained", squeeze=False)
            ends = []
            for ax, (orbit, delta, is_saved) in zip(axes[:, 0], rows):
                ends.append(_panel(ax, F, data, st, main if is_saved else solution(F, data, drift, orbit), best, colors, text))
                note = "saved fit" if is_saved else f"Δχ² = {delta:+.1f}".replace("-", "−")
                ax.set_title(f"P = {orbit[0]:.4g} d,  orbit size x = {size(orbit[1])},  e = {orbit[2]:.2f}   ({note},  {data.span / orbit[0]:.1f} cycles)",
                             loc="left", fontsize=st.size(10.5), color=INK)
            lo, hi = min(e[0] for e in ends), max(e[1] for e in ends)
            pad = .05 * max(hi - lo, 1e-9)
            axes[0, 0].set_ylim(st.tau(lo - pad), st.tau(hi + pad))
            _finish(fig, list(axes[:, 0]), st, f"{name}: the same measured delays, different periods\n{mode_name(best)}", second, ylabel)
            plt.close(fig)
        else:
            second.unlink(missing_ok=True)
    # Sklon přímky = nepatrně jiná frekvence, než se kterou se počítalo: τ = −Δφ/f → δf = −sklon · f / 86400.
    table = [dict(series=str(data.modes[i]), frequency=freq[i], offset=float(main["offset"][i]), slope=float(main["slope"][i]),
                  delta_f=float(-main["slope"][i] * freq[i] / 86400), n=int(np.sum(data.mode_index == i))) for g in series for i in g]
    return dict(lines=table, periods=bool(rivals), chi2=main["chi2"], drift=drift)


def period_name(tic, P):
    return f"{tic}_P{float(P):.3f}"


def rival(project, tic, fit_key, P):
    """Orbita zvolené periody z hotové kontroly periody (parametry se nehledají znovu)."""
    saved = R.current(project, tic, fit_key) or {}
    found = min(saved.get("minima") or [], key=lambda m: abs(m["P"] - P), default=None)
    if found is None or abs(found["P"] - P) > 1e-3 * P:
        raise ValueError("Tahle perioda není v tabulce kontroly periody. Spusť kontrolu znovu, nebo ji nafituj.")
    return found


def draw_period(F, data, payload, args, found, output, tic):
    """Uložená orbita a zvolená perioda pod sebou: vlevo v čase, vpravo podle fáze. Od bodů jsou odečtené přímky dané orbity."""
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    import styl_grafu
    st = styl_grafu.current()
    params, drift = payload["parameters"], not getattr(args, "no_drift", False)
    stored = tuple(float(params[k]["value"]) for k in ("P_orb_days", "a1_sini_c_s", "e", "omega_rad", "T0_days"))
    rows = [(stored, "main fit")]
    if found["relation"] != "uložená perioda" or abs(found["P"] / stored[0] - 1) > 1e-6:
        rows.append(((found["P"], found["x"], found["e"], found["omega"], found["T0"]), f"Δχ² = {found['delta_chi2']:+.1f}".replace("-", "−")))
    text = [str(m).rpartition(":")[0] or str(payload.get("cadence") or "") for m in data.modes]
    colors = {c: COLORS[i % len(COLORS)] for i, c in enumerate(dict.fromkeys(text))}
    cadence = np.array(text)[data.mode_index]
    rc = {"font.size": st.font, "axes.spines.top": False, "axes.spines.right": False, "axes.edgecolor": "#8a8a8a"}
    with plt.rc_context(rc):
        fig, axes = plt.subplots(len(rows), 2, figsize=(12, 1.1 + 3.1 * len(rows)), sharey="row", sharex="col", width_ratios=[1.7, 1], layout="constrained", squeeze=False)
        t0, t1 = data.time.min(), data.time.max()
        for (a, b), (orbit, note) in zip(axes, rows):
            sol = solution(F, data, drift, orbit)
            y = data.tau - sol["offset"][data.mode_index] - sol["slope"][data.mode_index] * (data.time - data.t_ref)
            model = lambda t: F.ltte_model(t, *orbit, 0., t_ref=data.t_ref)
            phase = lambda t: ((t - orbit[4]) / orbit[0]) % 1
            for c, color in colors.items():
                own = cadence == c
                kw = dict(fmt="o", ms=3.6, mec="w", mew=.4, elinewidth=.7, alpha=.8, color=color, zorder=3)
                a.errorbar(st.t(data.time[own]), st.tau(y[own]), yerr=st.tau(data.sigma[own]), label=c or "Measured", **kw)
                b.errorbar(phase(data.time[own]), st.tau(y[own]), yerr=st.tau(data.sigma[own]), **kw)
            grid = np.linspace(t0 - .01 * (t1 - t0), t1 + .01 * (t1 - t0), 6000)
            a.plot(st.t(grid), st.tau(model(grid)), color=INK, lw=1.5, zorder=4, label="Orbit")
            turn = np.linspace(0, 1, 2000)
            b.plot(turn, st.tau(model(orbit[4] + turn * orbit[0])), color=INK, lw=1.7, zorder=4)
            a.set_title(f"P = {orbit[0]:.5g} d,  x = {st.tau(orbit[1]):.3g} {st.unit('delay')},  e = {orbit[2]:.2f}", loc="left", fontsize=st.size(10.5), color=INK)
            b.set_title(f"{note},  {data.span / orbit[0]:.1f} cycles", loc="left", fontsize=st.size(10), color=INK)
            a.set_ylabel(st.label("delay", "delay"))
            for ax in (a, b):
                ax.grid(alpha=.18)
                ax.axhline(0, color="0.7", lw=.7)
            b.set_xlim(0, 1)
        axes[-1, 0].set_xlabel(st.label("time", "time"))
        axes[-1, 1].set_xlabel("Orbital phase")
        st.ticks(axes[-1, 0])
        handles, names = axes[0, 0].get_legend_handles_labels()
        fig.legend(handles, names, loc="outside lower center", ncol=6, frameon=False, fontsize=st.size(9))
        if st.title:
            fig.suptitle(f"{tic.replace('_', ' ')}: main fit and the chosen period (lines subtracted)", x=.01, ha="left", fontsize=st.size(12.5), fontweight="bold", color=INK)
        import anglicky
        tmp = Path(output).with_name(Path(output).stem + ".tmp.png")
        fig.savefig(tmp, dpi=130, metadata=anglicky.png_metadata(st.note()))
        tmp.replace(output)
        plt.close(fig)


def stamp(project, tic, fit_key, style=None):
    """Podle čeho se pozná, že je graf aktuální: fit, kontrola periody, nastavení grafů a verze kreslení."""
    import styl_grafu
    saved = R.current(project, tic, fit_key) or {}
    return [VERSION, fit_key, saved.get("created", ""), (style or styl_grafu.current()).key()]


def current(project, tic, fit_key, style=None, P=None):
    """Hotový graf, pokud pořád platí. P = graf zvolené periody místo grafu s přímkami."""
    name = tic if P is None else period_name(tic, P)
    meta = K._json(result_dir(project) / f"{name}.json")
    if not isinstance(meta, dict) or meta.get("stamp") != stamp(project, tic, fit_key, style) or not (result_dir(project) / f"{name}.png").is_file():
        return None
    return meta


def run_star(project, tic, star_rows=None, rules=None):
    project, tic = Path(project), knihovna.tic_name(tic)
    rows = star_rows if star_rows is not None else knihovna.star_status(project)
    found = K.classify_project(project, [r for r in rows if r["tic"] == tic], rules or K.load_rules(project))["rows"]
    row = found[0] if found else None
    if not row or not row.get("fit"):
        raise ValueError(f"{tic}: hvězda nemá aktuální orbitální fit")
    return run_fit(project, tic, row["fit"], (row.get("evaluation") or {}).get("groups") or [])


def run_fit(project, tic, fit, groups, P=None):
    """Nakreslí graf daného fitu (fit = složka, klíč a id z klasifikace); s P graf zvolené periody."""
    project, key = Path(project), fit["key"]
    F, payload, args, data, _ = knihovna.load_fit_data(fit["folder"], knihovna.stars_dir(project) / tic)
    folder = result_dir(project)
    folder.mkdir(parents=True, exist_ok=True)
    mark = stamp(project, tic, key)
    if P is None:
        name, out = tic, draw(F, data, payload, args, groups, R.current(project, tic, key), folder, tic)
    else:
        name, found = period_name(tic, P), rival(project, tic, key, P)
        for old in folder.glob(f"{tic}_P*.json"):       # grafy period z dřívější kontroly už neplatí
            if (K._json(old) or {}).get("stamp") != mark:
                old.with_suffix(".png").unlink(missing_ok=True)
                old.unlink(missing_ok=True)
        draw_period(F, data, payload, args, found, folder / f"{name}.png", tic)
        out = dict(P=found["P"])
    out.update(tic=tic, fit=fit["id"], stamp=mark, created=datetime.now().astimezone().isoformat(timespec="seconds"))
    with knihovna.atomic_output(folder / f"{name}.json") as stream:
        json.dump(out, stream, ensure_ascii=False, indent=1, allow_nan=False)
    return out


def main(argv=None):
    p = argparse.ArgumentParser(description="Naměřená zpoždění, přímka každé série a orbita uloženého fitu (jen kreslí).")
    p.add_argument("--project", required=True)
    p.add_argument("--tic", nargs="+", required=True)
    p.add_argument("--fit-json", help="Už známý fit hvězdy z aplikace (složka, klíč, skupiny módů, případně perioda), aby se neprocházela celá knihovna.")
    a = p.parse_args(argv)
    import styl_grafu
    styl_grafu.use(a.project)
    if a.fit_json:
        job, tic = json.loads(a.fit_json), knihovna.tic_name(a.tic[0])
        try:
            run_fit(a.project, tic, job["fit"], job.get("groups") or [], job.get("P"))
            return 0
        except Exception as exc:
            print(f"[PŘÍMKA A ORBITA] {tic}: nelze – {exc}", file=sys.stderr, flush=True)
            return 1
    rows, rules, errors = knihovna.star_status(a.project), K.load_rules(a.project), 0
    for tic in a.tic:
        try:
            run_star(a.project, tic, rows, rules)
            print(f"[PŘÍMKA A ORBITA] {tic}: hotovo", flush=True)
        except Exception as exc:            # jedna hvězda nesmí ukončit celou dávku
            errors += 1
            print(f"[PŘÍMKA A ORBITA] {tic}: nelze – {exc}", file=sys.stderr, flush=True)
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
