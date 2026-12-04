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
from collections import defaultdict
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
from contextlib import contextmanager
import subprocess
import sys

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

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


def write_csv(path, rows, fields=None):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fields = fields or list(dict.fromkeys(k for r in rows for k in r))
    tmp = path.with_name(path.name + ".tmp")
    with tmp.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=fields, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)
    os.replace(tmp, path)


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

def star_status(project, variability=None, reviews=None):
    """Co je u každé hvězdy hotové (pro seznam hvězd v aplikaci a prehled/hvezdy.csv)."""
    root = stars_dir(project)
    variability = variability if variability is not None else load_variability(project)
    reviews = reviews if reviews is not None else load_reviews(project)
    rows = []
    for star in sorted((d for d in root.glob("TIC_*") if d.is_dir() and TIC_RE.fullmatch(d.name)),
                       key=lambda d: int(d.name[4:])):
        data = sorted({d.parent.name for d in star.glob("data/*/metadata.json")}, key=_cad_key)
        analysis = sorted({d.parent.name for name in ANALYSIS_FILES for d in star.glob(f"analyza/*/{name}")},
                          key=_cad_key)
        imported = sorted({d.parent.name for d in star.glob("analyza/*/taufit.json")
                           if "imported_from" in _json(d)})
        orbits = [r for r in read_csv(star / "orbita" / "souhrn_orbit.csv") if r.get("status") != "not_fitted"]
        rows.append(dict(
            tic=star.name, data=" ".join(data), analysis=" ".join(analysis), imported=" ".join(imported),
            variability="; ".join(variability.get(star.name.upper(), [])),
            review="; ".join(f"{cad}: {state}" for cad, state in sorted(reviews.get(star.name.upper(), {}).items(),
                                                                        key=lambda x: _cad_key(x[0]))),
            orbits=len(orbits),
            P_orb_days=_first(orbits, "P_orb_days"), e=_first(orbits, "e"), a1_sini_c_s=_first(orbits, "a1_sini_c_s"),
            archived=len([d for d in star.glob("archiv/*") if d.is_dir()])))
    return rows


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
        text = (r.get("labels") or "").strip()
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
    if errors:
        write_csv(overview_dir(project) / "orbity" / "chyby.csv", errors)
    else:
        (overview_dir(project) / "orbity" / "chyby.csv").unlink(missing_ok=True)
    return len(rows)


# ------------------------------------------------------------------ analýza s archivací

def planned_groups(project, tics, cadences):
    """(hvězda, kadence), které analýza spočítá: stažená data, případně jen vybrané kadence."""
    out = []
    for star in sorted(stars_dir(project).glob("TIC_*")):
        if tics is not None and star.name.upper() not in {t.upper() for t in tics}:
            continue
        for meta in sorted(star.glob("data/*/metadata.json")):
            seconds = cadence_seconds(meta.parent.name)
            if cadences and (seconds is None or not any(abs(seconds - c) < 1e-6 for c in cadences)):
                continue
            out.append((star, meta.parent.name, meta))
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
            if folder.exists() and not same:
                dest = archive_folder(star, folder, "analyza_" + cad)
                archived[folder] = dest
                print(f"[KNIHOVNA] {star.name}/{cad}: dřívější analýza přesunuta do {dest.relative_to(star)}", flush=True)
            folder.mkdir(parents=True, exist_ok=True)
            (folder / "taufit.json").write_text(json.dumps(
                dict(digest=digest, data=data_sig, run=str(run_dir), created=datetime.now().isoformat()),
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


def import_orbits(roots, project, report):
    for root in roots:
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
            if source.is_dir():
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
                if rel is not None:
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


def cmd_import(a):
    project = Path(a.project).resolve()
    source = Path(a.source).expanduser().resolve()
    if not source.is_dir():
        print(f"[IMPORT] Složka neexistuje: {source}", flush=True)
        return 2
    if source == project:
        print("[IMPORT] Nelze importovat projekt sám do sebe.", flush=True)
        return 2
    print(f"[IMPORT] Prohledávám {source} …", flush=True)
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
            print(f"[IMPORT] {tic}/{cad}: {kind}", flush=True)
            copy_dir(chosen, dest)
            if kind == "analyza":
                (dest / "taufit.json").write_text(json.dumps(
                    dict(imported_from=str(chosen), imported=datetime.now().isoformat()), ensure_ascii=False, indent=2),
                    encoding="utf-8")
            else:
                for extra in ("vyber.json", "vyber_kepler.json"):
                    src = chosen.parent / extra
                    if src.is_file() and not (dest.parent / extra).exists():
                        shutil.copy2(src, dest.parent / extra)
            copied[kind] += 1
    if orbits:
        import_orbits(orbits, project, report)
    if reviews:
        try:
            import_reviews(reviews, project, report)
        except Exception as exc:
            report["problems"].append(f"Revize se nepodařilo převzít: {exc}")
    rebuild_overview(project)
    lines = [f"Import z {source} ({datetime.now():%Y-%m-%d %H:%M})",
             f"Data: {copied['data']} dvojic hvězda/kadence, analýzy: {copied['analyza']}, "
             f"orbity: {len(report['orbits'])} hvězd, revize: {len(report['reviews'])}"]
    titles = dict(orbits="Orbity", reviews="Revize", skipped="Přeskočeno (už v projektu)",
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
    if not (copied["data"] or copied["analyza"] or report["orbits"] or report["reviews"]):
        print("[IMPORT] Ve složce nebylo nic k převzetí (nebo už všechno v projektu je).", flush=True)
        return 1
    return 0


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
    pr = sub.add_parser("prehled")
    pr.add_argument("--project", required=True)
    im = sub.add_parser("import")
    im.add_argument("--project", required=True)
    im.add_argument("--source", required=True)
    a = p.parse_args(argv)
    if a.command == "analyza":
        return cmd_analyza(a)
    if a.command == "fit":
        return cmd_fit(a, passthrough)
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
