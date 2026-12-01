"""Variability characterisation on a synthetic star without an orbit.

F1 beats with an unresolved close companion (0.012 d^-1 away, beat period ~83 d),
F2 has a periodic amplitude modulation (+-30 %, 120 d), F3 is stable.
Runs the real pipeline (Kepler LC download/segmentation -> PM analysis ->
charakterizace_pm) on a surrogate archive and checks that each mode gets the
right label and that nothing is mistaken for a binary.
"""
import csv, json, os, subprocess, sys, tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
BASE = HERE.parent
sys.path.insert(0, str(HERE))
import check_kepler as ck

STAR = r'''
import numpy as np
TIC, KIC = {tic}, {kic}
NOISE = 4e-4
KEPLER_QUARTERS = [(q, -2280.0 + 91.0 * (q - 1)) for q in range(1, 9)]
TESS_SECTORS = []
def flux(t, kind):
    rng = np.random.default_rng(int(abs(t[0]) * 10))
    f1 = 2.0e-3 * np.sin(2*np.pi*14.3172*t + .3) + 0.8e-3 * np.sin(2*np.pi*(14.3172 + 0.012)*t + 1.1)
    f2 = 1.4e-3 * (1 + 0.3*np.sin(2*np.pi*t/120.0)) * np.sin(2*np.pi*18.7541*t + 1.9)
    f3 = 1.6e-3 * np.sin(2*np.pi*23.1050*t + 0.7)
    return 1.0 + f1 + f2 + f3 + rng.normal(0, NOISE, len(t))
'''


def run(cmd, env, timeout):
    r = subprocess.run(cmd, env=env, capture_output=True, text=True, encoding="utf-8", timeout=timeout)
    assert r.returncode in (0, 1), (cmd[3], r.stdout[-3000:], r.stderr[-2000:])
    return r


def main():
    with tempfile.TemporaryDirectory(prefix="taufit_var_") as name:
        work = Path(name).resolve(); fake = work / "fake"
        (fake / "astroquery").mkdir(parents=True)
        (fake / "lightkurve.py").write_text(ck.SURROGATE_LK, encoding="utf-8")
        (fake / "astroquery" / "__init__.py").write_text("", encoding="utf-8")
        (fake / "astroquery" / "mast.py").write_text(ck.SURROGATE_ASTROQUERY, encoding="utf-8")
        (fake / "synthetic_star.py").write_text(STAR.format(tic=ck.TIC, kic=ck.KIC), encoding="utf-8")
        env = {**os.environ, "PYTHONPATH": str(fake) + os.pathsep + os.environ.get("PYTHONPATH", ""), "PYTHONUTF8": "1"}
        runner = [sys.executable, "-X", "utf8", str(BASE / "engines" / "run_engine.py")]
        targets = work / "cile.txt"; targets.write_text(f"{ck.TIC}\n", encoding="utf-8")
        data, analysis = work / "data", work / "analyza"
        run(runner + ["preparation_cli.py", "--list", str(targets), "--out", str(data), "--format", "compact",
                      "--cadence", "2min", "--mission", "kepler", "--kepler-cadence", "lc"], env, 300)
        run(runner + ["tess_lombscargle_kompaktni.py", "--root", str(data), "--out", str(analysis), "--mode", "pm",
                      "--nfreq", "3", "--plot-level", "summary", "--workers", "2", "--no-spectrum-cache",
                      "--no-results-in-tic"], env, 1500)
        out = run(runner + ["charakterizace_pm.py", "--root", str(analysis)], env, 600)
        rows = {r["mode"]: r for r in csv.DictReader((analysis / "promennost" / "charakteristiky_modu.csv").open(encoding="utf-8"))}
        freq = {m: float(r["frequency_d_inv"]) for m, r in rows.items()}
        by_f = {round(f, 1): rows[m] for m, f in freq.items()}
        beating, modulated, stable = by_f[14.3], by_f[18.8], by_f[23.1]
        for label, r in (("beating", beating), ("modulated", modulated), ("stable", stable)):
            print(f"{label:9s} {r['mode']} f={float(r['frequency_d_inv']):.4f} | amp idx {r['amp_modulation_index']} "
                  f"P_amp {r['amp_period_d']} | rho {r['coupling_rho']} | side {r['side_peak_offset_d_inv']} "
                  f"snr {r['side_peak_snr']} sym {r['side_peak_symmetry']} | {r['labels']}")
        assert "zázněj" in beating["labels"], beating
        assert abs(abs(float(beating["side_peak_offset_d_inv"])) - 0.012) < 0.002, beating
        assert "periodická modulace amplitudy" in modulated["labels"] and abs(float(modulated["amp_period_d"]) - 120) < 15, modulated
        assert stable["labels"] == "stabilní", stable
        group = next(csv.DictReader((analysis / "promennost" / "charakteristiky_skupin.csv").open(encoding="utf-8")))
        assert group["common_delay"] == "0", group          # nothing here is a binary
        assert (analysis / f"TIC_{ck.TIC}" / "1765s" / "graphs" / "promennost.png").is_file()
    print("Proměnnost: zázněj, periodická modulace amplitudy a stabilní mód rozpoznány; nic nezaměněno za dvojhvězdu.")


if __name__ == "__main__":
    main()
