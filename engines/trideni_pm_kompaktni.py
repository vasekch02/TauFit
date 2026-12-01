#!/usr/bin/env python3
"""Předtřídění hotových PM a ruční HTML revize. Python 3.10+, NumPy, SciPy.

Ulož vedle revize_pm_kompaktni.py a tess_uloziste.py ze stejného balíku.
Příklad:
  python3 trideni_pm_kompaktni.py --root /cesta/SEVER/analyza_usporna

Čte pouze existující pm.csv, reference.json, exports_state.json, PM kovariance
a původní PNG. Žádný nový LS, PM, TRACK, FM ani orbitální fit nespouští.
Porovnává již naměřená zpoždění; při předvýběru odstraňuje konstantu a
lineární trend. Nehledá periodu a nepotvrzuje dvojhvězdy.

Výstup ROOT/PM_grafy/revize: jedna revize.sqlite3 a kandidati_pro_fit.csv.
Automatické návrhy se nikdy samy nedostanou do tohoto seznamu: potvrď K.
K bez označených módů znamená všechny dostupné, jako v dosavadní revizi.
Původní obrázky nekopíruje. Nově dokončené objekty načte tlačítko Obnovit.
Ukončení Ctrl+C; návrat stejným příkazem zachová rozhodnutí.

Pravidla jsou transparentní heuristiky pro pořadí ruční kontroly, nikoli
kalibrované pravděpodobnosti dvojhvězdy. Slabé či dlouhoperiodické systémy
mohou být v jiných kategoriích; také je projdi. Reference a časové mezery
mohou způsobit společnou strukturu, kterou automatika neumí rozlišit.

Výchozí návrh: >=2 módy, >=12 společných dobrých segmentů, Spearmanova
korelace po odečtení robustního trendu >=0.65, 75. percentil |reziduum/chyba|
u obou módů >=3 a robustní nesoulad jejich rozdílu <=2.5. Rozdíl používá
skutečné mezimódové kovariance. Všechny dvojice uvnitř navržené skupiny
musí podmínky splnit. Pracovní prahy jsou naše pravidla, nejsou převzatou
detekční významností z literatury. Při některých typech červeného šumu,
záznějů nebo společné systematiky může být i návrh falešný.

Fyzikální motivace společného zpoždění více pulsací:
Murphy et al. 2014, https://arxiv.org/abs/1404.5649
Murphy et al. 2018, https://doi.org/10.1093/mnras/stx3049
"""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
import csv
from contextlib import nullcontext
import errno
import hashlib
import io
import itertools
import json
import math
import os
from pathlib import Path
import sqlite3
import sys
import threading
import webbrowser

for _name in ("OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS", "OMP_NUM_THREADS"):
    os.environ[_name] = os.environ.get("TESS_TRIAGE_THREADS", "1")

try:
    import numpy as np
    from scipy.stats import spearmanr
    import revize_pm_kompaktni as review
    from tess_uloziste import Store, STORE_NAME
except ImportError as exc:
    raise SystemExit("Chybí závislost: " + str(exc) +
                     "\nUlož tento skript vedle revize_pm_kompaktni.py a tess_uloziste.py. "
                     "Použij stejné prostředí s NumPy/SciPy jako pro analýzu.")

VERSION = "2026-11-07-pm-screen-1"
DAY = 86400.
BASE_HTML = review.HTML
STUDIO_TARGETS = None
CATEGORIES = {
    "navrzeni": "Navržení kandidáti",
    "trend": "Společný trend · k prověření",
    "protifaze": "Módy v protifázi · k prověření",
    "neshoda": "Změny jen některých / neshodné módy",
    "bez_zmeny": "Bez výrazné společné PM",
    "kvalita": "Málo dat / problematické podklady",
    "nedokonceno": "Nedokončeno / chybějící tabulky",
}
BAD = {
    "weak_amplitude_formal_significance", "phase_poorly_constrained",
    "close_modes_below_segment_rayleigh", "ill_conditioned_model",
    "phase_wrap_near_boundary", "reference_phase_prediction_uncertain",
    "large_gap_within_segment", "frequency_at_refinement_bound",
}
DEFAULTS = dict(min_segments=12, min_signal=3., min_correlation=.65,
                max_difference=2.5, min_coverage=.5, phase_limit=.4,
                min_amplitude_significance=5., max_screen_modes=12)


def number(value, default=math.nan):
    try:
        return float(value) if value not in ("", None) else default
    except (TypeError, ValueError):
        return default


def flags(value):
    if isinstance(value, list):
        return set(map(str, value))
    if not value or value == "[]":
        return set()
    if str(value).lstrip().startswith("["):
        try:
            return set(json.loads(value))
        except (ValueError, TypeError):
            pass
    return set(x.strip() for x in str(value).split(";") if x.strip())


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False,
                                    allow_nan=False).encode()).hexdigest()


def signature(entry, cfg):
    db = entry.side(STORE_NAME)
    try:
        st = db.stat()
        db_sig = (st.st_size, st.st_mtime_ns)
    except (OSError, AttributeError):
        db_sig = None
    state = entry.side("exports_state.json")
    try:
        state_hash = hashlib.sha256(state.read_bytes()).hexdigest()
    except (OSError, AttributeError):
        state_hash = None
    return digest([VERSION, cfg, entry.signature(), db_sig, state_hash])


def basic(category, reason, **kwargs):
    return dict(category=category, label=CATEGORIES[category], reason=reason,
                support_modes=[], warnings=[], modes=[], pairs=[],
                covariance="neověřena", **kwargs)


def detrend(time, values, errors, linear=True):
    """Only a screening nuisance trend; no orbit or pulsation fit."""
    time = np.asarray(time)
    x = (time - np.mean(time)) / max(float(np.ptp(time)), 1.)
    matrix = np.column_stack((np.ones(len(time)), x)) if linear else np.ones((len(time), 1))
    # Cap a single unrealistically small error's leverage for screening only.
    effective = np.maximum(errors, .25 * float(np.median(errors)))
    coef = np.linalg.lstsq(matrix / effective[:, None], values / effective, rcond=None)[0]
    for _ in range(10):
        residual = (values-matrix@coef)/effective
        scale = max(1., 1.4826*float(np.median(np.abs(residual-np.median(residual)))))
        robust = np.minimum(1., 2.5*scale/np.maximum(np.abs(residual), 1e-15))
        weight = np.sqrt(robust)/effective
        updated = np.linalg.lstsq(matrix*weight[:, None], values*weight, rcond=None)[0]
        if np.allclose(updated, coef, rtol=1e-8, atol=1e-10):
            coef = updated
            break
        coef = updated
    return values - matrix @ coef


def strength(residual, errors):
    # 75th percentile needs distributed signal; one extreme point cannot suffice.
    return float(np.percentile(np.abs(residual / errors), 75))


def correlation(a, b):
    if np.ptp(a) <= 1e-12 or np.ptp(b) <= 1e-12:
        return 0.
    value = float(spearmanr(a, b).statistic)
    return value if math.isfinite(value) else 0.


def covariance_from_record(record, chosen):
    payload = record["payload"]
    if record.get("checksum") != digest(payload):
        raise ValueError("Kontrolní součet checkpointu nesouhlasí.")
    fit = payload["fit"]
    saved = {r["mode"]: r for r in payload["rows"]}
    if fit.get("free_frequencies"):
        raise ValueError("Checkpoint není PM s pevnými frekvencemi.")
    covariance = np.asarray(fit["covariance"], dtype=float)
    if covariance.ndim != 2 or covariance.shape[0] != covariance.shape[1] or not np.all(np.isfinite(covariance)):
        raise ValueError("Neplatná matice kovariancí.")
    gradients = []
    for row in chosen:
        old = saved[row["mode"]]
        for key in ("time_delay_wrapped_s", "sigma_time_delay_conditional_s",
                    "t_mid_btjd", "f_reference_d_inv"):
            if not np.isclose(number(old.get(key)), number(row["source"].get(key)), rtol=1e-10, atol=1e-9):
                raise ValueError("Checkpoint patří jiným PM hodnotám.")
        if row["segment"] != old.get("segment"):
            raise ValueError("Nesouhlas segmentu.")
        index = next(i for i, mode in enumerate(fit["modes"]) if mode["mode"] == row["mode"])
        a, b = np.asarray(fit["coefficients"], dtype=float)[1+2*index:3+2*index]
        if a*a+b*b <= 0:
            raise ValueError("Nulová amplituda.")
        gradient = np.zeros(len(covariance))
        gradient[1+2*index:3+2*index] = -DAY/row["frequency"] * np.array([-b, a])/(2*np.pi*(a*a+b*b))
        gradients.append(gradient)
    g = np.asarray(gradients)
    block = g @ covariance @ g.T
    if not np.allclose(block, block.T, rtol=1e-8, atol=1e-8):
        raise ValueError("Nesymetrická kovariance.")
    if not np.allclose(np.diag(block), [r["sigma"]**2 for r in chosen], rtol=1e-5, atol=1e-8):
        raise ValueError("Kovariance nesouhlasí s chybami v PM tabulce.")
    if float(np.linalg.eigvalsh(block)[0]) <= 0:
        raise ValueError("PM kovariance není kladně definitní.")
    return block


def load_covariances(folder, by_segment):
    result, issues = {}, []
    dbpath = folder / STORE_NAME
    context = Store(dbpath) if dbpath.is_file() else nullcontext(None)
    with context as db:
        for segment, rows in by_segment.items():
            if len(rows) < 2:
                continue
            rows = sorted(rows, key=lambda r: r["mode"])
            prefix = "pm_" + Path(segment).stem + "_"
            sources = [(None, p) for p in sorted((folder/"jobs").glob(prefix+"*/done.json"))]
            if db is not None:
                sources += [(db, name) for name in db.names("jobs/"+prefix)
                            if name.endswith("/done.json") and name.count("/") == 2]
            matches = []
            for store, path in sources:
                try:
                    raw = store.read(path) if store is not None else path.read_bytes()
                    matches.append(covariance_from_record(json.loads(raw), rows))
                except (KeyError, ValueError, TypeError, OSError, StopIteration, np.linalg.LinAlgError):
                    continue
            if not matches or any(not np.allclose(matches[0], other, rtol=1e-6, atol=1e-8) for other in matches[1:]):
                issues.append(segment)
                continue
            result[segment] = {(a["mode"], b["mode"]): float(matches[0][i, j])
                               for i, a in enumerate(rows) for j, b in enumerate(rows)}
    return result, issues


def read_measurements(entry, cfg):
    folder = entry.folder
    reference = json.loads((folder/"reference.json").read_text(encoding="utf-8-sig"))
    refs = {r["mode"]: r for r in reference["modes"]}
    by_mode, by_segment = defaultdict(list), defaultdict(list)
    rejected = Counter()
    raw_counts = Counter()
    raw_segments = set()
    with (folder/"pm.csv").open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream)
        required = {"mode", "segment", "t_mid_btjd", "time_delay_wrapped_s",
                    "sigma_time_delay_conditional_s", "f_reference_d_inv",
                    "delta_phase_wrapped_cycles", "t_start_btjd", "t_end_btjd",
                    "phase_expected_cycles"}
        if not required.issubset(reader.fieldnames or ()):
            raise ValueError("PM tabulka nemá očekávané sloupce.")
        seen = set()
        for original in reader:
            mode, segment = original.get("mode", ""), original.get("segment", "")
            raw_counts[mode] += 1
            if not review.MODE.fullmatch(mode) or not segment or (mode, segment) in seen:
                raise ValueError("Neplatný mód, chybějící nebo duplicitní segment.")
            seen.add((mode, segment))
            raw_segments.add(segment)
            time, tau, sigma, f, phase, start, end = (
                number(original.get(k)) for k in
                ("t_mid_btjd", "time_delay_wrapped_s", "sigma_time_delay_conditional_s",
                 "f_reference_d_inv", "delta_phase_wrapped_cycles", "t_start_btjd", "t_end_btjd"))
            reason = None
            bad = flags(original.get("flags")) & BAD
            amp, sa = number(original.get("amplitude")), number(original.get("sigma_amplitude"))
            significance = amp/sa if sa > 0 else number(original.get("amplitude_significance"))
            if not all(math.isfinite(v) for v in (time, tau, sigma, f, phase, start, end)) or sigma <= 0 or f <= 0:
                reason = "neplatná měření"
            elif end <= start or not start <= time <= end:
                reason = "neplatné časové okno"
            elif abs(phase) >= cfg["phase_limit"]:
                reason = "blízkost fázové hranice"
            elif bad:
                reason = "; ".join(sorted(bad))
            elif number(original.get("coverage"), 0) < cfg["min_coverage"]:
                reason = "malé pokrytí segmentu"
            elif not math.isfinite(significance) or significance < cfg["min_amplitude_significance"]:
                reason = "slabá pulsace"
            if reason:
                rejected[reason] += 1
                continue
            if not np.isclose(number(original.get("cadence_s")), entry.sec, rtol=.01):
                raise ValueError("Kadence PM neodpovídá složce.")
            if not np.isclose(tau, -DAY*phase/f, rtol=1e-8, atol=1e-6):
                raise ValueError("Nesouhlas fáze, znaménka nebo jednotek časového zpoždění.")
            ref = refs.get(mode)
            if ref is None or not np.isclose(number(ref.get("frequency_d_inv")), f, rtol=1e-11, atol=1e-10):
                raise ValueError("PM tabulka neodpovídá referenčním frekvencím.")
            expected = (number(ref.get("phase_cycles")) + f*(time-number(reference["epoch"]))) % 1
            saved = number(original.get("phase_expected_cycles"))
            if not math.isfinite(saved) or abs((expected-saved+.5) % 1-.5) > 1e-7:
                raise ValueError("PM tabulka neodpovídá referenčním fázím.")
            row = dict(mode=mode, segment=segment, time=time, tau=tau, sigma=sigma,
                       frequency=f, start=start, end=end, source=original)
            by_mode[mode].append(row)
        for mode, rows in list(by_mode.items()):
            rows.sort(key=lambda r: r["time"])
            phases = np.array([-r["tau"]*r["frequency"]/DAY for r in rows])
            if len(rows)>1 and np.any(np.abs(np.diff(phases)) > cfg["phase_limit"]):
                rejected["podezření na skok zabalené fáze"] += len(rows)
                del by_mode[mode]
                continue
            for row in rows:
                by_segment[row["segment"]].append(row)
    for segment, rows in by_segment.items():
        first = rows[0]
        if any(not np.allclose([r["time"], r["start"], r["end"]],
                               [first["time"], first["start"], first["end"]], rtol=0, atol=1e-7) for r in rows):
            raise ValueError("Nesouhlas časů módů stejného segmentu.")
    intervals = sorted((r[0]["start"], r[0]["end"]) for r in by_segment.values())
    max_end = -math.inf
    for start, end in intervals:
        if start < max_end-1e-7:
            raise ValueError("Překrývající se PM segmenty.")
        max_end = max(max_end, end)
    return reference, by_mode, by_segment, raw_counts, rejected, raw_segments


def pair_statistics(ma, mb, rows_a, rows_b, covariances, cfg):
    a, b = ({r["segment"]: r for r in rows} for rows in (rows_a, rows_b))
    names = sorted(a.keys() & b.keys(), key=lambda k: a[k]["time"])
    names = [k for k in names if k in covariances]
    if len(names) < cfg["min_segments"]:
        return None
    t = np.array([a[k]["time"] for k in names])
    ya, yb = (np.array([rows[k]["tau"] for k in names]) for rows in (a, b))
    sa, sb = (np.array([rows[k]["sigma"] for k in names]) for rows in (a, b))
    covariance = np.array([covariances[k][ma, mb] for k in names])
    ra, rb = detrend(t, ya, sa), detrend(t, yb, sb)
    rho = correlation(ra, rb)
    raw_a, raw_b = detrend(t, ya, sa, False), detrend(t, yb, sb, False)
    raw_rho = correlation(raw_a, raw_b)
    sign = 1. if rho >= 0 else -1.
    variance = sa*sa+sb*sb-2*sign*covariance
    if np.any(variance <= 0):
        return None
    sd = np.sqrt(variance)
    difference = detrend(t, ya-sign*yb, sd)
    # Gaussian normalization of median squared standardized residuals, descriptive only.
    mismatch = float(np.sqrt(np.median((difference/sd)**2)/.4549364231195727))
    signal = min(strength(ra, sa), strength(rb, sb))
    curved = (signal >= cfg["min_signal"] and abs(rho) >= cfg["min_correlation"]
              and mismatch <= cfg["max_difference"])
    raw_signal = min(strength(raw_a, sa), strength(raw_b, sb))
    trending = (raw_signal >= cfg["min_signal"] and raw_rho >= cfg["min_correlation"]
                and signal < cfg["min_signal"])
    return dict(modes=[ma, mb], n=len(names), correlation=rho, signal=signal,
                difference=mismatch, curved=bool(curved), antiphase=bool(curved and rho<0),
                trend=bool(trending), raw_correlation=raw_rho)


def support_group(modes, pairs):
    good = {frozenset(p["modes"]): p for p in pairs if p["curved"] and not p["antiphase"]}
    # Current LS defaults have five modes; screening is capped at 12 explicitly.
    for size in range(len(modes), 1, -1):
        choices = []
        for group in itertools.combinations(modes, size):
            parts = [good.get(frozenset(pair)) for pair in itertools.combinations(group, 2)]
            if all(parts):
                choices.append((min(p["correlation"] for p in parts), min(p["signal"] for p in parts), group))
        if choices:
            return sorted(max(choices)[2], key=lambda mode: int(mode[1:]))
    return []


def classify(entry, cfg):
    if entry.conflict:
        return basic("kvalita", entry.conflict)
    if not entry.folder or not entry.side("pm.csv").is_file():
        return basic("nedokonceno", "K dispozici je jen obrázek nebo chybí PM tabulka; lze ručně prohlédnout.")
    try:
        state_raw = entry.side("exports_state.json").read_bytes()
        state = json.loads(state_raw)
        if state.get("state") not in ("completed", "needs_attention"):
            return basic("nedokonceno", "PM export ještě není potvrzený jako dokončený.")
        if state.get("modes") and "pm" not in state["modes"]:
            return basic("nedokonceno", "Aktuální potvrzený export neobsahuje PM.")
        ref, modes, segments, raw_counts, rejected, raw_segments = read_measurements(entry, cfg)
        input_snapshot = state.get("input_snapshot")
        complete_pm = None
        if input_snapshot is not None:
            expected = {Path(item[0]).name for item in input_snapshot}
            ref_names = {r["mode"] for r in ref["modes"]}
            complete_pm = (expected == raw_segments and set(raw_counts)==ref_names
                           and all(raw_counts[name]==len(expected) for name in ref_names))
        warnings = []
        ref_flags = flags(ref.get("flags"))
        if ref_flags:
            warnings.append("Příznaky reference: " + ", ".join(sorted(ref_flags)) + ".")
        if state.get("state") == "needs_attention":
            warnings.append("Zdrojový běh je označen needs_attention; zkontroluj jeho chyby.")
        if rejected:
            warnings.append("Vyřazené řádky pro předvýběr: " +
                            "; ".join(f"{k}: {v}" for k, v in sorted(rejected.items())) + ".")
        statistics = []
        for name in sorted(raw_counts, key=lambda x: int(x[1:])):
            rows = modes.get(name, [])
            item = dict(mode=name, n=len(rows), raw=raw_counts[name], signal=None, raw_signal=None)
            if len(rows) >= 4:
                t, y, s = (np.array([r[key] for r in rows]) for key in ("time", "tau", "sigma"))
                item["signal"] = strength(detrend(t, y, s), s)
                item["raw_signal"] = strength(detrend(t, y, s, False), s)
            statistics.append(item)
        eligible = sorted((m for m, rows in modes.items() if len(rows) >= cfg["min_segments"]),
                          key=lambda m: float(np.median([r["sigma"] for r in modes[m]])))
        if len(eligible) > cfg["max_screen_modes"]:
            warnings.append(f"Předvýběr porovnal jen {cfg['max_screen_modes']} módů s nejmenšími chybami; všechny módy zůstávají v ruční revizi.")
            eligible = eligible[:cfg["max_screen_modes"]]
        pairs, covariance_issues = [], []
        if len(eligible) >= 2:
            subset = {k: [r for r in rows if r["mode"] in eligible] for k, rows in segments.items()}
            covariance, covariance_issues = load_covariances(entry.folder, subset)
            for a, b in itertools.combinations(eligible, 2):
                pair = pair_statistics(a, b, modes[a], modes[b], covariance, cfg)
                if pair is not None:
                    pairs.append(pair)
        group = support_group(eligible, pairs)
        covariance_kind = "kovariance segmentových PM fitů" if len(eligible)>=2 and not covariance_issues else "neúplná / nepotřebná"
        category, reason = "bez_zmeny", "Při zvolených pravidlech nebyla nalezena výrazná společná zakřivená PM."
        if len(eligible) < 2:
            if len(eligible)==1 and next(s for s in statistics if s["mode"]==eligible[0])["signal"] >= cfg["min_signal"]:
                category, reason = "neshoda", "Výrazná PM je doložena jen jedním použitelným módem; společné zpoždění nelze ověřit."
            else:
                category, reason = "kvalita", f"Méně než dva použitelné módy s alespoň {cfg['min_segments']} segmenty."
        elif covariance_issues:
            category, reason = "kvalita", "Chybí nebo nesouhlasí mezimódové kovariance; automatický návrh je zablokovaný."
            warnings.append(f"Problematické checkpointy u {len(covariance_issues)} segmentů; nepoužila se tichá diagonální náhrada.")
        elif any(p["antiphase"] for p in pairs):
            category, reason = "protifaze", "Alespoň dva použitelné módy mají výrazný podobný průběh s opačným znaménkem. Prověř dvě pulsující složky i systematiky."
        elif group:
            category, reason = "navrzeni", "Nejméně dva módy sdílejí změny po odečtení lineárního trendu; zpoždění v sekundách jsou navzájem slučitelná."
        elif any(p["trend"] for p in pairs):
            category, reason = "trend", "Módy mají společnou převážně pomalou změnu; po odečtení trendu nezůstala dostatečná shoda. Může jít i o část dlouhé orbity."
        elif any(s["signal"] is not None and s["signal"] >= cfg["min_signal"] for s in statistics):
            category, reason = "neshoda", "Některé módy se mění, ale nepodařilo se nalézt slučitelnou společnou skupinu."
        if complete_pm is False:
            category, reason = "kvalita", "PM tabulka neobsahuje všechny očekávané segmenty a módy potvrzeného exportu."
        if state.get("state") == "needs_attention" and category=="navrzeni" and complete_pm is not True:
            category, reason = "kvalita", "Společná PM vypadá zajímavě, ale u exportu needs_attention se nepodařilo ověřit úplnost PM."
        if ref_flags & {"ill_conditioned_model", "frequency_at_refinement_bound"} and category=="navrzeni":
            category, reason = "kvalita", "Společná PM vypadá zajímavě, ale referenční fit je označen jako nestabilní nebo na hranici hledání."
        times = sorted(rows[0]["time"] for rows in segments.values())
        spacings = np.diff(times)
        if len(spacings)>2 and np.median(spacings)>0 and np.max(spacings)>5*np.median(spacings):
            warnings.append("Velké časové mezery: ověř stabilitu reference a možné počty cyklů; shoda módů sama mezery neřeší.")
        if not pairs and len(eligible)>=2 and category=="bez_zmeny":
            category, reason = "kvalita", "Módy nemají dostatek společných použitelných segmentů."
        if state_raw != entry.side("exports_state.json").read_bytes():
            return basic("nedokonceno", "Zdrojové exporty se během čtení změnily. Použij Obnovit.")
        output = basic(category, reason)
        output.update(support_modes=group, warnings=warnings, modes=statistics, pairs=pairs,
                      covariance=covariance_kind)
        return output
    except (OSError, ValueError, KeyError, TypeError, csv.Error, sqlite3.Error, np.linalg.LinAlgError) as exc:
        return basic("kvalita", "Podklady nelze bezpečně vyhodnotit: " + str(exc))


class SortedReview(review.Review):
    def __init__(self, root, out, items, cfg):
        self.cfg, self.automatic = cfg, {}
        super().__init__(root, out, items)
        with self.db:
            self.db.execute("CREATE TABLE IF NOT EXISTS pm_auto (id TEXT PRIMARY KEY, signature TEXT NOT NULL, payload TEXT NOT NULL)")
        self.refresh_items(verbose=True)

    def ensure(self, entry):
        before = signature(entry, self.cfg)
        cached = self.db.execute("SELECT payload FROM pm_auto WHERE id=? AND signature=?", (entry.key, before)).fetchone()
        if cached:
            try:
                result = json.loads(cached[0])
                if result["category"] not in CATEGORIES:
                    raise ValueError("Neznámá kategorie.")
                self.automatic[entry.key] = result
                return True
            except (ValueError, KeyError, TypeError):
                pass
        result = classify(entry, self.cfg)
        if before != signature(entry, self.cfg):
            result = basic("nedokonceno", "Podklady se právě mění. Po dokončení použij Obnovit.")
        else:
            with self.db:
                self.db.execute("INSERT OR REPLACE INTO pm_auto VALUES(?,?,?)",
                                (entry.key, before, json.dumps(result, ensure_ascii=False, allow_nan=False)))
        self.automatic[entry.key] = result
        return False

    def refresh_items(self, verbose=False):
        with self.lock:
            found, issues = review.scan(self.root, self.out)
            for key, entry in found.items():
                self.items[key] = entry
            # Preserve previous decisions even if their data were moved or removed.
            for key in set(self.items)-set(found):
                old = self.items[key]
                if key not in self.records:
                    del self.items[key]
                    self.automatic.pop(key, None)
                else:
                    entry = review.Entry(old.tic, old.cadence, old.sec, conflict="Původní PM podklady nejsou dostupné.")
                    entry.stamp = entry.signature()
                    self.items[key] = entry
            reused = 0
            for count, entry in enumerate(self.items.values(), 1):
                if STUDIO_TARGETS is not None and entry.tic not in STUDIO_TARGETS:
                    continue
                reused += self.ensure(entry)
                if verbose and (count==1 or count%25==0 or count==len(self.items)):
                    print(f"[TŘÍDĚNÍ] {count}/{len(self.items)} dvojic; převzato {reused} návrhů.", flush=True)
            order = {key: n for n, key in enumerate(CATEGORIES)}
            def priority(key):
                a = self.automatic.get(key) or basic("nedokonceno", "Mimo výběr TIC.")
                support = set(a["support_modes"])
                pair_corr = [p["correlation"] for p in a["pairs"] if set(p["modes"]).issubset(support)]
                return (order[a["category"]], -len(support), -min(pair_corr, default=0.),
                        int(self.items[key].tic[4:]), self.items[key].sec)
            self.order = sorted(self.items, key=priority)
            self.export()
            return issues

    def row(self, key):
        result = super().row(key)
        a = self.automatic.get(key, basic("nedokonceno", "Návrh se ještě načítá."))
        result["auto_category"] = a["category"]
        return result

    def catalog(self):
        self.refresh_items()
        result = super().catalog()
        result["auto_labels"] = CATEGORIES
        result["auto_counts"] = dict(Counter(a["category"] for a in self.automatic.values()))
        result["screen_version"] = VERSION
        return result

    def inspect(self, key):
        with self.lock:
            self.ensure(self.need(key))
            result = super().inspect(key)
            result["automatic"] = self.automatic[key]
            return result


def build_html():
    """Extend the existing manual review; keep its mode selection and CSV schema."""
    page = BASE_HTML
    def replace(old, new):
        nonlocal page
        if old not in page:
            raise ValueError("Nekompatibilní revize_pm_kompaktni.py: použij soubor z posledního kompaktního balíku.")
        page = page.replace(old, new)
    replace("<title>Revize PM · TESS</title>", "<title>Předtřídění a revize PM · TESS</title>")
    replace("Revize časových zpoždění</h1>", "Předtřídění a revize PM</h1>")
    replace("TESS · ruční třídění PM podle objektu a kadence",
            "TESS · automatické návrhy, ruční rozhodnutí a výběr módů")
    replace("</style>", ".bar label.field{min-width:0;max-width:100%}#autoCat{width:330px;max-width:100%}#autoCard{overflow-wrap:anywhere}</style>")
    category_control = '<label class="field">Automatická kategorie<select id="autoCat"><option value="">Všechny kategorie</option></select></label>'
    replace('<label class="field">Kadence<select id="cad">',
            category_control+'<label class="field">Kadence<select id="cad">')
    replace("</nav>", '<button id="autoRefresh" title="Načte i nově hotové PM výsledky">Obnovit hotové objekty</button></nav>')
    replace('<aside class="side">', '''<aside class="side">
<section class="card" id="autoCard"><h3>Automatický návrh</h3><strong id="autoLabel"></strong>
<p id="autoReason" class="small"></p><p id="autoSupport" class="small"></p>
<button class="mini" id="useSuggested">Označit navržené módy</button>
<p id="autoWarning" class="notice"></p><details><summary>Podklady návrhu</summary>
<p id="autoCov" class="small"></p><div id="autoModes" class="small"></div><div id="autoPairs" class="small"></div></details>
<p class="quiet">Návrh nepotvrzuje dvojhvězdu. Do seznamu pro fit se objekt přidá až tlačítkem K.
Bez označení konkrétních módů K použije všechny dostupné.</p></section>''')
    replace("activeTab='delay'", "activeTab='png'")
    replace("auto:$('auto').checked", "auto:$('auto').checked,autoCat:$('autoCat').value")
    replace("subset=rows.filter(r=>", "subset=rows.filter(r=>(!$('autoCat').value||r.auto_category===$('autoCat').value)&&")
    replace("drawOrigins();drawControls();paint();syncPick();filter();",
            "drawAutomatic();drawOrigins();drawControls();paint();syncPick();filter();")
    replace("function switchTab(which)", r"""
function drawAutomatic(){
 const a=det.automatic||{};
 $('autoLabel').textContent=a.label||'Návrh není dostupný';$('autoReason').textContent=a.reason||'';
 $('autoSupport').textContent=a.support_modes?.length?'Navržená skupina: '+a.support_modes.join(', '):'Podporující skupina nebyla určena.';
 $('useSuggested').disabled=!a.support_modes?.length;
 $('autoWarning').textContent=(a.warnings||[]).join(' ');
 $('autoCov').textContent='Chyby porovnání: '+(a.covariance||'neověřeno')+'. Síla změny je pracovní skóre, nikoli S/N nebo pravděpodobnost.';
 $('autoModes').replaceChildren();$('autoPairs').replaceChildren();
 for(const m of a.modes||[]){const p=document.createElement('p');p.textContent=m.mode+': '+m.n+'/'+m.raw+' použitelných segmentů · síla změny po odečtení trendu '+fmt(m.signal,2);$('autoModes').append(p);}
 for(const pair of a.pairs||[]){const p=document.createElement('p');p.textContent=pair.modes.join(' / ')+': '+pair.n+' společných segmentů · korelace '+fmt(pair.correlation,2)+' · nesoulad '+fmt(pair.difference,2);$('autoPairs').append(p);}
}
$('useSuggested').onclick=()=>{
 if(!det)return;marked=new Set((det.automatic?.support_modes||[]).filter(m=>det.modes.some(z=>z.mode===m)));
 drawControls();markDirty();says('Navržené módy jsou označené. Zkontroluj je a rozhodnutí ulož pomocí K, P nebo B.');
};
$('autoRefresh').onclick=()=>{if(!saving&&guard()){dirty=false;location.reload();}};
function switchTab(which)""")
    replace("let prevFilters={queue:'',cad:'',search:''};", "let prevFilters={queue:'',cad:'',search:'',autoCat:''};")
    replace("$('queue').value='all';$('cad').value='';", "$('queue').value='all';$('autoCat').value='';$('cad').value='';")
    replace("search:$('search').value}", "search:$('search').value,autoCat:$('autoCat').value}")
    replace("search:''};filter();", "search:'',autoCat:$('autoCat').value};filter();")
    replace("$('queue').value=prevFilters.queue;", "$('autoCat').value=prevFilters.autoCat;$('queue').value=prevFilters.queue;")
    replace("$('queue').onchange=$('cad').onchange=filterChange;",
            "$('autoCat').onchange=$('queue').onchange=$('cad').onchange=filterChange;")
    replace("prefKey='pm-revize-v1:'+cat.out;const p=prefs();",
            """prefKey='pm-revize-trideni-v1:'+cat.out;const p=prefs();
 for(const [value,label] of Object.entries(cat.auto_labels||{}))option($('autoCat'),value,label+' ('+(cat.auto_counts[value]||0)+')');
 $('autoCat').value=Array.from($('autoCat').options).some(o=>o.value===p.autoCat)?p.autoCat:(cat.auto_counts?.navrzeni?'navrzeni':'');""")
    return page


def write_automatic_list(app, path):
    """Seznam pro fit z automatických návrhů (bez lidského potvrzení).

    Zahrnuje jen kategorii „navrzeni“ s určenou podporující skupinou módů. Formát je
    stejný jako u ruční revize: tic, cadence, cadence_s, pm_support_modes.
    """
    rows = []
    with app.lock:
        for key in app.order:
            entry, auto = app.items.get(key), app.automatic.get(key)
            if not entry or not auto or auto.get("category") != "navrzeni" or not auto.get("support_modes"):
                continue
            if STUDIO_TARGETS is not None and entry.tic not in STUDIO_TARGETS:
                continue
            rows.append({"tic": entry.tic, "cadence": entry.cadence, "cadence_s": review.secstr(entry.sec),
                         "pm_support_modes": ";".join(auto["support_modes"])})
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    with tmp.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=["tic", "cadence", "cadence_s", "pm_support_modes"])
        writer.writeheader()
        writer.writerows(rows)
    os.replace(tmp, path)
    print(f"[AUTO] Automatický seznam pro fit: {len(rows)} dvojic TIC/kadence -> {path}", flush=True)
    return len(rows)


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--root", type=Path, required=True, help="Kořen hotových výsledků, např. SEVER/analyza_usporna")
    p.add_argument("--out", type=Path, help="Výchozí ROOT/PM_grafy/revize; lze navázat existující běžnou ruční revizi")
    p.add_argument("--port", type=int, default=8772)
    p.add_argument("--no-open", action="store_true")
    p.add_argument("--jen-trideni", action="store_true", help="Aktualizovat návrhy a skončit bez serveru")
    p.add_argument("--automaticky-seznam", type=Path,
                   help="Automatický režim: zapsat návrhy (kategorie Navržené, s podporující skupinou módů) "
                        "přímo jako seznam pro fit, bez ručního potvrzení. Ruční revize zůstává beze změny.")
    p.add_argument("--min-segments", type=int, default=DEFAULTS["min_segments"])
    p.add_argument("--min-signal", type=float, default=DEFAULTS["min_signal"], help="Pracovní minimum 75. percentilu |reziduum/chyba| (3)")
    p.add_argument("--min-correlation", type=float, default=DEFAULTS["min_correlation"])
    args = p.parse_args(argv)
    root = args.root.expanduser().resolve()
    out = args.out.expanduser().resolve() if args.out else root/"PM_grafy/revize"
    if not root.is_dir():
        p.error("Kořen neexistuje: "+str(root))
    if root.is_relative_to(out) or out==root/"PM_grafy" or out.is_relative_to(root/"PM_grafy/kandidati"):
        p.error("Zvol samostatnou výstupní složku revize.")
    if not 0 <= args.port <= 65535 or args.min_segments < 6:
        p.error("Port musí být 0–65535 a min-segments alespoň 6.")
    if not math.isfinite(args.min_signal) or args.min_signal<=0 or not 0<args.min_correlation<1:
        p.error("Neplatná síla signálu nebo korelace.")
    cfg = dict(DEFAULTS, min_segments=args.min_segments,
               min_signal=args.min_signal, min_correlation=args.min_correlation)
    if out.exists() and not (out/"revize.sqlite3").is_file() and any(x.name!=".revize.lock" for x in out.iterdir()):
        p.error("Cílová složka obsahuje jiné soubory. Použij jiný --out.")
    review.HTML = build_html()
    print("Čtu již naměřené PM; nespouštím LS ani orbitální fity.", flush=True)
    with review.locked(out):
        items, issues = review.scan(root, out)
        if not items and not (out/"revize.sqlite3").is_file():
            raise ValueError("Nenalezené PM tabulky ani grafy. Ukaž --root na analyza_usporna.")
        app = SortedReview(root, out, items, cfg)
        try:
            for issue in issues:
                print("Upozornění: "+issue, file=sys.stderr)
            counts = Counter(a["category"] for a in app.automatic.values())
            for key, label in CATEGORIES.items():
                print(f"  {label}: {counts[key]}", flush=True)
            print("Ruční seznam pro fit: "+str(out/"kandidati_pro_fit.csv"), flush=True)
            if args.automaticky_seznam:
                write_automatic_list(app, args.automaticky_seznam.expanduser().resolve())
            if args.jen_trideni:
                return 0
            try:
                server = review.Server(args.port, app)
            except OSError as exc:
                if exc.errno!=errno.EADDRINUSE or not args.port:
                    raise
                server = review.Server(0, app)
            with server:
                print("Otevři "+server.url+"/ | Ukončení Ctrl+C; výběry jsou průběžně uložené.", flush=True)
                if not args.no_open:
                    timer = threading.Timer(.2, lambda: webbrowser.open(server.url+"/"))
                    timer.daemon = True
                    timer.start()
                try:
                    server.serve_forever(poll_interval=.25)
                except KeyboardInterrupt:
                    print("\nUkončeno. Spusť stejný příkaz pro pokračování.", flush=True)
        finally:
            with app.lock:
                app.db.close()
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit("\nPřerušeno. Potvrzené ruční volby zůstávají uložené.")
    except (ValueError, OSError, sqlite3.Error) as exc:
        sys.exit("Chyba: "+str(exc))
