#!/usr/bin/env python3
"""Knihovna hvězd TauFitu: všechno o jedné hvězdě na jednom místě.

    PROJEKT/
      hvezdy/TIC_…/data/<kadence>/      stažené světelné křivky a segmenty
      hvezdy/TIC_…/analyza/<kadence>/   analýza pulsací (pm.csv, reference.json, grafy)
      hvezdy/TIC_…/orbita/              orbitální fity hvězdy (+ souhrn_orbit.csv)
      hvezdy/TIC_…/archiv/<datum>/      starší výsledky nahrazené novým výpočtem
      prehled/                          souhrnné tabulky celého projektu
        hvezdy.csv, promennost/, revize/, revize_automaticka/, orbity/, stahovani/
      .taufit/                          vnitřní záznamy běhů (není potřeba otevírat)

Příkazy (spouští je TauFit sám):
  analyza  – před novým výpočtem přesune neshodné výsledky do archivu a spustí analýzu
  fit      – orbitální fit po hvězdách do hvezdy/TIC_…/orbita
  prehled  – obnoví prehled/hvezdy.csv a prehled/orbity/souhrn_orbit.csv
  import   – zkopíruje starší výsledky (jakákoli starší verze TauFitu / TESS Studia)
"""
from __future__ import annotations

import argparse
import csv
from collections import Counter, defaultdict
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
from contextlib import contextmanager
import tempfile
import threading
import subprocess
import sys

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))
import anglicky
import kombinace
import styl_grafu
from portable import POINTER, make_pointer, pointer_info, read_folder

TIC_RE = re.compile(r"TIC_(\d+)", re.I)
CADENCE_RE = re.compile(r"(\d+(?:\.\d+)?)(s|sec|min)", re.I)
ANALYSIS_FILES = ("pm.csv", "track.csv", "fm.csv")
SKIP_WALK = {"jobs", "graphs", "s_chybami", "period04", "period04_vahy", "__pycache__", ".git", "archiv",
             "cache", ".fits_cache", "kandidati", "history"}
ORBIT_FIELDS_FALLBACK = ["tic", "cadence", "status", "P_orb_days", "sigma_P_orb_days", "e", "sigma_e",
                         "a1_sini_c_s", "sigma_a1_sini_c_s", "reduced_chi2", "result_folder"]


# ------------------------------------------------------------------ pomocné

def stars_dir(project):
    return Path(project) / "hvezdy"


def overview_dir(project):
    return Path(project) / "prehled"


def tic_name(value):
    match = re.fullmatch(r"(?:TIC[_\s]*)?(\d+)", str(value).strip(), re.I)
    if not match:
        raise ValueError(f"Neplatné TIC: {value}")
    return "TIC_" + str(int(match[1]))


def cadence_seconds(name):
    match = CADENCE_RE.fullmatch(str(name))
    if not match:
        return None
    return float(match[1]) * (60 if match[2].lower() == "min" else 1)


def read_tics(path):
    if not path:
        return None
    return [tic_name(x) for x in Path(path).read_text(encoding="utf-8-sig").splitlines() if x.split("#")[0].strip()]


@contextmanager
def sql(target, *args, **kwargs):
    """Spojení se SQLite, které se vždy zavře (ve Windows by otevřený soubor nešel přesunout ani smazat)."""
    db = sqlite3.connect(target, *args, **kwargs)
    try:
        with db:          # commit / rollback
            yield db
    finally:
        db.close()


def has_orbit(star):
    """Má hvězda hotovou orbitu? (souhrn s aspoň jedním fitem; řádky „not_fitted“ se nepočítají)"""
    return any(r.get("status") != "not_fitted" for r in read_csv(Path(star) / "orbita" / "souhrn_orbit.csv"))


def removed_stars(project):
    """Hvězdy vyřazené v ruční revizi: žádná kadence není kandidát a aspoň jedna je „bez změny“ (B)."""
    out = set()
    for tic, cads in load_reviews(project).items():
        states = set(cads.values())
        if REVIEW_LABELS["none"] in states and REVIEW_LABELS["candidate"] not in states:
            out.add(tic)
    return out


def has_pointers(folder):
    """Je ve složce (orbit hvězdy) odkaz na starší projekt?"""
    folder = Path(folder)
    return folder.is_dir() and any(folder.rglob(POINTER))


def stamp():
    return datetime.now().strftime("%Y-%m-%d_%H%M%S")


def file_sig(path):
    try:
        return hashlib.sha256(Path(path).read_bytes()).hexdigest()[:16]
    except OSError:
        return None


def read_csv(path):
    try:
        with Path(path).open(encoding="utf-8-sig", newline="") as stream:
            return list(csv.DictReader(stream))
    except OSError:
        return []


# Serializace celého cyklu načíst → změnit → uložit v lokálním serveru.
manual_lock = threading.RLock()


def manual_rows(path, fields, problems=None):
    """Ruční záznamy (verdikty, hodnocení). Jen chybějící soubor znamená prázdný seznam.

    problems=None (před zápisem): poškozený soubor vyvolá chybu a nic se nepřepíše.
    problems=[] (jen čtení pro zobrazení): poškozené řádky se přeskočí a do seznamu se zapíše varování,
    aby jeden vadný řádek nezablokoval celou stránku. Soubor se nemění."""
    try:
        stream = Path(path).open(encoding="utf-8-sig", newline="")
    except FileNotFoundError:
        return []
    with stream:
        try:
            reader = csv.DictReader(stream, strict=True)
            if sorted(reader.fieldnames or []) != sorted(fields):
                raise ValueError(f"Nesouhlasí hlavička souboru {path}. Zkontroluj původní CSV.")
            rows = list(reader)
        except (ValueError, csv.Error) as exc:
            if problems is None:
                raise ValueError(str(exc)) from exc
            problems.append(f"{exc} Čtu jen použitelné řádky; soubor se nezmění, dokud ho neopravíš.")
            return [{k: (r.get(k) or "") for k in fields} for r in read_csv(path) if isinstance(r, dict) and r.get(fields[0])]
    bad = [i for i, r in enumerate(rows) if None in r or None in r.values()]
    if bad:
        if problems is None:
            raise ValueError(f"Neúplný řádek v souboru {path}. Zápis zastaven.")
        problems.append(f"{path}: přeskočeno {len(bad)} neúplných řádků (řádek {bad[0] + 2}…). Soubor se nezměnil.")
        rows = [r for i, r in enumerate(rows) if i not in set(bad)]
    return rows


@contextmanager
def atomic_output(path, binary=False):
    """Unikátní dočasný soubor na stejném disku, uzavřený před výměnou i ve Windows."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    options = dict(mode="wb") if binary else dict(mode="w", encoding="utf-8", newline="")
    stream = tempfile.NamedTemporaryFile(dir=path.parent, delete=False, **options)
    try:
        with stream:
            yield stream
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(stream.name, path)
    finally:
        Path(stream.name).unlink(missing_ok=True)


def write_csv(path, rows, fields=None):
    if not fields:
        rows = list(rows)
        fields = list(dict.fromkeys(k for r in rows for k in r))
    with atomic_output(path) as stream:
        writer = csv.DictWriter(stream, fieldnames=fields, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


def new_run(parent, suffix=""):
    """Každý běh má vlastní adresář i při dvou exportech v jedné sekundě."""
    base = stamp() + suffix
    for i in range(10000):
        folder = Path(parent) / (base if i == 0 else f"{base}_{i:04d}")
        try:
            folder.mkdir(parents=True)
            return folder
        except FileExistsError:
            continue
    raise FileExistsError(f"Nelze vytvořit nový běh v {parent}")


def run_engine(script, args):
    """Spustí výpočetní skript (stejně jako ruční krok) a předává jeho výpis."""
    cmd = [sys.executable, "-u", "-X", "utf8", str(HERE / "run_engine.py"), script, *args]
    process = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                               encoding="utf-8", errors="replace")
    try:
        for line in process.stdout:
            print(line.rstrip("\n"), flush=True)
        return process.wait()
    except KeyboardInterrupt:
        process.wait()
        raise


# ------------------------------------------------------------------ stav hvězd

NEXT_TEXT = {"download": "stáhnout data", "analysis": "analyzovat", "review": "posoudit v ruční revizi",
             "fit": "orbitální fit", "rate": "ohodnotit fit", "check": "fit ke kontrole",
             "rejected": "fit zamítnut", "done": "hotovo", "removed": "vyřazena v revizi"}


def _mtime(path):
    try:
        return os.stat(path).st_mtime
    except OSError:
        return None


def _iso_time(text):
    try:
        return datetime.fromisoformat(str(text)).timestamp() if text else None
    except ValueError:
        return None


def _review_times(project):
    path = overview_dir(project) / "revize" / "revize.sqlite3"
    out = defaultdict(dict)
    if path.is_file():
        try:
            with sql(path.as_uri() + "?mode=ro", uri=True) as db:
                for tic, cad, updated in db.execute("SELECT tic, cad, updated FROM reviews"):
                    if _iso_time(updated):
                        out[str(tic).upper()][cad] = _iso_time(updated)
        except sqlite3.Error:
            pass
    return out


def star_status(project, variability=None, reviews=None):
    """Co je u každé hvězdy hotové, co chybí a co je zastaralé (seznam hvězd v aplikaci, prehled/hvezdy.csv).

    Řetězec kroků: data → analýza → (proměnnost) → ruční revize → orbita. Krok je zastaralý, když se
    předchozí krok změnil (nová data, nová analýza). Platí stejně pro hvězdy spočtené v projektu i pro
    hvězdy převzaté odkazem ze staršího projektu (ty se nemění, takže zastarají jen novým stažením dat)."""
    root = stars_dir(project)
    variability = variability if variability is not None else load_variability(project)
    reviews = reviews if reviews is not None else load_reviews(project)
    times = _review_times(project)
    characterized = {(r.get("tic", "").upper(), r.get("cadence", ""))
                     for r in read_csv(overview_dir(project) / "promennost" / "charakteristiky_skupin.csv")}
    auto_path = overview_dir(project) / "revize_automaticka" / "kandidati_automaticky.csv"
    auto_time = _mtime(auto_path)
    auto = {(_tic_upper(r.get("tic", "")), r.get("cadence", "")) for r in read_csv(auto_path)} if auto_time else set()
    ratings = load_ratings(ratings_file(project), [])      # jen čtení: vadný řádek nesmí zastavit seznam hvězd
    rated = defaultdict(set)
    for r in ratings.values():
        rated[r["tic"].upper()].add(RATINGS[r["hodnoceni"]])
    multiples = Multiples(project)
    rows = []
    # Úsporně k disku (externí disk): obsah složek jedním výpisem, každý odkaz.json se čte jednou.
    for star in sorted((d for d in _dirs(root) if TIC_RE.fullmatch(d.name)), key=lambda d: int(d.name[4:])):
        top = _names(star)
        cads = defaultdict(dict)        # kadence → data/analysis: "own"|"disk"; složky
        imported, pointers = [], []
        for sub in ("data", "analyza"):
            if sub not in top:
                continue
            for kid in _dirs(star / sub):
                info = pointer_info(kid)
                key = "data" if sub == "data" else "analysis"
                if info is not None:
                    pointers.append(info)
                    # odkaz vytvořil import jen na složku, která data/analýzu obsahovala → stačí, že je dostupná
                    if info["target"] is not None:
                        cads[kid.name].update({key: "disk", key + "_dir": kid, key + "_src": info["target"]})
                    if sub == "analyza":
                        imported.append(kid.name)
                    continue
                names = _names(kid)
                if sub == "data":
                    if "metadata.json" in names:
                        cads[kid.name].update(data="own", data_dir=kid, data_src=kid)
                    continue
                if any(name in names for name in ANALYSIS_FILES):
                    cads[kid.name].update(analysis="own", analysis_dir=kid, analysis_src=kid, names=names)
                    if "taufit.json" in names:
                        cads[kid.name]["marker"] = _json(kid / "taufit.json")
                        if "imported_from" in cads[kid.name]["marker"]:
                            imported.append(kid.name)
        orbit_info = pointer_info(star / "orbita") if "orbita" in top else None
        if orbit_info is not None:
            pointers.append(orbit_info)
        orbit_rows = read_csv(star / "orbita" / "souhrn_orbit.csv") if "orbita" in top else []
        orbits = [r for r in orbit_rows if r.get("status") != "not_fitted"]
        decisions = reviews.get(star.name.upper(), {})
        decided = times.get(star.name.upper(), {})

        # --- řetězec kroků po kadencích
        issues, need_analysis, need_variability, need_review, effective = [], [], [], [], {}
        newest_analysis = None
        for cad, c in sorted(cads.items(), key=lambda x: _cad_key(x[0])):
            if "analysis" not in c:
                if "data" in c:
                    need_analysis.append(cad); issues.append(f"{cad}: analýza chybí")
                continue
            stale = False
            if c["analysis"] == "disk":
                stale = c.get("data") == "own"          # data se stáhla znovu, analýza je ze staršího projektu
            elif c.get("data") and not c.get("marker", {}).get("imported_from"):
                saved = c.get("marker", {}).get("data")
                stale = bool(saved) and saved != file_sig(c["data_src"] / "metadata.json")
            if stale:
                need_analysis.append(cad); issues.append(f"{cad}: analýza je starší než data")
                continue
            # čas vzniku analýzy jen u výpočtů v tomto projektu; převzaté (import, odkaz) se už nezmění.
            # Bere se ze značky analýzy (navázání na hotový běh soubory přepíše, ale výsledek je stejný).
            own = c["analysis"] == "own" and not c.get("marker", {}).get("imported_from")
            pm_time = _iso_time(c.get("marker", {}).get("created")) if own else None
            if pm_time and (newest_analysis is None or pm_time > newest_analysis):
                newest_analysis = pm_time
            has_pm = "pm.csv" in c["names"] if c["analysis"] == "own" else True
            plot = _mtime(c["analysis_dir"] / "graphs" / "promennost.png")
            if has_pm and ((star.name.upper(), cad) not in characterized or (plot and pm_time and pm_time > plot)):
                need_variability.append(cad)
            state = decisions.get(cad)
            if state is None or state == REVIEW_LABELS["new"]:
                # projekt bez ruční revize: rozhodlo automatické třídění, pokud proběhlo po této analýze
                arrived = pm_time or _mtime(c["analysis_dir"] / POINTER) or _mtime(c["analysis_dir"] / "taufit.json")
                if auto_time and arrived and arrived <= auto_time + 1:
                    effective[cad] = REVIEW_LABELS["candidate" if (star.name.upper(), cad) in auto else "none"]
                else:
                    need_review.append(cad)
            elif pm_time and decided.get(cad) and pm_time > decided[cad]:
                need_review.append(cad); issues.append(f"{cad}: rozhodnutí revize je starší než analýza")
            else:
                effective[cad] = state
        states = set(effective.values())
        candidate = REVIEW_LABELS["candidate"] in states
        removed = REVIEW_LABELS["none"] in states and not candidate
        orbit_time = _mtime(star / "orbita" / "souhrn_orbit.csv") if orbits and orbit_info is None else None
        orbit_stale = bool(orbit_time and newest_analysis and newest_analysis > orbit_time)
        if orbit_stale:
            issues.append("orbita je ze starší analýzy")
        if not any("data" in c for c in cads.values()) and not any("analysis" in c for c in cads.values()):
            step = "download"
        elif need_analysis:
            step = "analysis"
        elif need_review:
            step = "review"
        elif removed:
            step = "removed"
        elif candidate and (not orbits or orbit_stale):
            step = "fit"
        elif orbits:
            # ruční hodnocení aktuálních fitů na kartě Výsledky
            marks = {ratings.get(fit_key(r.get("tic") or star.name, r.get("cadence"), r.get("result_folder")), {}).get("hodnoceni", "")
                     for r in orbits}
            step = ("rejected" if marks == {"spatny"} else "done" if "dobry" in marks
                    else "check" if "kontrola" in marks else "rate")
        else:
            step = "done"
        if need_variability and step not in ("download", "analysis"):
            issues.append("proměnnost: " + ", ".join(need_variability) + " nespočítána")

        data = [cad for cad, c in cads.items() if "data" in c]
        analysis = [cad for cad, c in cads.items() if "analysis" in c]
        found = [(cad, multiples.get(cads[cad]["analysis_src"])) for cad in sorted(analysis, key=_cad_key)]
        rows.append(dict(
            tic=star.name, data=" ".join(sorted(data, key=_cad_key)), analysis=" ".join(sorted(analysis, key=_cad_key)),
            imported=" ".join(sorted(set(imported), key=_cad_key)),
            variability="; ".join(variability.get(star.name.upper(), [])),
            review="; ".join(f"{cad}: {state}" for cad, state in sorted(decisions.items(), key=lambda x: _cad_key(x[0]))),
            multiples="; ".join(f"{cad}: {text}" for cad, text in found if text),
            orbits=len(orbits),
            P_orb_days=_first(orbits, "P_orb_days"), e=_first(orbits, "e"), a1_sini_c_s=_first(orbits, "a1_sini_c_s"),
            archived=len(_dirs(star / "archiv")) if "archiv" in top else 0,
            linked=bool(pointers), offline=any(info["target"] is None for info in pointers),
            next=step, next_text=NEXT_TEXT[step], issues="; ".join(issues),
            fit_rating=", ".join(sorted(rated.get(star.name.upper(), ()))),
            need_analysis=" ".join(need_analysis), need_variability=" ".join(need_variability),
            need_review=" ".join(need_review)))
    multiples.save()
    return rows


class Multiples:
    """Násobky a součty frekvencí každé analýzy ('F3 ≈ 2×F1, F4 ≈ F1+F2, …') jen z hotového reference.json.

    Výsledek se pamatuje v .taufit/nasobky.json, aby se u tisíců hvězd na externím disku nečetly
    znovu soubory, které se nezměnily."""
    RULES = 2      # verze pravidel: po jejich změně se hledá znovu

    def __init__(self, project):
        self.path = Path(project) / ".taufit" / "nasobky.json"
        saved = _json(self.path)
        self.old = saved if isinstance(saved, dict) else {}
        self.new = {}

    def get(self, folder):
        path = Path(folder) / "reference.json"
        try:
            info = path.stat()
        except OSError:
            return ""
        sig, known = [info.st_mtime_ns, info.st_size, kombinace.TOLERANCE, self.RULES], self.old.get(str(path))
        if not (isinstance(known, list) and len(known) == 2 and known[0] == sig):
            known = [sig, kombinace.describe(kombinace.from_reference(_json(path)))]
        self.new[str(path)] = known
        return known[1]

    def save(self):
        if self.new == self.old:
            return
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with atomic_output(self.path) as stream:
                json.dump(self.new, stream, ensure_ascii=False)
        except OSError:
            pass  # projekt jen pro čtení


def _names(folder):
    try:
        with os.scandir(folder) as it:
            return {e.name for e in it}
    except OSError:
        return set()


def _dirs(folder):
    try:
        with os.scandir(folder) as it:
            return [Path(e.path) for e in it if e.is_dir()]
    except OSError:
        return []


def _cad_key(name):
    return cadence_seconds(name) or 1e9


def _first(rows, key):
    for r in rows:
        if r.get(key) not in (None, ""):
            return r[key]
    return ""


def _json(path):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def load_variability(project):
    labels = defaultdict(list)
    for r in read_csv(overview_dir(project) / "promennost" / "charakteristiky_skupin.csv"):
        text = anglicky.cesky((r.get("labels") or "").strip())
        if text:
            labels[r.get("tic", "").upper()].append(f"{r.get('cadence')}: {text}")
    return labels


REVIEW_LABELS = {"candidate": "kandidát", "none": "bez změny", "check": "ke kontrole", "new": "neposouzeno"}


def load_reviews(project):
    path = overview_dir(project) / "revize" / "revize.sqlite3"
    result = defaultdict(dict)
    if not path.is_file():
        return result
    try:
        with sql(path.as_uri() + "?mode=ro", uri=True) as db:
            for tic, cad, status in db.execute("SELECT tic, cad, status FROM reviews"):
                result[str(tic).upper()][cad] = REVIEW_LABELS.get(status, status)
    except sqlite3.Error:
        pass
    return result


def rebuild_overview(project):
    """prehled/hvezdy.csv a společný souhrn orbit z orbit jednotlivých hvězd."""
    write_csv(overview_dir(project) / "hvezdy.csv", star_status(project))
    rows, errors, fields = [], [], []
    for star in sorted(stars_dir(project).glob("TIC_*/orbita")):
        part = read_csv(star / "souhrn_orbit.csv")
        rows.extend(part)
        fields.extend(k for r in part for k in r if k not in fields)
        errors.extend(read_csv(star / "chyby.csv"))
    write_csv(overview_dir(project) / "orbity" / "souhrn_orbit.csv", rows, fields or ORBIT_FIELDS_FALLBACK)
    apply_ratings(project)
    if errors:
        write_csv(overview_dir(project) / "orbity" / "chyby.csv", errors)
    else:
        (overview_dir(project) / "orbity" / "chyby.csv").unlink(missing_ok=True)
    return len(rows)


# ------------------------------------------------------------------ ruční hodnocení fitů (karta Výsledky)

RATINGS = {"dobry": "dobrý", "kontrola": "ke kontrole", "spatny": "špatný"}
RATING_FIELDS = ["tic", "cadence", "fit", "hodnoceni", "poznamka", "zmeneno"]


def norm_tic(value):
    m = re.fullmatch(r"(?:TIC[_ ]*)?(\d+)", str(value or "").strip(), re.I)
    return f"TIC_{int(m[1])}" if m else str(value or "")


def fit_key(tic, cadence, folder):
    """Fit se pozná podle hvězdy, kadence a složky fit_<otisk> – stejný klíč v galerii i v souhrnech."""
    return f"{norm_tic(tic)}/{cadence}/{Path(str(folder or '')).name}"


def ratings_file(project):
    return overview_dir(project) / "orbity" / "hodnoceni_fitu.csv"


def load_ratings(path, problems=None):
    """problems=None: přísně (před zápisem). Se seznamem: vadné řádky přeskočí a nahlásí (jen čtení)."""
    out = {}
    for r in manual_rows(path, RATING_FIELDS, problems):
        try:
            key = fit_key(r["tic"], r["cadence"], r["fit"])
        except ValueError:
            key = None
        if key is None or key in out or not all((r["tic"], r["cadence"], r["fit"])) or r["hodnoceni"] not in RATINGS:
            message = f"Neplatné nebo duplicitní hodnocení {key or r.get('tic')} v {path}."
            if problems is None:
                raise ValueError(message)
            problems.append(message + " Řádek přeskočen.")
            continue
        out[key] = r
    return out


def save_rating(path, key, value, note=None):
    """value: dobry / kontrola / spatny, prázdné = zrušit hodnocení."""
    if value and value not in RATINGS:
        raise ValueError("Neznámé hodnocení fitu.")
    tic, cadence, fit = (key.split("/", 2) + ["", ""])[:3]
    if not tic or not cadence or not fit.startswith("fit_"):
        raise ValueError("Neplatný fit.")
    with manual_lock:
        return _update_rating(path, key, value, note, tic, cadence, fit)


def _update_rating(path, key, value, note, tic, cadence, fit):
    rows = load_ratings(path)
    old = rows.pop(key, None) or {}
    if value:
        rows[key] = dict(tic=tic, cadence=cadence, fit=fit, hodnoceni=value,
                         poznamka=old.get("poznamka", "") if note is None else str(note)[:500],
                         zmeneno=datetime.now().astimezone().isoformat(timespec="seconds"))
    ordered = sorted(rows.values(), key=lambda r: (int(r["tic"][4:]) if r["tic"][4:].isdigit() else 0, r["cadence"], r["fit"]))
    write_csv(path, ordered, RATING_FIELDS)
    return rows


def apply_ratings(project, ratings=None):
    """Sloupec „hodnoceni“ v prehled/orbity/souhrn_orbit.csv a výběry podle hodnocení
    (souhrn_orbit_dobre.csv, souhrn_orbit_ke_kontrole.csv, souhrn_orbit_spatne.csv) – bez procházení hvězd."""
    ratings = load_ratings(ratings_file(project), []) if ratings is None else ratings
    folder = overview_dir(project) / "orbity"
    rows = read_csv(folder / "souhrn_orbit.csv")
    if not rows:
        return 0
    fields = [k for k in rows[0] if k != "hodnoceni"] + ["hodnoceni"]
    for r in rows:
        hit = ratings.get(fit_key(r.get("tic"), r.get("cadence"), r.get("result_folder")))
        r["hodnoceni"] = RATINGS[hit["hodnoceni"]] if hit else ""
    write_csv(folder / "souhrn_orbit.csv", rows, fields)
    for value, name in (("dobry", "dobre"), ("kontrola", "ke_kontrole"), ("spatny", "spatne")):
        chosen = [r for r in rows if r["hodnoceni"] == RATINGS[value]]
        if chosen:
            write_csv(folder / f"souhrn_orbit_{name}.csv", chosen, fields)
        else:
            (folder / f"souhrn_orbit_{name}.csv").unlink(missing_ok=True)
    return len(rows)


# ------------------------------------------------------------------ analýza s archivací

def planned_groups(project, tics, cadences):
    """(hvězda, kadence), které analýza spočítá: stažená data, případně jen vybrané kadence."""
    out = []
    for star in sorted(stars_dir(project).glob("TIC_*")):
        if tics is not None and star.name.upper() not in {t.upper() for t in tics}:
            continue
        for folder in sorted(star.glob("data/*")):
            meta = read_folder(folder) / "metadata.json"      # i data staršího projektu (odkaz)
            if not meta.is_file():
                continue
            seconds = cadence_seconds(folder.name)
            if cadences and (seconds is None or not any(abs(seconds - c) < 1e-6 for c in cadences)):
                continue
            out.append((star, folder.name, meta))
    return out


def archive_folder(star, folder, label):
    dest = star / "archiv" / stamp() / label
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(str(folder), str(dest))
    return dest


def analysis_plan(project, tics, cadences, science):
    """Skupiny k výpočtu, otisk nastavení a složka běhu (stejné nastavení i data → stejný běh)."""
    project = Path(project)
    groups = planned_groups(project, tics, cadences)
    digest = hashlib.sha256(json.dumps(science).encode()).hexdigest()[:16]
    data_sig = hashlib.sha256("|".join(f"{s.name}/{c}:{file_sig(m)}" for s, c, m in groups).encode()).hexdigest()
    ids = ",".join(sorted(t.upper() for t in tics)) if tics else "*"
    run_dir = project / ".taufit" / "behy" / ("analyza_" + hashlib.sha256(
        f"{ids}|{digest}|{data_sig}|{cadences}".encode()).hexdigest()[:14])
    return groups, digest, run_dir, (run_dir / "run.json").is_file()


def cmd_analyza(a):
    project = Path(a.project).resolve()
    tics = read_tics(a.tic_list)
    science, extra = json.loads(a.science), json.loads(a.extra or "[]")
    groups, digest, run_dir, resume = analysis_plan(project, tics, a.cadences, science)
    if not groups:
        print("[KNIHOVNA] Pro vybrané hvězdy nejsou stažená data, není co analyzovat.", flush=True)
        return 2
    if resume:
        print("[KNIHOVNA] Navazuji na rozpracovanou analýzu se stejným nastavením.", flush=True)
        ls_args = ["--resume", str(run_dir)]
    archived = {}
    if not resume:
        for star, cad, meta in groups:
            folder = star / "analyza" / cad
            marker = _json(folder / "taufit.json")
            data_sig = file_sig(meta)
            same = marker.get("digest") == digest and marker.get("data") == data_sig
            if pointer_info(folder) is not None or (folder.exists() and not same):   # do staršího projektu se nezapisuje
                dest = archive_folder(star, folder, "analyza_" + cad)
                archived[folder] = dest
                print(f"[KNIHOVNA] {star.name}/{cad}: dřívější analýza přesunuta do {dest.relative_to(star)}", flush=True)
            folder.mkdir(parents=True, exist_ok=True)
            # „created“ = kdy vznikl tento výsledek; stejný výsledek si ho ponechá (navazující kroky nezastarají)
            created = marker.get("created") if same and folder.exists() and marker.get("created") else datetime.now().isoformat()
            (folder / "taufit.json").write_text(json.dumps(
                dict(digest=digest, data=data_sig, run=str(run_dir), created=created),
                ensure_ascii=False, indent=2), encoding="utf-8")
        if archived:
            print(f"[KNIHOVNA] Archivováno {len(archived)} dřívějších analýz (nic se nesmazalo).", flush=True)
        ls_args = ["--root", str(stars_dir(project)), "--out", str(run_dir), *science, *extra, "--results-in-tic"]
        if tics:
            ls_args += ["--tic-list", str(a.tic_list)]
        if a.cadences:
            ls_args += ["--cadences", *map(str, a.cadences)]
    print(f"[KNIHOVNA] Analyzuji {len(groups)} dvojic hvězda/kadence.", flush=True)
    code = run_engine("tess_lombscargle_kompaktni.py", ls_args)
    if code != 130:   # přerušený běh zůstane, aby šlo navázat
        restore_failed(archived, run_dir)
    rebuild_overview(project)
    return code


def has_results(folder):
    folder = read_folder(folder)
    return any((folder / name).is_file() for name in ANALYSIS_FILES)


def restore_failed(archived, run_dir):
    """Nový výpočet hvězdy nedal žádný výsledek → vrátit předchozí výsledek, nepovedený pokus do archivu."""
    restored = 0
    for folder, dest in archived.items():
        if has_results(folder) or not dest.is_dir():
            continue
        star = folder.parent.parent
        if folder.exists():
            failed = dest.parent / (dest.name + "_nepovedeny_pokus")
            shutil.move(str(folder), str(failed))
        shutil.move(str(dest), str(folder))
        try:
            dest.parent.rmdir()
        except OSError:
            pass
        restored += 1
        print(f"[KNIHOVNA] {star.name}/{folder.name}: nový výpočet nedal výsledek, ponechán předchozí výsledek "
              f"(nepovedený pokus je v archivu).", flush=True)
    if restored and (run_dir / "run.json").is_file():
        # stejné nastavení příště spočítat znovu, ne převzít nepovedený běh
        run_dir.rename(run_dir.with_name(run_dir.name + "_nepovedeno_" + stamp()))


# ------------------------------------------------------------------ fit po hvězdách

def cmd_fit(a, fit_args):
    project = Path(a.project).resolve()
    jobs = defaultdict(list)
    if a.candidates:
        rows = read_csv(a.candidates)
        fields = list(rows[0].keys()) if rows else ["tic", "cadence", "cadence_s", "pm_support_modes"]
        for r in rows:
            try:
                jobs[tic_name(r.get("tic", ""))].append(r)
            except ValueError:
                continue
    else:
        fields = None
        for tic in a.tic or []:
            jobs[tic_name(tic)] = []
    if not jobs:
        print("[KNIHOVNA] Žádná hvězda k orbitálnímu fitu.", flush=True)
        return 2
    if getattr(a, "only_new", False):
        done = sorted((tic for tic in jobs if has_orbit(stars_dir(project) / tic)), key=lambda t: int(t[4:]))
        for tic in done:
            jobs.pop(tic)
        if done:
            print(f"[KNIHOVNA] Přeskočeno {len(done)} kandidátů, kteří už orbitu mají (jejich výsledky zůstávají): "
                  + ", ".join(done[:30]) + (" …" if len(done) > 30 else ""), flush=True)
            print("[KNIHOVNA] Přefitovat je můžeš volbou „Přefitovat i kandidáty, kteří už orbitu mají“.", flush=True)
        if not jobs:
            print("[KNIHOVNA] Všichni kandidáti už orbitu mají – není co fitovat.", flush=True)
            return 0
    temp = project / ".taufit" / "fit"
    temp.mkdir(parents=True, exist_ok=True)
    codes = {}
    for index, (tic, rows) in enumerate(sorted(jobs.items(), key=lambda x: int(x[0][4:])), 1):
        star = stars_dir(project) / tic
        print(f"\n[KNIHOVNA] Orbita {index}/{len(jobs)}: {tic}", flush=True)
        if not star.is_dir():
            print(f"[KNIHOVNA] {tic}: hvězda v projektu není.", flush=True)
            codes[tic] = 2
            continue
        if has_pointers(star / "orbita"):
            dest = archive_folder(star, star / "orbita", "orbita")
            print(f"[KNIHOVNA] {tic}: orbity ze starého projektu (odkaz) přesunuty do {dest.relative_to(star)}; "
                  "nový fit se uloží do projektu, původní složka se nemění.", flush=True)
        args = ["--root", str(star), "--out", str(star / "orbita")]
        if rows:
            path = temp / f"{tic}.csv"
            write_csv(path, rows, fields)
            args += ["--candidates", str(path)]
        else:
            args += ["--tic", tic[4:]]
            if a.modes:
                args += ["--modes", *a.modes]
        codes[tic] = run_engine("fittovani_orbit_kompaktni.py", args + fit_args)
    count = rebuild_overview(project)
    failed = [t for t, c in codes.items() if c not in (0, 1)]
    print(f"\n[KNIHOVNA] Orbity hotové u {len(codes) - len(failed)} z {len(codes)} hvězd; "
          f"souhrn: {overview_dir(project) / 'orbity' / 'souhrn_orbit.csv'} ({count} řádků).", flush=True)
    if failed:
        print("[KNIHOVNA] Fit selhal u: " + ", ".join(failed), flush=True)
    if len(failed) == len(codes):
        return 2
    return 1 if failed or any(c == 1 for c in codes.values()) else 0


# ------------------------------------------------------------------ import starších výsledků

def owner_tic(folder, levels=("data", "tess_ls_results", "analyza")):
    """TIC složka, ke které patří složka kadence (přeskočí mezistupeň data/tess_ls_results/analyza)."""
    parent = folder.parent
    if parent.name in levels:
        parent = parent.parent
    match = TIC_RE.fullmatch(parent.name)
    return "TIC_" + str(int(match[1])) if match else None


def classify(source, project):
    """Projde starou složku a najde data, analýzy, orbity a revize."""
    data, analyses, orbits, reviews, issues = defaultdict(list), defaultdict(list), [], [], []
    project = Path(project).resolve()
    for current, dirs, files in os.walk(source, onerror=lambda e: issues.append(str(e))):
        folder = Path(current)
        if folder.resolve() == project or project in folder.resolve().parents:
            dirs[:] = []
            continue
        names = set(files)
        dirs[:] = sorted(d for d in dirs if d not in SKIP_WALK and not d.startswith((".", "docasne_fits_", "priprava_")))
        cad = cadence_seconds(folder.name)
        tic = owner_tic(folder) if cad else None
        if tic and "metadata.json" in names and ("stitched.txt" in names or (folder / "s_chybami").is_dir()):
            data[(tic, folder.name)].append(folder)
            dirs[:] = []
            continue
        if tic and "reference.json" in names and names & set(ANALYSIS_FILES):
            analyses[(tic, folder.name)].append(folder)
            dirs[:] = []
            continue
        if "souhrn_orbit.csv" in names:
            orbits.append(folder)
            dirs[:] = [d for d in dirs if not TIC_RE.fullmatch(d) and d != "DEMO"]
        if "revize.sqlite3" in names:
            reviews.append(folder)
    return data, analyses, orbits, reviews, issues


def newest(folders, marker):
    """Ze stejných dvojic hvězda/kadence vybere nejnovější (u analýz preferuje výsledky u hvězdy)."""
    def key(folder):
        try:
            mtime = max((folder / m).stat().st_mtime for m in marker if (folder / m).exists())
        except ValueError:
            mtime = 0
        return (folder.parent.name in ("tess_ls_results", "analyza"), mtime)
    return max(folders, key=key)


def copy_dir(src, dest):
    shutil.copytree(src, dest, ignore=shutil.ignore_patterns("*.tmp", "*.lock", "run.lock", "docasne_fits_*",
                                                              "__pycache__"))


def import_reviews(sources, project, report):
    """Sloučí rozhodnutí ruční revize; aktuální rozhodnutí zůstanou aktuální i po přesunu souborů."""
    import revize_pm_kompaktni as review
    target_dir = overview_dir(project) / "revize"
    target_dir.mkdir(parents=True, exist_ok=True)
    target = target_dir / "revize.sqlite3"
    root = stars_dir(project)
    # pořadí: sjednocená revize, pak nejnovější
    sources = sorted(sources, key=lambda d: (d.name != "revize_sjednocena",
                                             -(d / "revize.sqlite3").stat().st_mtime))
    with sql(target) as db:
        db.execute('CREATE TABLE IF NOT EXISTS meta (k TEXT PRIMARY KEY,v TEXT NOT NULL)')
        db.execute('CREATE TABLE IF NOT EXISTS reviews (id TEXT PRIMARY KEY,tic TEXT,cad TEXT,sec REAL,status TEXT,'
                   'modes TEXT,reason TEXT,note TEXT,stamp TEXT,fit_problem TEXT,updated TEXT,rev INTEGER,snapshot TEXT)')
        db.execute('CREATE TABLE IF NOT EXISTS cleanup (name TEXT PRIMARY KEY)')
        existing = {r[0] for r in db.execute("SELECT id FROM reviews")}
    new_catalog, _ = review.scan(root, target_dir)
    for source in sources:
        try:
            with sql((source / "revize.sqlite3").as_uri() + "?mode=ro", uri=True) as old:
                old.row_factory = sqlite3.Row
                rows = [dict(r) for r in old.execute("SELECT * FROM reviews")]
                meta = dict(old.execute("SELECT k, v FROM meta").fetchall())
        except sqlite3.Error as exc:
            report["problems"].append(f"Revize {source}: nelze přečíst ({exc})")
            continue
        old_root = Path(meta.get("root", "")) if meta.get("root") else None
        old_catalog = {}
        if old_root and old_root.is_dir():
            try:
                old_catalog, _ = review.scan(old_root, source)
            except Exception as exc:  # starý kořen se mohl změnit; rozhodnutí se pak jen označí k potvrzení
                report["problems"].append(f"Revize {source}: původní podklady nelze ověřit ({exc})")
        added = refreshed = 0
        with sql(target) as db:
            for r in rows:
                if r["id"] in existing:
                    continue
                old_entry, new_entry = old_catalog.get(r["id"]), new_catalog.get(r["id"])
                if old_entry is not None and new_entry is not None and old_entry.stamp == r["stamp"]:
                    r["stamp"] = new_entry.stamp          # rozhodnutí bylo aktuální → zůstane aktuální
                    refreshed += 1
                db.execute("INSERT INTO reviews VALUES (:id,:tic,:cad,:sec,:status,:modes,:reason,:note,:stamp,"
                           ":fit_problem,:updated,:rev,:snapshot)", {k: r.get(k) for k in (
                               "id", "tic", "cad", "sec", "status", "modes", "reason", "note", "stamp", "fit_problem",
                               "updated", "rev", "snapshot")})
                existing.add(r["id"])
                added += 1
        snaps = source / "kandidati"
        if snaps.is_dir():
            shutil.copytree(snaps, target_dir / "kandidati", dirs_exist_ok=True)
        report["reviews"].append(f"{source}: převzato {added} rozhodnutí ({refreshed} ověřeno jako aktuální)")
    with sql(target) as db:
        db.execute("INSERT OR REPLACE INTO meta VALUES ('root', ?)", (str(root),))
        db.execute("INSERT OR REPLACE INTO meta VALUES ('scope', 'all')")
    # seznam schválených kandidátů pro fit v novém umístění
    catalog, _ = review.scan(root, target_dir)
    app = review.Review(root, target_dir, catalog)
    app.db.close()


def orbit_rank(root):
    """Které orbity starého projektu jsou „ty vypracované“: společné fity kadencí a ruční kandidáti
    mají přednost před fity jednotlivých kadencí, automatické fity jsou poslední."""
    name = Path(root).name.lower()
    return 0 if "spolec" in name else 1 if "rucni" in name else 3 if "automat" in name else 2


def _key(path):
    return os.path.normcase(os.path.abspath(str(path)))


def choose_orbit_roots(roots, wanted=None):
    """Které složky orbit starého projektu převzít (v pořadí priority) a které vynechat.

    wanted: názvy složek od uživatele (pořadí = priorita). Jinak: existuje-li orbitalni_fity_spolecne,
    jen ta (vypracované společné fity); jinak všechny, seřazené podle orbit_rank."""
    newest = lambda r: -(r / "souhrn_orbit.csv").stat().st_mtime if (r / "souhrn_orbit.csv").exists() else 0
    if wanted:
        names = [w.strip().strip("/\\") for w in wanted if w.strip()]
        chosen = sorted((r for r in roots if r.name in names), key=lambda r: (names.index(r.name), newest(r)))
    elif any("spolec" in r.name.lower() for r in roots):
        chosen = sorted((r for r in roots if "spolec" in r.name.lower()), key=newest)
    else:
        chosen = sorted(roots, key=lambda r: (orbit_rank(r), newest(r)))
    return chosen, [r for r in roots if r not in chosen]


def release_unchosen(project, source, chosen):
    """Odpojí orbity hvězd, které dřívější import napojil na jinou složku téhož starého projektu."""
    chosen_keys, released = {_key(r) for r in chosen}, {}
    for orbit in stars_dir(project).glob("TIC_*/orbita"):
        info = pointer_info(orbit)
        if info is None:
            continue
        target = Path(info["zdroj"])
        if _key(target) in chosen_keys or not _key(target).startswith(_key(source) + os.sep):
            continue
        if [f for f in orbit.iterdir() if f.name not in (POINTER, "souhrn_orbit.csv", "chyby.csv", REPLOTS)]:
            continue   # hvězda má vlastní nové fity – nesahat
        for name in (POINTER, "souhrn_orbit.csv", "chyby.csv"):
            (orbit / name).unlink(missing_ok=True)
        shutil.rmtree(orbit / REPLOTS, ignore_errors=True)   # překreslené grafy patřily k odpojeným fitům
        released[orbit.parent.name] = target.name
    return released


def import_orbits(roots, project, report, link=False, released=None):
    released = dict(released or {})
    priority = {_key(r): i for i, r in enumerate(roots)}
    for index, root in enumerate(roots):
        summary = read_csv(root / "souhrn_orbit.csv")
        errors = read_csv(root / "chyby.csv")
        named = set()
        for r in summary + errors:
            try:
                named.add(tic_name(r.get("tic", "")))
            except ValueError:
                pass
        stars = sorted({d.name for d in root.glob("TIC_*") if d.is_dir() and TIC_RE.fullmatch(d.name)} | named)
        for tic in stars:
            dest_root = stars_dir(project) / tic / "orbita"
            source = root / tic
            if link and (dest_root.exists() and any(dest_root.iterdir())):
                info = pointer_info(dest_root)
                own = [f for f in dest_root.iterdir() if f.name not in (POINTER, "souhrn_orbit.csv", "chyby.csv", REPLOTS)]
                if info is None or own or priority.get(_key(info["zdroj"]), len(roots)) <= index:
                    report["skipped"].append(f"{tic} (orbity z {root}): v projektu už jsou, ponecháno")
                    continue
                for name in ("souhrn_orbit.csv", "chyby.csv"):
                    (dest_root / name).unlink(missing_ok=True)
                shutil.rmtree(dest_root / REPLOTS, ignore_errors=True)   # překreslené grafy patřily k předchozím fitům
                released[tic] = Path(info["zdroj"]).name
            if tic in released and link:
                report["relinked"].append(f"{tic}: orbity přepojeny z {released.pop(tic)} na {root.name}")
            if source.is_dir():
                if link:
                    make_pointer(root, dest_root)    # orbity hvězdy se čtou ze starší složky orbit
                else:
                    shutil.copytree(source, dest_root / tic, dirs_exist_ok=True,
                                    ignore=shutil.ignore_patterns("*.tmp", "*.lock"))
            mine = []
            for r in summary:
                if tic_name(r.get("tic", "0")) != tic:
                    continue
                folder = Path(r.get("result_folder") or "")
                try:
                    rel = folder.relative_to(root)
                except ValueError:
                    rel = Path(tic) / folder.parent.name / folder.name if folder.name else None
                if rel is not None and not link:
                    r = dict(r, result_folder=str(dest_root / rel))
                mine.append(r)
            if mine:
                current = read_csv(dest_root / "souhrn_orbit.csv")
                known = {(r.get("cadence"), Path(r.get("result_folder") or "").name) for r in current}
                merged = current + [r for r in mine if (r.get("cadence"), Path(r.get("result_folder") or "").name) not in known]
                write_csv(dest_root / "souhrn_orbit.csv", merged)
            mine_errors = [r for r in errors if r.get("tic") and tic_name(r["tic"]) == tic]
            if mine_errors:
                write_csv(dest_root / "chyby.csv", read_csv(dest_root / "chyby.csv") + mine_errors)
            report["orbits"].append(f"{tic}: {len(mine)} orbit ze složky {root}")
    for tic, name in sorted(released.items()):
        report["released"].append(f"{tic}: orbity ze složky {name} odebrány (hvězda není ve vybrané složce orbit)")


def cmd_import(a):
    project = Path(a.project).resolve()
    source = Path(a.source).expanduser().resolve()
    if not source.is_dir():
        print(f"[IMPORT] Složka neexistuje: {source}", flush=True)
        return 2
    if source == project:
        print("[IMPORT] Nelze importovat projekt sám do sebe.", flush=True)
        return 2
    link = getattr(a, "link", False)
    print(f"[IMPORT] Prohledávám {source} …" + (" (odkazem: nic se nekopíruje)" if link else ""), flush=True)
    data, analyses, orbits, reviews, issues = classify(source, project)
    report = defaultdict(list)
    report["problems"].extend(issues)
    copied = defaultdict(int)
    for kind, groups, marker in (("data", data, ("metadata.json",)), ("analyza", analyses, ANALYSIS_FILES)):
        for (tic, cad), folders in sorted(groups.items(), key=lambda x: (int(x[0][0][4:]), _cad_key(x[0][1]))):
            chosen = newest(folders, marker)
            if len(folders) > 1:
                report["duplicates"].append(f"{tic}/{cad} ({kind}): {len(folders)} kopií, použita {chosen}")
            dest = stars_dir(project) / tic / kind / cad
            if dest.exists():
                report["skipped"].append(f"{tic}/{cad} ({kind}): v projektu už je, ponecháno")
                continue
            dest.parent.mkdir(parents=True, exist_ok=True)
            print(f"[IMPORT] {tic}/{cad}: {kind}" + (" (odkaz)" if link else ""), flush=True)
            if link:
                make_pointer(chosen, dest)
            else:
                copy_dir(chosen, dest)
            if kind == "analyza" and not link:
                (dest / "taufit.json").write_text(json.dumps(
                    dict(imported_from=str(chosen), imported=datetime.now().isoformat()), ensure_ascii=False, indent=2),
                    encoding="utf-8")
            elif kind == "data":
                for extra in ("vyber.json", "vyber_kepler.json"):   # malé soubory s výběrem sektorů
                    src = chosen.parent / extra
                    if src.is_file() and not (dest.parent / extra).exists():
                        shutil.copy2(src, dest.parent / extra)
            copied[kind] += 1
    if orbits:
        chosen, skipped = choose_orbit_roots(orbits, (a.orbity or "").split(",") if getattr(a, "orbity", None) else None)
        report["orbit_choice"].append("převzato z: " + (", ".join(str(r.relative_to(source)) for r in chosen) or "nic"))
        if skipped:
            report["orbit_choice"].append("vynecháno: " + ", ".join(str(r.relative_to(source)) for r in skipped) +
                                          " (jiné složky zvolíš v importu → Složky orbit)")
        released = release_unchosen(project, source, chosen) if link else {}
        import_orbits(chosen, project, report, link=link, released=released)
    if reviews:
        try:
            import_reviews(reviews, project, report)
        except Exception as exc:
            report["problems"].append(f"Revize se nepodařilo převzít: {exc}")
    rebuild_overview(project)
    lines = [f"Import z {source} ({datetime.now():%Y-%m-%d %H:%M})" +
             (" – odkazem: data a výsledky se čtou z původní složky, ta se nemění a musí být dostupná" if link else ""),
             f"Data: {copied['data']} dvojic hvězda/kadence, analýzy: {copied['analyza']}, "
             f"orbity: {len(report['orbits'])} hvězd, revize: {len(report['reviews'])}"]
    titles = dict(orbit_choice="Složky orbit", orbits="Orbity", relinked="Orbity přepojené na vybranou složku",
                  released="Orbity odebrané", reviews="Revize",
                  skipped="Přeskočeno (už v projektu)",
                  duplicates="Více kopií téhož", problems="Problémy")
    for key, title in titles.items():
        if report[key]:
            lines.append(f"\n{title}:")
            lines.extend("  " + x for x in report[key])
    text = "\n".join(lines)
    print("\n[IMPORT] " + text.replace("\n", "\n[IMPORT] "), flush=True)
    path = overview_dir(project) / f"import_{stamp()}.txt"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text + "\n", encoding="utf-8")
    print(f"[IMPORT] Protokol: {path}", flush=True)
    if not (copied["data"] or copied["analyza"] or report["orbits"] or report["reviews"] or report["released"]):
        print("[IMPORT] Ve složce nebylo nic k převzetí (nebo už všechno v projektu je).", flush=True)
        return 1
    return 0


# ------------------------------------------------------------------ grafy PM se třetím sloupcem

PM_VIEW = "graphs/pm_okoli.png"


def png_width(path):
    try:
        with open(path, "rb") as stream:
            head = stream.read(24)
        return int.from_bytes(head[16:20], "big") if head.startswith(b"\x89PNG") else 0
    except OSError:
        return 0


def stitched_for(star, cad, source):
    data = read_folder(star / "data" / cad) / "stitched.txt"
    if data.is_file():
        return data
    try:   # starší projekty: cesta k datům je uložená u analýzy
        stitched = Path(_json(source / "inputs.json").get("group", {}).get("stitched", ""))
        return stitched if stitched.is_file() else None
    except (TypeError, ValueError):
        return None


def cmd_pm_plots(a):
    """Doplní ke grafu PM třetí sloupec (spektrum okolí každé frekvence) jen z hotových výsledků.

    Nový graf se uloží vedle jako graphs/pm_okoli.png ve složce projektu; původní pm_evolution.png ani
    výsledky staršího projektu se nemění, takže rozhodnutí ruční revize zůstávají platná."""
    import tess_lombscargle_kompaktni as engine
    project = Path(a.project).resolve()
    tics = {t.upper() for t in read_tics(a.tic_list)} if a.tic_list else None
    counts = defaultdict(int)
    style = styl_grafu.current()
    folders = [f for f in sorted(stars_dir(project).glob("TIC_*/analyza/*"), key=lambda f: (int(f.parent.parent.name[4:]), _cad_key(f.name)))
               if f.is_dir() and (tics is None or f.parent.parent.name.upper() in tics)]
    for index, folder in enumerate(folders, 1):
        star, cad = folder.parent.parent, folder.name
        label = f"{star.name}/{cad}"
        source = read_folder(folder)
        output = folder / PM_VIEW
        if not (source / "pm.csv").is_file():
            counts["bez PM"] += 1
            continue
        original = source / "graphs" / "pm_evolution.png"
        fresh = output.is_file() and output.stat().st_mtime >= (source / "pm.csv").stat().st_mtime
        if getattr(a, "redraw", False):      # jen grafy, které neodpovídají nastavení grafů (přerušený běh pokračuje)
            shown = output if fresh else original
            note = style.note(kombinace.plot_note(kombinace.from_reference(_json(source / "reference.json"))))
            if anglicky.is_english_plot(shown, note) and png_width(shown) >= 2400:
                counts["už překresleno"] += 1
                continue
        elif png_width(original) >= 2400:
            counts["už má třetí sloupec"] += 1
            continue
        elif fresh:
            counts["už překresleno"] += 1
            continue
        stitched = stitched_for(star, cad, source)
        if stitched is None:
            print(f"[GRAFY PM] {label}: chybí data (stitched.txt), graf nejde doplnit.", flush=True)
            counts["chybí data"] += 1
            continue
        print(f"[GRAFY PM] {index}/{len(folders)} {label}", flush=True)
        try:
            engine.replot_pm_neighbourhood(source, stitched, cadence_seconds(cad), output, label)
            counts["překresleno"] += 1
        except Exception as exc:
            print(f"[GRAFY PM] {label}: {exc}", flush=True)
            counts["chyba"] += 1
    summary = ", ".join(f"{k}: {v}" for k, v in counts.items()) or "žádná analýza"
    print(f"[GRAFY PM] Hotovo – {summary}.", flush=True)
    if counts["překresleno"]:
        print("[GRAFY PM] Nové grafy jsou v detailu hvězdy i v ruční revizi; původní grafy zůstaly beze změny.", flush=True)
    return 1 if counts["chyba"] or counts["chybí data"] else 0


# ------------------------------------------------------------------ grafy orbit: periodogram ve frekvenci

REPLOTS = "prekresleno"   # orbita/prekresleno/<TIC>/<kadence>/fit_…/orbita.png – překreslené grafy (zdroj se nemění)


def replot_override(orbit_dir, fit_id):
    path = Path(orbit_dir) / REPLOTS / fit_id / "orbita.png"
    return path if path.is_file() else None


def fit_relations(payload, star=None):
    """Násobky a součty frekvencí mezi sériemi uloženého fitu: {'120s:F3': '2×F1'}. Jen čte reference.json analýz."""
    joint = payload.get("joint_cadences") or None
    folders = ({str(s.get("cadence")): s.get("source_folder") for s in joint.get("sources") or []} if joint
               else {str(payload.get("cadence")): payload.get("source_folder")})

    def reference(cadence):
        places = [folders.get(cadence)] + ([read_folder(Path(star) / "analyza" / cadence)] if star is not None else [])
        return next((r for r in (_json(Path(p) / "reference.json") for p in places if p) if r), None)
    return kombinace.for_series(joint, payload.get("cadence"), payload.get("modes"), reference)


def replot_orbit(fit_dir, output, star=None):
    """Graf orbity znovu z uloženého fitu: stejné parametry, žádný nový fit; periodogram ve frekvenci.

    Podklady fitu (pm.csv …) se načtou znovu a ověří: jejich otisk i χ² s uloženými parametry musí sedět
    s fit_result.json, jinak se graf nekreslí. Funguje pro úsporný i původní fitter (JIH)."""
    compact, payload, args, data, result = load_fit_data(fit_dir, star)
    output = Path(output)
    output.parent.mkdir(parents=True, exist_ok=True)
    tmp = output.with_name(output.stem + ".tmp.png")
    compact.plot_fit(data, result, tmp, f"{payload['target']} / {payload['cadence']}", relations=fit_relations(payload, star))
    os.replace(tmp, output)
    return output


def load_fit_data(fit_dir, star=None):
    """Podklady uloženého fitu načtené znovu a ověřené (otisky vstupů, χ² s uloženými parametry).
    Vrací (úsporný fitter, fit_result, nastavení, data, výsledek). Nic se nefituje."""
    return load_fit_inputs(fit_dir, star)[:5]


def load_fit_inputs(fit_dir, star=None):
    """Totéž co load_fit_data a navíc otisky vstupů a popis úlohy, se kterými jde uložit další fit stejných dat."""
    import importlib
    import numpy as np
    fit_dir = Path(fit_dir)
    payload = _json(fit_dir / "fit_result.json")
    if not payload.get("parameters") or not payload.get("arguments"):
        raise ValueError("fit_result.json neobsahuje parametry fitu")
    compact = importlib.import_module("fittovani_orbit_kompaktni")
    mod = importlib.import_module("fittovani_orbit_puvodni") if (fit_dir / "periodogram.csv").is_file() else compact
    args = argparse.Namespace(**payload["arguments"])
    trial = getattr(args, "trial_period", None)
    if isinstance(trial, dict):
        # Fit zvolené periody hledal jen v úzkém okně. Kontroly (vynechání módu, kontrola periody, modely) musí
        # prohledat celý původní rozsah, rozšířený tak, aby v něm zvolená perioda ležela.
        args.period_min, args.period_max, args.period_guess = trial["search_min"], trial["search_max"], None
    n = int(getattr(args, "quadrature_points", 32) or 32)      # stejná kvadratura PM okna jako při fitu
    if len(mod.QUAD_NODES) != n:
        from numpy.polynomial.legendre import leggauss
        mod.QUAD_NODES, mod.QUAD_WEIGHTS = leggauss(n)
        compact.QUAD_NODES, compact.QUAD_WEIGHTS = mod.QUAD_NODES, mod.QUAD_WEIGHTS

    def locate(folder, cadence):
        candidates = [Path(folder)] if folder else []
        if star is not None:
            candidates.append(read_folder(Path(star) / "analyza" / cadence))   # disk připojený jinde / knihovna
        for candidate in candidates:
            if (candidate / "pm.csv").is_file():
                return candidate
        raise ValueError(f"podklady fitu ({cadence}) nejsou dostupné")

    snapshot = mod.Snapshot()
    joint = payload.get("joint_cadences")
    if joint:
        members = [dict(tic=payload["target"], cadence=src["cadence"], cadence_s=src["cadence_s"],
                        folder=locate(src.get("source_folder"), src["cadence"]),
                        suggested_modes=src["selected_modes"] if isinstance(src.get("selected_modes"), list) else None)
                   for src in joint["sources"]]
        job = dict(tic=payload["target"], cadence=payload["cadence"], pipeline=True, members=members)
        data = mod.load_joint_pipeline(job, args, snapshot)
    else:
        job = dict(tic=payload["target"], cadence=payload["cadence"], pipeline=True, folder=locate(payload.get("source_folder"), payload["cadence"]))
        data = mod.load_pipeline(job["folder"], args, snapshot, payload.get("modes"))
    # Otisky vstupů: když se liší (např. znovu zapsaný export po navázání analýzy), rozhodne až kontrola χ²
    # s uloženými parametry níže – ta ověří, že měření jsou číselně stejná.
    hashes_match = sorted(snapshot.hashes.values()) == sorted((payload.get("source_hashes") or {}).values())
    names = payload["covariance_parameter_order"]
    drift = any(n.startswith("drift_") for n in names)
    pmin, pmax = mod.period_bounds(data, args)
    ls_period, _, frequency, power = mod.estimate_periods(data, data.nuisance_design(drift), pmin, pmax, args)
    result = mod.FitResult(parameters=np.array([payload["parameters"][n]["value"] for n in names], dtype=float),
                           covariance=np.asarray(payload["covariance"], dtype=float), parameter_names=names,
                           chi2=float(payload["chi2"]), dof=int(payload["dof"]), t_ref=float(payload["t_ref_days"]),
                           drift=drift, ls_period=ls_period, alternatives=[], notes=[], diagnostics={},
                           frequency=frequency, power=power)
    chi2 = float(np.sum((data.W @ (result.predict(data) - data.tau)) ** 2))
    if not np.isclose(chi2, result.chi2, rtol=1e-6, atol=1e-9) or len(data.rows) != payload.get("n_measurements", len(data.rows)):
        raise ValueError("podklady fitu se od fitování změnily" if not hashes_match else
                         f"uložené parametry neodpovídají podkladům (χ² {chi2:.6g} ≠ {result.chi2:.6g})")
    payload["_inputs_identical"] = hashes_match
    return compact, payload, args, data, result, snapshot, job


def cmd_orbit_plots(a):
    """Překreslí grafy orbit hvězd s periodogramem ve frekvenci (vpravo dole). Do složek fitů se nezapisuje:
    graf se uloží do orbita/prekresleno/… v projektu a aplikace ho ukazuje místo původního."""
    project = Path(a.project).resolve()
    tics = {t.upper() for t in read_tics(a.tic_list)} if a.tic_list else None
    counts = defaultdict(int)
    stars = [s for s in sorted(stars_dir(project).glob("TIC_*"), key=lambda s: int(s.name[4:]))
             if (s / "orbita").is_dir() and (tics is None or s.name.upper() in tics)]
    for star in stars:
        orbit = star / "orbita"
        root = read_folder(orbit)
        fits = sorted(root.glob(f"{star.name}/*/fit_*/fit_result.json"))
        for path in fits:
            fit_dir = path.parent
            fit_id = fit_dir.relative_to(root).as_posix()
            output = orbit / REPLOTS / fit_id / "orbita.png"
            fresh = output.is_file() and output.stat().st_mtime >= path.stat().st_mtime
            if getattr(a, "redraw", False):      # jen grafy, které neodpovídají nastavení grafů (přerušený běh pokračuje)
                fresh = anglicky.is_english_plot(output if fresh else fit_dir / "orbita.png", styl_grafu.current().note())
            if fresh:
                counts["už překresleno"] += 1
                continue
            print(f"[GRAFY ORBIT] {fit_id}", flush=True)
            try:
                replot_orbit(fit_dir, output, star)
                counts["překresleno"] += 1
            except Exception as exc:
                print(f"[GRAFY ORBIT] {fit_id}: {exc}", flush=True)
                counts["nelze překreslit"] += 1
    summary = ", ".join(f"{k}: {v}" for k, v in counts.items()) or "žádný orbitální fit"
    print(f"[GRAFY ORBIT] Hotovo – {summary}.", flush=True)
    if counts["překresleno"]:
        print("[GRAFY ORBIT] Nové grafy (periodogram ve frekvenci) jsou v detailu hvězdy i na kartě Výsledky; "
              "původní grafy ani výsledky fitu se nezměnily.", flush=True)
    return 1 if counts["nelze překreslit"] else 0


def cmd_replot(a):
    """Hotové grafy (PM, orbity, proměnnost) vykreslí znovu s anglickými popisky – jen z uložených výsledků.

    Nic se nepočítá ani nefituje, tabulky a výsledky se nemění. Graf PM a orbity se uloží vedle původního."""
    a = argparse.Namespace(project=a.project, tic_list=a.tic_list, redraw=True)
    codes = [cmd_pm_plots(a), cmd_orbit_plots(a)]
    import charakterizace_pm
    codes.append(charakterizace_pm.replot(stars_dir(a.project), overview_dir(a.project) / "promennost",
                                          {t.upper() for t in read_tics(a.tic_list)} if a.tic_list else None))
    print("[GRAFY] Hotovo.", flush=True)
    return max(codes)


# ------------------------------------------------------------------ dopočítat, co chybí

def _write_tics(path, tics):
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    Path(path).write_text("\n".join(t[4:] for t in sorted(tics, key=lambda t: int(t[4:]))) + "\n", encoding="utf-8")
    return str(path)


def cmd_dopocitat(a, fit_args):
    """U vybraných hvězd spustí jen kroky, které chybí nebo jsou zastaralé, ve správném pořadí:
    analýza → proměnnost → grafy PM → orbitální fit kandidátů → grafy orbit. Aktuální výsledky
    nechá být, do starších projektů nezapisuje. Ruční revize zůstává na uživateli (vypíše, kdo na ni čeká)."""
    project = Path(a.project).resolve()
    wanted = {t.upper() for t in read_tics(a.tic_list)} if a.tic_list else None
    temp = project / ".taufit" / "dopocitat"
    pick = lambda rows: [r for r in rows if wanted is None or r["tic"].upper() in wanted]
    rows = pick(star_status(project))
    if not rows:
        print("[DOPOČÍTAT] Žádné hvězdy k práci.", flush=True)
        return 0
    print(f"[DOPOČÍTAT] Hvězd: {len(rows)}. Stav: " + ", ".join(
        f"{NEXT_TEXT[k]} {n}" for k, n in sorted(Counter(r["next"] for r in rows).items())), flush=True)
    codes = []

    # 1) analýza – jen chybějící/zastaralé kadence; hvězdy se stejnými kadencemi najednou
    by_cads = defaultdict(list)
    for r in rows:
        if r["need_analysis"]:
            by_cads[tuple(sorted(r["need_analysis"].split(), key=_cad_key))].append(r["tic"])
    if by_cads and not a.science:
        print("[DOPOČÍTAT] Některé hvězdy potřebují analýzu, ale chybí její nastavení.", flush=True)
        by_cads = {}
    for i, (cads, tics) in enumerate(by_cads.items(), 1):
        print(f"\n[DOPOČÍTAT] Analýza {i}/{len(by_cads)}: {len(tics)} hvězd, kadence {', '.join(cads)}", flush=True)
        seconds = [cadence_seconds(c) for c in cads if cadence_seconds(c)]
        codes.append(cmd_analyza(argparse.Namespace(project=str(project), tic_list=_write_tics(temp / f"analyza_{i}.txt", tics),
                                                    cadences=seconds or None, science=a.science, extra=a.extra or "[]")))
    rows = pick(star_status(project)) if by_cads else rows

    # 2) proměnnost
    need = [r["tic"] for r in rows if r["need_variability"]]
    if need:
        print(f"\n[DOPOČÍTAT] Proměnnost: {len(need)} hvězd", flush=True)
        codes.append(run_engine("charakterizace_pm.py", ["--root", str(stars_dir(project)), "--out",
                                str(overview_dir(project) / "promennost"), "--tic-list", _write_tics(temp / "promennost.txt", need)]))

    # 3) grafy PM se třetím sloupcem (starší analýzy; aktuální se přeskočí)
    with_analysis = [r["tic"] for r in rows if r["analysis"]]
    if with_analysis:
        print(f"\n[DOPOČÍTAT] Grafy PM: kontrola {len(with_analysis)} hvězd", flush=True)
        codes.append(cmd_pm_plots(argparse.Namespace(project=str(project), tic_list=_write_tics(temp / "grafy_pm.txt", with_analysis))))

    # 3b) automatické třídění místo ruční revize (na přání, nebo když projekt ruční revizi nepoužívá)
    rows = pick(star_status(project))
    auto_dir = overview_dir(project) / "revize_automaticka"
    manual_db = overview_dir(project) / "revize" / "revize.sqlite3"
    auto_review = a.auto_review or ((auto_dir / "kandidati_automaticky.csv").is_file() and not manual_db.is_file())
    if auto_review and any(r["next"] == "review" for r in rows):
        print(f"\n[DOPOČÍTAT] Automatické třídění (místo ruční revize): "
              f"{sum(r['next'] == 'review' for r in rows)} hvězd bez rozhodnutí", flush=True)
        codes.append(run_engine("trideni_pm_kompaktni.py", ["--root", str(stars_dir(project)), "--out", str(auto_dir),
                                "--jen-trideni", "--no-open", "--port", "0",
                                "--automaticky-seznam", str(auto_dir / "kandidati_automaticky.csv")]))
        rows = pick(star_status(project))

    # 4) orbitální fit kandidátů bez orbity nebo s orbitou ze starší analýzy
    need = {r["tic"].upper() for r in rows if r["next"] == "fit"}
    candidates = [r for r in read_csv(overview_dir(project) / "revize" / "kandidati_pro_fit.csv")
                  if r.get("tic") and _tic_upper(r["tic"]) in need]
    manual = {_tic_upper(r["tic"]) for r in candidates}
    reviews = load_reviews(project)
    candidates += [r for r in read_csv(auto_dir / "kandidati_automaticky.csv")
                   if _tic_upper(r.get("tic", "")) in need - manual and not reviews.get(_tic_upper(r["tic"]))]
    if candidates:
        path = temp / "kandidati.csv"
        write_csv(path, candidates, list(candidates[0].keys()))
        print(f"\n[DOPOČÍTAT] Orbitální fit: {len({_tic_upper(r['tic']) for r in candidates})} kandidátů", flush=True)
        codes.append(cmd_fit(argparse.Namespace(project=str(project), candidates=str(path), tic=None, modes=None,
                                                only_new=False), fit_args))
    elif need:
        print(f"\n[DOPOČÍTAT] {len(need)} kandidátů čeká na fit, ale nejsou v seznamu pro fit z ruční revize "
              "(otevři 03 Ruční revizi, seznam se tím obnoví).", flush=True)

    # 5) grafy orbit s periodogramem ve frekvenci
    with_orbit = [r["tic"] for r in pick(star_status(project)) if r["orbits"]]
    if with_orbit:
        print(f"\n[DOPOČÍTAT] Grafy orbit: kontrola {len(with_orbit)} hvězd", flush=True)
        codes.append(cmd_orbit_plots(argparse.Namespace(project=str(project), tic_list=_write_tics(temp / "grafy_orbit.txt", with_orbit))))

    rebuild_overview(project)
    rows = pick(star_status(project))
    counts = Counter(r["next"] for r in rows)
    print("\n[DOPOČÍTAT] Hotovo. Stav vybraných hvězd: " + ", ".join(
        f"{NEXT_TEXT[k]}: {n}" for k, n in sorted(counts.items())), flush=True)
    waiting = [r["tic"] for r in rows if r["next"] == "review"]
    if waiting:
        print(f"[DOPOČÍTAT] Na ruční revizi čeká {len(waiting)} hvězd (03 Ruční revize, filtr „Neposouzené“): "
              + ", ".join(waiting[:25]) + (" …" if len(waiting) > 25 else ""), flush=True)
    left = [r["tic"] for r in rows if r["next"] in ("analysis", "download")]
    if left:
        print(f"[DOPOČÍTAT] Zůstalo {len(left)} hvězd bez dat nebo s neúspěšnou analýzou: " + ", ".join(left[:25]), flush=True)
    return 1 if left or any(c not in (0, 1) for c in codes) else 0


def _tic_upper(value):
    try:
        return tic_name(value).upper()
    except ValueError:
        return ""


# ------------------------------------------------------------------ odebrání hvězd z projektu

def remove_stars(project, tics):
    """Hvězdy z projektu do odebrane/<datum>/ – nic se nemaže, vrátit je jde restore_stars."""
    project = Path(project)
    dest = project / "odebrane" / stamp()
    moved = []
    for tic in tics:
        folder = stars_dir(project) / tic_name(tic)
        if folder.is_dir():
            dest.mkdir(parents=True, exist_ok=True)
            shutil.move(str(folder), str(dest / folder.name))
            moved.append(folder.name)
    if moved:
        rebuild_overview(project)
    return moved, dest


def restore_stars(project):
    project = Path(project)
    restored, skipped = [], []
    for folder in sorted((project / "odebrane").glob("*/TIC_*")):
        target = stars_dir(project) / folder.name
        if target.exists():
            skipped.append(folder.name)
            continue
        shutil.move(str(folder), str(target))
        restored.append(folder.name)
    for batch in (project / "odebrane").glob("*"):
        try:
            batch.rmdir()
        except OSError:
            pass
    if restored:
        rebuild_overview(project)
    return restored, skipped


# ------------------------------------------------------------------

def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    passthrough = []
    if "--" in argv:
        index = argv.index("--")
        argv, passthrough = argv[:index], argv[index + 1:]
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="command", required=True)
    an = sub.add_parser("analyza")
    an.add_argument("--project", required=True)
    an.add_argument("--tic-list")
    an.add_argument("--cadences", nargs="*", type=float)
    an.add_argument("--science", required=True, help="JSON: nastavení, která mění výsledek")
    an.add_argument("--extra", default="[]", help="JSON: ostatní volby analýzy (grafy, počet úloh)")
    fi = sub.add_parser("fit")
    fi.add_argument("--project", required=True)
    fi.add_argument("--candidates")
    fi.add_argument("--tic", nargs="*")
    fi.add_argument("--modes", nargs="*")
    fi.add_argument("--jen-nove", dest="only_new", action="store_true",
                    help="Fitovat jen kandidáty, kteří ještě nemají orbitu (hotové výsledky zůstanou)")
    pr = sub.add_parser("prehled")
    pr.add_argument("--project", required=True)
    gp = sub.add_parser("grafy-pm", help="Doplnit do grafů PM třetí sloupec (okolí frekvence)")
    gp.add_argument("--project", required=True)
    gp.add_argument("--tic-list")
    gp.add_argument("--znovu", dest="redraw", action="store_true",
                    help="Překreslit i grafy, které třetí sloupec už mají (nový vzhled: relativní amplitudy, výraznější pás rozlišení)")
    dp = sub.add_parser("dopocitat", help="Spustit jen kroky, které u hvězd chybí nebo jsou zastaralé")
    dp.add_argument("--project", required=True)
    dp.add_argument("--tic-list")
    dp.add_argument("--science", help="JSON: nastavení analýzy (pro chybějící/zastaralé analýzy)")
    dp.add_argument("--extra", default="[]")
    dp.add_argument("--auto-revize", dest="auto_review", action="store_true",
                    help="Hvězdy bez rozhodnutí roztřídit automaticky (místo ruční revize)")
    go = sub.add_parser("grafy-orbit", help="Překreslit grafy orbit s periodogramem ve frekvenci")
    go.add_argument("--project", required=True)
    go.add_argument("--tic-list")
    go.add_argument("--znovu", dest="redraw", action="store_true", help="Překreslit i grafy, které ještě nemají anglické popisky")
    rp = sub.add_parser("prekreslit", help="Hotové grafy vykreslit znovu s anglickými popisky (nic se nepočítá)")
    rp.add_argument("--project", required=True)
    rp.add_argument("--tic-list")
    im = sub.add_parser("import")
    im.add_argument("--project", required=True)
    im.add_argument("--source", required=True)
    im.add_argument("--orbity", help="Názvy složek orbit k převzetí, oddělené čárkou, v pořadí priority "
                                     "(výchozí: jen orbitalni_fity_spolecne, pokud existuje)")
    im.add_argument("--odkazem", dest="link", action="store_true",
                    help="Nic nekopírovat: v projektu jen odkazy na původní složky (ty se nikdy nemění)")
    a = p.parse_args(argv)
    if getattr(a, "project", None):
        styl_grafu.use(a.project)          # jednotky a popisky grafů projektu, i pro spuštěné výpočty
    if a.command == "analyza":
        return cmd_analyza(a)
    if a.command == "fit":
        return cmd_fit(a, passthrough)
    if a.command == "dopocitat":
        return cmd_dopocitat(a, passthrough)
    if a.command == "grafy-orbit":
        return cmd_orbit_plots(a)
    if a.command == "prekreslit":
        return cmd_replot(a)
    if a.command == "grafy-pm":
        return cmd_pm_plots(a)
    if a.command == "prehled":
        print(f"[KNIHOVNA] Souhrn orbit: {rebuild_overview(a.project)} řádků.", flush=True)
        return 0
    return cmd_import(a)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        print("\n[KNIHOVNA] Přerušeno; hotové části zůstávají uložené.", flush=True)
        sys.exit(130)
