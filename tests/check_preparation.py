"""Offline check of the download adapter using a synthetic Lightkurve response."""
import csv
import json
from pathlib import Path
import subprocess
import sys
import tempfile

BASE = Path(__file__).resolve().parents[1]
SURROGATE = '''
from types import SimpleNamespace
import numpy as np
from astropy import units as u

utils = SimpleNamespace(TessQualityFlags=SimpleNamespace(
    create_quality_mask=lambda quality, mask: np.asarray(quality) == 0))
__version__ = "synthetic-interface"

def search_lightcurve(name, mission, author):
    assert mission == "TESS" and "SPOC" in author
    tic = int(name.split()[-1])
    assert tic in (260353074, 279613634), tic
    return Search(tic)

class Search:
    def __init__(self, tic):
        self.tic = tic
        self.exptime = np.array([120]) * u.s
        self.author = np.array(["SPOC"])
        self.table = [dict(target_name=str(tic), sequence_number=17, dataURI="mast:test:"+str(tic),
                           productFilename="synteticky.fits", t_min=58000., t_max=58024.)]
    def __len__(self): return 1
    def __getitem__(self, index):
        assert index == 0
        return self
    def download(self, quality_bitmask, flux_column, **opts):
        assert quality_bitmask == "none" and flux_column == "pdcsap_flux"
        return Curve(self.tic)

class Curve:
    def __init__(self, tic):
        t = 1500 + np.arange(24*720)/720
        self.meta = {"TICID":tic, "SECTOR":17, "TIMEDEL":120/86400}
        self.time = SimpleNamespace(tdb=SimpleNamespace(jd1=2457000+np.floor(t), jd2=t%1))
        self.columns = {"pdcsap_flux":(1000+5*np.sin(t*90)) * (u.electron/u.s),
                        "pdcsap_flux_err":np.ones(len(t)) * (u.electron/u.s),
                        "quality":np.zeros(len(t), dtype=int)}
    def __getitem__(self, key): return self.columns[key]
    def __len__(self): return len(self.columns["quality"])
'''


def run():
    import os
    with tempfile.TemporaryDirectory(prefix="studio_tess_priprava_") as name:
        work = Path(name)
        (work/"lightkurve.py").write_text(SURROGATE, encoding="utf-8")
        env = os.environ.copy()
        env["PYTHONPATH"] = str(work)+os.pathsep+env.get("PYTHONPATH","")
        env["PYTHONUTF8"] = "1"
        targets = work/"vzorek.txt"
        targets.write_text("260353074\n279613634\n")
        for fmt in ("compact","legacy"):
            out = work/(fmt+" výstup")
            args = [sys.executable, str(BASE/"engines/preparation_cli.py"),
                    "--list", str(targets),"--out", str(out),"--format",fmt,"--cadence","2min"]
            inventory = subprocess.run(args + ["--inventory"], env=env, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60)
            assert inventory.returncode == 0, (inventory.stdout,inventory.stderr)
            assert not list(out.glob("TIC_*/*/stitched.txt"))
            analysis = subprocess.run(args, env=env, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=90)
            assert analysis.returncode == 0, (analysis.stdout,analysis.stderr)
            with (out/"prehled.csv").open(encoding="utf-8-sig") as f:
                rows=list(csv.DictReader(f))
            assert {r["tic"] for r in rows} == {"260353074","279613634"}, rows
            for folder in out.glob("TIC_*/*/segmenty.csv"):
                metadata = json.loads((folder.parent/"metadata.json").read_text())
                assert metadata["n_segments"] >= 2, metadata
                assert (folder.parent/"s_chybami").exists() == (fmt=="legacy")
            assert len(list(out.glob("TIC_*/*/segmenty.csv"))) == 2, analysis.stdout
    print("Ověřeno: inventář a příprava obou formátů se simulovanou odpovědí Lightkurve.")


if __name__ == "__main__":
    run()
