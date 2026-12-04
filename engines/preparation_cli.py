"""Spouští původní výpočetní kód notebooku s nastavením z formuláře."""
import argparse
from pathlib import Path
import sys


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--list", required=True, type=Path)
    p.add_argument("--out", required=True, type=Path)
    p.add_argument("--format", choices=("compact", "legacy"), default="compact")
    p.add_argument("--cadence", choices=("all", "both", "auto", "2min", "200s", "10min"), default="all")
    p.add_argument("--limit", type=int)
    p.add_argument("--inventory", action="store_true")
    p.add_argument("--refresh-archive", action="store_true")
    p.add_argument("--keep-fits", action="store_true")
    p.add_argument("--segment-days", type=float, default=10)
    p.add_argument("--min-days", type=float, default=8)
    p.add_argument("--max-days", type=float, default=14)
    p.add_argument("--coverage", type=float, default=0.90)
    p.add_argument("--gap-days", type=float, default=0.50)
    p.add_argument("--segment-lc", nargs=3, type=float, metavar=("CIL", "MIN", "MAX"),
                   help="Délka segmentů ve dnech pro Kepler long cadence (jinak jako TESS)")
    p.add_argument("--segment-sc", nargs=3, type=float, metavar=("CIL", "MIN", "MAX"),
                   help="Délka segmentů ve dnech pro Kepler short cadence (jinak jako TESS)")
    p.add_argument("--segment-points", nargs=3, type=int, metavar=("CIL", "MIN", "MAX"),
                   help="Délka segmentů podle počtu bodů; pro každou kadenci se převede na dny")
    p.add_argument("--star-subdir", default="", help="Podsložka hvězdy pro data (knihovna hvězd: data)")
    p.add_argument("--summary-dir", type=Path, help="Kam uložit prehled.csv a nastaveni.json (jinak --out)")
    p.add_argument("--mission", choices=("tess", "kepler", "both"), default="tess",
                   help="Zdroj dat; Kepler a TESS téže hvězdy se ukládají do stejné složky TIC_…")
    p.add_argument("--kepler-cadence", choices=("lc", "sc", "both"), default="lc",
                   help="Kepler long cadence (29,4 min), short cadence (58,8 s) nebo obojí")
    a = p.parse_args()
    from portable import exclusive_lock
    try:
        if a.format == "compact":
            import pipeline_kompaktni as pipeline
            pipeline.PONECHAT_FITS_CACHE = a.keep_fits
            pipeline.MISSION, pipeline.KEPLER_CADENCE = a.mission, a.kepler_cadence
            pipeline.STAR_SUBDIR = a.star_subdir
            pipeline.SUMMARY_DIR = str(a.summary_dir) if a.summary_dir else None
            pipeline.SEGMENT_DAYS_BY_GROUP = {"1765s": a.segment_lc and tuple(a.segment_lc),
                                              "59s": a.segment_sc and tuple(a.segment_sc)}
            pipeline.SEGMENT_POINTS = a.segment_points and tuple(a.segment_points)
        else:
            if a.mission != "tess" or a.segment_lc or a.segment_sc or a.segment_points:
                p.error("Kepler a vlastní délky segmentů podle kadence vyžadují úsporný formát (--format compact).")
            import pipeline_puvodni as pipeline
    except ImportError as exc:
        p.error(f"Chybí závislost: {exc}. Použij prostředí s Lightkurve nebo requirements.txt.")
    pipeline.LIST_FILE = str(a.list.resolve())
    pipeline.BASE_OUTDIR = str(a.out.resolve())
    pipeline.CADENCE_MODE, pipeline.TARGET_LIMIT = a.cadence, a.limit
    pipeline.INVENTORY_ONLY, pipeline.CHECK_ARCHIVE = a.inventory, a.refresh_archive
    pipeline.SEGMENT_DAYS, pipeline.MIN_SEGMENT_DAYS, pipeline.MAX_SEGMENT_DAYS = a.segment_days, a.min_days, a.max_days
    pipeline.MIN_COVERAGE, pipeline.MAX_GAP_DAYS = a.coverage, a.gap_days
    a.out.mkdir(parents=True, exist_ok=True)
    try:
        lock_dir = a.summary_dir or a.out          # knihovna: zámek u přehledů, ne mezi hvězdami
        lock_dir.mkdir(parents=True, exist_ok=True)
        lock = exclusive_lock(lock_dir / ".tess_studio_prep.lock")
        lock.__enter__()
    except BlockingIOError:
        p.error("V této složce už běží příprava dat.")
    try:
        return pipeline.main()
    finally:
        lock.__exit__(None, None, None)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        print("Přerušeno. Dokončené cíle a jejich výstupy zůstaly uložené.", file=sys.stderr)
        sys.exit(130)
