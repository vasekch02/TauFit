"""Automatický režim TauFitu: stažení → analýza pulsací → automatické třídění → orbitální fit → galerie.

Spouští se z TauFitu (Studio sestaví plán kroků se stejnými volbami jako ruční
kroky). Každý krok běží jako samostatný proces přes run_engine.py, takže
zastavení, kódování i zámky fungují stejně jako při ručním spuštění.

Místo ruční revize se použijí návrhy automatického třídění (trideni_pm_kompaktni):
transparentní pracovní pravidla, ne kalibrovaná pravděpodobnost dvojhvězdy.
Výsledky automatiky proto patří do oddělených složek a mají být zkontrolovány.

Použití: python automaticky_rezim.py --plan-json '{"steps": [...], "candidates": "..."}'
"""
from __future__ import annotations

import argparse
import csv
import json
import os
from pathlib import Path
import subprocess
import sys
import time

HERE = Path(__file__).resolve().parent


def run_step(index, total, step):
    print(f"\n[AUTO] Krok {index}/{total}: {step['title']}", flush=True)
    cmd = [sys.executable, "-u", "-X", "utf8", str(HERE / "run_engine.py"), step["script"], *step["args"]]
    started = time.monotonic()
    process = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                               encoding="utf-8", errors="replace")
    try:
        for line in process.stdout:
            print("   " + line.rstrip("\n"), flush=True)
        code = process.wait()
    except KeyboardInterrupt:
        process.wait()
        raise
    took = time.monotonic() - started
    ok = code == 0 or (code == 1 and step.get("attention_ok"))
    state = "hotovo" if code == 0 else "dokončeno s upozorněními" if ok else f"selhalo (kód {code})"
    print(f"[AUTO] Krok {index}/{total} {state} za {took / 60:.1f} min.", flush=True)
    return code, ok


def count_candidates(path):
    try:
        with Path(path).open(encoding="utf-8-sig", newline="") as stream:
            return sum(1 for row in csv.DictReader(stream) if row.get("tic"))
    except OSError:
        return 0


def downloaded(spec):
    """Hvězdy z výběru, které mají stažená a segmentovaná data (metadata.json v kadenci)."""
    root = Path(spec["root"])
    tics = spec.get("tics") or [d.name[4:] for d in root.glob("TIC_*") if d.is_dir()]
    return [t for t in tics if any((root / f"TIC_{t}").glob("*/metadata.json"))
            or any((root / f"TIC_{t}").glob("data/*/metadata.json"))   # knihovna hvězd
            or any((root / f"TIC_{t}").glob("data/*/odkaz.json"))]      # knihovna: data staršího projektu


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--plan-json", required=True, help="Plán kroků od TauFitu (JSON)")
    a = p.parse_args()
    plan = json.loads(a.plan_json)
    steps = plan["steps"]
    candidates = plan.get("candidates")
    total = len(steps)
    print("[AUTO] Automatický režim: " + " → ".join(s["title"] for s in steps), flush=True)
    print("[AUTO] Ruční revizi nahrazuje automatické třídění; výsledky jsou v oddělených složkách a je dobré je zkontrolovat.",
          flush=True)
    attention = False
    for index, step in enumerate(steps, 1):
        if step.get("needs_data"):
            ready = downloaded(step["needs_data"])
            if not ready:
                print("\n[AUTO] Zastaveno: pro vybrané hvězdy nejsou stažená žádná data, takže není co analyzovat.", flush=True)
                print("[AUTO] Nejčastější příčina je dočasný výpadek archivu MAST („Request failed…“) nebo chybějící "
                      "internet. Zkus automatiku spustit znovu později; hotové části se převezmou.", flush=True)
                return 2
            wanted = step["needs_data"].get("tics") or []
            if wanted and len(ready) < len(wanted):
                print(f"\n[AUTO] Data má {len(ready)} z {len(wanted)} hvězd; pokračuji s nimi, ostatní zkus stáhnout později.",
                      flush=True)
        if step.get("needs_candidates"):
            found = count_candidates(candidates)
            if not found:
                print("\n[AUTO] Automatické třídění nenašlo žádného kandidáta na dvojhvězdu "
                      "(žádná skupina módů se společným zpožděním). Fit se nespouští.", flush=True)
                print("[AUTO] Prohlédni si kategorie v ruční revizi: slabé nebo dlouhoperiodické systémy "
                      "mohou být v jiných kategoriích.", flush=True)
                return 0
            print(f"\n[AUTO] Kandidátů pro fit: {found}", flush=True)
        code, ok = run_step(index, total, step)
        if not ok and step.get("optional"):
            print(f"[AUTO] Krok „{step['title']}“ se nepovedl, ale není nutný; pokračuji dál.", flush=True)
            attention = True
            continue
        if not ok:
            print(f"\n[AUTO] Zastaveno: krok „{step['title']}“ selhal. Předchozí výsledky zůstávají uložené; "
                  "po opravě spusť automatiku znovu, hotové části se převezmou.", flush=True)
            return 2
        attention = attention or code == 1
    print("\n[AUTO] Hotovo." + (" Některé kroky skončily s upozorněním, projdi výpis." if attention else ""), flush=True)
    for label, path in plan.get("results", {}).items():
        print(f"[AUTO] {label}: {path}", flush=True)
    return 1 if attention else 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        print("\n[AUTO] Přerušeno; hotové kroky zůstávají uložené.", flush=True)
        sys.exit(130)
