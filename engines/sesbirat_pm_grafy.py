#!/usr/bin/env python3
"""Sesbírá hotové souhrnné PM grafy z tess_lombscargle.py do jedné složky.

Python 3.10+, pouze standardní knihovna. Hlavní analýzu není třeba zastavit.

Použití (funguje z libovolné složky terminálu):
  python3 "/media/vasek/Extreme Pro/diplomka/diplomka_nove_sesiti/sesbirat_pm_grafy.py" \
    --root "/media/vasek/Extreme Pro/diplomka/diplomka_nove_sesiti/tess_batch_spoc_jih_ZKOUŠKA" \
    --out "/media/vasek/Extreme Pro/diplomka/diplomka_nove_sesiti/tess_batch_spoc_jih_ZKOUŠKA/PM_grafy"

--root: datový kořen nad TIC složkami, jedna TIC složka nebo kořen výsledků.
--out: společná složka; výchozí hodnota je ROOT/PM_grafy.
--cadences 120 200 600: volitelný výběr kadencí v sekundách; jinak všechny.

Hledá graphs/pm_evolution.png. Podporuje TIC/tess_ls_results/kadence/graphs
i OUT/TIC/kadence/graphs. Vynechává history/, jobs/ a vlastní výstup.
Pokud existují obě rozložení, přednost mají grafy v TIC/tess_ls_results/.
Více stejně prioritních kopií jedné TIC/kadence je konflikt: přeskočí se
a vypíše do chyby.txt. Pro výběr konkrétního běhu zúž --root.

Kopie: TIC_308396022__2min__pm.png; původní soubory se nemění.
index.html: prohlížeč s filtrem a tlačítky Předchozí/Další, jeden graf najednou.
zdroje.csv: původ každé aktuálně zařazené kopie a její kontrolní součet.
chyby.txt: potíže při hledání nebo kopírování (prázdný, pokud žádné nejsou).

Opakovaný běh doplní nové a aktualizuje změněné grafy. Shodné kopie nepřepisuje.
Existující PNG, které už nebyly nalezeny mezi vstupy, nemaže; nový index je
neuvádí. Prohlížeč po dalším sběru obnov klávesou F5. Po přerušení stačí
zopakovat stejný příkaz. Žádná spektra ani fity se nepřepočítávají.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import math
import os
from pathlib import Path
import re
import sys
import tempfile
from urllib.parse import quote

PNG_SIGNATURE=b"\x89PNG\r\n\x1a\n"
SKIP_DIRS={"history","jobs","s_chybami","period04","period04_vahy","__pycache__"}


def atomic_write(path: Path, data: bytes):
    """Replace only a completed file; Ctrl+C leaves the old copy intact."""
    temp=None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent,prefix=".pm_collect_",suffix=".tmp",delete=False) as f:
            temp=Path(f.name); f.write(data); f.flush(); os.fsync(f.fileno())
        os.replace(temp,path)
    finally:
        if temp is not None: temp.unlink(missing_ok=True)


def cadence_seconds(name: str):
    match=re.fullmatch(r"(\d+(?:\.\d+)?)(s|sec|min)",name,re.I)
    return float(match[1])*(60 if match[2].lower()=="min" else 1) if match else None


def discover(root: Path, out: Path, cadences, errors, selected=None):
    candidates={}
    def walk_error(exc): errors.append(f"Nelze projít složku: {exc}")
    for directory,dirs,files in os.walk(root,followlinks=False,onerror=walk_error):
        folder=Path(directory)
        dirs[:]=sorted(d for d in dirs if d not in SKIP_DIRS and not d.startswith(".")
                       and not (folder/d).resolve().is_relative_to(out))
        if folder.name!="graphs": continue
        # Segmentové obrázky v graphs/pm/ nepotřebujeme pro souhrnný přehled.
        dirs.clear()
        if "pm_evolution.png" not in files: continue
        cadence=folder.parent.name
        parent=folder.parent.parent
        in_tic=parent.name=="tess_ls_results"
        tic_folder=parent.parent if in_tic else parent
        match=re.fullmatch(r"TIC_(\d+)",tic_folder.name,re.I)
        if match is None: continue
        seconds=cadence_seconds(cadence)
        if cadences and (seconds is None or not any(math.isclose(seconds,c,rel_tol=1e-9) for c in cadences)):
            continue
        tic="TIC_"+str(int(match[1]))
        if selected is not None and tic[4:] not in selected: continue
        item=dict(tic=tic,cadence=cadence,cadence_s=seconds,
                  source=str(folder/"pm_evolution.png"),priority=1 if in_tic else 0)
        candidates.setdefault((tic,cadence),[]).append(item)
    chosen=[]; ignored=0
    for (tic,cadence),items in candidates.items():
        best=max(i["priority"] for i in items)
        preferred=[i for i in items if i["priority"]==best]
        ignored+=len(items)-len(preferred)
        if len(preferred)!=1:
            errors.append(f"Konflikt {tic}/{cadence}: více grafů stejné priority; žádný nebyl vybrán.\n  "
                          +"\n  ".join(i["source"] for i in preferred))
            continue
        chosen.append(preferred[0])
    chosen.sort(key=lambda i:(int(i["tic"][4:]),i["cadence_s"] if i["cadence_s"] is not None else math.inf,i["cadence"]))
    # Sanitization must not cause two different cadence labels to overwrite.
    names={}
    for item in chosen:
        safe=re.sub(r"[^A-Za-z0-9_.-]","_",item["cadence"])
        item["file"]=f"{item['tic']}__{safe}__pm.png"
        names.setdefault(item["file"],[]).append(item)
    collisions={name for name,items in names.items() if len(items)>1}
    for name in collisions: errors.append(f"Konflikt názvu {name}: kolidující kadence byly přeskočeny.")
    return [i for i in chosen if i["file"] not in collisions],ignored


def copy_png(item, out: Path):
    source=Path(item["source"])
    before=source.stat()
    data=source.read_bytes()
    after=source.stat()
    if (before.st_ino,before.st_size,before.st_mtime_ns)!=(after.st_ino,after.st_size,after.st_mtime_ns):
        raise ValueError("Graf se právě změnil; opakuj sběr po uložení grafu.")
    if not data.startswith(PNG_SIGNATURE): raise ValueError("Soubor nemá PNG signaturu.")
    checksum=hashlib.sha256(data).hexdigest()
    target=out/item["file"]
    unchanged=target.is_file() and hashlib.sha256(target.read_bytes()).hexdigest()==checksum
    if not unchanged: atomic_write(target,data)
    return {**item,"sha256":checksum,"copy_status":"beze změny" if unchanged else "zkopírováno"}


def gallery_html(items):
    payload=json.dumps([dict(tic=i["tic"],cadence=i["cadence"],file=quote(i["file"]),
                            source=Path(i["source"]).as_uri()) for i in items],ensure_ascii=True)
    payload=payload.replace("<","\\u003c").replace(">","\\u003e").replace("&","\\u0026")
    return ("""<!doctype html>
<html lang="cs"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>PM grafy všech TICů</title>
<style>
body{font:16px system-ui,sans-serif;margin:0;background:#eef1f5;color:#17243a}
header{padding:16px 22px;background:#fff;border-bottom:1px solid #cbd4df}
h1{font-size:22px;margin:0 0 12px}nav{display:flex;flex-wrap:wrap;gap:8px;align-items:center}
input,select,button{font:inherit;padding:8px;border:1px solid #a8b7c8;border-radius:5px}
button{cursor:pointer;background:white}select{min-width:230px}#info{margin:10px 0 0}
main{padding:14px}img{display:block;max-width:100%;height:auto;margin:0 auto;background:white}
footer{padding:0 22px 18px;color:#455570}a{color:#164c99}#empty{padding:30px;text-align:center}
</style>
<header><h1>PM grafy všech TICů</h1><nav>
<input id="query" type="search" placeholder="TIC nebo kadence" aria-label="Filtrovat TIC nebo kadenci">
<button id="prev">← Předchozí</button><select id="list" aria-label="Vybrat graf"></select><button id="next">Další →</button>
<a id="full" target="_blank" rel="noopener">Otevřít PNG</a> · <a id="source">Původní graf</a>
</nav><p id="info" aria-live="polite"></p></header>
<main><p id="empty" hidden>Žádný odpovídající graf.</p><img id="image" alt="Souhrnný PM graf" hidden></main>
<footer>Šipky ← a → přepínají grafy. Po novém sběru obnov stránku klávesou F5.
Zobrazuje se vždy jeden obrázek; žádná data se neodesílají.</footer>
<script>
const all=__ITEMS__,q=document.getElementById('query'),list=document.getElementById('list');
const image=document.getElementById('image'),info=document.getElementById('info');
const prev=document.getElementById('prev'),next=document.getElementById('next');
const full=document.getElementById('full'),source=document.getElementById('source');
let filtered=all;
function show(){
  const i=list.selectedIndex,item=filtered[i];
  image.hidden=!item;document.getElementById('empty').hidden=!!item;
  prev.disabled=i<=0;next.disabled=i<0||i>=filtered.length-1;
  full.hidden=source.hidden=!item;
  info.textContent=item?`${i+1} / ${filtered.length} vybraných grafů (${all.length} celkem) — ${item.tic} / ${item.cadence}`:`0 / ${all.length} grafů`;
  if(item){image.src=item.file;image.alt=`PM: ${item.tic} / ${item.cadence}`;full.href=item.file;source.href=item.source;}
  else image.removeAttribute('src');
}
function filter(){
  const value=q.value.trim().toLowerCase();
  filtered=all.filter(i=>(i.tic+' '+i.cadence).toLowerCase().includes(value));
  list.replaceChildren(...filtered.map(i=>new Option(i.tic+' / '+i.cadence,i.file)));
  list.selectedIndex=filtered.length?0:-1;show();
}
function move(step){const i=list.selectedIndex+step;if(i>=0&&i<filtered.length){list.selectedIndex=i;show();}}
prev.onclick=()=>move(-1);next.onclick=()=>move(1);list.onchange=show;q.oninput=filter;
document.addEventListener('keydown',e=>{if(['INPUT','SELECT','TEXTAREA'].includes(e.target.tagName))return;
  if(e.key==='ArrowLeft'||e.key==='ArrowRight'){e.preventDefault();move(e.key==='ArrowLeft'?-1:1);}});
filter();
</script></html>
""").replace("__ITEMS__",payload)


def main(argv=None):
    parser=argparse.ArgumentParser(description="Zkopíruje souhrnné PM PNG všech TICů do jedné složky a vytvoří index.html.",
        epilog="Opakovaný příkaz doplní nové a změněné grafy. Původní výsledky zůstávají zachovány.")
    parser.add_argument("--root",required=True,type=Path,help="Datový kořen, jedna TIC složka nebo kořen výstupů")
    parser.add_argument("--out",type=Path,help="Společná složka (výchozí ROOT/PM_grafy)")
    parser.add_argument("--cadences",nargs="+",type=float,help="Volitelný výběr kadencí v sekundách, např. 120 200 600")
    parser.add_argument("--tic-list",type=Path,help="Volitelný seznam číselných TIC.")
    args=parser.parse_args(argv)
    root=args.root.expanduser().resolve()
    out=args.out.expanduser().resolve() if args.out else root/"PM_grafy"
    if not root.is_dir(): parser.error(f"Vstupní složka neexistuje: {root}")
    if root.is_relative_to(out): parser.error("Výstup nesmí být vstupní složka ani její rodič. Použij samostatnou složku PM_grafy.")
    if args.cadences and any(not math.isfinite(c) or c<=0 for c in args.cadences): parser.error("Kadence musí být kladná konečná čísla.")
    errors=[]
    print(f"Hledám souhrnné PM grafy: {root}",flush=True)
    ids=set(args.tic_list.read_text(encoding="utf-8-sig").split()) if args.tic_list else None
    if ids == set(): parser.error("Seznam TIC je prázdný.")
    selected,ignored=discover(root,out,args.cadences,errors,ids)
    out.mkdir(parents=True,exist_ok=True)
    copied=[]
    for i,item in enumerate(selected,1):
        try:
            result=copy_png(item,out);copied.append(result)
            if i==1 or i%100==0 or i==len(selected):
                print(f"[{i}/{len(selected)}] {item['tic']}/{item['cadence']}: {result['copy_status']}",flush=True)
        except (OSError,ValueError) as exc:
            errors.append(f"{item['source']}: {exc}")
    columns=["tic","cadence","cadence_s","file","source","sha256","copy_status"]
    text=io.StringIO(newline="");writer=csv.DictWriter(text,fieldnames=columns,extrasaction="ignore")
    writer.writeheader();writer.writerows(copied)
    atomic_write(out/"zdroje.csv",b"\xef\xbb\xbf"+text.getvalue().encode("utf-8"))
    atomic_write(out/"chyby.txt",("\n\n".join(errors)+( "\n" if errors else "")).encode("utf-8"))
    atomic_write(out/"index.html",gallery_html(copied).encode("utf-8"))
    reused=sum(i["copy_status"]=="beze změny" for i in copied)
    print(f"Hotovo: {len(copied)} grafů; nových/aktualizovaných {len(copied)-reused}, beze změny {reused}, problémů {len(errors)}.")
    if ignored: print(f"Další kopie: {ignored}; přednost dostaly výsledky v TIC/tess_ls_results/.")
    if not selected: print("Nenalezen žádný jednoznačný PM graf. Zkontroluj --root a dostupnost graphs/pm_evolution.png.")
    print(f"PNG složka: {out}\nProhlížeč: {out/'index.html'}")
    if errors: print(f"Podrobnosti: {out/'chyby.txt'}",file=sys.stderr)
    return 1 if errors or not copied else 0


if __name__=="__main__":
    try: sys.exit(main())
    except KeyboardInterrupt:
        print("\nPřerušeno. Hotové kopie zůstaly. Zopakuj stejný příkaz; index se znovu sestaví.",file=sys.stderr)
        sys.exit(130)
    except OSError as exc:
        print(f"CHYBA: {exc}",file=sys.stderr);sys.exit(1)
