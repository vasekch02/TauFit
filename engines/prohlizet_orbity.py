#!/usr/bin/env python3
"""Statická HTML galerie výstupů fittovani_oběžných_parametrů.py (Python 3.10+).
Spuštění: python3 prohlizet_orbity.py --root "/cesta/orbitalni_fity_po_revizi"
Výstup: ROOT/prehled_orbit.html; otevře se v prohlížeči. --no-open otevření vynechá.
Bez dalších balíčků, serveru a přepočítávání. Načítá souhrn, JSON a odkazy na PNG.
Poslední souhrn určuje aktuální výběr; ostatní verze zůstanou ve filtru Všechny.
Při nových výsledcích spusť stejný příkaz znovu. HTML ponech vedle výsledků;
obrázky se nevkládají dovnitř. Pro přenos zkopíruj celou výstupní složku.
"""
import argparse
import csv
from datetime import datetime
import json
import math
import os
from pathlib import Path
import re
import tempfile
from urllib.parse import quote
import webbrowser
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
import anglicky  # noqa: E402

FILES = {'orbita.png':'PNG', 'shrnuti.txt':'Shrnutí', 'fit_result.json':'JSON',
         'kontrola_modu.csv':'Kontrola módů', 'rezidua.csv':'Rezidua',
         'alternativni_periody.csv':'Alternativní periody',
         'pouzita_pm.csv':'Použitá PM', 'vyrazena_pm.csv':'Vyřazená PM'}
PARAMS = ('P_orb_days', 'e', 'a1_sini_c_s')
def num(x):
    try: return float(x) if x is not None and math.isfinite(float(x)) else None
    except (TypeError, ValueError): return None
def tic(x):
    m = re.fullmatch(r'(?:TIC[_ ]*)?(\d+)', str(x), re.I)
    return 'TIC_' + str(int(m[1])) if m else str(x or '?')
def link(path, out):
    try:
        relative = os.path.relpath(path, out.parent)
    except ValueError:
        # Windows neumí relativní cestu mezi dvěma jednotkami.
        return Path(path).resolve().as_uri()
    return quote(Path(relative).as_posix(), safe='/')
LINKS_EN = {'Shrnutí':'Summary','Kontrola módů':'Mode check','Rezidua':'Residuals','Alternativní periody':'Alternative periods','Použitá PM':'PM used','Vyřazená PM':'PM rejected'}

def csv_rows(path, issues):
    if not path.is_file(): return []
    try:
        with path.open(encoding='utf-8-sig', newline='') as f: return list(csv.DictReader(f))
    except (OSError, UnicodeError, csv.Error) as e:
        issues.append(f'{path.name}: {e}'); return []
def note_list(x):
    return [str(v) for v in x] if isinstance(x, list) else ([str(x)] if x else [])

def collect(root, out, stars=None):
    """stars: jen tyto složky hvězd (TIC_…) – rychlé, když je ve složce orbit hodně hvězd (např. na externím disku)."""
    items, issues, by_fit = [], [], {}
    targets = sorted(set(stars)) if stars else ('TIC_*', 'DEMO')
    folders = sorted({p.parent for name in ('fit_result.json', 'orbita.png', 'hotovo.json')
                      for target in targets for p in root.glob(target + '/*/fit_*/' + name)})
    for folder in folders:
        error, d = '', {}
        try:
            d = json.loads((folder/'fit_result.json').read_text(encoding='utf-8-sig'))
            if (not isinstance(d, dict) or not isinstance(d.get('parameters'), dict)
                    or any(v is not None and not isinstance(v, dict) for v in d['parameters'].values())
                    or any(not isinstance(d.get(k) or {}, dict) for k in ('diagnostics', 'arguments', 'joint_cadences', 'derived'))
                    or not isinstance(d.get('modes') or [], list)
                    or not all(isinstance(m, str) for m in d.get('modes') or [])
                    or not isinstance(d.get('mode_checks') or [], list)
                    or not all(isinstance(m, dict) for m in d.get('mode_checks') or [])):
                raise ValueError('Neplatná struktura fit_result.json.')
        except (OSError, UnicodeError, ValueError) as e: error, d = str(e), {}
        t, c = tic(d.get('target', folder.parent.parent.name)), str(d.get('cadence', folder.parent.name))
        params = {k:v if isinstance(v,dict) else {} for k,v in d.get('parameters', {}).items()}
        r = dict(id=folder.relative_to(root).as_posix(), tic=t, cadence=c, current=False,
                 kind='error' if error else 'fit' if (folder/'hotovo.json').is_file() and (folder/'orbita.png').is_file() else 'partial',
                 error=error, modes=d.get('modes', []), segments=d.get('n_segments'),
                 chi=num(d.get('reduced_chi2')), notes=note_list(d.get('notes')), created=d.get('created_utc', ''),
                 parameters={k:{'value':num(params.get(k, {}).get('value')), 'sigma':num(params.get(k, {}).get('sigma'))}
                             for k in PARAMS},
                 links={label:link(folder/name, out) for name,label in FILES.items() if (folder/name).is_file()},
                 image=link(folder/'orbita.png', out) if (folder/'orbita.png').is_file() else '')
        items.append(r); by_fit[(t,c,folder.name)] = r
    summaries = csv_rows(root/'souhrn_orbit.csv', issues)
    seen = set()
    for i, s in enumerate(summaries):
        t, c = tic(s.get('tic')), s.get('cadence') or '?'
        seen.add((t,c))
        r = by_fit.get((t,c,Path(s.get('result_folder') or '').name))
        if s.get('status') != 'not_fitted' and r is not None:
            r['current'] = True
            continue
        error = s.get('error') or 'Souhrn odkazuje na výsledek, který v této složce chybí.'
        r = dict(id=f'souhrn:{i}', tic=t, cadence=c, current=True,
                 kind='failed' if s.get('status')=='not_fitted' else 'error', error=error,
                 modes=s.get('modes','').split(';') if s.get('modes') else [], segments=s.get('n_segments'),
                 chi=num(s.get('reduced_chi2')), notes=[], created='', links={}, image='',
                 parameters={k:{'value':num(s.get(k)), 'sigma':num(s.get('sigma_'+k))} for k in PARAMS})
        items.append(r)
    for i, e in enumerate(csv_rows(root/'chyby.csv', issues)):
        t, c = tic(e.get('tic')), e.get('cadence') or '?'
        if (t,c) in seen: continue
        seen.add((t,c))
        items.append(dict(id=f'chyba:{i}', tic=t, cadence=c, current=True, kind='failed',
                          error=e.get('error','Nespecifikovaná chyba'), modes=[], segments=None,
                          chi=None, notes=[], created='', links={}, image='', parameters={}))
    def sortkey(r):
        m=re.search(r'\d+', r['tic'])
        return (int(m[0]) if m else math.inf, r['cadence'], r['id'])
    items.sort(key=sortkey)
    return dict(items=items, issues=issues, summary=bool(summaries),
                generated=datetime.now().astimezone().strftime('%d. %m. %Y %H:%M %Z'),
                global_links={name:link(root/name, out) for name in
                              ('souhrn_orbit.csv','chyby.csv','PRUBEH_ORBITY.txt') if (root/name).is_file()})

HTML = r'''<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>Orbital fits · overview</title>
<style>
*{box-sizing:border-box}body{margin:0;background:#edf2f3;color:#17333e;font:15px/1.45 system-ui,sans-serif}
header{background:#163b49;color:white;padding:17px 22px}h1{font-size:24px;margin:0}header p{margin:3px 0;color:#c9dedf;font-size:13px}
main{max-width:1500px;margin:auto;padding:15px}.bar,.panel{padding:12px;background:white;border:1px solid #c8d7dc;border-radius:8px;margin-bottom:12px}
.bar,.row,.links{display:flex;gap:8px;flex-wrap:wrap;align-items:center}button,input,select{font:inherit;border:1px solid #a7bcc3;border-radius:5px;padding:7px;background:white;color:inherit}
button{cursor:pointer}button:disabled{opacity:.4;cursor:default}button:focus-visible,a:focus-visible,input:focus-visible,select:focus-visible{outline:3px solid #369d9b;outline-offset:2px}
label{font-size:12px;color:#526b76;display:grid;gap:2px}#search{width:155px}#list{min-width:220px;max-width:100%}
#title{font-size:21px;margin:0}#count,.muted{color:#526b76;font-size:13px}#place{overflow-wrap:anywhere}
#facts{display:flex;flex-wrap:wrap;gap:10px 28px;padding:12px 0}#facts div{min-width:125px}#facts small{display:block;color:#526b76}
#facts strong{font-size:17px}a{color:#146875}#badge{padding:3px 9px;background:#e5eeef;border-radius:14px;font-size:12px}
#error,#imageError{background:#fff1db;color:#714916;padding:10px;border-radius:5px;white-space:pre-wrap;overflow-wrap:anywhere}
#frame{overflow:auto;background:white;border:1px solid #ccdadd;border-radius:6px}#plot{display:block;max-width:100%;height:auto;margin:auto}
#frame.zoom #plot{max-width:none}details{margin:10px 0}summary{cursor:pointer;color:#355c68}li{margin:4px 0}
footer{font-size:13px;color:#526b76;padding:8px 2px}#empty{padding:30px;text-align:center}[hidden]{display:none!important}
@media(max-width:650px){header{padding:12px}main{padding:8px}.bar>*{flex-grow:1}#search,#list{width:100%}#facts{gap:10px}}
</style></head><body>
<header><h1>Orbital fits · overview</h1><p id="total"></p></header>
<main><nav class="bar">
<label>Find TIC<input id="search" type="search" placeholder="e.g. 279613634"></label>
<label>Cadence<select id="cadence"><option value="">All</option></select></label>
<label>Show<select id="scope"><option value="current">Latest summary</option><option value="all">All saved results</option><option value="other">Other versions outside the summary</option><option value="problems">Without complete output</option></select></label>
<label>Sort<select id="sort"><option value="tic">TIC</option><option value="chi">χ²ν ascending</option><option value="period">Period ascending</option></select></label>
<button id="prev" aria-label="Previous result">←</button><select id="list" aria-label="Select result"></select><button id="next" aria-label="Next result">→</button><span id="count"></span>
</nav>
<div class="panel" id="empty" hidden>No result matches the filters.</div>
<section class="panel" id="detail" hidden>
<div class="row"><h2 id="title"></h2><span id="badge"></span></div><div id="place" class="muted"></div>
<div id="facts"></div><p id="error" hidden></p>
<div class="links" id="links"></div>
<details id="notesBox"><summary id="notesTitle">Fitter notes</summary><ul id="notes"></ul></details>
<div class="row"><button id="zoom">Enlarge PNG</button><span class="muted" id="imageHint"></span></div>
<p id="imageError" hidden></p><div id="frame"><img id="plot" alt="Time delays, orbital model and residuals"></div>
</section>
<details id="issuesBox" hidden><summary>Problems while loading the summary</summary><ul id="issues"></ul></details>
<footer><div id="globals" class="links"></div><p>← → switches between results. Every cadence and saved version has its own entry. The gallery neither rates nor recomputes the results.
After further fits finish, export the gallery again and reload this page.</p></footer>
</main><script>
'use strict';
const data=__DATA__, $=id=>document.getElementById(id), all=data.items;
const kinds={fit:'Fit for review',partial:'Incomplete output',failed:'Fit failed',error:'Output missing or unreadable'};
let filtered=[],chosen='',position=0;
const storageKey='orbit-gallery:'+location.pathname;
const fmt=v=>typeof v==='number'&&Number.isFinite(v)?v.toLocaleString('en-US',{maximumSignificantDigits:6}):'—';
function param(r,k){const p=r.parameters[k]||{};return fmt(p.value)+(p.sigma!=null?' ± '+fmt(p.sigma):'');}
function options(node,value,label){const o=document.createElement('option');o.value=value;o.textContent=label;node.append(o);}
function links(node,values){node.replaceChildren();for(const [label,url] of Object.entries(values)){const a=document.createElement('a');a.textContent=label;a.href=url;a.target='_blank';a.rel='noopener';node.append(a);}}
function show(){
 const r=filtered[position];$('empty').hidden=!!r;$('detail').hidden=!r;$('count').textContent=r?(position+1)+' / '+filtered.length:'0 / 0';
 $('prev').disabled=!r||position===0;$('next').disabled=!r||position===filtered.length-1;
 if(!r)return;chosen=r.id;$('list').value=chosen;try{localStorage.setItem(storageKey,chosen)}catch(_){}
 $('title').textContent=r.tic+' / '+r.cadence;$('badge').textContent=kinds[r.kind];
 $('place').textContent=(r.current?'In the latest summary · ':data.summary?'Outside the latest summary · ':'Saved result · ')+r.id+(r.created?' · '+r.created:'');
 const facts=[['Period [d]',param(r,'P_orb_days')],['Eccentricity',param(r,'e')],['x = a₁ sin i / c [s]',param(r,'a1_sini_c_s')],['χ²ν',fmt(r.chi)],
 ['Segments',r.segments??'—'],['Modes',Array.isArray(r.modes)?r.modes.join(', '):String(r.modes||'—')]];
 $('facts').replaceChildren();for(const [label,value] of facts){const div=document.createElement('div'),small=document.createElement('small'),strong=document.createElement('strong');small.textContent=label;strong.textContent=value;div.append(small,strong);$('facts').append(div);}
 $('error').hidden=!r.error;$('error').textContent=r.error;links($('links'),r.links);
 $('notes').replaceChildren();for(const note of r.notes){const li=document.createElement('li');li.textContent=note;$('notes').append(li);}
 $('notesBox').hidden=!r.notes.length;$('notesBox').open=false;$('notesTitle').textContent='Fitter notes ('+r.notes.length+')';
 $('imageError').hidden=true;$('frame').classList.remove('zoom');$('zoom').textContent='Enlarge PNG';
 $('zoom').disabled=!r.image;$('frame').hidden=!r.image;$('imageHint').textContent=r.image?'Click PNG in the links to open the image separately.':'There is no orbita.png for this entry.';
 if(r.image){$('plot').hidden=false;$('plot').src=r.image;}else $('plot').removeAttribute('src');
}
function refresh(){
 const query=$('search').value.toLowerCase().replace(/tic[_ ]*/g,'').trim(),cad=$('cadence').value,scope=$('scope').value;
 filtered=all.filter(r=>(!query||r.tic.toLowerCase().includes(query))&&(!cad||r.cadence===cad)&&
  (scope==='all'||scope==='current'&&r.current||scope==='other'&&!r.current||scope==='problems'&&r.kind!=='fit'));
 const sort=$('sort').value;if(sort!=='tic')filtered.sort((a,b)=>(sort==='chi'?a.chi??Infinity:a.parameters.P_orb_days?.value??Infinity)-(sort==='chi'?b.chi??Infinity:b.parameters.P_orb_days?.value??Infinity));
 $('list').replaceChildren();for(const r of filtered)options($('list'),r.id,r.tic+' / '+r.cadence+' · '+(r.id.startsWith('TIC_')?r.id.split('/').pop():kinds[r.kind]));
 position=Math.max(0,filtered.findIndex(r=>r.id===chosen));show();
}
$('list').onchange=()=>{position=filtered.findIndex(r=>r.id===$('list').value);show();};
$('prev').onclick=()=>{if(position>0){position--;show();}};$('next').onclick=()=>{if(position+1<filtered.length){position++;show();}};
$('search').oninput=refresh;for(const id of ['cadence','scope','sort'])$(id).onchange=refresh;
$('zoom').onclick=()=>{$('frame').classList.toggle('zoom');$('zoom').textContent=$('frame').classList.contains('zoom')?'Fit to width':'Enlarge PNG';};
$('plot').onerror=()=>{$('plot').hidden=true;$('imageError').hidden=false;$('imageError').textContent='The image cannot be loaded. The HTML must stay next to the results; otherwise export the gallery again.';};
window.addEventListener('keydown',e=>{if(e.altKey||e.ctrlKey||e.metaKey||['INPUT','SELECT','TEXTAREA'].includes(e.target.tagName))return;
 if(e.key==='ArrowLeft'){e.preventDefault();$('prev').click();}if(e.key==='ArrowRight'){e.preventDefault();$('next').click();}});
for(const c of [...new Set(all.map(r=>r.cadence))].sort())options($('cadence'),c,c);
$('total').textContent=all.length+' entries · '+all.filter(r=>r.current).length+' in the latest summary · created '+data.generated;
$('scope').value=all.some(r=>r.current)?'current':'all';
for(const issue of data.issues){const li=document.createElement('li');li.textContent=issue;$('issues').append(li);}$('issuesBox').hidden=!data.issues.length;
links($('globals'),data.global_links);try{chosen=localStorage.getItem(storageKey)||''}catch(_){}refresh();
</script></body></html>'''

def main():
    p=argparse.ArgumentParser(description=__doc__,formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument('--root',type=Path,required=True,help='Složka jednoho běhu s TIC_... a souhrn_orbit.csv')
    p.add_argument('--out',type=Path,help='Výstupní HTML; standardně ROOT/prehled_orbit.html')
    p.add_argument('--no-open',action='store_true',help='Neotevírat prohlížeč')
    p.add_argument('--tic-list',type=Path,help='Volitelný seznam číselných TIC pro galerii.')
    a=p.parse_args();root=a.root.expanduser().resolve()
    if not root.is_dir():p.error('Složka neexistuje: '+str(root))
    out=a.out.expanduser().resolve() if a.out else root/'prehled_orbit.html'
    if out.suffix.lower() not in ('.html','.htm'):p.error('--out musí být HTML soubor.')
    data=collect(root,out)
    if a.tic_list:
        ids = {"TIC_"+line for line in a.tic_list.read_text(encoding="utf-8-sig").split()}
        data["items"] = [row for row in data["items"] if row["tic"] in ids]
    for item in data['items']:            # galerie je výstup → anglicky; aplikace používá collect() česky
        item['notes']=[anglicky.translate(n) for n in item['notes']];item['error']=anglicky.translate(item['error'])
        item['links']={LINKS_EN.get(k,k):v for k,v in item['links'].items()}
    data['issues']=[anglicky.translate(x) for x in data['issues']]
    if not data['items']:p.error('Zatím nejsou žádné výsledky; ověř --root. '+('; '.join(data['issues'])))
    payload=json.dumps(data,ensure_ascii=True,allow_nan=False).replace('<',r'\u003c').replace('>',r'\u003e').replace('&',r'\u0026')
    text=HTML.replace('__DATA__',payload);out.parent.mkdir(parents=True,exist_ok=True);temp=None
    try:
        with tempfile.NamedTemporaryFile(dir=out.parent,prefix='.orbity_',suffix='.tmp',delete=False) as f:
            temp=Path(f.name);f.write(text.encode('utf-8'));f.flush();os.fsync(f.fileno())
        os.replace(temp,out)
    finally:
        if temp is not None:temp.unlink(missing_ok=True)
    print(f"{len(data['items'])} záznamů. Přehled: {out}")
    for issue in data['issues']:print('Upozornění: '+issue)
    if not a.no_open:webbrowser.open(out.as_uri())
if __name__=='__main__':
    try:main()
    except (OSError,ValueError) as e:raise SystemExit('Chyba: '+str(e))
