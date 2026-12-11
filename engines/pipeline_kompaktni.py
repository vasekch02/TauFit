# Výpočetní kód z notebooku tess_pipeline_kompaktni.ipynb (dvě definiční buňky).

from __future__ import annotations

import csv
import os
import time
import io
import tempfile
from contextlib import nullcontext
import gc
import hashlib
import math
import shutil
from dataclasses import asdict, dataclass
import json
import re
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

import lightkurve as lk
import numpy as np
from astropy import units as u


# KOMPAKTNÍ BĚH: stitched.txt a tabulka hranic místo kopií segmentů.
# Pro další vzorek nastav LIST_FILE a vlastní BASE_OUTDIR.
PONECHAT_FITS_CACHE = False  # True ponechá běžnou stahovací cache Lightkurve.
LIST_FILE = "/media/vasek/Extreme Pro/diplomka/diplomka_nove_sesiti/dvojhvězda.txt"
BASE_OUTDIR = "/media/vasek/Extreme Pro/diplomka/diplomka_nove_sesiti/tess_batch_spoc_jih_KOMPAKTNI"
TARGET_LIMIT = None             # None = celý seznam; první ověření nech na 1 cíli
INVENTORY_ONLY = False       # True = pouze aktuální dostupnost v archivu
CADENCE_MODE = "all"         # "all", "200s", "2min", "10min", "both", "auto"
# all = 2min + 200s + 10min odděleně; both = původní 2min + 10min.
# auto zachovává pravidlo pro 2/10min; 200s použije, jen když obě chybějí.
MIN_SECTORS_2MIN = 3         # Pracovní pravidlo pro "auto"
MIN_SECTORS_10MIN = 3

# Adaptivní dělení.
SEGMENT_DAYS = 10.0          # Cílová délka; konkrétní délka se přizpůsobí bloku
MIN_SEGMENT_DAYS = 8.0
MAX_SEGMENT_DAYS = 14.0
MIN_COVERAGE = 0.90          # Podíl očekávaných bodů v celém zvoleném intervalu
MAX_GAP_DAYS = 0.50          # Větší mezera rozdělí blok; hranice sektoru vždy také
QUALITY_BITMASK = "default" # Použije se při zpracování FITS; chyby sigma se zachovají

# Délka segmentů podle družice/kadence. None = použije se SEGMENT_DAYS/MIN/MAX výše (TESS).
# Hodnoty jsou (cílová délka, minimum, maximum) ve dnech.
SEGMENT_DAYS_BY_GROUP = {"1765s": None, "59s": None}
# Alternativa: délka podle počtu bodů v segmentu, např. (5000, 4000, 7000).
# Převede se pro každou kadenci na dny: body * kadence. Má přednost před dny.
SEGMENT_POINTS = None

# False: pro dokončené stažení použiju uložený výběr a stitched.txt.
# True: zkontroluj také nové sektory/produkty v archivu; stejné uložené LC se využijí.
CHECK_ARCHIVE = False
SCHEMA_VERSION = "2.1"
SEGMENTATION_VERSION = "balanced-2026-09-30.1"


GROUPS = {"2min": ("SPOC", 120), "200s": ("TESS-SPOC", 200),
          "10min": ("TESS-SPOC", 600)}

# Kepler (2009–2013). Data téže hvězdy se ukládají do stejné složky TIC_… jako TESS,
# v podsložkách 1765s (long cadence) a 59s (short cadence), takže analýza, revize
# i společný orbitální fit fungují beze změny. Čas zůstává BTJD = BJD_TDB - 2457000;
# pro Kepler je proto záporný (přibližně -2300 až -800).
MISSION = "tess"             # "tess", "kepler", "both"
# Knihovna hvězd TauFitu: data hvězdy do TIC_…/<STAR_SUBDIR>/<kadence>, přehledy do SUMMARY_DIR.
STAR_SUBDIR = ""             # "" = původní TIC_…/<kadence>; "data" = knihovna hvězd
SUMMARY_DIR = None           # None = BASE_OUTDIR
KEPLER_CADENCE = "lc"        # "lc" = 29,4 min, "sc" = 58,8 s, "both"
# složka: (autor v MAST, exptime v archivu [s], uložená celočíselná kadence [s], skutečná kadence [s])
KEPLER_GROUPS = {"1765s": ("Kepler", 1800, 1765, 1765.4636), "59s": ("Kepler", 60, 59, 58.8488)}
# Sloupec "sector" pro Kepler: 1000 + 10*kvartál + měsíc (0 pro long cadence, 1–3 pro short).
KEPLER_SECTOR_BASE = 1000
SUMMARY_FIELDS = ["tic", "status", "chosen", "reason", "n_sectors_2min", "n_sectors_10min",
                  "n_usable_2min", "n_usable_10min", "sectors_2min", "sectors_10min",
                  "archive_baseline_2min_days", "archive_baseline_10min_days",
                  "n_segments_2min", "n_segments_10min", "error",
                  "n_points_2min", "n_accepted_points_2min", "retained_fraction_2min",
                  "n_points_10min", "n_accepted_points_10min", "retained_fraction_10min",
                  "n_sectors_200s", "n_usable_200s", "sectors_200s",
                  "archive_baseline_200s_days", "n_segments_200s",
                  "n_points_200s", "n_accepted_points_200s", "retained_fraction_200s", "kic"]
for _label in ("1765s", "59s"):
    SUMMARY_FIELDS += [f"n_sectors_{_label}", f"n_usable_{_label}", f"sectors_{_label}",
                       f"archive_baseline_{_label}_days", f"n_segments_{_label}", f"n_points_{_label}",
                       f"n_accepted_points_{_label}", f"retained_fraction_{_label}"]
SEGMENT_FIELDS = ["window", "block", "accepted", "reason", "filename", "cadence_s",
                  "planned_start_btjd_tdb", "planned_end_btjd_tdb", "planned_days",
                  "actual_start_btjd_tdb", "actual_end_btjd_tdb", "actual_span_days",
                  "n_points", "expected_points", "coverage_fraction", "max_gap_days", "sectors",
                  "source_start_index0", "source_stop_index0"]


def load_tic_list(path):
    tics, seen = [], set()
    with open(path, encoding="utf-8-sig") as stream:
        for number, raw in enumerate(stream, 1):
            line = raw.split("#", 1)[0].strip()
            if not line:
                continue
            match = re.fullmatch(r"(?:TIC\s*)?(\d+)", line, flags=re.I)
            if not match or int(match[1]) <= 0:
                raise ValueError(f"Neplatný TIC na řádku {number}: {line!r}")
            tic = int(match[1])
            if tic not in seen:
                tics.append(tic)
                seen.add(tic)
    if not tics:
        raise ValueError("Seznam TICů je prázdný.")
    return tics


def cell(row, key, default=None):
    try:
        value = row[key]
        return default if value is None or np.ma.is_masked(value) else value
    except (KeyError, IndexError):
        return default


def number(value):
    try:
        result = float(value)
        return result if np.isfinite(result) else None
    except (ValueError, TypeError):
        return None


def as_float(values):
    return np.ma.asarray(getattr(values, "value", values), dtype=float).filled(np.nan)


def save_json(path, content):
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(json.dumps(content, ensure_ascii=False, indent=2, allow_nan=False), encoding="utf-8")
    temporary.replace(path)


def retry_delays():
    """Prodlevy mezi opakováními při výpadku archivu (s); TAUFIT_RETRY_DELAYS="0,0" pro testy."""
    raw = os.environ.get("TAUFIT_RETRY_DELAYS")
    if raw is not None:
        return [float(x) for x in raw.split(",") if x.strip()]
    return [15.0, 60.0, 180.0]


def with_retry(action, what):
    """Archiv MAST občas krátce neodpovídá („Request failed…“). Zkusí to znovu s prodlevou.

    Opakuje jen síťové a serverové chyby; chyby obsahu (ValueError: nesouhlasí
    identita, kadence…) se neopakují, protože by dopadly stejně.
    """
    delays = retry_delays()
    for attempt in range(len(delays) + 1):
        try:
            return action()
        except (ValueError, KeyboardInterrupt):
            raise
        except Exception as exc:
            if attempt == len(delays):
                raise
            print(f"    Archiv neodpověděl ({what}): {str(exc).strip()[:120]} – zkusím znovu za {delays[attempt]:g} s "
                  f"({attempt + 1}/{len(delays)}).", flush=True)
            time.sleep(delays[attempt])


def group_spec(label):
    """Autor a uložená kadence pro TESS i Kepler podle názvu složky kadence."""
    if label in GROUPS:
        author, cadence = GROUPS[label]
        return dict(author=author, cadence=cadence, mission="TESS")
    author, _, cadence, true_cadence = KEPLER_GROUPS[label]
    return dict(author=author, cadence=cadence, mission="Kepler", true_cadence=true_cadence)


def kic_for_tic(tic):
    """KIC hvězdy podle katalogu TIC na MAST; None, pokud hvězda v poli Kepleru není."""
    from astroquery.mast import Catalogs
    table = Catalogs.query_criteria(catalog="Tic", ID=int(tic))
    for row in table:
        value = cell(row, "KIC")
        try:
            kic = int(str(value).strip())
        except (TypeError, ValueError):
            continue
        if kic > 0:
            return kic
    return None


def collect_kepler_groups(search, tic, kic):
    result = {label: dict(products=[], usable=[], ambiguous_sectors=[], excluded=[]) for label in KEPLER_GROUPS}
    if search is None or len(search) == 0:
        return result
    exptime_s = np.asarray(search.exptime.to_value("s"), dtype=float)
    authors = np.asarray(search.author).astype(str)
    for label, (author, archive_exptime, cadence, true_cadence) in KEPLER_GROUPS.items():
        by_quarter = defaultdict(list)
        for index in np.flatnonzero((authors == author) & np.isclose(exptime_s, archive_exptime, rtol=0.05)):
            row = search.table[int(index)]
            try:
                target = re.search(r"(\d+)", str(cell(row, "target_name", "")))
                if not target or int(target[1]) != kic:
                    raise ValueError("Nesouhlasí KIC v archivu")
                quarter = number(cell(row, "sequence_number"))
                if quarter is None:
                    found = re.search(r"Quarter\s*(\d+)", str(cell(row, "mission", "")), re.I)
                    quarter = float(found[1]) if found else None
                if quarter is None or not float(quarter).is_integer() or not 0 <= quarter <= 17:
                    raise ValueError("Chybí platný kvartál Kepleru")
                uri = str(cell(row, "dataURI", ""))
                if not uri:
                    raise ValueError("Chybí dataURI produktu")
                by_quarter[int(quarter)].append(dict(
                    index=int(index), tic=tic, kic=kic, mission="Kepler", quarter=int(quarter), author=author,
                    cadence_s=cadence, true_cadence_s=true_cadence, data_uri=uri,
                    filename=str(cell(row, "productFilename", "")),
                    t_min_mjd=number(cell(row, "t_min")), t_max_mjd=number(cell(row, "t_max"))))
            except (ValueError, TypeError) as exc:
                result[label]["excluded"].append(dict(index=int(index), error=str(exc)))
        for quarter, items in sorted(by_quarter.items()):
            unique = sorted({p["data_uri"]: p for p in items}.values(),
                            key=lambda p: (p["t_min_mjd"] if p["t_min_mjd"] is not None else math.inf, p["data_uri"]))
            short = label == "59s"
            for month, product in enumerate(unique, 1 if short else 0):
                product.update(month=month, sector=KEPLER_SECTOR_BASE + 10 * quarter + month)
            result[label]["products"].extend(unique)
            unclear = (len(unique) > 1 and not short) or (short and (len(unique) > 3 or any(
                p["t_min_mjd"] is None for p in unique)))
            if unclear:
                result[label]["ambiguous_sectors"].append(KEPLER_SECTOR_BASE + 10 * quarter)
            else:
                result[label]["usable"].extend(unique)
    return result


def choose_kepler_groups(groups):
    available = [label for label in KEPLER_GROUPS if groups.get(label, {}).get("usable")]
    wanted = {"lc": ["1765s"], "sc": ["59s"], "both": list(KEPLER_GROUPS)}[KEPLER_CADENCE]
    chosen = [label for label in wanted if label in available]
    names = {"1765s": "long cadence", "59s": "short cadence"}
    if chosen:
        return chosen, "Kepler: " + " a ".join(names[c] for c in chosen) + " (zpracováno odděleně)."
    return [], "Kepler: požadovaná kadence není v archivu."


def collect_groups(search, tic):
    result = {label: dict(products=[], usable=[], ambiguous_sectors=[], excluded=[]) for label in GROUPS}
    if len(search) == 0:
        return result
    exptime_s = search.exptime.to_value("s")
    for label, (author, cadence) in GROUPS.items():
        by_sector = defaultdict(dict)
        for index in np.flatnonzero((search.author == author) & (exptime_s == cadence)):
            row = search.table[int(index)]
            try:
                target_id = int(str(cell(row, "target_name", "")).removeprefix("TIC "))
                sector_float = number(cell(row, "sequence_number"))
                if target_id != tic or sector_float is None or not sector_float.is_integer() or sector_float <= 0:
                    raise ValueError("Nesouhlasí TIC nebo chybí platný sektor")
                uri = str(cell(row, "dataURI", ""))
                if not uri:
                    raise ValueError("Chybí dataURI produktu")
                product = dict(index=int(index), tic=tic, sector=int(sector_float), author=author,
                               cadence_s=cadence, data_uri=uri, filename=str(cell(row, "productFilename", "")),
                               t_min_mjd=number(cell(row, "t_min")), t_max_mjd=number(cell(row, "t_max")))
                by_sector[product["sector"]].setdefault(uri, product)
            except (ValueError, TypeError) as exc:
                result[label]["excluded"].append(dict(index=int(index), error=str(exc)))
        for sector, versions in sorted(by_sector.items()):
            result[label]["products"].extend(versions.values())
            if len(versions) == 1:
                result[label]["usable"].extend(versions.values())
            else:
                result[label]["ambiguous_sectors"].append(sector)
    return result


def availability_info(group):
    products = group["products"]
    sectors = sorted({p["sector"] for p in products})
    intervals = [(p["t_min_mjd"], p["t_max_mjd"]) for p in products
                 if p["t_min_mjd"] is not None and p["t_max_mjd"] is not None and p["t_max_mjd"] > p["t_min_mjd"]]
    baseline = max(b for a, b in intervals) - min(a for a, b in intervals) if intervals else None
    return dict(n_sectors=len(sectors), n_usable=len(group["usable"]),
                sectors=" ".join(map(str, sectors)), baseline_days=baseline)


def choose_groups(groups, mode=None):
    mode = CADENCE_MODE if mode is None else mode
    available = [label for label in GROUPS if groups[label]["usable"]]
    if mode == "all":
        return available, "Všechny dostupné kadence (2min, 200s, 10min) se zpracují odděleně."
    if mode == "both":
        return [label for label in ("2min", "10min") if label in available], (
            "Původní dvojice 2min a 10min se zpracuje odděleně; 200s zahrne volba all.")
    if mode in GROUPS:
        return ([mode] if mode in available else []), f"Výslovně zvolená kadence {mode}."
    if mode != "auto":
        raise ValueError("Neplatný CADENCE_MODE")
    # Původní heuristika zůstává zachována; nepovažuje se za vědecké optimum.
    n2, n10 = (len(groups[label]["usable"]) for label in ("2min", "10min"))
    if n2 >= MIN_SECTORS_2MIN:
        return ["2min"], f"Pracovní pravidlo: alespoň {MIN_SECTORS_2MIN} jednoznačných 2min sektorů."
    if n10 >= MIN_SECTORS_10MIN and n10 > n2:
        return ["10min"], "Pracovní pravidlo: málo 2min sektorů, dostatek a více 10min sektorů."
    if n2:
        return ["2min"], "Zbývající dostupná 2min data."
    if n10:
        return ["10min"], "Dostupná 10min data podle původního pravidla auto."
    if "200s" in available:
        return ["200s"], "2min ani 10min nejsou dostupné; použiji 200s data."
    return [], "Žádné jednoznačné požadované produkty."


def clean_sector(lc, product):
    tic, sector, cadence = product["tic"], product["sector"], product["cadence_s"]
    kepler = product.get("mission") == "Kepler"
    if kepler:
        if (int(lc.meta.get("KEPLERID", lc.meta.get("TARGETID", -1))) != product["kic"]
                or int(lc.meta.get("QUARTER", -1)) != product["quarter"]):
            raise ValueError("Identita cíle nebo kvartálu v FITS Kepleru neodpovídá výběru.")
    elif int(lc.meta.get("TICID", lc.meta.get("TARGETID", -1))) != tic or int(lc.meta.get("SECTOR", -1)) != sector:
        raise ValueError("Identita cíle nebo sektoru v FITS neodpovídá výběru.")
    tdb = lc.time.tdb
    time = as_float((tdb.jd1 - 2457000.0) + tdb.jd2)
    native_dt = np.diff(np.unique(time[np.isfinite(time)])) * 86400
    timedel = number(lc.meta.get("TIMEDEL"))
    expected = product.get("true_cadence_s", cadence)
    if timedel is not None:
        if not np.isclose(timedel * 86400, expected, rtol=0, atol=0.5 if kepler else 0.1):
            raise ValueError(f"Nesouhlasí TIMEDEL: očekáváno {expected:g} sekund.")
    elif not len(native_dt) or not np.isclose(np.median(native_dt), expected, rtol=0.01, atol=0.1):
        raise ValueError("Kadenci nelze potvrdit z časů; v FITS chybí TIMEDEL.")
    flux = as_float(lc["pdcsap_flux"].to(u.electron / u.s))
    err = as_float(lc["pdcsap_flux_err"].to(u.electron / u.s))
    quality = as_float(lc["quality"])
    quality_finite = np.isfinite(quality)
    quality_int = np.where(quality_finite, quality, 0).astype(np.int64)
    flags = lk.utils.KeplerQualityFlags if kepler else lk.utils.TessQualityFlags
    good_quality = quality_finite & flags.create_quality_mask(quality_int, QUALITY_BITMASK)
    good = good_quality & np.isfinite(time) & np.isfinite(flux) & np.isfinite(err) & (err > 0)
    base = np.column_stack((time[good], flux[good], err[good], quality[good]))
    base = base[np.argsort(base[:, 0], kind="stable")]
    n_before_dedup = len(base)
    if len(base):
        for i in np.flatnonzero(np.diff(base[:, 0]) == 0):
            if not np.array_equal(base[i], base[i + 1]):
                raise ValueError("Stejný čas obsahuje rozdílná měření; sektor vyžaduje kontrolu.")
        base = base[np.r_[True, np.diff(base[:, 0]) > 0]]
    if len(base) < 3:
        raise ValueError("Po filtraci nezůstala alespoň 3 měření.")
    median_flux = float(np.median(base[:, 1]))
    if not np.isfinite(median_flux) or median_flux <= 0:
        raise ValueError("Neplatný/nekladný medián PDCSAP; zkontroluj také SAP.")
    data = np.column_stack((base[:, 0], base[:, 1:3] / median_flux,
                            np.full(len(base), sector), np.full(len(base), cadence), base[:, 3]))
    meta = dict(**product, n_input=len(lc), n_used=len(data), n_quality_rejected=int((~good_quality).sum()),
                n_invalid_rejected=int((good_quality & ~good).sum()),
                n_duplicates_removed=n_before_dedup - len(base), normalization_median_e_per_s=median_flux,
                actual_first_btjd_tdb=float(data[0, 0]), actual_last_btjd_tdb=float(data[-1, 0]),
                source_meta={k: str(lc.meta[k]) for k in ("FILENAME", "AUTHOR", "PROCVER", "DATA_REL", "CROWDSAP", "FLFRCSAP",
                                                        "QUARTER", "SEASON", "KEPLERID", "CHANNEL") if k in lc.meta})
    return data, meta


def join_sectors(pieces, cadence):
    ordered = sorted(pieces, key=lambda data: data[0, 0])
    for data in ordered:
        if not np.all(data[:, 4] == cadence) or np.any(np.diff(data[:, 0]) <= 0):
            raise ValueError("Smíchaná kadence nebo neseřazené/duplicitní časy.")
    for a, b in zip(ordered[:-1], ordered[1:]):
        if b[0, 0] - a[-1, 0] < 0.5 * cadence / 86400:
            raise ValueError("Sektory se časově překrývají; nelze je automaticky sloučit.")
    return np.concatenate(ordered)


@dataclass(frozen=True)
class Settings:
    target_days: float = 10.0
    min_days: float = 8.0
    max_days: float = 14.0
    min_coverage: float = 0.90
    max_gap_days: float = 0.50

    def validate(self):
        if not all(math.isfinite(x) for x in asdict(self).values()):
            raise ValueError("Nastaveni musi obsahovat konecna cisla.")
        if not 0 < self.min_days <= self.target_days <= self.max_days:
            raise ValueError("Vyžaduji 0 < min-days <= target-days <= max-days.")
        if not 0 < self.min_coverage <= 1 or self.max_gap_days <= 0:
            raise ValueError("Pokryti musi byt v (0, 1] a max-gap-days kladne.")


def candidate_records(data, left, right, boundaries, settings, cadence):
    """Intervaly jsou [zacatek, konec); indexy zdroje jsou od nuly."""
    time = data[:, 0]
    dt = cadence / 86400.0
    inner = np.searchsorted(time, boundaries[1:-1], side="left")
    indices = np.r_[left, np.clip(inner, left, right), right].astype(int)
    records = []
    for j, (start, stop) in enumerate(zip(indices[:-1], indices[1:])):
        n = int(stop - start)
        duration = float(boundaries[j + 1] - boundaries[j])
        # expected_points pocita celou zvolenou delku, vcetne vnitrnich mezer.
        expected = max(1, int(math.ceil(duration / dt)))
        coverage = n / expected
        span = float(time[stop - 1] - time[start]) if n else 0.0
        max_gap = float(np.diff(time[start:stop]).max(initial=0.0))
        reasons = []
        if n < 2:
            reasons.append("malo_bodu")
        # +dt zahrnuje jednu kadenci: pravidelny 8denni usek ma casovy
        # rozdil posledniho a prvniho bodu 8 dni minus jedna kadence.
        if not n or span + dt < settings.min_days - 1e-9:
            reasons.append("kratky_usek")
        if duration > settings.max_days + 1e-9:
            reasons.append("prilis_dlouhy_usek")
        if coverage < settings.min_coverage:
            reasons.append("nizke_pokryti")
        if max_gap > settings.max_gap_days + 1e-9:
            reasons.append("velka_mezera")
        records.append(dict(
            window=0, block=0, accepted=not reasons, reason=";".join(reasons),
            filename="", cadence_s=cadence,
            planned_start_btjd_tdb=float(boundaries[j]),
            planned_end_btjd_tdb=float(boundaries[j + 1]), planned_days=duration,
            actual_start_btjd_tdb=float(time[start]) if n else None,
            actual_end_btjd_tdb=float(time[stop - 1]) if n else None,
            actual_span_days=span, n_points=n, expected_points=expected,
            coverage_fraction=coverage, max_gap_days=max_gap,
            sectors=str(int(data[left, 3])),
            source_start_index0=int(start), source_stop_index0=int(stop),
        ))
    return records


def segment_data(data, cadence, settings):
    """Rovnomerne rozdeleni kazdeho bloku, bez nahodneho jitteru.

    Z moznych poctu intervalu vybere rozdeleni s nejvice prijatymi body,
    pri shode s delkou nejbliz cilove. Nejde o globalni optimalizaci hranic.
    Rozdeleni zavisi pouze na casech a sektorech, nikoli na hodnotach toku.
    """
    settings.validate()
    time = data[:, 0]
    dt = cadence / 86400.0
    split = (np.diff(time) > settings.max_gap_days) | (np.diff(data[:, 3]) != 0)
    edges = np.r_[0, np.flatnonzero(split) + 1, len(data)]
    records = []
    for block, (left, right) in enumerate(zip(edges[:-1], edges[1:]), 1):
        start, end = float(time[left]), float(time[right - 1] + dt)
        duration = end - start
        n_min = max(1, int(math.ceil(duration / settings.max_days)))
        n_max = int(math.floor(duration / settings.min_days))
        choices = []
        for n in range(n_min, n_max + 1):
            boundaries = np.linspace(start, end, n + 1)
            trial = candidate_records(data, left, right, boundaries, settings, cadence)
            kept = sum(r["n_points"] for r in trial if r["accepted"])
            choices.append((kept, -abs(duration / n - settings.target_days), -n, trial))
        if choices:
            selected = max(choices, key=lambda item: item[:3])[3]
        else:
            # Napr. 15 d nelze pokryt disjunktnimi intervaly delky 8--14 d.
            # Zachova se nejdrive 14 d; kratky zbytek se eviduje, nezahladi.
            boundaries = np.r_[start, np.arange(start + settings.max_days, end,
                                                 settings.max_days), end]
            selected = candidate_records(data, left, right, boundaries, settings, cadence)
        for record in selected:
            record["window"] = len(records) + 1
            record["block"] = block
            if record["accepted"]:
                record["filename"] = f"segment_{record['window']:04d}.txt"
            records.append(record)
    if sum(r["n_points"] for r in records) != len(data):
        raise RuntimeError("Nesouhlasi soucet rozdelenych bodu.")
    return records


def summarize(data, records):
    accepted = [r for r in records if r["accepted"]]
    rejected = [r for r in records if not r["accepted"]]
    kept = sum(r["n_points"] for r in accepted)
    reasons = {}
    for r in rejected:
        key = r["reason"]
        bucket = reasons.setdefault(key, dict(windows=0, n_points=0))
        bucket["windows"] += 1
        bucket["n_points"] += r["n_points"]
    sector_counts = []
    sectors, totals = np.unique(data[:, 3].astype(int), return_counts=True)
    for sector, total in zip(sectors, totals):
        saved = sum(r["n_points"] for r in accepted if r["sectors"] == str(sector))
        sector_counts.append(dict(sector=int(sector), input_points=int(total),
                                  accepted_points=saved, retained_fraction=saved / int(total)))
    return dict(
        input_points=len(data), accepted_points=kept, rejected_points=len(data) - kept,
        retained_fraction=kept / len(data), n_blocks=max(r["block"] for r in records),
        n_segments=len(accepted), n_rejected_windows=len(rejected),
        input_sectors=len(sectors), accepted_sectors=sum(s["accepted_points"] > 0 for s in sector_counts),
        min_actual_span_days=min((r["actual_span_days"] for r in accepted), default=None),
        max_actual_span_days=max((r["actual_span_days"] for r in accepted), default=None),
        min_coverage=min((r["coverage_fraction"] for r in accepted), default=None),
        max_internal_gap_days=max((r["max_gap_days"] for r in accepted), default=None),
        rejected_reason_combinations=reasons, sectors=sector_counts,
    )


def file_sha256(path):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


CADENCE_LABELS = {120: "2min", 200: "200s", 600: "10min", 1765: "1765s", 59: "59s"}


def segmentation_settings(cadence=None):
    """Nastavení segmentace pro danou kadenci.

    Výchozí TESS hodnoty dávají stejný podpis segmentace jako dřívější verze,
    takže už segmentovaná data se zbytečně nepřepočítávají.
    """
    target, low, high = SEGMENT_DAYS, MIN_SEGMENT_DAYS, MAX_SEGMENT_DAYS
    if cadence is not None:
        if SEGMENT_POINTS is not None:
            day = float(cadence) / 86400
            target, low, high = (n * day for n in SEGMENT_POINTS)
        elif SEGMENT_DAYS_BY_GROUP.get(CADENCE_LABELS.get(int(cadence))):
            target, low, high = SEGMENT_DAYS_BY_GROUP[CADENCE_LABELS[int(cadence)]]
    return Settings(float(target), float(low), float(high), MIN_COVERAGE, MAX_GAP_DAYS)


def read_json(path):
    with path.open(encoding="utf-8-sig") as stream:
        return json.load(stream)


def validate_stitched(data, cadence):
    if data.ndim != 2 or data.shape[1] != 6 or len(data) < 1:
        raise ValueError("stitched.txt musí mít šest sloupců a alespoň jeden řádek.")
    if not np.isfinite(data).all() or np.any(data[:, 2] <= 0):
        raise ValueError("Neplatný čas/tok nebo nekladná chyba měření v stitched.txt.")
    if np.any(np.diff(data[:, 0]) <= 0) or not np.all(data[:, 4] == cadence):
        raise ValueError("stitched.txt musí mít rostoucí časy a jedinou správnou kadenci.")
    if np.any(data[:, 3:] != np.floor(data[:, 3:])) or np.any(data[:, 3] <= 0) or np.any(data[:, 5] < 0):
        raise ValueError("Neplatný sektor, kadence nebo QUALITY v stitched.txt.")


def product_keys(products):
    return {(int(p["sector"]), str(p["data_uri"])) for p in products}


def load_cached_group(products, tic, label, outdir):
    """Uzná pouze kompletní data stejných produktů a stejné volby quality masky."""
    path = outdir / "stitched.txt"
    meta_path = outdir / "metadata.json"
    if not path.is_file() or not meta_path.is_file():
        return None
    try:
        meta = read_json(meta_path)
        spec = group_spec(label)
        author, cadence = spec["author"], spec["cadence"]
        if (int(meta.get("tic", -1)) != tic or meta.get("author") != author
                or int(meta.get("cadence_s", -1)) != cadence
                or not meta.get("download_complete", meta.get("complete", False))
                or meta.get("quality_bitmask") != QUALITY_BITMASK
                or meta.get("failures")
                or product_keys(meta.get("sources", [])) != product_keys(products)):
            return None
        if not products:
            return None
        data = np.loadtxt(path, comments="#", ndmin=2)
        validate_stitched(data, cadence)
        if set(data[:, 3].astype(int)) != {int(p["sector"]) for p in products}:
            return None
        return data, meta, file_sha256(path)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        print(f"    {label}: uložená data nelze potvrdit ({exc}); zkusím zdrojové produkty.", flush=True)
        return None


def export_signature(source_sha256, cadence=None):
    content = dict(algorithm=SEGMENTATION_VERSION, settings=asdict(segmentation_settings(cadence)),
                   split_at_sector_boundaries=True, jitter_days=0,
                   source_sha256=source_sha256, exports="stitched_plus_segment_index_v1")
    encoded = json.dumps(content, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(encoded).hexdigest()


def exports_current(outdir, meta, signature):
    """Pouhá existence vyber.json nebo jednoho segmentu neznamená dokončený běh."""
    try:
        if meta.get("segmentation_signature") != signature or meta.get("status") not in ("exported", "no_accepted_segments"):
            return False
        files = meta.get("segment_files")
        if files is None or len(files) != meta.get("n_segments"):
            return False
        if meta.get("segment_storage") != "stitched-index-v1":
            return False
        names = {f["name"] for f in files}
        if len(names) != len(files) or any(not re.fullmatch(r"segment_\d+\.txt", name) for name in names):
            return False
        if any(not re.fullmatch(r"[0-9a-f]{64}", f["sha256_s_chybami"]) for f in files):
            return False
        return file_sha256(outdir / "segmenty.csv") == meta.get("segment_table_sha256")
    except (OSError, ValueError, TypeError, KeyError):
        return False


def export_segments(data, tic, cadence, outdir, metadata, previous_metadata, source_sha256):
    """Uloží jen aktuální index segmentů a metadata, bez historie a kopií dat."""
    if any((outdir / name).exists() for name in ("period04", "s_chybami")):
        raise ValueError("Složka obsahuje původní kopie segmentů. Nastav nový BASE_OUTDIR pro kompaktní postup; původní data se nemění.")
    signature = export_signature(source_sha256, cadence)
    if exports_current(outdir, metadata, signature):
        print(f"    {cadence}s: segmentace už odpovídá nastavení ({metadata['n_segments']} segmentů).", flush=True)
        return metadata
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S_%fZ")
    stage = outdir / ("priprava_segmentace_" + stamp)
    stage.mkdir()
    files, records = [], []
    metadata = dict(metadata)
    metadata.pop("export_error", None)
    try:
        with (stage / "segmenty.csv").open("w", newline="", encoding="utf-8-sig") as stream:
            writer = csv.DictWriter(stream, fieldnames=SEGMENT_FIELDS)
            writer.writeheader()
            for record, segment in iter_segments(data, tic, cadence):
                records.append(record)
                if record["accepted"]:
                    name = record["filename"]
                    # Reproduce the exact weighted segment bytes, without writing them.
                    text = io.StringIO()
                    np.savetxt(text, segment[:, :3], delimiter="\t", fmt=["%.10f", "%.12e", "%.12e"])
                    files.append(dict(name=name, n_points=len(segment),
                                      sha256_s_chybami=hashlib.sha256(text.getvalue().encode("utf-8")).hexdigest()))
                writer.writerow(record)
        if sum(r["n_points"] for r in records) != len(data):
            raise RuntimeError("Nesouhlasí součet segmentovaných měření.")
        kept = sum(r["n_points"] for r in records if r["accepted"])
        summary = summarize(data, records)
        metadata.update(
            n_segments=len(files), n_rejected_windows=sum(not r["accepted"] for r in records),
            n_points=len(data), n_accepted_points=kept, n_rejected_points=len(data) - kept,
            retained_fraction=kept / len(data), segmentation_summary=summary,
            actual_first_btjd_tdb=float(data[0, 0]), actual_last_btjd_tdb=float(data[-1, 0]),
            actual_baseline_days=float(data[-1, 0] - data[0, 0]),
            sampled_days_equivalent=len(data) * cadence / 86400,
            segmentation_settings=asdict(segmentation_settings(cadence)),
            segmentation_version=SEGMENTATION_VERSION, segmentation_signature=signature,
            source_sha256=source_sha256, segment_files=files, segment_storage="stitched-index-v1",
            segment_table_sha256=file_sha256(stage / "segmenty.csv"),
            segmented_utc=datetime.now(timezone.utc).isoformat(),
            split_at_sector_boundaries=True, jitter_days=0,
            coverage_definition="n_points / ceil(planned_days / (cadence_s / 86400))",
            minimum_duration_definition="last_time - first_time + cadence_s / 86400",
            third_column_s_chybami="measurement error sigma, same units as normalized flux",
            status="exported" if files else "no_accepted_segments")
        save_json(stage / "metadata.json", metadata)
        (stage / "segmenty.csv").replace(outdir / "segmenty.csv")
        (stage / "metadata.json").replace(outdir / "metadata.json")
        stage.rmdir()
        print(f"    {cadence}s: uloženo {len(files)} segmentů; využito {kept:,}/{len(data):,} bodů "
              f"({100 * kept / len(data):.2f} %), odmítnuto {metadata['n_rejected_windows']} úseků.", flush=True)
        return metadata
    finally:
        shutil.rmtree(stage, ignore_errors=True)


def save_overview(path, rows, fieldnames):
    temporary = path.with_name(path.name + ".tmp")
    with temporary.open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows[tic] for tic in sorted(rows))
    temporary.replace(path)


def iter_segments(data, tic, cadence):
    if len(data) == 0:
        return
    validate_stitched(data, cadence)
    settings = segmentation_settings(cadence)
    for record in segment_data(data, cadence, settings):
        yield record, data[record["source_start_index0"]:record["source_stop_index0"]]


def process_group(search, products, tic, label, outdir, cached=None):
    spec = group_spec(label)
    author, cadence = spec["author"], spec["cadence"]
    outdir.mkdir(parents=True, exist_ok=True)
    previous_metadata = None
    if (outdir / "metadata.json").is_file():
        try:
            previous_metadata = read_json(outdir / "metadata.json")
        except (OSError, ValueError):
            pass
    cached = cached if cached is not None else load_cached_group(products, tic, label, outdir)
    if cached is not None:
        data, metadata, source_hash = cached
        print(f"    {label}: používám existující stitched.txt ({len(data):,} bodů).", flush=True)
        return export_segments(data, tic, cadence, outdir, metadata, previous_metadata, source_hash)
    if search is None:
        raise RuntimeError("Chybí platná uložená data i aktuální výběr produktů z archivu.")
    pieces, sources, failures = [], [], []
    for product in products:
        try:
            part = (f"kvartál Q{product['quarter']}" + (f" měsíc {product['month']}" if product.get("month") else "")
                    if spec["mission"] == "Kepler" else f"sektor {product['sector']}")
            print(f"    {label}: stahuji/načítám {part}", flush=True)
            # Only this product is in the temporary download directory. A kept cache stays
            # next to the data (e.g. on the external disk), not in the home folder.
            if PONECHAT_FITS_CACHE:
                cache_dir = Path(BASE_OUTDIR).expanduser().resolve() / ".fits_cache"
                cache_dir.mkdir(parents=True, exist_ok=True)
                context = nullcontext(str(cache_dir))
            else:
                context = tempfile.TemporaryDirectory(dir=outdir, prefix="docasne_fits_")
            with context as download_dir:
                opts = {"download_dir": download_dir}
                lc = with_retry(lambda: search[product["index"]].download(quality_bitmask="none", flux_column="pdcsap_flux", **opts),
                                f"stažení {label}")
                if lc is None:
                    raise RuntimeError("download() nevrátil světelnou křivku.")
                data, meta = clean_sector(lc, product)
                del lc
            pieces.append(data)
            sources.append(meta)
        except Exception as exc:
            failures.append(dict(sector=product["sector"], data_uri=product["data_uri"], error=str(exc)))
            print(f"    CHYBA sektoru {product['sector']}: {exc}", flush=True)
    metadata = dict(tic=tic, author=author, cadence_s=cadence, sources=sources, failures=failures, mission=spec["mission"],
                    **({"kic": products[0]["kic"], "true_cadence_s": spec["true_cadence"]} if spec["mission"] == "Kepler" and products else {}),
                    quality_bitmask=QUALITY_BITMASK, time="BTJD = BJD_TDB - 2457000", flux="relative intensity",
                    planned_sectors=len(products), downloaded_sectors=len(sources),
                    complete=not failures, download_complete=not failures,
                    n_segments=0, status="no_usable_data", cleaning_lightkurve_version=lk.__version__)
    if not pieces:
        save_json(outdir / "chyba_stahovani.json", metadata)
        return metadata
    data = join_sectors(pieces, cadence)
    del pieces
    validate_stitched(data, cadence)
    stitched_path = outdir / "stitched.txt"
    temporary = outdir / "stitched.txt.tmp"
    np.savetxt(temporary, data, delimiter="\t",
               header="time_btjd_tdb\tnorm_flux\tnorm_flux_err\tsector\tcadence_s\tquality",
               fmt=["%.10f", "%.12e", "%.12e", "%d", "%d", "%d"])
    temporary.replace(stitched_path)
    # Segmentujeme kanonickou uloženou přesnost, tedy stejně při prvním i dalším běhu.
    data = np.loadtxt(stitched_path, comments="#", ndmin=2)
    source_hash = file_sha256(stitched_path)
    metadata.update(status="data_ready", source_sha256=source_hash)
    save_json(outdir / "metadata.json", metadata)
    return export_segments(data, tic, cadence, outdir, metadata, previous_metadata, source_hash)


def process_target(tic, run_dir):
    outdir = run_dir / f"TIC_{tic}"
    if STAR_SUBDIR:
        outdir = outdir / STAR_SUBDIR
        linked = sorted(c.name for c in outdir.iterdir() if (c / "odkaz.json").is_file()) if outdir.is_dir() else []
        if linked:   # knihovna: data jsou odkaz na starší projekt, do kterého se nikdy nezapisuje
            print(f"TIC {tic}: data se čtou ze staršího projektu ({', '.join(linked)}), stahování přeskočeno.", flush=True)
            return dict(tic=tic, status="ok", chosen=" ".join(linked), reason="data ze staršího projektu (odkaz)")
    outdir.mkdir(exist_ok=True, parents=True)
    rows = []
    if MISSION in ("tess", "both"):
        rows.append(process_tess(tic, outdir))
    if MISSION in ("kepler", "both"):
        rows.append(process_kepler(tic, outdir))
    return merge_rows(tic, rows)


def merge_rows(tic, rows):
    if len(rows) == 1:
        return rows[0]
    merged = dict(tic=tic)
    for row in rows:
        merged.update({k: v for k, v in row.items() if k not in ("status", "chosen", "reason", "error")})
    statuses = [r.get("status", "") for r in rows]
    merged["status"] = next((s for s in ("error", "needs_review", "ok", "inventory_only") if s in statuses), "no_data")
    merged["chosen"] = " ".join(r["chosen"] for r in rows if r.get("chosen"))
    merged["reason"] = " | ".join(r["reason"] for r in rows if r.get("reason"))
    errors = "; ".join(r["error"] for r in rows if r.get("error"))
    if errors:
        merged["error"] = errors
    return merged


def process_kepler(tic, outdir):
    """Kepler pro stejný TIC: dotaz TIC→KIC, výběr kvartálů, stažení a segmentace."""
    selection_path = outdir / "vyber_kepler.json"
    groups, search, cached, kic, previous = None, None, {}, None, {}
    if not CHECK_ARCHIVE and not INVENTORY_ONLY and selection_path.is_file():
        try:
            previous = read_json(selection_path)
            if int(previous["tic"]) != tic:
                raise ValueError("Nesouhlasí TIC v uloženém výběru Kepleru.")
            candidate_groups, kic = previous["groups"], (previous.get("kic") or None)
            chosen_before, _ = choose_kepler_groups(candidate_groups)
            if kic is None and previous.get("kic_checked"):
                groups = candidate_groups
            elif chosen_before:
                for label in chosen_before:
                    cached[label] = load_cached_group(candidate_groups[label]["usable"], tic, label, outdir / label)
                if all(cached[label] is not None for label in chosen_before):
                    groups = candidate_groups
                    print("  Kepler: používám uložený výběr a kompletní data.", flush=True)
        except (OSError, ValueError, KeyError, TypeError):
            groups = None
    if groups is None:
        cached = {}
        kic = with_retry(lambda: kic_for_tic(tic), "katalog TIC")
        if kic is None:
            print("  Kepler: hvězda nemá KIC (není v poli Kepleru).", flush=True)
            groups = collect_kepler_groups(None, tic, None)
        else:
            print(f"  Kepler: KIC {kic}", flush=True)
            search = with_retry(lambda: lk.search_lightcurve(f"KIC {kic}", mission="Kepler", author="Kepler"), "hledání Kepler")
            groups = collect_kepler_groups(search, tic, kic)
    row = dict(tic=tic, kic=kic or "", status="no_data", chosen="", reason="",
               **{f"n_segments_{label}": 0 for label in KEPLER_GROUPS})
    for label, group in groups.items():
        info = availability_info(group)
        row.update({f"n_sectors_{label}": info["n_sectors"], f"n_usable_{label}": info["n_usable"],
                    f"sectors_{label}": info["sectors"], f"archive_baseline_{label}_days": info["baseline_days"]})
        if kic is not None:
            print(f"  Kepler {label}: {info['n_sectors']} kvartálů/měsíců, {info['n_usable']} jednoznačných", flush=True)
    chosen, reason = choose_kepler_groups(groups) if kic is not None else ([], "Kepler: hvězda nemá KIC.")
    row.update(chosen=" ".join(chosen), reason=reason)
    save_json(selection_path, dict(**row, groups=groups, kic_checked=True,
                                   archive_checked_utc=(datetime.now(timezone.utc).isoformat() if search is not None or kic is None
                                                        else previous.get("archive_checked_utc")),
                                   selection_reused=search is None and kic is not None))
    flagged = any(g["ambiguous_sectors"] or g["excluded"] for g in groups.values())
    if INVENTORY_ONLY or not chosen:
        row["status"] = "needs_review" if flagged else ("inventory_only" if INVENTORY_ONLY else "no_data")
        return row
    print(f"  Výběr: {', '.join(chosen)} — {reason}", flush=True)
    row["status"] = "needs_review" if flagged else "ok"
    problems = []
    for label in chosen:
        try:
            result = process_group(search, groups[label]["usable"], tic, label, outdir / label, cached.get(label))
            row[f"n_segments_{label}"] = result["n_segments"]
            row[f"n_points_{label}"] = result.get("n_points", 0)
            row[f"n_accepted_points_{label}"] = result.get("n_accepted_points", 0)
            row[f"retained_fraction_{label}"] = result.get("retained_fraction", 0)
            if not result["complete"] or result["status"] != "exported":
                problems.append(f"{label}: {result['status']}, chyby kvartálů: {len(result['failures'])}")
        except Exception as exc:
            problems.append(f"{label}: {exc}")
    if problems:
        row.update(status="needs_review", error="; ".join(problems))
    return row


def process_tess(tic, outdir):
    groups, search, cached = None, None, {}
    selection_path = outdir / "vyber.json"
    if not CHECK_ARCHIVE and not INVENTORY_ONLY and selection_path.is_file():
        try:
            previous = read_json(selection_path)
            if int(previous["tic"]) != tic:
                raise ValueError("Nesouhlasí TIC v uloženém výběru.")
            candidate_groups = previous["groups"]
            if not set(GROUPS).issubset(candidate_groups):
                print("  Uložený výběr neobsahuje všechny kadence; ověřím dostupnost i pro 200s.", flush=True)
                raise ValueError("Je třeba doplnit přehled kadencí z archivu.")
            previous_chosen, _ = choose_groups(candidate_groups)
            if previous_chosen:
                for label in previous_chosen:
                    cached[label] = load_cached_group(candidate_groups[label]["usable"], tic, label, outdir / label)
                if all(cached[label] is not None for label in previous_chosen):
                    groups = candidate_groups
                    print("  Používám uložený výběr a kompletní data; nové sektory nyní neověřuji.", flush=True)
        except (OSError, ValueError, KeyError, TypeError):
            groups = None
    if groups is None:
        cached = {}
        search = with_retry(lambda: lk.search_lightcurve(f"TIC {tic}", mission="TESS", author=("SPOC", "TESS-SPOC")), "hledání TESS")
        groups = collect_groups(search, tic)
    row = dict(tic=tic, status="no_data", chosen="", reason="",
               **{f"n_segments_{label}": 0 for label in GROUPS})
    for label, group in groups.items():
        info = availability_info(group)
        row.update({f"n_sectors_{label}": info["n_sectors"], f"n_usable_{label}": info["n_usable"],
                    f"sectors_{label}": info["sectors"], f"archive_baseline_{label}_days": info["baseline_days"]})
        print(f"  {label}: {info['n_sectors']} unikátních sektorů, {info['n_usable']} jednoznačných", flush=True)
    chosen, reason = choose_groups(groups)
    row.update(chosen=" ".join(chosen), reason=reason)
    selection = dict(**row, groups=groups,
                     archive_checked_utc=(datetime.now(timezone.utc).isoformat() if search is not None
                                          else previous.get("archive_checked_utc")),
                     selection_reused=search is None)
    save_json(selection_path, selection)
    flagged = any(g["ambiguous_sectors"] or g["excluded"] for g in groups.values())
    if INVENTORY_ONLY or not chosen:
        row["status"] = "needs_review" if flagged else ("inventory_only" if INVENTORY_ONLY else "no_data")
        return row
    print(f"  Výběr: {', '.join(chosen)} — {reason}", flush=True)
    row["status"] = "needs_review" if flagged else "ok"
    problems = []
    for label in chosen:
        try:
            result = process_group(search, groups[label]["usable"], tic, label, outdir / label, cached.get(label))
            row[f"n_segments_{label}"] = result["n_segments"]
            row[f"n_points_{label}"] = result.get("n_points", 0)
            row[f"n_accepted_points_{label}"] = result.get("n_accepted_points", 0)
            row[f"retained_fraction_{label}"] = result.get("retained_fraction", 0)
            if not result["complete"] or result["status"] != "exported":
                problems.append(f"{label}: {result['status']}, chyby sektorů: {len(result['failures'])}")
        except Exception as exc:
            problems.append(f"{label}: {exc}")
    if problems:
        row.update(status="needs_review", error="; ".join(problems))
    return row


def validate_settings():
    if CADENCE_MODE not in ("auto", "all", "both", *GROUPS):
        raise ValueError("CADENCE_MODE musí být all, 200s, 2min, 10min, both nebo auto.")
    if TARGET_LIMIT is not None and (not isinstance(TARGET_LIMIT, int) or TARGET_LIMIT < 1):
        raise ValueError("TARGET_LIMIT musí být kladné celé číslo nebo None.")
    segmentation_settings().validate()
    for cadence in CADENCE_LABELS:
        settings = segmentation_settings(cadence)
        settings.validate()
        if settings.max_gap_days <= 3 * cadence / 86400:
            raise ValueError(f"Mezera dělící blok musí být delší než 3 kadence ({cadence} s).")
    if SEGMENT_POINTS is not None and (len(SEGMENT_POINTS) != 3 or SEGMENT_POINTS[0] < 50):
        raise ValueError("SEGMENT_POINTS musí být (cíl, minimum, maximum) s cílem alespoň 50 bodů.")
    if MAX_GAP_DAYS <= 600 / 86400 and MISSION != "kepler":
        raise ValueError("MAX_GAP_DAYS musí být větší než 10 minut.")
    if not isinstance(PONECHAT_FITS_CACHE, bool):
        raise ValueError("PONECHAT_FITS_CACHE musí být True nebo False.")
    if not isinstance(CHECK_ARCHIVE, bool):
        raise ValueError("CHECK_ARCHIVE musí být True nebo False.")
    if MISSION not in ("tess", "kepler", "both"):
        raise ValueError("MISSION musí být tess, kepler nebo both.")
    if KEPLER_CADENCE not in ("lc", "sc", "both"):
        raise ValueError("KEPLER_CADENCE musí být lc, sc nebo both.")
    if MISSION != "tess":
        lk.utils.KeplerQualityFlags.create_quality_mask(np.zeros(1, dtype=int), QUALITY_BITMASK)
    if any(not isinstance(n, int) or n < 1 for n in (MIN_SECTORS_2MIN, MIN_SECTORS_10MIN)):
        raise ValueError("Minimální počty sektorů musí být kladná celá čísla.")
    lk.utils.TessQualityFlags.create_quality_mask(np.zeros(1, dtype=int), QUALITY_BITMASK)


def main():
    validate_settings()
    all_tics = load_tic_list(LIST_FILE)
    tics = all_tics if TARGET_LIMIT is None else all_tics[:TARGET_LIMIT]
    now = datetime.now(timezone.utc)
    run_dir = Path(BASE_OUTDIR).expanduser().resolve()
    run_dir.mkdir(parents=True, exist_ok=True)
    settings = {name: globals()[name] for name in (
        "LIST_FILE", "BASE_OUTDIR", "TARGET_LIMIT", "INVENTORY_ONLY", "CADENCE_MODE", "MIN_SECTORS_2MIN",
        "MIN_SECTORS_10MIN", "SEGMENT_DAYS", "MIN_SEGMENT_DAYS", "MAX_SEGMENT_DAYS", "MIN_COVERAGE",
        "MAX_GAP_DAYS", "QUALITY_BITMASK", "CHECK_ARCHIVE", "PONECHAT_FITS_CACHE", "MISSION", "KEPLER_CADENCE",
        "SEGMENT_DAYS_BY_GROUP", "SEGMENT_POINTS")}
    run = dict(started_utc=now.isoformat(), finished=False, schema_version=SCHEMA_VERSION,
               segmentation_version=SEGMENTATION_VERSION,
               settings=settings, numpy_version=np.__version__, lightkurve_version=lk.__version__,
               tics=tics, n_input_unique=len(all_tics))
    summary_dir = Path(SUMMARY_DIR).expanduser().resolve() if SUMMARY_DIR else run_dir
    summary_dir.mkdir(parents=True, exist_ok=True)
    settings_path = summary_dir / "nastaveni.json"
    save_json(settings_path, run)
    print(f"Načteno {len(all_tics)} unikátních TIC, ke zpracování {len(tics)}. Výstup: {run_dir}", flush=True)
    needs_review = 0
    prehled_path = summary_dir / "prehled.csv"
    rows, fieldnames = {}, list(SUMMARY_FIELDS)
    if prehled_path.is_file() and prehled_path.stat().st_size:
        with prehled_path.open(encoding="utf-8-sig", newline="") as stream:
            reader = csv.DictReader(stream)
            fieldnames.extend(k for k in (reader.fieldnames or []) if k not in fieldnames)
            for old in reader:
                if old.get("tic"):
                    rows[int(old["tic"])] = old  # Případné staré duplicity: poslední výsledek cíle.
    for index, tic in enumerate(tics, 1):
        print(f"\n[{index}/{len(tics)}] TIC {tic}", flush=True)
        try:
            row = process_target(tic, run_dir)
        except Exception as exc:
            row = dict(tic=tic, status="error", error=str(exc))
            print(f"  CHYBA: {exc}", flush=True)
        finally:
            gc.collect()
        needs_review += row.get("status", "") in ("error", "needs_review")
        rows[tic] = row
        save_overview(prehled_path, rows, fieldnames)
        print(f"  Hotovo {index}/{len(tics)} ({100 * index / len(tics):.1f} %)", flush=True)
    run.update(finished=True, finished_utc=datetime.now(timezone.utc).isoformat(), targets_needing_review=needs_review)
    save_json(settings_path, run)
    print(f"\nVýsledky: {prehled_path}; cílů ke kontrole v tomto běhu: {needs_review}", flush=True)
    return 1 if needs_review else 0
