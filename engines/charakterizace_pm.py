#!/usr/bin/env python3
"""Charakterizace proměnnosti pulsací z hotové PM analýzy.

Čte hotové výstupy analýzy (pm.csv, reference.json, stitched křivku) a pro každou
hvězdu, kadenci a mód změří, jak se mění amplituda a fáze (časové zpoždění), jak
spolu souvisí a co zbývá ve spektru v okolí frekvence. Nic nefituje znovu.

Výstupy v ROOT/promennost/:
  charakteristiky_modu.csv     jeden řádek na mód (hvězda, kadence, mód)
  charakteristiky_skupin.csv   jeden řádek na hvězdu a kadenci (společné chování módů)
a graf ROOT/TIC_…/kadence/graphs/promennost.png (komplexní rovina A·e^{iφ} v čase).

Fyzikální vodítka (pracovní pravidla, ne kalibrované pravděpodobnosti):
  dvojhvězda   – stejné časové zpoždění všech módů v sekundách, amplituda stálá
                 (Murphy et al. 2014, MNRAS 441, 2515);
  zázněj       – nevyřešený blízký mód: amplituda kolísá a fáze se mění nejrychleji
                 v minimech amplitudy; ve spektru reziduí jednostranný pík;
  přístroj     – stejná relativní změna amplitudy všech módů (kontaminace, apertura);
  modulace     – periodická změna amplitudy/fáze jednoho módu (rotace, rezonance);
  trend        – pomalá monotónní změna amplitudy.
Amplitudová modulace je u δ Scuti běžná, viz Bowman et al. 2016, MNRAS 460, 1970.
"""
from __future__ import annotations

import argparse
import csv
from collections import defaultdict
import json
import math
import os
from pathlib import Path
import sys

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
import anglicky
from portable import pointer_info, read_folder

PLOT_DIR = {}   # pm.csv staršího projektu → složka v projektu, kam patří graf (do zdroje se nezapisuje)

HERE = Path(__file__).resolve().parent
TWO_PI = 2 * math.pi
YEAR = 365.25

# Pracovní prahy (popsané ve výstupu, lze upravit přepínači).
MIN_SEGMENTS = 8          # méně segmentů = „málo dat“
P_VARIABLE = 1e-3         # chi2 test proti konstantě
FAP_PERIODIC = 0.01       # false-alarm probability LS periodogramu série
COUPLING_RHO = -0.4       # Spearman: amplituda vs. rychlost změny fáze (zázněj = záporná)
COMMON_CORR = 0.7         # průměrná korelace mezi módy pro „společné“ chování
SIDE_SNR = 4.0            # S/N postranního píku ve spektru reziduí
FIELDS_MODE = [
    "tic", "cadence", "mode", "frequency_d_inv", "n_segments", "span_days",
    "amp_mean_ppm", "amp_modulation_index", "amp_chi2_red", "amp_variable", "amp_trend_pct_per_year",
    "amp_trend_sigma", "amp_period_d", "amp_period_fap",
    "delay_rms_s", "delay_chi2_red", "delay_variable", "delay_period_d", "delay_period_fap",
    "phase_rms_rad", "amp_to_phase_ratio", "coupling_rho", "coupling_p",
    "side_peak_offset_d_inv", "side_peak_period_d", "side_peak_amp_ppm", "side_peak_snr", "side_peak_symmetry",
    "labels", "notes"]
FIELDS_GROUP = [
    "tic", "cadence", "n_modes", "delay_corr_mean", "delay_rms_ratio", "amp_corr_mean",
    "common_delay", "common_amplitude", "labels"]


def number(value):
    try:
        x = float(value)
    except (TypeError, ValueError):
        return None
    return x if math.isfinite(x) else None


def fmt(x, digits=5):
    if x is None:
        return ""
    if isinstance(x, (bool, np.bool_)):
        return str(int(x))
    if isinstance(x, (int, np.integer)):
        return str(int(x))
    return f"{float(x):.{digits}g}"


def chi2_constant(y, s):
    """Vážený průměr, redukované chi2 a p-hodnota konstantního modelu."""
    from scipy.stats import chi2
    w = 1 / s**2
    mean = float(np.sum(w * y) / np.sum(w))
    value = float(np.sum(((y - mean) / s) ** 2))
    dof = max(len(y) - 1, 1)
    return mean, value / dof, float(chi2.sf(value, dof))


def linear_trend(t, y, s):
    a = np.vstack([np.ones_like(t), t - t.mean()]).T / s[:, None]
    coef, *_ = np.linalg.lstsq(a, y / s, rcond=None)
    cov = np.linalg.pinv(a.T @ a)
    return float(coef[1]), float(math.sqrt(max(cov[1, 1], 0)))


def series_period(t, y, s):
    """Nejvýraznější perioda v sérii (amplitudy nebo zpoždění) a její FAP."""
    if len(t) < 12:
        return None, None
    from astropy.timeseries import LombScargle
    span = float(np.ptp(t))
    step = float(np.median(np.diff(np.sort(t))))
    fmin, fmax = 1 / span, 1 / (2 * step)
    if not fmax > fmin:
        return None, None
    model = LombScargle(t, y, s)
    freq = np.linspace(fmin, fmax, 2000)
    power = model.power(freq)
    best = int(np.argmax(power))
    fap = float(model.false_alarm_probability(power[best], minimum_frequency=fmin, maximum_frequency=fmax))
    return float(1 / freq[best]), fap


def coupling(t, amp, tau):
    """Spearman: amplituda v páru sousedních segmentů vs. |změna zpoždění| mezi nimi.

    Při záznějí dvou blízkých módů se fáze mění nejrychleji v minimu amplitudy,
    proto vychází záporná korelace. U dvojhvězdy amplituda na fázi nezávisí.
    """
    from scipy.stats import spearmanr
    order = np.argsort(t)
    t, amp, tau = t[order], amp[order], tau[order]
    dt = np.diff(t)
    if len(dt) < 8:
        return None, None
    rate = np.abs(np.diff(tau)) / dt
    level = np.minimum(amp[:-1], amp[1:])
    if np.ptp(level) == 0 or np.ptp(rate) == 0:
        return None, None
    rho, p = spearmanr(level, rate)
    return float(rho), float(p)


def side_peak(curve, reference, k, amplitude_spectrum, evaluate):
    """Nejsilnější pík ve spektru reziduí v okolí módu k (mimo samotný mód)."""
    freqs = np.asarray(reference["frequencies"], dtype=float)
    span = float(np.ptp(curve.t))
    half = float(np.clip(20 / span, .05, 1.))
    f0 = freqs[k]
    residual = curve.y - evaluate(curve, freqs, reference["coefficients"], reference["epoch"])
    grid = np.linspace(max(f0 - half, 1e-6), f0 + half, 1800)
    amp = amplitude_spectrum(curve.t, residual, grid)
    offset = grid - f0
    mask = np.abs(offset) > 1 / span
    for j, other in enumerate(freqs):        # jiné nalezené módy v okně nejsou „zbytek“
        if j != k:
            mask &= np.abs(grid - other) > 1 / span
    if not mask.any():
        return {}
    best = int(np.flatnonzero(mask)[np.argmax(amp[mask])])
    noise = float(np.median(amp[mask])) or 1e-30
    mirror = int(np.argmin(np.abs(offset + offset[best])))
    near = np.abs(offset - offset[mirror]) < .5 / span
    partner = float(np.max(amp[near])) if near.any() else 0.
    return dict(side_peak_offset_d_inv=float(offset[best]), side_peak_period_d=float(1 / abs(offset[best])),
                side_peak_amp_ppm=float(amp[best] * 1e6), side_peak_snr=float(amp[best] / noise),
                side_peak_symmetry=float(min(partner / amp[best], 1.)) if amp[best] > 0 else None)


def mode_metrics(rows, f_ref):
    t = np.array([r["t"] for r in rows]); amp = np.array([r["amp"] for r in rows])
    sa = np.array([r["samp"] for r in rows]); tau = np.array([r["tau"] for r in rows])
    st = np.array([r["stau"] for r in rows])
    out = dict(n_segments=len(rows), span_days=float(np.ptp(t)) if len(t) else 0.)
    if len(rows) < MIN_SEGMENTS:
        return out
    mean_a, chi_a, p_a = chi2_constant(amp, sa)
    excess = max(float(np.average((amp - mean_a) ** 2, weights=1 / sa**2)) - float(np.mean(sa**2)), 0.)
    slope, sslope = linear_trend(t, amp, sa)
    per_a, fap_a = series_period(t, amp, sa)
    mean_t, chi_t, p_t = chi2_constant(tau, st)
    tau_c = tau - mean_t
    per_t, fap_t = series_period(t, tau_c, st)
    phase_rms = TWO_PI * f_ref / 86400 * math.sqrt(max(float(np.average(tau_c**2, weights=1 / st**2)) - float(np.mean(st**2)), 0.))
    rho, p_rho = coupling(t, amp, tau)
    rel = math.sqrt(excess) / mean_a if mean_a > 0 else None
    out.update(amp_mean_ppm=mean_a * 1e6, amp_modulation_index=rel, amp_chi2_red=chi_a, amp_variable=p_a < P_VARIABLE,
               amp_trend_pct_per_year=slope / mean_a * YEAR * 100 if mean_a > 0 else None,
               amp_trend_sigma=slope / sslope if sslope > 0 else None, amp_period_d=per_a, amp_period_fap=fap_a,
               delay_rms_s=float(np.sqrt(np.average(tau_c**2, weights=1 / st**2))), delay_chi2_red=chi_t,
               delay_variable=p_t < P_VARIABLE, delay_period_d=per_t, delay_period_fap=fap_t,
               phase_rms_rad=phase_rms, amp_to_phase_ratio=(rel / phase_rms) if rel is not None and phase_rms > 0 else None,
               coupling_rho=rho, coupling_p=p_rho)
    return out


def pairwise_correlation(series):
    """Průměrná Pearsonova korelace mezi módy na společných segmentech."""
    keys = list(series)
    values = []
    for i in range(len(keys)):
        for j in range(i + 1, len(keys)):
            a, b = series[keys[i]], series[keys[j]]
            common = sorted(set(a) & set(b))
            if len(common) < MIN_SEGMENTS:
                continue
            x = np.array([a[c] for c in common]); y = np.array([b[c] for c in common])
            if np.ptp(x) == 0 or np.ptp(y) == 0:
                continue
            values.append(float(np.corrcoef(x, y)[0, 1]))
    return float(np.mean(values)) if values else None


def label_mode(m, group):
    labels = []
    if m.get("n_segments", 0) < MIN_SEGMENTS:
        return ["málo dat"]
    amp_var, delay_var = bool(m.get("amp_variable")), bool(m.get("delay_variable"))
    if group["common_delay"] and delay_var:
        labels.append("společné zpoždění módů (dvojhvězda?)")
    if group["common_amplitude"] and amp_var:
        labels.append("společná změna amplitudy (přístroj/kontaminace?)")
    # Zázněj s nevyřešeným blízkým módem: jednostranný pík ve spektru reziduí ve vzdálenosti
    # Δf a amplituda (nebo fáze) kolísá s periodou 1/Δf. Silnější soused navíc dává
    # rychlé změny fáze v minimech amplitudy (coupling_rho < 0).
    offset = m.get("side_peak_offset_d_inv")
    one_sided = (m.get("side_peak_snr") or 0) > SIDE_SNR and (m.get("side_peak_symmetry") if m.get("side_peak_symmetry") is not None else 1) < .5
    symmetric = (m.get("side_peak_snr") or 0) > SIDE_SNR and (m.get("side_peak_symmetry") or 0) >= .5

    def matches(period):
        return bool(period and offset and abs(period * abs(offset) - 1) < .15)

    periodic_amp = amp_var and (m.get("amp_period_fap") or 1) < FAP_PERIODIC
    periodic_delay = delay_var and (m.get("delay_period_fap") or 1) < FAP_PERIODIC
    beating = amp_var and one_sided and (matches(m.get("amp_period_d")) or matches(m.get("delay_period_d")))
    beating = beating or (amp_var and m.get("coupling_rho") is not None and m["coupling_rho"] < COUPLING_RHO
                          and (m.get("coupling_p") or 1) < .01)
    if beating:
        where = f"blízký mód ve vzdálenosti {abs(offset):.4g} d⁻¹, perioda zázněje {1 / abs(offset):.3g} d" if offset else "blízký mód"
        labels.append(f"zázněj ({where})")
    elif periodic_amp:
        kind = "symetrické postranní píky" if symmetric else "bez jasného postranního píku"
        labels.append(f"periodická modulace amplitudy (P≈{m['amp_period_d']:.3g} d, {kind})")
    if periodic_delay and not group["common_delay"] and not beating:
        labels.append(f"periodická změna fáze jen tohoto módu (P≈{m['delay_period_d']:.3g} d)")
    if amp_var and abs(m.get("amp_trend_sigma") or 0) > 5 and not labels:
        labels.append(f"trend amplitudy ({m['amp_trend_pct_per_year']:+.2g} %/rok)")
    if amp_var and not labels:
        labels.append("nepravidelná změna amplitudy")
    if delay_var and not labels:
        labels.append("nepravidelná změna fáze")
    return labels or ["stabilní"]


def load_curve_tools():
    sys.path.insert(0, str(HERE))
    import tess_lombscargle_kompaktni as ls
    return ls


def plot_group(path, tic, cadence, modes_rows, labels, freqs):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    names = list(modes_rows)
    fig, axes = plt.subplots(1, len(names), figsize=(3.6 * len(names), 3.9), squeeze=False, constrained_layout=True)
    for ax, mode in zip(axes[0], names):
        rows = sorted(modes_rows[mode], key=lambda r: r["t"])
        if not rows:
            ax.set_axis_off(); continue
        amp = np.array([r["amp"] for r in rows]); tau = np.array([r["tau"] for r in rows]); t = np.array([r["t"] for r in rows])
        f = freqs.get(mode, 0.)
        phi = -TWO_PI * f * (tau - np.average(tau)) / 86400
        z = amp / np.mean(amp) * np.exp(1j * phi)
        ax.plot(z.real, z.imag, color="#c9d3d0", lw=.7, zorder=1)
        sc = ax.scatter(z.real, z.imag, c=t, cmap="viridis", s=14, zorder=2)
        ax.add_patch(plt.Circle((0, 0), 1, fill=False, ls=":", color="gray", lw=.8))
        ax.plot(0, 0, "+", color="gray")
        lim = max(1.25, float(np.max(np.abs(z))) * 1.1)
        ax.set(xlim=(-lim, lim), ylim=(-lim, lim), aspect="equal", xlabel="A/Ā · cos φ", ylabel="A/Ā · sin φ")
        ax.set_title(f"{mode}  f={f:.4f} d⁻¹\n" + "\n".join(anglicky.translate(x) for x in labels.get(mode, [])[:2]), fontsize=8)
        ax.grid(alpha=.2)
    fig.colorbar(sc, ax=axes[0].tolist(), shrink=.8, label="BTJD")
    fig.suptitle(f"{tic} / {cadence}: complex amplitude of the segments (arc = phase change, ray = amplitude change, loop = beating)",
                 fontsize=9)
    path.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(path, dpi=140, metadata=anglicky.png_metadata())
    plt.close(fig)


def groups(root):
    """Výsledky PM: ROOT/TIC_…/kadence/pm.csv, nebo (starší běhy s výsledky u dat)
    ROOT/TIC_…/tess_ls_results/kadence/pm.csv."""
    seen = set()
    for folder in sorted(root.glob("TIC_*/analyza/*")):    # knihovna: odkaz na analýzu staršího projektu
        if pointer_info(folder) is None:
            continue
        pm = read_folder(folder) / "pm.csv"
        ref = pm.with_name("reference.json")
        key = (folder.parent.parent.name, folder.name)
        if pm.is_file() and ref.is_file() and key not in seen:
            seen.add(key)
            PLOT_DIR[pm] = folder
            yield key[0], key[1], pm, ref
    for pattern in ("TIC_*/analyza/*/pm.csv", "TIC_*/*/pm.csv", "TIC_*/tess_ls_results/*/pm.csv"):
        for pm in sorted(root.glob(pattern)):
            ref = pm.with_name("reference.json")
            star = next(part for part in pm.relative_to(root).parts if part.startswith("TIC_"))
            key = (star, pm.parent.name)
            if ref.is_file() and key not in seen:
                seen.add(key)
                yield star, pm.parent.name, pm, ref


def read_modes(pm_path):
    by_mode = defaultdict(list)
    with pm_path.open(encoding="utf-8-sig", newline="") as stream:
        for r in csv.DictReader(stream):
            vals = [number(r.get(k)) for k in ("t_mid_btjd", "amplitude", "sigma_amplitude",
                                                 "time_delay_wrapped_s", "sigma_time_delay_conditional_s")]
            if None in vals or (r.get("flags") or "").strip() or vals[2] <= 0 or vals[4] <= 0:
                continue
            by_mode[r["mode"]].append(dict(t=vals[0], amp=vals[1], samp=vals[2], tau=vals[3], stau=vals[4],
                                           seg=r.get("segment")))
    return by_mode


def replot(root, tables, wanted=None):
    """Existující grafy proměnnosti znovu s anglickými popisky; popisy módů z hotové tabulky, nic se nepočítá."""
    saved = defaultdict(dict)
    try:
        with (Path(tables) / "charakteristiky_modu.csv").open(encoding="utf-8", newline="") as stream:
            for r in csv.DictReader(stream):
                saved[(r.get("tic", "").upper(), r.get("cadence"))][r.get("mode")] = r.get("labels") or ""
    except OSError:
        pass
    done = errors = 0
    for tic, cadence, pm_path, ref_path in groups(Path(root)):
        if wanted is not None and tic.upper() not in wanted:
            continue
        image = PLOT_DIR.get(pm_path, pm_path.parent) / "graphs" / "promennost.png"
        labels = saved.get((tic.upper(), cadence))
        if not image.is_file() or anglicky.is_english_plot(image) or not labels:
            continue
        try:
            reference = json.loads(ref_path.read_text(encoding="utf-8"))
            freqs = {f"F{i + 1}": float(f) for i, f in enumerate(reference.get("frequencies", []))}
            plot_group(image, tic, cadence, read_modes(pm_path), {m: text.split("; ") for m, text in labels.items()}, freqs)
            done += 1
        except (OSError, ValueError, KeyError) as exc:
            print(f"[PROMĚNNOST] {tic}/{cadence}: graf nejde překreslit: {exc}", flush=True)
            errors += 1
    print(f"[PROMĚNNOST] Překresleno grafů: {done}.", flush=True)
    return 1 if errors else 0


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--root", type=Path, required=True, help="Výsledky analýzy (složka s TIC_…/kadence/pm.csv)")
    p.add_argument("--data", type=Path, help="Stažená data (stitched křivky); výchozí z ROOT/run.json")
    p.add_argument("--no-spectrum", action="store_true", help="Bez spektra reziduí (rychlejší)")
    p.add_argument("--no-plots", action="store_true")
    p.add_argument("--out", type=Path, help="Kam uložit tabulky (výchozí ROOT/promennost)")
    p.add_argument("--tic-list", type=Path, help="Jen vybrané hvězdy; ostatní řádky v tabulkách zůstanou")
    a = p.parse_args(argv)
    root = a.root.expanduser().resolve()
    data = a.data
    if data is None:
        try:
            data = Path(json.loads((root / "run.json").read_text(encoding="utf-8"))["root"])
        except (OSError, ValueError, KeyError):
            data = None
    ls = None if a.no_spectrum else load_curve_tools()
    out = a.out.expanduser().resolve() if a.out else root / "promennost"
    out.mkdir(parents=True, exist_ok=True)
    mode_rows, group_rows = [], []
    found = list(groups(root))
    wanted = None
    if a.tic_list:
        wanted = {"TIC_" + str(int(x.strip().upper().removeprefix("TIC_").removeprefix("TIC ")))
                  for x in a.tic_list.read_text(encoding="utf-8-sig").splitlines() if x.strip()}
        found = [g for g in found if g[0].upper() in wanted]
        # Řádky ostatních hvězd z dřívějška zůstanou v tabulkách.
        for name, rows in (("charakteristiky_modu.csv", mode_rows), ("charakteristiky_skupin.csv", group_rows)):
            try:
                with (out / name).open(encoding="utf-8", newline="") as stream:
                    rows.extend(r for r in csv.DictReader(stream) if r.get("tic", "").upper() not in wanted)
            except OSError:
                pass
    if not found:
        raise SystemExit(f"V {root} nejsou výsledky PM analýzy (TIC_…/kadence/pm.csv).")
    for index, (tic, cadence, pm_path, ref_path) in enumerate(found, 1):
        print(f"[PROMĚNNOST] {index}/{len(found)} {tic}/{cadence}", flush=True)
        reference = json.loads(ref_path.read_text(encoding="utf-8"))
        freqs = {f"F{i + 1}": float(f) for i, f in enumerate(reference.get("frequencies", []))}
        by_mode = read_modes(pm_path)
        metrics = {m: mode_metrics(rows, freqs.get(m, float(rows[0].get("f", 0) or 0))) for m, rows in by_mode.items()}
        curve = None
        if pm_path.parent.parent.name == "analyza":           # knihovna: TIC_…/data/<kadence>
            data_dir = pm_path.parent.parent.parent.parent
            stitched_override = pm_path.parent.parent.parent / "data" / cadence / "stitched.txt"
        else:
            stitched_override = None
        if stitched_override is not None:
            pass
        elif ls is not None and data is None and pm_path.parent.parent.name == "tess_ls_results":
            data_dir = pm_path.parent.parent.parent.parent   # výsledky ležely přímo u stažených dat
        else:
            data_dir = data
        if ls is not None and data_dir is not None:
            stitched = stitched_override or Path(data_dir) / tic / cadence / "stitched.txt"
            try:
                cad_s = ls.cadence_from_name(cadence)
                curve = ls.read_curve(stitched, cad_s) if stitched.is_file() else None
            except Exception as exc:
                print(f"   spektrum reziduí vynecháno: {exc}", flush=True)
        if curve is not None:
            for mode in metrics:
                k = int(mode.lstrip("F")) - 1 if mode.lstrip("F").isdigit() else -1
                if 0 <= k < len(freqs):
                    try:
                        metrics[mode].update(side_peak(curve, reference, k, ls.amplitude_spectrum, ls.evaluate))
                    except Exception as exc:
                        metrics[mode]["notes"] = f"spektrum: {exc}"
        delays = {m: {r["seg"]: r["tau"] for r in rows} for m, rows in by_mode.items() if len(rows) >= MIN_SEGMENTS}
        amps = {m: {r["seg"]: r["amp"] / np.mean([x["amp"] for x in rows]) for r in rows}
                for m, rows in by_mode.items() if len(rows) >= MIN_SEGMENTS}
        rms = [metrics[m]["delay_rms_s"] for m in delays if metrics[m].get("delay_rms_s")]
        group = dict(tic=tic, cadence=cadence, n_modes=len(by_mode), delay_corr_mean=pairwise_correlation(delays),
                     delay_rms_ratio=(max(rms) / min(rms)) if len(rms) >= 2 and min(rms) > 0 else None,
                     amp_corr_mean=pairwise_correlation(amps))
        variable_delays = sum(1 for m in delays if metrics[m].get("delay_variable"))
        variable_amps = sum(1 for m in amps if metrics[m].get("amp_variable"))
        group["common_delay"] = bool(variable_delays >= 2 and (group["delay_corr_mean"] or 0) > COMMON_CORR
                                     and (group["delay_rms_ratio"] or 99) < 2.)
        group["common_amplitude"] = bool(variable_amps >= 2 and (group["amp_corr_mean"] or 0) > COMMON_CORR)
        labels = {m: label_mode(metrics[m], group) for m in metrics}
        group["labels"] = "; ".join(sorted({l for ls_ in labels.values() for l in ls_}))
        group["labels"] = anglicky.translate(group["labels"])
        group_rows.append(group)
        for mode in sorted(metrics, key=lambda x: int(x.lstrip("F")) if x.lstrip("F").isdigit() else 999):
            row = dict(tic=tic, cadence=cadence, mode=mode, frequency_d_inv=freqs.get(mode), **metrics[mode])
            row["labels"] = anglicky.translate("; ".join(labels[mode]))
            mode_rows.append(row)
        if not a.no_plots and by_mode:
            try:
                plot_group(PLOT_DIR.get(pm_path, pm_path.parent) / "graphs" / "promennost.png",
                           tic, cadence, by_mode, labels, freqs)
            except Exception as exc:
                print(f"   graf vynechán: {exc}", flush=True)
    for name, fields, rows in (("charakteristiky_modu.csv", FIELDS_MODE, mode_rows),
                               ("charakteristiky_skupin.csv", FIELDS_GROUP, group_rows)):
        tmp = out / (name + ".tmp")
        with tmp.open("w", encoding="utf-8", newline="") as stream:
            writer = csv.DictWriter(stream, fieldnames=fields, extrasaction="ignore")
            writer.writeheader()
            for row in rows:
                writer.writerow({k: (row.get(k) if isinstance(row.get(k), str) else fmt(row.get(k))) for k in fields})
        os.replace(tmp, out / name)
    counts = defaultdict(int)
    for row in mode_rows:
        for label in anglicky.cesky(row["labels"]).split("; "):
            counts[label.split(" (")[0]] += 1
    print(f"[PROMĚNNOST] Hotovo: {len(mode_rows)} módů v {len(group_rows)} skupinách -> {out}", flush=True)
    for label, n in sorted(counts.items(), key=lambda x: -x[1]):
        print(f"   {label}: {n}", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
