#!/usr/bin/env python3
"""Předběžné třídění hotových výsledků tess_lombscargle.py. Python 3.10+.

Vyžaduje NumPy a SciPy, které používá i hlavní analýza. Viz README_TESS_TRIDENI.txt.
Nespouští hlavní analýzu, nemění její soubory a neurčuje potvrzené dvojhvězdy.
Příklad: python3 tess_trideni.py --root /data/TESS --out /data/TESS/trideni
Kontrolní scénáře: python3 tess_trideni.py --self-test --out /data/test_trideni
"""
from __future__ import annotations

import argparse
import contextlib
import csv
import hashlib
import html
import io
import itertools
import json
import math
import os
from pathlib import Path
import re
import sys
import tempfile
from datetime import datetime, timezone

for _name in ("OPENBLAS_NUM_THREADS","MKL_NUM_THREADS","OMP_NUM_THREADS","NUMEXPR_NUM_THREADS"):
    os.environ[_name]=os.environ.get("TESS_TRIAGE_THREADS","1")
import numpy as np
import scipy
from scipy.optimize import minimize_scalar
from scipy.signal import find_peaks
from scipy.stats import chi2

VERSION="2026-10-18-triage-1"
INPUTS=("reference.csv","reference.json","pm.csv","track.csv","pm_combined.csv","fm.csv","fm.json","summary.json","exports_state.json")
SKIP={"jobs","history","graphs","s_chybami","period04","period04_vahy","PM_grafy","__pycache__"}
BAD={"weak_amplitude_formal_significance","phase_poorly_constrained","close_modes_below_segment_rayleigh",
     "ill_conditioned_model","phase_wrap_near_boundary","reference_phase_prediction_uncertain",
     "large_gap_within_segment","frequency_at_refinement_bound"}
LABELS={"kandidat_dvojhvezdy":"Kandidát dvojhvězdy", "promenne_pulzace":"Proměnné pulsace",
        "nejasne":"Nejasné / vyžaduje kontrolu", "nedostatecna_data":"Nedostatečná data",
        "bez_prukazne_zmeny":"Bez průkazné změny", "neuplne":"Nedokončená nebo nečitelná analýza"}


def number(value,default=math.nan):
    try: return float(value) if value not in (None,"") else default
    except (TypeError,ValueError): return default


def flags(value):
    if isinstance(value,list): return set(value)
    return {v.strip() for v in str(value or "").split(";") if v.strip()}


def clean(obj):
    if isinstance(obj,np.ndarray): return clean(obj.tolist())
    if isinstance(obj,np.generic): return clean(obj.item())
    if isinstance(obj,dict): return {str(k):clean(v) for k,v in obj.items()}
    if isinstance(obj,(list,tuple,set)): return [clean(v) for v in obj]
    if isinstance(obj,float) and not math.isfinite(obj): return None
    return obj


def digest(obj):
    return hashlib.sha256(json.dumps(clean(obj),sort_keys=True,ensure_ascii=False).encode()).hexdigest()


def atomic(path,data):
    path=Path(path);path.parent.mkdir(parents=True,exist_ok=True);temp=None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent,prefix=".triage_",delete=False) as f:
            temp=Path(f.name);f.write(data);f.flush();os.fsync(f.fileno())
        os.replace(temp,path)
    finally:
        if temp is not None: temp.unlink(missing_ok=True)


def save_json(path,value): atomic(path,json.dumps(clean(value),ensure_ascii=False,indent=2).encode("utf-8"))


def save_csv(path,rows,columns=None):
    columns=columns or list(dict.fromkeys(k for row in rows for k in row)) or ["tic","cadence","kategorie"]
    out=io.StringIO(newline="");writer=csv.DictWriter(out,fieldnames=columns,extrasaction="ignore")
    writer.writeheader()
    for row in rows:
        writer.writerow({k:"; ".join(map(str,v)) if isinstance(v,(list,set)) else clean(v) for k,v in row.items()})
    atomic(path,b"\xef\xbb\xbf"+out.getvalue().encode("utf-8"))


def cadence_seconds(name):
    match=re.fullmatch(r"(\d+(?:\.\d+)?)(s|sec|min)",name,re.I)
    return float(match[1])*(60 if match[2].lower()=="min" else 1) if match else None


def discover(root,out,cadences,selected=None):
    candidates={};errors=[]
    for current,dirs,files in os.walk(root,followlinks=False,onerror=lambda e:errors.append(str(e))):
        folder=Path(current)
        dirs[:]=sorted(d for d in dirs if d not in SKIP and not d.startswith(".") and not (folder/d).resolve().is_relative_to(out))
        if not set(files).intersection({"pm.csv","track.csv","reference.csv","fm.csv"}): continue
        parent=folder.parent;preferred=parent.name=="tess_ls_results"
        star=parent.parent.name if preferred else parent.name
        if not re.fullmatch(r"TIC_\d+",star,re.I): continue
        cadence=folder.name;seconds=cadence_seconds(cadence)
        if cadences and (seconds is None or not any(math.isclose(seconds,c,rel_tol=1e-9) for c in cadences)): continue
        star="TIC_"+str(int(star[4:]));key=(star,cadence)
        if selected is not None and star[4:] not in selected: continue
        candidates.setdefault(key,[]).append(dict(tic=star,cadence=cadence,cadence_s=seconds,folder=str(folder),preferred=preferred))
    selected=[]
    for key,items in candidates.items():
        best=max(i["preferred"] for i in items);items=[i for i in items if i["preferred"]==best]
        if len(items)>1:
            errors.append("Nejednoznačné výsledky "+"/".join(key)+": "+"; ".join(i["folder"] for i in items))
        else: selected.append(items[0])
    return sorted(selected,key=lambda i:(int(i["tic"][4:]),i["cadence_s"] or math.inf,i["cadence"])),errors


def load_bundle(folder):
    data={};hashes={};state_path=Path(folder)/"exports_state.json"
    state_before=state_path.read_bytes() if state_path.is_file() else None
    for name in INPUTS:
        path=Path(folder)/name
        if not path.is_file(): data[name]=None;hashes[name]=None;continue
        before=path.stat();raw=path.read_bytes();after=path.stat()
        if (before.st_size,before.st_mtime_ns,before.st_ino)!=(after.st_size,after.st_mtime_ns,after.st_ino):
            raise ValueError(f"{name} se právě mění; zopakuj třídění po dokončení analýzy")
        hashes[name]=hashlib.sha256(raw).hexdigest()
        text=raw.decode("utf-8-sig")
        data[name]=list(csv.DictReader(io.StringIO(text))) if name.endswith(".csv") else json.loads(text)
    if state_before!=(state_path.read_bytes() if state_path.is_file() else None):
        raise ValueError("Stav exportů se během čtení změnil; zopakuj třídění")
    return data,hashes


def valid_rows(rows,value,error,cfg,pm=False):
    result=[];seen=set()
    for row in rows:
        t,y,s=map(number,(row.get("t_mid_btjd"),row.get(value),row.get(error)))
        name=row.get("segment","")
        if name in seen: raise ValueError(f"Duplicitní segment {name} v jednom módu")
        seen.add(name)
        amp=number(row.get("amplitude"));sa=number(row.get("sigma_amplitude"))
        sn=amp/sa if sa>0 else number(row.get("amplitude_significance"))
        coverage=number(row.get("coverage"),1.)
        if not all(math.isfinite(v) for v in (t,y,s,sn)) or s<=0 or sn<cfg["min_significance"]: continue
        if coverage<cfg["min_coverage"] or flags(row.get("flags"))&BAD: continue
        if pm:
            phase=number(row.get("delta_phase_wrapped_cycles"))
            if not math.isfinite(phase): phase=-y*number(row.get("f_reference_d_inv"))/86400.
            if not math.isfinite(phase) or abs(phase)>=cfg["phase_limit"]: continue
        result.append(row)
    return sorted(result,key=lambda r:number(r.get("t_mid_btjd")))


def constant_stats(rows,value,error):
    y=np.array([number(r[value]) for r in rows]);s=np.array([number(r[error]) for r in rows])
    if len(y)<3: return dict(n=len(y),p_formal=None,p_loo_formal=None)
    w=1/s**2;mu=float(np.sum(w*y)/sum(w));r=y-mu;stat=float(np.sum(w*r*r));dof=len(y)-1
    # Exact weighted leave-one-out RSS; avoids subtracting nearly equal large frequencies.
    loo=np.maximum(0.,stat-w*r*r/np.maximum(1-w/sum(w),1e-15))
    p=max(1e-300,float(chi2.sf(stat,dof)));ploo=float(np.max(chi2.sf(loo,len(y)-2)))
    return dict(n=len(y),mean=mu,chi2=stat,reduced_chi2=stat/dof,p_formal=p,p_loo_formal=ploo,
                range_90_10=float(np.percentile(y,90)-np.percentile(y,10)))


def bh_adjust(values):
    """Benjamini-Hochberg adjustment of FORMAL p-values, not physical FAP."""
    if not values: return []
    p=np.asarray(values);order=np.argsort(p);m=len(p)
    sorted_q=np.minimum.accumulate((p[order]*m/np.arange(1,m+1))[::-1])[::-1]
    result=np.empty(m);result[order]=np.minimum(1.,sorted_q)
    return result.tolist()


def mode_arrays(rows):
    t=np.array([number(r["t_mid_btjd"]) for r in rows]);y=np.array([number(r["time_delay_wrapped_s"]) for r in rows])
    sigma=np.array([number(r["sigma_time_delay_conditional_s"]) for r in rows])
    spans=np.array([number(r.get("span_days"),0.) for r in rows])
    return t,y,sigma,spans


def trend_basis(t):
    return np.column_stack((np.ones(len(t)),(t-np.mean(t))/max(np.ptp(t),1.)))


def harmonic_scan(rows,freq):
    t,y,s,_=mode_arrays(rows);w=1/s;basis=trend_basis(t)*w[:,None]
    q=np.linalg.qr(basis,mode="reduced")[0];z=y*w;z-=q@(q.T@z);null=float(z@z)
    arg=2*np.pi*(t-t[0])[:,None]*freq[None,:]
    a=np.sin(arg)*w[:,None];b=np.cos(arg)*w[:,None]
    a-=q@(q.T@a);b-=q@(q.T@b)
    aa=np.sum(a*a,axis=0);bb=np.sum(b*b,axis=0);ab=np.sum(a*b,axis=0)
    az=z@a;bz=z@b;det=aa*bb-ab*ab
    good=det>1e-12*np.maximum(aa*bb,1e-300)
    improvement=np.zeros(len(freq));improvement[good]=(bb[good]*az[good]**2+aa[good]*bz[good]**2-2*ab[good]*az[good]*bz[good])/det[good]
    return np.clip(improvement/max(null,1e-300),0,1)


def harmonic_fit(rows,frequency):
    t,y,s,_=mode_arrays(rows);base=trend_basis(t);epoch=0.
    # Use a shared global time origin for cross-mode phase comparisons.
    arg=2*np.pi*frequency*(t-epoch)
    matrix=np.column_stack((base,np.sin(arg),np.cos(arg)));a=matrix/s[:,None];z=y/s
    coef,_,rank,_=np.linalg.lstsq(a,z,rcond=None)
    if rank!=4: raise ValueError("Singulární harmonický model PM")
    resid=y-matrix@coef;nullcoef=np.linalg.lstsq(base/s[:,None],z,rcond=None)[0]
    detrended=y-base@nullcoef;null=float(np.sum((detrended/s)**2));rss=float(np.sum((resid/s)**2))
    cov=np.linalg.inv(a.T@a)*max(1.,rss/max(1,len(t)-4))
    amp=float(np.hypot(*coef[-2:]));g=coef[-2:]/max(amp,1e-300)
    sigma_amp=float(np.sqrt(max(0.,g@cov[-2:,-2:]@g)))
    return dict(vector=coef[-2:],amplitude_proxy_s=amp,amplitude_significance=amp/sigma_amp if sigma_amp>0 else 0.,
                explained_fraction=max(0.,1-rss/max(null,1e-300)),detrended=detrended,
                slope_s_per_day=float(nullcoef[1]/max(np.ptp(t),1.)),
                sampling_window=float(abs(np.sum(np.exp(2j*np.pi*frequency*(t-t[0]))/s**2)/np.sum(1/s**2))))


def pair_support(rows_a,rows_b,frequency,cfg,relaxed=False):
    a={r["segment"]:r for r in rows_a};b={r["segment"]:r for r in rows_b}
    names=sorted(a.keys()&b.keys(),key=lambda name:number(a[name]["t_mid_btjd"]))
    if len(names)<max(6,cfg["min_segments"]-int(relaxed)): return None
    aa=[a[n] for n in names];bb=[b[n] for n in names]
    if any(abs(number(x["t_mid_btjd"])-number(y["t_mid_btjd"]))>1e-5 for x,y in zip(aa,bb)):
        return None
    fa=harmonic_fit(aa,frequency);fb=harmonic_fit(bb,frequency)
    vector_cos=float(fa["vector"]@fb["vector"])/max(np.linalg.norm(fa["vector"])*np.linalg.norm(fb["vector"]),1e-300)
    corr=float(np.corrcoef(fa["detrended"],fb["detrended"])[0,1]) if np.std(fa["detrended"])>0 and np.std(fb["detrended"])>0 else 0.
    anti=vector_cos<0
    ratio=max(fa["amplitude_proxy_s"],fb["amplitude_proxy_s"])/max(min(fa["amplitude_proxy_s"],fb["amplitude_proxy_s"]),1e-300)
    factor=.7 if relaxed else 1.
    good=(min(fa["amplitude_significance"],fb["amplitude_significance"])>=cfg["pm_min_significance"]*factor
          and min(fa["explained_fraction"],fb["explained_fraction"])>=cfg["pm_min_fraction"]*factor
          and abs(vector_cos)>=cfg["coherence_min"]-(.1 if relaxed else 0)
          and abs(corr)>=cfg["correlation_min"]-(.1 if relaxed else 0)
          and (vector_cos*corr>0) and (anti or ratio<=cfg["amplitude_ratio_max"]))
    return dict(passed=bool(good),n_common=len(names),coherence_cos=vector_cos,correlation=corr,antiphase=anti,
                amplitude_ratio=ratio,min_significance=min(fa["amplitude_significance"],fb["amplitude_significance"]),
                min_fraction=min(fa["explained_fraction"],fb["explained_fraction"]),
                sampling_window=max(fa["sampling_window"],fb["sampling_window"]),names=names)


def pm_screen(modes,cfg):
    eligible={m:r for m,r in modes.items() if len(r)>=cfg["min_segments"]}
    info=dict(candidate=False,available_modes=len(eligible),support_modes=[],flags=[])
    if len(eligible)<2: return info
    # Limit only screening work, never alter reference or input measurements.
    if len(eligible)>cfg["max_pm_modes"]:
        ranked=sorted(eligible,key=lambda m:np.median([number(r.get("amplitude_significance"),0) for r in eligible[m]]),reverse=True)
        eligible={m:eligible[m] for m in ranked[:cfg["max_pm_modes"]]};info["flags"].append("pm_modes_screening_limited")
    all_rows=[r for rows in eligible.values() for r in rows]
    t=np.array([number(r["t_mid_btjd"]) for r in all_rows]);span=float(np.ptp(t))
    lengths=[number(r.get("span_days")) for r in all_rows];lengths=[v for v in lengths if v>0 and math.isfinite(v)]
    pmin=max(cfg["period_min"],2*np.median(lengths) if lengths else cfg["period_min"])
    pmax=min(cfg["period_max"] or span/2,span/2)
    if pmax<=pmin: info["flags"].append("pm_insufficient_period_baseline");return info
    count=int(math.ceil((1/pmin-1/pmax)*span*cfg["oversample"]))+1
    if count>cfg["max_period_trials"]:
        info["flags"].append("pm_period_grid_limit");return info
    freq=np.linspace(1/pmax,1/pmin,max(5,count))
    fractions=np.array([harmonic_scan(rows,freq) for rows in eligible.values()])
    objective=np.sort(fractions,axis=0)[-2];best=int(np.argmax(objective));frequency=float(freq[best])
    if 0<best<len(freq)-1:
        def score(f): return -sorted(float(harmonic_scan(rows,np.array([f]))[0]) for rows in eligible.values())[-2]
        refined=minimize_scalar(score,bounds=(freq[best-1],freq[best+1]),method="bounded",options={"xatol":1e-10})
        if refined.success: frequency=float(refined.x)
    info.update(period_screen_days=1/frequency,period_min_days=pmin,period_max_days=pmax,period_trials=len(freq))
    peaks=find_peaks(objective)[0];alternatives=[i for i in peaks if abs(freq[i]-frequency)>1/span]
    if alternatives and max(objective[alternatives])>.9*objective[best]: info["flags"].append("pm_competing_periods")
    pairs=[]
    for ma,mb in itertools.combinations(eligible,2):
        pair=pair_support(eligible[ma],eligible[mb],frequency,cfg)
        if pair and pair["passed"]: pairs.append((ma,mb,pair))
    if not pairs: return info
    pairs.sort(key=lambda v:(v[2]["min_fraction"],abs(v[2]["coherence_cos"]),v[2]["min_significance"]),reverse=True)
    ma,mb,pair=pairs[0];support=[ma,mb]
    for mode in eligible:
        if mode in support: continue
        if all((p:=pair_support(eligible[mode],eligible[other],frequency,cfg)) and p["passed"] for other in support): support.append(mode)
    # Every deletion must retain the pair's support at the same trial frequency.
    robust=True
    for name in pair["names"]:
        reduced=pair_support([r for r in eligible[ma] if r["segment"]!=name],
                             [r for r in eligible[mb] if r["segment"]!=name],frequency,cfg,relaxed=True)
        if reduced is None or not reduced["passed"]: robust=False;break
    info.update({k:v for k,v in pair.items() if k not in ("names","passed")})
    info["antiphase"]=any(p[2]["antiphase"] for p in pairs if p[0] in support and p[1] in support)
    info.update(support_modes=support,leave_one_segment_out_passed=robust)
    info["leave_one_mode_out_supported"]=len(support)>=3
    if len(support)==2: info["flags"].append("only_two_support_modes")
    if not robust: info["flags"].append("pm_sensitive_to_one_segment")
    if pair["sampling_window"]>.8: info["flags"].append("pm_strong_sampling_window")
    if pair["antiphase"]: info["flags"].append("possible_two_pulsating_components")
    info["candidate"]=bool(robust and pair["sampling_window"]<=.8)
    return info


def analyze(group,data,cfg):
    reference=data.get("reference.json") or {};summary=data.get("summary.json") or {}
    exports=data.get("exports_state.json") or {};meta=reference.get("meta",{})
    notes=[];all_flags=set(reference.get("flags",[]));by={};measurements=[];valid_segments=set();pm_modes={}
    reference_modes={r["mode"]:r for r in data.get("reference.csv") or []}
    all_rows=(data.get("pm.csv") or [])+(data.get("track.csv") or [])
    windows={}
    for row in all_rows:
        if row.get("segment"):
            windows[row["segment"]]=(number(row.get("t_start_btjd")),number(row.get("t_end_btjd")))
        cadence=number(row.get("cadence_s"))
        if math.isfinite(cadence) and group["cadence_s"] and not math.isclose(cadence,group["cadence_s"],rel_tol=.01):
            all_flags.add("mixed_cadence")
        mode=row.get("mode","");ref=reference_modes.get(mode)
        if ref and not math.isclose(number(row.get("f_reference_d_inv")),number(ref.get("frequency_d_inv")),rel_tol=1e-9,abs_tol=1e-8):
            all_flags.add("mixed_reference_frequencies")
        all_flags.update(flags(row.get("flags")))
    ordered=sorted((s,e) for s,e in windows.values() if math.isfinite(s) and math.isfinite(e))
    if any(s<max(e for _,e in ordered[:i])-1e-7 for i,(s,_) in enumerate(ordered) if i): all_flags.add("overlapping_segments")
    if all_rows and any(row.get("coverage","")=="" for row in all_rows): all_flags.add("coverage_metadata_missing")
    for analysis in ("track","pm"):
        for row in data.get(analysis+".csv") or []: by.setdefault((analysis,row.get("mode","?")),[]).append(row)
    identities=sorted({m for _,m in by})
    trend_modes=[];pm_variation_hints=[]
    for mode in identities:
        track=by.get(("track",mode),[]);pm=by.get(("pm",mode),[])
        source="track" if track else "pm"
        amp=valid_rows(track or pm,"amplitude","sigma_amplitude",cfg)
        frequency=valid_rows(track,"frequency_d_inv","sigma_frequency_d_inv",cfg)
        valid_segments.update(r["segment"] for r in amp+frequency)
        for kind,rows,value,error in [("amplitude",amp,"amplitude","sigma_amplitude"),
                                      ("frequency",frequency,"frequency_d_inv","sigma_frequency_d_inv")]:
            if not rows: continue
            stats=constant_stats(rows,value,error)
            measurements.append(dict(mode=mode,quantity=kind,analysis=source if kind=="amplitude" else "track",**stats))
        good=valid_rows(pm,"time_delay_wrapped_s","sigma_time_delay_conditional_s",cfg,pm=True)
        if good:
            pm_modes[mode]=good;valid_segments.update(r["segment"] for r in good)
        if len(good)>=cfg["min_segments"]:
            pm_stats=constant_stats(good,"time_delay_wrapped_s","sigma_time_delay_conditional_s")
            if pm_stats["p_formal"]<cfg["alpha"] and pm_stats["p_loo_formal"]<cfg["alpha"]:
                pm_variation_hints.append(mode)
            t,y,s,_=mode_arrays(good);basis=trend_basis(t);a=basis/s[:,None]
            coeff=np.linalg.lstsq(a,y/s,rcond=None)[0];resid=(y-basis@coeff)/s
            cov=np.linalg.inv(a.T@a)*max(1.,float(resid@resid)/max(1,len(t)-2))
            significance=abs(coeff[1])/max(np.sqrt(cov[1,1]),1e-300)
            if significance>=cfg["pm_min_significance"]: trend_modes.append(mode)
    pm=pm_screen(pm_modes,cfg)
    if data.get("pm.csv") and not any(len(r)>=cfg["min_segments"] for r in pm_modes.values()):
        all_flags.add("no_usable_pm_modes")
    if pm_variation_hints and not pm["candidate"]:
        notes.append("PM změny bez ověřeného společného periodického průběhu: "+", ".join(pm_variation_hints))
    if trend_modes: notes.append("PM lineární trend: "+", ".join(trend_modes)+"; může souviset s referencí nebo dlouhou periodou")
    fm=data.get("fm.csv") or [];fm_model=(data.get("fm.json") or {}).get("fit",{})
    fm_flags=set(fm_model.get("flags",[]));compatible=[]
    for row in fm:
        bad=flags(row.get("flags"))&{"weak_sidebands","strong_sampling_alias_at_splitting","ill_conditioned_fm_model","fm_refinement_at_bound","weak_BIC_improvement"}
        if str(row.get("circular_triplet_compatible","")).lower()=="true" and not bad: compatible.append(row)
        fm_flags.update(flags(row.get("flags")))
    fm_period=number(compatible[0].get("period_days")) if compatible else math.nan
    fm_support=len(compatible)>=2 and number(fm_model.get("delta_bic_vs_carriers"),10.)>=10
    t_values=[number(r.get("t_mid_btjd")) for r in all_rows];t_values=[t for t in t_values if math.isfinite(t)]
    span=number(meta.get("span_days"),max(t_values)-min(t_values) if t_values else 0.)
    pm_period=number(pm.get("period_screen_days"))
    periods_agree=bool(fm_support and math.isfinite(pm_period) and math.isfinite(fm_period) and abs(1/pm_period-1/fm_period)<=1/max(span,1.))
    if not data.get("summary.json"): all_flags.add("summary_missing")
    if not reference_modes: all_flags.add("reference_missing")
    complete=bool(summary.get("status") in ("completed","needs_attention") and exports.get("state","completed") in ("completed","needs_attention"))
    if not complete: notes.append("Hlavní analýza nemá dokončený export; třídění je odloženo")
    if number(summary.get("errors"),0)>0: notes.append("Hlavní analýza hlásí chyby; zkontroluj errors.csv")
    fraction=len(valid_segments)/max(len(windows),1)
    if pm.get("support_modes"):
        notes.append("PM společný periodický průběh: "+", ".join(pm["support_modes"]))
    if fm_support: notes.append("FM: alespoň dvě kompatibilní kruhové trojice; společný rozestup je ve fitu vynucený")
    if periods_agree: notes.append("Pracovní PM perioda souhlasí s FM v toleranci 1/T ve frekvenci")
    severe=(all_flags&{"mixed_cadence","mixed_reference_frequencies","overlapping_segments","reference_missing"}
            |set(reference.get("flags",[]))&{"competitive_sampling_alias","ill_conditioned_model","frequency_at_refinement_bound"})
    if severe: notes.append("Kvalita/reference vyžaduje kontrolu: "+", ".join(sorted(severe)))
    image_root=Path(group["folder"])/"graphs"
    images={name:str(image_root/(name+".png")) if (image_root/(name+".png")).is_file() else ""
            for name in ("pm_evolution","track_evolution","combined_evolution","fm")}
    return dict(group=group,complete=complete,measurements=measurements,pm=pm,notes=notes,
        flags=sorted(all_flags|set(pm["flags"])),reference_review_required=True,
        n_segments=len(windows),n_good_segments=len(valid_segments),good_segment_fraction=fraction,
        span_days=span,pm_trend_modes=trend_modes,pm_variation_hints=pm_variation_hints,
        fm_compatible_carriers=len(compatible),fm_support=bool(fm_support),
        fm_period_days=fm_period,pm_fm_period_match=periods_agree,quality_block=bool(severe),images=images)


def classify(results,cfg):
    family=[]
    for result in results:
        for m in result["measurements"]:
            m["q_formal"]=None;m["variable"]=False
            if result["complete"] and m.get("p_formal") is not None and m["n"]>=cfg["min_segments"]:
                family.append(m)
    for mode,q in zip(family,bh_adjust([m["p_formal"] for m in family])):
        mode["q_formal"]=q
        mode["variable"]=bool(q<=cfg["alpha"] and mode["p_loo_formal"]<=cfg["alpha"])
    rows=[]
    for result in results:
        group=result["group"];pm=result["pm"];notes=list(result["notes"])
        variable=[m for m in result["measurements"] if m["variable"]]
        adequate=result["n_good_segments"]>=cfg["min_segments"] and result["good_segment_fraction"]>=cfg["min_good_fraction"]
        fragile=[m for m in result["measurements"] if m.get("q_formal") is not None and m["q_formal"]<=cfg["alpha"] and not m["variable"]]
        ambiguous_pm=bool(pm.get("support_modes") or result["pm_trend_modes"] or result["fm_compatible_carriers"]
                          or result.get("pm_variation_hints") or fragile or "no_usable_pm_modes" in result["flags"])
        pm_candidate=bool(pm["candidate"] and adequate and not result["quality_block"] and result["complete"])
        if not result["complete"]: category="neuplne";priority=4
        elif pm_candidate: category="kandidat_dvojhvezdy";priority=1
        elif result["quality_block"]: category="nejasne";priority=3
        elif not adequate and not result["fm_compatible_carriers"]: category="nedostatecna_data";priority=4
        elif variable and adequate: category="promenne_pulzace";priority=2
        elif ambiguous_pm: category="nejasne";priority=3
        elif not adequate: category="nedostatecna_data";priority=4
        else: category="bez_prukazne_zmeny";priority=5
        if variable:
            notes.append("Formální test změn a kontrola vynecháním bodu: "+", ".join(m["mode"]+" "+m["quantity"] for m in variable))
        if fragile: notes.append("Změna citlivá na vynechání jediného segmentu: "+", ".join(m["mode"]+" "+m["quantity"] for m in fragile))
        if not adequate: notes.append("Nedostatek kvalitních segmentů nebo jejich nízký podíl")
        if category=="bez_prukazne_zmeny": notes.append("Při použitých pracovních pravidlech nebyla prokázána změna; citlivost není kalibrovaná")
        minq=min((m["q_formal"] for m in result["measurements"] if m["q_formal"] is not None),default=None)
        rows.append(dict(tic=group["tic"],cadence=group["cadence"],cadence_s=group["cadence_s"],priorita=priority,
            kategorie=category,popis_kategorie=LABELS[category],n_segments=result["n_segments"],n_good_segments=result["n_good_segments"],
            good_segment_fraction=result["good_segment_fraction"],span_days=result["span_days"],
            amplitude_variable_modes=";".join(m["mode"] for m in variable if m["quantity"]=="amplitude"),
            frequency_variable_modes=";".join(m["mode"] for m in variable if m["quantity"]=="frequency"),
            min_q_formal=minq,pm_candidate=pm_candidate,pm_support_modes=";".join(pm.get("support_modes",[])),
            pm_n_support=len(pm.get("support_modes",[])),pm_available_modes=pm.get("available_modes",0),
            pm_period_screen_days=pm.get("period_screen_days") if pm.get("support_modes") else None,pm_coherence_cos=pm.get("coherence_cos"),
            pm_residual_correlation=pm.get("correlation"),pm_min_significance=pm.get("min_significance"),
            pm_min_explained_fraction=pm.get("min_fraction"),pm_leave_one_segment_out=pm.get("leave_one_segment_out_passed"),
            pm_leave_one_mode_out=pm.get("leave_one_mode_out_supported"),pm_sampling_window=pm.get("sampling_window"),
            possible_pb2=pm.get("antiphase",False),fm_compatible_carriers=result["fm_compatible_carriers"],fm_support=result["fm_support"],
            fm_period_days=result["fm_period_days"],pm_fm_period_match=result["pm_fm_period_match"],reference_review_required=True,
            reasons=" | ".join(notes),flags=";".join(result["flags"]),result_folder=group["folder"],**result["images"]))
    return sorted(rows,key=lambda r:(r["priorita"],-r["pm_n_support"],-number(r["pm_min_explained_fraction"],0),
                                    number(r["min_q_formal"],1),-r["n_good_segments"],int(r["tic"][4:]),r["cadence"]))


def star_summary(rows):
    stars={}
    for row in rows: stars.setdefault(row["tic"],[]).append(row)
    result=[]
    for tic,items in stars.items():
        best=items[0]
        result.append(dict(tic=tic,priorita=best["priorita"],kategorie=best["kategorie"],
            doporucena_kadence=best["cadence"],n_cadences=len(items),kadence=";".join(i["cadence"] for i in items),
            reasons=best["reasons"],result_folder=best["result_folder"],pm_evolution=best["pm_evolution"],
            note="Pořadí podle nejlepší vybrané kadence; kadence nejsou sloučeny ani počítány jako nezávislé důkazy."))
    return sorted(result,key=lambda r:(r["priorita"],int(r["tic"][4:])))


def report_html(rows):
    records=[]
    for r in rows:
        links=[]
        for name,label in [("pm_evolution","PM"),("track_evolution","TRACK"),("combined_evolution","Společný graf"),("fm","FM")]:
            if r[name]: links.append('<a target="_blank" rel="noopener" href="'+html.escape(Path(r[name]).as_uri(),quote=True)+'">'+label+'</a>')
        values=[str(r["priorita"]),r["tic"],r["cadence"],r["popis_kategorie"],r["pm_support_modes"] or "—",r["reasons"],r["flags"]]
        records.append('<tr data-category="'+r["kategorie"]+'">'+''.join('<td>'+html.escape(v)+'</td>' for v in values)+'<td>'+" · ".join(links)+'</td></tr>')
    options=''.join('<option value="'+k+'">'+v+'</option>' for k,v in LABELS.items())
    return '''<!doctype html><html lang="cs"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>TESS — předběžné třídění</title><style>body{font:15px system-ui;margin:22px;color:#16263d}h1{font-size:25px}
table{border-collapse:collapse;width:100%}td,th{padding:9px;border:1px solid #d5dfeb;text-align:left;vertical-align:top}
th{background:#eef3f9;position:sticky;top:0}input,select{font:inherit;padding:8px;margin:6px}a{color:#164f99}
tr[data-category=kandidat_dvojhvezdy]{background:#e5f4ed}tr[data-category=nejasne]{background:#fff4df}
.note{padding:12px;background:#eef3f9;max-width:1100px}td:nth-child(6){min-width:250px}</style>
<h1>TESS — pořadí pro kontrolu</h1><p class="note">Pracovní pravidla, nikoli potvrzené dvojhvězdy ani kalibrované pravděpodobnosti.
Reference, formální chyby, aliasy a společné systematiky vyžadují kontrolu. PM perioda je pouze sinusový předvýběr.
Při pulzacích obou složek může být PM v protifázi. Jednotlivé kadence se hodnotí samostatně.</p>
<label>Hledat <input id="q" type="search" placeholder="TIC, kadence, důvod…"></label>
<label>Kategorie <select id="c"><option value="">Všechny</option>'''+options+'''</select></label><span id="count"></span>
<table><thead><tr><th>Priorita</th><th>TIC</th><th>Kadence</th><th>Zařazení</th><th>PM módy</th><th>Důvody</th><th>Příznaky</th><th>Grafy</th></tr></thead>
<tbody>'''+''.join(records)+'''</tbody></table><script>
const q=document.getElementById('q'),c=document.getElementById('c'),rows=[...document.querySelectorAll('tbody tr')];
function filter(){let n=0;for(const r of rows){r.hidden=!(r.textContent.toLowerCase().includes(q.value.trim().toLowerCase())&&(!c.value||r.dataset.category===c.value));if(!r.hidden)n++;}document.getElementById('count').textContent=n+' / '+rows.length+' dvojic';}
q.oninput=filter;c.onchange=filter;filter();</script></html>'''


def export_reports(out,results,cfg,errors,state="completed"):
    rows=classify(results,cfg);stars=star_summary(rows)
    save_csv(out/"trideni_kadence.csv",rows);save_csv(out/"trideni_hvezdy.csv",stars)
    save_csv(out/"kandidati_dvojhvezd.csv",[r for r in rows if r["kategorie"]=="kandidat_dvojhvezdy"],list(rows[0]) if rows else None)
    save_csv(out/"promenne_pulzace.csv",[r for r in rows if r["amplitude_variable_modes"] or r["frequency_variable_modes"]],list(rows[0]) if rows else None)
    save_csv(out/"ke_kontrole.csv",[r for r in rows if r["kategorie"] in ("nejasne","nedostatecna_data","neuplne")],list(rows[0]) if rows else None)
    quiet=[r for r in stars if r["kategorie"]=="bez_prukazne_zmeny"]
    indices=sorted(np.random.default_rng(20261018).choice(len(quiet),size=min(20,len(quiet)),replace=False)) if quiet else []
    save_csv(out/"kontrolni_vzorek.csv",[quiet[i] for i in indices],list(stars[0]) if stars else None)
    mode_rows=[]
    for result in results:
        for m in result["measurements"]: mode_rows.append(dict(tic=result["group"]["tic"],cadence=result["group"]["cadence"],**m))
    save_csv(out/"mody.csv",mode_rows)
    atomic(out/"index.html",report_html(rows).encode("utf-8"));atomic(out/"chyby.txt",("\n".join(errors)+("\n" if errors else "")).encode("utf-8"))
    counts={key:sum(r["kategorie"]==key for r in rows) for key in LABELS}
    save_json(out/"souhrn.json",dict(version=VERSION,state=state,updated_utc=datetime.now(timezone.utc).isoformat(),
        n_groups=len(rows),n_stars=len(stars),counts=counts,config=cfg,errors=errors,
        statistical_note="Thresholds are working screening rules. Formal chi-square/BH values assume independent correct errors; no calibrated physical FAP or posterior probability.",
        pm_note="Per-mode linear nuisance trends + sinusoidal screening at segment epochs; no cycle unwrapping, exact window integration or eccentric orbit inference. Cross-mode and reference covariances not propagated."))
    return rows,counts


DEFAULTS=dict(min_segments=8,min_good_fraction=.5,min_coverage=.5,min_significance=5.,alpha=.001,
    phase_limit=.4,pm_min_significance=5.,pm_min_fraction=.5,coherence_min=.8,correlation_min=.7,
    amplitude_ratio_max=2.,period_min=20.,period_max=None,oversample=5.,max_period_trials=6000,max_pm_modes=10)


def synthetic_case(kind,seed,folder):
    """Synthetic OUTPUT TABLES for software checks, not a forward light-curve test."""
    rng=np.random.default_rng(seed);t=1405+np.delete(np.arange(24)*10.,[3,8,9,17])
    if kind=="short": t=t[:4]
    frequencies=[12.347,15.821,21.406];amplitudes=[.0032,.0025,.0019]
    phase=2*np.pi*(t-1400)/60.+.4;attenuation=np.sinc(10/60.)
    tau=120*attenuation*np.sin(phase);dtau=120/86400.*2*np.pi/60.*attenuation*np.cos(phase)
    pm=[];track=[];refs=[]
    if kind=="close_modes": frequencies[1]=frequencies[0]+.02
    for j,(f,amp) in enumerate(zip(frequencies,amplitudes)):
        name=f"F{j+1}";refs.append(dict(mode=name,frequency_d_inv=f,amplitude=amp,sigma_frequency_d_inv=1e-6,flags=""))
        delay=rng.normal(0,2.,len(t));frequency=f+rng.normal(0,1e-4,len(t))
        if kind in ("binary","pb2","close_modes","wrapped","short"):
            factor=-3 if kind=="pb2" and j==1 else 1
            delay+=factor*tau;frequency-=factor*f*dtau
        if kind=="single_mode_phase" and j==0: delay+=tau;frequency-=f*dtau
        if kind=="linear_reference_error": delay+=(j+1)*.5*(t-np.mean(t))
        if kind=="one_outlier" and j==0: delay[5]+=500;frequency[5]+=.01
        a=amp+rng.normal(0,2e-5,len(t))
        if kind=="amp_change": a+=amp*.2*np.sin(2*np.pi*(t-1400)/75.)
        for i,epoch in enumerate(t):
            bad="close_modes_below_segment_rayleigh" if kind=="close_modes" and j<2 else ""
            if kind=="wrapped": delay[i]=-.45*86400/f;bad="phase_wrap_near_boundary"
            base=dict(segment=f"segment_{i+1:04d}.txt",mode=name,t_mid_btjd=float(epoch),t_start_btjd=float(epoch-5),
                t_end_btjd=float(epoch+5),span_days=10.,coverage=.95,n_points=1368,cadence_s=600,
                f_reference_d_inv=f,amplitude=float(a[i]),sigma_amplitude=2e-5,amplitude_significance=float(a[i]/2e-5),
                flags=bad,status="fit_done_reference_unreviewed",reference_status="requires_review")
            pm.append(dict(base,analysis="pm",frequency_d_inv=f,time_delay_wrapped_s=float(delay[i]),
                sigma_time_delay_conditional_s=2.,delta_phase_wrapped_cycles=float(-delay[i]*f/86400.),sigma_phase_cycles=2*f/86400.))
            track.append(dict(base,analysis="track",frequency_d_inv=float(frequency[i]),sigma_frequency_d_inv=1e-4))
    data={name:None for name in INPUTS}
    data.update({"pm.csv":pm,"track.csv":track,"reference.csv":refs,
        "reference.json":dict(meta=dict(span_days=float(t[-1]-t[0]+10)),flags=[],reference_status="requires_review"),
        "summary.json":dict(status="completed",errors=0,analysis_modes=["pm","track"]),"exports_state.json":dict(state="completed")})
    group=dict(tic=folder.parent.parent.name,cadence="600s",cadence_s=600.,folder=str(folder),preferred=True)
    return group,data


def self_test(out,cfg,null_trials):
    out.mkdir(parents=True,exist_ok=True);results=[]
    kinds=["constant","binary","amp_change","single_mode_phase","one_outlier","linear_reference_error","pb2","close_modes","wrapped","short"]
    for index,kind in enumerate(kinds):
        folder=out/"synteticke_tabulky"/f"TIC_{999990001+index}"/"tess_ls_results/600s"
        folder.mkdir(parents=True,exist_ok=True)
        group,data=synthetic_case(kind,700+index,folder)
        for name,value in data.items():
            if value is None: continue
            if name.endswith(".csv"): save_csv(folder/name,value)
            else: save_json(folder/name,value)
        result=analyze(group,data,cfg);result["test_kind"]=kind;results.append(result)
    rows,counts=export_reports(out/"kontrolni_vysledky",results,cfg,[])
    mapped={kind:next(r for r in rows if r["tic"]==results[i]["group"]["tic"]) for i,kind in enumerate(kinds)}
    checks={"binary_detected":mapped["binary"]["pm_candidate"],"pb2_detected":mapped["pb2"]["pm_candidate"],
        "amplitude_change_flagged":bool(mapped["amp_change"]["amplitude_variable_modes"]),
        "constant_not_binary":not mapped["constant"]["pm_candidate"],
        "single_mode_not_binary":not mapped["single_mode_phase"]["pm_candidate"],
        "one_outlier_not_binary":not mapped["one_outlier"]["pm_candidate"],
        "linear_reference_error_not_binary":not mapped["linear_reference_error"]["pm_candidate"],
        "close_modes_not_binary":not mapped["close_modes"]["pm_candidate"],
        "wrapped_not_binary":not mapped["wrapped"]["pm_candidate"],
        "short_not_binary":not mapped["short"]["pm_candidate"],
        "short_marked_insufficient":mapped["short"]["kategorie"]=="nedostatecna_data",
        "binary_period_recovered":abs(number(mapped["binary"]["pm_period_screen_days"])-60)<1.,
        "pb2_antiphase_flagged":bool(mapped["pb2"]["possible_pb2"])}
    false_positive=0
    for i in range(null_trials):
        group,data=synthetic_case("constant",10000+i,out/"null"/f"TIC_{999980001+i}"/"tess_ls_results/600s")
        result=analyze(group,data,cfg)
        false_positive+=int(classify([result],cfg)[0]["pm_candidate"])
        if (i+1)%25==0: print(f"Nulové simulace: {i+1}/{null_trials}",flush=True)
    from scipy.stats import beta
    upper=float(beta.ppf(.95,false_positive+1,null_trials-false_positive)) if null_trials>false_positive else 1.
    report=dict(version=VERSION,checks=checks,all_checks_passed=all(checks.values()),config=cfg,
        table_model="Idealized output tables with independent Gaussian errors, 3 isolated modes, 10-d segments, gaps, circular sinusoidal delay; not an end-to-end light-curve validation.",
        null_trials=null_trials,false_binary_candidates=false_positive,
        null_false_candidate_fraction=false_positive/null_trials if null_trials else None,
        null_fraction_one_sided_95_upper=upper,
        warning="Only conditional synthetic checks. Does not calibrate real TESS correlated noise, reference covariance, eccentric orbits or pipeline errors.",
        cases={kind:dict(category=row["kategorie"],pm_candidate=row["pm_candidate"],period=row["pm_period_screen_days"]) for kind,row in mapped.items()})
    save_json(out/"overeni.json",report)
    print(json.dumps(clean(report),ensure_ascii=False,indent=2))
    return 0 if report["all_checks_passed"] else 1


def parser():
    p=argparse.ArgumentParser(description="Předběžné třídění hotových CSV z tess_lombscargle.py; pracovní priority pro kontrolu.",allow_abbrev=False)
    p.add_argument("--root",type=Path,help="Kořen nad TIC složkami, jedna TIC nebo kořen výsledků")
    p.add_argument("--out",type=Path,help="Výstup třídění; výchozí ROOT/trideni_vysledku")
    p.add_argument("--cadences",nargs="+",type=float,help="Vybrané kadence v sekundách, jinak všechny")
    p.add_argument("--tic-list",type=Path,help="Volitelný seznam číselných TIC.")
    p.add_argument("--self-test",action="store_true",help="Kontrolní syntetické tabulky a nulové simulace; nepoužívá --root")
    p.add_argument("--null-trials",type=int,default=100,help="Počet nulových simulací při --self-test (100)")
    p.add_argument("--no-cache",action="store_true",help="Znovu provede předvýběr; hlavní analýzu nikdy nespouští")
    help_text=dict(min_segments="Minimum použitelných segmentů na mód (8; nejméně 7)",
        min_good_fraction="Minimum podílu použitelných segmentů (0.5)",min_coverage="Minimum pokrytí segmentu (0.5)",
        min_significance="Minimum amplituda/formální chyba pulsace (5)",alpha="Pracovní mez formálních BH q a leave-one-out p (0.001)",
        phase_limit="Největší absolutní zabalený fázový rozdíl v cyklech (0.4)",
        pm_min_significance="Minimum harmonické amplitudy PM/formální chyba po inflaci (5)",
        pm_min_fraction="Minimum podílu variability PM vysvětleného sinusovkou nad lineárním trendem (0.5)",
        coherence_min="Minimum absolutního kosinu mezi PM harmonickými koeficienty (0.8)",
        correlation_min="Minimum absolutní korelace detrendovaných PM (0.7)",
        amplitude_ratio_max="Maximální poměr amplitud PM stejné složky (2); protifáze může mít jiný poměr",
        period_min="Nejkratší pracovní perioda PM ve dnech (20; zároveň alespoň 2x délka segmentu)",
        period_max="Nejdelší pracovní perioda PM, nejvýše T/2; jinak T/2",
        oversample="Počet kroků na 1/T v předvýběru PM (5)",max_period_trials="Ochranný limit mřížky PM (6000); překročení se označí ke kontrole",
        max_pm_modes="Maximální počet nejsilnějších použitelných módů v PM předvýběru (10)")
    for name,default in DEFAULTS.items():
        p.add_argument("--"+name.replace("_","-"),type=int if name in ("min_segments","max_period_trials","max_pm_modes") else float,
                       default=default,help=help_text[name])
    return p


def main(argv=None):
    p=parser();args=p.parse_args(argv);cfg={k:getattr(args,k) for k in DEFAULTS}
    for k,v in cfg.items():
        if v is not None and (not math.isfinite(v) or v<=0): p.error(k+" musí být kladné konečné číslo")
    for k in ("min_good_fraction","min_coverage","alpha","pm_min_fraction","coherence_min","correlation_min"):
        if cfg[k]>1: p.error(k+" musí být <=1")
    if cfg["min_segments"]<7 or cfg["max_pm_modes"]<2 or cfg["max_period_trials"]<5: p.error("min-segments >=7; max-pm-modes >=2; max-period-trials >=5")
    if not 0<cfg["phase_limit"]<.5: p.error("phase-limit musí ležet mezi 0 a 0.5")
    if cfg["amplitude_ratio_max"]<1 or cfg["oversample"]<3: p.error("amplitude-ratio-max >=1; oversample >=3")
    if args.self_test:
        if args.root: p.error("--self-test nekombinuj s --root")
        if args.null_trials<1: p.error("null-trials musí být >=1")
        return self_test((args.out or Path.cwd()/"test_trideni").expanduser().resolve(),cfg,args.null_trials)
    if args.root is None: p.error("Zadej --root nebo --self-test")
    root=args.root.expanduser().resolve();out=args.out.expanduser().resolve() if args.out else root/"trideni_vysledku"
    if not root.is_dir(): p.error(f"Vstupní složka neexistuje: {root}")
    if root.is_relative_to(out): p.error("Výstup musí mít vlastní složku, např. ROOT/trideni_vysledku")
    if args.cadences and any(not math.isfinite(c) or c<=0 for c in args.cadences): p.error("Neplatné kadence")
    ids=set(args.tic_list.read_text(encoding="utf-8-sig").split()) if args.tic_list else None
    if ids == set(): p.error("Seznam TIC je prázdný.")
    groups,errors=discover(root,out,args.cadences,ids)
    if not groups: p.error("Nenalezeny výsledky TIC_.../tess_ls_results/kadence/ nebo OUT/TIC_.../kadence/. "+" | ".join(errors))
    out.mkdir(parents=True,exist_ok=True);results=[];reused=0
    from portable import exclusive_lock
    try: lock=exclusive_lock(out/"trideni.lock"); lock.__enter__()
    except BlockingIOError: raise ValueError("Do stejné výstupní složky právě zapisuje jiné třídění")
    with contextlib.ExitStack() as release:
        release.callback(lock.__exit__,None,None,None)
        print(f"Třídím {len(groups)} dvojic; výsledky: {out}",flush=True)
        try:
            for index,group in enumerate(groups,1):
                try:
                    data,hashes=load_bundle(group["folder"])
                    key=digest([VERSION,cfg,group,hashes,np.__version__,scipy.__version__])
                    cache=out/"cache"/(key+".json");result=None;from_cache=False
                    if not args.no_cache and cache.is_file():
                        try:
                            saved=json.loads(cache.read_text())
                            if saved.get("checksum")==digest(saved["result"]): result=saved["result"];reused+=1;from_cache=True
                        except (OSError,ValueError,KeyError,TypeError): pass
                    if result is None:
                        result=analyze(group,data,cfg)
                        save_json(cache,dict(checksum=digest(result),result=result))
                    results.append(result)
                    status="odloženo — neúplný běh" if not result["complete"] else "převzato" if from_cache else "předběžně vyhodnoceno"
                    print(f"[{index}/{len(groups)}] {group['tic']}/{group['cadence']}: {status}",flush=True)
                except (OSError,ValueError,KeyError,np.linalg.LinAlgError) as exc:
                    message=f"{group['tic']}/{group['cadence']}: {exc}";errors.append(message);print("CHYBA: "+message,file=sys.stderr)
                    result=analyze(group,{name:None for name in INPUTS},cfg);result["notes"].append(message);results.append(result)
            rows,counts=export_reports(out,results,cfg,errors,state="needs_attention" if errors else "completed")
        except KeyboardInterrupt:
            export_reports(out,results,cfg,errors,state="interrupted")
            print("\nPřerušeno. Přehled je neúplný; zopakuj stejný příkaz, uložené předvýběry se převezmou.",file=sys.stderr)
            return 130
        print(f"Hotovo: {len(rows)} dvojic, převzato {reused}; {out/'index.html'}")
        for key,count in counts.items(): print(f"  {LABELS[key]}: {count}")
        print("Pořadí je pracovní. Reference a kandidáti vyžadují fyzikální kontrolu.")
        return 1 if errors else 0


if __name__=="__main__":
    try: sys.exit(main())
    except (OSError,ValueError) as exc: print("CHYBA: "+str(exc),file=sys.stderr);sys.exit(1)
