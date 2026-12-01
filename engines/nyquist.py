"""Kontrola Nyquistovy frekvence a identifikace super-Nyquistových pulsací.

Fyzika: časy v BJD/BTJD jsou barycentricky opravené. Družice snímá rovnoměrně
ve svém čase, takže v barycentrickém čase je vzorkování mírně nepravidelné
(u Kepleru periodicky ±~200 s během 372,5denní oběžné dráhy). Díky tomu není
skutečná frekvence a její odrazy kolem Nyquistovy frekvence k·fs ± f symetrické:
skutečný pík zůstává ostrý a nejvyšší, aliasy se rozmazávají do multipletů
s nižším výkonem (Murphy, Shibahashi & Kurtz 2013, MNRAS 430, 2986).

Pro každou referenční frekvenci f (nalezenou pod Nyquistem) se proto spočte
vážený Lombův–Scargleův výkon na celé stitched křivce v okolí všech členů
rodiny aliasů do fmax a vybere se nejsilnější. Rozhodnutí je jednoznačné jen
při dostatečném kontrastu; jinak je výsledek „ambiguous“ a vyžaduje kontrolu
(typicky u krátkých záznamů TESS, kde se barycentrická oprava téměř nemění).

Proč na tom záleží pro PM: časové zpoždění aliasu je -tau*f/f_alias pro
odraz k·fs - f (opačné znaménko i jiná amplituda). Orbit fitovaný z takového
módu má špatnou a1 sin i / c a mód vypadá v kontrole módů jako „antiphase“.
"""
from __future__ import annotations

import math

import numpy as np

DAY = 86400.0
# Barycentrická modulace má periodu oběhu družice kolem Slunce (Kepler 372,5 d, TESS ~1 rok);
# alias se rozpadá na multiplet s touto roztečí. Prohledáváme ±4 složky.
MULTIPLET_HALF_WIDTH = 4.0 / 372.5


def nyquist_frequency(cadence_s):
    return DAY / (2.0 * float(cadence_s))


def alias_family(f, cadence_s, fmax):
    """Frekvence nerozlišitelné od f při nominálně rovnoměrném vzorkování."""
    fs = 2.0 * nyquist_frequency(cadence_s)
    family = [(float(f), "pozorovaná")]
    k = 1
    while k * fs - f <= fmax:
        for value, label in ((k * fs - f, f"{k}·fs − f"), (k * fs + f, f"{k}·fs + f")):
            if 0 < value <= fmax and abs(value - f) > 1e-6:
                family.append((float(value), label))
        k += 1
    return family


def sampling_cadence(t, nominal_s):
    """Skutečný krok vzorkování v sekundách z mediánu rozestupů.

    Uložená kadence je celočíselná (Kepler LC 1765 s místo ~1765,46 s); u 2·fNyq
    by taková odchylka posunula aliasy o víc než 1/T. Medián rozestupů přes celé
    roky barycentrické modulace dává krok s relativní přesností ~1e-6.
    """
    steps = np.diff(np.asarray(t, float)) * DAY
    nominal_s = float(nominal_s)
    steps = steps[(steps > .5 * nominal_s) & (steps < 1.5 * nominal_s)]
    if len(steps) < 10:
        return nominal_s
    measured = float(np.median(steps))
    return measured if abs(measured / nominal_s - 1) < .01 else nominal_s


def _local_peak(model, centre, span, extra=0.0):
    """Nejvyšší výkon v okně ±(0,5/T + extra) kolem centre (zachytí jemný posun)."""
    half = 0.5 / span + extra
    points = int(min(2001, max(41, 16 * half * span)))
    grid = centre + np.linspace(-1.0, 1.0, points) * half
    grid = grid[grid > 0]
    power = np.asarray(model.power(grid, method="cython"))
    best = int(np.argmax(power))
    return float(grid[best]), float(power[best])


def identify(t, y, dy, frequencies, cadence_s, fmax=100.0, contrast=0.9):
    """Rozhodne pro každou frekvenci, zda je skutečná, nebo alias.

    status:
      no_check       Nyquist je nad fmax; aliasy v hledaném pásmu nejsou.
      sub_nyquist    nejsilnější je pozorovaná frekvence (pod Nyquistem).
      super_nyquist  nejsilnější je člen rodiny nad Nyquistem → skutečná frekvence.
      ambiguous      dva nejsilnější členové mají výkon v poměru > contrast.
    near_nyquist: frekvence je blíž než 3/T k Nyquistu; odraz splývá s pozorovanou.
    """
    from astropy.timeseries import LombScargle

    t = np.asarray(t, float); y = np.asarray(y, float); dy = np.asarray(dy, float)
    span = float(np.ptp(t))
    stored = float(cadence_s)
    cadence_s = sampling_cadence(t, stored)
    fn = nyquist_frequency(cadence_s)
    report = dict(cadence_s=cadence_s, stored_cadence_s=stored, nyquist_d_inv=fn, fmax_d_inv=float(fmax),
                  span_days=span, contrast_threshold=float(contrast), modes=[],
                  method="weighted LS on full stitched curve; Murphy, Shibahashi & Kurtz 2013")
    model = None
    for index, f in enumerate(frequencies, 1):
        near = abs(fn - f) < 3.0 / span
        row = dict(mode=f"F{index}", observed_d_inv=float(f), near_nyquist=bool(near))
        family = alias_family(f, cadence_s, fmax)
        if len(family) == 1:
            row.update(status="no_check", best_d_inv=float(f), candidates=[])
            report["modes"].append(row)
            continue
        if model is None:
            model = LombScargle(t, y, dy, fit_mean=True, center_data=True)
        candidates = []
        for centre, label in family:
            # Okno pokryje: nejistotu kroku vzorkování (~5e-6 relativně, roste s řádem aliasu)
            # a postranní píky multipletu aliasu s roztečí 1/rok – reference mohla zachytit
            # postranní pík místo středu, takže ani pozorovaná frekvence nemusí být „střed“.
            peak, power = _local_peak(model, centre, span, extra=MULTIPLET_HALF_WIDTH + 5e-6 * (centre + f))
            candidates.append(dict(frequency_d_inv=peak, power=power, relation=label,
                                   above_nyquist=bool(peak > fn)))
        candidates.sort(key=lambda c: c["power"], reverse=True)
        best, second = candidates[0], candidates[1]
        ratio = second["power"] / best["power"] if best["power"] > 0 else 1.0
        for c in candidates:
            c["power_ratio"] = c["power"] / best["power"] if best["power"] > 0 else 0.0
        if ratio > contrast or near:
            status = "ambiguous"
        elif best["relation"] == "pozorovaná":
            status = "sub_nyquist"
        else:
            status = "super_nyquist"
        row.update(status=status, best_d_inv=best["frequency_d_inv"], best_relation=best["relation"],
                   second_to_best_power=float(ratio), candidates=candidates[:6])
        report["modes"].append(row)
    counts = {}
    for row in report["modes"]:
        counts[row["status"]] = counts.get(row["status"], 0) + 1
    report["summary"] = counts
    return report


def resolve_reference(curve, reference, cfg, *, apply, fit_model, fmax=100.0, contrast=0.9, log=None):
    """Zkontroluje referenční frekvence; při apply=True nahradí jasné aliasy skutečnými.

    Vrací (reference, report). Bez apply se reference nemění (jen se zapíše zpráva),
    takže dříve spočtené výsledky zůstávají platné.
    """
    report = identify(curve.t, curve.y, curve.sigma, reference["frequencies"], curve.meta["cadence_s"],
                      fmax=fmax, contrast=contrast)
    report["applied"] = False
    say = log or (lambda *_: None)
    for row in report["modes"]:
        if row["status"] == "super_nyquist":
            say(f"{row['mode']}: {row['observed_d_inv']:.5f} d^-1 je alias; skutečná frekvence "
                f"{row['best_d_inv']:.5f} d^-1 ({row['best_relation']}, poměr výkonů {row['second_to_best_power']:.2f})")
        elif row["status"] == "ambiguous":
            say(f"{row['mode']}: {row['observed_d_inv']:.5f} d^-1 nelze jednoznačně odlišit od aliasu "
                f"(poměr výkonů {row.get('second_to_best_power', 1):.2f}{', u Nyquistu' if row['near_nyquist'] else ''})")
    replaced = [row for row in report["modes"] if row["status"] == "super_nyquist"]
    if not apply or not replaced:
        return reference, report
    frequencies = [row["best_d_inv"] if row["status"] == "super_nyquist" else row["observed_d_inv"]
                   for row in report["modes"]]
    if len(set(np.round(frequencies, 6))) != len(frequencies):
        report["apply_error"] = "Po náhradě by se dvě frekvence shodovaly; reference ponechána."
        return reference, report
    fit = fit_model(curve, frequencies, cfg, free=True)
    drift = np.abs(np.asarray(fit["frequencies"]) - np.asarray(frequencies))
    if np.any(drift > 0.5 / curve.span):
        report["apply_error"] = "Volný fit se od skutečných frekvencí vzdálil o více než 0,5/T; reference ponechána."
        return reference, report
    for key in ("reference_origin", "reference_status", "candidates"):
        if key in reference and key not in fit:
            fit[key] = reference[key]
    fit["reference_origin"] = str(reference.get("reference_origin", "")) + "+super_nyquist_resolved"
    fit.setdefault("flags", [])
    fit["flags"] = list(fit["flags"]) + ["super_nyquist_resolved"]
    fit["nyquist_replaced_modes"] = [row["mode"] for row in replaced]
    report["applied"] = True
    say(f"Reference přepočtena se skutečnými (super-Nyquistovými) frekvencemi: {', '.join(r['mode'] for r in replaced)}")
    return fit, report
