#!/usr/bin/env python3
"""Doplní katalogové vlastnosti ke skutečně dokončeným PM orbitálním fitům.

Python 3.10+, bez dalších balíčků. Potřebuje připojení k archivům MAST a
při --gaia také ESA. Spouštěj až po dokončení fitování. Příklad:

  python3 vlastnosti_kandidatu.py --root /cesta/orbitalni_fity_spolecne
  python3 vlastnosti_kandidatu.py --root /cesta/orbitalni_fity_spolecne --gaia

Výchozí výstup: vlastnosti_kandidatu.csv vedle souhrn_orbit.csv. Jeden
řádek na fit, archivní dotazy po dávkách unikátních TIC; existující fity
se nemění. Je-li k dispozici odpovídající fit_result.json, převezme i
formální chyby odvozených orbitálních veličin. Z CSV samotného tyto chyby
nelze spolehlivě dopočítat bez kovariance.

MAST: TESS Input Catalog, ID, katalogové Teff, d, L, R, M, log g,
paralaxa, Tmag, odhad kontaminace a vybrané příznaky původu. --gaia
použije oficiální DR2 -> DR3 křížovou identifikaci ESA, ne prostou shodu
čísel ID. Nejednoznačné nebo podezřelé shody nechá k ruční kontrole.
Gaia GSP-Phot a FLAME jsou v samostatných sloupcích. TIC a Gaia hodnoty
se neprůměrují. Porovnej jejich modely a chyby, zvlášť u dvojhvězd.
Koncovky Gaia lo/hi označují hranice 16. a 84. percentilu, ne chybu
přičítanou k centrální hodnotě. Prázdné pole je chybějící hodnota.

Pro M2,min při i=90° dodej --hmotnosti SOUBOR.csv s hlavičkou
tic,M_puls_Msun,sigma_M_puls_Msun,zdroj
(sigma lze nechat prázdné; zdroj a kladná hmotnost jsou povinné).
Chyba M2,min je lokální lineární propagace nezávislých chyb f(M) a M_puls;
pokud jedna chybí, zůstane prázdná. Nezahrnuje systematiky ani jiné orbity.
Při --hmotnost-z-tic se chybějící ruční hmotnosti nahradí odhadem z TIC,
výslovně jako hypotéza M_puls = M_TIC, nikoli jako určení složky.
U nenormální TIC dispozice se takový odhad automaticky nepoužije.
Katalogová hvězda a původce pulsací mohou být odlišné; světlo může být
smíšené. PM samo neurčí skutečnou hmotnost průvodce ani sklon.

Dokumentace zdrojů:
  https://mast.stsci.edu/api/v0/_services.html
  https://outerspace.stsci.edu/spaces/TESS/pages/111023212/TIC+v8.2+and+CTL+v8.xx+Data+Release+Notes
  https://www.cosmos.esa.int/web/gaia-users/archive/writing-queries
"""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
import csv
from datetime import datetime, timezone
import hashlib
import io
import json
import math
import os
from pathlib import Path
import re
import sys
import tempfile
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

sys.path.insert(0, str(Path(__file__).resolve().parent))
import anglicky                         # noqa: E402


MAST_URL = "https://mast.stsci.edu/api/v0/invoke"
MAST_SERVICE = "Mast.Catalogs.Filtered.Tic.Rows"
GAIA_TAP = "https://gea.esac.esa.int/tap-server/tap/sync"
SUCCESS = {"fitted_requires_review", "reused"}
# IAU nominal solar mass parameter; SI exact c and au.
GM_SUN = 1.3271244e20
C = 299_792_458.
AU = 149_597_870_700.
DAY = 86400.

PARAMETERS = ("P_orb_days", "e", "a1_sini_c_s", "omega_rad", "T0_days")
ORBIT = ("tic", "cadence", "fit_status", "fit_kind",
         *(k for name in PARAMETERS for k in (name, "sigma_"+name)),
         "a1_sini_AU", "sigma_a1_sini_AU", "K1_km_s", "sigma_K1_km_s",
         "mass_function_Msun", "sigma_mass_function_Msun",
         "reduced_chi2", "cycles_covered", "n_segments", "modes", "result_folder", "fit_json_status")
MASS = ("M_puls_used_Msun", "sigma_M_puls_used_Msun", "M_puls_source", "M_puls_assumption",
        "M2_min_given_M_puls_Msun", "sigma_M2_min_conditional_Msun")

# Original field names in the MAST TIC API, output fields include units.
TIC_NUMBERS = {
    "Teff": "tic_Teff_K", "e_Teff": "tic_sigma_Teff_K",
    "d": "tic_distance_pc", "e_d": "tic_sigma_distance_pc",
    "lum": "tic_L_Lsun", "e_lum": "tic_sigma_L_Lsun",
    "rad": "tic_R_Rsun", "e_rad": "tic_sigma_R_Rsun",
    "mass": "tic_mass_Msun", "e_mass": "tic_sigma_mass_Msun",
    "logg": "tic_logg_cgs", "e_logg": "tic_sigma_logg",
    "plx": "tic_parallax_mas", "e_plx": "tic_sigma_parallax_mas",
    "Tmag": "tic_Tmag", "e_Tmag": "tic_sigma_Tmag",
    "ra": "tic_ra_deg", "dec": "tic_dec_deg", "contratio": "tic_contamination_ratio",
}
TIC_TEXT = {
    "version": "tic_version", "TeffFlag": "tic_Teff_source_flag",
    "distFlag": "tic_distance_source_flag", "SPFlag": "tic_stellar_properties_flag",
    "PARFlag": "tic_parallax_source_flag", "disposition": "tic_disposition",
    "objType": "tic_object_type",
}
GAIA_VALUES = {
    "parallax": "gaia_parallax_mas", "parallax_error": "gaia_sigma_parallax_mas",
    "ruwe": "gaia_ruwe", "phot_g_mean_mag": "gaia_Gmag", "bp_rp": "gaia_BP_minus_RP_mag",
}
GAIA_INTERVALS = {
    "teff_gspphot": ("g", "gaia_Teff_gspphot", "K"),
    "distance_gspphot": ("g", "gaia_distance_gspphot", "pc"),
    "logg_gspphot": ("g", "gaia_logg_gspphot", "cgs"),
    "mh_gspphot": ("g", "gaia_MH_gspphot", "dex"),
    "ag_gspphot": ("g", "gaia_A_G_gspphot", "mag"),
    "lum_flame": ("ap", "gaia_L_flame", "Lsun"),
    "radius_flame": ("ap", "gaia_R_flame", "Rsun"),
    "mass_flame": ("ap", "gaia_mass_flame", "Msun"),
}
GAIA_MATCH = ("gaia_dr3_source_id", "gaia_match_status", "gaia_match_separation_mas", "gaia_match_delta_G_mag",
              "gaia_flags_flame")


class ArchiveError(ValueError):
    pass


def numeric(value):
    try:
        value = float(value)
    except (ValueError, TypeError, OverflowError):
        return None
    return value if math.isfinite(value) else None


def positive(value):
    v = numeric(value)
    return v if v is not None and v > 0 else None


def text_value(value):
    if value is None:
        return ""
    s = str(value).strip()
    return "" if s.casefold() in ("null", "none", "nan", "--", "n/a") else s


def tic_id(value):
    m = re.fullmatch(r"(?:TIC[\s_]*)?([0-9]{1,11})", text_value(value), re.I)
    if not m or int(m[1]) == 0:
        raise ValueError(f"Neplatný TIC: {value!r}")
    return str(int(m[1]))


def gaia_id(value):
    # Keep 64-bit catalogue IDs as integer strings. Never pass them through float.
    s = text_value(value)
    return s if re.fullmatch(r"[1-9][0-9]{0,18}", s) and int(s) < 2**63 else None


def csv_input(path, required):
    with path.open(encoding="utf-8-sig", newline="") as stream:
        header = stream.readline()
        if not header:
            raise ValueError(f"Prázdný soubor: {path}")
        stream.seek(0)
        delimiter = ";" if header.count(";") > header.count(",") else ","
        reader = csv.DictReader(stream, delimiter=delimiter, strict=True)
        fields = reader.fieldnames or []
        if len(set(fields)) != len(fields) or not required.issubset(fields):
            raise ValueError(f"{path.name}: očekávám jedinečné sloupce {', '.join(sorted(required))}.")
        for row in reader:
            if None in row or any(v is None for v in row.values()):
                raise ValueError(f"{path.name}, řádek {reader.line_num}: nesprávný počet sloupců.")
            yield row


def stellar_masses(path):
    if path is None:
        return {}
    result = {}
    for row in csv_input(path, {"tic", "M_puls_Msun", "zdroj"}):
        tic = tic_id(row["tic"])
        # Allow the Czech decimal comma when the input is semicolon-separated.
        value = positive(row["M_puls_Msun"].replace(",", "."))
        err = text_value(row.get("sigma_M_puls_Msun"))
        sigma = numeric(err.replace(",", ".")) if err else None
        source = text_value(row["zdroj"])
        if tic in result or value is None or not source or (err and (sigma is None or sigma < 0)):
            raise ValueError(f"{path.name}: duplicitní nebo neplatná hmotnost/chyba/zdroj pro TIC {tic}.")
        result[tic] = value, sigma, source
    return result


def orbit_summary(path, limit, requested=None):
    observations, seen = [], set()
    skipped = invalid = 0
    fields = {"tic", "cadence", "status", "P_orb_days", "a1_sini_c_s", "e"}
    for row in csv_input(path, fields):
        if row["status"] not in SUCCESS:
            skipped += 1
            continue
        t, cadence = tic_id(row["tic"]), text_value(row["cadence"])
        if requested is not None and t not in requested:
            continue
        if (t, cadence) in seen:
            raise ValueError(f"Dva hotové řádky pro TIC {t}/{cadence}. Použij souhrn jediného běhu.")
        seen.add((t, cadence))
        p, x, e = (numeric(row[key]) for key in ("P_orb_days", "a1_sini_c_s", "e"))
        if p is None or p<=0 or x is None or x<=0 or e is None or not 0<=e<1 or not cadence:
            invalid += 1
            print(f"  Přeskakuji neplatné orbitální parametry: TIC {t}/{cadence}.", file=sys.stderr)
            continue
        observations.append((t, row))
    if not observations:
        raise ValueError("V souhrnu nejsou dokončené fity s platnými orbitálními parametry.")
    ids = sorted({t for t, _ in observations}, key=int)
    if limit:
        ids = ids[:limit]
    selected = set(ids)
    return [item for item in observations if item[0] in selected], ids, skipped, invalid


def fit_roots(root, tic):
    """Kde mohou ležet složky fitů: vedle souhrnu (orbitalni_fity_*), a v knihovně hvězd
    (prehled/orbity) ve složce orbita hvězdy – vlastní, nebo odkazem (odkaz.json) do staršího projektu."""
    roots = [root]
    if root.name == "orbity" and root.parent.name == "prehled":
        orbit = root.parent.parent / "hvezdy" / tic_name_folder(tic) / "orbita"
        pointer = orbit / "odkaz.json"
        if pointer.is_file():
            try:
                info = json.loads(pointer.read_text(encoding="utf-8"))
                for key in ("zdroj", "relativne"):
                    if info.get(key):
                        target = Path(info[key]) if key == "zdroj" else (orbit / info[key])
                        if target.is_dir():
                            roots.append(target.resolve())
                            break
            except (OSError, ValueError):
                pass
        elif orbit.is_dir():
            roots.append(orbit.resolve())
    return roots


def tic_name_folder(tic):
    m = re.fullmatch(r"(?:TIC[_ ]*)?(\d+)", str(tic).strip(), re.I)
    return f"TIC_{int(m[1])}" if m else str(tic)


def as_orbit_record(tic, row, root):
    out = {name: row[name] for name in ORBIT if name in row}
    out.update(tic="TIC_"+tic, fit_status=row["status"], fit_json_status="summary_only")
    p = float(row["P_orb_days"])
    x = float(row["a1_sini_c_s"])
    e = float(row["e"])
    orbit_warnings = []
    cycles = numeric(row.get("cycles_covered"))
    if cycles is not None and cycles < 2:
        orbit_warnings.append("time baseline <2 fitted orbits")
    if e >= .98:
        orbit_warnings.append("extreme eccentricity; check the fit bounds")
    axis = C*x/AU
    out["a1_sini_AU"] = axis
    out["mass_function_Msun"] = positive(row.get("mass_function_Msun")) or (
        4*math.pi**2*(C*x)**3/(GM_SUN*(DAY*p)**2))
    out["K1_km_s"] = positive(row.get("K1_km_s")) or (
        2*math.pi*C*x/(DAY*p*math.sqrt(1-e*e))/1000)
    dx = numeric(row.get("sigma_a1_sini_c_s"))
    if dx is not None and dx >= 0:
        out["sigma_a1_sini_AU"] = C*dx/AU

    # The absolute result_folder often still points to a previous mount.
    # Reconstruct the canonical folder from the summary location and basename.
    cadence = out["cadence"]
    folder_name = re.split(r"[/\\]", text_value(row.get("result_folder")).rstrip("/\\"))[-1]
    payload_path = None
    base = root
    if (re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._-]*", cadence)
            and re.fullmatch(r"fit_[a-zA-Z0-9_-]+", folder_name)):
        for base in fit_roots(root, out["tic"]):
            candidate = (base/out["tic"]/cadence/folder_name/"fit_result.json").resolve()
            if candidate.is_relative_to(base) and candidate.is_file():
                payload_path = candidate
                break
    if payload_path is not None:
        try:
            raw = payload_path.read_bytes()
            fit = json.loads(raw)
            marker = payload_path.with_name("hotovo.json")
            if marker.is_file() and marker.resolve().is_relative_to(base):
                stamp = json.loads(marker.read_bytes())
                if (stamp.get("key") != fit.get("key") or
                        stamp["files"]["fit_result.json"] != hashlib.sha256(raw).hexdigest()):
                    raise ValueError("fit_result.json checksum mismatch.")
            if (tic_id(fit["target"])!=tic or fit["cadence"]!=cadence
                    or any(not math.isclose(float(fit["parameters"][k]["value"]), float(row[k]), rel_tol=1e-10, abs_tol=1e-10)
                           for k in ("P_orb_days", "e", "a1_sini_c_s"))):
                raise ValueError("fit_result.json does not match the summary.")
            for source, dest in (("a1_sini", "a1_sini_AU"), ("mass_function", "mass_function_Msun"), ("K1", "K1_km_s")):
                item = fit["derived"].get(source, {})
                value, sigma = positive(item.get("value")), numeric(item.get("sigma"))
                if value is not None:
                    out[dest] = value
                    if sigma is not None and sigma>=0:
                        out["sigma_"+dest] = sigma
            out["fit_json_status"] = "verified_against_summary"
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
            out["fit_json_status"] = "not_used"
            orbit_warnings.append("fit detail not used: "+str(exc))
    out["fit_warnings"] = "; ".join(orbit_warnings)
    out["fit_notes"] = anglicky.translate(text_value(row.get("notes")))
    return out


def request_bytes(source, url, fields, timeout):
    data = urlencode(fields).encode("ascii")
    request = Request(url, data=data, headers={
        "Content-Type": "application/x-www-form-urlencoded",
        "User-Agent": "TESS-PM-stellar-catalog/1.0",
    })
    for attempt in range(2):
        try:
            with urlopen(request, timeout=timeout) as response:
                return response.read()
        except (HTTPError, URLError, TimeoutError, OSError) as exc:
            if attempt == 0 and (not isinstance(exc, HTTPError) or exc.code in (408, 429, 500, 502, 503, 504)):
                time.sleep(2.)
                continue
            raise ArchiveError(f"{source}: dotaz selhal ({exc}). Původní výstup se nepřepisuje.") from exc


def chunks(items, size=40):
    for start in range(0, len(items), size):
        yield items[start:start+size]


def mast_tic(ids, timeout):
    result = {}
    for batch in chunks(ids):
        req = dict(service=MAST_SERVICE, params=dict(columns="*",
                   filters=[dict(paramName="ID", values=batch)]), format="json", pagesize=1000, page=1)
        raw = request_bytes("MAST TIC", MAST_URL, {"request": json.dumps(req)}, timeout)
        try:
            d = json.loads(raw)
            if str(d.get("status", "COMPLETE")).upper() != "COMPLETE":
                raise ArchiveError("MAST TIC: "+text_value(d.get("msg") or d.get("status"))[:300])
            rows = d["data"]
            paging = d.get("paging") or {}
            if not isinstance(rows, list) or int(paging.get("pagesFiltered") or 0)>1:
                raise ValueError("neplatná nebo neúplná odpověď")
            for original in rows:
                row = {str(k).casefold(): v for k,v in original.items()}
                tic = tic_id(row["id"])
                if tic not in batch or tic in result:
                    raise ValueError(f"neočekávaný nebo opakovaný TIC {tic}")
                result[tic] = row
        except ArchiveError:
            raise
        except (KeyError, ValueError, TypeError, AttributeError) as exc:
            raise ArchiveError(f"MAST TIC: odpověď nelze bezpečně načíst ({exc}).") from exc
        print(f"  MAST TIC: dotázáno {len(batch)} TIC, záznamů {len(rows)}.", flush=True)
    return result


def tap(query, required, timeout):
    raw = request_bytes("Gaia DR3 / ESA", GAIA_TAP,
                        {"REQUEST":"doQuery", "LANG":"ADQL", "FORMAT":"csv",
                         "MAXREC":"10000", "QUERY":query}, timeout)
    try:
        reader = csv.DictReader(io.StringIO(raw.decode("utf-8-sig"), newline=""), strict=True)
        fields = {name.strip().casefold() for name in reader.fieldnames or ()}
        if not required.issubset(fields):
            raise ValueError("chybí očekávané sloupce TAP")
        rows = []
        for r in reader:
            if None in r or any(v is None for v in r.values()):
                raise ValueError("neplatná délka řádku TAP")
            rows.append({k.strip().casefold():v for k,v in r.items()})
        if len(rows)>=10000:
            raise ValueError("dosažen limit TAP; odpověď může být neúplná")
        return rows
    except (UnicodeError, ValueError, csv.Error) as exc:
        raise ArchiveError(f"Gaia DR3 / ESA: odpověď nelze bezpečně načíst ({exc}).") from exc


def gaia_sources(mast, timeout):
    status = {}
    mapping = defaultdict(list)
    by_dr2 = {}
    for tic,row in mast.items():
        dr2 = gaia_id(row.get("gaia"))
        disposition = text_value(row.get("disposition")).upper()
        if disposition or (text_value(row.get("objtype")) and text_value(row.get("objtype")).upper()!="STAR"):
            status[tic] = {"gaia_match_status":"nejprve_over_TIC"}
        elif dr2:
            by_dr2[tic] = dr2
        else:
            status[tic] = {"gaia_match_status":"chybi_Gaia_DR2_ID"}
    for batch in chunks(sorted(set(by_dr2.values()), key=int)):
        names = ("dr2_source_id", "dr3_source_id", "angular_distance", "magnitude_difference")
        # Only validated integer IDs reach ADQL.
        query = f"SELECT {', '.join(names)} FROM gaiadr3.dr2_neighbourhood WHERE dr2_source_id IN ({','.join(batch)})"
        for r in tap(query, set(names), timeout):
            dr2 = gaia_id(r.get("dr2_source_id"))
            if dr2 not in batch or not gaia_id(r.get("dr3_source_id")):
                raise ArchiveError("Gaia DR3 / ESA: neočekávaný identifikátor v křížové tabulce.")
            mapping[dr2].append(r)
    candidate_map = {}
    counts = Counter()
    for tic, dr2 in by_dr2.items():
        matches = mapping[dr2]
        if len(matches)!=1:
            status[tic] = {"gaia_match_status":"ambiguous_DR2_DR3_match" if matches else "DR3_match_not_found"}
            continue
        row = matches[0]
        dr3 = gaia_id(row["dr3_source_id"])
        counts[dr3] += 1
        dist, delta = numeric(row["angular_distance"]), numeric(row["magnitude_difference"])
        status[tic] = {"gaia_match_separation_mas": dist, "gaia_match_delta_G_mag": delta}
        # Operational conservative cut, not a guarantee of correct identification.
        if dist is None or not 0<=dist<=1000 or delta is None or abs(delta)>1:
            status[tic]["gaia_match_status"] = "needs_manual_check"
            continue
        candidate_map[tic] = dr3
    wanted = sorted({dr3 for dr3 in candidate_map.values() if counts[dr3]==1}, key=int)
    # Also reject DR3 sources with more than one DR2 neighbour in the
    # full crossmatch, not just in this candidate sample.
    reverse = defaultdict(list)
    for batch in chunks(wanted):
        query = ("SELECT dr2_source_id, dr3_source_id FROM gaiadr3.dr2_neighbourhood "
                 f"WHERE dr3_source_id IN ({','.join(batch)})")
        for r in tap(query, {"dr2_source_id","dr3_source_id"}, timeout):
            dr2, dr3 = gaia_id(r["dr2_source_id"]), gaia_id(r["dr3_source_id"])
            if not dr2 or dr3 not in batch:
                raise ArchiveError("Gaia DR3 / ESA: neočekávaný identifikátor v opačné shodě.")
            reverse[dr3].append(dr2)
    sources = {}
    use = {dr3 for tic,dr3 in candidate_map.items()
           if counts[dr3]==1 and reverse[dr3]==[by_dr2[tic]]}
    columns = ["g.source_id", "ap.flags_flame", *("g."+key for key in GAIA_VALUES)]
    columns += [f"{table}.{key}{suffix}" for key,(table,_,_) in GAIA_INTERVALS.items()
                for suffix in ("","_lower","_upper")]
    required = {name.split(".")[1] for name in columns}
    for batch in chunks(sorted(use,key=int)):
        query = (f"SELECT {', '.join(columns)} FROM gaiadr3.gaia_source AS g "
                 "LEFT OUTER JOIN gaiadr3.astrophysical_parameters AS ap ON g.source_id=ap.source_id "
                 f"WHERE g.source_id IN ({','.join(batch)})")
        for row in tap(query, required, timeout):
            dr3 = gaia_id(row["source_id"])
            if dr3 not in batch or dr3 in sources:
                raise ArchiveError("Gaia DR3 / ESA: neočekávaný nebo opakovaný zdroj.")
            sources[dr3] = row
    for tic, dr3 in candidate_map.items():
        entry = status[tic]
        if dr3 not in use:
            entry["gaia_match_status"] = "ambiguous_reverse_match"
        elif dr3 not in sources:
            entry["gaia_match_status"] = "DR3_source_not_found"
        else:
            row = sources[dr3]
            entry.update(gaia_dr3_source_id="Gaia DR3 "+dr3, gaia_match_status="unique_DR2_DR3_match")
            entry["gaia_flags_flame"] = text_value(row["flags_flame"])
            entry.update({v:numeric(row[k]) for k,v in GAIA_VALUES.items()})
            for key,(_,label,unit) in GAIA_INTERVALS.items():
                for inp,out in (("", ""), ("_lower","_lo"), ("_upper","_hi")):
                    entry[label+out+"_"+unit] = numeric(row[key+inp])
    print(f"  Gaia DR3: {len(sources)} zdrojů prošlo křížovou identifikací.", flush=True)
    return status


def mass_minimum(f, m1, sigma_f=None, sigma_m1=None):
    """Solve m2^3/(m1+m2)^2=f for sin(i)=1; masses in solar units."""
    def predicted(m2):
        q = m2/(m1+m2)
        return m2*q*q
    lo, hi = 0., max(m1, f, 1.)
    while predicted(hi)<f:
        hi *= 2.
    for _ in range(160):
        m = (lo+hi)/2
        if predicted(m)<f:
            lo = m
        else:
            hi = m
        if hi-lo <= 1e-13*hi:
            break
    m2 = (lo+hi)/2
    sigma = None
    if sigma_f is not None and sigma_m1 is not None:
        derivative = f*(3./m2-2./(m1+m2))
        sigma = math.hypot(sigma_f, 2.*f*sigma_m1/(m1+m2))/derivative
    return m2, sigma


def enrich(tic, row, cat, gaia, masses, args, retrieved):
    out = row.copy()
    out["archive_retrieved_utc"] = retrieved
    out["tic_catalog_status"] = "found" if cat is not None else "TIC_not_found_in_MAST"
    cat = cat or {}
    out.update({v:numeric(cat.get(k.casefold())) for k,v in TIC_NUMBERS.items()})
    out.update({v:text_value(cat.get(k.casefold())) for k,v in TIC_TEXT.items()})
    for field in ("tic_Teff_K", "tic_distance_pc", "tic_L_Lsun", "tic_R_Rsun", "tic_mass_Msun"):
        out[field] = positive(out[field])
    for field, value in list(out.items()):
        if field.startswith("tic_sigma_") and value is not None and value < 0:
            out[field] = None
    dr2 = gaia_id(cat.get("gaia"))
    out["gaia_dr2_source_id"] = "Gaia DR2 "+dr2 if dr2 else ""
    if args.gaia:
        out.update(gaia or {"gaia_match_status":"no_TIC_record"})
    warnings = []
    if out["tic_disposition"]:
        warnings.append("TIC disposition "+out["tic_disposition"]+"; verify the identity and the origin of the photometry")
    mass = masses.get(tic)
    if mass is not None:
        out["M_puls_assumption"] = "given_mass_of_pulsating_component"
    elif (args.hmotnost_z_tic and not out["tic_disposition"]
          and out["tic_object_type"].upper()=="STAR" and positive(out["tic_mass_Msun"]) is not None):
        sigma = numeric(out["tic_sigma_mass_Msun"])
        mass = (out["tic_mass_Msun"], sigma if sigma is not None and sigma>=0 else None, "MAST TIC mass")
        out["M_puls_assumption"] = "estimate_if_M_puls_equals_M_TIC"
        warnings.append("the TIC mass is a catalogue estimate; the pulsating component has not been identified by this step")
    if mass is not None:
        m1, sigma_m1, label = mass
        out.update(M_puls_used_Msun=m1, sigma_M_puls_used_Msun=sigma_m1, M_puls_source=label)
        m2, sigma = mass_minimum(out["mass_function_Msun"], m1, out.get("sigma_mass_function_Msun"), sigma_m1)
        out.update(M2_min_given_M_puls_Msun=m2, sigma_M2_min_conditional_Msun=sigma)
    out["catalog_notes"] = "; ".join(warnings)
    return out


def csv_safe(v):
    # Protect text cells from formula interpretation in spreadsheet programs.
    if isinstance(v, str) and v.lstrip().startswith(("=", "+", "-", "@")) and numeric(v) is None:
        return "'"+v
    return v


def write_table(path, rows, use_gaia):
    fields = [*ORBIT, *TIC_NUMBERS.values(), *MASS, "tic_catalog_status", *TIC_TEXT.values(),
              "gaia_dr2_source_id"]
    if use_gaia:
        fields.extend((*GAIA_MATCH, *GAIA_VALUES.values()))
        fields.extend(label+s+"_"+unit for _,label,unit in GAIA_INTERVALS.values() for s in ("", "_lo", "_hi"))
    fields.extend(("fit_warnings", "fit_notes", "catalog_notes", "archive_retrieved_utc"))
    tmp = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8-sig", newline="",
                                         dir=path.parent, prefix=".vlastnosti_", delete=False) as stream:
            tmp = Path(stream.name)
            writer = csv.DictWriter(stream, fields, extrasaction="ignore")
            writer.writeheader()
            for row in rows:
                writer.writerow({k:csv_safe(v) for k,v in row.items()})
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp, path)
    finally:
        if tmp is not None:
            tmp.unlink(missing_ok=True)


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0],
        epilog="M2,min platí pro i=90° a použitou hmotnost pulsující složky. "
               "Katalogové hodnoty mohou patřit nerozlišenému objektu. Detaily viz začátek skriptu.")
    inp = p.add_mutually_exclusive_group(required=True)
    inp.add_argument("--root", type=Path, help="Složka orbitálních fitů se souhrn_orbit.csv.")
    inp.add_argument("--souhrn", type=Path, help="Přímo souhrn_orbit.csv; funguje i bez složek fitů.")
    p.add_argument("--out", type=Path, help="Výstupní CSV; výchozí vlastnosti_kandidatu.csv vedle souhrnu.")
    p.add_argument("--gaia", action="store_true", help="Přidat parametry Gaia DR3 po ověření křížové identifikace.")
    p.add_argument("--hmotnosti", type=Path, help="CSV tic,M_puls_Msun,sigma_M_puls_Msun,zdroj; použije se před TIC.")
    p.add_argument("--hmotnost-z-tic", action="store_true",
                   help="Spočítat podmíněnou M2,min s předpokladem M_puls=M_TIC, pokud chybí ruční hmotnost.")
    p.add_argument("--limit", type=int, help="Jen prvních N různých TIC pro zkoušku. S --out, aby nepřepsal celý přehled.")
    p.add_argument("--tic-list", type=Path, help="Omezit katalogy na zadaný seznam číselných TIC.")
    p.add_argument("--timeout", type=float, default=35.)
    args = p.parse_args(argv)
    if args.limit is not None and (args.limit<1 or not args.out):
        p.error("--limit musí být kladný a vyžaduje samostatný --out.")
    if not math.isfinite(args.timeout) or args.timeout<1:
        p.error("--timeout musí být alespoň 1 sekunda.")
    summary = ((args.root/"souhrn_orbit.csv") if args.root else args.souhrn).expanduser().resolve()
    root = summary.parent
    out = args.out.expanduser().resolve() if args.out else root/"vlastnosti_kandidatu.csv"
    masses_path = args.hmotnosti.expanduser().resolve() if args.hmotnosti else None
    if out.suffix.lower()!=".csv" or out in (summary, masses_path) or out.name in ("souhrn_orbit.csv", "chyby.csv", "kandidati_pro_fit.csv", "pm.csv", "fm.csv", "track.csv"):
        p.error("--out musí být samostatný nový název pro výslednou tabulku .csv.")
    if not out.parent.is_dir():
        p.error("Výstupní složka neexistuje: "+str(out.parent))
    masses = stellar_masses(masses_path)
    summary_hash = hashlib.sha256(summary.read_bytes()).digest()
    requested = set(args.tic_list.read_text(encoding="utf-8-sig").split()) if args.tic_list else None
    if requested == set():
        p.error("Seznam TIC je prázdný.")
    observations, ids, skipped, invalid = orbit_summary(summary, args.limit, requested)
    fits = [(tic, as_orbit_record(tic, row, root)) for tic,row in observations]
    print(f"{len(fits)} dokončených fitů; {len(ids)} různých TIC; přeskočeno {skipped} nedokončených a {invalid} neplatných řádků.", flush=True)
    mast = mast_tic(ids, args.timeout)
    gaia = gaia_sources(mast, args.timeout) if args.gaia else {}
    retrieved = datetime.now(timezone.utc).isoformat(timespec="seconds")
    rows = [enrich(tic, row, mast.get(tic), gaia.get(tic), masses, args, retrieved) for tic,row in fits]
    if hashlib.sha256(summary.read_bytes()).digest() != summary_hash:
        raise ValueError("Souhrn orbit se během čtení či hledání změnil. Zopakuj po dokončení orbitálního běhu.")
    write_table(out, rows, args.gaia)
    count = sum(r.get("M2_min_given_M_puls_Msun") is not None for r in rows)
    print(f"Hotovo: {len(rows)} fitů, MAST našel {len(mast)}/{len(ids)} TIC, M2,min u {count} fitů.\n{out}", flush=True)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit("Přerušeno; hotové orbitální fity zůstaly beze změny.")
    except (OSError, ValueError, csv.Error, OverflowError) as exc:
        sys.exit("Chyba: "+str(exc))
