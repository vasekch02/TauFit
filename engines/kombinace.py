"""Násobky frekvencí pulsací (sdílí klasifikace i ruční revize).

Frekvence f ≈ n·g (n = 2–5) jiného módu g je harmonická: vzniká nelineární odezvou hvězdy na mód g a nese
jeho fázi, takže v metodě PM není nezávislou pulsací. Hledá se jen tento jednoduchý vztah.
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


def label_modes(modes, tol):
    """modes: {jméno: frekvence} → {jméno: '2×F1' nebo ''}."""
    return {name: multiple_of(f, [(k, g) for k, g in modes.items() if k != name], tol) for name, f in modes.items()}


def from_reference(reference, tol=TOLERANCE):
    """Obsah reference.json → {'F3': '2×F1'}; jen módy, které násobkem opravdu jsou."""
    try:
        modes = {f"F{i + 1}": float(f) for i, f in enumerate((reference or {}).get("frequencies") or [])}
    except (AttributeError, TypeError, ValueError):
        return {}
    return {name: text for name, text in label_modes(modes, tol).items() if text}


def describe(labels):
    """{'F3': '2×F1', 'F5': '3×F1'} → 'F3 ≈ 2×F1, F5 ≈ 3×F1'"""
    return ", ".join(f"{name} ≈ {text}" for name, text in labels.items())
