#!/usr/bin/env python3
"""TauFit: místní rozhraní ke skriptům pro měření pulsací a PM orbit."""
from __future__ import annotations

import argparse
from contextlib import contextmanager
from collections import deque
import csv
import errno
import io
from dataclasses import dataclass
from functools import lru_cache
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import math
import os
from pathlib import Path
import re
from datetime import datetime
import secrets
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import traceback
from urllib.parse import parse_qs, urlsplit

BASE = Path(__file__).resolve().parent
ENGINES = BASE / "engines"
WEB = BASE / "web"
sys.path.insert(0, str(ENGINES))
import prohlizet_orbity as orbit_gallery
import anglicky
import knihovna
import klasifikace_dvojhvezd as klasifikace
import historie_fitu
import styl_grafu
import portable
import okno

DEFAULT_DISK = Path("/media/vasek/Extreme Pro/diplomka/diplomka_nove_sesiti")
PATH_FIELDS = ("data", "analysis", "pm", "review", "candidates", "orbits")
# TESS: 2 min, 200 s, 10 min; Kepler: long cadence (29.4 min) a short cadence (58.8 s).
VERSION = "1.25.1"                     # zobrazuje se v aplikaci; odpovídá nejnovější položce v CTI_ME.md
CADENCES = {"120", "200", "600", "1765", "59"}
FIT_FILES = set(orbit_gallery.FILES) | {"kontrola_kadenci.csv", "periodogram.csv"}
CAP = 12 * 1024 * 1024
ACTIONS = {
    "inventory": "Dostupnost v archivu", "download": "Stažení a segmentace",
    "analysis_list": "Kontrola vstupů analýzy", "analysis_new": "Analýza pulsací",
    "analysis_resume": "Pokračování analýzy", "reference_plots": "Referenční grafy",
    "fit_list": "Kontrola seznamu pro fit", "fit": "Orbitální fit",
    "demo": "Syntetická orbita", "auto": "Automatický režim", "variability": "Charakterizace proměnnosti",
    "import": "Import starších výsledků", "gallery_export": "Export HTML galerie",
    "catalog": "Parametry z katalogů", "legacy_triage": "Původní třídění tabulek",
    "legacy_gallery": "Sběr obrázků PM", "review": "Ruční revize PM",
    "replot": "Překreslení hotových grafů",
    "pm_replot": "Překreslení grafů PM",
    "pm_plots": "Grafy PM se třetím sloupcem", "orbit_plots": "Grafy orbit s periodogramem ve frekvenci",
    "complete": "Dopočítat, co chybí",
    "loo": "Kontrola vynechání módu",
    "models": "Porovnání modelů",
    "period": "Kontrola periody", "period_fit": "Fit zvolené periody", "period_use": "Změna hlavního fitu",
    "mc": "Monte Carlo kalibrace",
    "stats": "Statistika vzorku",
    "sensitivity": "Obecná citlivost metody",
}


class Problem(Exception):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


def path_value(value, label="cesta"):
    if not isinstance(value, str) or not value.strip() or len(value) > 4000 or any(ord(c) < 32 for c in value):
        raise Problem(f"Vyplň platnou cestu: {label}.")
    path = Path(value.strip()).expanduser()
    if not path.is_absolute():
        raise Problem(f"Použij absolutní cestu: {label}.")
    return path.resolve()


def existing(path, kind, label):
    if not (path.is_dir() if kind == "dir" else path.is_file()):
        raise Problem(f"{label} nebyl nalezen: {path}", 404)
    return path


def enum(data, key, values, default):
    value = data.get(key, default)
    if not isinstance(value, str) or value not in values:
        raise Problem(f"Neplatná volba: {key}.")
    return value


def sequence(data, key, values):
    current = data.get(key, [])
    if not isinstance(current, list) or not all(isinstance(v, str) and v in values for v in current):
        raise Problem(f"Neplatný výběr: {key}.")
    return list(dict.fromkeys(current))


def int_value(data, key, low, high, default=None):
    value = data.get(key)
    if value in ("", None):
        return default
    if isinstance(value, bool) or not re.fullmatch(r"\d{1,10}", str(value)):
        raise Problem(f"{key}: zadej celé číslo.")
    value = int(value)
    if not low <= value <= high:
        raise Problem(f"{key}: zadej číslo od {low} do {high}.")
    return value


def float_value(data, key, low, high, default=None):
    value = data.get(key)
    if value in ("", None):
        return default
    try:
        if isinstance(value, bool):
            raise ValueError
        value = float(str(value).replace(",", "."))
    except ValueError:
        raise Problem(f"{key}: zadej číslo.") from None
    if not math.isfinite(value) or not low <= value <= high:
        raise Problem(f"{key}: povolený rozsah je {low} až {high}.")
    return value


def json_file(path, cap=CAP):
    try:
        with path.open(encoding="utf-8-sig") as src:
            value = src.read(cap + 1)
        if len(value) > cap:
            raise Problem(f"Soubor je příliš velký pro náhled: {path.name}.")
        item = json.loads(value)
        if not isinstance(item, dict):
            raise ValueError("Očekávám objekt.")
        return item
    except (OSError, ValueError, UnicodeError) as exc:
        raise Problem(f"Nelze přečíst {path}: {exc}") from exc


def atomic_text(path, text, encoding="utf-8"):
    """Zapíše soubor atomicky. Dočasný soubor se zavře PŘED přejmenováním:
    Windows otevřený soubor přejmenovat nedovolí (WinError 32)."""
    path = Path(path)
    with tempfile.NamedTemporaryFile(dir=path.parent, mode="w", encoding=encoding, newline="", delete=False) as out:
        tmp = Path(out.name)
    try:
        with tmp.open("w", encoding=encoding, newline="") as out:
            out.write(text)
            out.flush()
            os.fsync(out.fileno())
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def atomic_json(path, value):
    atomic_text(path, json.dumps(value, ensure_ascii=False, indent=2) + "\n")


KIC_CACHE_LOCK = threading.Lock()


def resolve_kic(kics, cache_path=None):
    """Převede čísla KIC (Kepler) na TIC dotazem do katalogu TIC na MAST.

    Studio i všechny výstupy pracují s TIC, takže Kepler i TESS data jedné hvězdy
    skončí ve stejné složce TIC_… a lze je fitovat společně.
    """
    kics = [int(k) for k in dict.fromkeys(kics)]
    cache = {}
    with KIC_CACHE_LOCK:
        if cache_path and Path(cache_path).is_file():
            try:
                cache = json.loads(Path(cache_path).read_text(encoding="utf-8"))
            except (OSError, ValueError):
                cache = {}
        missing = [k for k in kics if str(k) not in cache]
        if missing:
            try:
                from astroquery.mast import Catalogs
            except ImportError:
                raise Problem("Převod KIC na TIC potřebuje balík astroquery (instaluje se s Lightkurve).") from None
            for start in range(0, len(missing), 200):
                chunk = missing[start:start + 200]
                try:
                    table = Catalogs.query_criteria(catalog="Tic", KIC=chunk)
                except Exception as exc:  # síť, MAST, formát odpovědi
                    raise Problem(f"Dotaz na katalog TIC (MAST) selhal: {exc}", 502) from None
                found = {}
                for row in table:
                    try:
                        kic, tic = int(str(row["KIC"]).strip()), int(str(row["ID"]).strip())
                    except (KeyError, ValueError, TypeError):
                        continue
                    disposition = str(row["disposition"]).strip() if "disposition" in table.colnames else ""
                    bad = disposition.upper() in {"DUPLICATE", "ARTIFACT", "SPLIT"}
                    previous = found.get(kic)
                    # Přednost má řádek bez označení duplikátu nebo artefaktu.
                    if previous is None or (previous[1] and not bad):
                        found[kic] = (tic, bad)
                for kic, (tic, _) in found.items():
                    cache[str(kic)] = str(tic)
            if cache_path:
                try:
                    atomic_json(Path(cache_path), cache)
                except OSError:
                    pass
    unresolved = [str(k) for k in kics if str(k) not in cache]
    if unresolved:
        raise Problem("Pro tato KIC nebylo v katalogu TIC nalezeno TIC: " + ", ".join(unresolved[:12])
                      + (" …" if len(unresolved) > 12 else ""))
    return {k: cache[str(k)] for k in kics}


def parse_targets(text, single=False, kic_cache=None):
    if not isinstance(text, str) or len(text) > 1024 * 1024:
        raise Problem("Vlož číslo TIC nebo textový seznam do 1 MiB.")
    entries = []
    for line, raw in enumerate(text.removeprefix("\ufeff").splitlines(), 1):
        value = raw.split("#", 1)[0].strip()
        if not value:
            continue
        match = re.fullmatch(r"(?:(TIC|KIC|KPLR)[_ ]*)?([0-9]{1,15})", value, re.I)
        if not match or int(match[2]) <= 0:
            raise Problem(f"Řádek {line}: očekávám jedno platné číslo TIC (nebo KIC s předponou „KIC“).")
        entries.append(("kic" if (match[1] or "").upper() in {"KIC", "KPLR"} else "tic", int(match[2])))
    kic_map = resolve_kic([n for kind, n in entries if kind == "kic"], kic_cache) if any(k == "kic" for k, _ in entries) else {}
    ids = [str(kic_map[n]) if kind == "kic" else str(n) for kind, n in entries]
    ids = list(dict.fromkeys(ids))
    if not ids or (single and len(ids) != 1):
        raise Problem("Zadej jedno platné číslo TIC." if single else "Seznam TIC je prázdný.")
    if len(ids) > 20000:
        raise Problem("Jeden pracovní výběr může mít nejvýše 20 000 TIC.")
    return ids


def defaults(name, data, legacy=False, preset=None):
    analysis = data / ("tess_ls_batch_run" if legacy else "analyza_usporna")
    pm = data if legacy else analysis
    if legacy and preset == "jih":
        union = data / "PM_grafy/revize_sjednocena"
        plain = data / "PM_grafy/revize"
        review = union if (union / "revize.sqlite3").is_file() else plain
        orbits = data / "orbitalni_fity_rucni_kandidati"
    else:
        review = pm / "PM_grafy/revize"
        orbits = pm / "orbitalni_fity_spolecne"
        if not orbits.is_dir() and (pm / "orbitalni_fity").is_dir():
            orbits = pm / "orbitalni_fity"
    return dict(name=name, data=str(data), analysis=str(analysis), pm=str(pm), review=str(review),
                candidates="", orbits=str(orbits), ls_engine="auto", orbit_engine="legacy" if legacy else "compact", targets=[])


class Projects:
    def __init__(self, state, disk=None):
        self.lock = threading.RLock()
        self.state = state
        self.path = state / "projekty.json"
        if self.path.is_file():
            self.rows = json_file(self.path, 64 * 1024 * 1024)
        else:
            # Předvolby JIH/SEVER jen tam, kde je původní disk; jinak začíná průvodce prvním projektem.
            disk = disk or (DEFAULT_DISK if DEFAULT_DISK.is_dir() else None)
            self.rows = {} if disk is None else {
                "jih": defaults("JIH", disk / "tess_batch_spoc_jih_ZKOUŠKA", True, "jih"),
                "sever": defaults("SEVER", disk / "tess_batch_spoc_sever_ZKOUŠKA"),
            }

    def get(self, pid):
        with self.lock:
            if not isinstance(pid, str) or pid not in self.rows:
                raise Problem("Neznámý projekt.", 404)
            return dict(self.rows[pid])

    def list(self):
        with self.lock:
            return dict(self.rows)

    def save(self, payload):
        pid = payload.get("id")
        if pid:
            self.get(pid)
        else:
            pid = "projekt-" + secrets.token_hex(4)
        name = str(payload.get("name", "")).strip()
        if not name or len(name) > 70:
            raise Problem("Název projektu musí mít 1 až 70 znaků.")
        profile = {"name": name, "targets": self.get(pid).get("targets", []) if payload.get("id") else []}
        for field in PATH_FIELDS:
            p = payload.get(field, "")
            profile[field] = "" if field == "candidates" and not p else str(path_value(p, field))
        profile["ls_engine"] = enum(payload, "ls_engine", {"auto", "compact", "legacy"}, "auto")
        profile["orbit_engine"] = enum(payload, "orbit_engine", {"compact", "legacy"}, "compact")
        previous = self.get(pid) if payload.get("id") else {}
        if previous.get("layout") == "knihovna" or payload.get("layout") == "knihovna":
            profile["layout"] = "knihovna"
            root = Path(profile["data"])
            profile.update(analysis=str(root / "hvezdy"), pm=str(root / "hvezdy"), candidates="",
                           review=str(root / "prehled" / "revize"), orbits=str(root / "prehled" / "orbity"),
                           ls_engine="compact", orbit_engine="compact")
        main = {k: Path(profile[k]) for k in ("data", "analysis", "pm", "review", "orbits")}
        if main["data"] == main["analysis"] or main["review"] in (main["data"], main["analysis"], main["pm"]) or main["orbits"] in (main["data"], main["analysis"], main["pm"], main["review"]):
            raise Problem("Analýza, revize a orbitální výstupy musí mít vlastní složky.")
        with self.lock:
            if pid in self.rows:
                profile["targets"] = self.rows[pid].get("targets", [])
            rows = {**self.rows, pid: profile}
            atomic_json(self.path, rows)
            self.rows = rows
        return pid

    def quick(self, payload):
        """Nový projekt z jediné zvolené složky (např. na externím disku)."""
        folder = path_value(payload.get("folder"), "složka projektu")
        status = portable.storage_status(folder)
        if status == "missing_drive":
            raise Problem(f"Disk pro {folder} není připojený. Připoj ho a zkus to znovu.", 409)
        try:
            folder.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise Problem(f"Složku nelze vytvořit: {exc}") from exc
        if not os.access(folder, os.W_OK):
            raise Problem(f"Do složky nelze zapisovat: {folder}")
        name = str(payload.get("name") or "").strip() or folder.name or "Projekt"
        # Knihovna hvězd: všechno o jedné hvězdě v hvezdy/TIC_…, souhrny v prehled/.
        return self.save(dict(name=name[:70], data=str(folder), analysis=str(folder / "hvezdy"),
                              pm=str(folder / "hvezdy"), review=str(folder / "prehled" / "revize"), candidates="",
                              orbits=str(folder / "prehled" / "orbity"), layout="knihovna"))

    def select(self, pid, mode, text):
        targets = [] if mode == "all" else parse_targets(text, single=(mode == "single"),
                                                         kic_cache=self.state / "kic_tic.json")
        with self.lock:
            profile = self.get(pid)
            rows = {**self.rows, pid: {**profile, "targets": targets}}
            atomic_json(self.path, rows)
            self.rows = rows
        return targets

    def target_list(self, pid, targets):
        if not targets:
            return None
        name = hashlib.sha256("\n".join(targets).encode("ascii")).hexdigest()
        dest = self.state / "seznamy" / pid
        dest.mkdir(exist_ok=True, parents=True)
        path = dest / (name + ".txt")
        if not path.is_file():
            atomic_text(path, "\n".join(targets) + "\n", encoding="ascii")
        return path


SELECTIONS_DIR = "vysledky_vyberu"


def selection_name(ids):
    if len(ids) == 1:
        return "TIC_" + ids[0]
    return f"seznam_{len(ids)}_hvezd_" + hashlib.sha256("\n".join(ids).encode("ascii")).hexdigest()[:8]


def is_library(p):
    return p.get("layout") == "knihovna"


def lib_root(p):
    return Path(p["data"])


def lib_stars(p):
    return lib_root(p) / "hvezdy"


def lib_overview(p):
    return lib_root(p) / "prehled"


def lib_internal(p):
    return lib_root(p) / ".taufit"


def effective_analysis(p):
    """Složka výsledků aktuálního výběru hvězd (bez výběru: analýza celého projektu).

    Nové výběry: viditelná složka vysledky_vyberu/TIC_… nebo vysledky_vyberu/seznam_…
    Dříve spočtené výsledky ve skryté .tess_studio_vybery se dál používají.
    """
    original = Path(p["analysis"])
    ids = p.get("targets") or []
    if not ids or is_library(p):           # knihovna: výsledky jsou vždy u hvězd, výběr je jen filtr
        return original
    digest = hashlib.sha256("\n".join(ids).encode("ascii")).hexdigest()[:14]
    legacy = original.parent / ".tess_studio_vybery" / original.name / ("TIC_" + ids[0] if len(ids)==1 else "TXT_" + digest)
    if legacy.is_dir():
        return legacy
    return original.parent / SELECTIONS_DIR / selection_name(ids)


RUN_KINDS = {"orbitalni_fity_automaticke": "Automatické fity", "orbitalni_fity_spolecne": "Ruční fity",
             "orbitalni_fity_demo": "Syntetická ukázka"}


def selection_label(folder):
    name = folder.name
    if name.startswith("TIC_"):
        return "TIC " + name[4:]
    if name.startswith("seznam_"):
        return "seznam " + name.split("_")[1] + " hvězd"
    if name.startswith("TXT_"):
        return "seznam z TXT"
    return name


def list_runs(p):
    """Všechny složky s orbitálními výsledky v projektu, s lidskými názvy."""
    if is_library(p):
        runs = []
        summaries = list(lib_stars(p).glob("TIC_*/orbita/souhrn_orbit.csv"))
        if summaries:   # jedna galerie přes všechny hvězdy – procházení šipkami bez přepínání zdroje
            all_orbits = library_all_orbits(p)
            all_orbits.mkdir(parents=True, exist_ok=True)
            runs.append(dict(path=str(all_orbits), label=f"Všechny hvězdy ({len(summaries)})",
                             fits=sum(len(knihovna.read_csv(s)) for s in summaries),
                             modified=max(s.stat().st_mtime for s in summaries) + 1, automatic=False))   # vždy první
        for summary in summaries:
            rows = [r for r in knihovna.read_csv(summary)]
            runs.append(dict(path=str(summary.parent), label="Orbity – TIC " + summary.parent.parent.name[4:],
                             fits=len(rows), modified=summary.stat().st_mtime, automatic=False))
        demo = lib_overview(p) / "ukazka_orbity"
        if (demo / "souhrn_orbit.csv").is_file():
            runs.append(dict(path=str(demo), label="Syntetická ukázka", fits=1,
                             modified=(demo / "souhrn_orbit.csv").stat().st_mtime, automatic=False))
        runs.sort(key=lambda r: r["modified"], reverse=True)
        return runs
    analysis = Path(p["analysis"])
    places = [(analysis, "celý projekt"), (Path(p["pm"]), "celý projekt"), (Path(p["orbits"]).parent, "celý projekt")]
    for base in (analysis.parent / SELECTIONS_DIR, analysis.parent / ".tess_studio_vybery" / analysis.name):
        try:
            places += [(d, selection_label(d)) for d in sorted(base.iterdir()) if d.is_dir()]
        except OSError:
            pass
    runs, seen = [], set()
    for folder, scope in places:
        try:
            children = [folder] + [d for d in folder.iterdir() if d.is_dir()]
        except OSError:
            continue
        for d in children:
            summary = d / "souhrn_orbit.csv"
            if not summary.is_file() or d in seen:
                continue
            seen.add(d)
            try:
                rows = max(0, sum(1 for _ in summary.open(encoding="utf-8-sig")) - 1)
                modified = summary.stat().st_mtime
            except OSError:
                rows, modified = 0, 0
            kind = RUN_KINDS.get(d.name, "Fity (" + d.name + ")")
            runs.append(dict(path=str(d), label=f"{kind} – {scope}", fits=rows, modified=modified,
                             automatic=d.name == "orbitalni_fity_automaticke"))
    runs.sort(key=lambda r: r["modified"], reverse=True)
    return runs


def allowed_folder(p, value):
    """Otevírat jde jen složky uvnitř projektu."""
    path = path_value(value, "složka")
    roots = [Path(p[k]) for k in ("data", "analysis", "pm", "review", "orbits") if p.get(k)]
    roots += [Path(p["analysis"]).parent]
    if not any(path == r or path.is_relative_to(r) for r in roots):
        raise Problem("Tahle složka nepatří k projektu.", 403)
    while not path.is_dir() and path != path.parent:
        path = path.parent
    return path


def chosen_tic(value, ids):
    token = str(value).strip().upper().removeprefix("TIC_").removeprefix("TIC ").split("/")[0]
    return (token.lstrip("0") or "0") in ids


def candidate_path(p):
    return Path(p["candidates"]) if p.get("candidates") else Path(p["review"]) / "kandidati_pro_fit.csv"


@lru_cache(maxsize=6)
def manifest_cached(path, _mtime, _size):
    d = json_file(Path(path), 100 * 1024 * 1024)
    return {k: d.get(k) for k in ("root", "state", "versions", "execution", "config", "runner_revision", "studio_tics")} | {
        "groups_count": len(d.get("groups", []))}
 

def manifest(out):
    path = out / "run.json"
    if not path.is_file():
        return None
    st = path.stat()
    return manifest_cached(str(path), st.st_mtime_ns, st.st_size)


def ls_script(p, saved=None):
    mode = p["ls_engine"]
    if mode == "auto" and saved:
        rev = str(saved.get("runner_revision") or "")
        execution = saved.get("execution") or {}
        mode = "compact" if "used-outputs" in rev or "spectrum_cache" in execution else "legacy"
    return "tess_lombscargle.py" if mode == "legacy" else "tess_lombscargle_kompaktni.py"


def read_csv(path, query="", limit=100, targets=()):
    with path.open(newline="", encoding="utf-8-sig") as stream:
        reader = csv.DictReader(stream)
        keys = reader.fieldnames or []
        output, count = [], 0
        query = query.strip().casefold().removeprefix("tic_")
        selected = set(targets)
        for row in reader:
            if selected and any(k in keys for k in ("tic", "group", "target")) and not any(
                    chosen_tic(row.get(k, ""), selected) for k in ("tic", "group", "target")):
                continue
            if query and not any(query in str(row.get(k, "")).casefold() for k in ("tic", "group", "target", "cadence", "status")):
                continue
            count += 1
            if len(output) < limit:
                output.append({k: str(row.get(k) or "")[:2300] for k in keys})
    return {"columns": keys, "rows": output, "match": count, "path": str(path)}


def tables(p):
    if is_library(p):
        over = lib_overview(p)
        return {
            "data": over / "stahovani" / "prehled.csv",
            "inventory": lib_internal(p) / "inventar" / "prehled.csv",
            "candidates": over / "revize" / "kandidati_pro_fit.csv",
            "orbits": over / "orbity" / "souhrn_orbit.csv",
            "errors": over / "orbity" / "chyby.csv",
            "catalog": over / "orbity" / "vlastnosti_kandidatu.csv",
            "variability": over / "promennost" / "charakteristiky_modu.csv",
            "variability_groups": over / "promennost" / "charakteristiky_skupin.csv",
            "stars": over / "hvezdy.csv",
            "auto_candidates": over / "revize_automaticka" / "kandidati_automaticky.csv",
        }
    raw, pm, orbit = (Path(p[k]) for k in ("data", "pm", "orbits"))
    ls = effective_analysis(p)
    return {
        "data": raw / "prehled.csv",
        "inventory": raw / ".tess_studio_inventar" / "prehled.csv",
        "analysis": ls / "prehled.csv",
        "candidates": candidate_path(p),
        "orbits": orbit / "souhrn_orbit.csv",
        "errors": orbit / "chyby.csv",
        "catalog": orbit / "vlastnosti_kandidatu.csv",
        "triage": pm / "trideni_vysledku" / "prehled.csv",
        "variability": ls / "promennost" / "charakteristiky_modu.csv",
        "variability_groups": ls / "promennost" / "charakteristiky_skupin.csv",
    }


def disk_info(path):
    base = path
    while not base.exists() and base.parent != base:
        base = base.parent
    try:
        usage = shutil.disk_usage(base)
        return {"free": usage.free, "total": usage.total, "at": str(base)}
    except OSError:
        return None


def state_for(p):
    raw, ls, pm, rev, orbit = (Path(p[k]) for k in ("data", "analysis", "pm", "review", "orbits"))
    effective = effective_analysis(p)
    adjacents = (orbit, *sorted(effective.glob("orbitalni_fity*")), pm / "orbitalni_fity_spolecne", pm / "orbitalni_fity", raw / "orbitalni_fity_rucni_kandidati",
                 raw / "orbitalni_fity_spolecne", raw / "orbitalni_fity", pm / "orbitalni_fity_demo")
    review_dirs = (rev, pm / "PM_grafy/revize", pm / "PM_grafy/revize_sjednocena",
                   raw / "PM_grafy/revize", raw / "PM_grafy/revize_sjednocena")
    manifests_error = ""
    try:
        saved = manifest(effective)
    except Problem as ex:
        saved, manifests_error = None, str(ex)
    tab = {k: str(path) for k, path in tables(p).items() if path.is_file()}
    scoped = bool(saved) and bool(p.get("targets")) and not (saved.get("execution") or {}).get("results_in_tic")
    format_hint = None
    if (raw / "nastaveni.json").is_file():
        try:
            format_hint = "compact" if "PONECHAT_FITS_CACHE" in (json_file(raw / "nastaveni.json").get("settings") or {}) else "legacy"
        except Problem:
            pass
    storage = {key: portable.storage_status(Path(p[key])) for key in ("data", "pm", "orbits")}
    return dict(library=is_library(p), paths=p, tables=tab, data_exists=raw.is_dir(), pm_exists=pm.is_dir(), storage=storage, sep=os.sep,
                candidate_path=str(candidate_path(p)), manifest=saved, manifest_error=manifests_error, disk=disk_info(raw),
                analysis_used=str(effective), scoped_analysis_exists=scoped, format_hint=format_hint,
                scoped_pm_exists=scoped and "pm" in ((saved.get("execution") or {}).get("mode") or []),
                review_is_union=(rev / "sjednoceni.json").is_file(),
                scoped_review_union=(effective / "PM_grafy/revize/sjednoceni.json").is_file(),
                fit_ready_dirs=list(dict.fromkeys(str(d) for d in adjacents if (d/"souhrn_orbit.csv").is_file())),
                orbit_dirs=list(dict.fromkeys(str(d) for d in adjacents if (d/"souhrn_orbit.csv").is_file() or d==orbit)),
                review_dirs=list(dict.fromkeys(str(d) for d in review_dirs if (d/"revize.sqlite3").is_file() or d==rev)))


def plot_settings_path(p, pid, state):
    """Jednotky a popisky grafů: v knihovně .taufit/grafy.json, jinak v nastavení aplikace."""
    return styl_grafu.settings_path(lib_root(p)) if is_library(p) else state / "grafy" / f"{pid}.json"


def normalized_fit_dir(p, request):
    return path_value(request.get("directory") or p["orbits"], "výstup orbit")


def flag(options, name):
    return options.get(name) is True


@dataclass
class Command:
    script: str
    args: list[str]
    output: Path | None = None
    progress: tuple[str, ...] = ()
    role: str = "job"

    def argv(self, python):
        # run_engine.py zajistí stejné spuštění i korektní zastavení na Linuxu i ve Windows.
        # -X utf8 i ve vestavěném Pythonu pro Windows, který ignoruje proměnné PYTHON*.
        return [python, "-u", "-X", "utf8", str(ENGINES / "run_engine.py"), self.script, *self.args]


def triple(o, prefix, low, high, integer=False):
    """(cíl, minimum, maximum) z formuláře; prázdné = None."""
    read = int_value if integer else float_value
    values = [read(o, f"{prefix}_{k}", low, high) for k in ("target", "min", "max")]
    if all(v is None for v in values):
        return None
    if any(v is None for v in values) or not values[1] <= values[0] <= values[2]:
        raise Problem(f"{prefix}: vyplň cíl, minimum i maximum tak, aby platilo minimum ≤ cíl ≤ maximum.")
    return values


def segment_options(o):
    """Délka segmentů podle družice/kadence, nebo podle počtu bodů."""
    if enum(o, "segment_by", {"days", "points"}, "days") == "points":
        points = triple(o, "points", 50, 10_000_000, integer=True)
        if not points:
            raise Problem("Pro dělení podle počtu bodů vyplň cíl, minimum a maximum.")
        return ["--segment-points", *map(str, points)]
    cmd = []
    for prefix, option in (("lc", "--segment-lc"), ("sc", "--segment-sc")):
        days = triple(o, prefix, .05, 1000)
        if days:
            cmd += [option, *map(str, days)]
    return cmd


def ensure_drives(p):
    """Srozumitelná chyba, když je projekt na odpojeném (externím) disku."""
    for key, label in (("data", "složka dat"), ("pm", "PM podklady"), ("orbits", "složka orbit")):
        path = Path(p[key])
        if portable.storage_status(path) == "missing_drive":
            raise Problem(f"Disk pro {label} není připojený ({path}). Připoj ho, nebo změň cesty v Nastavení projektu.", 409)


def build_auto(p, o, url, target_file):
    """Plán automatického režimu ze stejných kroků jako ruční tlačítka."""
    if not target_file:
        raise Problem("Automatický režim potřebuje vybrané hvězdy (jedno TIC/KIC nebo TXT).")
    download = o.get("download") if isinstance(o.get("download"), dict) else {}
    analysis_options = o.get("analysis") if isinstance(o.get("analysis"), dict) else {}
    data, analysis = Path(p["data"]), Path(p["analysis"])
    try:
        data.mkdir(parents=True, exist_ok=True)   # analýza ověřuje existenci složky dat už při plánování
    except OSError as exc:
        raise Problem(f"Složku dat nelze vytvořit: {exc}") from exc
    steps = []
    dl = build(p, "download", download, url, target_file)
    steps.append(dict(title="Stažení a segmentace", script=dl.script, args=list(dl.args), attention_ok=True))
    an = build(p, "analysis_resume" if (effective_analysis(p) / "run.json").is_file() else "analysis_new",
               analysis_options, url, target_file)
    steps.append(dict(title="Analýza pulsací", script=an.script, args=list(an.args), attention_ok=True,
                      needs_data=dict(root=str(data), tics=[str(t) for t in (p.get("targets") or [])])))
    if not an.script.endswith("_kompaktni.py"):
        raise Problem("Automatický režim podporuje úsporný formát analýzy (nový engine).")
    # Skutečná výstupní složka analýzy (u výběru hvězd samostatná podsložka výběru).
    analysis = Path(an.output)
    # Oddělené složky: ruční revize a ruční fity zůstanou nedotčené.
    var = variability_command(p, analysis)
    steps.append(dict(title="Charakterizace proměnnosti", script=var.script, args=list(var.args),
                      attention_ok=True, optional=True))
    review_auto = analysis / "PM_grafy" / "revize_automaticka"
    candidates = review_auto / "kandidati_automaticky.csv"
    orbit_auto = analysis / "orbitalni_fity_automaticke"
    steps.append(dict(title="Automatické třídění (místo ruční revize)", script="trideni_pm_kompaktni.py",
                      args=["--root", str(analysis), "--out", str(review_auto), "--jen-trideni", "--no-open",
                            "--port", "0", "--automaticky-seznam", str(candidates)]))
    fit = ["--root", str(analysis), "--out", str(orbit_auto), "--candidates", str(candidates)]
    if o.get("joint", True) is not False:
        fit.append("--joint-cadences")
    if flag(o, "no_drift"):
        fit.append("--no-drift")
    steps.append(dict(title="Orbitální fit", script="fittovani_orbit_kompaktni.py", args=fit,
                      needs_candidates=True, attention_ok=True))
    steps.append(dict(title="Galerie výsledků", script="prohlizet_orbity.py",
                      args=["--root", str(orbit_auto), "--no-open"], attention_ok=True))
    plan = dict(steps=steps, candidates=str(candidates),
                results={"Charakteristiky proměnnosti": str(analysis / "promennost" / "charakteristiky_modu.csv"),
                         "Seznam automatických kandidátů": str(candidates),
                         "Orbitální fity": str(orbit_auto / "souhrn_orbit.csv")})
    return Command("automaticky_rezim.py", ["--plan-json", json.dumps(plan, ensure_ascii=False)], orbit_auto,
                   ("PRUBEH_ORBITY.txt",))


def variability_command(p, analysis=None):
    analysis = Path(analysis or effective_analysis(p))
    return Command("charakterizace_pm.py", ["--root", str(analysis), "--data", str(Path(p["data"]))],
                   analysis / "promennost")


def library_download(p, kind, o, url, target_file):
    """Stažení do hvezdy/TIC_…/data/<kadence>; přehled do prehled/stahovani (inventář do .taufit)."""
    plain = {k: v for k, v in p.items() if k != "layout"}
    plain["data"] = str(lib_stars(p))
    lib_stars(p).mkdir(parents=True, exist_ok=True)
    cmd = build(plain, kind, o, url, target_file)
    args = list(cmd.args)
    if kind == "inventory":
        index = args.index("--out") + 1
        args[index] = str(lib_internal(p) / "inventar")
        return Command(cmd.script, args, Path(args[index]))
    args += ["--star-subdir", "data", "--summary-dir", str(lib_overview(p) / "stahovani")]
    return Command(cmd.script, args, lib_overview(p) / "stahovani")


def library_analysis_options(o):
    modes = sequence(o, "modes", {"pm", "fm", "track"})
    if not modes:
        raise Problem("Zaškrtni alespoň jeden režim analýzy.")
    science = ["--mode", *modes, "--nfreq", str(int_value(o, "nfreq", 1, 40, 5)),
               "--nyquist", enum(o, "nyquist", {"off", "check", "resolve"}, "check")]
    fmax = float_value(o, "nyquist_fmax", 1, 5000)
    if fmax is not None:
        science += ["--nyquist-fmax", str(fmax)]
    limit = int_value(o, "limit", 0, 100000)
    if limit:
        science += ["--limit", str(limit)]
    extra = ["--plot-level", enum(o, "plot_level", {"summary", "all"}, "summary"),
             "--workers", str(int_value(o, "workers", 1, 32, 1)), "--no-spectrum-cache"]
    cadences = [float(c) for c in sequence(o, "cadences", CADENCES)]
    return science, extra, cadences


def library_analysis_args(p, o, target_file):
    science, extra, cadences = library_analysis_options(o)
    args = ["analyza", "--project", str(lib_root(p)), "--science", json.dumps(science), "--extra", json.dumps(extra)]
    if p.get("targets"):
        args += ["--tic-list", str(target_file)]
    if cadences:
        args += ["--cadences", *map(str, cadences)]
    return args, science, extra, cadences


def library_analysis(p, o, target_file, list_only=False):
    """Analýza do hvezdy/TIC_…/analyza. Nový výpočet s jiným nastavením nebo daty přesune
    předchozí výsledek do archivu; stejné nastavení jen naváže na hotovou práci."""
    args, science, extra, cadences = library_analysis_args(p, o, target_file)
    ids = p.get("targets") or []
    tics = ["TIC_" + t for t in ids] if ids else None
    groups, _, run_dir, _ = knihovna.analysis_plan(lib_root(p), tics, cadences, science)
    if not groups:
        raise Problem("Pro vybrané hvězdy nejsou stažená data. Nejdřív je stáhni.")
    if list_only:
        ls = ["--root", str(lib_stars(p)), "--out", str(lib_internal(p) / "behy" / "kontrola"), *science, *extra,
              "--results-in-tic", "--list-only"] + (["--tic-list", str(target_file)] if ids else [])
        if cadences:
            ls += ["--cadences", *map(str, cadences)]
        return Command("tess_lombscargle_kompaktni.py", ls, lib_stars(p))
    return Command("knihovna.py", args, run_dir, ("PRUBEH.txt",))


def library_fit_args(o):
    args = []
    if flag(o, "joint"):
        args.append("--joint-cadences")
    if flag(o, "no_drift"):
        args.append("--no-drift")
    if flag(o, "diagonal"):
        args += ["--covariance", "diagonal"]
    nums = {k: float_value(o, k, .0001, 1e6) for k in ("period_min", "period_max", "period_guess", "primary_mass")}
    if nums["period_min"] is not None and nums["period_max"] is not None and nums["period_min"] >= nums["period_max"]:
        raise Problem("Minimum periody musí být menší než maximum.")
    for k, v in nums.items():
        if v is not None:
            args += ["--" + k.replace("_", "-"), str(v)]
    return args


def library_variability(p, target_file):
    args = ["--root", str(lib_stars(p)), "--out", str(lib_overview(p) / "promennost")]
    if p.get("targets"):
        args += ["--tic-list", str(target_file)]
    return Command("charakterizace_pm.py", args, lib_overview(p) / "promennost")


def build_library(p, kind, o, url, target_file):
    stars, over = lib_stars(p), lib_overview(p)
    selected = p.get("targets") or []
    if kind in {"inventory", "download"}:
        return library_download(p, kind, o, url, target_file)
    if kind in {"analysis_new", "analysis_resume", "analysis_list"}:
        return library_analysis(p, o, target_file, list_only=kind == "analysis_list")
    if kind == "reference_plots":
        runs = sorted((d for d in (lib_internal(p) / "behy").glob("analyza_*") if (d / "run.json").is_file()),
                      key=lambda d: (d / "run.json").stat().st_mtime, reverse=True)
        if not runs:
            raise Problem("Zatím neproběhla žádná analýza.")
        return Command("tess_lombscargle_kompaktni.py", ["--resume", str(runs[0]), "--reference-plots-only"],
                       runs[0], ("PRUBEH_GRAFU.txt",))
    if kind == "variability":
        return library_variability(p, target_file)
    if kind in {"pm_plots", "pm_replot", "orbit_plots", "replot"}:
        command = {"pm_plots": "grafy-pm", "pm_replot": "grafy-pm", "orbit_plots": "grafy-orbit", "replot": "prekreslit"}[kind]
        return Command("knihovna.py", [command, "--project", str(lib_root(p)), *(["--znovu"] if kind == "pm_replot" else []),
                                       *(["--tic-list", str(target_file)] if selected and target_file else [])], stars)
    if kind == "review":
        # Revize knihovny vždy pro celý projekt: výběr hvězd z jiné akce (např. fit jedné hvězdy) ji nesmí omezit.
        style = enum(o, "style", {"manual", "auto"}, "manual")
        (over / "revize").mkdir(parents=True, exist_ok=True)
        cmd = [url, style, "-", "--root", str(stars), "--out", str(over / "revize"),
               "--port", "0", "--no-open"]
        return Command("review_worker.py", cmd, over / "revize", role="review")
    if kind == "demo":
        out = over / "ukazka_orbity"
        return Command("fittovani_orbit_kompaktni.py", ["--root", str(stars), "--out", str(out), "--demo"], out,
                       ("PRUBEH_ORBITY.txt",))
    if kind == "models":
        # Porovnání modelů pro hotové fity (rychlé; nic se nefituje znovu).
        tics = o.get("tics")
        if tics == "all":
            names = ["--all"]
        else:
            if not isinstance(tics, list) or not tics or len(tics) > 5000:
                raise Problem("Vyber hvězdy pro porovnání modelů.")
            try:
                names = ["--tic", *sorted({knihovna.tic_name(str(t)) for t in tics}, key=lambda t: int(t[4:]))]
            except ValueError as exc:
                raise Problem("Neplatné TIC.") from exc
        return Command("porovnani_modelu.py", ["--project", str(lib_root(p)), *names],
                       klasifikace.classification_dir(lib_root(p)) / "modely")
    if kind == "period":
        # Volitelná rozšířená kontrola periody; hotový fit, třídu ani výchozí rozsah hledání nemění.
        tics, cycles = o.get("tics"), float_value(o, "min_cycles", .4, 2)
        if not isinstance(tics, list) or not tics or len(tics) > 5000:
            raise Problem("Vyber hvězdy pro kontrolu periody.")
        try:
            names = sorted({knihovna.tic_name(str(t)) for t in tics}, key=lambda t: int(t[4:]))
        except ValueError as exc:
            raise Problem("Neplatné TIC.") from exc
        return Command("profil_periody.py", ["--project", str(lib_root(p)), "--min-cycles", str(cycles or 1.0), "--tic", *names],
                       klasifikace.classification_dir(lib_root(p)) / "profil_periody")
    if kind in {"period_fit", "period_use"}:
        # Plný fit zvolené periody vedle hlavního; hlavní fit vymění až výslovná volba (period_use).
        try:
            name = knihovna.tic_name(str(o.get("tic") or ""))
        except ValueError as exc:
            raise Problem("Neplatné TIC.") from exc
        cmd, out = ["--project", str(lib_root(p)), "--tic", name], lib_stars(p) / name / historie_fitu.TRIALS
        if kind == "period_use":
            ref = str(o.get("ref") or "")
            if not re.fullmatch(rf"(?:orbita|zkousena):{historie_fitu.CADENCE}/{historie_fitu.FIT}", ref):
                raise Problem("Neplatný fit.")
            return Command("fit_periody.py", [*cmd, "--use", ref], lib_stars(p) / name / "orbita")
        fit, period = str(o.get("fit") or ""), float_value(o, "period", 1, 20000)
        if not re.fullmatch(rf"{historie_fitu.CADENCE}/{historie_fitu.FIT}", fit):
            raise Problem("Hvězda nemá hlavní fit, ke kterému by šla perioda zkusit.")
        if period is None:
            raise Problem("Napiš periodu ve dnech.")
        return Command("fit_periody.py", [*cmd, "--fit", fit, "--period", repr(period)], out)
    if kind == "loo":
        # Volitelná náročná kontrola: orbita se znovu hledá bez každé nezávislé pulsace (jen vybrané hvězdy).
        tics = o.get("tics")
        if not isinstance(tics, list) or not tics or len(tics) > 5000:
            raise Problem("Vyber hvězdy pro kontrolu vynechání módu.")
        try:
            names = sorted({knihovna.tic_name(str(t)) for t in tics}, key=lambda t: int(t[4:]))
        except ValueError as exc:
            raise Problem("Neplatné TIC.") from exc
        return Command("vynechani_modu.py", ["--project", str(lib_root(p)), "--tic", *names],
                       klasifikace.classification_dir(lib_root(p)) / "vynechani_modu")
    if kind == "stats":
        limits = {"min_segments": (2, 1000), "bootstrap": (10, 100000), "seed": (0, 2**32-1)}
        settings = {key: int_value(o, key, *bounds) for key, bounds in limits.items() if o.get(key) not in (None, "")}
        return Command("statistika_vzorku.py", ["--project", str(lib_root(p)), "--settings", json.dumps(settings)],
                       lib_overview(p) / "statistika")
    if kind == "sensitivity":
        # Volitelné simulace na umělých datech (bezrozměrně); nic se nespouští samo.
        try:
            reps, seed, workers, pilot = (int(o.get(k, d)) for k, d in (("reps", 10), ("seed", 1), ("workers", 1), ("pilot", 0)))
            shape = str(o.get("shape", "general"))
            baseline, segment, modes = float(o.get("baseline", 800)), float(o.get("segment", 10)), int(o.get("modes", 3))
        except (ValueError, TypeError) as exc:
            raise Problem("Neplatné nastavení simulací.") from exc
        if not (1 <= reps <= 200 and 1 <= workers <= 256 and 0 <= pilot <= 100 and 0 <= seed < 2**32):
            raise Problem("Neplatný počet opakování, pracovníků, pilotních realizací nebo semínko.")
        if shape not in {"general", "sample"}:
            raise Problem("Neplatný tvar pozorování.")
        params = dict(reps=reps, shape=shape, star_limits=o.get("stars") is True, e_grid=[0.0, 0.5] if o.get("eccentric") is True else [0.0])
        if shape == "general":
            if not (100 <= baseline <= 5000 and 1 <= segment <= 60 and 1 <= modes <= 8):
                raise Problem("Délka pozorování musí být 100–5000 d, segment 1–60 d a módů 1–8.")
            if baseline < 16 * segment:
                raise Problem(f"Pro segmenty po {segment:g} d je potřeba pozorování aspoň {16 * segment:g} d; kratší nedá hledání žádný rozsah period.")
            params.update(baseline_d=baseline, segment_d=segment, modes=modes)
        return Command("citlivost_obecna.py", ["--project", str(lib_root(p)), "--seed", str(seed), "--workers", str(workers),
                                               "--pilot", str(pilot), "--params", json.dumps(params)],
                       lib_overview(p) / "kalibrace" / "obecna")
    if kind == "mc":
        # Volitelné simulace; nic se nespouští automaticky. Pilot jen odhadne čas (a jeho realizace se započtou).
        tics = o.get("tics")
        if not isinstance(tics, list) or not tics or len(tics) > 2000:
            raise Problem("Vyber hvězdy pro Monte Carlo kalibraci.")
        scenario = enum(o, "scenario", {"bily", "korelovany", "zazneje", "vlastni", "citlivost"}, "bily")
        try:
            names = sorted({knihovna.tic_name(str(t)) for t in tics}, key=lambda t: int(t[4:]))
            n = int_value(o, "n", 1, 1_000_000, 1000)
            seed = int_value(o, "seed", 0, 2**32-1, 1)
            workers = int_value(o, "workers", 1, 256, 1)
            pilot = int_value(o, "pilot", 0, 100, 0)
            import kalibrace_mc
            clean = kalibrace_mc.validated_params(o.get("params", {}))
        except (ValueError, TypeError) as exc:
            raise Problem(str(exc)) from exc
        return Command("kalibrace_mc.py", ["--project", str(lib_root(p)), "--tic", *names, "--scenario", scenario, "--n", str(n),
                                           "--seed", str(seed), "--workers", str(workers), "--pilot", str(pilot),
                                           "--params", json.dumps(clean)], lib_overview(p) / "kalibrace")
    if kind == "complete":
        # Jen chybějící a zastaralé kroky; aktuální výsledky ani starší projekty se nemění.
        analysis_o = o.get("analysis") if isinstance(o.get("analysis"), dict) else {}
        science, extra, _ = library_analysis_options(dict({"modes": ["pm"]}, **analysis_o))
        args = ["dopocitat", "--project", str(lib_root(p)), "--science", json.dumps(science), "--extra", json.dumps(extra)]
        if selected:
            args += ["--tic-list", str(target_file)]
        if flag(o, "auto_review"):
            args.append("--auto-revize")
        fit_o = o.get("fit") if isinstance(o.get("fit"), dict) else {}
        fit = library_fit_args(dict(fit_o, joint=fit_o.get("joint", True) is not False))
        return Command("knihovna.py", args + ["--", *fit], lib_internal(p) / "dopocitat")
    if kind in {"fit", "fit_list"}:
        args = ["fit", "--project", str(lib_root(p))]
        if enum(o, "source", {"selection", "single"}, "selection") == "single":
            tic = str(o.get("tic", "")).strip().upper().removeprefix("TIC_").removeprefix("TIC ")
            if not re.fullmatch(r"\d{1,15}", tic) or int(tic) <= 0:
                raise Problem("Zadej číselné TIC pro fit jedné hvězdy.")
            args += ["--tic", str(int(tic))]
            modes = [x for x in re.split(r"[\s,;]+", str(o.get("fit_modes") or "").upper().strip()) if x]
            if any(not re.fullmatch(r"F[1-9]\d*", x) for x in modes):
                raise Problem("Uveď módy ve tvaru F1 F3 F4.")
            if modes:
                args += ["--modes", *modes]
        else:
            path = over / "revize" / "kandidati_pro_fit.csv"
            existing(path, "file", "Seznam schválených kandidátů (nejdřív je schval v ruční revizi)")
            if selected:
                path = filter_candidates(path, set(selected), target_file.parent)
            args += ["--candidates", str(path)]
            if not flag(o, "refit_all"):   # hotové (např. importované společné) orbity se nepředělávají
                args.append("--jen-nove")
        fit = library_fit_args(o) + (["--list"] if kind == "fit_list" else [])
        return Command("knihovna.py", args + ["--", *fit], over / "orbity")
    if kind == "import":
        source = existing(path_value(o.get("source"), "složka se staršími výsledky"), "dir", "Složka se staršími výsledky")
        root = lib_root(p).resolve()
        if source == root or source.is_relative_to(root):
            raise Problem("Vyber složku mimo tento projekt.")
        steps = [dict(title="Import starších výsledků", script="knihovna.py",
                      args=["import", "--project", str(root), "--source", str(source),
                            *(["--odkazem"] if o.get("link", True) is not False else []),
                            *(["--orbity", str(o["orbits"]).strip()] if str(o.get("orbits") or "").strip() else [])],
                      attention_ok=True)]
        if o.get("variability", True) is not False:
            var = Command("charakterizace_pm.py", ["--root", str(stars), "--out", str(over / "promennost")])
            steps.append(dict(title="Charakterizace proměnnosti", script=var.script, args=list(var.args),
                              attention_ok=True, optional=True))
        steps.append(dict(title="Přehled projektu", script="knihovna.py", args=["prehled", "--project", str(root)],
                          attention_ok=True, optional=True))
        plan = dict(steps=steps, results={"Přehled hvězd": str(over / "hvezdy.csv")})
        return Command("automaticky_rezim.py", ["--plan-json", json.dumps(plan, ensure_ascii=False)], over)
    if kind == "auto":
        if not target_file:
            raise Problem("Automatický režim potřebuje vybrané hvězdy.")
        download = o.get("download") if isinstance(o.get("download"), dict) else {}
        analysis_o = o.get("analysis") if isinstance(o.get("analysis"), dict) else {}
        dl = library_download(p, "download", download, url, target_file)
        steps = [dict(title="Stažení a segmentace", script=dl.script, args=list(dl.args), attention_ok=True)]
        analysis_args = library_analysis_args(p, analysis_o, target_file)[0]
        steps.append(dict(title="Analýza pulsací", script="knihovna.py", args=analysis_args, attention_ok=True,
                          needs_data=dict(root=str(stars), tics=list(selected))))
        var = library_variability(p, target_file)
        steps.append(dict(title="Charakterizace proměnnosti", script=var.script, args=list(var.args),
                          attention_ok=True, optional=True))
        auto_dir = over / "revize_automaticka"
        candidates = auto_dir / "kandidati_automaticky.csv"
        steps.append(dict(title="Automatické třídění (místo ruční revize)", script="trideni_pm_kompaktni.py",
                          args=["--root", str(stars), "--out", str(auto_dir), "--jen-trideni", "--no-open",
                                "--port", "0", "--automaticky-seznam", str(candidates)]))
        fit = library_fit_args(dict(o, joint=o.get("joint", True) is not False))
        steps.append(dict(title="Orbitální fit", script="knihovna.py",
                          args=["fit", "--project", str(lib_root(p)), "--candidates", str(candidates), "--jen-nove", "--", *fit],
                          needs_candidates=True, attention_ok=True))
        plan = dict(steps=steps, candidates=str(candidates),
                    results={"Přehled hvězd": str(over / "hvezdy.csv"),
                     "Charakteristiky proměnnosti": str(over / "promennost" / "charakteristiky_modu.csv"),
                     "Orbity": str(over / "orbity" / "souhrn_orbit.csv")})
        return Command("automaticky_rezim.py", ["--plan-json", json.dumps(plan, ensure_ascii=False)], over / "orbity")
    raise Problem("V knihovně hvězd tento krok není potřeba.")


def build(p, kind, o, url, target_file=None):
    ensure_drives(p)
    if kind in {"loo", "mc", "stats", "sensitivity", "models", "period", "period_fit", "period_use"} and not is_library(p):
        raise Problem("Kontrola vynechání módu je v knihovně hvězd.")
    if is_library(p) and kind not in {"catalog", "gallery_export"}:   # ty pracují s libovolnou složkou orbit
        return build_library(p, kind, o, url, target_file)
    if kind == "auto":
        return build_auto(p, o, url, target_file)
    if kind == "variability":
        existing(effective_analysis(p), "dir", "Výsledky analýzy pulsací (nejdřív spusť analýzu)")
        return variability_command(p)
    data, analysis, pm, review, orbit = (Path(p[k]) for k in ("data", "analysis", "pm", "review", "orbits"))
    selected = p.get("targets") or []
    if "active" in o and o.get("active") is True:
        pm = effective_analysis(p)
        review = pm / "PM_grafy/revize"
    if kind in {"inventory", "download"}:
        if not target_file:
            raise Problem("Nejdřív zadej TIC nebo nahraj TXT na kartě Cíle a data.")
        source = target_file
        cadence = enum(o, "cadence_mode", {"all", "both", "auto", "2min", "200s", "10min"}, "all")
        # Vždy úsporný formát; původní jen tam, kde už stažená data v původním formátu jsou.
        form = "compact"
        if (data / "nastaveni.json").is_file() and "PONECHAT_FITS_CACHE" not in (json_file(data / "nastaveni.json").get("settings") or {}):
            form = "legacy"
        out = data / ".tess_studio_inventar" if kind == "inventory" else data
        if data == Path(data.anchor):
            raise Problem("Pro data zvol vlastní složku, ne kořen disku.")
        mission = enum(o, "mission", {"tess", "kepler", "both"}, "tess")
        kepler_cadence = enum(o, "kepler_cadence", {"lc", "sc", "both"}, "lc")
        if mission != "tess" and form != "compact":
            raise Problem("Data z Kepleru podporuje jen úsporný formát segmentů.")
        if kind == "download" and (data / "nastaveni.json").is_file():
            old = (json_file(data / "nastaveni.json").get("settings") or {})
            if ("PONECHAT_FITS_CACHE" in old) != (form == "compact"):
                raise Problem("Tahle složka používá jiný formát segmentů. Vyber stejný formát nebo založ samostatný projekt.")
        cmd = ["--list", str(source), "--out", str(out), "--format", form, "--cadence", cadence]
        if form == "compact":
            cmd += ["--mission", mission, "--kepler-cadence", kepler_cadence]
        limit = int_value(o, "limit", 1, 100000)
        if limit:
            cmd += ["--limit", str(limit)]
        if kind == "inventory":
            cmd.append("--inventory")
        else:
            minimum = float_value(o, "min_days", .1, 1000, 8)
            goal = float_value(o, "segment_days", .1, 1000, 10)
            maximum = float_value(o, "max_days", .1, 1000, 14)
            if not minimum <= goal <= maximum:
                raise Problem("Délky segmentů musí splnit minimum ≤ cíl ≤ maximum.")
            cmd += ["--segment-days", str(goal), "--min-days", str(minimum), "--max-days", str(maximum),
                    "--coverage", str(float_value(o, "coverage", .01, 1, .9)),
                    "--gap-days", str(float_value(o, "gap_days", .007, 100, .5))]
            if flag(o, "refresh_archive"):
                cmd.append("--refresh-archive")
            if flag(o, "keep_fits") and form == "compact":
                cmd.append("--keep-fits")
            if form == "compact":
                cmd += segment_options(o)
        return Command("preparation_cli.py", cmd, out)
    if kind.startswith("analysis_") or kind == "reference_plots":
        analysis = effective_analysis(p)
        if kind in {"analysis_resume", "reference_plots"} or (kind == "analysis_list" and (analysis / "run.json").is_file()):
            saved = manifest(analysis)
            if not saved:
                raise Problem(f"V {analysis} chybí run.json. Nejprve ověř vstupy nebo spusť novou analýzu.")
            source = existing(path_value(saved.get("root"), "kořen z run.json"), "dir", "Kořen uloženého běhu")
            if source != data:
                raise Problem(f"Run.json patří jiné složce dat ({source}). Oprav cestu v projektu.")
            if selected and selected != saved.get("studio_tics"):
                raise Problem("Tenhle běh patří jinému výběru TIC.")
            cmd = ["--resume", str(analysis)]
            if kind == "reference_plots":
                cmd.append("--reference-plots-only")
            if kind == "analysis_list":
                cmd.append("--list-only")
            progress = () if kind == "analysis_list" else ("PRUBEH_GRAFU.txt" if kind == "reference_plots" else "PRUBEH.txt",)
            return Command(ls_script(p, saved), cmd, analysis, progress)
        if (analysis / "run.json").exists():
            raise Problem("Analýza už má run.json. Použij Pokračovat nebo nastav jinou výstupní složku.")
        existing(data, "dir", "Složka světelných křivek")
        if analysis == data or data.is_relative_to(analysis):
            raise Problem("Zvol samostatnou výstupní složku analýzy.")
        script = ls_script(p)
        modes = sequence(o, "modes", {"pm", "fm", "track"})
        if not modes:
            raise Problem("Zaškrtni alespoň jeden režim analýzy.")
        cmd = ["--root", str(data), "--out", str(analysis), "--mode", *modes, "--plot-level",
               enum(o, "plot_level", {"summary", "all"}, "summary"),
               "--workers", str(int_value(o, "workers", 1, 32, 1)),
               "--nfreq", str(int_value(o, "nfreq", 1, 40, 5))]
        cmd += ["--results-in-tic" if flag(o, "in_tic") and not selected else "--no-results-in-tic"]
        if selected:
            cmd += ["--tic-list", str(target_file)]
        if script.endswith("_kompaktni.py"):
            cmd.append("--no-spectrum-cache")
            cmd += ["--nyquist", enum(o, "nyquist", {"off", "check", "resolve"}, "check")]
            fmax = float_value(o, "nyquist_fmax", 1, 5000)
            if fmax is not None:
                cmd += ["--nyquist-fmax", str(fmax)]
        cadences = sequence(o, "cadences", CADENCES)
        if cadences:
            cmd += ["--cadences", *cadences]
        for key in ("group_limit", "limit"):
            value = int_value(o, key, 0, 100000)
            if value is not None:
                cmd += ["--" + key.replace("_", "-"), str(value)]
        if kind == "analysis_list":
            cmd.append("--list-only")
        return Command(script, cmd, analysis, () if kind == "analysis_list" else ("PRUBEH.txt",))
    if kind == "review":
        existing(pm, "dir", "Kořen PM podkladů")
        style = enum(o, "style", {"manual", "auto"}, "manual")
        scope = enum(o, "scope", {"regular", "extend", "cadences", "union"}, "regular")
        if style == "auto" and scope != "regular":
            raise Problem("Pro uložené sjednocení použij režim Ruční revize.")
        if (review / "sjednoceni.json").is_file() and scope == "regular":
            raise Problem("Tady už je sjednocená revize. Zvol Navázat na sjednocení, aby se použila stávající rozhodnutí.")
        cmd = [url, style, str(target_file or "-"), "--root", str(pm), "--out", str(review), "--port", "0", "--no-open"]
        if scope in {"extend", "cadences"}:
            existing(review / "revize.sqlite3", "file", "Uložená databáze revize")
            cmd.append("--doplnit-kandidaty" if scope == "extend" else "--doplnit-kadence")
        if scope == "union":
            sources = o.get("lists") or ""
            if not isinstance(sources, str) or not sources.strip():
                raise Problem("Zadej cesty k CSV nebo složce se seznamy.")
            paths = [path_value(v.strip(), "zdrojový seznam") for v in sources.splitlines() if v.strip()]
            if len(paths) > 30 or not all(x.is_dir() or (x.is_file() and x.suffix.lower() == ".csv") for x in paths):
                raise Problem("Zkontroluj zadané seznamy nebo jejich složku.")
            cmd += ["--seznamy", *(str(x) for x in paths)]
        return Command("review_worker.py", cmd, review, role="review")
    if kind in {"fit", "fit_list", "demo"}:
        out = path_value(o.get("out") or (str(pm / "orbitalni_fity_demo") if kind == "demo" else str(orbit)), "výstup fitu")
        if out in (data, analysis, pm, review) or pm.is_relative_to(out) or out.is_relative_to(review):
            raise Problem("Pro orbitální fity vyber samostatnou výstupní složku.")
        script = ("fittovani_orbit_puvodni.py" if p["orbit_engine"] == "legacy" and kind != "demo" and not flag(o, "active")
                  else "fittovani_orbit_kompaktni.py")
        cmd = ["--root", str(pm), "--out", str(out)]
        if kind == "demo":
            if out == orbit or ((out / "souhrn_orbit.csv").is_file() and out.name != "orbitalni_fity_demo"):
                raise Problem("Simulaci spusť v oddělené složce orbitalni_fity_demo.")
            return Command(script, cmd + ["--demo"], out, ("PRUBEH_ORBITY.txt",))
        existing(pm, "dir", "Kořen PM podkladů")
        src = enum(o, "source", {"selection", "single"}, "selection")
        cadences = sequence(o, "cadences", CADENCES)
        joint = flag(o, "joint")
        actual_tics = set()
        if src == "selection":
            path = existing(candidate_path(p) if not flag(o, "active") else review / "kandidati_pro_fit.csv", "file", "Seznam kandidátů")
            if selected:
                path = filter_candidates(path, set(selected), target_file.parent)
            with path.open(newline="", encoding="utf-8-sig") as stream:
                reader = csv.DictReader(stream)
                if "tic" not in (reader.fieldnames or []):
                    raise Problem(f"Chybí sloupec tic: {path}")
                actual_tics = {str(r["tic"]).strip().upper().removeprefix("TIC_").removeprefix("TIC ").lstrip("0") for r in reader if r.get("tic")}
                if not actual_tics:
                    raise Problem(f"Seznam nemá žádné kandidáty: {path}")
            cmd += ["--candidates", str(path)]
        else:
            tic = str(o.get("tic", "")).strip().upper().removeprefix("TIC_")
            if not re.fullmatch(r"\d{1,15}", tic) or int(tic) <= 0:
                raise Problem("Zadej číselné TIC pro kontrolní fit.")
            if selected and str(int(tic)) not in selected:
                raise Problem("Toto TIC není v aktivním výběru cílů.")
            actual_tics = {str(int(tic))}
            cmd += ["--tic", tic]
            modes = str(o.get("fit_modes") or "").upper()
            modes = [x for x in re.split(r"[\s,;]+", modes.strip()) if x]
            if any(not re.fullmatch(r"F[1-9]\d*", x) for x in modes) or len(modes) != len(set(modes)):
                raise Problem("Uveď různé módy ve tvaru F1 F3 F4.")
            if modes and joint:
                raise Problem("Při společném fitu vyber módy zvlášť pro každou kadenci v ruční revizi.")
            if modes:
                cmd += ["--modes", *modes]
        if cadences:
            cmd += ["--cadences", *cadences]
        if joint:
            cmd.append("--joint-cadences")
        if kind == "fit" and (src == "single" or cadences or selected) and out == orbit:
            raise Problem("Pro kontrolní podvýběr zvol jiný výstup, ať hlavní souhrn zůstane celý.")
        if flag(o, "no_drift"):
            cmd.append("--no-drift")
        if flag(o, "diagonal"):
            cmd += ["--covariance", "diagonal"]
        nums = {k: float_value(o, k, .0001, 1e6) for k in ("period_min", "period_max", "period_guess", "primary_mass")}
        if nums["primary_mass"] is not None and len(actual_tics) != 1:
            raise Problem("Hmotnost pulsující složky zadej jen pro jeden objekt.")
        if nums["period_min"] is not None and nums["period_max"] is not None and nums["period_min"] >= nums["period_max"]:
            raise Problem("Minimum periody musí být menší než maximum.")
        for k, v in nums.items():
            if v is not None:
                cmd += ["--" + k.replace("_", "-"), str(v)]
        if kind == "fit_list":
            cmd.append("--list")
        return Command(script, cmd, out, () if kind == "fit_list" else ("PRUBEH_ORBITY.txt",))
    if kind in {"gallery_export", "catalog"}:
        out_fit = normalized_fit_dir(p, o)
        existing(out_fit, "dir", "Výstupní složka orbit")
        if kind == "gallery_export":
            cmd = ["--root", str(out_fit), "--no-open"]
            if selected and out_fit.name != "orbitalni_fity_demo":
                cmd += ["--tic-list", str(target_file), "--out", str(out_fit / ("prehled_orbit_vyber_" + target_file.stem[:14] + ".html"))]
            return Command("prohlizet_orbity.py", cmd, out_fit)
        existing(out_fit / "souhrn_orbit.csv", "file", "Souhrn orbit")
        lim = int_value(o, "catalog_limit", 1, 100000)
        out = out_fit / ("vlastnosti_kandidatu_zkouska.csv" if lim or selected else "vlastnosti_kandidatu.csv")
        cmd = ["--root", str(out_fit), "--out", str(out)]
        if selected:
            cmd += ["--tic-list", str(target_file)]
        for field, opt in [("gaia", "--gaia"), ("tic_mass", "--hmotnost-z-tic")]:
            if flag(o, field):
                cmd.append(opt)
        if o.get("masses"):
            masses = existing(path_value(o["masses"], "vlastní hmotnosti"), "file", "Tabulka hmotností")
            cmd += ["--hmotnosti", str(masses)]
        if lim:
            cmd += ["--limit", str(lim)]
        return Command("vlastnosti_kandidatu.py", cmd, out_fit)
    if kind in {"legacy_triage", "legacy_gallery"}:
        existing(pm, "dir", "Kořen PM podkladů")
        out = pm / ("trideni_vysledku" if kind == "legacy_triage" else "PM_grafy_export")
        if selected:
            out = effective_analysis(p) / ("trideni_vysledku" if kind == "legacy_triage" else "PM_grafy_export")
        cmd = ["--root", str(pm), "--out", str(out)]
        if selected:
            cmd += ["--tic-list", str(target_file)]
        return Command("tess_trideni.py" if kind == "legacy_triage" else "sesbirat_pm_grafy.py", cmd, out)
    raise Problem("Neznámý krok.")


def filter_candidates(path, selected, state):
    raw = limited(path)
    try:
        reader = csv.DictReader(raw.decode("utf-8-sig").splitlines(keepends=True))
        fields = reader.fieldnames or []
        if "tic" not in fields:
            raise Problem("V seznamu kandidátů chybí sloupec tic.")
        rows = [r for r in reader if chosen_tic(r.get("tic", ""), selected)]
        if not rows:
            raise Problem("Pro aktuální výběr TIC zatím v CSV není schválená kadence.")
        text = io.StringIO(newline="")
        writer = csv.DictWriter(text, fields, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)
        content = text.getvalue()
        content_hash = hashlib.sha256(content.encode("utf-8")).hexdigest()[:24]
        permanent = state / ("kandidati_" + content_hash + ".csv")
        if permanent.is_file():
            return permanent
        atomic_text(permanent, content)
        return permanent
    except (UnicodeError, csv.Error) as exc:
        raise Problem(f"Nepodařilo se načíst seznam kandidátů: {exc}") from exc


def limited(path, cap=CAP):
    try:
        if not path.is_file():
            raise Problem(f"Soubor zatím není k dispozici: {path.name}", 404)
        with path.open("rb") as src:
            buf = src.read(cap + 1)
    except OSError as exc:
        raise Problem(f"Nelze otevřít {path.name}: {exc}") from exc
    if len(buf) > cap:
        raise Problem(f"{path.name} je příliš velký pro náhled.", 413)
    return buf


class Job:
    def __init__(self, project, kind, cmd, python, plots=None):
        self.id = secrets.token_hex(7)
        self.project, self.kind, self.cmd = project, kind, cmd
        self.argv = cmd.argv(python)
        self.started, self.ended = time.time(), None
        self.lines = deque(maxlen=400)
        self.lock = threading.RLock()
        self.address, self.code, self.stopping = "", None, False
        self.seq = 0
        env = os.environ.copy()
        env["PYTHONUNBUFFERED"] = "1"
        env["MPLBACKEND"] = "Agg"
        if plots:
            env[styl_grafu.ENV] = json.dumps(plots, ensure_ascii=False)
        # UTF-8 režim: stejné kódování souborů i výpisů na Linuxu i v české Windows (cp1250).
        env["PYTHONUTF8"] = "1"
        env["PYTHONIOENCODING"] = "utf-8"
        self.stop_file = Path(tempfile.gettempdir()) / f"taufit_stop_{os.getpid()}_{self.id}"
        self.stop_file.unlink(missing_ok=True)
        env[portable.STOP_ENV] = str(self.stop_file)
        self.process = subprocess.Popen(
            self.argv, cwd=BASE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL, env=env, encoding="utf-8", errors="replace", **portable.popen_options(),
        )
        self.thread = threading.Thread(target=self.watcher, daemon=True)
        self.thread.start()

    def watcher(self):
        try:
            with self.process.stdout as out:
                for line in out:
                    line = line.rstrip()[:4200]
                    with self.lock:
                        self.seq += 1
                        self.lines.append(line)
                        if self.cmd.role == "review":
                            match = re.match(r"^Otevři (http://127\.0\.0\.1:[1-9]\d{0,4})/", line)
                            if match:
                                self.address = match[1] + "/"
        finally:
            code = self.process.wait()
            try:
                self.stop_file.unlink(missing_ok=True)
            except OSError as exc:
                print(f"Nelze uklidit soubor pro zastavení úlohy: {exc}", file=sys.stderr)
            with self.lock:
                self.code, self.ended = code, time.time()
            StarCache.changed()

    def active(self):
        return self.process.poll() is None

    def stop(self, grace=None):
        # Windows nemá Ctrl+C pro skupinu procesů; čekání na síť tam přerušení zdrží.
        grace = grace if grace is not None else (20 if portable.WINDOWS else 60)
        with self.lock:
            if self.active() and not self.stopping:
                self.stopping = True
                portable.interrupt(self.process, self.stop_file)
                # Pokud úloha neodpoví (např. čeká na síť), po čase ji ukončíme natvrdo.
                timer = threading.Timer(grace, lambda: self.active() and portable.terminate(self.process))
                timer.daemon = True
                timer.start()

    def view(self, after=None):
        with self.lock:
            code = self.code
            status = (("stopping" if self.stopping else "running") if code is None
                      else "stopped" if self.stopping or code in (-2, 130)
                      else "done" if code == 0 else "attention" if code == 1 and self.kind in
                      {"fit", "download", "analysis_new", "analysis_resume", "reference_plots", "inventory", "legacy_triage", "auto", "variability", "import", "pm_plots", "pm_replot", "orbit_plots", "replot", "loo", "mc", "sensitivity", "models", "period"}
                      else "error")
            logs = list(self.lines)
            if after is not None:
                logs = logs[-min(len(logs), max(1, self.seq - after)):] if after < self.seq else []
            info = dict(id=self.id, role=self.cmd.role, project=self.project, kind=self.kind, title=ACTIONS[self.kind],
                        command=(subprocess.list2cmdline(self.argv) if portable.WINDOWS else shlex.join(self.argv)), status=status, code=code, seq=self.seq, address=self.address,
                        started=self.started, age=round((self.ended or time.time()) - self.started),
                        output=str(self.cmd.output or ""), log=logs)
            if self.cmd.role == "review" and code is not None:
                info["address"] = ""
        if self.cmd.output and self.cmd.progress:
            for file in self.cmd.progress:
                path = self.cmd.output / file
                try:
                    if path.stat().st_mtime >= self.started - .5:
                        with path.open(encoding="utf-8", errors="replace") as report:
                            info["progress"] = report.read(6500)
                        break
                except OSError:
                    pass
        return info


class Jobs:
    def __init__(self, python):
        self.python = python
        self.lock = threading.RLock()
        self.jobs = []

    def start(self, pid, kind, cmd, plots=None):
        with self.lock:
            for j in self.jobs:
                if j.cmd.role == cmd.role and j.active():
                    if cmd.role == "review" and pid == j.project and j.argv == cmd.argv(self.python):
                        return j
                    raise Problem("Už běží jedna revize. Nejdřív ji zastav." if cmd.role == "review"
                                  else "Už běží jedna výpočetní úloha. Počkej nebo ji zastav.", 409)
            job = Job(pid, kind, cmd, self.python, plots)
            self.jobs = [job] + [j for i, j in enumerate(self.jobs) if i < 19 or j.active()]
            return job

    def get(self, jid):
        with self.lock:
            for job in self.jobs:
                if job.id == jid:
                    return job
        raise Problem("Běh už není k dispozici.", 404)

    def summaries(self, pid):
        with self.lock:
            return [j.view(j.seq) | {"log": []} for j in self.jobs if j.project == pid or j.active()]

    def close(self):
        with self.lock:
            active = [j for j in self.jobs if j.active()]
        for job in active:
            job.stop()
        deadline = time.monotonic() + 6
        for job in active:
            try:
                job.process.wait(timeout=max(0, deadline - time.monotonic()))
            except subprocess.TimeoutExpired:
                portable.terminate(job.process)
        for job in active:
            try:
                job.process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                portable.terminate(job.process, force=True)


ANALYSIS_FILES = {
    "nyquist": "nyquist.json",
    "variability_plot": "graphs/promennost.png",
    "pm_plot": "graphs/pm_evolution.png", "track_plot": "graphs/track_evolution.png",
    "fm_plot": "graphs/fm.png", "reference_plot": "graphs/reference.png",
    "pm": "pm.csv", "track": "track.csv", "fm": "fm.csv",
}


def analysis_path(folder, name):
    """Soubor výsledku analýzy. Knihovna: složka s odkaz.json se čte ze staršího projektu,
    soubory spočtené nově (např. graf proměnnosti) leží přímo ve složce projektu a mají přednost.
    Graf PM: doplněná verze se třetím sloupcem (graphs/pm_okoli.png) má přednost před původní."""
    if name == ANALYSIS_FILES["pm_plot"] and (folder / knihovna.PM_VIEW).is_file():
        return folder / knihovna.PM_VIEW
    own = folder / name
    if own.is_file() or not (folder / knihovna.POINTER).is_file():
        return own
    return knihovna.read_folder(folder) / name


def _listing(folder):
    """Názvy souborů ve složce analýzy včetně graphs/… – jedním výpisem (externí disk)."""
    names = knihovna._names(folder)
    if "graphs" in names:
        names |= {"graphs/" + n for n in knihovna._names(Path(folder) / "graphs")}
    return names


def analysis_files(folder):
    """Které výsledky analýzy složka má (vlastní soubory projektu i soubory staršího projektu přes odkaz.json)."""
    own = _listing(folder)
    available = own | (_listing(knihovna.read_folder(folder)) if knihovna.POINTER in own else set())
    if knihovna.PM_VIEW in own:
        available.add(ANALYSIS_FILES["pm_plot"])
    return [key for key, name in ANALYSIS_FILES.items() if name in available]


def orbit_source(directory):
    """Orbity hvězdy ze staršího projektu (odkaz.json) se čtou z jeho složky orbit."""
    return knihovna.read_folder(directory) if (Path(directory) / knihovna.POINTER).is_file() else Path(directory)


def inside(path, root):
    """Leží cesta ve složce? Bez rozbalení odkazů (knihovna čte starší projekty přes odkazy)."""
    path, root = Path(os.path.abspath(path)), Path(os.path.abspath(root))
    return ".." not in path.parts and (path == root or path.is_relative_to(root))


def analysis_index(root, selected):
    if selected:
        stars = [root / ("TIC_" + tic) for tic in sorted(selected, key=int)]
    else:
        stars = sorted(root.glob("TIC_*"))
    groups = {}
    for star in stars:
        if not re.fullmatch(r"TIC_[0-9]+", star.name) or not star.is_dir():
            continue
        for parent in (star / "analyza", star, star / "tess_ls_results"):
            if not parent.is_dir():
                continue
            for cad in sorted(parent.iterdir()):
                if not re.fullmatch(r"[0-9]+(?:\.[0-9]+)?(?:min|s|sec)", cad.name, re.I) or not cad.is_dir():
                    continue
                files = analysis_files(cad)
                if files:
                    group = f"{star.name}/{cad.name}"
                    groups[group] = dict(id=group, tic=star.name, cadence=cad.name, files=files)
    return list(groups.values())


def _norm(path):
    return os.path.normcase(os.path.abspath(str(path)))


class StarCache:
    """Seznam hvězd knihovny v paměti (a v .taufit/hvezdy_cache.json): u tisíců hvězd na externím disku
    trvá jeho výpočet desítky sekund. Přepočítá se po každé dokončené úloze, při „Obnovit“, a po startu
    aplikace na pozadí (do té doby se ukáže uložený seznam)."""
    lock = threading.Lock()
    rows, stamp, generation, scans = {}, {}, 0, {}

    @classmethod
    def changed(cls):
        with cls.lock:
            cls.generation += 1

    @classmethod
    def _file(cls, root):
        return Path(root) / ".taufit" / "hvezdy_cache.json"

    @classmethod
    def _compute(cls, root, key, force=False):
        # Souběžné čtení téhož disku sjednotíme. Pomalý výpočet nesmí vrátit
        # stará data, pokud mezitím doběhla úloha či uživatel odebral hvězdy.
        with cls.lock:
            scan = cls.scans.setdefault(key, threading.Lock())
        with scan:
            while True:
                with cls.lock:
                    generation = cls.generation
                    if not force and cls.stamp.get(key) == generation:
                        return cls.rows[key]
                rows = knihovna.star_status(root)
                with cls.lock:
                    if cls.generation != generation:
                        continue
                    cls.rows[key], cls.stamp[key] = rows, generation
                try:
                    cls._file(root).parent.mkdir(parents=True, exist_ok=True)
                    atomic_json(cls._file(root), rows)
                except OSError:
                    pass  # projekt jen pro čtení
                return rows

    @classmethod
    def _background(cls, root, key):
        try:
            cls._compute(root, key)
        except (OSError, ValueError, csv.Error) as exc:
            print(f"Obnova seznamu hvězd selhala: {exc}", file=sys.stderr)

    @classmethod
    def get(cls, root, force=False, *, preview=False):
        key = _norm(root)
        if force:
            cls.changed()
        with cls.lock:
            cached = cls.rows.get(key)
            if not force and cls.stamp.get(key) == cls.generation:
                return cached
        # Uložený seznam je jen pro první náhled. Nikdy z něj neklasifikujeme.
        if preview and cached is None and not force:
            try:
                saved = json.loads(cls._file(root).read_text(encoding="utf-8"))
            except (OSError, ValueError):
                saved = None
            if isinstance(saved, list) and all(isinstance(r, dict) and isinstance(r.get("tic"), str) for r in saved):
                with cls.lock:
                    if key not in cls.rows:
                        cls.rows[key], cls.stamp[key] = saved, -1
                        threading.Thread(target=cls._background, args=(root, key), daemon=True).start()
                        return saved
        return cls._compute(root, key, force)



def same_dir(a, b):
    return os.path.normcase(os.path.abspath(a)) == os.path.normcase(os.path.abspath(b))


def library_all_orbits(p):
    return lib_overview(p) / "orbity"


class Drawing:
    """Grafy detailu hvězdy kreslené na požádání (sekundy; nic se nefituje).

    Kreslí samostatný proces se stejným nastavením grafů jako úlohy. Platí jen pro hvězdu, která je zrovna otevřená:
    když uživatel přejde na jinou nebo detail zavře, rozdělané kreslení se ukončí a čekající se zahodí."""
    lock = threading.Lock()          # kreslí se po jednom
    star = None                      # (projekt, hvězda), která je otevřená

    @classmethod
    def leave(cls, project, name):
        if cls.star == (_norm(project), name):
            cls.star = None

    @classmethod
    def get(cls, python, project, name, row, plots, P=None):
        import primka_a_orbita
        style, fit, key = styl_grafu.Style(plots), row["fit"], (_norm(project), name)
        ready = lambda: primka_a_orbita.current(project, name, fit.get("key"), style, P)
        meta = ready()
        if meta:
            return meta
        cls.star = key
        gone = lambda: cls.star != key
        while not cls.lock.acquire(timeout=.1):
            if gone():
                raise Problem("Hvězda už není otevřená, graf se nekreslil.", 409)
        try:
            meta = ready()
            if meta:
                return meta
            job = dict(fit={k: str(fit.get(k) or "") for k in ("folder", "key", "id")}, P=P,
                       groups=[dict(rows=[dict(series=r["series"]) for r in g["rows"]]) for g in (row.get("evaluation") or {}).get("groups") or []])
            cmd = Command("primka_a_orbita.py", ["--project", str(project), "--tic", name, "--fit-json", json.dumps(job)])
            env = dict(os.environ, PYTHONUTF8="1", PYTHONIOENCODING="utf-8", MPLBACKEND="Agg", **{styl_grafu.ENV: json.dumps(plots, ensure_ascii=False)})
            env.pop(portable.STOP_ENV, None)
            with tempfile.TemporaryFile() as log:
                run, start = None, time.monotonic()
                try:
                    if not gone():
                        run = subprocess.Popen(cmd.argv(python), stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT, env=env, **portable.popen_options())
                    while run is None or run.poll() is None:
                        if gone():
                            raise Problem("Hvězda už není otevřená, kreslení se zastavilo.", 409)
                        if time.monotonic() - start > 300:
                            raise Problem("Kreslení grafu trvá moc dlouho. Zkus to znovu, až neběží jiné výpočty.")
                        time.sleep(.1)
                finally:
                    if run is not None and run.poll() is None:
                        portable.terminate(run, force=True)
                        run.wait(10)
                log.seek(0)
                lines = [x for x in log.read().decode("utf-8", "replace").splitlines() if x.strip()]
        finally:
            cls.lock.release()
        meta = ready()
        if not meta:
            raise Problem("Graf se nepodařilo nakreslit: " + (lines[-1].partition("nelze – ")[2] or lines[-1] if lines else "neznámá chyba"))
        return meta


class ClassCache:
    """Klasifikace dvojhvězd v paměti: přepočítá se po změně hvězd/fitů, prahů, ručních verdiktů či hodnocení.
    Vyhodnocení jen čte hotové výsledky (nic nestahuje, nefituje, nesimuluje ani nezapisuje)."""
    lock = threading.Lock()
    data = {}

    @classmethod
    def invalidate(cls, root):
        with cls.lock:
            cls.data.pop(_norm(root), None)

    @staticmethod
    def _key(root):
        folder = klasifikace.classification_dir(root)
        stamps = []
        review = knihovna.overview_dir(root) / "revize" / "revize.sqlite3"
        for path in (review, review.with_name(review.name + "-wal"), klasifikace.rules_path(root), klasifikace.verdicts_path(root), knihovna.ratings_file(root),
                     folder / "vynechani_modu", folder / "modely", knihovna.overview_dir(root) / "kalibrace" / "kalibrace_fap.csv",
                     knihovna.overview_dir(root) / "kalibrace"):
            try:
                stat = path.stat()
                stamps.append((stat.st_mtime_ns, stat.st_size, stat.st_ino))
            except OSError:
                stamps.append(None)
        return (StarCache.generation, tuple(stamps))

    @classmethod
    def get(cls, root):
        key, name = cls._key(root), _norm(root)
        with cls.lock:
            hit = cls.data.get(name)
        if hit and hit[0] == key:
            return hit[1]
        result = klasifikace.classify_project(root, StarCache.get(root))
        with cls.lock:
            if key == cls._key(root):
                cls.data[name] = (key, result)
        return result


def classification_summary(result):
    import profil_periody
    rows = []
    project = result.get("project")
    for r in result["rows"]:
        ev = r.get("evaluation") or {}
        c, q, f = ev.get("comparison") or {}, ev.get("quality") or {}, r.get("fit") or {}
        conds = ev.get("conditions", []) + q.get("checks", [])
        loo = r.get("loo") or {}
        rows.append(dict(tic=r["tic"], proposal=r["proposal"], final=r["final"], manual=bool(r.get("manual")), rated=bool(r.get("rated")),
                         quality=r["quality"], dbic=c.get("delta_bic"), daic=c.get("delta_aic"), daic_s=c.get("delta_aic_scaled"),
                         factor=c.get("sigma_factor"), dbic_s=c.get("delta_bic_scaled"),
                         chi2r=c.get("reduced_chi2_1"), proposal_alt=r.get("proposal_alt", r["proposal"]),
                         xsnr=q.get("xsnr"), P=q.get("P"), e=q.get("e"),
                         independent=ev.get("independent"), supporting=ev.get("supporting"), pb2=ev.get("pb2", False),
                         cadences=[str(x) for x in f.get("cadences_used") or []], rating=f.get("rating", ""),
                         review=r.get("review", ""), warnings=len(dict.fromkeys(r["warnings"])),
                         kp=(ev.get("models") or {}).get("kepler_vs_poly"), longp=bool(ev.get("long_period")),
                         models=ev.get("models_state", "nespuštěno"), fit=bool(f),
                         loo="hotovo" if loo.get("groups") else "zastaralé" if loo else "",      # kontrola vynechání módu
                         period=profil_periody.digest_star(project, r["tic"], f.get("key")) if f and project else None,      # kontrola periody
                         lsbad=any(x["id"] in ("ls_agree", "window") and x["vysledek"] == klasifikace.NO for x in conds),
                         year=any(x["id"] == "year_alias" and x["vysledek"] == klasifikace.NO for x in conds),
                         failed=sum(1 for x in conds if x["vysledek"] == klasifikace.NO),
                         unknown=sum(1 for x in conds if x["vysledek"] == klasifikace.UNKNOWN),
                         reason=r.get("proposal_reason", "")))
    return dict(rows=rows, counts=result["counts"], proposals=result["proposals"], rules=result["rules"],
                error_mode=result.get("error_mode", ""), alt_error_mode=result.get("alt_error_mode", ""),
                problems=result.get("problems", []),
                proposals_alt=result.get("proposals_alt", {}),
                folder=str(klasifikace.classification_dir(result.get("project", ""))) if result.get("project") else "",
                rules_version=result["rules_version"], offline=result["offline"], classes=klasifikace.CLASSES,
                quality=klasifikace.QUALITY, defaults=klasifikace.DEFAULT_RULES)


def library_gallery(p):
    """Knihovna: orbity všech hvězd v jedné galerii (každá hvězda ze své složky, i ze staršího projektu)."""
    items, issues, by_source = [], [], {}
    removed = knihovna.removed_stars(lib_root(p))
    hidden = []
    for orbit in sorted(lib_stars(p).glob("TIC_*/orbita"), key=lambda d: int(d.parent.name[4:])):
        if orbit.parent.name.upper() in removed:
            if knihovna.has_orbit(orbit.parent):
                hidden.append(orbit.parent.name)
            continue
        source = orbit_source(orbit)
        if not source.is_dir():
            issues.append(f"{orbit.parent.name}: složka orbit není dostupná (nepřipojený disk?)")
            continue
        by_source.setdefault(_norm(source), (source, []))[1].append(orbit.parent.name)
    # Každá složka orbit (např. orbitalni_fity_spolecne starého projektu s desítkami hvězd) se projde jen jednou
    # a jen v podsložkách hvězd projektu.
    for source, stars in by_source.values():
        try:
            part = gallery(source, tuple(s[4:] for s in stars), stars)
        except Problem as exc:
            issues.append(f"{source}: {exc}")
            continue
        for row in part["items"]:
            if not row["id"].startswith("TIC_"):
                row["id"] = f"{source.name}:{row['id']}"   # souhrn:i / chyba:i jsou jedinečné jen v rámci složky
        items += part["items"]
        issues += part.get("issues", [])
    items.sort(key=lambda row: (int(str(row.get("tic", "0")).lstrip("TIC_ ") or 0) if str(row.get("tic", "")).lstrip("TIC_ ").isdigit() else 0))
    if hidden:
        issues.insert(0, f"Skryto {len(hidden)} hvězd vyřazených v ruční revizi (B – bez změny): " + ", ".join(hidden[:20])
                      + (" …" if len(hidden) > 20 else "") + ". Jejich orbity jsou dál na disku; zpět je vrátíš označením K.")
    return dict(items=items, issues=issues, summary=bool(items), global_links=[],
                generated=datetime.now().astimezone().strftime("%d. %m. %Y %H:%M %Z"))


def ratings_path(p, pid, state):
    """Ruční hodnocení fitů: v knihovně prehled/orbity/hodnoceni_fitu.csv, jinak v nastavení aplikace
    (do složek starších projektů se nezapisuje)."""
    if is_library(p):
        return knihovna.ratings_file(lib_root(p))
    return state / "hodnoceni_fitu" / f"{pid}.csv"


def with_ratings(d, path):
    problems = []
    ratings = knihovna.load_ratings(path, problems)      # jen čtení; zápis hodnocení dál kontroluje přísně
    if problems:
        d.setdefault("issues", [])[:0] = ["Hodnocení fitů: " + p for p in problems[:5]]
    for row in d["items"]:
        if "/fit_" in row["id"]:
            key = knihovna.fit_key(row.get("tic"), row.get("cadence"), row["id"].rsplit("/", 1)[-1])
            hit = ratings.get(key) or {}
            row.update(rating_key=key, rating=hit.get("hodnoceni", ""), rating_note=hit.get("poznamka", ""))
    d["ratings_file"] = str(path)
    return d


def library_orbit_dir(p, directory, fit_id):
    """Pro galerii všech hvězd: složka orbit hvězdy, ke které fit patří."""
    if is_library(p) and same_dir(directory, library_all_orbits(p)) and isinstance(fit_id, str) and fit_id.startswith("TIC_"):
        star = fit_id.split("/", 1)[0]
        if re.fullmatch(r"TIC_[0-9]+", star):
            return lib_stars(p) / star / "orbita"
    return Path(directory)


def gallery(root, targets=(), stars=None):
    existing(root, "dir", "Složka orbit")
    d = orbit_gallery.collect(root, root / "prehled_orbit.html", stars)
    if targets:
        ids = set(targets)
        d["items"] = [row for row in d["items"] if chosen_tic(row["tic"], ids)]
    for row in d["items"]:
        row["image"] = bool(row.get("image"))
        row["links"] = [filename for filename in sorted(FIT_FILES)
                        if row["id"].startswith(("TIC_", "DEMO/")) and (root / row["id"] / filename).is_file()]
    d["global_links"] = list(d["global_links"])
    return d


def artifact(root, data):
    fid, name = data.get("fit"), data.get("file")
    if not isinstance(fid, str) or not re.fullmatch(r"(?:TIC_[0-9]+|DEMO)/[0-9a-zA-Z_.-]+/fit_[a-zA-Z0-9_-]+", fid):
        raise Problem("Neplatný identifikátor fitu.")
    if not isinstance(name, str) or name not in FIT_FILES:
        raise Problem("Neznámý typ souboru.")
    path = root / fid / name
    if not inside(path, root):
        raise Problem("Výsledek není ve zvolené složce.", 403)
    return path


def file_picker(start, kind):
    home = Path.home()
    p = path_value(start or str(home), "procházená cesta")
    while not p.is_dir() and p.parent != p:
        p = p.parent
    files, dirs = [], []
    try:
        for x in sorted(p.iterdir(), key=lambda y: y.name.casefold()):
            if x.name.startswith("."):
                continue
            try:
                if x.is_dir():
                    dirs.append(x.name)
                elif kind == "file" and x.is_file() and x.suffix.lower() in {".txt", ".csv", ".dat", ".json"}:
                    files.append(x.name)
            except OSError:
                continue
    except OSError as exc:
        raise Problem(f"Složku nelze otevřít: {exc}") from exc
    return dict(path=str(p), parent=str(p.parent), home=str(home), drives=portable.drives(),
                sep=os.sep, entries=([{"name": n, "dir": True} for n in dirs[:500]]
                 + [{"name": n, "dir": False} for n in files[:500]]), clipped=len(dirs) > 500 or len(files) > 500)


class StudioServer(ThreadingHTTPServer):
    classification_lock = threading.Lock()
    daemon_threads = True

    def __init__(self, port, projects, jobs):
        super().__init__(("127.0.0.1", port), Handler)
        self.origin = f"http://127.0.0.1:{self.server_port}"
        self.token = secrets.token_urlsafe(34)
        self.focus_key = secrets.token_urlsafe(24)   # jen pro „přenes okno do popředí“ z druhého spuštění
        self.focus = None
        self.window_state = lambda: "none"
        self.ui_seen = False
        self.fallback_window = None
        self.window_manager = None
        self.busy = lambda: False
        self.projects, self.jobs = projects, jobs
        self.html = (WEB / "index.html").read_bytes().replace(b"__TESS_SESSION__", self.token.encode("ascii")).replace(b"__TAUFIT_VERSION__", VERSION.encode("ascii"))


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def send(self, code, body, mime, filename=None):
        self.send_response(code)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        if mime.startswith("text/html"):
            # Vlastní okno (pywebview) komunikuje se stránkou přes eval; povolíme ho jen jemu.
            script = "'self' 'unsafe-eval'" if okno.USER_AGENT_MARK in self.headers.get("User-Agent", "") else "'self'"
            self.send_header("Content-Security-Policy",
                             f"default-src 'none'; script-src {script}; style-src 'self'; connect-src 'self'; "
                             "img-src 'self' blob: data:; frame-src http://127.0.0.1:*; frame-ancestors 'none'; "
                             "base-uri 'none'; form-action 'none'")
        if filename:
            safe_name = re.sub(r"[^a-zA-Z0-9_.-]", "_", filename)
            self.send_header("Content-Disposition", f'attachment; filename="{safe_name}"')
        self.end_headers()
        self.wfile.write(body)

    def obj(self, body, status=200):
        self.send(status, json.dumps(body, ensure_ascii=False, allow_nan=False).encode(), "application/json; charset=utf-8")

    def read_body(self):
        try:
            size = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            size = 0
        if not 0 < size <= 1200000 or self.headers.get_content_type() != "application/json":
            raise Problem("Očekávám krátký JSON.", 415)
        d = json.loads(self.rfile.read(size))
        if not isinstance(d, dict):
            raise Problem("Neplatná data.")
        return d

    def route(self, method):
        server = self.server
        if self.headers.get("Host") != f"127.0.0.1:{server.server_port}":
            raise Problem("Otevři přesnou místní adresu vypsanou v terminálu.", 403)
        if self.headers.get("Sec-Fetch-Site") == "cross-site":
            raise Problem("Použij přímo místní stránku aplikace.", 403)
        url = urlsplit(self.path)
        q = {k: v[0] for k, v in parse_qs(url.query).items()}
        route = url.path
        if method == "GET" and route == "/":
            return self.send(200, server.html, "text/html; charset=utf-8")
        if method == "GET" and route in {"/studio.js", "/studio.css", "/favicon.svg"}:
            mime = {"/studio.js": "application/javascript; charset=utf-8", "/studio.css": "text/css; charset=utf-8",
                    "/favicon.svg": "image/svg+xml"}[route]
            return self.send(200, (WEB / route[1:]).read_bytes(), mime)
        if method == "GET" and route == "/api/health":
            if not secrets.compare_digest(self.headers.get("X-TauFit-Focus", ""), server.focus_key):
                raise Problem("Neplatný požadavek.", 403)
            return self.obj({"window": server.window_state(), "ui": server.ui_seen, "pid": os.getpid()})
        if method == "GET" and route == "/api/window":
            if not secrets.compare_digest(self.headers.get("X-TauFit-Focus", ""), server.focus_key):
                raise Problem("Neplatný požadavek.", 403)
            manager = server.window_manager
            if q.get("op") == "busy":
                return self.obj({"busy": bool(server.busy())})
            orders = manager.take() if manager else {"focus": False, "quit": False}
            return self.obj(orders)
        if method == "POST" and route == "/api/focus":
            if not secrets.compare_digest(self.headers.get("X-TauFit-Focus", ""), server.focus_key):
                raise Problem("Neplatný požadavek.", 403)
            done = bool(server.focus and server.focus())
            return self.obj({"focused": done})
        if not secrets.compare_digest(self.headers.get("X-Tess-Session", ""), server.token):
            raise Problem("Neplatná relace. Obnov stránku.", 403)
        if not server.ui_seen:
            server.ui_seen = True
            print("Rozhraní načteno a komunikuje s programem.", flush=True)
        if method == "POST":
            if self.headers.get("Origin") != server.origin:
                raise Problem("Neplatný původ požadavku.", 403)
            body = self.read_body()
            if route == "/api/projects":
                return self.obj({"id": server.projects.save(body), "projects": server.projects.list()})
            if route == "/api/projects/quick":
                return self.obj({"id": server.projects.quick(body), "projects": server.projects.list()})
            if route == "/api/open":
                folder = allowed_folder(server.projects.get(body.get("id")), body.get("path"))
                try:
                    portable.open_folder(folder)
                except OSError as exc:
                    raise Problem(f"Složku nelze otevřít: {exc}") from exc
                return self.obj({"opened": str(folder)})
            if route == "/api/quit":
                if any(j["status"] in {"running", "stopping"} and j["role"] != "review"
                       for j in server.jobs.summaries(None)) and body.get("force") is not True:
                    raise Problem("Běží výpočetní úloha. Zastav ji, nebo potvrď ukončení.", 409)
                try:
                    self.obj({"ok": True})
                    self.wfile.flush()
                finally:
                    server.shutdown()
                return
            if route == "/api/targets":
                mode = enum(body, "mode", {"single", "txt", "all"}, "single")
                if any(j["project"] == body.get("id") and j["role"] == "review" and j["status"] in {"running", "stopping"}
                       for j in server.jobs.summaries(body.get("id"))):
                    raise Problem("Nejdřív zavři běžící ruční revizi na její kartě.", 409)
                return self.obj({"targets": server.projects.select(body.get("id"), mode, body.get("text"))})
            if route == "/api/start":
                kind, pid, options = body.get("kind"), body.get("id"), body.get("options", {})
                if not isinstance(kind, str) or kind not in ACTIONS or not isinstance(options, dict):
                    raise Problem("Neplatný krok aplikace.")
                profile = server.projects.get(pid)
                ids = profile.get("targets") or []
                if "expected_targets" in body and body["expected_targets"] != ids:
                    raise Problem("Výběr hvězd se mezitím změnil. Obnov projekt a zkontroluj výběr.", 409)
                tfile = server.projects.target_list(pid, ids)
                single_fit = kind == "fit" and options.get("source") == "single"
                if (kind in {"inventory", "download", "analysis_new", "analysis_resume", "reference_plots", "fit", "catalog", "auto", "variability", "pm_plots", "pm_replot", "orbit_plots", "replot", "complete"}
                        and not ids and not single_fit and not flag(options, "all_confirmed")):
                    raise Problem("Vyber TIC nebo TXT. Pro celý existující projekt výslovně povol hromadný běh.")
                cmd = build(profile, kind, options, server.origin, tfile)
                return self.obj(server.jobs.start(pid, kind, cmd, styl_grafu.load(plot_settings_path(profile, pid, server.projects.state))).view(), 201)
            if route in {"/api/classification/verdict", "/api/classification/rules", "/api/classification/export"}:
                profile = server.projects.get(body.get("id"))
                if not is_library(profile):
                    raise Problem("Klasifikace dvojhvězd je v knihovně hvězd.")
                root = lib_root(profile)
                with server.classification_lock:
                    if "expected_rules" in body and body["expected_rules"] != klasifikace.rules_id(klasifikace.load_rules(root)):
                        raise Problem("Pravidla se mezitím změnila. Obnov klasifikaci.", 409)
                    if route == "/api/classification/verdict":
                        result = ClassCache.get(root)
                        tic = knihovna.tic_name(str(body.get("tic", "")))
                        row = next((r for r in result["rows"] if r["tic"] == tic), None)
                        if row is None:
                            raise Problem("Hvězda v projektu není.", 404)
                        if "expected_manual" in body and body["expected_manual"] != row.get("manual"):
                            raise Problem("Verdikt se mezitím změnil. Obnov detail a zkontroluj změny.", 409)
                        if "expected_fit" in body and body["expected_fit"] != (row.get("fit") or {}).get("id", ""):
                            raise Problem("Vybraný orbitální fit se změnil. Obnov klasifikaci.", 409)
                        saved = klasifikace.save_verdict(root, tic, str(body.get("verdict") or ""), str(body.get("reason") or ""),
                                                         str(body.get("method") or ""), row["proposal"],
                                                         (row.get("fit") or {}).get("id", ""), result["rules_version"])
                        ClassCache.invalidate(root)
                        return self.obj({"tic": tic, "manual": saved})
                    if route == "/api/classification/rules":
                        values = body.get("rules")
                        if not isinstance(values, dict):
                            raise Problem("Chybí pravidla klasifikace.")
                        rules = klasifikace.save_rules(root, values)
                        ClassCache.invalidate(root)
                        return self.obj({"rules": rules, "rules_version": klasifikace.rules_id(rules)})
                    run, data = klasifikace.export(root, StarCache.get(root))
                    return self.obj({"run": str(run), "rows": len(data["rows"]), "counts": data["counts"]})
            if route == "/api/rating":
                profile = server.projects.get(body.get("id"))
                value = body.get("value") or ""
                note = body.get("note")
                if not isinstance(body.get("key"), str) or not isinstance(value, str) or note is not None and not isinstance(note, str):
                    raise Problem("Neplatné hodnocení fitu.")
                path = ratings_path(profile, body.get("id"), server.projects.state)
                with knihovna.manual_lock:
                    ratings = knihovna.save_rating(path, body["key"], value, note)
                    if is_library(profile):
                        StarCache.changed()
                        knihovna.apply_ratings(lib_root(profile), ratings)
                return self.obj({"key": body["key"], "rating": value, "file": str(path)})
            if route == "/api/plots":
                profile = server.projects.get(body.get("id"))
                saved = styl_grafu.save(plot_settings_path(profile, body.get("id"), server.projects.state), body.get("values"))
                return self.obj({"plots": saved})
            if route == "/api/classification/leave":
                profile = server.projects.get(body.get("id"))
                if is_library(profile):      # detail hvězdy se zavřel nebo přešel jinam
                    Drawing.leave(lib_root(profile), str(body.get("tic") or ""))
                return self.obj({})
            if route in {"/api/fits", "/api/fits/cleanup"}:
                profile = server.projects.get(body.get("id"))
                if not is_library(profile):
                    raise Problem("Starší fity jde uklízet jen v knihovně hvězd.")
                root = lib_root(profile)
                if route == "/api/fits/cleanup":
                    tics = body.get("tics")
                    if tics is not None and (not isinstance(tics, list) or not tics or len(tics) > 100000):
                        raise Problem("Vyber hvězdy, u kterých se mají starší fity uklidit.")
                    if body.get("dry") is True:
                        return self.obj(historie_fitu.cleanup(root, tics, dry=True))
                if any(j["status"] in {"running", "stopping"} and j["role"] != "review" for j in server.jobs.summaries(body.get("id"))):
                    raise Problem("V projektu právě běží úloha. Počkej na její konec, nebo ji zastav.", 409)
                try:
                    if route == "/api/fits/cleanup":
                        result = historie_fitu.cleanup(root, tics)
                    else:
                        action = {"remove": historie_fitu.remove, "restore": historie_fitu.restore, "delete": historie_fitu.delete,
                                  "delete_trial": historie_fitu.delete_trial}.get(body.get("action"))
                        refs = body.get("refs")
                        if action is None or not isinstance(refs, list) or not refs or not all(isinstance(r, str) for r in refs):
                            raise Problem("Neplatná akce s fity.")
                        result = {"fits": action(root, body.get("tic", ""), refs)}
                finally:
                    StarCache.changed()
                return self.obj(result)
            if route in {"/api/stars/remove", "/api/stars/restore"}:
                profile = server.projects.get(body.get("id"))
                if not is_library(profile):
                    raise Problem("Odebírat hvězdy jde jen v knihovně hvězd.")
                if any(j["status"] in {"running", "stopping"} for j in server.jobs.summaries(body.get("id"))):
                    raise Problem("V projektu právě běží úloha. Počkej na její konec, nebo ji zastav.", 409)
                root = lib_root(profile)
                if route == "/api/stars/restore":
                    restored, skipped = knihovna.restore_stars(root)
                    StarCache.changed()
                    return self.obj({"restored": restored, "skipped": skipped})
                tics = body.get("tics")
                if not isinstance(tics, list) or not tics or len(tics) > 100000:
                    raise Problem("Vyber hvězdy, které se mají z projektu odebrat.")
                try:
                    names = sorted({knihovna.tic_name(str(t)) for t in tics}, key=lambda t: int(t[4:]))
                except ValueError as exc:
                    raise Problem("Neplatné TIC.") from exc
                moved, dest = knihovna.remove_stars(root, names)
                gone = {t[4:] for t in moved}
                left = [t for t in (profile.get("targets") or []) if t not in gone]
                if left != (profile.get("targets") or []):
                    # odebrané hvězdy nezůstanou ve výběru, jinak by je „Stáhnout“ přidalo zpátky
                    if left:
                        server.projects.select(body.get("id"), "txt", "\n".join(left))
                    else:
                        server.projects.select(body.get("id"), "all", "")
                StarCache.changed()
                return self.obj({"removed": moved, "folder": str(dest)})
            if route == "/api/stop":
                job = server.jobs.get(body.get("job"))
                job.stop()
                return self.obj(job.view())
            raise Problem("Neznámý požadavek.", 404)
        if route == "/api/projects":
            return self.obj(server.projects.list())
        if route == "/api/picker":
            return self.obj(file_picker(q.get("path"), q.get("kind")))
        if route == "/api/job":
            return self.obj(server.jobs.get(q.get("job")).view())
        pid = q.get("id")
        p = server.projects.get(pid)
        if route == "/api/state":
            return self.obj(state_for(p) | {"plots": styl_grafu.load(plot_settings_path(p, pid, server.projects.state)),
                                            "plots_default": styl_grafu.DEFAULTS, "plots_labels": styl_grafu.LABELS})
        if route in {"/api/fits", "/api/fits/image", "/api/fits/export"}:
            if not is_library(p):
                raise Problem("Přehled starších fitů je v knihovně hvězd.")
            if route == "/api/fits/export":
                path, count = historie_fitu.export(lib_root(p))
                if not count:
                    raise Problem("Žádná hvězda zatím nemá starší fit k porovnání.", 404)
                self.send(200, limited(path), "text/csv; charset=utf-8", filename="porovnani_fitu.csv")
                return
            tic = knihovna.tic_name(q.get("tic", ""))
            existing(lib_stars(p) / tic, "dir", "Hvězda")
            if route == "/api/fits":
                return self.obj(historie_fitu.history(lib_root(p), tic))
            path = historie_fitu.image_path(lib_root(p), tic, q.get("ref", ""))
            if path is None:
                raise Problem("Graf fitu není k dispozici.", 404)
            self.send(200, limited(path, 32 * 1024 * 1024), "image/png")
            return
        if route == "/api/jobs":
            return self.obj(server.jobs.summaries(pid))
        if route in {"/api/table", "/api/table-file"}:
            key = q.get("key")
            path = tables(p).get(key)
            if key == "candidates" and q.get("active") == "1":
                path = effective_analysis(p) / "PM_grafy/revize/kandidati_pro_fit.csv"
            if key in {"orbits", "errors", "catalog", "catalog_test"} and q.get("directory"):
                root = normalized_fit_dir(p, q)
                path = root / {"orbits": "souhrn_orbit.csv", "errors": "chyby.csv", "catalog": "vlastnosti_kandidatu.csv",
                               "catalog_test": "vlastnosti_kandidatu_zkouska.csv"}[key]
            if not path:
                raise Problem("Neznámý typ přehledu.", 404)
            existing(path, "file", "Tabulka")
            if route == "/api/table-file":
                return self.send(200, limited(path), "text/csv; charset=utf-8", filename=path.name)
            return self.obj(read_csv(path, q.get("q", ""), targets=p.get("targets") or ()))
        if route in {"/api/analysis-index", "/api/analysis-file"}:
            scoped = q.get("source") == "scoped"
            root = lib_stars(p) if is_library(p) else effective_analysis(p) if scoped else Path(p["pm"])
            existing(root, "dir", "Složka výsledků analýzy")
            # detail hvězdy v knihovně ukazuje kteroukoli hvězdu, ne jen aktuální výběr
            ids = set() if is_library(p) and q.get("source") == "star" else set(p.get("targets") or ())
            if route == "/api/analysis-index":
                return self.obj(analysis_index(root, ids))
            pair = q.get("group", "")
            match = re.fullmatch(r"(TIC_[0-9]+)/([0-9]+(?:\.[0-9]+)?(?:min|s|sec))", pair, re.I)
            name = q.get("file")
            if not match or name not in ANALYSIS_FILES or (ids and not chosen_tic(match[1], ids)):
                raise Problem("Neplatný výsledek analýzy.")
            star, cad = match.groups()
            possibles = [root / star / loc / cad for loc in ("analyza", "tess_ls_results", "")]
            folder = next((f for f in possibles if analysis_path(f, ANALYSIS_FILES[name]).is_file()), None)
            if folder is None:
                raise Problem("Soubor výsledků nebyl nalezen.", 404)
            path = analysis_path(folder, ANALYSIS_FILES[name])
            if not (inside(path, root) or inside(path, knihovna.read_folder(folder))):
                raise Problem("Soubor je mimo složku výsledků.", 403)
            mime = {".png": "image/png", ".json": "application/json; charset=utf-8"}.get(path.suffix, "text/csv; charset=utf-8")
            return self.send(200, limited(path, 32 * 1024 * 1024), mime, None if path.suffix in {".png", ".json"} else path.name)
        if route == "/api/stars":
            if not is_library(p):
                return self.obj({"library": False, "stars": []})
            removed = sum(1 for _ in (lib_root(p) / "odebrane").glob("*/TIC_*"))
            root = lib_root(p)
            rows = StarCache.get(root, q.get("refresh") == "1", preview=q.get("preview") == "1")
            with StarCache.lock:
                key = _norm(root)
                preview = rows is not StarCache.rows.get(key) or StarCache.stamp.get(key) != StarCache.generation
            return self.obj({"library": True, "stars": rows, "preview": preview,
                             "removed_count": removed,
                             "selected": p.get("targets") or [], "root": str(lib_root(p))})
        if route == "/api/star":
            if not is_library(p):
                raise Problem("Detail hvězdy je jen v knihovně hvězd.")
            tic = knihovna.tic_name(q.get("tic", ""))
            star = lib_stars(p) / tic
            existing(star, "dir", "Hvězda")
            variability = [r for r in knihovna.read_csv(lib_overview(p) / "promennost" / "charakteristiky_modu.csv")
                           if r.get("tic", "").upper() == tic.upper()]
            orbit = star / "orbita"
            archive = sorted((d.parent.name + "/" + d.name for d in star.glob("archiv/*/*")
                              if d.is_dir() and d.parent.name != historie_fitu.REMOVED), reverse=True)
            return self.obj(dict(
                tic=tic, folder=str(star), groups=analysis_index(lib_stars(p), {tic[4:]}),
                data=sorted({d.name for d in star.glob("data/*") if (knihovna.read_folder(d) / "metadata.json").is_file()},
                            key=knihovna._cad_key),
                variability=[{k: r.get(k, "") for k in ("cadence", "mode", "frequency_d_inv", "amp_modulation_index",
                                                         "delay_rms_s")} | {"labels": anglicky.cesky(r.get("labels", ""))}
                             for r in variability],
                orbit=str(orbit) if (orbit / "souhrn_orbit.csv").is_file() else "", archive=archive))
        if route in {"/api/sensitivity", "/api/sensitivity/figure"}:
            if not is_library(p):
                raise Problem("Obecná citlivost je v knihovně hvězd.")
            import citlivost_obecna
            meta, folder = citlivost_obecna.latest(lib_root(p))
            if route == "/api/sensitivity":
                return self.obj({"summary": meta, "folder": str(folder)})
            name = q.get("name", "")
            if not meta or name not in (meta.get("grafy") or []):
                raise Problem("Graf neexistuje.", 404)
            return self.send(200, limited(folder / name, 32 * 1024 * 1024), "image/png")
        if route in {"/api/statistics", "/api/statistics/figure"}:
            if not is_library(p):
                raise Problem("Statistika vzorku je v knihovně hvězd.")
            folder = lib_overview(p) / "statistika"
            meta = json_file(folder / "souhrn.json", 50 * 1024 * 1024) if (folder / "souhrn.json").is_file() else None
            if route == "/api/statistics":
                return self.obj({"summary": meta, "folder": str(folder)})
            name = q.get("name", "")
            if not meta or name not in (meta.get("grafy") or []):
                raise Problem("Graf neexistuje.", 404)
            return self.send(200, limited(folder / "grafy" / name, 32 * 1024 * 1024), "image/png")
        if route == "/api/classification/models-plot":
            if not is_library(p):
                raise Problem("Klasifikace dvojhvězd je v knihovně hvězd.")
            try:
                name = knihovna.tic_name(q.get("tic", ""))
            except ValueError as exc:
                raise Problem("Neplatné TIC.") from exc
            path = klasifikace.classification_dir(lib_root(p)) / "modely" / f"{name}.png"
            if not path.is_file():
                raise Problem("Graf modelů zatím není. Spusť Porovnat modely.", 404)
            self.send(200, limited(path, 32 * 1024 * 1024), "image/png",
                      filename=f"{name}_models.png" if q.get("download") == "1" else None)
            return
        if route in {"/api/classification/lines", "/api/classification/lines-plot", "/api/classification/period-orbit"}:
            if not is_library(p):
                raise Problem("Klasifikace dvojhvězd je v knihovně hvězd.")
            try:
                name = knihovna.tic_name(q.get("tic", ""))
            except ValueError as exc:
                raise Problem("Neplatné TIC.") from exc
            import primka_a_orbita
            P = None
            if route == "/api/classification/period-orbit":
                P = float_value(q, "P", .1, 1e6)
                if P is None:
                    raise Problem("Neplatná perioda.")
            if route != "/api/classification/lines-plot":
                row = next((r for r in ClassCache.get(lib_root(p))["rows"] if r["tic"] == name), None)
                if not row or not row.get("fit"):
                    raise Problem("Hvězda nemá aktuální orbitální fit.", 404)
                meta = Drawing.get(server.jobs.python, lib_root(p), name, row, styl_grafu.load(plot_settings_path(p, pid, server.projects.state)), P)
                if P is None:
                    return self.obj(meta)
                path = primka_a_orbita.result_dir(lib_root(p)) / (primka_a_orbita.period_name(name, P) + ".png")
                return self.send(200, limited(path, 32 * 1024 * 1024), "image/png",
                                 filename=f"{name}_P{P:.0f}d.png" if q.get("download") == "1" else None)
            periods = q.get("kind") == "periods"
            path = primka_a_orbita.result_dir(lib_root(p)) / (f"{name}_periody.png" if periods else f"{name}.png")
            if not path.is_file():
                raise Problem("Graf zatím není nakreslený.", 404)
            return self.send(200, limited(path, 32 * 1024 * 1024), "image/png",
                             filename=f"{name}_{'periods' if periods else 'lines'}.png" if q.get("download") == "1" else None)
        if route in {"/api/classification/period", "/api/classification/period-plot"}:
            if not is_library(p):
                raise Problem("Klasifikace dvojhvězd je v knihovně hvězd.")
            try:
                name = knihovna.tic_name(q.get("tic", ""))
            except ValueError as exc:
                raise Problem("Neplatné TIC.") from exc
            import profil_periody
            if route == "/api/classification/period":
                row = next((r for r in ClassCache.get(lib_root(p))["rows"] if r["tic"] == name), None)
                saved = profil_periody.current(lib_root(p), name, ((row or {}).get("fit") or {}).get("key"))
                return self.obj(dict(tic=name, period=saved and dict(saved, verdict=profil_periody.digest(saved))))
            path = profil_periody.result_dir(lib_root(p)) / f"{name}.png"
            if not path.is_file():
                raise Problem("Kontrola periody zatím neproběhla.", 404)
            return self.send(200, limited(path, 32 * 1024 * 1024), "image/png",
                             filename=f"{name}_period_check.png" if q.get("download") == "1" else None)
        if route in {"/api/classification", "/api/classification/star"}:
            if not is_library(p):
                raise Problem("Klasifikace dvojhvězd je v knihovně hvězd.")
            if route == "/api/classification" and q.get("refresh") == "1":
                StarCache.changed()
            result = ClassCache.get(lib_root(p))
            if route == "/api/classification":
                return self.obj(classification_summary(result))
            try:
                tic = knihovna.tic_name(q.get("tic", ""))
            except ValueError as exc:
                raise Problem("Neplatné TIC.") from exc
            row = next((r for r in result["rows"] if r["tic"] == tic), None)
            if row is None:
                raise Problem("Hvězda v projektu není.", 404)
            return self.obj(dict(row, classes=klasifikace.CLASSES, quality_names=klasifikace.QUALITY,
                                 orbits_dir=str(library_all_orbits(p))))
        if route == "/api/runs":
            return self.obj({"runs": list_runs(p)})
        if route == "/api/gallery":
            root = normalized_fit_dir(p, q)
            rated = ratings_path(p, pid, server.projects.state)
            if is_library(p) and same_dir(root, library_all_orbits(p)):
                return self.obj(with_ratings(library_gallery(p), rated) | {"directory": str(root), "exported": False})
            source = orbit_source(root)
            if source != root:   # knihovna: orbity hvězdy ze staršího projektu – jen její podsložka
                return self.obj(with_ratings(gallery(source, (root.parent.name[4:],), [root.parent.name]), rated) | {"directory": str(root), "exported": False})
            return self.obj(with_ratings(gallery(root, () if root.name == "orbitalni_fity_demo" or is_library(p) else p.get("targets") or ()), rated) | {"directory": str(root), "exported": (root / "prehled_orbit.html").is_file()})
        if route == "/api/artifact":
            directory = library_orbit_dir(p, normalized_fit_dir(p, q), q.get("fit"))
            path = artifact(orbit_source(directory), q)
            if q.get("file") == "orbita.png":   # knihovna: překreslený graf (periodogram ve frekvenci) má přednost
                path = knihovna.replot_override(directory, q.get("fit", "")) or path
            suffix = path.suffix
            mime = {".png": "image/png", ".json": "application/json; charset=utf-8",
                    ".csv": "text/csv; charset=utf-8"}.get(suffix, "text/plain; charset=utf-8")
            blob = limited(path, 32 * 1024 * 1024 if suffix == ".png" else CAP)
            self.send(200, blob, mime, filename=path.name if q.get("download") == "1" else None)
            return
        raise Problem("Stránka nebyla nalezena.", 404)

    def call(self, method):
        try:
            self.route(method)
        except (BrokenPipeError, ConnectionResetError):
            return
        except (Problem, ValueError, UnicodeError, OSError, KeyError, TypeError, csv.Error) as exc:
            status = exc.status if isinstance(exc, Problem) else 400
            try:
                self.obj({"error": str(exc)}, status)
            except (BrokenPipeError, ConnectionResetError):
                return
        except Exception as exc:       # chyba v programu: říct to, ne zavřít spojení (okno by hlásilo, že TauFit neběží)
            detail = traceback.format_exc()
            print(f"[TauFit] Neočekávaná chyba při {method} {urlsplit(self.path).path}:\n{detail}", file=sys.stderr, flush=True)
            place = traceback.extract_tb(exc.__traceback__)[-1]
            try:
                self.obj({"error": f"Neočekávaná chyba programu (TauFit běží dál): {type(exc).__name__}: {str(exc)[:200]} "
                                   f"[{Path(place.filename).name}:{place.lineno}]. Zkopíruj tuhle hlášku."}, 500)
            except (BrokenPipeError, ConnectionResetError, OSError):
                return

    def do_GET(self):
        self.call("GET")

    def do_POST(self):
        self.call("POST")


class AlreadyRunning(Exception):
    pass


@contextmanager
def studio_lock(state):
    try:
        context = portable.exclusive_lock(state / ".studio.lock")
        context.__enter__()
    except BlockingIOError:
        raise AlreadyRunning() from None
    try:
        try:
            (state / "taufit.pid").write_text(str(os.getpid()), encoding="ascii")
        except OSError:
            pass
        yield
    finally:
        try:
            (state / "taufit.pid").unlink(missing_ok=True)
        except OSError:
            pass
        context.__exit__(None, None, None)


def running_info(state, wait=0.):
    """Údaje o už běžící instanci. Když se teprve spouští, chvíli počká na server.json."""
    deadline = time.monotonic() + wait
    while True:
        try:
            info = json.loads((state / "server.json").read_text(encoding="utf-8"))
            if re.fullmatch(r"http://127\.0\.0\.1:[1-9]\d{0,4}/", str(info.get("address", ""))):
                return info
        except (OSError, ValueError, AttributeError):
            pass
        if time.monotonic() >= deadline:
            return None
        time.sleep(.5)


def running_address(state):
    info = running_info(state)
    return info["address"] if info else None


def health_of(info, timeout=5):
    """Stav běžící instance, nebo None, když neodpovídá (zaseklá nebo starší verze bez /api/health)."""
    from urllib.request import Request, urlopen
    try:
        request = Request(info["address"] + "api/health", headers={"X-TauFit-Focus": info.get("focus_key", "")})
        with urlopen(request, timeout=timeout) as response:
            return json.loads(response.read())
    except Exception:
        return None


def lock_holder(state):
    try:
        return int((state / "taufit.pid").read_text(encoding="ascii").strip())
    except (OSError, ValueError):
        return None


def second_launch(a, state):
    """Další spuštění, když TauFit už běží. Vrací True (vyřízeno) nebo False (zaseklou instanci
    jsme ukončili a je třeba spustit novou)."""
    info = running_info(state, wait=0 if a.no_open else 20)
    health = health_of(info) if info else None
    # Pomalý první start (antivirus kontroluje soubory) není zaseknutí: neodpovídající proces
    # ukončíme až 90 s po jeho startu (stáří souboru taufit.pid).
    while health is None and not a.no_open:
        try:
            age = time.time() - (state / "taufit.pid").stat().st_mtime
        except OSError:
            break
        if age >= float(os.environ.get("TAUFIT_STUCK_AFTER", "90")):
            break
        time.sleep(2)
        info = running_info(state) or info
        health = health_of(info) if info else None
    deadline = time.monotonic() + 40
    while health and health.get("window") in {"starting", "loading"} and time.monotonic() < deadline:
        time.sleep(1)                       # vlastní okno se teprve načítá; jeho hlídač rozhodne
        health = health_of(info)
    if a.no_open and info:
        print(f"TauFit už běží: {info['address']}", flush=True)
        return True
    if health is None:
        pid = (info or {}).get("pid") or lock_holder(state)
        if pid and pid != os.getpid() and portable.is_taufit_process(pid):
            print(f"Běžící TauFit (pid {pid}) neodpovídá nebo je ze starší verze; ukončuji ho a spouštím znovu.",
                  flush=True)
            try:
                portable.kill_process_tree(pid)
            except (OSError, subprocess.SubprocessError) as exc:
                print(f"Ukončení se nepodařilo: {exc}", flush=True)
            for _ in range(40):
                if not portable.process_alive(pid):
                    break
                time.sleep(.25)
            for name in ("server.json", "taufit.pid"):
                (state / name).unlink(missing_ok=True)
            return False
        print("TauFit už běží, ale neodpovídá a nelze ho bezpečně ukončit. Ukonči ho ve Správci úloh.", flush=True)
        return True
    portable.allow_foreground()
    if health.get("window") in {"loaded", "fallback"} and focus_running(info):
        print("TauFit už běží; jeho okno je v popředí.", flush=True)
        return True
    # Běží s náhradním oknem (nebo vlastní okno není vidět): otevřít okno k běžící instanci.
    if a.browser or portable.open_app_window(info["address"], state) is None:
        portable.open_in_browser(info["address"])
    print(f"TauFit už běží: otevírám jeho okno ({info['address']}).", flush=True)
    return True


def focus_running(info):
    """Požádá běžící instanci, aby své okno přenesla do popředí."""
    from urllib.request import Request, urlopen
    try:
        request = Request(info["address"] + "api/focus", data=b"{}", method="POST",
                          headers={"X-TauFit-Focus": info.get("focus_key", ""), "Content-Type": "application/json"})
        with urlopen(request, timeout=10) as response:
            return bool(json.loads(response.read()).get("focused"))
    except Exception:
        return False


def open_ui(address, state, server, prefer_tab=False):
    """Samostatné okno aplikace; jeho zavřením se TauFit ukončí. Jinak karta prohlížeče."""
    time.sleep(.3)
    window = None if prefer_tab else portable.open_app_window(address, state)
    if window is None:
        portable.open_in_browser(address)
        return
    server.fallback_window = window
    started = time.monotonic()
    code = window.wait()
    if time.monotonic() - started < 4:
        # Prohlížeč okno předal jiné své instanci a skončil hned; zavření pak nepoznáme.
        print("Okno aplikace nelze sledovat; TauFit ukonči tlačítkem Ukončit.", flush=True)
        if code not in (0, None):
            portable.open_in_browser(address)
        return
    print("Okno aplikace bylo zavřeno.", flush=True)
    server.shutdown()


def serve(a, state):
    projects = Projects(state, a.disk.expanduser().resolve() if a.disk else None)
    jobs = Jobs(portable.engine_python())
    try:
        server = StudioServer(a.port if a.port is not None else 8765, projects, jobs)
    except OSError as exc:
        if a.port is not None or exc.errno != errno.EADDRINUSE:
            raise
        server = StudioServer(0, projects, jobs)
    with server:
        address = server.origin + "/"
        print(f"TauFit: {address}\nTerminál nech běžet. Ukončení: Ctrl+C nebo tlačítko Ukončit v aplikaci.", flush=True)

        def shutdown_signal(*_):
            raise KeyboardInterrupt

        if hasattr(signal, "SIGTERM"):
            signal.signal(signal.SIGTERM, shutdown_signal)
        stopped = threading.Event()

        def serve_loop():
            try:
                server.serve_forever(poll_interval=.3)
            finally:
                stopped.set()

        def publish(native_window):
            try:
                atomic_json(state / "server.json", {"address": address, "pid": os.getpid(), "native": native_window,
                                                    "focus_key": server.focus_key})
            except OSError:
                pass

        # Hned zveřejnit adresu: další spuštění se může ptát na stav, i když okno teprve vzniká.
        server.window_state = lambda: "starting"
        publish(False)
        threading.Thread(target=serve_loop, daemon=True).start()
        wanted = not a.no_open and not a.browser and not a.app_window
        native = wanted and okno.available() and okno.native_allowed(state)
        if wanted and not native:
            print("Vlastní okno se nepoužije (na tomto počítači dříve selhalo nebo není k dispozici); "
                  "otevírám náhradní okno.", flush=True)
        server.busy = lambda: any(j.active() and j.cmd.role != "review" for j in list(jobs.jobs))

        def focus_fallback():
            return bool(server.fallback_window and server.fallback_window.poll() is None
                        and portable.focus_window_of_pid(server.fallback_window.pid))

        def use_fallback():
            server.window_manager = None
            server.focus = focus_fallback
            server.window_state = lambda: "fallback"
            publish(False)
            threading.Thread(target=open_ui, args=(address, state, server, a.browser), daemon=True).start()

        if a.no_open:
            server.window_state = lambda: "none"
            publish(False)
        elif not native:
            use_fallback()
        try:
            if native:
                # Okno běží v samostatném procesu; když zamrzne nebo spadne, otevře se náhradní okno.
                manager = okno.Manager(server, address, state)
                server.window_manager = manager
                server.focus = manager.focus
                server.window_state = lambda: manager.status
                publish(True)
                outcome = manager.run(stopped)
                if outcome == "closed":
                    print("Okno aplikace bylo zavřeno.", flush=True)
                    server.shutdown()
                elif outcome == "failed":
                    use_fallback()
            while not stopped.wait(.5):
                pass
        except KeyboardInterrupt:
            pass
        finally:
            print("\nUkončuji TauFit.", flush=True)
            if not stopped.is_set():
                threading.Thread(target=server.shutdown, daemon=True).start()
            jobs.close()
            (state / "server.json").unlink(missing_ok=True)


def utf8_console():
    """Výpisy v UTF-8 i v konzoli Windows s cp1250/cp1252; nikdy kvůli nim nespadnout."""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError, OSError):
            pass


def log_to_file(state):
    """Bez konzole (ikona ve Windows, dvojklik na Linuxu) jde výpis do state/taufit.log."""
    import faulthandler
    import platform
    path = state / "taufit.log"
    try:
        if path.is_file() and path.stat().st_size > 2_000_000:
            os.replace(path, path.with_suffix(".log.1"))
        stream = path.open("a", encoding="utf-8", errors="replace", buffering=1)
    except OSError:
        return None
    sys.stdout = sys.stderr = stream
    faulthandler.enable(stream)
    print(f"\n===== TauFit {time.strftime('%Y-%m-%d %H:%M:%S')} | pid {os.getpid()} | "
          f"{platform.platform()} | Python {platform.python_version()} | {sys.executable}", flush=True)
    return path


def cli():
    utf8_console()
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--port", type=int, default=None, help="Výchozí 8765, jinak volný port; 0 = automaticky")
    p.add_argument("--no-open", action="store_true", help="Jen vypíše místní adresu")
    p.add_argument("--app-window", action="store_true",
                   help="Náhradní okno přes Edge/Chrome místo vlastního okna (když vlastní okno nefunguje)")
    p.add_argument("--browser", action="store_true",
                   help="Otevřít v běžné kartě prohlížeče místo samostatného okna aplikace")
    p.add_argument("--state-dir", type=Path, help="Kam ukládat nastavení projektů")
    p.add_argument("--disk", type=Path, default=None,
                   help="Základ pro předvolby JIH a SEVER (výchozí: původní disk, pokud je připojený)")
    a = p.parse_args()
    if sys.version_info < (3, 10):
        p.error("Použij Python 3.10 nebo novější.")
    if a.port is not None and not 0 <= a.port <= 65535:
        p.error("Port musí být 0 až 65535.")
    state = a.state_dir or portable.config_dir()
    state = state.expanduser().resolve()
    if sys.stdout is None or os.environ.get("TAUFIT_LOG"):
        try:
            state.mkdir(mode=0o700, parents=True, exist_ok=True)
        except OSError:
            pass
        log_to_file(state)
    if a.state_dir is None:
        try:
            moved = portable.migrate_config(state)
            if moved:
                print(f"Převzaty projekty z dřívější verze: {moved}", flush=True)
        except OSError as exc:
            print(f"Projekty z dřívější verze se nepodařilo převzít: {exc}", flush=True)
    try:
        state.mkdir(mode=0o700, parents=True, exist_ok=True)
        for attempt in range(3):
            try:
                with studio_lock(state):
                    serve(a, state)
                break
            except AlreadyRunning:
                # Typicky opakované kliknutí na ikonu, nebo zaseklý proces ze starší verze.
                if second_launch(a, state):
                    return
                time.sleep(1)
        else:
            p.exit(2, "Chyba: TauFit se nepodařilo spustit, protože jiný proces drží jeho zámek. "
                      "Ukonči procesy Python/pythonw ve Správci úloh.\n")
    except (OSError, Problem) as exc:
        p.exit(2, f"Chyba: {exc}\n")


if __name__ == "__main__":
    cli()
