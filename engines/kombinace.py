"""Násobky a součty frekvencí pulsací (sdílí klasifikace, ruční revize, seznam hvězd i grafy PM).

Frekvence f ≈ n·g (n = 2–5) jiného módu g je harmonická: vzniká nelineární odezvou hvězdy na mód g a nese
jeho fázi, takže v metodě PM není nezávislou pulsací. Stejně tak součet f ≈ g + h dvou nižších frekvencí může být
kombinační frekvence. Jiné vztahy (rozdíly, 2g + h…) se nehledají.
"""
MULTIPLES = (2, 3, 4, 5)
TOLERANCE = 0.002      # d⁻¹, stejně jako výchozí práh klasifikace


def multiple_of(f, others, tol):
    """f: frekvence [d⁻¹]; others: [(jméno, frekvence)]; tol: tolerance [d⁻¹].
    Vrací např. '2×F1' (nejmenší násobek, který sedí v toleranci) nebo ''."""
    if f is None:
        return ""
    best = None
    for name, g in others:
        if g is None or g <= 0 or g >= f - tol:
            continue
        for n in MULTIPLES:
            err = abs(f - n * g)
            if err <= tol and (best is None or (n, err) < best[:2]):
                best = (n, err, f"{n}×{name}")
    return best[2] if best else ""


def sum_of(f, others, tol):
    """Součet dvou nižších frekvencí, např. 'F1+F2' (první vyhovující dvojice jako v klasifikaci), nebo ''."""
    if f is None:
        return ""
    items = [(name, g) for name, g in others if g is not None and 0 < g < f]
    for i, (a, fa) in enumerate(items):
        for b, fb in items[i + 1:]:
            if abs(f - (fa + fb)) <= tol:
                return f"{a}+{b}"
    return ""


def label_modes(modes, tol):
    """modes: {jméno: frekvence} → {jméno: '2×F1', 'F1+F2' nebo ''}. Násobek má přednost před součtem."""
    out = {}
    for name, f in modes.items():
        others = [(k, g) for k, g in modes.items() if k != name]
        out[name] = multiple_of(f, others, tol) or sum_of(f, others, tol)
    return out


def is_sum(text):
    return "+" in text


def plot_note(labels):
    """Značka do PNG, podle které se pozná, že graf má vyznačené násobky (verze 1.19) i součty (1.20)."""
    return "multiples+sums" if any(map(is_sum, labels.values())) else "multiples" if labels else ""


def from_reference(reference, tol=TOLERANCE):
    """Obsah reference.json → {'F3': '2×F1', 'F4': 'F1+F2'}; jen módy, které násobkem nebo součtem opravdu jsou."""
    try:
        modes = {f"F{i + 1}": float(f) for i, f in enumerate((reference or {}).get("frequencies") or [])}
    except (AttributeError, TypeError, ValueError):
        return {}
    return {name: text for name, text in label_modes(modes, tol).items() if text}


def for_series(joint, cadence, modes, reference_of):
    """Vztahy sérií orbitálního fitu ({'120s:F3': '2×F1'}); reference_of(kadence) vrátí obsah reference.json (nebo None)."""
    if joint:
        series = [(s.get("series"), str(s.get("cadence")), s.get("original_mode")) for s in joint.get("series") or []]
    else:
        series = [(m, str(cadence), m) for m in modes or []]
    labels, out = {}, {}
    for name, cad, mode in series:
        if cad not in labels:
            labels[cad] = from_reference(reference_of(cad))
        if labels[cad].get(mode):
            out[name] = labels[cad][mode]
    return out


def describe(labels):
    """{'F3': '2×F1', 'F5': '3×F1'} → 'F3 ≈ 2×F1, F5 ≈ 3×F1'"""
    return ", ".join(f"{name} ≈ {text}" for name, text in labels.items())
