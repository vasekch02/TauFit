#!/usr/bin/env python3
"""Ruční revize hotových časových zpoždění TESS. Python 3.10+, Linux, bez pip.
Spuštění: python3 revize_pm.py --root "/cesta/k/tess_batch"
Čte PM tabulky a obrázky, volitelně dřívější výběr. Nikdy nespouští LS, PM ani orbitu.
Rozhoduješ po dvojicích TIC + kadence. Rozhodnutí se ukládají tlačítky (K/P/B).
K bez zaškrtnutých módů zahrne všechny dostupné módy aktuálního PM výsledku.
K s neprázdným výběrem zahrne jen označené módy. Export vždy uvádí jejich názvy.
V ROOT/PM_grafy/revize vzniká revize.sqlite3 a kandidati_pro_fit.csv.
Celou revizi můžeš stáhnout jako CSV z prohlížeče. Kopie PNG jen s --kopie-grafu.
Přerušení: Ctrl+C; návrat: stejný příkaz. Nápověda: python3 revize_pm.py --help.
Sjednocení: --seznamy SEZNAM.csv ... nebo --seznamy SLOZKA_SEZNAMU.
Při založení sjednocené revize začíná každá dvojice neposouzená.
Výchozí výstup je ROOT/PM_grafy/revize_sjednocena.
Doplnění: --doplnit-kandidaty místo --seznamy otevře uloženou revizi a nabídne
další dostupné PM výsledky včetně TIC mimo původní seznamy. Tlačítko K přidá
vybraný TIC a kadenci s vlastními módy do stejného kandidati_pro_fit.csv.
--doplnit-kadence nabízí jen další kadence již schválených TIC. Dřívější
rozhodnutí zůstávají uložená. Fity ani PM analýza se nespouštějí.
"""
from __future__ import annotations
import argparse
from collections import defaultdict
from contextlib import closing, contextmanager
import csv
from dataclasses import dataclass, field
from datetime import datetime, timezone
import errno
from portable import POINTER, exclusive_lock, read_folder
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import json
import math
import os
from pathlib import Path
import re
import secrets
import sqlite3
import statistics
import sys
import tempfile
import threading
from urllib.parse import parse_qs, urlsplit
import webbrowser

FLAGS = {'': 'Bez zvláštní poznámky', 'one':'Pouze jeden přesvědčivý mód',
         'noisy':'Velké chyby / malá amplituda', 'gaps':'Mezery nebo krátké pokrytí',
         'beating':'Možné zázněje / proměnná fáze', 'pb2':'Dvě skupiny v protifázi',
         'wrap':'Možný fázový skok', 'other':'Jiný důvod'}
LABEL = {'new':'Neposouzeno', 'candidate':'Kandidát', 'check':'K prověření', 'none':'Bez průkazu'}
SKIP = {'archiv','orbita','jobs','history','graphs','s_chybami','__pycache__','PM_grafy','period04','period04_vahy','cache'}
PNG = b'\x89PNG\r\n\x1a\n'
MODE = re.compile(r'F[1-9]\d*\Z')
SNAP = re.compile(r'TIC_\d+__[\d.e+-]+s__[a-f0-9]{64}\.png\Z')
CSV_EXPORTS = {'/csv/all':'prehled.csv', '/csv/fit':'kandidati_pro_fit.csv',
               '/csv/added':'doplnene_kadence_pro_fit.csv', '/csv/added-tic':'doplnene_tic_pro_fit.csv'}

class Problem(ValueError):
    def __init__(self, msg, status=400): super().__init__(msg); self.status=status

def number(v):
    try:
        n=float(v)
        return n if math.isfinite(n) else None
    except (TypeError, ValueError): return None

def seconds(label):
    m=re.fullmatch(r'(\d+(?:\.\d+)?)(s|sec|min)',str(label),re.I)
    return number(m[1])*(60 if m[2].lower()=='min' else 1) if m else None

def key_parts(t, cadence, s=None):
    m=re.fullmatch(r'(?:TIC[_ ]*)?(\d+)',str(t).strip(),re.I)
    sec=number(s) if s not in (None,'') else seconds(cadence)
    if not m or sec is None or sec<=0: raise ValueError(f'Neplatné TIC nebo kadence: {t} / {cadence} / {s}')
    return 'TIC_'+str(int(m[1])),sec

def secstr(s): return str(int(s)) if s.is_integer() else str(s)
def utc(): return datetime.now(timezone.utc).isoformat(timespec='seconds')
def jb(v): return json.dumps(v,ensure_ascii=False,allow_nan=False,separators=(',',':')).encode()

def atomic(path, b):
    tmp=None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent,prefix='.pm-rev-',delete=False) as f:
            tmp=Path(f.name);f.write(b);f.flush();os.fsync(f.fileno())
        os.replace(tmp,path)
    finally:
        if tmp is not None: tmp.unlink(missing_ok=True)

def csvdata(rows, cols):
    s=io.StringIO(newline='');w=csv.DictWriter(s,fieldnames=cols,extrasaction='ignore')
    w.writeheader();w.writerows(rows)
    return s.getvalue().encode('utf-8-sig')

@dataclass
class Entry:
    tic:str
    cadence:str
    sec:float
    folder:Path|None=None
    png:Path|None=None
    view:Path|None=None      # graf PM se třetím sloupcem (graphs/pm_okoli.png); do podpisu nepatří
    legacy:bool=False
    conflict:str=''
    stamp:str=''
    origins:list=field(default_factory=list)
    mode_conflict:bool=False
    previous_pb2:bool=False
    additional:bool=False
    @property
    def key(self): return self.tic+'@'+secstr(self.sec)
    def side(self, name): return self.folder/name if self.folder else None
    def signature(self):
        sig=[]
        for p in (self.side('pm.csv'),self.png,self.side('reference.json'),self.side('exports_state.json')):
            try:
                s=p.stat() if p else None
                sig.append([str(p),s.st_size,s.st_mtime_ns] if s else None)
            except OSError: sig.append(None)
        return hashlib.sha256(jb([self.conflict,sig])).hexdigest()

def legacy_list(path:Path|None):
    if path is None: return {}
    if path.suffix.lower()=='.json':
        d=json.loads(path.read_text(encoding='utf-8-sig'))
        if not isinstance(d,dict) or not isinstance(d.get('selections'),list):
            raise ValueError(f'Neznámý formát původního výběru: {path}')
        rows=d['selections']
    else:
        with path.open(encoding='utf-8-sig',newline='') as f: rows=list(csv.DictReader(f))
    out={}
    for r in rows:
        t,s=key_parts(r.get('tic'),r.get('cadence'),r.get('cadence_s'))
        cad=str(r.get('cadence') or secstr(s)+'s')
        if seconds(cad)!=s: raise ValueError(f'Rozpor v kadenci starého výběru: {t}/{cad}')
        out[t,s]=cad
    return out

def merge_lists(paths):
    """Union by TIC + seconds. Original rows are evidence, never approvals."""
    files=[]
    for raw in paths:
        p=Path(raw).expanduser().resolve()
        if p.is_dir():
            found=sorted(x for x in p.iterdir() if x.is_file() and x.suffix.lower()=='.csv')
            if not found:raise ValueError(f'Ve složce nejsou CSV seznamy: {p}')
            files.extend(found)
        elif p.is_file() and p.suffix.lower()=='.csv':files.append(p)
        else:raise ValueError(f'Chybí CSV seznam nebo složka seznamů: {p}')
    files=list(dict.fromkeys(files))
    if not files:raise ValueError('Nejsou zadány žádné seznamy.')
    groups={};sources=[];hashes={}
    for index,p in enumerate(files):
        raw=p.read_bytes();sha=hashlib.sha256(raw).hexdigest()
        src={'id':index,'name':p.name,'sha256':sha,'duplicate_of':hashes.get(sha),
             'rows':0,'unique_pairs':0,'duplicates_inside':0}
        hashes.setdefault(sha,index);sources.append(src)
        reader=csv.DictReader(io.StringIO(raw.decode('utf-8-sig'),newline=''))
        fields=reader.fieldnames or []
        if ('tic' not in fields or not {'cadence','cadence_s'}.intersection(fields)
                or len(set(fields))!=len(fields)):
            raise ValueError(f'{p.name}: očekávám jedinečné hlavičky tic a cadence/cadence_s.')
        # A whole review table is not a candidate list. Avoid reimporting rejects.
        if {'stav','pro_fit','zmena_podkladu'}.intersection(fields):
            raise ValueError(f'{p.name}: přehled celé revize není seznam kandidátů. Použij kandidati_pro_fit.csv.')
        seen=set()
        for line,r in enumerate(reader,2):
            try:
                if None in r or any(v is None for v in r.values()):raise ValueError('Nesprávný počet sloupců.')
                t,s=key_parts(r.get('tic'),r.get('cadence'),r.get('cadence_s'))
                cad=(r.get('cadence') or '').strip() or secstr(s)+'s'
                if seconds(cad)!=s:raise ValueError('cadence a cadence_s si odporují.')
                ms=sorted(set(x for x in re.split(r'[;,\s]+',r.get('pm_support_modes','').strip()) if x),
                          key=lambda x:int(x[1:]) if MODE.fullmatch(x) else -1)
                if any(not MODE.fullmatch(x) for x in ms):raise ValueError('Neznámé označení módu: '+str(ms))
            except ValueError as exc:raise ValueError(f'{p.name}, řádek {line}: {exc}') from exc
            src['rows']+=1;k=t+'@'+secstr(s);seen.add(k)
            item=groups.setdefault(k,{'tic':t,'cadence':{120.:'2min',600.:'10min'}.get(s,secstr(s)+'s'),
                                     'cadence_s':s,'origins':[]})
            kind='automatické třídění' if 'pm_candidate' in fields else 'ruční výběr módů' if 'pm_support_modes' in fields else 'ruční výběr kandidátů'
            item['origins'].append({'source_id':index,'file':p.name,'row_number':line,'kind':kind,
                                   'modes':ms,'cadence':cad,'possible_pb2':r.get('possible_pb2','').lower()=='true',
                                   'original_row':r})
        src['unique_pairs']=len(seen);src['duplicates_inside']=src['rows']-len(seen)
    # Prefer the unnumbered filename as the reference for identical copies,
    # independent of directory iteration or command-line order.
    by_hash=defaultdict(list)
    for src in sources:by_hash[src['sha256']].append(src)
    for same in by_hash.values():
        primary=min(same,key=lambda x:(bool(re.search(r'\(\d+\)\.csv$',x['name'],re.I)),x['name']))
        for src in same:src['duplicate_of']=primary['id'] if src is not primary else None
    if not groups:raise ValueError('Zadané seznamy neobsahují žádné dvojice TIC/kadence.')
    items=sorted(groups.values(),key=lambda x:(int(x['tic'][4:]),x['cadence_s']))
    for x in items:
        x['mode_conflict']=len({tuple(o['modes']) for o in x['origins'] if o['modes']})>1
        x['previous_pb2']=any(o['possible_pb2'] for o in x['origins'])
    fingerprint=hashlib.sha256(jb(sorted((x['name'],x['sha256']) for x in sources))).hexdigest()
    counts={'pairs':len(items),'tics':len({x['tic'] for x in items}),
            'mode_conflicts':sum(x['mode_conflict'] for x in items),
            'previous_pb2':sum(x['previous_pb2'] for x in items),
            'cadences':{secstr(s):sum(x['cadence_s']==s for x in items) for s in sorted({x['cadence_s'] for x in items})}}
    return {'schema':'pm-review-union-v1','fingerprint':fingerprint,'sources':sources,'items':items,'counts':counts}

def load_saved_union(out):
    path=out/'sjednoceni.json'
    if not path.is_file():
        raise ValueError(f'Chybí {path}. Otevři původní sjednocení se stejnými --seznamy a --out, aby se soubor obnovil.')
    try:
        data=json.loads(path.read_text(encoding='utf-8-sig'))
        if data['schema']!='pm-review-union-v1' or not data['items'] or not data['sources']:
            raise ValueError('Neznámý nebo prázdný formát sjednocení.')
        sha=hashlib.sha256(jb(sorted((s['name'],s['sha256']) for s in data['sources']))).hexdigest()
        if data['fingerprint']!=sha:raise ValueError('Neodpovídá otisk původních seznamů.')
    except (KeyError, TypeError, ValueError) as e:
        raise ValueError(f'Nelze načíst uložené sjednocení {path}: {e}') from e
    return data

def check_scope(db,root,union,*,require_existing=False):
    meta=dict(db.execute("SELECT k,v FROM meta WHERE k IN ('root','scope')"))
    root0=meta.get('root')
    if root0 and root0!=str(root):
        raise ValueError('Tato složka revize patří jinému --root. Použij původní kořen nebo jiný --out.')
    scope='union:'+union['fingerprint'] if union is not None else 'all'
    previous=meta.get('scope') or ('all' if root0 else '')
    if require_existing and (not root0 or not previous.startswith('union:')):
        raise ValueError('Doplnění kandidátů vyžaduje uloženou sjednocenou revizi.')
    if previous and previous!=scope:
        raise ValueError('Tato složka revize patří jinému výběru nebo jiné verzi seznamů. Použij původní seznamy, nebo nový --out; stará rozhodnutí zůstanou zachována.')
    return scope

def union_review_scope(root,out,union,extend):
    """Keep saved additions within the original review and data root."""
    path=out/'revize.sqlite3'
    if not path.is_file():
        if extend:raise ValueError(f'Chybí uložená revize {path}. Použij původní --out.')
        return {},set()
    original={(x['tic'],x['cadence_s']) for x in union['items']}
    tics={t for t,_ in original};retained={};approved=set()
    with closing(sqlite3.connect(path.as_uri()+'?mode=ro',uri=True)) as db:
        check_scope(db,root,union,require_existing=extend)
        expanded=db.execute("SELECT 1 FROM meta WHERE k='all_pm_candidates' AND v='1'").fetchone() is not None
        db.row_factory=sqlite3.Row
        for r in db.execute('SELECT id,tic,cad,sec,status,modes,reason,fit_problem FROM reviews'):
            t,s=key_parts(r['tic'],r['cad'],r['sec'])
            if (t not in tics and not expanded) or r['id']!=t+'@'+secstr(s):
                raise ValueError('V databázi je záznam mimo rozsah uložené revize. Použij správnou složku revize.')
            if (t,s) not in original:retained[t,s]=r['cad']
            if (extend and r['status']=='candidate' and not r['fit_problem']
                    and r['reason'] not in ('pb2','one') and len(json.loads(r['modes']))>=2):
                approved.add(t)
    return retained,approved

def union_audit(data):
    rows=[]
    for x in data['items']:
        descriptions=[]
        for o in x['origins']:
            same=data['sources'][o['source_id']]['duplicate_of']
            label=o['file']+((' (kopie '+data['sources'][same]['name']+')') if same is not None else '')
            descriptions.append(label+': '+(';'.join(o['modes']) or 'módy neuvedeny'))
        # Deliberately not a fitter candidates schema: this is an unapproved audit.
        rows.append({'objekt':x['tic'],'kadence':x['cadence'],'kadence_sekund':secstr(x['cadence_s']),
                     'stav':'K nové revizi','rozpor_starych_modu':int(x['mode_conflict']),
                     'stary_priznak_pb2':int(x['previous_pb2']),
                     'seznamy':' | '.join(dict.fromkeys(o['file'] for o in x['origins'])),
                     'drivejsi_volby':' | '.join(descriptions)})
    return csvdata(rows,['objekt','kadence','kadence_sekund','stav','rozpor_starych_modu','stary_priznak_pb2','seznamy','drivejsi_volby'])

def scan(root,out,oldfile=None,union=None,*,retained=None,add_for=(),add_all=False):
    selected={(x['tic'],x['cadence_s']):x for x in union['items']} if union is not None else None
    retained=retained or {}
    old={} if selected is not None else legacy_list(oldfile)
    groups=defaultdict(list); issues=[]
    for cur,dirs,files in os.walk(root,followlinks=False,onerror=lambda e:issues.append(str(e))):
        d=Path(cur)
        dirs[:]=[x for x in dirs if x not in SKIP and not x.startswith(('.','orbitalni_fity','trideni_vysledku'))
                 and d/x!=out and not (d/x).is_symlink()]
        cad=d.name;s=seconds(cad)
        src=d
        if POINTER in files:   # knihovna hvězd: analýza staršího projektu, jen se čte
            src=read_folder(d); dirs[:]=[]
            try: files=os.listdir(src)
            except OSError as e: issues.append(str(e)); continue
        if not s or s<=0: continue
        preferred=d.parent.name in ('tess_ls_results','analyza')
        star=d.parent.parent.name if preferred else d.parent.name
        if not re.fullmatch(r'TIC_\d+',star,re.I): continue
        png=src/'graphs'/'pm_evolution.png'
        haspm='pm.csv' in files
        if haspm or png.is_file():
            t,_=key_parts(star,cad,s)
            if selected is not None and (t,s) not in selected and (t,s) not in retained and not (haspm and (add_all or t in add_for)):continue
            entry=Entry(t,cad,s,src,png)
            if (d/'graphs'/'pm_okoli.png').is_file(): entry.view=d/'graphs'/'pm_okoli.png'
            groups[t,s].append((haspm,preferred,entry))
    entries={}
    for k,opts in groups.items():
        # Fitter discovers pm.csv. Match its preferences among actual PM tables.
        best=max((p,b) for p,b,_ in opts)
        items=[e for p,b,e in opts if (p,b)==best]
        if len(items)==1: e=items[0]
        else:
            e=Entry(k[0],secstr(k[1])+'s',k[1],conflict='Více zdrojů pro stejný TIC a kadenci; zvol užší --root.')
            issues.append(e.key+': '+', '.join(str(x.folder) for x in items))
        entries[k]=e
    # If only a collected PNG survives, it can still be reviewed, but never exported for fitting.
    gallery=root/'PM_grafy'
    for p in sorted(gallery.glob('TIC_*__*__pm.png')):
        m=re.fullmatch(r'(TIC_\d+)__([^/]+)__pm\.png',p.name,re.I)
        if not m or not seconds(m[2]): continue
        k=key_parts(m[1],m[2])
        if selected is None or k in selected or k in retained:entries.setdefault(k,Entry(k[0],m[2],k[1],png=p))
    for (t,s),cad in old.items():
        k=t,s
        if k not in entries:
            png=oldfile.parent/f'{t}__{cad}__pm.png'
            entries[k]=Entry(t,cad,s,png=png)
        entries[k].legacy=True
    if selected is not None:
        for (t,s),data in selected.items():
            k=t,s
            if k not in entries:
                labels=list(dict.fromkeys([data['cadence'],secstr(s)+'s']+[o['cadence'] for o in data['origins']]))
                copies=[gallery/'kandidati'/f'{t}__{c}__pm.png' for c in labels]
                entries[k]=Entry(t,data['cadence'],s,png=next((q for q in copies if q.is_file()),None))
            e=entries[k];e.legacy=True;e.origins=data['origins']
            e.mode_conflict=data['mode_conflict'];e.previous_pb2=data['previous_pb2']
        for (t,s),cad in retained.items():
            if (t,s) not in entries:
                entries[t,s]=Entry(t,cad,s,conflict='Původní zdroj doplněné kadence nebyl nalezen.')
        for k,e in entries.items():e.additional=k not in selected
    catalog={}
    for _,e in sorted(entries.items(),key=lambda kv:(int(kv[0][0][4:]),kv[0][1])):
        e.stamp=e.signature();catalog[e.key]=e
    return catalog,issues



def detail_data(e):
    groups=defaultdict(lambda:{'points':[],'freqs':set()})
    path=e.side('pm.csv')
    result={'modes':[],'skipped':0,'fit_problem':'','note':''}
    if e.conflict or not path or not path.is_file():
        result['fit_problem']=e.conflict or 'Chybí původní pm.csv; lze ručně posoudit PNG, ale nelze vybrat módy do fitu.'
        return result
    try:
        with path.open(encoding='utf-8-sig',newline='') as f:
            reader=csv.DictReader(f)
            needed={'mode','t_mid_btjd','time_delay_wrapped_s','sigma_time_delay_conditional_s'}
            if not needed.issubset(reader.fieldnames or ()): raise ValueError('pm.csv nemá očekávané sloupce pro jednotlivé módy.')
            for r in reader:
                m=r['mode'];t=number(r['t_mid_btjd']);y=number(r['time_delay_wrapped_s'])
                err=number(r['sigma_time_delay_conditional_s'])
                cs=number(r.get('cadence_s'))
                if cs is not None and not math.isclose(cs,e.sec,rel_tol=.01): raise ValueError('Kadence uvnitř pm.csv neodpovídá složce.')
                if not MODE.fullmatch(m or '') or t is None or y is None or err is None or err<=0:
                    result['skipped']+=1;continue
                flags=(r.get('flags') or '').strip()
                if flags=='[]': flags=''
                freq=number(r.get('f_reference_d_inv') or r.get('frequency_d_inv'))
                g=groups[m]
                if freq is not None: g['freqs'].add(freq)
                g['points'].append([t,y,err,flags])
        for m,g in sorted(groups.items(),key=lambda it:int(it[0][1:])):
            pts=sorted(g['points'],key=lambda p:p[0]);freqs=g['freqs']
            result['modes'].append({'mode':m,'frequency':next(iter(freqs)) if len(freqs)==1 else None,'points':pts,
               'flagged':sum(bool(p[3]) for p in pts),'median_error':statistics.median(p[2] for p in pts)})
        if not result['modes']: raise ValueError('V pm.csv nejsou platné body se zpožděním a kladnou chybou.')
        if not e.side('reference.json').is_file(): raise ValueError('Chybí reference.json.')
        try:      # násobky a součty frekvencí (nejsou nezávislé pulsace) – jen informace pro výběr módů
            import kombinace
            ref=json.loads(e.side('reference.json').read_text(encoding='utf-8-sig'))
            freqs={m.get('mode'):number(m.get('frequency_d_inv')) for m in (ref or {}).get('modes',[]) if m.get('mode')}
            labels=kombinace.label_modes(freqs,kombinace.TOLERANCE)
            import styl_grafu
            show=styl_grafu.current().app_warnings      # vypnutelná upozornění (Nastavení grafů)
            for m in result['modes']: m['combination']=labels.get(m['mode'],'') if show else ''
        except (OSError, ValueError, ImportError): pass
        if not e.side('exports_state.json').is_file(): raise ValueError('Chybí exports_state.json.')
        st=json.loads(e.side('exports_state.json').read_text(encoding='utf-8-sig'))
        if not isinstance(st,dict) or st.get('state') not in ('completed','needs_attention'):
            raise ValueError('PM export není dokončený.')
        if st.get('state')=='needs_attention': result['note']='Zdrojový export je označen ke kontrole (needs_attention).'
    except (OSError, ValueError, csv.Error) as exc: result['fit_problem']=str(exc)
    return result

class Review:
    def __init__(self,root,out,items,union=None,*,extend=False,expand_all=False,copy_graphs=False):
        self.root,self.out,self.items=root,out,items
        self.union=union
        self.extend=extend
        self.expand_all=expand_all
        self.show_additions=extend or any(e.additional for e in items.values())
        self.extra_exports=False  # One authoritative list, including added cadences.
        self.lock=threading.RLock()
        self.snaps=out/'kandidati';self.copy_graphs=copy_graphs
        if copy_graphs:self.snaps.mkdir(exist_ok=True)
        self.db=sqlite3.connect(out/'revize.sqlite3',check_same_thread=False)
        self.db.row_factory=sqlite3.Row
        with self.db:
            self.db.execute('CREATE TABLE IF NOT EXISTS meta (k TEXT PRIMARY KEY,v TEXT NOT NULL)')
            self.db.execute('CREATE TABLE IF NOT EXISTS reviews (id TEXT PRIMARY KEY,tic TEXT,cad TEXT,sec REAL,status TEXT,modes TEXT,reason TEXT,note TEXT,stamp TEXT,fit_problem TEXT,updated TEXT,rev INTEGER,snapshot TEXT)')
            self.db.execute('CREATE TABLE IF NOT EXISTS cleanup (name TEXT PRIMARY KEY)')
            scope=check_scope(self.db,root,union,require_existing=extend)
            self.meta('root',str(root))
            self.meta('scope',scope)
            if expand_all:self.meta('all_pm_candidates','1')
        self.records={r['id']:dict(r) for r in self.db.execute('SELECT * FROM reviews')}
        for k,r in self.records.items():
            if k not in items:
                if union is not None:raise ValueError('V databázi je záznam mimo sjednocený výběr. Použij nový --out.')
                e=Entry(r['tic'],r['cad'],r['sec'],conflict='Původní zdroj nebyl při spuštění nalezen.')
                e.stamp=e.signature();items[k]=e
        self.order=sorted(items,key=lambda k:(int(items[k].tic[4:]),items[k].sec))
        if union is not None:
            atomic(out/'sjednoceni.json',json.dumps(union,ensure_ascii=False,allow_nan=False,indent=2).encode())
        self.export();self.clean()
    def getmeta(self,k):
        row=self.db.execute('SELECT v FROM meta WHERE k=?',(k,)).fetchone()
        return row[0] if row else ''
    def meta(self,k,v):self.db.execute('INSERT OR REPLACE INTO meta VALUES(?,?)',(k,v))
    def need(self,k):
        if not isinstance(k,str) or k not in self.items: raise Problem('Neznámý TIC / kadence.',404)
        return self.items[k]
    def row(self,k):
        e=self.items[k]; r=self.records.get(k,{})
        modes=json.loads(r['modes']) if r else []
        stale=bool(r and r['status']!='new' and e.stamp!=r['stamp'])
        status=r.get('status','new')
        reason=r.get('reason','');ready=(status=='candidate' and not stale and not r['fit_problem']
                                          and len(modes)>=2 and reason not in ('pb2','one'))
        return {'id':k,'tic':e.tic,'cadence':e.cadence,'cadence_s':e.sec,'legacy':e.legacy,'state':status,
                'stale':stale,'modes':modes,'ready':ready,'revision':r.get('rev',0),
                'additional':e.additional,
                'reason':reason,'note':r.get('note',''),'updated':r.get('updated',''),
                'mode_conflict':e.mode_conflict,'previous_pb2':e.previous_pb2,
                'source_count':len({x['source_id'] for x in e.origins})}
    def catalog(self):
        with self.lock:return {'items':[self.row(k) for k in self.order],'last':self.getmeta('last'),
                                'out':str(self.out),'reasons':FLAGS,'labels':LABEL,
                                'extend_cadences':self.extend,'show_additions':self.show_additions,
                                'expand_all':self.expand_all,'show_extra_exports':self.extra_exports and not self.expand_all,
                                'union':{k:self.union[k] for k in ('counts','sources')} if self.union else None}
    def update_stamp(self,e):
        sig=e.signature();old=e.stamp;e.stamp=sig
        return sig!=old
    def inspect(self,k):
        with self.lock:
            e=self.need(k)
            if self.update_stamp(e) and k in self.records:self.export()
            sig=e.stamp;data=detail_data(e)
            if e.signature()!=sig:raise Problem('Vstup se během načítání změnil. Otevři graf znovu.',409)
            r=self.records.get(k,{})
            with self.db:self.meta('last',k)
            return {**data,'entry':self.row(k),'stamp':sig,'has_png':bool((e.view and e.view.is_file()) or (e.png and e.png.is_file())),
                    'saved_png':bool(r.get('snapshot') and (self.snaps/r['snapshot']).is_file()),
                    'origins':[{a:b for a,b in o.items() if a!='original_row'} for o in e.origins]}
    def image(self,k,saved=False):
        with self.lock:
            e=self.need(k);r=self.records.get(k,{})
            p=self.snaps/r['snapshot'] if saved and r.get('snapshot') else (None if saved else e.view if e.view and e.view.is_file() else e.png)
            if not p or not p.is_file():raise Problem('PNG není k dispozici.',404)
            data=p.read_bytes()
            if not data.startswith(PNG):raise Problem('Soubor není platný PNG.',422)
            return data
    def clean(self):
        for row in list(self.db.execute('SELECT name FROM cleanup')):
            name=row[0]
            if not SNAP.fullmatch(name):continue
            p=self.snaps/name
            if p.is_symlink(): continue
            if p.is_file() and hashlib.sha256(p.read_bytes()).hexdigest()!=name[-68:-4]:continue
            if not self.db.execute('SELECT 1 FROM reviews WHERE snapshot=?',(name,)).fetchone():p.unlink(missing_ok=True)
            with self.db:self.db.execute('DELETE FROM cleanup WHERE name=?',(name,))
    def save(self,body):
        with self.lock:
            k=body.get('id');e=self.need(k);old=self.records.get(k,{})
            st=body.get('state');reason=body.get('reason','');note=body.get('note','');modes=body.get('modes')
            if st not in LABEL or reason not in FLAGS or not isinstance(note,str) or len(note)>2000:
                raise Problem('Neplatný stav, důvod nebo příliš dlouhá poznámka.')
            if not isinstance(modes,list) or any(not isinstance(m,str) or not MODE.fullmatch(m) for m in modes) or len(set(modes))!=len(modes):
                raise Problem('Neplatný seznam módů.')
            if body.get('revision')!=old.get('rev',0):raise Problem('Rozhodnutí bylo změněno v jiné kartě. Obnov stránku.',409)
            d=self.inspect(k)
            if body.get('stamp')!=d['stamp']:raise Problem('Vstupy se změnily. Obnov zobrazení před uložením.',409)
            if st in ('candidate','none') and not (d['modes'] or d['has_png'] or d['saved_png']):raise Problem('Chybí zobrazitelné podklady. Lze uložit stav K prověření.')
            if st=='new':modes,reason,note=[],'',''
            if st=='none':modes=[]
            # Resolve the user's default at confirmation, then persist explicit
            # names. A future PM export must not silently add newly found modes.
            if st=='candidate' and not modes:modes=[x['mode'] for x in d['modes']]
            if set(modes)-{x['mode'] for x in d['modes']}:raise Problem('Zvolený mód v tomto PM výsledku nemá platná měření.')
            if self.union is not None and st=='candidate' and (len(modes)<2 or d['fit_problem'] or reason in ('pb2','one')):
                raise Problem('Pro kandidáta musí být k dispozici alespoň dva zvolené módy a úplné PM podklady. Prázdný výběr znamená všechny dostupné módy. Nejasné případy ulož K prověření.')
            modes=sorted(modes,key=lambda m:int(m[1:]));name=''
            if self.copy_graphs and st=='candidate' and d['has_png']:
                raw=self.image(k);sha=hashlib.sha256(raw).hexdigest()
                name=f'{e.tic}__{secstr(e.sec)}s__{sha}.png';p=self.snaps/name
                if p.is_symlink():raise Problem('Ve složce kopií je neočekávaný odkaz.',409)
                if not p.exists():atomic(p,raw)
                elif hashlib.sha256(p.read_bytes()).hexdigest()!=sha:raise Problem('Uložená kopie byla změněna mimo prohlížeč.',409)
            elif st=='candidate' and d['saved_png']:name=old['snapshot']
            if e.signature()!=d['stamp']:raise Problem('Zdroj se během zápisu změnil; načti jej znovu.',409)
            r=dict(id=k,tic=e.tic,cad=e.cadence,sec=e.sec,status=st,modes=json.dumps(modes),reason=reason,note=note.strip(),
                   stamp=d['stamp'],fit_problem=d['fit_problem'],updated=utc(),rev=old.get('rev',0)+1,snapshot=name)
            with self.db:
                self.db.execute('INSERT OR REPLACE INTO reviews VALUES(:id,:tic,:cad,:sec,:status,:modes,:reason,:note,:stamp,:fit_problem,:updated,:rev,:snapshot)',r)
                if old.get('snapshot') and old['snapshot']!=name:self.db.execute('INSERT OR IGNORE INTO cleanup VALUES(?)',(old['snapshot'],))
            self.records[k]=r;warn=''
            try:self.export();self.clean()
            except OSError as ex:warn='Rozhodnutí je v databázi, ale export se nepodařil. Před použitím CSV restartuj program: '+str(ex)
            return {'item':self.row(k),'warning':warn}
    def export(self,full=False):
        allrows=[];fit=[];added=[]
        for k in self.order:
            e=self.items[k];r=self.records.get(k,{})
            if r.get('status')=='candidate':self.update_stamp(e)
            o=self.row(k);ms=';'.join(o['modes'])
            base={'tic':e.tic,'cadence':e.cadence,'cadence_s':secstr(e.sec),'pm_support_modes':ms}
            if full:allrows.append(dict(base,stav=LABEL[o['state']],drive_vybran=int(e.legacy),zmena_podkladu=int(o['stale']),
                           pro_fit=int(o['ready']),duvod=FLAGS[o['reason']] if o['reason'] else '',poznamka=o['note'],
                           cas_utc=o['updated'],slozka_vysledku=str(e.folder or ''),kopie_png=str(self.snaps/r['snapshot']) if r.get('snapshot') else '',
                           zdrojove_seznamy=' | '.join(dict.fromkeys(x['file'] for x in e.origins)),
                           drivejsi_volby=' | '.join(x['file']+': '+(';'.join(x['modes']) or 'neuvedeny') for x in e.origins),
                           rozpor_starych_modu=int(e.mode_conflict),stary_priznak_pb2=int(e.previous_pb2)))
            if o['ready']:
                fit.append(base)
                if e.additional:added.append(base)
        cols=['tic','cadence','cadence_s','pm_support_modes']
        # The fitter needs only this persistent list. The full report is on demand.
        atomic(self.out/'kandidati_pro_fit.csv',csvdata(fit,cols))
        if self.extra_exports:
            tics={r['tic'] for r in added}
            atomic(self.out/CSV_EXPORTS['/csv/added'],csvdata(added,cols))
            atomic(self.out/CSV_EXPORTS['/csv/added-tic'],csvdata((r for r in fit if r['tic'] in tics),cols))
        if full:return csvdata(allrows,cols+['stav','drive_vybran','zmena_podkladu','pro_fit','duvod','poznamka','cas_utc','slozka_vysledku','kopie_png','zdrojove_seznamy','drivejsi_volby','rozpor_starych_modu','stary_priznak_pb2'])

HTML=r'''<!doctype html><html lang="cs"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>Revize PM · TESS</title>
<style>
:root{--ink:#152c39;--muted:#536873;--border:#cad6d8;--teal:#106252;--paper:#fff;--bg:#f0f4f3;--soft:#e5f1ee;--amber:#8a5d17;color-scheme:light}*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);font:15px/1.42 system-ui,sans-serif}header{background:#143747;color:white;padding:15px clamp(14px,4vw,60px)}header>div,.wrap{max-width:1540px;margin:auto}.line,.row,nav,.legend{display:flex;align-items:center;gap:9px;flex-wrap:wrap}.line{justify-content:space-between}h1,h2,h3,p{margin:0}h1{font-size:23px;letter-spacing:-.025em}header p{color:#cce1df;font-size:13px}#counts{font-size:14px}.wrap{padding:14px clamp(10px,2vw,32px) 26px}.bar,.card{background:white;border:1px solid var(--border);border-radius:10px}.bar{padding:11px 14px;display:flex;gap:10px 15px;align-items:end;flex-wrap:wrap;margin-bottom:12px}label.field{display:grid;gap:3px;font-size:12px;color:var(--muted)}select,input,button,textarea{font:inherit;color:var(--ink)}select,input[type=search],button,textarea{border:1px solid #acbdc2;border-radius:6px;background:white;padding:6px 9px;min-height:34px}input[type=checkbox]{accent-color:var(--teal)}button{cursor:pointer}button:disabled{opacity:.45;cursor:default}button:focus-visible,input:focus-visible,select:focus-visible,textarea:focus-visible,a:focus-visible{outline:3px solid #319a94;outline-offset:2px}#search{width:150px}#pos{font-variant-numeric:tabular-nums;color:var(--muted);font-size:13px}#layout{display:grid;grid-template-columns:minmax(0,1fr) minmax(295px,365px);align-items:start;gap:12px}.card{padding:13px 16px;min-width:0}h2{font-size:21px}h3{font-size:16px}.sub,.small,small,summary{color:var(--muted);font-size:13px}.sub{margin:3px 0 12px}.pill, .modeLabel{font-size:13px;font-weight:620;white-space:nowrap}.pill{background:var(--soft);border-radius:15px;color:var(--teal);padding:4px 10px}.switch{margin:10px 0}.switch button[aria-pressed=true]{background:#244b5b;color:white}.switch label,.side label,.checks{font-size:13px}.chart{border:1px solid #dce4e5;border-radius:6px;overflow:hidden}.chart svg{width:100%;height:auto;display:block;min-height:210px}.emptyChart{padding:38px 15px;text-align:center;color:var(--muted)}#orig img{max-width:100%;height:auto;display:block;margin:5px auto}#orig a,a{color:#09616e}.legend{gap:5px 12px;margin:8px 0}.series{border:0;padding:3px 6px;min-height:26px;font-size:13px;border-radius:4px;background:#eef3f3}.series[aria-pressed=false]{opacity:.55;text-decoration:line-through}.dot{display:inline-block;width:10px;height:10px;border-radius:50%;margin-right:5px}.combo{color:var(--amber);font-size:12px;font-weight:600;white-space:nowrap}#multiples{background:#fdf3dc;border:1px solid #d9a441;color:#6b4310;font-weight:600}#multiples[hidden]{display:none}.side{display:grid;gap:12px}.side .card{display:grid;gap:9px}.modeRow{display:grid;grid-template-columns:1fr auto;gap:8px;align-items:center;border-top:1px solid #e0e7e8;padding:6px 0}.modeRow label{cursor:pointer}.modeRow small{white-space:nowrap}.modeRow:first-child{border-top:none}.modeRow input{width:16px;height:16px;vertical-align:middle}.act{display:grid;grid-template-columns:1fr 1fr;gap:7px}.act button{font-weight:600}.act .yes{grid-column:1/-1;background:var(--teal);color:white;border-color:var(--teal)}.act .maybe{color:#684409;background:#fff4dc;border-color:#d7bc88}.actionsNote{font-size:12px;color:var(--muted)}textarea{resize:vertical;width:100%;min-height:51px}.notice{background:#fff5df;color:#6f4d16;padding:7px 10px;border-radius:6px;font-size:13px;margin:7px 0}.notice:empty{display:none}.notice.bad{background:#fcedeb;color:#902f33}#msg{min-height:21px;font-size:14px;margin:8px 2px;color:#0a6152}#msg.bad{color:#a02c34}.quiet{font-size:12px;color:var(--muted)}#empty{padding:28px}footer{margin-top:13px;color:var(--muted);font-size:13px;overflow-wrap:anywhere}details>summary{cursor:pointer}details p{padding-top:6px}.links{display:flex;gap:14px;flex-wrap:wrap}.mini{font-size:12px;min-height:25px;padding:2px 8px}header progress{max-width:150px;height:7px;accent-color:#80cec1}kbd{font:600 12px ui-monospace,monospace;border:1px solid #bac9c8;padding:1px 4px;border-radius:4px}#plot *{font-family:system-ui,sans-serif}[hidden]{display:none!important}
@media(max-width:920px){#layout{grid-template-columns:minmax(0,1fr) 290px}.card{padding:11px}}@media(max-width:760px){#layout{grid-template-columns:1fr}.bar{gap:6px}.side{grid-template-columns:1fr}header{padding:10px 14px}h1{font-size:21px}#search{width:120px}#chartCard{order:0}#counts{font-size:12px}}
.origins{border-top:1px solid var(--border);margin-top:14px;padding-top:12px;overflow-x:auto}.origins table{width:100%;border-collapse:collapse;font-size:13px;margin:8px 0}.origins td,.origins th{padding:7px 8px;text-align:left;vertical-align:top;border-bottom:1px solid #dce4e5;overflow-wrap:anywhere}.origins th{color:var(--muted);font-weight:600}.origins td:first-child{max-width:290px}.origins small{display:block}
</style></head><body>
<header><div class="line"><div><h1 id="heading">Revize časových zpoždění</h1><p>TESS · ruční třídění PM podle objektu a kadence</p></div><div><div id="counts"></div><progress id="progress" max="1" value="0" aria-label="Průběh revize"></progress></div></div></header>
<div class="wrap"><p id="scopeInfo" class="sub" hidden></p><nav class="bar" aria-label="Fronta grafů">
<label class="field">Fronta<select id="queue"><option value="legacy_new">Dříve vybraní · neposouzení</option><option value="new">Všechny neposouzené</option><option value="check">K prověření</option><option value="wait">Kandidáti mimo seznam pro fit</option><option value="ready">Vybraní pro fit</option><option value="changed">Změněné podklady</option><option value="old">Celý dřívější výběr</option><option value="none">Bez průkazu</option><option value="all">Celý přehled</option></select></label>
<label class="field">Kadence<select id="cad"><option value="">Všechny kadence</option></select></label>
<label class="field">Najít TIC<input id="search" type="search" placeholder="např. 279613634" autocomplete="off"></label>
<div class="row"><button id="prev" title="Předchozí (←)">←</button><span id="pos">—</span><button id="next" title="Další (→)">→</button></div>
<button id="lastSave" class="mini" type="button" disabled title="Otevřít naposledy uložené hodnocení k opravě">↶ Poslední zápis</button><label class="checks"><input id="auto" type="checkbox" checked> Po uložení další</label></nav>
<p id="msg" role="status" aria-live="polite">Načítám přehled…</p>
<div id="empty" class="card" hidden><h3>Tato fronta je prázdná.</h3><p id="emptyNote">Vyber jinou frontu nebo kadenci, případně zruš vyhledávání TIC.</p></div>
<div id="layout" hidden><section class="card" id="chartCard">
<div class="line"><h2 id="star"></h2><span id="status" class="pill"></span></div><p class="sub" id="meta"></p>
<div id="siblings" class="row small" aria-label="Další kadence tohoto TIC"></div><div class="switch row"><button id="tabDelay" aria-pressed="true">Společné zpoždění</button><button id="tabPng" aria-pressed="false">Původní PM graf</button></div>
<div id="multiples" class="notice" hidden></div><div id="hint" class="notice"></div>
<div id="delays"><div id="legend" class="legend"></div><div id="plot" class="chart"></div>
<div class="row"><label class="checks"><input id="center" type="checkbox"> Odečíst medián každého módu (jen v grafu)</label></div>
<p class="quiet">Kliknutí na název módu nad grafem přepíná viditelnost. Úsečky jsou formální chyby z PM; křížek označuje příznak kvality. Body nejsou spojeny přes mezery.</p></div>
<div id="orig" hidden><a id="fullPng" target="_blank" rel="noopener">Otevřít obrázek v plném rozlišení ↗</a><img id="pic" alt="Původní PM graf jednotlivých módů včetně amplitud" loading="lazy"></div>
<section id="origins" class="origins" hidden><h3>Výskyty ve starších seznamech</h3><div id="sourceWarning" class="notice"></div><table><thead><tr><th>Seznam</th><th>Dřívější módy</th><th>Původ</th></tr></thead><tbody id="sourceRows"></tbody></table><p class="quiet">Tyto údaje slouží k porovnání. Nový výběr se ukládá až tlačítkem K, P nebo B. Označení F1–F5 porovnej s aktuálními frekvencemi vpravo.</p></section>
</section><aside class="side">
<section class="card"><div class="line"><h3>Módy pro společný fit</h3><span class="small" id="numModes"></span></div><p class="small">Nic nezaškrtneš: K použije všechny dostupné módy. Zaškrtneš některé: K použije jen vybrané.</p><div id="modes"></div>
<div class="row"><button class="mini" id="showMarked">Ukázat módy pro fit</button><button class="mini" id="showAll">Ukázat všechny</button></div>
<p class="small" id="eligible"></p></section>
<section class="card"><h3>Rozhodnutí</h3>
<label class="field">Důvod (volitelný)<select id="reason"></select></label>
<label class="field">Poznámka<textarea id="note" rows="2" maxlength="2000" placeholder="Např. F2 má velký rozptyl; ostatní mají maxima ve stejných časech."></textarea></label>
<div class="act"><button class="yes" id="K">K · Kandidát</button><button class="maybe" id="P">P · K prověření</button><button id="B">B · Bez průkazu</button></div>
<div class="line"><span class="actionsNote">Uloží stav, módy i poznámku.</span><button class="mini" id="reset">Zrušit hodnocení</button></div></section>
</aside></div><footer><div class="links"><a href="/csv/all" download="prehled.csv">Celá revize (CSV)</a><a href="/csv/fit" download="kandidati_pro_fit.csv">Seznam pro orbitální fit (CSV)</a><a id="addedCSV" href="/csv/added" download="doplnene_kadence_pro_fit.csv" hidden>Jen doplněné kadence (CSV)</a><a id="addedTicCSV" href="/csv/added-tic" download="doplnene_tic_pro_fit.csv" hidden>Kadence doplněných TIC pro společný fit (CSV)</a></div>
<details><summary>Jak rozhodovat a jak pokračovat</summary><p>Hledej shodný průběh zpoždění v sekundách u nezávislých módů: stejné časy maxim a minim a srovnatelný rozsah vzhledem k chybám. Jeden použitelný mód, dvě skupiny v protifázi nebo nejasný trend odlož k prověření. „Bez průkazu“ neznamená, že hvězda nemá průvodce. V původním PM grafu zkontroluj i amplitudy a mezery.</p><p><kbd>1</kbd>–<kbd>9</kbd> přepíná F1–F9 pro fit, šipky pouze listují. Změny potvrď jedním z tlačítek K, P, B. Výběr módů platí jen pro právě zobrazenou kadenci; u jiné porovnej jejich frekvence. Po restartu spusť stejný příkaz; výsledky jsou v <strong id="out"></strong>.</p></details></footer></div>
<script nonce="__NONCE__">
'use strict';
const $=id=>document.getElementById(id), color=['#245a9a','#b54d16','#00825e','#a2467b','#664c9c','#007e91','#8e6318','#af3140','#294f67'];
let cat,rows=[],lookup=new Map(),subset=[],cur='',det=null,marked=new Set(),shown=new Set(),dirty=false,loading=false,saving=false,serial=0,oldPNG='',prefKey='',activeTab='delay';
function fmt(x,n){return x==null?'—':Number(x).toLocaleString('cs-CZ',{maximumFractionDigits:n});}
function says(s,b=false){$('msg').textContent=s;$('msg').classList.toggle('bad',b);}
function option(node,val,txt){const o=document.createElement('option');o.value=val;o.textContent=txt;node.append(o);}
function prefs(){try{return JSON.parse(localStorage.getItem(prefKey)||'{}')}catch(_){return {}}}
function remember(){try{localStorage.setItem(prefKey,JSON.stringify({queue:$('queue').value,cad:$('cad').value,auto:$('auto').checked}))}catch(_){}}
async function api(url,payload){const opts={cache:'no-store'};if(payload){opts.method='POST';opts.headers={'Content-Type':'application/json','X-Revize':'__TOKEN__'};opts.body=JSON.stringify(payload);}
 const r=await fetch(url,opts);const v=await r.json();if(!r.ok)throw Error(v.error||('HTTP '+r.status));return v;}
function filter(){
 const q=$('queue').value,c=$('cad').value,needle=$('search').value.toLowerCase().replace(/tic[_ ]*/g,'').trim();
 subset=rows.filter(r=>(!c||String(r.cadence_s)===c)&&(!needle||r.tic.slice(4).includes(needle))&&
 (q==='all'||q==='old'&&r.legacy||q==='legacy_new'&&r.legacy&&(r.state==='new'||r.stale)||q==='new'&&(r.state==='new'||r.stale)||
 q==='additional_new'&&r.additional&&(r.state==='new'||r.stale)||q==='changed'&&r.stale||q==='check'&&r.state==='check'||q==='none'&&r.state==='none'||q==='wait'&&r.state==='candidate'&&!r.ready||q==='ready'&&r.ready||q==='conflicts'&&r.mode_conflict||q==='pb2'&&r.previous_pb2));
 $('emptyNote').textContent=q==='additional_new'&&!c&&!needle?(cat.expand_all?'Žádná další neposouzená položka s hotovými PM daty. Pro úpravu dřívější volby přepni na Vybraní pro fit.':rows.some(r=>r.additional)?'Všechny nalezené další kadence už mají rozhodnutí. Zobrazíš je v celém sjednoceném výběru.':'U dříve schválených hvězd nebyly nalezeny další kadence s tabulkou PM.'):'Vyber jinou frontu nebo kadenci, případně zruš vyhledávání TIC.';
 const done=rows.filter(r=>r.state!=='new'&&!r.stale).length, ready=rows.filter(r=>r.ready).length;
 $('counts').textContent=done+' / '+rows.length+' posouzeno · '+ready+' pro fit';$('progress').max=Math.max(1,rows.length);$('progress').value=done;position();}
function position(){const j=subset.findIndex(r=>r.id===cur);$('pos').textContent=subset.length?(j<0?'—':j+1)+' / '+subset.length:'0 / 0';
 $('prev').disabled=loading||saving||j<=0;$('next').disabled=loading||saving||j<0||j>=subset.length-1;}
function guard(){return !dirty||confirm('Neuložený výběr módů nebo poznámka. Zahodit změny a přejít dál?');}
function markDirty(){dirty=true;says('Rozepsaná změna – ulož ji pomocí K, P nebo B.');syncPick();}
function localRow(r){const dest=lookup.get(r.id);if(dest)Object.assign(dest,r);}
let freePlace=null;
// Další hvězda: stránka zůstane posunutá stejně, i když se obsah mezitím vymění.
function keepPlace(){freePlace?.();const y=window.scrollY;let live=true;document.body.style.minHeight=document.body.scrollHeight+'px';
 const put=()=>{if(live)window.scrollTo(0,y);},stop=()=>{if(!live)return;live=false;document.body.style.minHeight='';$('pic').removeEventListener('load',put);for(const e of ['wheel','touchmove','pointerdown','keydown'])window.removeEventListener(e,stop);};
 freePlace=stop;setTimeout(stop,15000);$('pic').addEventListener('load',put);for(const e of ['wheel','touchmove','pointerdown','keydown'])window.addEventListener(e,stop,{passive:true});
 return()=>{put();setTimeout(stop,4000);};}
async function load(id){
 const stay=id&&!$('layout').hidden?keepPlace():null;
 const seq=++serial;det=null;dirty=false;cur=id||'';loading=!!id;position();
 $('layout').hidden=true;$('empty').hidden=!!id;
 if(!id){loading=false;return;}
 try{const d=await api('/api/item?id='+encodeURIComponent(id));if(seq!==serial)return;localRow(d.entry);det=d;marked=new Set(d.entry.stale?[]:d.entry.modes.filter(m=>d.modes.some(z=>z.mode===m)));shown=new Set(d.modes.map(m=>m.mode));$('reason').value=d.entry.reason;$('note').value=d.entry.note;
 $('star').textContent=d.entry.tic.replace('_',' ')+' / '+d.entry.cadence;$('status').textContent=cat.labels[d.entry.state]+(d.entry.stale?' · zastaralé':'');
 $('meta').textContent=(d.entry.additional?(cat.expand_all?'Mimo původní seznamy · ':'Doplněná kadence · '):cat.union?'Výskyt v '+d.entry.source_count+' seznamech · ':d.entry.legacy?'V dřívějším ručním výběru · ':'')+d.modes.length+' módů s měřením'+(d.entry.updated?' · Poslední zápis '+d.entry.updated.replace('T',' ').slice(0,16)+' UTC':'');
 const mult=d.modes.filter(m=>m.combination).map(m=>m.mode+' ≈ '+m.combination);$('multiples').hidden=!mult.length;
 $('multiples').textContent=mult.length?'Násobky a součty frekvencí: '+mult.join(', ')+'. Pravděpodobně to nejsou nezávislé pulsace, shodu módů samy nepotvrzují.':'';
 $('hint').textContent=[d.entry.stale?'Podklady se změnily. Vyber módy znovu; označení F1, F2… teď může patřit jiným frekvencím. Dříve: '+(d.entry.modes.join(', ')||'žádné')+'.':'',d.fit_problem,d.note,d.skipped?'Nezobrazené neplatné řádky PM: '+d.skipped+'.':''].filter(Boolean).join(' ');
 const siblings=$('siblings');siblings.replaceChildren();for(const rr of rows.filter(z=>z.tic===d.entry.tic&&z.id!==id)){
 if(!siblings.childNodes.length)siblings.append('Další kadence tohoto TIC: ');const b=document.createElement('button');b.className='mini';b.textContent=rr.cadence+(rr.additional&&rr.state==='new'?' · nová':'');b.onclick=()=>openExact(rr.id);siblings.append(b);}
 $('layout').hidden=false;const tab=(activeTab==='png'&&(d.has_png||d.saved_png))||(!d.modes.length&&(d.has_png||d.saved_png))?'png':'delay';switchTab(tab);
 $('reset').disabled=d.entry.state==='new';$('K').disabled=$('B').disabled=!d.modes.length&&!d.has_png&&!d.saved_png;$('P').disabled=false;
 $('K').textContent=cat.expand_all?(d.entry.state==='candidate'?'K · Uložit výběr módů':'K · Přidat do seznamu pro fit'):d.entry.additional&&d.entry.state!=='candidate'?'K · Přidat kadenci do fitu':'K · Kandidát';
 drawOrigins();drawControls();paint();syncPick();filter();
 }catch(e){if(seq===serial)says('Nelze načíst měření: '+e.message,true);}
 finally{stay?.();if(seq===serial){loading=false;position();}}}
function switchTab(which){if(!det)return;activeTab=which;
 const a=which==='delay';$('delays').hidden=!a;$('orig').hidden=a;
 $('tabDelay').setAttribute('aria-pressed',String(a));$('tabPng').setAttribute('aria-pressed',String(!a));$('tabPng').disabled=!det.has_png&&!det.saved_png;
 if(!a){const url='/image?id='+encodeURIComponent(cur)+(det.has_png?'':'&saved=1')+'&v='+det.stamp;
 $('fullPng').href=url;$('fullPng').textContent=det.has_png?'Otevřít původní PM graf v plném rozlišení ↗':'Otevřít archivní kopii PNG ↗';
 if(oldPNG!==url){$('pic').src=url;oldPNG=url;}}}
function drawOrigins(){const origins=det.origins||[];$('origins').hidden=!origins.length;$('sourceRows').replaceChildren();
 $('sourceWarning').textContent=[det.entry.mode_conflict?'Starší seznamy obsahují rozdílné množiny módů.':'',det.entry.previous_pb2?'V automatickém třídění byl příznak possible_pb2. Při nové revizi zkontroluj případné dvě skupiny v protifázi.':''].filter(Boolean).join(' ');
 for(const o of origins){const tr=document.createElement('tr'),f=document.createElement('td'),m=document.createElement('td'),kind=document.createElement('td');f.textContent=o.file;
 const src=cat.union?.sources[o.source_id];if(src&&src.duplicate_of!=null){const small=document.createElement('small');small.textContent='Totožná kopie '+cat.union.sources[src.duplicate_of].name;f.append(small);}
 m.textContent=o.modes.length?o.modes.join(', '):'Neuvedeny';kind.textContent=o.kind+(o.possible_pb2?' · possible_pb2':'');tr.append(f,m,kind);$('sourceRows').append(tr);}}
function effectiveModes(){return marked.size?[...marked]:(det?.modes||[]).map(x=>x.mode);}
function syncPick(){if(!det)return;const chosen=effectiveModes(),count=chosen.length;$('numModes').textContent=!marked.size&&count?'Všechny ('+count+')':count+' / '+det.modes.length;
 const problem=det.fit_problem?'Chybí úplné podklady pro seznam fitů.':$('reason').value==='pb2'?'Protifáze: ponech k samostatnému prověření.':$('reason').value==='one'?'Označen jediný přesvědčivý mód: mimo export.':count<2?'Pro export musí být zvoleny alespoň dva nezávislé souhlasné módy.':(!marked.size?'Po stisku K se použijí všechny dostupné módy: ':'Po stisku K se použijí vybrané módy: ')+chosen.sort((a,b)=>+a.slice(1)-+b.slice(1)).join(', ')+'.';
 $('eligible').textContent=problem;$('showMarked').disabled=!count;
 if(cat.union)$('K').disabled=!!det.fit_problem||count<2||['pb2','one'].includes($('reason').value);}
function drawControls(){if(!det)return;const wrap=$('modes'),legend=$('legend');wrap.replaceChildren();legend.replaceChildren();
 for(const [i,s] of det.modes.entries()){const hue=color[i%color.length], name=s.mode, row=document.createElement('div');row.className='modeRow';
 const lab=document.createElement('label'),check=document.createElement('input');check.type='checkbox';check.checked=marked.has(name);check.dataset.mode=name;check.addEventListener('change',()=>{if(check.checked)marked.add(name);else marked.delete(name);markDirty();});
 const dot=document.createElement('span');dot.className='dot';dot.style.background=hue;lab.append(check,' ',dot, name,' · '+fmt(s.frequency,6)+' d⁻¹');const stats=document.createElement('small');stats.textContent=s.points.length+' b. · σ '+fmt(s.median_error,1)+' s';
 if(s.combination){const c=document.createElement('span');c.className='combo';c.textContent=' ≈ '+s.combination;c.title='Násobek jiné frekvence nebo součet dvou jiných: nese jejich fázi, pravděpodobně to není nezávislá pulsace (do shody módů se nepočítá).';lab.append(c);}
 stats.title='Počet zobrazených bodů; medián formální chyby; body s příznakem: '+s.flagged;row.append(lab,stats);wrap.append(row);
 const button=document.createElement('button');button.className='series';button.setAttribute('aria-pressed',String(shown.has(name)));button.title='Zobrazit / skrýt '+name+' (beze změny výběru do fitu)';
 button.append(dot.cloneNode(false),name+(s.combination?' ≈ '+s.combination:''));if(s.combination)button.classList.add('combo');button.onclick=()=>{if(shown.has(name))shown.delete(name);else shown.add(name);drawControls();paint();};legend.append(button);}
 if(!det.modes.length)wrap.textContent='Módy bez tabulky nelze označit.';}
function paint(){if(!det)return;const target=$('plot');target.replaceChildren();
 const ss=det.modes.map((s,i)=>({s,i})).filter(o=>shown.has(o.s.mode));
 if(!ss.length){const p=document.createElement('p');p.className='emptyChart';p.textContent=det.modes.length?'Všechny křivky jsou skryté. Klikni na název módu.':'Pro tento záznam není tabulka měření.';target.append(p);return;}
 const center=$('center').checked,ns='http://www.w3.org/2000/svg',W=815,H=352,L=70,R=18,T=14,B=49;
 function S(n,attrs,parent,txt){const e=document.createElementNS(ns,n);for(const [k,v] of Object.entries(attrs||{}))e.setAttribute(k,v);if(txt!=null)e.textContent=txt;if(parent)parent.append(e);return e;}
 const svg=S('svg',{viewBox:'0 0 '+W+' '+H,role:'img','aria-label':'Časová zpoždění jednotlivých módů s formálními chybami v sekundách proti BTJD'},target);
 let xmin=Infinity,xmax=-Infinity,ymin=Infinity,ymax=-Infinity;const V=[];
 for(const {s,i} of ss){let shift=0;if(center){const y=s.points.map(p=>p[1]).sort((a,b)=>a-b);shift=(y[(y.length-1)>>1]+y[y.length>>1])/2;}
 for(const [x,raw,err,flag] of s.points){const y=raw-shift;xmin=Math.min(xmin,x);xmax=Math.max(xmax,x);ymin=Math.min(ymin,y-err);ymax=Math.max(ymax,y+err);V.push({x,y,raw,err,flag,mode:s.mode,i});}}
 const dx=(xmax-xmin||2)*.035,dy=(ymax-ymin||2)*.07;xmin-=dx;xmax+=dx;ymin-=dy;ymax+=dy;
 const X=x=>L+(x-xmin)/(xmax-xmin)*(W-L-R),Y=y=>T+(ymax-y)/(ymax-ymin)*(H-T-B);
 const line=(x1,y1,x2,y2,c,width,par=svg)=>S('line',{x1,y1,x2,y2,stroke:c,'stroke-width':width},par);
 function ticks(a,b,n){const raw=(b-a)/n,unit=10**Math.floor(Math.log10(raw)),rat=raw/unit,step=(rat<=1?1:rat<=2?2:rat<=5?5:10)*unit,vals=[];for(let i=Math.ceil(a/step);i<=Math.floor(b/step)&&vals.length<15;i++)vals.push(i*step);return vals;}
 for(const x of ticks(xmin,xmax,7)){line(X(x),T,X(x),H-B,'#e0e7e8',1);S('text',{x:X(x),y:H-B+18,'text-anchor':'middle','font-size':12,fill:'#526873'},svg,fmt(x,3));}
 for(const y of ticks(ymin,ymax,6)){line(L,Y(y),W-R,Y(y),y===0?'#99adae':'#e0e7e8',1);S('text',{x:L-8,y:Y(y)+4,'text-anchor':'end','font-size':12,fill:'#526873'},svg,fmt(y,3));}
 line(L,T,L,H-B,'#718990',1);line(L,H-B,W-R,H-B,'#718990',1);
 for(const p of V){const x=X(p.x),y=Y(p.y),h=color[p.i%color.length],g=S('g',{},svg);S('title',{},g,p.mode+' · BTJD '+fmt(p.x,4)+' · τ '+fmt(p.raw,2)+' ± '+fmt(p.err,2)+' s'+(p.flag?' · '+p.flag:''));
 line(x,Y(p.y-p.err),x,Y(p.y+p.err),h,.9,g);if(p.flag){line(x-3.4,y-3.4,x+3.4,y+3.4,h,1.8,g);line(x+3.4,y-3.4,x-3.4,y+3.4,h,1.8,g);}
 else S('circle',{cx:x,cy:y,r:3.1,fill:h,opacity:.82},g);}
 S('text',{x:(L+W-R)/2,y:H-8,'text-anchor':'middle','font-size':14,fill:'#304d5a'},svg,'Čas [BTJD]');
 const cy=(H-B+T)/2;S('text',{x:18,y:cy,transform:'rotate(-90 18 '+cy+')','text-anchor':'middle','font-size':14,fill:'#304d5a'},svg,center?'Zpoždění − medián [s]':'Zpoždění [s]');}
async function save(st){
 if(!det||saving||loading||(st==='candidate'&&$('K').disabled)||(st==='none'&&$('B').disabled))return;
 if(st==='new'&&!confirm('Vrátit tuto dvojici mezi neposouzené a smazat její poznámku a výběr módů?'))return;
 const before=subset.map(r=>r.id),idx=before.indexOf(cur),id=cur,advance=$('auto').checked,expected=det.entry.revision,stamp=det.stamp;
 saving=true;$('layout').inert=true;position();says('Ukládám…');
 try{const result=await api('/api/save',{id,revision:expected,stamp,state:st,modes:[...marked],reason:$('reason').value,note:$('note').value});
 localRow(result.item);lastSaved=id;$('lastSave').disabled=false;dirty=false;filter();
 const ids=new Set(subset.map(r=>r.id));let next=ids.has(id)?id:null;
 if(advance||!next){const after=before.slice(idx+1).find(x=>ids.has(x));next=after||next||subset[0]?.id||'';}
 await load(next);
 says(result.warning||('Uloženo: '+result.item.tic+' / '+result.item.cadence+' · '+cat.labels[st]+(result.item.ready?' · zařazeno pro fit':'')+'.'+(!subset.length?' Fronta je hotová.':'')),!!result.warning);
 }catch(e){says('Zápis se nepotvrdil: '+e.message,true);}
 finally{saving=false;$('layout').inert=false;position();}}
function jump(n){if(saving||loading)return;const idx=subset.findIndex(x=>x.id===cur),entry=subset[idx+n];if(entry&&guard()){says('');load(entry.id);}}
let prevFilters={queue:'',cad:'',search:''};
let lastSaved='';
function openExact(id){if(!id||saving||!guard())return;const rr=lookup.get(id);if(!rr)return;
 $('queue').value='all';$('cad').value='';$('search').value=rr.tic.slice(4);prevFilters={queue:'all',cad:'',search:$('search').value};remember();filter();says('');load(id);}
$('lastSave').onclick=()=>openExact(lastSaved);
function filterChange(){if(saving||!guard()){$('queue').value=prevFilters.queue;$('cad').value=prevFilters.cad;$('search').value=prevFilters.search;return;}
 prevFilters={queue:$('queue').value,cad:$('cad').value,search:$('search').value};remember();filter();says('');load(subset.find(x=>x.id===cur)?.id||subset[0]?.id||'');}
$('queue').onchange=$('cad').onchange=filterChange;$('search').oninput=filterChange;$('auto').onchange=remember;
$('prev').onclick=()=>jump(-1);$('next').onclick=()=>jump(1);$('reason').onchange=$('note').oninput=markDirty;
$('K').onclick=()=>save('candidate');$('P').onclick=()=>save('check');$('B').onclick=()=>save('none');$('reset').onclick=()=>save('new');
$('tabDelay').onclick=()=>switchTab('delay');$('tabPng').onclick=()=>switchTab('png');$('center').onchange=paint;
$('showMarked').onclick=()=>{shown=new Set(effectiveModes());switchTab('delay');drawControls();paint();};
$('showAll').onclick=()=>{shown=new Set(det.modes.map(s=>s.mode));switchTab('delay');drawControls();paint();};
window.addEventListener('beforeunload',e=>{if(dirty){e.preventDefault();e.returnValue='';}});
window.addEventListener('keydown',e=>{if(e.repeat||e.altKey||e.ctrlKey||e.metaKey||!det||saving||loading)return;
 const tag=e.target.tagName;if(tag==='TEXTAREA'||tag==='SELECT'||tag==='INPUT'&&e.target.type!=='checkbox')return;
 const k=e.key.toLowerCase();if(k==='arrowleft'||k==='arrowright'){e.preventDefault();jump(k==='arrowleft'?-1:1);}
 else if(k==='k'||k==='p'||k==='b'){e.preventDefault();save(({k:'candidate',p:'check',b:'none'})[k]);}
 else if(/^[1-9]$/.test(k)){const box=$('modes').querySelector('input[data-mode="F'+k+'"]');if(box){e.preventDefault();box.click();}}});
async function init(){try{cat=await api('/api/catalog');rows=cat.items;lookup=new Map(rows.map(r=>[r.id,r]));
 if(cat.union){const c=cat.union.counts;$('heading').textContent='Sjednocená revize PM';document.title='Sjednocená revize PM · TESS';$('scopeInfo').hidden=false;
 $('scopeInfo').textContent=cat.expand_all?'Původní výběr je uložený. Nový TIC nebo kadenci přidáš tlačítkem K do stejného seznamu pro fit.':c.pairs+' původních dvojic u '+c.tics+' TIC · '+c.mode_conflicts+' rozporů ve starých módech · '+c.previous_pb2+' starých příznaků possible_pb2.'+(cat.show_additions?' Další kadence: '+rows.filter(r=>r.additional).length+'. Do seznamu pro fit se přidají po potvrzení tlačítkem K.':'');
 for(const val of ['legacy_new','old'])$('queue').querySelector('option[value="'+val+'"]').remove();
 $('queue').querySelector('option[value="all"]').textContent=cat.expand_all?'Všechny dostupné PM grafy':'Celý sjednocený výběr';option($('queue'),'conflicts','Rozdílné staré volby módů');option($('queue'),'pb2','Starý příznak possible_pb2');}
 if(cat.show_additions)option($('queue'),'additional_new',cat.expand_all?'Nové položky · k posouzení':'Další kadence · k posouzení');
 if(cat.show_extra_exports)$('addedCSV').hidden=$('addedTicCSV').hidden=false;
 for(const s of [...new Set(rows.map(r=>r.cadence_s))].sort((a,b)=>a-b))option($('cad'),s,s+' s');
 for(const [v,n] of Object.entries(cat.reasons))option($('reason'),v,n);$('out').textContent=cat.out;
 prefKey='pm-revize-v1:'+cat.out;const p=prefs();
 const lastR=rows.filter(r=>r.updated).sort((a,b)=>b.updated.localeCompare(a.updated))[0];lastSaved=lastR?.id||'';$('lastSave').disabled=!lastSaved;
 const preferred=!cat.union&&rows.some(r=>r.legacy&&(r.state==='new'||r.stale))?'legacy_new':rows.some(r=>r.state==='new'||r.stale)?'new':'all';
 $('queue').value=cat.extend_cadences?'additional_new':Array.from($('queue').options).some(o=>o.value===p.queue)?p.queue:preferred;
 if(!cat.extend_cadences&&Array.from($('cad').options).some(o=>o.value===p.cad))$('cad').value=p.cad;$('auto').checked=p.auto!==false;
 prevFilters={queue:$('queue').value,cad:$('cad').value,search:''};filter();says('');await load(subset.find(r=>r.id===cat.last)?.id||subset[0]?.id||'');
 }catch(e){says('Přehled se nepodařilo otevřít: '+e.message,true);}}
init();
</script></body></html>
'''

class Server(ThreadingHTTPServer):
    daemon_threads=True
    def __init__(self,port,review):
        super().__init__(('127.0.0.1',port),Handler)
        self.review=review;self.token=secrets.token_urlsafe(30);self.nonce=secrets.token_urlsafe(18)
        self.url='http://127.0.0.1:'+str(self.server_port)
        self.html=HTML.replace('__NONCE__',self.nonce).replace('__TOKEN__',self.token).encode()

class Handler(BaseHTTPRequestHandler):
    def log_message(self,*_):pass
    def send(self,status,data,mime):
        self.send_response(status);self.send_header('Content-Type',mime);self.send_header('Content-Length',str(len(data)))
        self.send_header('Cache-Control','no-store');self.send_header('X-Content-Type-Options','nosniff')
        self.send_header('Referrer-Policy','no-referrer')
        if mime.startswith('text/html'):
            self.send_header('Content-Security-Policy',"default-src 'none'; style-src 'unsafe-inline'; img-src 'self'; connect-src 'self'; script-src 'nonce-"+self.server.nonce+"'; form-action 'none'; frame-ancestors 'none'; base-uri 'none'")
        self.end_headers();self.wfile.write(data)
    def route(self,post):
        host=self.headers.get('Host','')
        if host not in {f'127.0.0.1:{self.server.server_port}',f'localhost:{self.server.server_port}'}:raise Problem('Neplatná místní adresa.',403)
        u=urlsplit(self.path);p=u.path;q=parse_qs(u.query);review=self.server.review
        if post:
            if self.headers.get('Origin','http://'+host)!='http://'+host or not secrets.compare_digest(self.headers.get('X-Revize',''),self.server.token):raise Problem('Neplatná relace. Obnov stránku.',403)
            if p!='/api/save': raise Problem('Nenalezeno.',404)
            if self.headers.get_content_type()!='application/json':raise Problem('Očekávám JSON.',415)
            try:n=int(self.headers.get('Content-Length','0'))
            except ValueError:n=0
            if not 0<n<=16384:raise Problem('Neplatná délka zprávy.',413)
            body=json.loads(self.rfile.read(n))
            if not isinstance(body,dict): raise Problem('Neplatná data.')
            return self.send(200,jb(review.save(body)),'application/json; charset=utf-8')
        if p=='/':return self.send(200,self.server.html,'text/html; charset=utf-8')
        if p=='/api/catalog':return self.send(200,jb(review.catalog()),'application/json; charset=utf-8')
        if p=='/api/item':return self.send(200,jb(review.inspect(q.get('id',[''])[0])),'application/json; charset=utf-8')
        if p=='/image':return self.send(200,review.image(q.get('id',[''])[0],q.get('saved')==['1']),'image/png')
        if p in CSV_EXPORTS:
            if p in ('/csv/added','/csv/added-tic') and not review.extra_exports:raise Problem('Samostatný export doplněných kadencí není k dispozici.',404)
            with review.lock:
                data=review.export(full=p=='/csv/all')
                if p!='/csv/all':data=(review.out/CSV_EXPORTS[p]).read_bytes()
            return self.send(200,data,'text/csv; charset=utf-8')
        if p=='/favicon.ico':return self.send(204,b'','image/x-icon')
        raise Problem('Nenalezeno.',404)
    def call(self,post):
        try:self.route(post)
        except (BrokenPipeError,ConnectionResetError):pass
        except (Problem,ValueError,TypeError,OSError,sqlite3.Error) as e:
            code=e.status if isinstance(e,Problem) else 400 if isinstance(e,(ValueError,TypeError)) else 500
            try:self.send(code,jb({'error':str(e)}),'application/json; charset=utf-8')
            except (BrokenPipeError,ConnectionResetError):pass
    def do_POST(self):self.call(True)
    def do_GET(self):self.call(False)

@contextmanager
def locked(out):
    out.mkdir(exist_ok=True,parents=True)
    try:context=exclusive_lock(out/'.revize.lock');context.__enter__()
    except BlockingIOError:raise ValueError('Stejná revize už běží. Použij její otevřenou stránku.')
    try:yield
    finally:context.__exit__(None,None,None)

def main(argv=None):
    p=argparse.ArgumentParser(description=__doc__.splitlines()[0],epilog='Módy se vybírají ručně. Kontrola dokončení exportů nenahrazuje kontroly kvality uvnitř fitteru.')
    p.add_argument('--root',required=True,type=Path,help='Kořen TESS dat nebo hotového LS běhu')
    p.add_argument('--out',type=Path,help='Vlastní složka revize (standardně ROOT/PM_grafy/revize; pro sjednocení revize_sjednocena)')
    selection=p.add_mutually_exclusive_group()
    selection.add_argument('--puvodni-vyber',type=Path,help='Staré kandidati.json nebo kandidati.csv (standardně ROOT/PM_grafy/kandidati/)')
    selection.add_argument('--seznamy',type=Path,nargs='+',help='CSV seznamy nebo složky s CSV. Sjednotí dvojice podle TIC + sekund kadence. Při návratu zachová i uložená doplnění.')
    selection.add_argument('--doplnit-kadence',action='store_true',help='Otevře uložené sjednocení a nabídne další kadence již schválených TIC, pokud mají PM tabulku. Zachová rozhodnutí.')
    selection.add_argument('--doplnit-kandidaty',action='store_true',help='Otevře uloženou revizi a nabídne všechny dostupné PM tabulky včetně nových TIC. K přidá vybrané módy do stejného seznamu pro fit.')
    p.add_argument('--port',type=int,default=8770,help='Místní port, 0 = volný; standardně 8770')
    p.add_argument('--no-open',action='store_true',help='Jen vypsat URL bez otevírání prohlížeče')
    p.add_argument('--kopie-grafu',action='store_true',help='Ukládat kopie PNG schválených kandidátů; výchozí je načítat originální grafy')
    a=p.parse_args(argv);root=a.root.expanduser().resolve()
    extend=a.doplnit_kadence or a.doplnit_kandidaty
    out=a.out.expanduser().resolve() if a.out else root/'PM_grafy'/('revize_sjednocena' if a.seznamy or extend else 'revize')
    if not root.is_dir():p.error('Kořen neexistuje: '+str(root))
    if root.is_relative_to(out) or out==root/'PM_grafy' or out.is_relative_to(root/'PM_grafy'/'kandidati'):p.error('Zvol samostatnou výstupní složku pro revizi.')
    if not 0<=a.port<=65535:p.error('Port musí být 0 až 65535.')
    if extend and not (out/'revize.sqlite3').is_file():p.error('Chybí uložená revize '+str(out/'revize.sqlite3')+'. Použij původní --out.')
    if out.exists() and not (out/'revize.sqlite3').exists() and any(x.name!='.revize.lock' for x in out.iterdir()):
        p.error('Cílová složka není prázdná a neobsahuje databázi revize. Použij jiný --out.')
    union=merge_lists(a.seznamy) if a.seznamy else None
    old=None if union is not None or extend else a.puvodni_vyber.expanduser().resolve() if a.puvodni_vyber else next((q for q in [root/'PM_grafy/kandidati/kandidati.json',root/'PM_grafy/kandidati/kandidati.csv'] if q.is_file()),None)
    if old and not old.is_file():p.error('Původní výběr neexistuje: '+str(old))
    print(f'Čtu hotové PM výstupy: {root}',flush=True)
    with locked(out):
        if extend:union=load_saved_union(out)
        retained,add_for=union_review_scope(root,out,union,extend) if union is not None else ({},set())
        items,issues=scan(root,out,old,union,retained=retained,add_for=add_for,add_all=a.doplnit_kandidaty)
        if not items and not (out/'revize.sqlite3').exists():raise ValueError('Žádné pm.csv ani PM grafy. --root má ukazovat na kořen dat nebo výsledků.')
        review=Review(root,out,items,union,extend=extend,expand_all=a.doplnit_kandidaty,copy_graphs=a.kopie_grafu)
        try:
            for i in issues:print('Upozornění: '+i,file=sys.stderr)
            nold=sum(e.legacy for e in items.values())
            if union is not None:
                c=union['counts'];missing=sum(not e.side('pm.csv') or not e.side('pm.csv').is_file() for e in items.values())
                print(f"Sjednocení: {c['pairs']} dvojic / {c['tics']} TIC; {c['mode_conflicts']} rozporů ve starých módech. Výstup: {out}",flush=True)
                if missing:print(f'Pozor: {missing} dvojic nemá nalezené pm.csv. Zůstávají v přehledu k prověření, zatím je nelze exportovat do fitu.',flush=True)
                if review.show_additions:
                    label='Položky mimo původní seznamy' if a.doplnit_kandidaty else 'Další kadence'
                    print(f'{label}: {sum(e.additional for e in items.values())}. Pro zařazení do fitu potvrď každou zvlášť.',flush=True)
            else:print(f'{len(items)} dvojic TIC/kadence; {nold} v původním ručním výběru. Výstup: {out}',flush=True)
            try:server=Server(a.port,review)
            except OSError as exc:
                if exc.errno!=errno.EADDRINUSE or not a.port:raise
                server=Server(0,review)
            with server:
                print('Otevři '+server.url+'/   |   Ukončení: Ctrl+C',flush=True)
                if not a.no_open:
                    def launch():
                        try:webbrowser.open(server.url+'/')
                        except Exception:pass
                    timer=threading.Timer(.2,launch);timer.daemon=True;timer.start()
                try:server.serve_forever(poll_interval=.25)
                except KeyboardInterrupt:print('\nRevize ukončena. Potvrzená rozhodnutí jsou uložená.',flush=True)
        finally:
            with review.lock:review.db.close()
    return 0
if __name__=='__main__':
    try:sys.exit(main())
    except (ValueError,OSError,sqlite3.Error) as e:sys.exit('Chyba: '+str(e))
