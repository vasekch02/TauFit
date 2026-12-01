"""Offline end-to-end check of Kepler support.

A synthetic delta Scuti star in a known binary orbit is served through surrogate
Lightkurve and astroquery modules (TESS 2-min sectors + Kepler long cadence
quarters). The test then runs the real pipeline: download/segmentation ->
Lomb-Scargle PM analysis -> orbital fit, and checks that the orbit is recovered.
"""
import csv
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

BASE = Path(__file__).resolve().parents[1]
TIC, KIC = 123456789, 7654321
# True orbit (BTJD days, seconds)
P_ORB, A1SINI_C, ECC, OMEGA, T0 = 260.0, 160.0, 0.35, 1.2, -1900.0

SURROGATE_LK = r'''
from types import SimpleNamespace
import numpy as np
from astropy import units as u
import synthetic_star as star

flags = SimpleNamespace(create_quality_mask=lambda quality, mask: np.asarray(quality) == 0)
utils = SimpleNamespace(TessQualityFlags=flags, KeplerQualityFlags=flags)
__version__ = "synthetic-interface"

def search_lightcurve(name, mission, author):
    number = int(name.split()[-1])
    if mission == "TESS":
        assert number == star.TIC and "SPOC" in author
        products = [dict(target_name=str(star.TIC), sequence_number=s, dataURI="mast:tess:%d" % s,
                         productFilename="tess%d.fits" % s, t_min=t0 + 57000, t_max=t0 + 57000 + 26,
                         exptime=120, author="SPOC", kind="tess", sector=s, start=t0)
                    for s, t0 in star.TESS_SECTORS]
    else:
        assert mission == "Kepler" and number == star.KIC and author == "Kepler"
        products = [dict(target_name="kplr%09d" % star.KIC, sequence_number=q, dataURI="mast:kepler:q%d" % q,
                         productFilename="kplr_q%d_llc.fits" % q, t_min=t0 + 57000, t_max=t0 + 57000 + 89,
                         exptime=1800, author="Kepler", kind="kepler", quarter=q, start=t0)
                    for q, t0 in star.KEPLER_QUARTERS]
    return Search(products)

class Search:
    def __init__(self, products):
        self.products = products
        self.table = products
        self.exptime = np.array([p["exptime"] for p in products]) * u.s
        self.author = np.array([p["author"] for p in products])
    def __len__(self): return len(self.products)
    def __getitem__(self, index): return Product(self.products[index])

class Product:
    def __init__(self, product): self.product = product
    def download(self, quality_bitmask, flux_column, **opts):
        assert quality_bitmask == "none" and flux_column == "pdcsap_flux"
        assert opts.get("download_dir"), "download_dir must point into the data folder"
        return Curve(self.product)

class Curve:
    def __init__(self, p):
        if p["kind"] == "tess":
            cadence, span = 120.0, 26.0
            self.meta = {"TICID": star.TIC, "SECTOR": p["sector"], "TIMEDEL": cadence / 86400}
        else:
            cadence, span = 1765.4636, 89.0
            self.meta = {"KEPLERID": star.KIC, "QUARTER": p["quarter"], "TIMEDEL": cadence / 86400}
        t = p["start"] + np.arange(int(span * 86400 / cadence)) * cadence / 86400
        if p["kind"] == "kepler":
            # Spacecraft samples uniformly; barycentric times are modulated by Kepler's 372.5-d orbit.
            t = t + 200.0 / 86400 * np.sin(2 * np.pi * t / 372.5)
        flux = star.flux(t, p["kind"])
        self.time = SimpleNamespace(tdb=SimpleNamespace(jd1=2457000 + np.floor(t), jd2=t - np.floor(t)))
        self.columns = {"pdcsap_flux": flux * 1e4 * (u.electron / u.s),
                        "pdcsap_flux_err": np.full(len(t), star.NOISE * 1e4) * (u.electron / u.s),
                        "quality": np.zeros(len(t), dtype=int)}
    def __getitem__(self, key): return self.columns[key]
    def __len__(self): return len(self.columns["quality"])
'''

SURROGATE_ASTROQUERY = r'''
import synthetic_star as star

class Catalogs:
    @staticmethod
    def query_criteria(catalog, **criteria):
        assert catalog == "Tic"
        if "ID" in criteria:
            return [dict(ID=str(criteria["ID"]), KIC=str(star.KIC) if int(criteria["ID"]) == star.TIC else None)]
        raise AssertionError(criteria)
'''

STAR = r'''
import numpy as np
import sys
sys.path.insert(0, {engines!r})
from fittovani_orbit_kompaktni import ltte_model

TIC, KIC = {tic}, {kic}
ORBIT = ({p}, {x}, {e}, {w}, {t0}, 0.0)
NOISE = 4e-4
# Kepler quarters 1-8 (~2009-2011) and two TESS sectors (~2019); BTJD = BJD - 2457000.
KEPLER_QUARTERS = [(q, -2280.0 + 91.0 * (q - 1)) for q in range(1, 9)]
TESS_SECTORS = [(14, 1683.0), (15, 1711.0)]
# f [1/d], amplitude, phase. 29.6034 is above the Kepler LC Nyquist frequency (24.47 d^-1).
MODES = [(14.3172, 2.0e-3, 0.3), (29.6034, 1.6e-3, 1.0), (18.7541, 1.2e-3, 1.9)]

def flux(t, kind):
    tau = ltte_model(t, *ORBIT) / 86400.0   # light-travel delay in days
    rng = np.random.default_rng(int(abs(t[0]) * 10))
    signal = sum(a * np.sin(2 * np.pi * f * (t - tau) + phi) for f, a, phi in MODES)
    return 1.0 + signal + rng.normal(0, NOISE, len(t))
'''


def run(cmd, env, timeout):
    result = subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=timeout, encoding="utf-8")
    assert result.returncode in (0, 1), (cmd, result.stdout[-4000:], result.stderr[-4000:])
    return result


class _kept:
    def __init__(self, path): self.path = path
    def __enter__(self):
        Path(self.path).mkdir(parents=True, exist_ok=True); return self.path
    def __exit__(self, *_): return False


def main():
    keep = os.environ.get("TESS_TEST_KEEP")
    with (tempfile.TemporaryDirectory(prefix="studio_kepler_") if not keep else _kept(keep)) as name:
        work = Path(name).resolve()
        fake = work / "fake"
        (fake / "astroquery").mkdir(parents=True)
        (fake / "lightkurve.py").write_text(SURROGATE_LK, encoding="utf-8")
        (fake / "astroquery" / "__init__.py").write_text("", encoding="utf-8")
        (fake / "astroquery" / "mast.py").write_text(SURROGATE_ASTROQUERY, encoding="utf-8")
        (fake / "synthetic_star.py").write_text(STAR.format(
            engines=str(BASE / "engines"), tic=TIC, kic=KIC, p=P_ORB, x=A1SINI_C, e=ECC, w=OMEGA, t0=T0), encoding="utf-8")
        env = os.environ.copy()
        env["PYTHONPATH"] = str(fake) + os.pathsep + env.get("PYTHONPATH", "")
        env["PYTHONUTF8"] = "1"
        data = work / "externí disk" / "data"
        targets = work / "cile.txt"
        targets.write_text(f"{TIC}\n", encoding="utf-8")
        runner = [sys.executable, str(BASE / "engines" / "run_engine.py")]

        # 1) Download + segmentation, TESS and Kepler together.
        prep = run(runner + ["preparation_cli.py", "--list", str(targets), "--out", str(data), "--format", "compact",
                             "--cadence", "2min", "--mission", "both", "--kepler-cadence", "lc", "--keep-fits"], env, 300)
        star = data / f"TIC_{TIC}"
        assert (star / "1765s" / "stitched.txt").is_file(), prep.stdout[-3000:]
        assert (star / "2min" / "stitched.txt").is_file(), prep.stdout[-3000:]
        meta = json.loads((star / "1765s" / "metadata.json").read_text(encoding="utf-8"))
        assert meta["mission"] == "Kepler" and meta["kic"] == KIC and meta["n_segments"] >= 40, meta.get("n_segments")
        assert (data / ".fits_cache").is_dir(), "kept FITS cache should live in the data folder"
        with (data / "prehled.csv").open(encoding="utf-8-sig") as f:
            row = next(csv.DictReader(f))
        assert row["status"] == "ok" and row["kic"] == str(KIC) and "1765s" in row["chosen"] and "2min" in row["chosen"], row
        # Re-run reuses stored selection without touching the archive again.
        again = run(runner + ["preparation_cli.py", "--list", str(targets), "--out", str(data), "--format", "compact",
                              "--cadence", "2min", "--mission", "both"], env, 300)
        assert "používám uložený výběr" in again.stdout, again.stdout[-2000:]

        # 1b) Segment length per satellite/cadence and by number of points: re-cut only, no download.
        base_args = runner + ["preparation_cli.py", "--list", str(targets), "--out", str(data), "--format", "compact",
                              "--cadence", "2min", "--mission", "both"]
        def segments(label):
            return json.loads((star / label / "metadata.json").read_text(encoding="utf-8"))["n_segments"]
        n_lc, n_tess = segments("1765s"), segments("2min")
        short = run(base_args + ["--segment-lc", "5", "4", "7"], env, 300)
        assert "stahuji" not in short.stdout, short.stdout[-2000:]
        assert segments("1765s") >= 1.8 * n_lc and segments("2min") == n_tess, (segments("1765s"), n_lc)
        points = run(base_args + ["--segment-points", "245", "200", "350"], env, 300)  # ~5 d of Kepler LC
        assert "stahuji" not in points.stdout
        assert segments("1765s") >= 1.8 * n_lc and segments("2min") > 10 * n_tess, (segments("1765s"), segments("2min"))
        meta = json.loads((star / "2min" / "metadata.json").read_text(encoding="utf-8"))
        assert abs(meta["segmentation_settings"]["target_days"] - 245 * 120 / 86400) < 1e-9
        restored = run(base_args, env, 300)                     # back to the default 10-day segments
        assert segments("1765s") == n_lc and segments("2min") == n_tess

        # 2) Pulsation analysis (PM) on both cadence groups.
        analysis = work / "externí disk" / "analyza"
        ls = run(runner + ["tess_lombscargle_kompaktni.py", "--root", str(data), "--out", str(analysis),
                           "--mode", "pm", "--nfreq", "3", "--plot-level", "summary", "--workers", "2",
                           "--no-spectrum-cache", "--no-results-in-tic", "--nyquist", "resolve"], env, 1500)
        found = [f.relative_to(analysis).as_posix() for f in analysis.rglob("pm.csv")]
        assert any("1765s" in f for f in found) and any("2min" in f for f in found), (found, ls.stdout[-3000:])
        report = json.loads((analysis / f"TIC_{TIC}" / "1765s" / "nyquist.json").read_text(encoding="utf-8"))
        resolved = {round(m["best_d_inv"], 2): m["status"] for m in report["modes"]}
        print("Nyquist (Kepler LC):", resolved)
        assert report["applied"] and resolved.get(29.6) == "super_nyquist", report["modes"]
        reference = json.loads((analysis / f"TIC_{TIC}" / "1765s" / "reference.json").read_text(encoding="utf-8"))
        assert any(abs(f - 29.6034) < 1e-3 for f in reference["frequencies"]), reference["frequencies"]

        # 3) Orbital fit from Kepler LC alone.
        orbits = work / "externí disk" / "orbity"
        fit = run(runner + ["fittovani_orbit_kompaktni.py", "--root", str(analysis), "--out", str(orbits),
                            "--tic", str(TIC), "--cadences", "1765", "--quiet"], env, 900)
        results = sorted(orbits.rglob("fit_result.json"))
        assert results, fit.stdout[-4000:] + fit.stderr[-2000:]
        payload = json.loads(results[-1].read_text(encoding="utf-8"))
        par = payload["parameters"]
        got = {k: (par[k]["value"], par[k]["sigma"]) for k in ("P_orb_days", "a1_sini_c_s", "e")}
        print("Kepler LC fit:", {k: f"{v:.4g} ± {s:.2g}" for k, (v, s) in got.items()})
        assert abs(got["P_orb_days"][0] - P_ORB) < 0.03 * P_ORB, got
        assert abs(got["a1_sini_c_s"][0] - A1SINI_C) < 0.08 * A1SINI_C, got
        assert abs(got["e"][0] - ECC) < 0.08, got
    print("Ověřeno: Kepler LC + TESS stažení, segmentace, PM analýza a orbitální fit na syntetické dvojhvězdě.")


if __name__ == "__main__":
    main()
