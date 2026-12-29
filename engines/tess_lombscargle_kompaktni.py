#!/usr/bin/env python3
"""TESS: Lomb–Scargle, reference, segment tracking, PM and FM multiplets.

Python >=3.10. See CTI_ME.txt for the compact workflow and exact paths.
  python3 tess_lombscargle_kompaktni.py --root /data/TESS --mode all
  python3 tess_lombscargle_kompaktni.py --resume /data/TESS/tess_ls_results
  python3 tess_lombscargle_kompaktni.py --resume /data/TESS/tess_ls_results --reference-plots-only
No Period04, interpolation of gaps, automatic detrending or data binning.
FM reports candidate multiplets; it is not an automatic binary confirmation.
"""
from __future__ import annotations

import os
# Set before numerical imports, also in spawned workers. Avoid workers x BLAS threads.
for _thread_name in ("OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS", "OMP_NUM_THREADS", "NUMEXPR_NUM_THREADS"):
    os.environ[_thread_name] = os.environ.get("TESS_LS_THREADS", "1")
import argparse
import contextlib
import csv
import hashlib
import io
import json
import math
import multiprocessing as mp
from pathlib import Path
import re
import signal
import sys
import threading
import time
import traceback
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from tess_uloziste import STORE_NAME, Store
from portable import POINTER, read_folder

try:
    import numpy as np
    import scipy
    from scipy.optimize import least_squares, brentq
    from scipy.signal import find_peaks
    from scipy.special import jv
    import astropy
    from astropy.timeseries import LombScargle
except ImportError as exc:
    raise SystemExit("Chybí závislost: " + str(exc) + "\nNainstaluj requirements_tess_ls.txt pomocí python3 -m pip install -r requirements_tess_ls.txt")

VERSION = "2026-10-09-ls-2"
DAY = 86400.0
TWO_PI = 2*np.pi
# Plot revisions must not invalidate numerical fits or existing --resume runs.
SPECTRUM_PLOT_VERSION = "2026-10-18-representative-time-sample"
RUNNER_REVISION = "2026-11-07-used-outputs-only"
CSV_EXPORT_INTERVAL = 10
PROGRESS_FILE_INTERVAL = 5.0
_STORE = None
_AUX = frozenset(("inputs.json","summary.json","progress.json"))


@contextlib.contextmanager
def output_store(out, create=True):
    """Each worker uses the store of only its current TIC/cadence."""
    global _STORE
    old = _STORE
    path = Path(out).resolve()/STORE_NAME
    if not create and not path.is_file():
        yield None
        return
    with Store(path, writable=True) as db:
        _STORE = db
        try: yield db
        finally: _STORE = old


def stored_key(path):
    if _STORE is None:
        return None
    try: rel = Path(path).relative_to(_STORE.path.parent)
    except ValueError: return None
    if not rel.parts:return None
    if rel.parts[0] == "jobs" and rel.suffix == ".json" or (len(rel.parts)==1 and rel.name in _AUX):
        return rel.as_posix()
    if rel.parts[0] == "graphs" and rel.suffix == ".json":
        return rel.as_posix()
    return None


def checkpoint_folder(path):
    if stored_key(Path(path)/"done.json") is None:
        Path(path).mkdir(parents=True,exist_ok=True)


def plain(value):
    if isinstance(value, np.ndarray): return plain(value.tolist())
    if isinstance(value, np.generic): return plain(value.item())
    if isinstance(value, Path): return str(value)
    if isinstance(value, dict): return {str(k): plain(v) for k,v in value.items()}
    if isinstance(value, (list,tuple)): return [plain(v) for v in value]
    if isinstance(value, float) and not math.isfinite(value): return None
    return value


def json_bytes(obj):
    return json.dumps(plain(obj), ensure_ascii=False, sort_keys=True, allow_nan=False).encode("utf-8")


def digest(obj): return hashlib.sha256(json_bytes(obj)).hexdigest()


def file_hash(path):
    h=hashlib.sha256()
    with Path(path).open("rb") as stream:
        for block in iter(lambda: stream.read(1024*1024), b""): h.update(block)
    return h.hexdigest()


def atomic_bytes(path, data):
    path=Path(path); name=stored_key(path)
    if name is not None:
        _STORE.write(name,data)
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    temp=path.with_name(path.name+f".tmp.{os.getpid()}")
    with temp.open("wb") as stream:
        stream.write(data); stream.flush(); os.fsync(stream.fileno())
    os.replace(temp,path)


def atomic_json(path,obj): atomic_bytes(path,json_bytes(obj)+b"\n")
def read_json(path):
    name=stored_key(path)
    if name is not None:
        try: return json.loads(_STORE.read(name))
        except FileNotFoundError: pass
    return json.loads(Path(path).read_text(encoding="utf-8"))


def read_group_status(folder, name):
    dbpath=Path(folder)/STORE_NAME
    if dbpath.is_file():
        try:
            with Store(dbpath) as db: return json.loads(db.read(name))
        except FileNotFoundError: pass
        except sqlite3.Error as e: raise OSError(f"Nelze přečíst stav {dbpath}: {e}") from e
    return read_json(Path(folder)/name)


def record(path,key,payload):
    atomic_json(path,dict(key=key, checksum=digest(payload), payload=payload))


def cached(path,key):
    try:
        obj=read_json(path)
        if obj["key"]==key and obj["checksum"]==digest(obj["payload"]): return obj["payload"]
    except (OSError,ValueError,KeyError,TypeError): pass
    return None


def atomic_npz(path,**arrays):
    path=Path(path); path.parent.mkdir(parents=True,exist_ok=True)
    temp=path.with_name(path.name+f".tmp.{os.getpid()}")
    with temp.open("wb") as stream:
        np.savez(stream,**arrays); stream.flush(); os.fsync(stream.fileno())
    os.replace(temp,path)


def write_csv(path,rows,columns=None):
    rows=[plain(r) for r in rows]
    columns=columns or list(dict.fromkeys(k for row in rows for k in row))
    out=io.StringIO(newline="")
    writer=csv.DictWriter(out,fieldnames=columns,extrasaction="ignore")
    writer.writeheader()
    for row in rows:
        writer.writerow({k:(";".join(map(str,v)) if isinstance(v,list) else v) for k,v in row.items()})
    atomic_bytes(path,b"\xef\xbb\xbf"+out.getvalue().encode("utf-8"))


def log(label,message): print(f"[{label}] {message}",flush=True)


def duration_text(seconds):
    seconds=max(0,int(seconds)); hours,seconds=divmod(seconds,3600)
    minutes,seconds=divmod(seconds,60)
    return f"{hours:02d}:{minutes:02d}:{seconds:02d}"


def progress_rows(groups,results,execution,run_id):
    """Read only progress belonging to this invocation, never stale completion."""
    mode_count=sum(mode in ("pm","track") for mode in execution["mode"])
    fields=("stage","stage_started_utc","segment","segments_processed","segments_total",
            "fits_completed","fits_reused","fits_failed")
    rows=[]
    for group in groups:
        result=results.get(group["group"],{})
        row=dict(group=group["group"],status=result.get("status","pending"),output=group["output"],
                 segments_total=len(group["segments"]),segments_processed=0,
                 fits_total=len(group["segments"])*mode_count,fits_completed=0,fits_reused=0,fits_failed=0)
        if row["status"]!="pending":
            try:
                live=read_group_status(group["output"],"progress.json")
                if live.get("run_id")==run_id:
                    row.update({k:live[k] for k in fields if k in live})
            except (OSError,ValueError,TypeError): pass
        row.update(result)
        if row["status"]!="running": row["stage"]=row["status"]
        else: row.setdefault("stage","starting")
        rows.append(row)
    return rows


class RunProgress:
    """Small periodic text snapshots; no numerical cache keys are changed."""
    def __init__(self,groups,execution,root,run_id):
        self.groups=groups; self.execution=execution; self.root=Path(root); self.run_id=run_id
        self.started=time.monotonic(); self.last_file=-math.inf; self.last_console=-math.inf

    def update(self,results,state="running",force=False):
        now=time.monotonic()
        if not force and now-self.last_file<PROGRESS_FILE_INTERVAL: return
        rows=progress_rows(self.groups,results,self.execution,self.run_id)
        terminal={"completed","needs_attention","error"}
        processed=sum(r["status"] in terminal for r in rows); total=len(rows)
        success=sum(r["status"]=="completed" for r in rows)
        review=sum(r["status"]=="needs_attention" for r in rows)
        errors=sum(r["status"]=="error" for r in rows)
        running=[r for r in rows if r["status"]=="running"]
        waiting=sum(r["status"]=="pending" for r in rows)
        stopped=sum(r["status"]=="interrupted" for r in rows)
        stars={g["star"] for g in self.groups}
        group_star={g["group"]:g["star"] for g in self.groups}
        star_done={star:True for star in stars}
        for row in rows:
            if row["status"] not in terminal: star_done[group_star[row["group"]]]=False
        stars_processed=sum(star_done.values())
        elapsed=duration_text(now-self.started)
        percent=100*processed/total if total else 0.
        headline=(f"Zpracováno {processed}/{total} dvojic ({percent:.1f} %); "
                  f"úspěšně {success}; ke kontrole {review}; chyby {errors}; "
                  f"běží {len(running)}; čeká {waiting}; přerušeno {stopped}; "
                  f"hvězdy {stars_processed}/{len(stars)}; čas {elapsed}")
        fits=sum(r.get("fits_completed",0) for r in rows)
        reused=sum(r.get("fits_reused",0) for r in rows)
        failed=sum(r.get("fits_failed",0) for r in rows)
        fit_total=sum(r["fits_total"] for r in rows)
        fit_line=f"Segmentové fity: hotové {fits}/{fit_total}, z toho převzato {reused}; chybné {failed}."
        stage_names=dict(starting="spouštění",loading_stitched="načítání stitched",reference="reference",
            reference_plot="graf reference",fm="FM",fm_plot="graf FM",loading_segment="načítání segmentu",
            pm="PM fit",track="TRACK fit",pm_plot="graf PM segmentu",track_plot="graf TRACK segmentu",
            segments="segmenty",summary_plots="souhrnné grafy",exports="export výsledků",
            pending="čeká",completed="hotovo",needs_attention="ke kontrole",error="chyba",interrupted="přerušeno")
        def describe(row):
            stage=stage_names.get(row.get("stage"),row.get("stage","čeká"))
            text=f"{row['group']} | {stage}"
            if row["status"]=="running":
                if row.get("segment"): text+=" | "+row["segment"]
                try:
                    since=datetime.fromisoformat(row["stage_started_utc"])
                    text+=" | etapa "+duration_text((datetime.now(timezone.utc)-since).total_seconds())
                except (KeyError,ValueError,TypeError): pass
            if row["fits_total"]:
                text+=f" | fity {row.get('fits_completed',0)}/{row['fits_total']} (převzato {row.get('fits_reused',0)}, chybné {row.get('fits_failed',0)})"
                text+=f" | segmenty zpracované {row.get('segments_processed',0)}/{row['segments_total']}"
            return text
        state_name=dict(running="běží",completed="dokončeno",needs_attention="dokončeno s problémy",interrupted="přerušeno").get(state,state)
        lines=["PRŮBĚH TESS ANALÝZY",f"Stav běhu: {state_name}",
            "Aktualizace: "+datetime.now(timezone.utc).isoformat(),headline,fit_line,
            "Procento je počet zpracovaných dvojic, nikoli podíl výpočetního času.",
            "Hvězda je zpracovaná po dokončení všech jejích vybraných kadencí, i pokud některá skončila chybou.",
            "Při obnovení se uložené kroky nejprve zkontrolují; teprve potom se započítají jako převzaté.",
            "Hotový výpočet neznamená fyzikálně potvrzený výsledek.","",*map(describe,rows)]
        atomic_bytes(self.root/"PRUBEH.txt",("\n".join(lines)+"\n").encode("utf-8"))
        write_csv(self.root/"prehled.csv",rows,
            ["group","status","fits_completed","fits_reused","errors","plot_errors","elapsed_seconds","reference_points","output","error",
             "stage","segment","segments_processed","segments_total","fits_total","fits_failed"])
        self.last_file=now
        interval=self.execution.get("progress_every",30.)
        if interval>0 and (self.last_console==-math.inf or now-self.last_console>=interval or state!="running"):
            log("PRUBEH",headline)
            if fit_total: log("PRUBEH",fit_line)
            for row in running: log("PRUBEH",describe(row))
            self.last_console=now


@contextlib.contextmanager
def output_lock(root):
    """OS-owned advisory lock is released even after a crash (Linux, macOS, Windows)."""
    from portable import exclusive_lock
    path=Path(root)/"run.lock"; path.parent.mkdir(parents=True,exist_ok=True)
    try: context=exclusive_lock(path); stream=context.__enter__()
    except BlockingIOError: raise ValueError(f"Výstup už používá jiný proces: {root}")
    try:
        stream.seek(0); stream.truncate(); stream.write(str(os.getpid()).encode()); stream.flush()
        yield
    finally: context.__exit__(None,None,None)


def cadence_from_name(name):
    match=re.fullmatch(r"(\d+(?:\.\d+)?)(s|sec|min)",name.lower())
    return float(match[1])*(60 if match[2]=="min" else 1) if match else None


@dataclass
class Curve:
    t: np.ndarray
    y: np.ndarray
    sigma: np.ndarray
    meta: dict

    @property
    def span(self): return float(self.t[-1]-self.t[0])


def read_curve(path,cadence=None):
    path=Path(path)
    before=file_hash(path)
    data=np.loadtxt(path,comments="#",encoding="utf-8-sig",ndmin=2)
    curve=curve_from_data(data,path,before,cadence)
    if file_hash(path)!=before: raise ValueError(f"{path}: soubor se při čtení změnil")
    return curve


def curve_from_data(data,path,before,cadence=None):
    path=Path(path)
    if data.shape[1] not in (3,6):
        raise ValueError(f"{path}: očekávám 3 sloupce čas/tok/sigma nebo 6 sloupců stitched. Váhy místo sigma nepoužívej.")
    nraw=len(data)
    valid=np.all(np.isfinite(data[:,:3]),axis=1)&(data[:,2]>0)
    data=data[valid]; data=data[np.argsort(data[:,0],kind="stable")]
    if len(data)<20: raise ValueError(f"{path}: méně než 20 platných bodů")
    duplicates=np.flatnonzero(np.diff(data[:,0])==0)
    if len(duplicates):
        if not np.all(data[duplicates,1:3]==data[duplicates+1,1:3]):
            raise ValueError(f"{path}: různé hodnoty na stejném čase; nejprve vyřeš překryvy")
        data=np.delete(data,duplicates,axis=0)
    if data[-1,0]<=data[0,0]: raise ValueError("Nulový časový rozsah")
    cadence=cadence or cadence_from_name(path.parent.name) or cadence_from_name(path.parent.parent.name)
    if data.shape[1]==6:
        values=np.unique(data[:,4])
        if len(values)!=1 or not np.isfinite(values[0]) or values[0]<=0:
            raise ValueError(f"{path}: smíchané nebo neplatné kadence")
        if cadence and not np.isclose(cadence,values[0],rtol=.01):
            raise ValueError(f"{path}: kadence v datech neodpovídá složce/přepínači")
        cadence=float(values[0])
    measured=float(np.median(np.diff(data[:,0]))*DAY)
    cadence=cadence or measured
    if not cadence or not np.isfinite(cadence) or cadence<=0: raise ValueError("Neplatná kadence")
    if measured<.75*cadence: raise ValueError(f"{path}: měřené rozestupy jsou kratší než deklarovaná kadence")
    meta=dict(input=str(path.resolve()),sha256=before,n_raw=nraw,n_points=len(data),
        removed_invalid=nraw-int(valid.sum()),removed_identical_duplicates=len(duplicates),
        t_start_btjd=float(data[0,0]),t_end_btjd=float(data[-1,0]),span_days=float(np.ptp(data[:,0])),
        max_gap_days=float(np.max(np.diff(data[:,0]))),cadence_s=cadence,
        coverage=min(1.,len(data)*cadence/(DAY*np.ptp(data[:,0]))),
        time_system="BTJD/TDB as supplied; not converted",interpolation=False,
        renormalization=False,weights="1/sigma^2",measurement_errors="third column: standard deviations")
    return Curve(data[:,0],data[:,1],data[:,2],meta)


def indexed_segments(group,curve):
    """Reconstruct the old weighted segment input exactly, one window at a time."""
    meta_path=Path(group["segment_index"])
    table_path=meta_path.with_name("segmenty.csv")
    meta_raw=meta_path.read_bytes(); table_raw=table_path.read_bytes()
    meta=json.loads(meta_raw)
    if meta.get("segment_storage")!="stitched-index-v1" or meta.get("status") not in ("exported","no_accepted_segments"):
        raise ValueError("Index segmentů není dokončený.")
    sha_table=hashlib.sha256(table_raw).hexdigest()
    if sha_table!=meta.get("segment_table_sha256") or meta.get("source_sha256")!=curve.meta["sha256"]:
        raise ValueError("stitched.txt nebo segmenty.csv neodpovídá uloženému indexu.")
    if curve.meta["n_raw"]!=len(curve.t):
        raise ValueError("Index segmentů vyžaduje úplnou kanonickou stitched křivku bez odstraněných bodů.")
    files=meta["segment_files"]
    expected={x["name"]:x for x in files}
    if len(expected)!=len(files) or len(files)!=meta.get("n_segments"):
        raise ValueError("Nesouhlasí počet segmentů v indexu.")
    bounds={}; prev_end=0
    for row in csv.DictReader(io.StringIO(table_raw.decode("utf-8-sig"),newline="")):
        if row.get("accepted","").lower()!="true": continue
        name=row["filename"]
        start,stop=int(row["source_start_index0"]),int(row["source_stop_index0"])
        item=expected.get(name,{})
        if (name in bounds or not re.fullmatch(r"segment_\d+\.txt",name) or not prev_end<=start<stop<=len(curve.t)
                or stop-start!=item.get("n_points") or not re.fullmatch(r"[0-9a-f]{64}",item.get("sha256_s_chybami", ""))):
            raise ValueError(f"Neplatné hranice nebo otisk segmentu: {name}")
        bounds[name]=(start,stop,item["sha256_s_chybami"]); prev_end=stop
    if set(bounds)!=set(expected):raise ValueError("Jiný seznam segmentů v tabulce a metadatech.")
    snapshot=[(path,bounds[Path(path).name][2]) for path in group["segments"]]
    checked=((meta_path,hashlib.sha256(meta_raw).hexdigest()),(table_path,sha_table))
    return np.column_stack((curve.t,curve.y,curve.sigma)),bounds,snapshot,checked


def read_indexed_segment(path,indexed,bounds,cadence):
    first,last,expected=bounds[Path(path).name]
    text=io.StringIO()
    np.savetxt(text,indexed[first:last],delimiter="\t",fmt=["%.10f","%.12e","%.12e"])
    raw=text.getvalue().encode("utf-8")
    sha=hashlib.sha256(raw).hexdigest()
    if sha!=expected:raise ValueError(f"Znovu sestavený segment neodpovídá otisku: {path}")
    data=np.loadtxt(io.StringIO(raw.decode("utf-8")),comments="#",ndmin=2)
    return curve_from_data(data,path,sha,cadence)


def epoch_of(curve):
    w=(np.min(curve.sigma)/curve.sigma)**2
    return float(curve.t[0]+np.average(curve.t-curve.t[0],weights=w))


def design(x,freq):
    a=np.ones((len(x),1+2*len(freq)))
    for j,f in enumerate(freq):
        a[:,1+2*j]=np.sin(TWO_PI*f*x)
        a[:,2+2*j]=np.cos(TWO_PI*f*x)
    return a


def inverse_gram(gram):
    scale=np.sqrt(np.diag(gram))
    if np.any(scale<=0): raise ValueError("Nulový sloupec modelu")
    normalized=gram/scale[:,None]/scale[None,:]
    eigen,vectors=np.linalg.eigh(normalized)
    if eigen[0]<=eigen[-1]*1e-12:
        raise ValueError("Model je numericky nerozlišitelný: blízké/duplicitní frekvence nebo nedostatečné vzorkování")
    inverse=((vectors/eigen)@vectors.T)/scale[:,None]/scale[None,:]
    return inverse,float(np.sqrt(eigen[-1]/eigen[0]))


def linear_solution(curve,freq,epoch,chunk=32768):
    """Block accumulation, centered flux, scaled normal matrix + rank gate.

    Independent tests compare this solution against QR/SVD least squares.
    Ill-conditioned problems are rejected rather than silently pseudoinverted.
    """
    freq=np.asarray(freq,dtype=float)
    p=1+2*len(freq); gram=np.zeros((p,p)); rhs=np.zeros(p)
    center=float(np.average(curve.y,weights=1/curve.sigma**2))
    for start in range(0,len(curve.t),chunk):
        sl=slice(start,start+chunk)
        a=design(curve.t[sl]-epoch,freq)/curve.sigma[sl,None]
        b=(curve.y[sl]-center)/curve.sigma[sl]
        gram+=a.T@a; rhs+=a.T@b
    inverse,condition=inverse_gram(gram)
    coef=inverse@rhs; coef[0]+=center
    return coef,inverse,condition


def evaluate(curve,freq,coef,epoch):
    result=np.full(len(curve.t),coef[0],dtype=float)
    x=curve.t-epoch
    for j,f in enumerate(freq):
        result+=coef[1+2*j]*np.sin(TWO_PI*f*x)+coef[2+2*j]*np.cos(TWO_PI*f*x)
    return result


def covariance_full(curve,freq,coef,epoch,free,scale_mode,chunk):
    k=len(freq); p=1+2*k+(k if free else 0)
    gram=np.zeros((p,p)); chi2=0.
    for start in range(0,len(curve.t),chunk):
        sl=slice(start,start+chunk); x=curve.t[sl]-epoch
        a=design(x,freq); model=a@coef
        chi2+=float(np.sum(((curve.y[sl]-model)/curve.sigma[sl])**2))
        if free:
            df=np.column_stack([TWO_PI*x*(coef[1+2*j]*np.cos(TWO_PI*f*x)-coef[2+2*j]*np.sin(TWO_PI*f*x)) for j,f in enumerate(freq)])
            a=np.column_stack((a,df))
        a/=curve.sigma[sl,None]; gram+=a.T@a
    inverse,condition=inverse_gram(gram)
    dof=len(curve.t)-p
    if dof<=0: raise ValueError("Nedostatek bodů pro model")
    factor=max(1.,chi2/dof) if scale_mode=="inflate" else 1.
    return inverse*factor,chi2,dof,factor,condition


def fit_model(curve,frequencies,cfg,free=False,half_width=None):
    freq=np.asarray(frequencies,dtype=float); epoch=epoch_of(curve)
    if len(freq)==0 or np.any(freq<=0): raise ValueError("Model nemá kladné frekvence")
    if len(curve.t)<=3*len(freq)+2: raise ValueError("Příliš málo bodů pro model")
    flags=[]; bounds=None; nfev=0
    if free:
        widths=np.full(len(freq),cfg["refine_rayleigh"]/curve.span) if half_width is None else np.broadcast_to(half_width,len(freq)).copy()
        if len(freq)>1:
            distances=np.abs(freq[:,None]-freq[None,:]); np.fill_diagonal(distances,np.inf)
            widths=np.minimum(widths,.4*distances.min(axis=1))
        widths=np.minimum(widths,.45*freq)
        bounds=widths*curve.span
        def residual(u):
            trial=freq+u/curve.span
            coef,_,_=linear_solution(curve,trial,epoch,cfg["chunk_points"])
            return (evaluate(curve,trial,coef,epoch)-curve.y)/curve.sigma
        solution=least_squares(residual,np.zeros(len(freq)),bounds=(-bounds,bounds),
            ftol=1e-9,xtol=1e-9,gtol=1e-7,max_nfev=cfg["max_nfev"],diff_step=1e-4)
        if not solution.success: raise RuntimeError("Zpřesnění frekvencí nekonvergovalo: "+solution.message)
        if np.any(np.abs(solution.x)>.98*bounds): flags.append("frequency_at_refinement_bound")
        freq=freq+solution.x/curve.span; nfev=int(solution.nfev)
    coef,_,_=linear_solution(curve,freq,epoch,cfg["chunk_points"])
    cov,chi2,dof,factor,condition=covariance_full(curve,freq,coef,epoch,free,cfg["error_scale"],cfg["chunk_points"])
    if condition>1e5: flags.append("ill_conditioned_model")
    modes=[]
    for j,f in enumerate(freq):
        a,b=coef[1+2*j:3+2*j]; amp=float(np.hypot(a,b))
        if amp<=np.finfo(float).tiny: raise ValueError("Nulová amplituda: fáze není definována")
        ga=np.array([a,b])/amp; gp=np.array([-b,a])/(TWO_PI*amp**2)
        sub=cov[1+2*j:3+2*j,1+2*j:3+2*j]
        sa=float(np.sqrt(max(0,ga@sub@ga))); sp=float(np.sqrt(max(0,gp@sub@gp)))
        row=dict(mode=f"F{j+1}",frequency_d_inv=float(f),
            sigma_frequency_d_inv=float(np.sqrt(cov[1+2*len(freq)+j,1+2*len(freq)+j])) if free else None,
            amplitude=amp,sigma_amplitude=sa,phase_cycles=float(np.arctan2(b,a)/TWO_PI)%1,
            sigma_phase_cycles=sp,amplitude_significance=amp/sa if sa else None,
            frequency_fixed=not free,phase_epoch_btjd=epoch,flags=list(flags))
        if amp/sa<cfg["min_significance"]: row["flags"].append("weak_amplitude_formal_significance")
        if sp>.1: row["flags"].append("phase_poorly_constrained")
        if len(freq)>1 and min(abs(f-g) for q,g in enumerate(freq) if q!=j)<1/curve.span:
            row["flags"].append("close_modes_below_segment_rayleigh")
        modes.append(row)
    return plain(dict(frequencies=freq,coefficients=coef,covariance=cov,epoch=epoch,modes=modes,
        chi2=chi2,dof=dof,reduced_chi2=chi2/dof,error_inflation_factor=factor,
        error_method="local covariance, Gaussian independent errors; conditional on model",
        condition=condition,free_frequencies=free,nfev=nfev,meta=curve.meta,flags=flags))


def phase_gradient(fit,index,dt=0.):
    coef=fit["coefficients"]; a,b=coef[1+2*index:3+2*index]
    g=np.zeros(len(fit["covariance"]))
    g[1+2*index:3+2*index]=np.array([-b,a])/(TWO_PI*(a*a+b*b))
    if fit["free_frequencies"]: g[1+2*len(fit["frequencies"])+index]=dt
    return g


def spectral_window(curve,delta_f):
    w=(np.min(curve.sigma)/curve.sigma)**2
    return float(abs(np.dot(w,np.exp(TWO_PI*1j*delta_f*(curve.t-curve.t[0]))))/w.sum())


def spectrum(curve,y,lo,hi,cfg,folder,key,label="spectrum",progress=None,*,cache=True):
    """Uniform FREQUENCY grid; ORIGINAL uneven times. Resume per band."""
    folder=Path(folder)
    step=1/(cfg["oversample"]*curve.span); start=max(lo,.5/curve.span)
    count=int(np.floor((hi-start)/step))+1
    if count<3: raise ValueError("Frekvenční rozsah má méně než tři body")
    if count>cfg["max_frequency_points"]:
        raise ValueError(f"Mřížka má {count:,} frekvencí, limit {cfg['max_frequency_points']:,}. Zvol doložený rozsah nebo vědomě zvyš --max-frequency-points.")
    signature=digest([key,start,step,count,cfg["ls_method"],"psd",cfg["spectrum_chunk"]])
    spec=LombScargle(curve.t-epoch_of(curve),y,dy=curve.sigma,fit_mean=True,center_data=True,normalization="psd")
    pieces=[]; starts=[]; total=math.ceil(count/cfg["spectrum_chunk"])
    for block,offset in enumerate(range(0,count,cfg["spectrum_chunk"])):
        n=min(count-offset,cfg["spectrum_chunk"]); path=folder/f"part_{block:05d}.npz"
        if progress:
            progress(dict(block=block+1,blocks_total=total,frequencies_done=offset,
                          frequencies_total=count,block_action="checking"))
        partkey=digest([signature,offset,n]); meta=cached(path.with_suffix(".json"),partkey) if cache else None
        power=None
        if meta and path.is_file() and file_hash(path)==meta["sha256"]:
            try:
                with np.load(path,allow_pickle=False) as stored: power=stored["power"]
                if len(power)!=n or not np.all(np.isfinite(power)): power=None
            except (OSError,ValueError,KeyError): power=None
        if power is None:
            if progress: progress(dict(block_action="computing"))
            tick=time.monotonic(); frequencies=start+(offset+np.arange(n))*step
            power=np.asarray(spec.power(frequencies,method=cfg["ls_method"] if n>=3 else "cython",assume_regular_frequency=True),dtype=float)
            if not np.all(np.isfinite(power)): raise ValueError("Lomb–Scargle vrátil neplatné hodnoty")
            if cache:
                atomic_npz(path,power=power)
                record(path.with_suffix(".json"),partkey,dict(sha256=file_hash(path),seconds=time.monotonic()-tick,n=n))
            log(label,f"spektrum {block+1}/{total}, {offset+n:,}/{count:,} frekvencí")
        if progress:
            progress(dict(frequencies_done=offset+n,block_action="done"))
        pieces.append(power); starts.append(offset)
    result=np.concatenate(pieces)
    frequency=start+np.arange(count)*step
    if cache:
        atomic_json(folder/"spectrum.json",dict(key=signature,start=start,step=step,count=count,
            normalization="psd: half reduction in weighted chi-square",time_sampling="original",frequency_grid="regular"))
    return frequency,result


def choose_peak(curve,residual,frequency,power,existing,cfg):
    peaks=find_peaks(power)[0]
    peaks=np.unique(np.r_[peaks,0,len(power)-1])
    peaks=peaks[np.argsort(power[peaks])[::-1]]
    selected=[]
    for index in peaks:
        f=frequency[index]
        if existing and min(abs(f-g) for g in existing)<.75/curve.span: continue
        if any(abs(f-frequency[i])<1/curve.span for i in selected): continue
        selected.append(int(index))
        if len(selected)>=cfg["peak_candidates"]: break
    if not selected: raise ValueError("Nezbyl nový oddělený frekvenční kandidát")
    exact=LombScargle(curve.t-epoch_of(curve),residual,dy=curve.sigma,fit_mean=True,normalization="psd")
    candidates=[]
    step=frequency[1]-frequency[0]
    for index in selected:
        grid=np.linspace(max(frequency[0],frequency[index]-step),min(frequency[-1],frequency[index]+step),11)
        local=exact.power(grid,method="cython"); best=int(np.argmax(local))
        candidates.append(dict(frequency_d_inv=float(grid[best]),power=float(local[best]),
            boundary=bool(index in (0,len(power)-1))))
    candidates.sort(key=lambda p:p["power"],reverse=True)
    for c in candidates:
        c["power_ratio"]=c["power"]/candidates[0]["power"] if candidates[0]["power"]>0 else 0.
        c["window_amplitude"]=spectral_window(curve,c["frequency_d_inv"]-candidates[0]["frequency_d_inv"])
    return candidates


def frequency_range(curve,cfg):
    nominal=DAY/(2*curve.meta["cadence_s"])
    upper=cfg["fmax"] or nominal
    if upper>nominal*(1+1e-8): raise ValueError(f"fmax={upper:g} přesahuje nominální Nyquist {nominal:g} pro tuto kadenci; super-Nyquist identifikace zde není implementována")
    if cfg["fmin"]>=upper: raise ValueError("fmin >= fmax")
    return cfg["fmin"],upper


def reference_fit(curve,cfg,folder,key,label,manual=None,*,spectrum_cache=True):
    folder=Path(folder); checkpoint_folder(folder)
    done=cached(folder/"done.json",key)
    if done is not None: log(label,"reference převzata"); return done
    lo,hi=frequency_range(curve,cfg)
    if manual is not None:
        values=np.loadtxt(manual,comments="#",ndmin=1)
        if values.ndim!=1 or not len(values): raise ValueError("reference_frequencies.txt musí mít jeden sloupec frekvencí")
        if np.any((values<=lo)|(values>=hi)): raise ValueError("Ruční reference leží mimo zvolený frekvenční rozsah")
        fit=fit_model(curve,values,cfg,free=True)
        fit.update(reference_origin="user_candidates_refined_on_all_stitched",reference_status="requires_review")
        record(folder/"done.json",key,fit); return fit
    previous=None
    for number in range(1,cfg["nfreq"]+1):
        stepfolder=folder/f"step_{number:02d}"; checkpoint_folder(stepfolder)
        stepkey=digest([key,previous,number]); step=cached(stepfolder/"fit.json",stepkey)
        if step is None:
            residual=curve.y.copy() if previous is None else curve.y-evaluate(curve,previous["frequencies"],previous["coefficients"],previous["epoch"])
            freq,power=spectrum(curve,residual,lo,hi,cfg,stepfolder/"spectrum",stepkey,label,cache=spectrum_cache)
            candidates=choose_peak(curve,residual,freq,power,previous["frequencies"] if previous else [],cfg)
            if candidates[0]["boundary"]: raise ValueError("Nejsilnější pík leží na hranici rozsahu; zkontroluj trendy/rozsah")
            seeds=(previous["frequencies"] if previous else [])+[candidates[0]["frequency_d_inv"]]
            fit=fit_model(curve,seeds,cfg,free=True)
            if any(f<=lo or f>=hi for f in fit["frequencies"]): raise ValueError("Fit opustil rozsah hledání")
            fit["candidates"]=candidates
            if any(c["power_ratio"]>.8 and c["window_amplitude"]>.5 for c in candidates[1:]):
                fit["flags"].append("competitive_sampling_alias")
            accepted=fit["modes"][-1]["amplitude_significance"]>=cfg["min_significance"]
            step=dict(accepted=accepted,fit=fit)
            record(stepfolder/"fit.json",stepkey,step)
        if not step["accepted"]: break
        previous=step["fit"]
        log(label,f"reference {number}/{cfg['nfreq']}: f={previous['frequencies'][-1]:.9f} d^-1")
    if previous is None: raise ValueError("Žádný kandidát nesplnil pracovní práh amplituda/formální chyba")
    previous.update(reference_origin="full_stitched_weighted_LombScargle_and_joint_fit",reference_status="requires_review")
    record(folder/"done.json",key,previous)
    return previous


def segment_analysis(curve,reference,cfg,mode):
    fit=fit_model(curve,reference["frequencies"],cfg,free=(mode=="track"))
    rows=[]
    refcov=np.asarray(reference["covariance"])
    for j,row in enumerate(fit["modes"]):
        row=dict(row); ref=reference["modes"][j]; f=ref["frequency_d_inv"]
        dt=fit["epoch"]-reference["epoch"]
        row.update(analysis=mode,segment=Path(curve.meta["input"]).name,
            t_start_btjd=curve.meta["t_start_btjd"],t_end_btjd=curve.meta["t_end_btjd"],
            t_mid_btjd=fit["epoch"],span_days=curve.span,n_points=len(curve.t),
            cadence_s=curve.meta["cadence_s"],coverage=curve.meta["coverage"],
            f_reference_d_inv=f,sigma_reference_frequency_d_inv=ref["sigma_frequency_d_inv"],
            reference_status=reference["reference_status"],flags=list(row["flags"]),
            status="needs_review" if row["flags"] else "fit_done_reference_unreviewed")
        if mode=="track":
            row["delta_f_d_inv"]=row["frequency_d_inv"]-f
            row["delta_f_error_note"]="sigma_frequency is segment fit error; shared reference uncertainty not independently added"
        else:
            expected=(ref["phase_cycles"]+f*dt)%1
            delta=(row["phase_cycles"]-expected+.5)%1-.5
            rg=phase_gradient(reference,j,dt)
            prediction_sigma=float(np.sqrt(max(0,rg@refcov@rg)))
            if .5-abs(delta)<5*row["sigma_phase_cycles"]: row["flags"].append("phase_wrap_near_boundary")
            if prediction_sigma>.1: row["flags"].append("reference_phase_prediction_uncertain")
            if curve.meta["max_gap_days"]>.5*curve.span: row["flags"].append("large_gap_within_segment")
            row.update(phase_expected_cycles=expected,delta_phase_wrapped_cycles=delta,
                time_delay_wrapped_s=-DAY*delta/f,
                sigma_time_delay_conditional_s=DAY*row["sigma_phase_cycles"]/f,
                reference_prediction_sigma_cycles=prediction_sigma,
                delay_note="wrapped; no cycle unwrapping; errors conditional on reference; positive means later arrival")
        row["status"]="needs_review" if row["flags"] else "fit_done_reference_unreviewed"
        rows.append(row)
    return dict(fit=fit,rows=rows)


def fm_frequencies(centers,orbital,order,extra):
    frequencies=[]; mapping=[]
    for j,f in enumerate(centers):
        for h in range(-order,order+1):
            frequencies.append(f+h*orbital); mapping.append((j,h))
    for f in extra: frequencies.append(f); mapping.append((-1,0))
    return np.asarray(frequencies),mapping


def fm_fit(curve,centers,extra,orbital,order,cfg,orbital_bounds):
    """Joint multiplet fit: free carrier frequencies and one COMMON splitting.

    Amplitudes/phases unconstrained: their relationships are tested afterwards,
    not imposed to manufacture a phase-modulation detection.
    """
    centers=np.asarray(centers); epoch=epoch_of(curve); span=curve.span
    initial=np.r_[centers,orbital]
    lower=np.r_[np.full(len(centers),-.5),max(-.5,(orbital_bounds[0]-orbital)*span)]
    upper=np.r_[np.full(len(centers),.5),min(.5,(orbital_bounds[1]-orbital)*span)]
    if lower[-1]>=upper[-1]: raise ValueError("Nulové okno pro zpřesnění FM rozestupu")
    def residual(u):
        pars=initial+u/span; frequencies,_=fm_frequencies(pars[:-1],pars[-1],order,extra)
        if np.any(frequencies<=0): raise ValueError("FM postranní frekvence není kladná")
        coef,_,_=linear_solution(curve,frequencies,epoch,cfg["chunk_points"])
        return (evaluate(curve,frequencies,coef,epoch)-curve.y)/curve.sigma
    start=np.clip(np.zeros(len(initial)),lower+1e-8,upper-1e-8)
    solution=least_squares(residual,start,bounds=(lower,upper),ftol=1e-9,xtol=1e-9,gtol=1e-7,
        max_nfev=cfg["max_nfev"],diff_step=1e-4)
    if not solution.success: raise RuntimeError("FM fit nekonvergovalo: "+solution.message)
    pars=initial+solution.x/span
    frequencies,mapping=fm_frequencies(pars[:-1],pars[-1],order,extra)
    coef,_,_=linear_solution(curve,frequencies,epoch,cfg["chunk_points"])
    nlin=len(coef); p=nlin+len(pars); gram=np.zeros((p,p)); chi2=0.
    for start in range(0,len(curve.t),cfg["chunk_points"]):
        sl=slice(start,start+cfg["chunk_points"]); x=curve.t[sl]-epoch
        a=design(x,frequencies); model=a@coef
        derivatives=np.zeros((len(x),len(pars)))
        for m,(j,h) in enumerate(mapping):
            if j<0: continue
            f=frequencies[m]
            derivative=TWO_PI*x*(coef[1+2*m]*np.cos(TWO_PI*f*x)-coef[2+2*m]*np.sin(TWO_PI*f*x))
            derivatives[:,j]+=derivative; derivatives[:,-1]+=h*derivative
        jac=np.column_stack((a,derivatives))/curve.sigma[sl,None]
        gram+=jac.T@jac; chi2+=float(np.sum(((curve.y[sl]-model)/curve.sigma[sl])**2))
    covariance,condition=inverse_gram(gram); dof=len(curve.t)-p
    if dof<=0: raise ValueError("Nedostatek bodů pro FM multiplet")
    inflation=max(1,chi2/dof) if cfg["error_scale"]=="inflate" else 1
    covariance*=inflation
    flags=[]
    if np.any(np.minimum(solution.x-lower,upper-solution.x)<.01): flags.append("fm_refinement_at_bound")
    if condition>1e5: flags.append("ill_conditioned_fm_model")
    modes=[]
    for m,(j,h) in enumerate(mapping):
        a,b=coef[1+2*m:3+2*m]; amp=np.hypot(a,b)
        ga=np.zeros(p); gp=np.zeros(p)
        ga[1+2*m:3+2*m]=np.array([a,b])/max(amp,1e-300)
        gp[1+2*m:3+2*m]=np.array([-b,a])/(TWO_PI*max(amp**2,1e-300))
        sa=float(np.sqrt(max(0,ga@covariance@ga))); sp=float(np.sqrt(max(0,gp@covariance@gp)))
        modes.append(dict(carrier_index=j,order=h,frequency_d_inv=float(frequencies[m]),amplitude=float(amp),
            sigma_amplitude=sa,phase_cycles=float(np.arctan2(b,a)/TWO_PI)%1,
            sigma_phase_cycles=sp,amplitude_significance=float(amp/sa) if sa else None,
            phase_epoch_btjd=epoch))
    return plain(dict(frequencies=frequencies,coefficients=coef,epoch=epoch,covariance=covariance,
        centers=pars[:-1],orbital_frequency_d_inv=pars[-1],sigma_orbital_frequency_d_inv=np.sqrt(covariance[-1,-1]),
        period_days=1/pars[-1],sigma_period_days=np.sqrt(covariance[-1,-1])/pars[-1]**2,
        chi2=chi2,dof=dof,bic=chi2+p*np.log(len(curve.t)),condition=condition,modes=modes,flags=flags,
        error_inflation_factor=inflation,meta=curve.meta,free_frequencies=True,n_linear=nlin))


def fm_diagnostics(fit,carrier_ids,cfg,curve):
    cov=np.asarray(fit["covariance"]); coef=np.asarray(fit["coefficients"]); p=len(cov)
    rows=[]; window=spectral_window(curve,fit["orbital_frequency_d_inv"])
    for j,carrier in enumerate(carrier_ids):
        indices={m["order"]:i for i,m in enumerate(fit["modes"]) if m["carrier_index"]==j}
        im,i0,ip=[indices[h] for h in (-1,0,1)]
        parts=[fit["modes"][i] for i in (im,i0,ip)]
        amplitudes=np.array([m["amplitude"] for m in parts]); am,a0,ap=amplitudes
        gradients=[]; phase_grads=[]
        for index in (im,i0,ip):
            a,b=coef[1+2*index:3+2*index]; amp=np.hypot(a,b)
            ga=np.zeros(p); gp=np.zeros(p)
            ga[1+2*index:3+2*index]=np.array([a,b])/amp
            gp[1+2*index:3+2*index]=np.array([-b,a])/(TWO_PI*amp**2)
            gradients.append(ga); phase_grads.append(gp)
        ratio=(am+ap)/a0
        gr=(gradients[0]+gradients[2])/a0-(am+ap)/a0**2*gradients[1]
        sr=float(np.sqrt(max(0,gr@cov@gr)))
        phase_relation=(parts[0]["phase_cycles"]+parts[2]["phase_cycles"]-2*parts[1]["phase_cycles"])%1
        gphase=phase_grads[0]+phase_grads[2]-2*phase_grads[1]
        sigma_relation=float(np.sqrt(max(0,gphase@cov@gphase)))
        symmetry=gradients[2]-gradients[0]
        sigma_asymmetry=float(np.sqrt(max(0,symmetry@cov@symmetry)))
        flags=list(fit["flags"])
        significant=min(parts[0]["amplitude_significance"],parts[2]["amplitude_significance"])>=cfg["min_significance"]
        compatible=bool(significant and abs(phase_relation-.5)<max(.05,3*sigma_relation)
                        and abs(ap-am)<max(.2*(ap+am),3*sigma_asymmetry))
        if not significant: flags.append("weak_sidebands")
        if not compatible: flags.append("not_consistent_with_simple_circular_FM")
        if window>.5: flags.append("strong_sampling_alias_at_splitting")
        if len(carrier_ids)<2: flags.append("single_carrier_cannot_test_common_orbit")
        alpha=tau=stau=None
        if compatible and 0<ratio<2*jv(1,1.)/jv(0,1.):
            alpha=float(brentq(lambda z:2*jv(1,z)/jv(0,z)-ratio,1e-12,1.))
            eps=1e-5
            derivative=(2*jv(1,alpha+eps)/jv(0,alpha+eps)-2*jv(1,alpha-eps)/jv(0,alpha-eps))/(2*eps)
            f0=fit["centers"][j]; tau=DAY*alpha/(TWO_PI*f0)
            gt=DAY/(TWO_PI*f0)*gr/derivative
            gt[fit["n_linear"]+j]-=DAY*alpha/(TWO_PI*f0**2)
            stau=float(np.sqrt(max(0,gt@cov@gt)))
        else: flags.append("circular_small_alpha_delay_not_reported")
        rows.append(dict(mode=carrier,carrier_frequency_d_inv=fit["centers"][j],
            orbital_frequency_d_inv=fit["orbital_frequency_d_inv"],period_days=fit["period_days"],
            sigma_period_days=fit["sigma_period_days"],amplitude_minus=am,amplitude_center=a0,amplitude_plus=ap,
            sideband_sum_ratio=ratio,sigma_sideband_sum_ratio=sr,
            phase_sum_minus_twice_center_cycles=phase_relation,sigma_phase_relation_cycles=sigma_relation,
            expected_circular_FM_phase_relation_cycles=.5,circular_triplet_compatible=compatible,
            alpha_circular=alpha,time_delay_amplitude_circular_s=tau,sigma_delay_amplitude_circular_s=stau,
            sampling_window_amplitude=window,status="candidate_requires_review",flags=flags,
            note="circular alpha<1 branch only; no eccentricity/orbit confirmation; phase convention sine"))
    return plain(rows)


def fm_analysis(curve,reference,cfg,folder,key,label,*,spectrum_cache=True):
    folder=Path(folder); checkpoint_folder(folder)
    done=cached(folder/"done.json",key)
    if done is not None: return done
    pmax=cfg["fm_period_max"] or curve.span/2
    pmin=cfg["fm_period_min"]
    if pmax<=pmin and cfg["fm_period"] is None:
        raise ValueError("Příliš krátký stitched záznam pro zvolený FM rozsah; potřebujeme rozlišené postranní píky")
    lower=max(1/pmax,2/curve.span); upper=1/pmin
    if cfg["fm_period"]:
        center=1/cfg["fm_period"]; lower=max(center-.5/curve.span,.1/curve.span); upper=center+.5/curve.span
    lo,hi=frequency_range(curve,cfg)
    carriers=[]; carrier_ids=[]; extra=[]
    # Avoid treating neighbouring reference peaks as independently modulated carriers.
    for mode in sorted(reference["modes"],key=lambda m:m["amplitude"],reverse=True):
        f=mode["frequency_d_inv"]
        if len(carriers)<cfg["fm_carriers"] and f-cfg["fm_order"]*upper>lo and f+cfg["fm_order"]*upper<hi:
            if all(abs(f-g)>2*cfg["fm_order"]*upper+2/curve.span for g in carriers):
                carriers.append(f); carrier_ids.append(mode["mode"]); continue
        extra.append(f)
    if not carriers: raise ValueError("Žádný izolovaný kandidátní nosný mód pro FM")
    # Potential sidebands are NOT subtracted as nuisance sinusoids before the FM scan.
    extra=[f for f in extra if all(abs(f-g)>cfg["fm_order"]*upper+2/curve.span for g in carriers)]
    baseline_key=digest([key,carriers,extra,"baseline"])
    baseline=cached(folder/"baseline.json",baseline_key)
    if baseline is None:
        baseline=fit_model(curve,carriers+extra,cfg,free=True); record(folder/"baseline.json",baseline_key,baseline)
    carriers=baseline["frequencies"][:len(carriers)]; extra=baseline["frequencies"][len(carriers):]
    residual=curve.y-evaluate(curve,baseline["frequencies"],baseline["coefficients"],baseline["epoch"])
    grid=np.arange(lower,upper+1e-12,1/(cfg["oversample"]*curve.span))
    if len(grid)<3: grid=np.linspace(lower,upper,5)
    score=np.zeros(len(grid)); local_spectra=[]
    for j,f in enumerate(carriers):
        frequency,power=spectrum(curve,residual,f-upper-1/curve.span,f+upper+1/curve.span,cfg,
            folder/f"carrier_{j+1:02d}_spectrum",digest([key,baseline,j]),label,cache=spectrum_cache)
        left=np.interp(f-grid,frequency,power); right=np.interp(f+grid,frequency,power)
        score+=np.minimum(np.maximum(left,0),np.maximum(right,0))
        local_spectra.append(dict(frequency=frequency.tolist(),power=power.tolist()))
    if cfg["fm_period"]: candidates=[1/cfg["fm_period"]]
    else:
        peaks=find_peaks(score)[0]; peaks=np.unique(np.r_[peaks,int(np.argmax(score))])
        candidates=[]
        for index in peaks[np.argsort(score[peaks])[::-1]]:
            if all(abs(grid[index]-g)>1/curve.span for g in candidates): candidates.append(float(grid[index]))
            if len(candidates)>=cfg["fm_candidates"]: break
    attempts=[]; results=[]
    for j,orbital in enumerate(candidates):
        trial_key=digest([key,baseline,orbital]); trial=cached(folder/f"candidate_{j+1:02d}.json",trial_key)
        if trial is None:
            try:
                fit=fm_fit(curve,carriers,extra,orbital,cfg["fm_order"],cfg,(lower,upper))
                if any(f<=lo or f>=hi for f in fit["frequencies"]): raise ValueError("FM multiplet opustil frekvenční rozsah")
                trial=dict(success=True,fit=fit)
            except (ValueError,RuntimeError,np.linalg.LinAlgError) as exc:
                trial=dict(success=False,error=str(exc),orbital=orbital)
            record(folder/f"candidate_{j+1:02d}.json",trial_key,trial)
        if trial["success"]:
            fit=trial["fit"]; results.append(fit)
            attempts.append(dict(candidate=j+1,period_days=fit["period_days"],bic=fit["bic"],status="fitted"))
        else: attempts.append(dict(candidate=j+1,period_days=1/orbital,status="error",error=trial["error"]))
        log(label,f"FM kandidát {j+1}/{len(candidates)} hotov")
    if not results: raise ValueError("Žádný FM kandidát nemá rozlišitelný konvergentní model")
    results.sort(key=lambda r:r["bic"]); best=results[0]
    baseline_bic=baseline["chi2"]+(len(curve.t)-baseline["dof"])*np.log(len(curve.t))
    best["delta_bic_vs_carriers"]=baseline_bic-best["bic"]
    best["bic_gap_to_next_candidate"]=results[1]["bic"]-best["bic"] if len(results)>1 else None
    if best["delta_bic_vs_carriers"]<10: best["flags"].append("weak_BIC_improvement")
    if len(results)>1 and best["bic_gap_to_next_candidate"]<10: best["flags"].append("competing_FM_periods")
    if curve.span/best["period_days"]<2: best["flags"].append("fewer_than_two_orbital_cycles_in_baseline")
    result=dict(fit=best,rows=fm_diagnostics(best,carrier_ids,cfg,curve),attempts=attempts,
        carrier_ids=carrier_ids,baseline=baseline,scan=dict(orbital_frequency=grid.tolist(),score=score.tolist()),
        local_spectra=local_spectra,status="candidate_requires_review",
        limitations=["A common spacing is imposed, not proof of a common orbit.",
        "Selection scores and delta BIC are not a calibrated false-alarm probability.",
        "Automatic carrier identity and aliases require inspection; no eccentric orbital solution is inferred."])
    record(folder/"done.json",key,result); return result


def plot_modules():
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    return plt


def envelope(x,y,limit=12000):
    """Frequency spectra only: min/max reduction retains narrow peaks.

    Selecting extrema of a pulsating time series would create artificial
    upper/lower bands. Use scatter_sample for time-domain scatter panels.
    """
    if len(x)<=limit: return x,y
    indices=[]
    for part in np.array_split(np.arange(len(x)),max(1,limit//2)):
        indices.extend((int(part[np.argmin(y[part])]),int(part[np.argmax(y[part])])))
    indices=np.unique(indices)
    return x[indices],y[indices]


def scatter_sample(x,y,limit=10000):
    """Representative time scatter: one reproducible point per index block.

    Selection depends on index only, never on flux, and uses jitter rather
    than a regular stride that could synchronize with a pulsation. Fitting
    and spectra continue to use every valid input point.
    """
    if len(x)<=limit: return x,y
    edges=np.linspace(0,len(x),limit+1,dtype=np.int64)
    indices=np.random.default_rng(0).integers(edges[:-1],edges[1:])
    return x[indices],y[indices]


def save_figure(fig,path,key,note=""):
    import anglicky
    path=Path(path); path.parent.mkdir(parents=True,exist_ok=True)
    temp=path.with_name(path.name+f".tmp.{os.getpid()}")
    fig.savefig(temp,format="png",dpi=140,facecolor="white",metadata=anglicky.png_metadata(note))
    os.replace(temp,path)
    record(path.with_suffix(".json"),key,dict(sha256=file_hash(path)))


def figure_cached(path,key):
    previous=cached(Path(path).with_suffix(".json"),key)
    return previous is not None and Path(path).is_file() and file_hash(path)==previous["sha256"]


def spectrum_plot(curve,fit,cfg,cache_folder,output,key,title,original_spectrum=None,progress=None,*,spectrum_cache=True):
    plotkey=digest([key,SPECTRUM_PLOT_VERSION,fit])
    if figure_cached(output,plotkey): return str(output)
    plt=plot_modules(); lo,hi=frequency_range(curve,cfg)
    original_key=digest([curve.meta["sha256"],cfg,"original"])
    original_folder=Path(cache_folder)/"original"
    if original_spectrum is not None:
        original_folder,original_key=original_spectrum
    def report_spectrum(kind):
        if progress is None: return None
        return lambda values: progress(dict(values,stage=kind))
    f,p=spectrum(curve,curve.y,lo,hi,cfg,original_folder,original_key,title,
                 progress=report_spectrum("original_spectrum"),cache=spectrum_cache)
    residual=curve.y-evaluate(curve,fit["frequencies"],fit["coefficients"],fit["epoch"])
    fr,pr=spectrum(curve,residual,lo,hi,cfg,Path(cache_folder)/("residual_"+digest(fit)[:16]),digest([key,fit]),title,
                   progress=report_spectrum("residual_spectrum"),cache=spectrum_cache)
    if progress: progress(dict(stage="rendering",block=None,blocks_total=None))
    fig,axes=plt.subplots(3,1,figsize=(12,8.5),constrained_layout=True)
    tx,yy=scatter_sample(curve.t,curve.y,10000)
    axes[0].scatter(tx,yy,s=1,color="#285f8f",rasterized=True)
    axes[0].set(xlabel="BTJD (TDB)",ylabel="Normalized flux",title=f"{title} | {len(curve.t):,} points | cadence {curve.meta['cadence_s']:g} s")
    if len(tx)<len(curve.t):
        axes[0].set_title(axes[0].get_title()+f"\nTime panels: {len(tx):,} representative points shown; fits use all {len(curve.t):,} points",fontsize=10)
    fx,py=envelope(f,p); rx,ry=envelope(fr,pr)
    axes[1].plot(fx,py,lw=.65,label="Original",color="#285f8f")
    axes[1].plot(rx,ry,lw=.65,label="Residual",color="#b84a37",alpha=.8)
    for j,frequency in enumerate(fit["frequencies"]):
        axes[1].axvline(frequency,lw=.65,ls=":",color="black",alpha=.6)
        axes[1].text(frequency,.97-(j%3)*.08,f"F{j+1}",transform=axes[1].get_xaxis_transform(),fontsize=8,va="top")
    axes[1].set(xlim=(lo,hi),ylim=(0,max(float(np.max(p)),float(np.max(pr)))*1.08),
        xlabel="Frequency [cycles/day]",ylabel="LS power (delta chi-square / 2)")
    axes[1].legend(loc="upper right",fontsize=8)
    tx,rr=scatter_sample(curve.t,residual,10000)
    axes[2].scatter(tx,rr,s=1,color="#b84a37",rasterized=True)
    axes[2].axhline(0,color="gray",lw=.5)
    axes[2].set(xlabel="BTJD (TDB)",ylabel="Residual flux",
        title="Weighted joint fit; phases relative to saved epoch; LS power is not amplitude or S/N")
    for ax in axes: ax.grid(alpha=.15)
    save_figure(fig,output,plotkey); plt.close(fig)
    return str(output)


def amplitude_spectrum(t,y,freq):
    """Amplitudové spektrum (stejná jednotka jako y) na rovnoměrné mřížce frekvencí.

    Lombův–Scargleův periodogram v normalizaci PSD odpovídá pro sinusovku
    amplitudy A hodnotě ~N·A²/4, odtud A = sqrt(4P/N). Rychlá metoda
    (Press & Rybicki) zvládne i miliony bodů Kepler short cadence.
    """
    from astropy.timeseries import LombScargle
    model=LombScargle(t,y,fit_mean=False,center_data=True,normalization="psd")
    try: power=np.asarray(model.power(freq,method="fast"))
    except Exception: power=np.asarray(model.power(freq,method="cython"))
    return np.sqrt(np.maximum(4*power/len(t),0))


def mean_amplitude(rows):
    """Vážená střední amplituda módu; nan, když ji nejde určit."""
    good=[(r["amplitude"],r["sigma_amplitude"]) for r in rows
          if r.get("amplitude") is not None and r.get("sigma_amplitude") is not None
          and np.isfinite(r["amplitude"]) and np.isfinite(r["sigma_amplitude"]) and r["sigma_amplitude"]>0]
    mean=(sum(a/e**2 for a,e in good)/sum(1/e**2 for a,e in good)) if good else float("nan")
    return float(mean) if np.isfinite(mean) and mean>0 else float("nan")


def amplitude_label(style,name,mean):
    kind=style.amp_kind(mean)
    if kind!="percent": return f"{style.text('amplitude')} [{kind}]"
    unit="[%]" if name=="amplitude_change" else "[% of Ā]"
    return f"{style.text(name)} {unit}\n(Ā = {mean*1e6:.0f} ppm)"


def neighbourhood_panels(axes,modes,curve,reference,means,style):
    """Třetí sloupec: okolí každé frekvence – spektrum dat a reziduí po odečtení všech módů."""
    freqs=np.asarray(reference["frequencies"],dtype=float)
    span=float(np.ptp(curve.t))
    half=float(np.clip(20/span,.05,1.))
    residual=curve.y-evaluate(curve,freqs,reference["coefficients"],reference["epoch"])
    for index,identity in enumerate(modes):
        ax=axes[index,2]
        try: k=int(str(identity).lstrip("F"))-1
        except ValueError: k=-1
        if not 0<=k<len(freqs):
            ax.set_axis_off(); continue
        f0=freqs[k]
        grid=np.linspace(max(f0-half,1e-6),f0+half,900)
        mean=means.get(identity,float("nan"))
        data=style.amp(amplitude_spectrum(curve.t,curve.y,grid),mean)
        rest=style.amp(amplitude_spectrum(curve.t,residual,grid),mean)
        offset=style.f(grid-f0)
        ax.plot(offset,data,color="#9aa5a2",lw=.8,label="data")
        ax.plot(offset,rest,color="#cb4a25",lw=.9,label="residuals (all modes removed)")
        ax.axvline(0,color="#285f8f",ls="--",lw=.9)
        for j,other in enumerate(freqs):
            if j!=k and abs(other-f0)<half:
                ax.axvline(style.f(other-f0),color="#285f8f",ls=":",lw=.8)
                ax.text(style.f(other-f0),ax.get_ylim()[1]*.92,f"F{j+1}",fontsize=style.size(7),color="#285f8f",ha="center")
        res=style.f(1/span)
        ax.axvspan(-res/2,res/2,color="#285f8f",alpha=.16,lw=0)
        for edge in (-res/2,res/2): ax.axvline(edge,color="#285f8f",lw=.6,alpha=.45)
        ax.set(xlim=(-style.f(half),style.f(half)),
               xlabel=style.label("offset","frequency",f"f − {style.f(f0):.5f}")+"  (band = resolution 1/T)",
               ylabel=f"{identity}\n{amplitude_label(style,'amplitude',mean)}")
        ax.legend(fontsize=style.size(7),loc="upper right")


def evolution_plot(rows,mode,output,title,curve=None,reference=None,force=False):
    """force: překreslit i graf, který má stejný klíč (jednotky a popisky se mění bez nového výpočtu)."""
    import styl_grafu
    style=styl_grafu.current()
    spectrum=curve is not None and reference is not None and mode=="pm"
    import kombinace
    multiples=kombinace.from_reference(reference)     # {'F3':'2×F1','F4':'F1+F2'}: násobky a součty jiných módů
    key=digest([rows,mode,"evolution_v5",
                [list(map(float,reference["frequencies"])),float(np.ptp(curve.t)),len(curve.t)] if spectrum else None]
               +([multiples] if multiples else [])+([style.key()] if style.key()!=styl_grafu.Style().key() else []))
    if not force and figure_cached(output,key): return str(output)
    plt=plot_modules(); modes=list(dict.fromkeys(row["mode"] for row in rows))
    if not modes: return None
    columns=3 if spectrum else 2
    previous_font=plt.rcParams["font.size"]; plt.rcParams["font.size"]=style.font
    means={}
    fig,axes=plt.subplots(len(modes),columns,figsize=(6*columns,max(3,2.5*len(modes))),squeeze=False,constrained_layout=True)
    for index,identity in enumerate(modes):
        selected=sorted([r for r in rows if r["mode"]==identity],key=lambda r:r["t_mid_btjd"])
        # amplituda jako relativní změna vůči vážené střední hodnotě módu – módy různé síly jsou srovnatelné
        mean_amp=means[identity]=mean_amplitude(selected)
        relative=style.amp_kind(mean_amp)=="percent"
        value,error,ylabel,scaled=(("time_delay_wrapped_s","sigma_time_delay_conditional_s",style.label("delay","delay"),style.tau) if mode=="pm"
                                   else ("delta_f_d_inv","sigma_frequency_d_inv",f"f − f_ref [{style.unit('frequency')}]",style.f))
        # body se stejnou barvou jedním voláním (rychlejší než po jednom)
        for flagged,color in ((False,"#285f8f"),(True,"#b84a37")):
            part=[r for r in selected if bool(r["flags"])==flagged]
            if not part: continue
            col=lambda name: np.array([np.nan if r[name] is None else r[name] for r in part],dtype=float)
            mid=col("t_mid_btjd"); xerr=style.dt(np.array([mid-col("t_start_btjd"),col("t_end_btjd")-mid])); x=style.t(mid)
            look=dict(xerr=xerr,fmt="o",ms=3,lw=.6,color=color)
            axes[index,0].errorbar(x,scaled(col(value)),yerr=scaled(col(error)),**look)
            axes[index,1].errorbar(x,style.amp(col("amplitude"),mean_amp)-(100 if relative else 0),
                                   yerr=style.amp(col("sigma_amplitude"),mean_amp),**look)
        axes[index,0].axhline(0,color="gray",ls=":",lw=.7)
        axes[index,0].set(ylabel=f"{identity}\n{ylabel}",xlabel=style.label("time","time"))
        if np.isfinite(mean_amp): axes[index,1].axhline(0 if relative else style.amp(mean_amp,mean_amp),color="gray",ls=":",lw=.7)
        axes[index,1].set(ylabel=f"{identity}\n{amplitude_label(style,'amplitude_change',mean_amp)}",xlabel=style.label("time","time"))
        style.ticks(*axes[index,:2])
        for ax in axes[index]: ax.grid(alpha=.2)
        if style.tags and multiples.get(identity):
            axes[index,0].set_title(f"{identity} ≈ {multiples[identity]}: "+("sum of two frequencies, probably not an independent mode"
                                        if kombinace.is_sum(multiples[identity]) else "multiple of another frequency, not an independent mode"),
                                    loc="left",fontsize=style.size(9),fontweight="bold",color="#8a4b00",
                                    bbox=dict(facecolor="#fdecc8",edgecolor="#d9a441",lw=.7,pad=3))
    if spectrum:
        try: neighbourhood_panels(axes,modes,curve,reference,means,style)
        except Exception as exc:
            for index in range(len(modes)):
                axes[index,2].text(.5,.5,f"Neighbourhood spectrum not available:\n{exc}",ha="center",va="center",fontsize=8,transform=axes[index,2].transAxes)
    tic,_,cadence=str(title).partition("/")
    heading=style.heading("pm",f"{title} | {mode.upper()} | red = point with a diagnostic flag\nDelays are defined modulo the pulsation period; error bars = formal segment errors (no correlated noise or reference error)",
                          tic=tic.replace("_"," ").strip(),cadence=cadence.strip())
    if heading: fig.suptitle(heading,fontsize=style.size(11))
    try: save_figure(fig,output,key,style.note(kombinace.plot_note(multiples)))
    finally: plt.close(fig); plt.rcParams["font.size"]=previous_font
    return str(output)


PM_NUMERIC=("t_start_btjd","t_end_btjd","t_mid_btjd","time_delay_wrapped_s","sigma_time_delay_conditional_s",
            "amplitude","sigma_amplitude")


def replot_pm_neighbourhood(source,stitched,cadence_s,output,title):
    """Graf PM se třetím sloupcem (okolí frekvence) jen z hotových výsledků: pm.csv + reference.json + data.

    Nic se nepřepočítává a do složky výsledků (source) se nezapisuje; graf jde do output.
    Funguje i pro výsledky starého jádra (stejné názvy sloupců a reference)."""
    source=Path(source); output=Path(output)
    with (source/"pm.csv").open(encoding="utf-8-sig",newline="") as stream:
        rows=[]
        for row in csv.DictReader(stream):
            if not row.get("mode"): continue
            item=dict(mode=row["mode"],flags=row.get("flags") or "")
            for key in PM_NUMERIC:
                try: item[key]=float(row.get(key) or "nan")
                except ValueError: item[key]=float("nan")
            if not np.isfinite(item["t_mid_btjd"]): continue
            for edge in ("t_start_btjd","t_end_btjd"):
                if not np.isfinite(item[edge]): item[edge]=item["t_mid_btjd"]
            rows.append(item)
    if not rows: raise ValueError("pm.csv neobsahuje žádné segmenty")
    reference=read_json(source/"reference.json")
    expected=(reference.get("meta") or {}).get("sha256")
    if expected and file_hash(stitched)!=expected:
        raise ValueError("data (stitched.txt) se liší od dat, ze kterých analýza vznikla")
    curve=read_curve(stitched,cadence_s)
    return evolution_plot(rows,"pm",output,title,curve=curve,reference=reference,force=True)


def combined_evolution_plot(rows_by_mode,output,title):
    """One compact time plot containing all fitted modes for this cadence.

    The individual mode plots remain available for detailed inspection.  This
    plot deliberately combines only rows from one TIC/cadence group; different
    cadences are never put into the same fit or silently resampled together.
    The top panel shows fitted frequencies, the middle panel amplitudes, and a
    third panel shows PM delays when PM rows are available.  Flagged points are
    red so the figure is an overview, not a replacement for the CSV review.
    """
    payload={str(mode): rows for mode,rows in rows_by_mode.items() if rows}
    all_rows=[row for rows in payload.values() for row in rows]
    if not all_rows: return None
    import styl_grafu
    style=styl_grafu.current()
    key=digest([payload,"combined_evolution_v1"]+([style.key()] if style.key()!=styl_grafu.Style().key() else []))
    if figure_cached(output,key): return str(output)
    plt=plot_modules()
    analyses=sorted(payload)
    has_pm=any(any("time_delay_wrapped_s" in row for row in rows) for rows in payload.values())
    n_panels=3 if has_pm else 2
    fig,axes=plt.subplots(n_panels,1,figsize=(13,3.4*n_panels),sharex=True,
                          squeeze=False,constrained_layout=True)
    axes=axes[:,0]
    identities=sorted(set(str(row.get("mode","?")) for row in all_rows),
                      key=lambda value:int(value[1:]) if value[1:].isdigit() else value)
    colors=plt.get_cmap("tab10")(np.linspace(0,1,max(1,len(identities))))
    color_by_mode={mode:colors[index] for index,mode in enumerate(identities)}
    plotted=set()
    mean_by_mode={(analysis,mode):mean_amplitude([r for r in payload[analysis] if str(r.get("mode","?"))==mode])
                  for analysis in analyses for mode in identities}
    # procenta jen když jde střední amplituda určit u všech módů – jednotky se v jednom panelu nesmí míchat
    relative=style.amplitude=="percent" and all(np.isfinite(mean_by_mode[(a,str(r.get("mode","?")))]) for a in analyses for r in payload[a])
    for analysis in analyses:
        for row in sorted(payload[analysis],key=lambda item:item.get("t_mid_btjd",0)):
            mode=str(row.get("mode","?")); color=color_by_mode[mode]
            flagged=bool(row.get("flags")); point_color="#b84a37" if flagged else color
            marker="o" if analysis=="pm" else "s"
            x=float(row["t_mid_btjd"])
            xerr=style.dt(np.array([[x-float(row["t_start_btjd"])],
                                    [float(row["t_end_btjd"])-x]]))
            x=style.t(x)
            label=f"{analysis.upper()} {mode}" if (analysis,mode) not in plotted else None
            plotted.add((analysis,mode))
            frequency=float(row.get("frequency_d_inv"))
            frequency_error=row.get("sigma_frequency_d_inv")
            frequency_error=0.0 if frequency_error is None else float(frequency_error)
            axes[0].errorbar(x,style.f(frequency),yerr=style.f(frequency_error),xerr=xerr,fmt=marker,
                             ms=4,lw=.7,color=point_color,label=label,alpha=.9)
            mean=mean_by_mode[(analysis,mode)] if relative else float("nan")
            amplitude=style.amp(float(row.get("amplitude",np.nan)),mean)-(100 if relative else 0)
            amplitude_error=style.amp(float(row.get("sigma_amplitude",0.0)),mean)
            axes[1].errorbar(x,amplitude,yerr=amplitude_error,xerr=xerr,fmt=marker,
                             ms=4,lw=.7,color=point_color,label=label,alpha=.9)
            if has_pm and "time_delay_wrapped_s" in row:
                delay=float(row["time_delay_wrapped_s"])
                delay_error=float(row.get("sigma_time_delay_conditional_s",0.0))
                axes[2].errorbar(x,style.tau(delay),yerr=style.tau(delay_error),xerr=xerr,fmt=marker,
                                 ms=4,lw=.7,color=point_color,label=label,alpha=.9)
    # Reference lines make the relation between the modes visible in the top
    # panel without changing any fitted values.
    for mode in identities:
        references=[float(row["f_reference_d_inv"]) for row in all_rows
                    if str(row.get("mode","?"))==mode and row.get("f_reference_d_inv") is not None]
        if references:
            axes[0].axhline(style.f(float(np.median(references))),color=color_by_mode[mode],
                            ls=":",lw=.8,alpha=.7)
    axes[0].set_ylabel(f"Frequency [{style.unit('frequency')}]")
    axes[1].set_ylabel(style.text("amplitude_change")+" [%]" if relative else amplitude_label(style,"amplitude",float("nan")))
    if has_pm:
        axes[2].axhline(0,color="gray",ls=":",lw=.8)
        axes[2].set_ylabel(style.label("delay","delay"))
        axes[2].set_xlabel(style.label("time","time"))
    else:
        axes[1].set_xlabel(style.label("time","time"))
    axes[0].set_title("All fitted modes together; dotted lines = stitched reference")
    for ax in axes:
        ax.grid(alpha=.2)
        ax.legend(loc="best",fontsize=8,ncol=2)
    fig.suptitle(f"{title} | combined mode evolution\nred = diagnostic flag; cadences are kept separate",fontsize=12)
    save_figure(fig,output,key); plt.close(fig); return str(output)


def fm_plot(result,output,title):
    key=digest([result,"fm_plot_v1"])
    if figure_cached(output,key): return str(output)
    plt=plot_modules(); n=len(result["carrier_ids"])
    fig,axes=plt.subplots(n+1,1,figsize=(12,3*(n+1)),squeeze=False,constrained_layout=True)
    grid=np.asarray(result["scan"]["orbital_frequency"]); score=result["scan"]["score"]
    axes[0,0].plot(grid,score,color="#285f8f",lw=.8)
    orbital=result["fit"]["orbital_frequency_d_inv"]
    axes[0,0].axvline(orbital,color="#b84a37",ls="--")
    axes[0,0].set(xlabel="Candidate splitting [cycles/day]",ylabel="Paired-sideband selection score",
        title=f"{title} | FM candidate P={1/orbital:.6g} d; NOT a confirmed orbit")
    for j,carrier in enumerate(result["carrier_ids"]):
        f0=result["fit"]["centers"][j]; spec=result["local_spectra"][j]
        axes[j+1,0].plot(np.asarray(spec["frequency"])-f0,spec["power"],lw=.8,color="#285f8f")
        for component in result["fit"]["modes"]:
            if component["carrier_index"]==j:
                axes[j+1,0].axvline(component["frequency_d_inv"]-f0,color="#b84a37",ls=":" if component["order"] else "--")
        row=result["rows"][j]
        axes[j+1,0].set(xlabel="f - carrier frequency [cycles/day]",ylabel="Residual LS power",
            title=f"{carrier}: {f0:.8f} d^-1 | phase relation={row['phase_sum_minus_twice_center_cycles']:.3f} cycles (circular FM: 0.5)")
    for ax in axes.flat: ax.grid(alpha=.15)
    save_figure(fig,output,key); plt.close(fig); return str(output)


def merge_pdf(images,path):
    """One exact saved PNG per page: no new spectra or conflicting axes."""
    if not images: return
    key=digest([(str(p),file_hash(p)) for p in images])
    if figure_cached(path,key): return
    plt=plot_modules()
    from matplotlib.backends.backend_pdf import PdfPages
    path=Path(path); temp=path.with_name(path.name+f".tmp.{os.getpid()}")
    with PdfPages(temp) as pdf:
        for image_path in images:
            img=plt.imread(image_path); ratio=img.shape[0]/img.shape[1]
            fig=plt.figure(figsize=(12,12*ratio)); ax=fig.add_axes((0,0,1,1))
            ax.imshow(img); ax.axis("off"); pdf.savefig(fig); plt.close(fig)
    os.replace(temp,path); record(path.with_suffix(".json"),key,dict(sha256=file_hash(path),pages=len(images)))


IDENTITY={}   # knihovna: složka dat staršího projektu → její místo v projektu (hvězda, kadence, kam výsledky)


def walk_dirs(base):
    """Všechny podsložky. Složka s odkaz.json (knihovna hvězd) se čte ze staršího projektu,
    ale hvězda, kadence i místo výsledků se berou z projektu – do staršího projektu se nezapisuje."""
    for current,dirs,files in os.walk(base):
        here=Path(current); dirs.sort()
        if POINTER not in files:
            yield here; continue
        dirs[:]=[]
        source=read_folder(here)
        for inner,subdirs,_ in os.walk(source):
            subdirs.sort(); inner=Path(inner)
            IDENTITY[inner]=here/inner.relative_to(source)
            yield inner


def discover(root,out,cadences=None,group_limit=None,limit=None,results_in_tic=False,tics=None):
    selected = None if tics is None else {f"TIC_{int(t)}" for t in tics}
    root=Path(root).expanduser().resolve(); out=Path(out).resolve()
    if not root.is_dir(): raise ValueError(f"Vstupní složka neexistuje: {root}")
    direct = sorted(t for t in (root / s for s in (selected or ())) if t.is_dir())
    search = direct or [root]
    directories=[root] if root.name=="s_chybami" else sorted(d for base in search for d in walk_dirs(base) if d.name=="s_chybami")
    if (root/"s_chybami").is_dir(): directories.append(root/"s_chybami")
    indexes={}
    if root.name!="s_chybami":
        for meta in (d/"metadata.json" for base in search for d in walk_dirs(base) if (d/"metadata.json").is_file()):
            folder=meta.parent; ident=IDENTITY.get(folder,folder)
            owner=ident.parent.parent if ident.parent.name=="data" else ident.parent   # knihovna: TIC_…/data/<kadence>
            if (not re.fullmatch(r"TIC_\d+",owner.name,re.I) or cadence_from_name(ident.name) is None
                    or folder.is_relative_to(out)): continue
            try: md=read_json(meta)
            except (OSError,ValueError): continue
            if isinstance(md,dict) and md.get("segment_storage")=="stitched-index-v1":
                names=[x["name"] for x in md.get("segment_files",[]) if re.fullmatch(r"segment_\d+\.txt",x.get("name",""))]
                indexes[folder/"s_chybami"]=(meta,names)
                IDENTITY.setdefault(folder/"s_chybami",ident/"s_chybami")
        directories.extend(indexes)
    groups=[]; seen=set()
    for folder in sorted(set(directories)):
        index=indexes.get(folder)
        if folder.is_relative_to(out) or (index is None and not folder.is_dir()): continue
        ident=IDENTITY.get(folder,folder)
        library=ident.parent.parent.name=="data"
        star_dir=ident.parent.parent.parent if library else ident.parent.parent
        star=star_dir.name; cadence_name=ident.parent.name
        if not re.fullmatch(r"TIC_\d+",star,re.I) or (selected is not None and star.upper() not in selected): continue
        cadence=cadence_from_name(cadence_name)
        if cadences and (cadence is None or not any(np.isclose(cadence,c) for c in cadences)): continue
        key=f"{star}/{cadence_name}"
        if key in seen: raise ValueError(f"Více vstupních kopií dvojice {key}; zvol jednoznačný kořen dat")
        seen.add(key)
        paths=sorted((folder/name for name in index[1]) if index else folder.glob("segment_*.txt"),
                     key=lambda p:[int(s) if s.isdigit() else s for s in re.split(r"(\d+)",p.name)])
        if limit: paths=paths[:limit]
        # Keep the raw data tree readable.  With --results-in-tic each group
        # writes to TIC_.../tess_ls_results/<cadence>/, while the global run
        # manifest and lock remain in --out.  The default layout is unchanged.
        # Knihovna hvězd: výsledky vždy u hvězdy v TIC_…/analyza/<kadence>.
        group_output=(star_dir/("analyza" if library else "tess_ls_results")/cadence_name
                      if results_in_tic else out/star/cadence_name)
        if results_in_tic and not Path(os.path.abspath(group_output)).is_relative_to(root):
            raise ValueError(f"Výsledky {key} by se zapsaly mimo zvolenou složku ({group_output}); zastaveno.")
        groups.append(dict(group=key,star=star,cadence_folder=cadence_name,cadence_s=cadence,
            stitched=str(folder.parent/"stitched.txt"),segments=list(map(str,paths)),
            manual_reference=str(folder.parent/"reference_frequencies.txt"),output=str(group_output),
            **({"segment_index":str(index[0])} if index else {})))
    if group_limit: groups=groups[:group_limit]
    if not groups: raise ValueError("Nenalezeny indexy segmentů ani složky TIC_číslo/kadence/s_chybami. Zkontroluj --root a --cadences.")
    return groups


def group_process(group,cfg,execution):
    with output_store(group["output"]):
        return process_with_store(group,cfg,execution)


def process_with_store(group,cfg,execution):
    label=group["group"]; out=Path(group["output"]); out.mkdir(parents=True,exist_ok=True)
    start=time.monotonic(); errors=[]; plot_errors=[]; images=[]; reused=0; completed=0
    selected_modes=execution["mode"]
    failed_fits=0; segments_processed=0; stage_identity=None; stage_started=None
    segment_modes=[m for m in selected_modes if m in ("pm","track")]
    fits_total=len(group["segments"])*len(segment_modes)
    plot_level=execution.get("plot_level","all")
    spectrum_cache=execution.get("spectrum_cache",False)
    detail_plots=execution["plots"] and plot_level=="all"
    timings={}; timing_calls={}
    @contextlib.contextmanager
    def measured(name):
        tick=time.monotonic()
        try: yield
        finally:
            timings[name]=timings.get(name,0.)+time.monotonic()-tick
            timing_calls[name]=timing_calls.get(name,0)+1
    def export_segments():
        with measured("exports"):
            for analysis,rows in rows_by_mode.items():
                if rows: write_csv(out/f"{analysis}.csv",rows)
    def stage(name,**values):
        nonlocal stage_identity,stage_started
        updated=datetime.now(timezone.utc).isoformat()
        identity=(name,values.get("segment"))
        if identity!=stage_identity: stage_identity=identity; stage_started=updated
        atomic_json(out/"progress.json",dict(stage=name,updated_utc=updated,stage_started_utc=stage_started,
            run_id=execution.get("_progress_run_id"),fits_completed=completed,fits_reused=reused,
            fits_failed=failed_fits,fits_total=fits_total,segments_total=len(group["segments"]),
            segments_processed=segments_processed,**values))
    log(label,"načítám celou stitched křivku")
    stage("loading_stitched")
    with measured("load_stitched"):
        curve=read_curve(group["stitched"],group["cadence_s"])
    manual=Path(group["manual_reference"]); manual=manual if manual.is_file() else None
    indexed=None; bounds={}; checks=()
    if group.get("segment_index"):
        indexed,bounds,input_snapshot,checks=indexed_segments(group,curve)
    else:
        input_snapshot=[(path,file_hash(path) if Path(path).is_file() else None) for path in group["segments"]]
    export_key=digest([curve.meta["sha256"],input_snapshot,cfg,selected_modes,file_hash(manual) if manual else None])
    try: old_export=read_json(out/"exports_state.json")
    except (OSError,ValueError): old_export=None
    if old_export and old_export.get("key")!=export_key:
        raise ValueError("Změnily se vstupy nebo nastavení výsledků. Pro nový výpočet použij nový --out; předchozí výsledky se automaticky nearchivují ani nemažou.")
    atomic_json(out/"exports_state.json",dict(key=export_key,state="running",modes=selected_modes,input_snapshot=input_snapshot))
    refkey=digest([VERSION,curve.meta["sha256"],cfg,file_hash(manual) if manual else None])
    refdir=out/"jobs"/("reference_"+refkey[:20])
    retained={"inputs.json","summary.json","progress.json",stored_key(refdir/"done.json")}
    stage("reference",directory=str(refdir),n_points=len(curve.t))
    with measured("reference"):
        reference=reference_fit(curve,cfg,refdir,refkey,label,manual,spectrum_cache=spectrum_cache)
    nyquist_mode=execution.get("nyquist","check")
    if nyquist_mode!="off":
        # Super-Nyquist kontrola; v režimu "check" reference beze změny (jen nyquist.json).
        from nyquist import resolve_reference
        with measured("nyquist"):
            reference,nyquist_report=resolve_reference(curve,reference,cfg,apply=nyquist_mode=="resolve",
                fit_model=fit_model,fmax=execution.get("nyquist_fmax",100.),log=lambda m:log(label,m))
        atomic_json(out/"nyquist.json",nyquist_report)
    if file_hash(group["stitched"])!=curve.meta["sha256"]: raise ValueError("stitched se během výpočtu změnil")
    reference_signature=digest(reference)
    atomic_json(out/"reference.json",reference)
    atomic_json(out/"inputs.json",dict(group=group,reference_input=curve.meta,reference_job=str(refdir),config=cfg))
    if detail_plots:
        try:
            stage("reference_plot")
            original=(refdir/"step_01/spectrum",digest([refkey,None,1])) if manual is None else None
            with measured("plots_reference"):
                images.append(spectrum_plot(curve,reference,cfg,refdir/"plot_spectra",out/"graphs/reference.png",refkey,label+" | reference",original,spectrum_cache=spectrum_cache))
        except Exception as exc: plot_errors.append(dict(stage="reference_plot",error=str(exc)))
    if "fm" in selected_modes:
        stage("fm")
        fmkey=digest([refkey,reference_signature,"fm"]); fmdir=out/"jobs"/("fm_"+fmkey[:20])
        try:
            with measured("fm"):
                fm=fm_analysis(curve,reference,cfg,fmdir,fmkey,label,spectrum_cache=spectrum_cache)
            write_csv(out/"fm.csv",fm["rows"])
            retained.add(stored_key(fmdir/"done.json"))
            if execution["plots"]:
                try:
                    stage("fm_plot")
                    with measured("plots_fm"):
                        images.append(fm_plot(fm,out/"graphs/fm.png",label))
                except Exception as exc: plot_errors.append(dict(stage="fm_plot",error=str(exc)))
        except Exception as exc:
            errors.append(dict(stage="fm",error=str(exc))); log(label,"FM: "+str(exc))
    rows_by_mode={m:[] for m in selected_modes if m in ("pm","track")}
    if rows_by_mode and not group["segments"]: errors.append(dict(stage="segments",error="Nenalezen žádný segment_*.txt"))
    # Reference arrays no longer needed during segment jobs.
    del curve
    for count,path in enumerate(group["segments"],1):
        if not rows_by_mode: break
        stage("loading_segment",segment=Path(path).name,index=count,total=len(group["segments"]))
        try:
            with measured("load_segments"):
                segment=(read_curve(path,group["cadence_s"]) if indexed is None
                         else read_indexed_segment(path,indexed,bounds,group["cadence_s"]))
        except Exception as exc:
            errors.append(dict(stage="input",segment=Path(path).name,error=str(exc)))
            failed_fits+=len(segment_modes); segments_processed=count; stage("segments"); continue
        if not np.isclose(segment.meta["cadence_s"],reference["meta"]["cadence_s"],rtol=.01):
            errors.append(dict(stage="input",segment=Path(path).name,error="Kadence segmentu neodpovídá referenci"))
            failed_fits+=len(segment_modes); segments_processed=count; stage("segments"); continue
        if segment.t[0]<reference["meta"]["t_start_btjd"]-1e-5 or segment.t[-1]>reference["meta"]["t_end_btjd"]+1e-5:
            errors.append(dict(stage="input",segment=Path(path).name,error="Segment leží mimo časový rozsah stitched"))
            failed_fits+=len(segment_modes); segments_processed=count; stage("segments"); continue
        for mode in rows_by_mode:
            key=digest([VERSION,cfg,mode,segment.meta["sha256"],reference_signature])
            directory=out/"jobs"/(mode+"_"+Path(path).stem+"_"+key[:16]); checkpoint_folder(directory)
            stage(mode,segment=Path(path).name,index=count,total=len(group["segments"]))
            fit_counted=False
            try:
                with measured("fit_"+mode):
                    result=cached(directory/"done.json",key)
                    if result is None:
                        result=segment_analysis(segment,reference,cfg,mode)
                        if indexed is None and file_hash(path)!=segment.meta["sha256"]:
                            raise ValueError("Segment se během fitu změnil")
                        # Keep the durable checkpoint after EVERY completed fit.
                        record(directory/"done.json",key,result)
                    else: reused+=1
                rows_by_mode[mode].extend(result["rows"]); completed+=1
                retained.add(stored_key(directory/"done.json"))
                fit_counted=True
                stage(mode,segment=Path(path).name,index=count,total=len(group["segments"]))
                # Rebuilding growing CSVs after every fit adds quadratic work.
                # Checkpoints above remain per-fit; exports are reconstructible.
                if completed==1 or completed%CSV_EXPORT_INTERVAL==0: export_segments()
                if detail_plots:
                    try:
                        stage(mode+"_plot",segment=Path(path).name,index=count,total=len(group["segments"]))
                        plotcache=out/"jobs"/("spectrum_"+segment.meta["sha256"][:20])
                        with measured("plots_"+mode+"_segments"):
                            image=spectrum_plot(segment,result["fit"],cfg,plotcache,
                                out/"graphs"/mode/(Path(path).stem+".png"),key,label+" | "+Path(path).stem+" | "+mode.upper(),spectrum_cache=spectrum_cache)
                        images.append(image)
                    except Exception as exc: plot_errors.append(dict(stage=mode+"_plot",segment=Path(path).name,error=str(exc)))
                log(label,f"{count}/{len(group['segments'])} {Path(path).name} {mode}: hotovo")
            except Exception as exc:
                if not fit_counted: failed_fits+=1
                error=dict(stage=mode,segment=Path(path).name,error=str(exc)); errors.append(error)
                log(label,f"{mode} {Path(path).name}: {exc}")
                stage(mode,segment=Path(path).name,index=count,total=len(group["segments"]))
        segments_processed=count; stage("segments")
    stage("summary_plots" if execution["plots"] else "exports")
    spectrum_curve=None
    for mode,rows in rows_by_mode.items():
        with measured("exports"): write_csv(out/f"{mode}.csv",rows)
        if execution["plots"] and rows:
            if mode=="pm" and spectrum_curve is None:
                # Křivka byla kvůli paměti uvolněna; pro spektrum okolí ji načteme znovu.
                try: spectrum_curve=read_curve(group["stitched"],group["cadence_s"])
                except Exception as exc: plot_errors.append(dict(stage="pm_neighbourhood",error=str(exc)))
            try:
                with measured("plots_summary"):
                    images.append(evolution_plot(rows,mode,out/f"graphs/{mode}_evolution.png",label,
                                                 curve=spectrum_curve if mode=="pm" else None,reference=reference))
            except Exception as exc: plot_errors.append(dict(stage=mode+"_evolution",error=str(exc)))
    if execution["plots"] and rows_by_mode and plot_level=="all":
        try:
            with measured("plots_summary"):
                image=combined_evolution_plot(rows_by_mode,out/"graphs/combined_evolution.png",label)
            if image: images.append(image)
        except Exception as exc:
            plot_errors.append(dict(stage="combined_evolution",segment="",error=str(exc)))
    if any(file_hash(path)!=sha for path,sha in checks):
        raise ValueError("Index segmentů se změnil během analýzy; export není potvrzený.")
    if file_hash(group["stitched"])!=reference["meta"]["sha256"]:
        errors.append(dict(stage="input",error="stitched se během analýzy změnil; výsledky musí být znovu ověřeny"))
    report=dict(group=label,status="completed" if not errors and not plot_errors else "needs_attention",
        fits_completed=completed,fits_reused=reused,errors=len(errors),plot_errors=len(plot_errors),
        elapsed_seconds=time.monotonic()-start,output=str(out),images=[p for p in images if p],
        reference_status="requires_review",reference_points=reference["meta"]["n_points"])
    report.update(fits_total=fits_total,fits_failed=failed_fits,segments_total=len(group["segments"]),
                  segments_processed=segments_processed,run_id=execution.get("_progress_run_id"))
    report["analysis_modes"]=selected_modes
    report["plot_level"]=plot_level if execution["plots"] else "none"
    report["spectrum_cache"]=spectrum_cache
    report["runner_revision"]=RUNNER_REVISION
    if errors: report["error_details"]=errors
    if plot_errors: report["plot_error_details"]=plot_errors
    timings["other"]=max(0.,report["elapsed_seconds"]-sum(timings.values()))
    report["timings_seconds"]=timings; report["timing_calls"]=timing_calls
    plots_seconds=sum(value for name,value in timings.items() if name.startswith("plots_"))
    log(label,"Časy [s]: reference={:.2f}, FM={:.2f}, segmentové fity={:.2f}, grafy={:.2f}, celkem={:.2f}; převzato {}/{} segmentových fitů".format(
        timings.get("reference",0.),timings.get("fm",0.),timings.get("fit_pm",0.)+timings.get("fit_track",0.),
        plots_seconds,report["elapsed_seconds"],reused,completed))
    stage(report["status"]); atomic_json(out/"summary.json",report)
    atomic_json(out/"exports_state.json",dict(key=export_key,state=report["status"],modes=selected_modes,input_snapshot=input_snapshot))
    if report["status"]=="completed":
        retained.update(stored_key(Path(p).with_suffix(".json")) for p in images if p)
        _STORE.retain(retained)
    return report


def worker(group,cfg,execution,queue):
    try:
        result=group_process(group,cfg,execution); queue.put(result)
    except KeyboardInterrupt: queue.put(dict(group=group["group"],status="interrupted",output=group["output"],run_id=execution.get("_progress_run_id")))
    except Exception as exc:
        out=Path(group["output"]); out.mkdir(parents=True,exist_ok=True)
        atomic_bytes(out/"error.txt",traceback.format_exc().encode("utf-8"))
        result=dict(group=group["group"],status="error",error=str(exc),output=group["output"],run_id=execution.get("_progress_run_id"))
        try:
            with output_store(out):atomic_json(out/"summary.json",result)
        finally:
            queue.put(result); log(group["group"],"CHYBA: "+str(exc))


def execute_groups(groups,cfg,execution,root):
    execution={**execution,"_progress_run_id":datetime.now(timezone.utc).isoformat()+f"_{os.getpid()}"}
    results={}; ctx=mp.get_context("spawn"); queue=ctx.Queue(); active={}; waiting=list(groups)
    progress=RunProgress(groups,execution,root,execution["_progress_run_id"])
    def checkpoint(state="running"): progress.update(results,state=state,force=True)
    checkpoint()
    try:
        while waiting or active:
            while waiting and len(active)<execution["workers"]:
                group=waiting.pop(0); process=ctx.Process(target=worker,args=(group,cfg,execution,queue))
                process.start(); active[group["group"]]=(process,group)
                results[group["group"]]=dict(group=group["group"],status="running",output=group["output"]); checkpoint()
            # Do not rely on Queue.empty(): consume only explicit get_nowait failures.
            import queue as queue_module
            while True:
                try:
                    result=queue.get_nowait(); results[result["group"]]=result; checkpoint()
                except queue_module.Empty: break
            for key,(process,group) in list(active.items()):
                if not process.is_alive():
                    process.join()
                    # Queue feeder may arrive just after process exit; fallback to atomic summary.
                    if results[key]["status"]=="running":
                        try:
                            if process.exitcode!=0: raise ValueError("worker exit")
                            results[key]=read_group_status(group["output"],"summary.json")
                            if results[key].get("run_id")!=execution["_progress_run_id"]: raise ValueError("stale summary")
                        except (OSError,ValueError): results[key]=dict(group=key,status="error",error=f"Worker skončil s kódem {process.exitcode}",output=group["output"])
                    del active[key]; checkpoint()
            progress.update(results)
            if active: time.sleep(.15)
        checkpoint("completed" if all(r["status"]=="completed" for r in results.values()) else "needs_attention")
    except KeyboardInterrupt:
        for process,group in active.values():
            if process.is_alive(): process.terminate()
        for process,group in active.values():
            process.join(timeout=3)
            if process.is_alive(): process.kill(); process.join(timeout=2)
            if results[group["group"]]["status"]=="running":
                results[group["group"]]=dict(group=group["group"],status="interrupted",output=group["output"])
        checkpoint("interrupted"); raise
    finally: queue.close()
    return [results[g["group"]] for g in groups]


class ReferencePlotProgress:
    """Progress for reference images only; never touches analysis progress/files."""
    def __init__(self,root,total,interval):
        self.root=Path(root); self.interval=interval; self.started=time.monotonic()
        self.stage_started=self.started; self.last_console=-math.inf; self.last_file=-math.inf
        self.lock=threading.RLock(); self.stop=threading.Event(); self.thread=None
        self.values=dict(state="running",total=total,processed=0,created=0,reused=0,failed=0,
                         group="",stage="starting",block=None,blocks_total=None)

    def publish(self,force=False):
        with self.lock:
            now=time.monotonic()
            if not force and now-self.last_file<PROGRESS_FILE_INTERVAL: return
            values=dict(self.values,updated_utc=datetime.now(timezone.utc).isoformat(),
                        elapsed_seconds=now-self.started,stage_seconds=now-self.stage_started)
            percent=100*values["processed"]/values["total"] if values["total"] else 0.
            headline=(f"Referenční grafy: zpracováno {values['processed']}/{values['total']} ({percent:.1f} %); "
                      f"nové {values['created']}; převzaté {values['reused']}; chyby {values['failed']}")
            names=dict(starting="spouštění",checking="kontrola uložené reference a vstupu",
                       loading="načítání stitched",original_spectrum="spektrum původních dat",
                       residual_spectrum="spektrum reziduí",rendering="vykreslování PNG",
                       done="graf hotov",cached="graf převzat",error="chyba")
            detail=f"{values['group']} | {names.get(values['stage'],values['stage'])} | etapa {duration_text(values['stage_seconds'])}"
            if values.get("blocks_total"):
                actions=dict(checking="kontrola",computing="výpočet",done="dokončeno")
                detail+=(f" | blok {values['block']}/{values['blocks_total']}: "
                         f"{actions.get(values.get('block_action'),values.get('block_action',''))}")
                detail+=f" | frekvence {values.get('frequencies_done',0):,}/{values.get('frequencies_total',0):,}"
            lines=["DOKRESLOVÁNÍ REFERENČNÍCH GRAFŮ",f"Stav: {values['state']}",
                   "Aktualizace: "+values["updated_utc"],headline,detail,
                   "Celkový čas: "+duration_text(values["elapsed_seconds"]),
                   "Procento znamená zpracované referenční obrázky, nikoli podíl času.",
                   "Frekvence jsou dokončené body mřížky aktuálního spektra; blok může dlouho běžet.",
                   "Tento režim nespouští žádný fit ani segmentovou analýzu."]
            atomic_bytes(self.root/"PRUBEH_GRAFU.txt",("\n".join(lines)+"\n").encode("utf-8"))
            atomic_json(self.root/"prubeh_grafu_reference.json",values)
            self.last_file=now
            if force or (self.interval>0 and now-self.last_console>=self.interval):
                log("GRAFY",headline); log("GRAFY",detail)
                self.last_console=now

    def update(self,values=None,force=False,**kwargs):
        with self.lock:
            incoming={**(values or {}),**kwargs}
            changed=(incoming.get("stage",self.values["stage"])!=self.values["stage"] or
                     incoming.get("group",self.values["group"])!=self.values["group"])
            if changed:
                self.stage_started=time.monotonic()
            self.values.update(incoming)
            self.publish(force or changed)

    def start(self):
        self.publish(True)
        def heartbeat():
            while not self.stop.wait(PROGRESS_FILE_INTERVAL):
                try: self.publish()
                except OSError as exc:
                    log("GRAFY",f"Nelze zapsat průběh grafů: {exc}"); return
        self.thread=threading.Thread(target=heartbeat,daemon=True); self.thread.start()

    def close(self,state):
        self.stop.set()
        if self.thread is not None: self.thread.join(timeout=2)
        self.update(state=state,force=True)


def reference_plots_only(previous,root,cfg,cadences=None,group_limit=None,interval=30.,*,spectrum_cache=True):
    """Render saved references only. Missing/stale fits are errors, never refitted.

    The run manifest, exports, segment checkpoints and analysis summaries remain
    byte-identical. Only PNGs, their spectral cache and dedicated plot reports
    are written. Existing chunk signatures are shared with the normal plot path.
    """
    groups=list(previous.get("groups",[]))
    if cadences:
        groups=[g for g in groups if g.get("cadence_s") is not None and
                any(np.isclose(g["cadence_s"],c) for c in cadences)]
    if group_limit: groups=groups[:group_limit]
    if not groups: raise ValueError("V uloženém běhu nejsou reference pro zvolený výběr kadencí.")
    rows=[]; state="completed"
    with output_lock(root):
        progress=ReferencePlotProgress(root,len(groups),interval); progress.start()
        log("GRAFY","Pouze reference.png, postupně po jedné dvojici. Žádné fity, FM ani segmentové grafy se nespouštějí.")
        try:
            for group in groups:
                curve=None; label=group["group"]; out=Path(group["output"])
                progress.update(group=label,stage="checking",block=None,blocks_total=None,force=True)
                row=dict(group=label,status="error",image=str(out/"graphs/reference.png"),error="")
                try:
                    with output_store(out,create=False):
                        reference=read_json(out/"reference.json"); inputs=read_json(out/"inputs.json")
                        if inputs.get("config")!=cfg:
                            raise ValueError("Uložená reference má jiné nastavení; žádný nový fit nebyl spuštěn.")
                        if inputs.get("group",{}).get("group")!=label:
                            raise ValueError("Uložená reference patří jiné dvojici TIC/kadence.")
                        refdir=Path(inputs["reference_job"])
                        saved=read_json(refdir/"done.json"); refkey=saved["key"]
                        stored=cached(refdir/"done.json",refkey)
                        if stored is None or digest(stored)!=digest(reference):
                            raise ValueError("Reference nebo její checkpoint chybí, je poškozený nebo se neshoduje; fit se neopakuje.")
                        if file_hash(group["stitched"])!=reference["meta"]["sha256"]:
                            raise ValueError("stitched.txt se liší od dat uložené reference; fit se neopakuje.")
                        if not np.isclose(reference["meta"]["cadence_s"],group["cadence_s"],rtol=.01):
                            raise ValueError("Kadence uložené reference neodpovídá zvolené dvojici.")
                        image=Path(row["image"])
                        plotkey=digest([refkey,SPECTRUM_PLOT_VERSION,reference])
                        if figure_cached(image,plotkey):
                            row["status"]="reused"
                        else:
                            progress.update(stage="loading",force=True)
                            curve=read_curve(group["stitched"],group["cadence_s"])
                            if curve.meta["sha256"]!=reference["meta"]["sha256"]:
                                raise ValueError("stitched.txt se změnil během čtení; fit se neopakuje.")
                            original=(refdir/"step_01/spectrum",digest([refkey,None,1])) if (refdir/"step_01/spectrum").is_dir() else None
                            spectrum_plot(curve,reference,cfg,refdir/"plot_spectra",image,refkey,
                                          label+" | reference",original,progress=progress.update,spectrum_cache=spectrum_cache)
                            if file_hash(group["stitched"])!=reference["meta"]["sha256"]:
                                raise ValueError("stitched.txt se změnil během vykreslování.")
                            row["status"]="created"
                except Exception as exc:
                    row["error"]=str(exc); log("GRAFY",f"{label}: {exc}")
                finally:
                    del curve
                rows.append(row)
                counts={kind:sum(r["status"]==kind for r in rows) for kind in ("created","reused","error")}
                stage={"created":"done","reused":"cached","error":"error"}[row["status"]]
                progress.update(processed=len(rows),created=counts["created"],reused=counts["reused"],
                                failed=counts["error"],stage=stage,block=None,blocks_total=None,force=True)
                write_csv(Path(root)/"prehled_grafu_reference.csv",rows,["group","status","image","error"])
            if any(r["status"]=="error" for r in rows): state="needs_attention"
        except KeyboardInterrupt:
            state="interrupted"
        except BaseException:
            state="error"; raise
        finally:
            progress.close(state)
        log("GRAFY",f"Přehled grafů: {Path(root)/'prehled_grafu_reference.csv'}")
        return 130 if state=="interrupted" else 0 if state=="completed" else 1


DEFAULTS=dict(nfreq=5,fmin=0.,fmax=None,oversample=5.,spectrum_chunk=150000,max_frequency_points=12000000,
    ls_method="fast",peak_candidates=3,refine_rayleigh=.6,min_significance=5.,max_nfev=60,
    chunk_points=32768,error_scale="inflate",fm_period=None,fm_period_min=20.,fm_period_max=None,
    fm_carriers=3,fm_order=1,fm_candidates=3)


def parser():
    p=argparse.ArgumentParser(description="TESS: weighted Lomb–Scargle, TRACK, PM, FM; no Period04",allow_abbrev=False)
    p.add_argument("--root","--segments",dest="root",type=Path,help="Kořen nad TIC_..., jedna hvězda, kadence nebo s_chybami")
    p.add_argument("--out",type=Path,help="Výstupní složka; stejné nastavení automaticky naváže")
    p.add_argument("--resume",type=Path,help="Existující výstupní složka s run.json")
    p.add_argument("--reference-plots-only",action="store_true",
                   help="S --resume doplní jen reference.png z uložených fitů; žádný fit ani segmenty se nepočítají. Vlastní průběh grafů.")
    p.add_argument("--mode",nargs="+",choices=["pm","track","fm","all"],help="pm=pevné frekvence; track=volné segmentové frekvence; fm=orbitální multip­lety; lze kombinovat")
    p.add_argument("--workers",type=int,help="Počet současně zpracovávaných dvojic hvězda/kadence; výchozí 1")
    p.add_argument("--progress-every",type=float,help="Interval souhrnu v terminálu v sekundách (30); 0 vypne jen tento výpis, PRUBEH.txt se obnovuje dál")
    p.add_argument("--limit",type=int,help="Prvních N segmentů každé dvojice; 0=všechny; neomezuje stitched ani FM")
    p.add_argument("--group-limit",type=int,help="Prvních N dvojic hvězda/kadence; 0=všechny")
    p.add_argument("--cadences",nargs="+",type=float,help="Vybrané kadence v sekundách, např. 120 200 600")
    p.add_argument("--nyquist",choices=("off","check","resolve"),
                   help="Super-Nyquist: check = jen zpráva nyquist.json; resolve = jasné aliasy nahradit skutečnou frekvencí (výchozí check)")
    p.add_argument("--nyquist-fmax",type=float,help="Nejvyšší zkoumaná skutečná frekvence v d^-1 (výchozí 100)")
    p.add_argument("--results-in-tic",action=argparse.BooleanOptionalAction,default=None,
                   help="Výsledky dvojic uloží do TIC_.../tess_ls_results/<kadence>/; globální přehled zůstane v --out")
    p.add_argument("--plots",action=argparse.BooleanOptionalAction,default=None,help="PNG grafy; výchozí ano")
    p.add_argument("--plot-level",choices=["summary","all"],help="summary: souhrnné grafy PM, TRACK a FM (výchozí); all: také reference a každý segment")
    p.add_argument("--plots-pdf",action=argparse.BooleanOptionalAction,default=None,help="Jedno společné PDF ze stejných PNG; výchozí ne")
    p.add_argument("--spectrum-cache",action=argparse.BooleanOptionalAction,default=None,
                   help="Ukládat bloky periodogramů (standardně vypnuto). Hotové fity a PM kovariance zůstávají v mezivýsledcích.")
    p.add_argument("--recursive",action="store_true",help=argparse.SUPPRESS)
    p.add_argument("--list-only",action="store_true",help="Jen vypíše nalezené dvojice bez analýzy")
    p.add_argument("--tic-list",type=Path,help="Volitelný seznam číselných TIC; vlastní výstup s vlastním run.json.")
    descriptions=dict(nfreq="Maximum kandidátů referenčních frekvencí (5)",fmin="Dolní mez v d^-1 (0)",
        fmax="Horní mez v d^-1; jinak 86400/(2*kadence_s)",oversample="Počet kroků na 1/T (5); jemnější lokální kontrola následně",
        spectrum_chunk="Frekvencí v jednom uloženém bloku LS (150000)",max_frequency_points="Ochranný limit celkové mřížky (12000000)",
        peak_candidates="Počet píků ověřovaných přímým LS v každém kroku (3)",refine_rayleigh="Poloviční šířka lokálního fitu v 1/T (.6)",
        min_significance="Pracovní práh amplituda/formální chyba (5); není Period04 S/N ani FAP",
        max_nfev="Maximum iterací nonlinear fitu (60)",chunk_points="Velikost bloků pro vážený fit (32768)",
        fm_period="Volitelná známá orbitální perioda ve dnech; zpřesní se lokálně; platí pro všechny zvolené dvojice",
        fm_period_min="Nejkratší hledaná FM perioda ve dnech (20)",fm_period_max="Nejdelší hledaná FM perioda; jinak T/2",
        fm_carriers="Nejvýše N oddělených kandidátních nosných módů pro FM (3)",fm_order="Řád multipletu: 1 triplet, 2 quintuplet",
        fm_candidates="Počet kandidátních orbitálních rozestupů pro společný fit (3)")
    ints={"nfreq","spectrum_chunk","max_frequency_points","peak_candidates","max_nfev","chunk_points","fm_carriers","fm_order","fm_candidates"}
    for name,description in descriptions.items(): p.add_argument("--"+name.replace("_","-"),type=int if name in ints else float,help=description)
    p.add_argument("--ls-method",choices=["fast","cython"],help="fast pro celý rozsah + přímé ověření píků; cython je pomalá přímá kontrola")
    p.add_argument("--error-scale",choices=["inflate","absolute"],help="inflate: covariance zvětšena při chi2/dof>1; absolute: zadané sigma bez změny")
    return p


def main(argv=None):
    p=parser(); args=p.parse_args(argv)
    if args.resume and (args.root or args.out): p.error("--resume nekombinuj s --root nebo --out")
    if args.reference_plots_only and not args.resume:
        p.error("--reference-plots-only vyžaduje --resume s hotovou uloženou analýzou")
    if args.reference_plots_only:
        if args.mode is not None or args.limit is not None or args.results_in_tic is not None:
            p.error("Při --reference-plots-only neměň --mode, --limit ani --results-in-tic; použij --cadences nebo --group-limit")
        if args.workers is not None and args.workers!=1:
            p.error("--reference-plots-only zpracovává grafy postupně; použij --workers 1 nebo přepínač vynech")
        if args.plots is False or args.plots_pdf is True:
            p.error("--reference-plots-only tvoří PNG; nekombinuj s --no-plots nebo --plots-pdf")
    previous=None
    if args.resume:
        out=args.resume.expanduser().resolve(); previous=read_json(out/"run.json")
        root=Path(previous["root"])
    else:
        if args.root is None: p.error("Zadej --root, nebo --resume")
        root=args.root.expanduser().resolve()
        base=root.parent.parent if root.name=="s_chybami" else root
        out=args.out.expanduser().resolve() if args.out else base/"tess_ls_results"
        if (out/"run.json").is_file(): previous=read_json(out/"run.json")
    if root==out: p.error("Výstup musí mít vlastní podadresář")
    tics = previous.get("studio_tics") if previous else None
    if args.tic_list is not None:
        try:
            requested = list(dict.fromkeys(str(int(x.strip())) for x in args.tic_list.read_text(encoding="utf-8-sig").splitlines() if x.strip()))
            if not requested or any(int(t) <= 0 for t in requested):
                raise ValueError("Chybí kladná TIC.")
        except (OSError, ValueError) as e:
            p.error(f"Nelze načíst výběr TIC: {e}")
        if previous is not None and requested != tics:
            p.error("Uložená analýza patří jinému výběru TIC. Použij jiný výstup.")
        tics = requested
    cfg={k:(getattr(args,k) if getattr(args,k) is not None else previous["config"][k] if previous else v) for k,v in DEFAULTS.items()}
    versions=dict(script=VERSION,numpy=np.__version__,scipy=scipy.__version__,astropy=astropy.__version__)
    if previous and (previous["config"]!=cfg or previous["root"]!=str(root) or previous["versions"]!=versions):
        p.error("Výstup patří jiným datům, nastavení nebo verzím. Pro změnu analýzy použij nový --out; starý výstup se nepřepíše.")
    old=previous.get("execution",{}) if previous else {}
    defaults=dict(mode=["all"],workers=1,limit=None,group_limit=None,cadences=None,
                  results_in_tic=True,plots=True,plots_pdf=False,plot_level="summary",progress_every=30.,spectrum_cache=False,
                  nyquist="check",nyquist_fmax=100.)
    execution={k:(getattr(args,k) if getattr(args,k) is not None else old.get(k,v)) for k,v in defaults.items()}
    if "all" in execution["mode"]: execution["mode"]=["track","pm","fm"]
    execution["mode"]=list(dict.fromkeys(execution["mode"]))
    if execution["plots_pdf"]: execution["plots"]=True
    if execution["workers"]<1: p.error("workers musí být >=1")
    if not math.isfinite(execution["progress_every"]) or execution["progress_every"]<0:
        p.error("progress-every musí být konečné nezáporné číslo (0 vypne souhrn v terminálu)")
    for k in ("limit","group_limit"):
        if execution[k] is not None and execution[k]<0: p.error(k+" musí být >=0 (0=všechny)")
    for k,v in cfg.items():
        if isinstance(v,(int,float)) and (not math.isfinite(v) or (v<0 if k=="fmin" else v<=0)):
            p.error(k+" má neplatnou hodnotu")
    if cfg["oversample"]<3: p.error("oversample musí být >=3; jinak hrozí minutí úzkých píků")
    if cfg["fm_order"] not in (1,2): p.error("fm-order musí být 1 nebo 2")
    if cfg["fmax"] is not None and cfg["fmax"]<=cfg["fmin"]: p.error("fmax musí být > fmin")
    if execution["cadences"] and any(c<=0 or not math.isfinite(c) for c in execution["cadences"]): p.error("Neplatné kadence")
    if args.reference_plots_only:
        return reference_plots_only(previous,out,cfg,args.cadences,args.group_limit,
                                    execution["progress_every"],spectrum_cache=execution["spectrum_cache"])
    if execution["plots"]: plot_modules()
    groups=discover(root,out,execution["cadences"],execution["group_limit"],execution["limit"],
                    execution["results_in_tic"],tics=tics)
    if tics:
        missing = sorted(set(tics) - {str(int(g["star"][4:])) for g in groups}, key=int)
        if missing:
            log("RUN", f"{len(missing)} TIC nemá objevené vstupy v tomto výběru (nebo je mimo limit): "
                       + ", ".join(missing[:25]) + ("…" if len(missing) > 25 else ""))
    for g in groups: log(g["group"],f"{len(g['segments'])} vybraných segmentů; stitched: {g['stitched']}")
    if args.list_only: return 0
    out.mkdir(parents=True,exist_ok=True)
    with output_lock(out):
        manifest=dict(root=str(root),config=cfg,execution=execution,versions=versions,groups=groups,runner_revision=RUNNER_REVISION,
            created_utc=previous["created_utc"] if previous else datetime.now(timezone.utc).isoformat(),
            last_started_utc=datetime.now(timezone.utc).isoformat(),state="running")
        if tics is not None: manifest["studio_tics"] = tics
        atomic_json(out/"run.json",manifest)
        start_here=(
            "TESS LOMB–SCARGLE — RESULTS\n\nprehled.csv: status of all stars/cadences.\n"
            "PRUBEH.txt: current overall progress, workers, stages and fit counts (refreshed about every 5 s).\n"
            "Terminal summary: --progress-every 30; percentages are the number of processed pairs, not time.\n"
            "reference.json: reference from the whole stitched curve. pm.csv and exports_state.json: input of the review and orbits.\n"
            "track.csv: frequencies/amplitudes per segment. fm.csv: multiplet diagnostics.\n"
            "graphs/: summary PM, TRACK and FM plots. Detailed plots only with --plot-level all.\n"
            "mezivysledky.sqlite3: only the checkpoints in use, including PM covariances and the run state.\n"
            "Unused auxiliary tables and history are not created, not even in the database.\n"
            "Periodogram blocks are not stored by default. An interruption within a spectrum may repeat that step.\n\n"
        )
        if execution["results_in_tic"]:
            start_here+=(
                "With --results-in-tic the results of the individual pairs are in\n"
                "TIC_.../tess_ls_results/<cadence>/; this directory contains the global overview.\n\n"
            )
        start_here+=(
            "completed means a finished computation, not a confirmed binary.\n"
            "Neither LS power nor amplitude_significance is the S/N of Period04.\n"
            "Errors are local/formal; time-correlated noise is not fully included.\n"
            "PM frequencies are fixed. Phases are not automatically unwrapped across gaps.\n"
            "The FM delay estimate is only for a compatible circular orbit and alpha<1.\n"
            "In the CSV files phases are in cycles, frequencies in d^-1, time is BTJD/TDB from the input.\n"
            "When extending --limit check run.json; the summaries contain exactly the selected segments.\n"
            f"\nResume: python3 \"{Path(__file__).resolve()}\" --resume \"{out}\"\n"
        )
        atomic_bytes(out/"START_HERE.txt",start_here.encode("utf-8"))
        log("RUN",f"Výstup: {out}; režimy {execution['mode']}; pracovníků {execution['workers']}")
        try:
            reports=execute_groups(groups,cfg,execution,out)
            if execution["plots_pdf"]:
                images=[p for r in reports for p in r.get("images",[]) if Path(p).is_file()]
                log("RUN",f"PDF: {len(images)} uložených PNG")
                merge_pdf(images,out/"prehled_grafu.pdf")
            success=all(r["status"]=="completed" for r in reports)
            manifest.update(state="completed" if success else "needs_attention",reports=reports,
                            last_finished_utc=datetime.now(timezone.utc).isoformat())
            atomic_json(out/"run.json",manifest)
            log("RUN",f"Hotovo: {out/'prehled.csv'}. completed není fyzikální potvrzení.")
            return 0 if success else 1
        except KeyboardInterrupt:
            manifest["state"]="interrupted"; atomic_json(out/"run.json",manifest)
            log("RUN",f"Přerušeno. Hotové kroky zůstávají. Navázání: --resume \"{out}\"")
            return 130


if __name__=="__main__":
    mp.freeze_support()
    try: sys.exit(main())
    except Exception as exc:
        print("CHYBA: "+str(exc),file=sys.stderr); sys.exit(2)
