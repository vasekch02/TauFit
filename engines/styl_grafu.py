#!/usr/bin/env python3
"""Vzhled grafů: jednotky, popisky, nadpis, písmo a štítky násobků (společné pro grafy PM, orbit a porovnání modelů).

Nastavení patří k projektu (knihovna: .taufit/grafy.json) a výpočtům se předává proměnnou prostředí TAUFIT_GRAFY.
Mění jen vykreslení: tabulky, fity ani třídy na něm nezávisí. Hotový graf si v PNG nese otisk nastavení, se kterým
vznikl, takže „překreslit“ poznává, které grafy už jsou aktuální.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
from pathlib import Path

ENV = "TAUFIT_GRAFY"
CHOICES = {
    "amplitude": ("percent", "ppm", "mmag"),       # percent = vůči střední amplitudě módu Ā
    "delay": ("s", "min"),
    "time": ("btjd", "year"),
    "frequency": ("d", "uhz"),
}
LABELS = {                                         # vlastní popisky os; jednotka se doplní sama
    "time": "Time", "delay": "Time delay", "amplitude_change": "ΔA / Ā", "amplitude": "Amplitude", "offset": "f − f₀",
    "orbit_delay": "Delay − zero point and trend", "residual": "Observed − model", "phase": "Orbital phase from periastron",
    "orbital_frequency": "Orbital frequency",
}
DEFAULTS = {"amplitude": "percent", "delay": "s", "time": "btjd", "frequency": "d", "font": 10, "title": True, "title_pm": "", "title_orbit": "",
            "tags": True, "labels": {}, "app_warnings": True}
REVISION = 1          # zvýšit při změně kreslení, po které se mají grafy při překreslení obnovit
UHZ = 1e6 / 86400     # 1 d⁻¹ v µHz
MMAG = 2.5 / math.log(10) * 1e3   # relativní amplituda → mmag


def validate(values):
    if not isinstance(values, dict):
        raise ValueError("Neplatné nastavení grafů.")
    unknown = set(values) - set(DEFAULTS)
    if unknown:
        raise ValueError(f"Neznámé nastavení grafů: {', '.join(sorted(map(str, unknown)))}.")
    out = dict(DEFAULTS, **values)
    for key, allowed in CHOICES.items():
        if out[key] not in allowed:
            raise ValueError(f"Neplatná jednotka ({key}).")
    for key in ("title", "tags", "app_warnings"):
        if not isinstance(out[key], bool):
            raise ValueError(f"{key} musí být true/false.")
    font = out["font"]
    if isinstance(font, bool) or not isinstance(font, (int, float)) or not 6 <= font <= 20:
        raise ValueError("Velikost písma musí být od 6 do 20.")
    for key in ("title_pm", "title_orbit"):
        if not isinstance(out[key], str) or len(out[key]) > 300:
            raise ValueError("Nadpis může mít nejvýš 300 znaků.")
        out[key] = out[key].strip()
    labels = out["labels"]
    if not isinstance(labels, dict) or set(labels) - set(LABELS) or not all(isinstance(v, str) and len(v) <= 120 for v in labels.values()):
        raise ValueError("Neplatný popisek osy (nejvýš 120 znaků).")
    out["labels"] = {k: v.strip() for k, v in labels.items() if v.strip()}
    return out


def settings_path(project):
    return Path(project) / ".taufit" / "grafy.json"


def load(path):
    """Uložené nastavení; chybějící nebo vadný soubor → výchozí."""
    try:
        return validate(json.loads(Path(path).read_text(encoding="utf-8")))
    except (OSError, ValueError):
        return dict(DEFAULTS, labels={})


def save(path, values):
    import knihovna
    out = validate(values)
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    with knihovna.atomic_output(Path(path)) as stream:
        json.dump(out, stream, ensure_ascii=False, indent=1)
    return out


def use(project):
    """Spuštění z příkazové řádky: nastavení projektu, pokud ho nepředala aplikace."""
    if ENV not in os.environ:
        os.environ[ENV] = json.dumps(load(settings_path(project)), ensure_ascii=False)


def plain(text):
    """Vlastní text se kreslí doslova (znak $ by jinak začal matematický zápis)."""
    return text.replace("$", r"\$")


class Style:
    def __init__(self, values=None):
        self.v = validate(values or {})

    def __getattr__(self, name):
        if name.startswith("_") or name == "v":
            raise AttributeError(name)
        try:
            return self.v[name]
        except KeyError:
            raise AttributeError(name) from None

    def key(self):
        """Otisk všeho, co mění obrázek (upozornění v aplikaci mezi to nepatří)."""
        drawn = {k: v for k, v in self.v.items() if k != "app_warnings"}
        return hashlib.sha256(json.dumps([REVISION, drawn], sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:10]

    def note(self, extra=""):
        """Doplňková značka do PNG: vyznačené násobky a otisk nastavení."""
        return f"{extra if self.tags else ''} s={self.key()}".strip()

    # ---- převody
    def t(self, btjd):
        """BTJD → osa času (rok = desetinný juliánský rok)."""
        return btjd if self.time == "btjd" else 2000 + (btjd + 2457000 - 2451544.5) / 365.25

    def dt(self, days):
        return days if self.time == "btjd" else days / 365.25

    def tau(self, seconds):
        return seconds if self.delay == "s" else seconds / 60

    def f(self, per_day):
        return per_day if self.frequency == "d" else per_day * UHZ

    def amp(self, relative, mean=float("nan")):
        """Amplituda z relativního toku: % střední amplitudy módu (bez ní ppm), ppm nebo mmag."""
        unit = self.amp_kind(mean)
        return relative * (100 / mean if unit == "percent" else MMAG if unit == "mmag" else 1e6)

    def amp_kind(self, mean=float("nan")):
        return "ppm" if self.amplitude == "percent" and not (math.isfinite(mean) and mean > 0) else self.amplitude

    # ---- popisky
    def unit(self, kind):
        return {"time": {"btjd": "BTJD", "year": "year"}, "delay": {"s": "s", "min": "min"},
                "frequency": {"d": "d⁻¹", "uhz": "µHz"}}[kind][self.v[kind]]

    def text(self, name, default=None):
        custom = self.labels.get(name)
        return plain(custom) if custom else (default or LABELS[name])

    def label(self, name, kind=None, default=None):
        return self.text(name, default) + (f" [{self.unit(kind)}]" if kind else "")

    def size(self, base):
        """Menší popisky se zvětšují s písmem grafu (10 = původní velikost)."""
        return base * self.font / 10

    def ticks(self, *axes, nbins=None):
        """Osa času: celá čísla bez posunu; roky potřebují víc místa, takže méně dílků."""
        for ax in axes:
            ax.ticklabel_format(axis="x", useOffset=False)
            if self.time == "year" or nbins:
                ax.locator_params(axis="x", nbins=nbins or 6)

    def heading(self, kind, default, **values):
        """Nadpis grafu (kind = pm/orbit): výchozí, vlastní ({tic}, {cadence}, u orbit i {P}, {e}, {x}, {chi2}), nebo žádný."""
        if not self.title:
            return ""
        custom = self.v["title_" + kind]
        if not custom:
            return default
        text = plain(custom)
        for name, value in values.items():
            text = text.replace("{" + name + "}", str(value))
        return text


def current():
    raw = os.environ.get(ENV)
    if raw:
        try:
            return Style(json.loads(raw))
        except ValueError:
            pass
    return Style()
