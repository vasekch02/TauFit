#!/usr/bin/env python3
"""Starší a aktuální orbitální fity hvězdy: přehled, porovnání, odebírání do archivu a vrácení (knihovna hvězd).

Aktuální je fit z posledního souhrnu hvězdy (souhrn_orbit.csv) – jen ten používá klasifikace. Každý nový fit
s jinými módy nebo nastavením má vlastní složku, takže starší zůstávají na disku. Odebraný fit se přesune do
hvezdy/TIC_…/archiv/odebrane_fity/<kadence>/fit_… a jde vrátit; natrvalo se maže jen z archivu. Hodnoty odebraných
i smazaných fitů zůstávají v prehled/orbity/historie_fitu.csv. Nic se nefituje ani nepřepočítává.
"""
from __future__ import annotations

from datetime import datetime
import math
from pathlib import Path
import re
import shutil
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
import anglicky                         # noqa: E402
import klasifikace_dvojhvezd as K       # noqa: E402
import knihovna                         # noqa: E402

REMOVED = "odebrane_fity"
TRIALS = "zkousene_periody"             # fity se zvolenou periodou (fit_periody.py): vedle hlavního, výsledky hvězdy nemění
CURRENT, OLDER, ARCHIVED, IMPORTED, DELETED, TRIAL = "aktuální", "starší", "odebraný", "ze staršího projektu", "smazaný", "zkoušená perioda"
REPLOT_COPY = "orbita_prekresleno.png"
FIT = r"fit_[A-Za-z0-9_-]+"
CADENCE = r"[0-9A-Za-z_.-]+"
LEDGER = ["tic", "cadence", "fit", "state", "changed", "created", "modes", "P", "sigma_P", "x", "sigma_x", "e", "sigma_e", "delta_bic", "chi2_red",
          "N", "segments", "rating", "rating_note", "loo", "kepler_vs_poly"]
NUMBERS = ("P", "sigma_P", "x", "sigma_x", "e", "sigma_e", "delta_bic", "chi2_red", "N", "segments", "kepler_vs_poly")


def ledger_path(project):
    return knihovna.overview_dir(project) / "orbity" / "historie_fitu.csv"


def keep_older(folder, tic, fit_id):
    """Před přepsáním výsledku kontroly (vynechání módu, porovnání modelů) uloží stranou výsledek jiného fitu."""
    folder = Path(folder)
    saved = K._json(folder / f"{tic}.json") or {}
    name = Path(str(saved.get("fit") or "")).name
    if not re.fullmatch(FIT, name) or name == Path(str(fit_id)).name:
        return
    dest = folder / "starsi"
    dest.mkdir(parents=True, exist_ok=True)
    for suffix in (".json", ".png"):
        if (folder / (tic + suffix)).is_file():
            shutil.copy2(folder / (tic + suffix), dest / f"{tic}__{name}{suffix}")


def _check(project, kind, tic, fit):
    folder = K.classification_dir(project) / kind
    saved = K._json(folder / f"{tic}.json") or {}
    if Path(str(saved.get("fit") or "")).name == fit:
        return saved
    return K._json(folder / "starsi" / f"{tic}__{fit}.json") or {}


def trial_info(payload):
    """U fitu zvolené periody: co bylo zvoleno a jestli fit skončil na kraji okna (tam žádné minimum není)."""
    chosen = (payload.get("arguments") or {}).get("trial_period")
    window = (payload.get("diagnostics") or {}).get("trial_window_days")
    P = K.num(((payload.get("parameters") or {}).get("P_orb_days") or {}).get("value"))
    if not isinstance(chosen, dict) or not window or P is None:
        return None
    low, high = window
    return dict(P=K.num(chosen.get("P")), window=window, edge=bool(min(1 / low - 1 / P, 1 / P - 1 / high) < .02 * (1 / low - 1 / high)))


def _values(payload):
    p, d = payload.get("parameters") or {}, payload.get("diagnostics") or {}
    get = lambda name, part: K.num((p.get(name) or {}).get(part))
    return dict(created=payload.get("created_utc") or "", modes=[str(m) for m in payload.get("modes") or []],
                P=get("P_orb_days", "value"), sigma_P=get("P_orb_days", "sigma"), x=get("a1_sini_c_s", "value"),
                sigma_x=get("a1_sini_c_s", "sigma"), e=get("e", "value"), sigma_e=get("e", "sigma"),
                delta_bic=K.model_comparison(payload).get("delta_bic", K.num(d.get("delta_BIC_null_minus_orbit"))),
                chi2_red=K.num(payload.get("reduced_chi2")), chi2=K.num(payload.get("chi2")), cycles=K.num(d.get("cycles_covered")), trial=trial_info(payload), N=payload.get("n_measurements"), segments=payload.get("n_segments"))


def _current_ids(root, tic):
    """Složky fitů z posledního souhrnu dané složky orbit."""
    out = set()
    for row in knihovna.read_csv(Path(root) / "souhrn_orbit.csv"):
        name = Path(str(row.get("result_folder") or "").replace("\\", "/")).name
        if row.get("status") != "not_fitted" and knihovna.norm_tic(row.get("tic")) == tic and re.fullmatch(FIT, name):
            out.add((str(row.get("cadence")), name))
    return out


def list_fits(project, tic, ratings=None, details=True):
    """Všechny fity hvězdy, aktuální první, pak od nejnovějšího. ref jednoznačně určuje složku pro další akce."""
    project, tic = Path(project), knihovna.tic_name(tic)
    star = knihovna.stars_dir(project) / tic
    ratings = knihovna.load_ratings(knihovna.ratings_file(project), []) if ratings is None else ratings
    found = []

    def add(folder, state, ref):
        payload = K._json(folder / "fit_result.json")
        if not isinstance(payload, dict) or not isinstance(payload.get("parameters"), dict):
            return
        cadence, name = folder.parent.name, folder.name
        rating = ratings.get(knihovna.fit_key(tic, cadence, name)) or {}
        item = dict(ref=ref, tic=tic, cadence=cadence, fit=name, state=state, rating=rating.get("hodnoceni", ""),
                    rating_note=rating.get("poznamka", ""), image=image_path(project, tic, ref) is not None, **_values(payload))
        if details:
            loo, models = _check(project, "vynechani_modu", tic, name), _check(project, "modely", tic, name)
            drift = not (payload.get("arguments") or {}).get("no_drift")
            item.update(loo="zastaralé (starší výpočet trendů kadencí)" if K.loo_outdated(loo, drift) else loo.get("summary", ""), kepler_vs_poly=K.num(models.get("kepler_vs_poly")),
                        relations=knihovna.fit_relations(payload, star))
        found.append(item)

    orbit = star / "orbita"
    root = knihovna.read_folder(orbit)
    own = root == orbit
    current = _current_ids(root, tic) if root.is_dir() else set()
    for folder in sorted(root.glob(f"{tic}/*/fit_*")) if root.is_dir() else []:
        state = CURRENT if (folder.parent.name, folder.name) in current else OLDER if own else IMPORTED
        add(folder, state, f"orbita:{folder.parent.name}/{folder.name}")
    for folder in sorted((star / TRIALS).glob("*/fit_*")):
        add(folder, TRIAL, f"zkousena:{folder.parent.name}/{folder.name}")
    for folder in sorted((star / "archiv" / REMOVED).glob("*/fit_*")):
        add(folder, ARCHIVED, f"odebrane:{folder.parent.name}/{folder.name}")
    for old in sorted((star / "archiv").glob("*/orbita")):       # orbity převzaté ze staršího projektu před novým fitem
        source = knihovna.read_folder(old)
        for folder in sorted(source.glob(f"{tic}/*/fit_*")) if source.is_dir() else []:
            if not any((f["cadence"], f["fit"]) == (folder.parent.name, folder.name) for f in found):
                add(folder, IMPORTED, f"archiv:{old.parent.name}/{folder.parent.name}/{folder.name}")
    found.sort(key=lambda f: f["created"], reverse=True)
    found.sort(key=lambda f: f["state"] != CURRENT)
    return found


def fit_folder(project, tic, ref):
    star = knihovna.stars_dir(project) / knihovna.tic_name(tic)
    tic = star.name
    for pattern, base in ((rf"orbita:({CADENCE})/({FIT})", lambda m: knihovna.read_folder(star / "orbita") / tic / m[1] / m[2]),
                          (rf"zkousena:({CADENCE})/({FIT})", lambda m: star / TRIALS / m[1] / m[2]),
                          (rf"odebrane:({CADENCE})/({FIT})", lambda m: star / "archiv" / REMOVED / m[1] / m[2]),
                          (rf"archiv:({CADENCE})/({CADENCE})/({FIT})",
                           lambda m: knihovna.read_folder(star / "archiv" / m[1] / "orbita") / tic / m[2] / m[3])):
        m = re.fullmatch(pattern, str(ref))
        if m and not any(set(part) <= {"."} for part in m.groups()):
            return base(m)
    raise ValueError("Neplatný identifikátor fitu.")


def image_path(project, tic, ref):
    folder = fit_folder(project, tic, ref)
    star = knihovna.stars_dir(project) / knihovna.tic_name(tic)
    options = [folder / REPLOT_COPY, folder / "orbita.png"]
    if str(ref).startswith("orbita:"):
        override = knihovna.replot_override(star / "orbita", f"{star.name}/{folder.parent.name}/{folder.name}")
        options = [p for p in (override, folder / "orbita.png") if p]
    return next((p for p in options if p.is_file()), None)


# ------------------------------------------------------------------ porovnání

def counterpart(old, fits):
    """Aktuální fit, se kterým se starší porovnává: přednostně stejná kadence."""
    now = [f for f in fits if f["state"] == CURRENT]
    return next((f for f in now if f["cadence"] == old["cadence"]), now[0] if now else None)


def compare(old, new):
    """Rozdíl nový − starý. σ rozdílu = √(σ_starý² + σ_nový²), stejně jako u kontroly vynechání módu; fity sdílejí
    většinu dat, takže shoda má vyjít výrazně pod 1σ."""
    out = dict(removed=[m for m in old["modes"] if m not in new["modes"]], added=[m for m in new["modes"] if m not in old["modes"]])
    for key in ("P", "x", "e"):
        a, b, sa, sb = old[key], new[key], old["sigma_" + key], new["sigma_" + key]
        out["delta_" + key] = b - a if None not in (a, b) else None
        width = math.hypot(sa, sb) if None not in (sa, sb) else 0
        out[f"delta_{key}_sigma"] = abs(b - a) / width if None not in (a, b) and width > 0 else None
    return out


def history(project, tic):
    """Podklad pro aplikaci: fity hvězdy, porovnání starších s aktuálním a poznámky z ruční revize."""
    fits = list_fits(project, tic)
    for f in fits:
        new = None if f["state"] == CURRENT else counterpart(f, fits)
        f["compare"] = dict(compare(f, new), ref=new["ref"]) if new else None
    notes = [f"{cad}: {r['note']}" for cad, r in sorted(K.load_review_rows(project, []).get(knihovna.tic_name(tic), {}).items()) if r["note"]]
    return dict(tic=knihovna.tic_name(tic), fits=fits, notes=notes)


# ------------------------------------------------------------------ odebrání, vrácení, smazání

def load_ledger(project):
    out = {}
    for row in knihovna.read_csv(ledger_path(project)):
        item = dict(row, modes=[m for m in (row.get("modes") or "").split(";") if m])
        for key in NUMBERS:
            item[key] = K.num(row.get(key))
        out[(row.get("tic"), row.get("cadence"), row.get("fit"))] = item
    return out


def remember(project, fits, state):
    """Zapíše hodnoty fitů do trvalého přehledu (přežijí odebrání i smazání)."""
    now = datetime.now().astimezone().isoformat(timespec="seconds")
    with knihovna.manual_lock:
        rows = load_ledger(project)
        for f in fits:
            rows[(f["tic"], f["cadence"], f["fit"])] = dict(f, state=state, changed=now)
        ordered = sorted(rows.values(), key=lambda r: (int(r["tic"][4:]), r["cadence"], r["created"]))
        ledger_path(project).parent.mkdir(parents=True, exist_ok=True)
        knihovna.write_csv(ledger_path(project), [{k: ";".join(r[k]) if k == "modes" else "" if r.get(k) is None else r.get(k) for k in LEDGER}
                                                  for r in ordered], LEDGER)


def _pick(project, tic, refs, state, message, fits=None):
    fits = {f["ref"]: f for f in (fits if fits is not None else list_fits(project, tic))}
    chosen = [fits.get(ref) for ref in refs]
    if not chosen or any(f is None or f["state"] != state for f in chosen):
        raise ValueError(message)
    return chosen


def remove(project, tic, refs, fits=None):
    """Starší fity do archivu hvězdy. Aktuální fit ani fity ze starších projektů odebrat nejdou."""
    project, tic = Path(project), knihovna.tic_name(tic)
    fits = list_fits(project, tic) if fits is None else fits
    chosen = _pick(project, tic, refs, OLDER, "Odebrat jde jen starší fit uložený v tomto projektu. Obnov přehled fitů.", fits)
    if not any(f["state"] == CURRENT for f in fits):
        raise ValueError(f"{tic}: hvězda nemá aktuální fit, starší proto zůstanou.")
    star = knihovna.stars_dir(project) / tic
    remember(project, chosen, ARCHIVED)
    for f in chosen:
        source, dest = fit_folder(project, tic, f["ref"]), star / "archiv" / REMOVED / f["cadence"] / f["fit"]
        if dest.exists():
            dest = dest.with_name(dest.name + "-" + re.sub(r"\D", "", knihovna.stamp()))
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(source), str(dest))
        override = knihovna.replot_override(star / "orbita", f"{tic}/{f['cadence']}/{f['fit']}")
        if override:
            shutil.move(str(override), str(dest / REPLOT_COPY))
            _drop_empty(override.parent, star / "orbita")
        _drop_empty(source.parent, star / "orbita")
    return len(chosen)


def _drop_empty(folder, stop):
    while folder != stop and stop in folder.parents:
        try:
            folder.rmdir()
        except OSError:
            return
        folder = folder.parent


def restore(project, tic, refs):
    """Odebrané fity zpátky mezi starší."""
    project, tic = Path(project), knihovna.tic_name(tic)
    star = knihovna.stars_dir(project) / tic
    if knihovna.read_folder(star / "orbita") != star / "orbita":
        raise ValueError(f"{tic}: orbity hvězdy se čtou ze staršího projektu, do kterého se nezapisuje.")
    chosen = _pick(project, tic, refs, ARCHIVED, "Odebraný fit nenalezen. Obnov přehled fitů.")
    for f in chosen:
        source = fit_folder(project, tic, f["ref"])
        dest = star / "orbita" / tic / f["cadence"] / f["fit"]
        if dest.exists():
            raise ValueError(f"{tic}: fit {f['fit']} už mezi fity hvězdy je.")
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(source), str(dest))
        if (dest / REPLOT_COPY).is_file():
            override = star / "orbita" / knihovna.REPLOTS / tic / f["cadence"] / f["fit"] / "orbita.png"
            override.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(dest / REPLOT_COPY), str(override))
        _drop_empty(source.parent, star / "archiv")
    remember(project, chosen, OLDER)
    return len(chosen)


def delete(project, tic, refs):
    """Natrvalo smaže fity z archivu odebraných; jejich hodnoty zůstanou v historie_fitu.csv."""
    project, tic = Path(project), knihovna.tic_name(tic)
    chosen = _pick(project, tic, refs, ARCHIVED, "Smazat jde jen fit, který je mezi odebranými. Obnov přehled fitů.")
    remember(project, chosen, DELETED)
    for f in chosen:
        source = fit_folder(project, tic, f["ref"])
        shutil.rmtree(source)
        _drop_empty(source.parent, knihovna.stars_dir(project) / tic / "archiv")
    return len(chosen)


def delete_trial(project, tic, refs):
    """Smaže fity zvolené periody (jdou kdykoli spočítat znovu); jejich hodnoty zůstanou v historie_fitu.csv."""
    project, tic = Path(project), knihovna.tic_name(tic)
    chosen = _pick(project, tic, refs, TRIAL, "Fit zvolené periody nenalezen. Obnov přehled fitů.")
    remember(project, chosen, DELETED)
    for f in chosen:
        source = fit_folder(project, tic, f["ref"])
        shutil.rmtree(source)
        _drop_empty(source.parent, knihovna.stars_dir(project) / tic)
    return len(chosen)


def promote(project, tic, ref):
    """Starší fit nebo fit zvolené periody se stane hlavním; dosavadní hlavní zůstane mezi staršími, takže jde vrátit.

    Nic se nefituje. Podklady se před přepnutím ověří (χ² s uloženými parametry), aby se hlavním nestal fit
    jiných dat. Do staršího projektu (odkaz) se nezapisuje: orbity hvězdy se nejdřív převezmou do knihovny."""
    import fittovani_orbit_kompaktni as F
    project, tic = Path(project), knihovna.tic_name(tic)
    star = knihovna.stars_dir(project) / tic
    fits = list_fits(project, tic, details=False)
    chosen = next((f for f in fits if f["ref"] == ref and f["state"] in (OLDER, TRIAL)), None)
    if chosen is None:
        raise ValueError("Hlavním může být jen starší fit z tohoto projektu nebo fit zvolené periody. Obnov přehled fitů.")
    if (chosen["trial"] or {}).get("edge"):
        raise ValueError("Fit skončil na kraji hledaného okna, u zvolené periody žádné řešení není. Hlavním být nemůže.")
    now = next((f for f in fits if f["state"] == CURRENT and f["cadence"] == chosen["cadence"]), None)
    if now is None:
        raise ValueError(f"Hvězda nemá hlavní fit stejných kadencí ({chosen['cadence']}), nejde ho proto vyměnit.")
    source = fit_folder(project, tic, ref)
    try:
        knihovna.load_fit_data(source, star)
    except Exception as exc:
        raise ValueError(f"Fit nejde použít jako hlavní: {exc}. Přefituj hvězdu znovu.") from exc
    orbit = star / "orbita"
    root = knihovna.read_folder(orbit)
    rows = [r for r in knihovna.read_csv(root / "souhrn_orbit.csv") if knihovna.norm_tic(r.get("tic")) == tic]
    if root != orbit or knihovna.has_pointers(orbit):
        fresh = star / f".orbita_{knihovna.stamp()}"
        knihovna.copy_dir(root / tic, fresh / tic)
        knihovna.archive_folder(star, orbit, "orbita")
        fresh.rename(orbit)
        for r in rows:
            name = Path(str(r.get("result_folder") or "").replace("\\", "/")).name
            if re.fullmatch(FIT, name):
                r["result_folder"] = str(orbit / tic / r["cadence"] / name)
    dest = orbit / tic / chosen["cadence"] / chosen["fit"]
    if chosen["state"] == TRIAL:
        if dest.exists():
            raise ValueError(f"{tic}: fit {chosen['fit']} už mezi fity hvězdy je.")
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(source), str(dest))
        _drop_empty(source.parent, star)
    new = F.summary_row(K._json(dest / "fit_result.json"), dest)
    done, out = False, []
    for r in rows:
        if r.get("cadence") == chosen["cadence"]:
            if not done:
                out.append(new)
            done = True
        else:
            out.append(r)
    F.save_csv(orbit / "souhrn_orbit.csv", out if done else [*out, new])
    knihovna.rebuild_overview(project)
    return now, chosen


def _stars(project, tics=None):
    wanted = {knihovna.tic_name(t) for t in tics} if tics else None
    return [s.name for s in sorted(knihovna.stars_dir(project).glob("TIC_*"), key=lambda s: int(s.name[4:]))
            if wanted is None or s.name in wanted]


def cleanup(project, tics=None, dry=False):
    """Všechny starší fity vybraných (jinak všech) hvězd do archivu. dry: jen spočítat."""
    ratings = knihovna.load_ratings(knihovna.ratings_file(project), [])
    count, stars, problems = 0, 0, []
    for tic in _stars(project, tics):
        try:
            fits = list_fits(project, tic, ratings, details=not dry)
            refs = [f["ref"] for f in fits if f["state"] == OLDER]
            if not refs or not any(f["state"] == CURRENT for f in fits):
                continue
            count += len(refs) if dry else remove(project, tic, refs, fits)
            stars += 1
        except (OSError, ValueError) as exc:
            problems.append(f"{tic}: {exc}")
    return dict(fits=count, stars=stars, problems=problems)


# ------------------------------------------------------------------ export

def export(project):
    """Tabulka starý × nový fit pro všechny hvězdy s více fity (i odebranými a smazanými)."""
    project = Path(project)
    ratings, ledger = knihovna.load_ratings(knihovna.ratings_file(project), []), load_ledger(project)
    reviews = K.load_review_rows(project, [])
    rows = []
    for tic in _stars(project):
        fits = list_fits(project, tic, ratings)
        known = {(f["cadence"], f["fit"]) for f in fits}
        fits += [r for (t, cad, name), r in ledger.items() if t == tic and (cad, name) not in known]
        note = "; ".join(f"{cad}: {r['note']}" for cad, r in sorted(reviews.get(tic, {}).items()) if r["note"])
        for old in fits:
            new = None if old["state"] == CURRENT else counterpart(old, fits)
            if not new:
                continue
            c = compare(old, new)
            row = dict(tic=tic, state_old=old["state"], cadence_old=old["cadence"], cadence_new=new["cadence"], fit_old=old["fit"], fit_new=new["fit"],
                       created_old=old["created"], created_new=new["created"], modes_removed=" ".join(c["removed"]), modes_added=" ".join(c["added"]),
                       modes_old=" ".join(old["modes"]), modes_new=" ".join(new["modes"]))
            for key, label in (("P", "P_d"), ("x", "x_s"), ("e", "e")):
                row.update({f"{label}_old": old[key], f"sigma_{label}_old": old["sigma_" + key], f"{label}_new": new[key],
                            f"sigma_{label}_new": new["sigma_" + key], f"delta_{label}": c["delta_" + key], f"delta_{label}_in_sigma": c[f"delta_{key}_sigma"]})
            for key, label in (("delta_bic", "delta_BIC"), ("chi2_red", "chi2_red"), ("N", "N"), ("segments", "segments"),
                               ("kepler_vs_poly", "delta_BIC_orbit_vs_polynomial"), ("loo", "leave_one_mode_out"), ("rating", "fit_rating")):
                row.update({f"{label}_old": old.get(key), f"{label}_new": new.get(key)})
            row["review_note"] = note
            rows.append(row)
    named = {"dobry": "good", "kontrola": "to check", "spatny": "bad"}
    states = {OLDER: "older", ARCHIVED: "removed to archive", IMPORTED: "older project", DELETED: "deleted", TRIAL: "chosen period"}
    for row in rows:
        row["state_old"] = states.get(row["state_old"], row["state_old"])
        for side in ("old", "new"):
            row[f"fit_rating_{side}"] = named.get(row[f"fit_rating_{side}"], "")
            row[f"leave_one_mode_out_{side}"] = anglicky.translate(row[f"leave_one_mode_out_{side}"] or "")
        for key, value in row.items():
            row[key] = "" if value is None else value
    path = knihovna.overview_dir(project) / "orbity" / "porovnani_fitu.csv"
    path.parent.mkdir(parents=True, exist_ok=True)
    fields = list(rows[0]) if rows else ["tic", "state_old", "cadence_old", "cadence_new", "fit_old", "fit_new"]
    knihovna.write_csv(path, rows, fields)
    return path, len(rows)
