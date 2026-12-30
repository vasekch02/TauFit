#!/usr/bin/env python3
"""Orbitální fit PM/LTTE pro Vaškovu TESS pipeline, Python 3.10+.

Instalace: numpy scipy astropy matplotlib (stejné prostředí jako TESS analýza).
Bez přepínačů se zpracují kandidáti z výchozího třídění, NIKOLI syntetická data.
--tic 308396022 vybere hvězdu; --modes F1 F2 vybere pulsace jedné složky.
--all výslovně vybere všechny dostupné PM výsledky; --demo vytvoří testovací data.
Návod a příkazy s absolutními cestami: CTI_ME.txt.
Výsledek a kontroly fitu jsou společně ve fit_result.json; graf je orbita.png.

Čte pm.csv, reference.json, exports_state.json a PM checkpointy z databáze nebo jobs/.
Neimportuje/nepouští tess_lombscargle.py, Period04, TRACK, FM ani identifikaci módů.
Původní data a výsledky otevírá pouze pro čtení. Standardně fituje kadence odděleně.
--joint-cadences spojí vybrané kadence stejného TIC do jedné orbity.
Každá série kadence:mód má vlastní konstantu a případně trend; F1 různých
kadencí není automaticky totožná pulsace. Společná orbita předpokládá pulsace
téže složky dvojhvězdy. Různé délky PM segmentů zůstávají zachovány.
Překryvy PM intervalů: standardně se předem upřednostní kratší kadence,
celé překrývající se segmenty delší kadence se vyřadí a vykážou. Nejde
o úplný společný model korelovaných kadencí ani o příslib menších chyb.
--joint-overlap error místo toho vyžaduje nepřekrývající se intervaly.
Fit společné Keplerovy orbity má pro každý pulsující mód vlastní konstantu
a standardně vlastní lineární trend. Využívá kovariance pulsací ve stejném
segmentu; chyby jsou PODMÍNĚNÉ na referenčním řešení, bez mezisegmentové
kovariance vznikající odhadem reference ze stejných dat. Neprovádí unwrapping.

P, t, T0: dny v původním systému (pipeline BTJD = BJD_TDB - 2457000).
x=a1*sin(i)/c: sekundy, sigma: směrodatná chyba v sekundách, nikoli váha.
tau = -x*((cos(E)-e)*sin(omega)+sqrt(1-e^2)*sin(E)*cos(omega)),
E-e*sin(E)=2*pi*(t-T0)/P. Kladné tau = pozdější příchod světla.
Definice omega je určena tímto znaménkem; změna znaménka tau posune omega o pi.
Nulový bod tau je volný. x obecně není polovina rozkmitu excentrické orbity.

Standardně aproximuje PM odezvu průměrem orbity přes individuální [start,end]
segmentů, Gaussova kvadratura 32 bodů. Nejde o přesnou odezvu fázového fitu
s reálnými mezerami a vahami; při krátkých periodách ověřit kratšími segmenty.
Vstupní sigma se dále automaticky nepřepočítávají podle chi2.
Chyby parametrů jsou lokální kovarianční chyby, ne posterior ani důkaz dvojhvězdy.

Literatura:
Murphy & Shibahashi 2015, MNRAS 450, 4475, doi:10.1093/mnras/stv884.
Murphy, Shibahashi & Bedding 2016, MNRAS 461, 4215, doi:10.1093/mnras/stw1622.
Murphy et al. 2018, MNRAS 474, 4322, doi:10.1093/mnras/stx3049.
https://docs.astropy.org/en/stable/timeseries/lombscargle.html
https://docs.scipy.org/doc/scipy/reference/generated/scipy.optimize.least_squares.html
"""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from contextlib import ExitStack, nullcontext
import csv
from dataclasses import dataclass, field
from datetime import datetime, timezone
import hashlib
import io
import json
import math
import os
from pathlib import Path
import re
import sqlite3
import sys
import tempfile
import threading
import time
from tess_uloziste import STORE_NAME, Store
from portable import POINTER, read_folder

# A batch uses one process. Avoid hidden BLAS thread oversubscription on a laptop.
for _name in ("OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS", "OMP_NUM_THREADS"):
    os.environ[_name] = os.environ.get("TESS_ORBIT_THREADS", "1")
import numpy as np
import scipy
from astropy.constants import G, M_sun, c, au
from astropy.timeseries import LombScargle
from numpy.polynomial.legendre import leggauss
from scipy.linalg import cholesky, solve_triangular
from scipy.optimize import brentq, least_squares
from scipy.signal import find_peaks
from scipy.sparse import block_diag as sparse_block_diag

VERSION = "2026-11-05-tess-orbit-3-joint"
BASE_DIR = Path("/media/vasek/Extreme Pro/diplomka/diplomka_nove_sesiti")
DEFAULT_ROOT = BASE_DIR / "tess_batch_spoc_jih_KOMPAKTNI"
DAY = 86400.0
TWO_PI = 2.0 * np.pi
C_SI, G_SI, MSUN_SI = c.value, G.value, M_sun.value
QUAD_NODES, QUAD_WEIGHTS = leggauss(32)
BAD_FLAGS = {"weak_amplitude_formal_significance", "phase_poorly_constrained",
    "close_modes_below_segment_rayleigh", "ill_conditioned_model",
    "phase_wrap_near_boundary", "reference_phase_prediction_uncertain",
    "large_gap_within_segment", "frequency_at_refinement_bound"}
SKIP_DIRS = {"archiv", "orbita", "jobs", "history", "graphs", "s_chybami", "__pycache__", "PM_grafy",
             "orbitalni_fity", "trideni_vysledku", "period04", "period04_vahy"}


def clean(value):
    if isinstance(value, np.ndarray): return clean(value.tolist())
    if isinstance(value, np.generic): return clean(value.item())
    if isinstance(value, Path): return str(value)
    if isinstance(value, dict): return {str(k): clean(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, set)): return [clean(v) for v in value]
    if isinstance(value, float) and not math.isfinite(value): return None
    return value


def digest(value):
    return hashlib.sha256(json.dumps(clean(value), sort_keys=True,
        ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode()).hexdigest()


def number(value, default=math.nan):
    try: return float(value) if value not in (None, "") else default
    except (TypeError, ValueError): return default


def labels(value):
    if isinstance(value, (list, set, tuple)): return [str(v) for v in value]
    return [v.strip() for v in str(value or "").split(";") if v.strip()]


def utc_now(): return datetime.now(timezone.utc).isoformat()


def atomic_bytes(path, content):
    path = Path(path); path.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".orbit_", delete=False) as f:
            temporary = Path(f.name); f.write(content); f.flush(); os.fsync(f.fileno())
        os.replace(temporary, path)
    finally:
        if temporary is not None: temporary.unlink(missing_ok=True)


def save_json(path, value):
    atomic_bytes(path, (json.dumps(clean(value), ensure_ascii=False, indent=2,
                                  allow_nan=False) + "\n").encode("utf-8"))


def csv_bytes(rows, columns=None):
    columns = columns or list(dict.fromkeys(k for row in rows for k in row)) or ["status"]
    stream = io.StringIO(newline=""); writer = csv.DictWriter(stream, fieldnames=columns)
    writer.writeheader()
    for row in rows:
        writer.writerow({k: ";".join(map(str, v)) if isinstance(v, (list, tuple, set))
                         else clean(v) for k, v in row.items() if k in columns})
    return b"\xef\xbb\xbf" + stream.getvalue().encode("utf-8")


def save_csv(path, rows, columns=None): atomic_bytes(path,csv_bytes(rows,columns))


class Snapshot:
    """Read-only source snapshot. Detect changes during and after a fit."""
    def __init__(self): self.hashes = {}; self.stored = {}
    def read(self, path):
        path = Path(path).resolve(); before = path.stat(); raw = path.read_bytes(); after = path.stat()
        if (before.st_size, before.st_mtime_ns, before.st_ino) != (after.st_size, after.st_mtime_ns, after.st_ino):
            raise ValueError(f"Vstup se během čtení mění: {path}")
        self.hashes[str(path)] = hashlib.sha256(raw).hexdigest()
        return raw
    def json(self, path): return json.loads(self.read(path).decode("utf-8-sig"))
    def db_json(self,db,name):
        raw=db.read(name); key=f"{db.path}::{name}"
        self.hashes[key]=hashlib.sha256(raw).hexdigest(); self.stored[key]=(db.path,name)
        return json.loads(raw)
    def csv(self, path): return list(csv.DictReader(io.StringIO(self.read(path).decode("utf-8-sig"))))
    def verify(self):
        with ExitStack() as stack:
            stores={}
            for path,expected in self.hashes.items():
                if path in self.stored:
                    dbpath,name=self.stored[path]
                    if dbpath not in stores:stores[dbpath]=stack.enter_context(Store(dbpath))
                    raw=stores[dbpath].read(name)
                else:raw=Path(path).read_bytes()
                if hashlib.sha256(raw).hexdigest()!=expected:
                    raise ValueError(f"Vstup se během fitování změnil, výsledek neuložen: {path}")


class Progress:
    """Heartbeat continues even while a nonlinear start is taking a long time."""
    def __init__(self, out, interval=10, quiet=False):
        self.out = Path(out); self.interval = interval; self.quiet = quiet
        self.started = time.monotonic(); self.stage_started = self.started
        self.info = {"state": "running", "stage": "příprava", "completed": 0, "total": 0}
        self.stop_event = threading.Event(); self.mutex = threading.Lock()
        self.thread_error = None
    def update(self, **items):
        with self.mutex:
            if items.get("stage", self.info["stage"]) != self.info["stage"]:
                self.stage_started = time.monotonic()
            self.info.update(items)
    def flush(self):
        with self.mutex:
            payload = dict(self.info, updated_utc=utc_now(),
                elapsed_seconds=round(time.monotonic()-self.started, 1),
                stage_seconds=round(time.monotonic()-self.stage_started, 1))
        save_json(self.out / "prubeh_orbity.json", payload)
        text = (f"Stav: {payload['state']}\nHotové úlohy: {payload['completed']}/{payload['total']}\n"
                f"Objekt: {payload.get('target', '—')}\nEtapa: {payload['stage']}\n"
                f"Doba etapy: {payload['stage_seconds']:.0f} s\n"
                f"Starty: {payload.get('start', 0)}/{payload.get('starts', 0)}\n"
                f"Vyhodnocení modelu: {payload.get('evaluations', 0)}\n"
                f"Nejlepší chi2: {payload.get('best_chi2', '—')}\n")
        atomic_bytes(self.out / "PRUBEH_ORBITY.txt", text.encode("utf-8"))
        if not self.quiet:
            print(f"[{payload['completed']}/{payload['total']}] {payload.get('target', '')}: "
                  f"{payload['stage']}; {payload['stage_seconds']:.0f} s; "
                  f"start {payload.get('start', 0)}/{payload.get('starts', 0)}", flush=True)
    def worker(self):
        while not self.stop_event.wait(self.interval):
            try: self.flush()
            except OSError as exc: self.thread_error = str(exc); return
    def __enter__(self):
        self.flush(); self.thread = threading.Thread(target=self.worker, daemon=True)
        self.thread.start(); return self
    def __exit__(self, *unused):
        self.stop_event.set(); self.thread.join(); self.flush()


def solve_kepler(mean_anomaly: np.ndarray, eccentricity: float) -> np.ndarray:
    """Vectorized safeguarded Newton solve of E-e*sin(E)=M for 0 <= e < 1.

    Reduce M to [-pi, pi] and maintain a bracket. An out-of-bracket Newton
    step is replaced with bisection. Convergence uses the Newton correction,
    rather than the residual alone, to handle small dM/dE at high e.
    Returned E is the reduced anomaly; its sine and cosine are unchanged.
    """
    if not np.isfinite(eccentricity) or not 0 <= eccentricity < 1:
        raise ValueError("An elliptic orbit requires 0 <= e < 1.")
    m = (np.asarray(mean_anomaly, dtype=np.float64) + np.pi) % TWO_PI - np.pi
    if not np.all(np.isfinite(m)):
        raise ValueError("Mean anomaly must be finite.")
    e = eccentricity
    anomaly = np.clip(m + 0.85 * e * np.sign(np.sin(m)), -np.pi, np.pi)
    low, high = np.full_like(m, -np.pi), np.full_like(m, np.pi)
    done = np.zeros_like(m, dtype=bool)
    for _ in range(100):
        residual = anomaly - e * np.sin(anomaly) - m
        correction = residual / (1.0 - e * np.cos(anomaly))
        done |= np.abs(correction) < 3e-13
        if np.all(done):
            return anomaly
        low = np.where((residual < 0) & ~done, anomaly, low)
        high = np.where((residual >= 0) & ~done, anomaly, high)
        trial = anomaly - correction
        outside = (trial <= low) | (trial >= high) | ~np.isfinite(trial)
        trial = np.where(outside, 0.5 * (low + high), trial)
        anomaly = np.where(done, anomaly, trial)
    raise RuntimeError("Kepler solver did not converge.")

def orbital_geometry(time: np.ndarray, period: float, e: float, T0: float, last=None):
    """Return eccentric anomaly E, true anomaly f, and r/a at each epoch.

    ``last`` is an optional one-entry memo owned by the caller for ONE fixed time grid: the
    optimizer asks for the model and then for its derivatives at the same orbit.
    """
    key = (period, e, T0)
    if last and last["key"] == key: return last["value"]
    if not np.isfinite(period) or period <= 0:
        raise ValueError("Orbital period must be positive.")
    E = solve_kepler(TWO_PI * (np.asarray(time) - T0) / period, e)
    f = np.arctan2(np.sqrt(1.0 - e * e) * np.sin(E), np.cos(E) - e)
    # Exactly (1-e**2)/(1+e*cos(f)); this form is better conditioned near e=1.
    radius_over_a = 1.0 - e * np.cos(E)
    if last is not None: last.update(key=key, value=(E, f, radius_over_a))
    return E, f, radius_over_a

def ltte_model(time, P_orb, a1_sini_c, e, omega, T0, tau_0, drift=0.0, *, t_ref=0.0, last=None):
    """Exact requested Keplerian LTTE model, with output in seconds.

    tau = -x*(1-e**2)/(1+e*cos(f))*sin(f+omega) + tau_0 + drift*(t-t_ref).
    P_orb, time, T0, t_ref are days; x=a1_sini_c and tau_0 are seconds.
    The time argument is used directly, as in the requested classical model;
    no relativistic or implicit emission-time corrections are included.
    """
    relative_time = np.asarray(time, dtype=np.float64) - t_ref
    _, f, radius_over_a = orbital_geometry(relative_time, P_orb, e, T0 - t_ref, last)
    return (-a1_sini_c * radius_over_a * np.sin(f + omega)
            + tau_0 + drift * relative_time)

def ltte_jacobian(time, P_orb, a1_sini_c, e, omega, T0, tau_0, drift=0.0, *, t_ref=0.0, last=None):
    """Analytic, UNWEIGHTED model derivatives in PARAMETER_NAMES order.

    Use the equivalent eccentric-anomaly form
    tau_orbit=-x*((cos(E)-e)*sin(omega)+sqrt(1-e^2)*sin(E)*cos(omega)).
    Implicit differentiation of Kepler's equation gives dE/dM=1/(1-e*cos(E))
    and dE/de=sin(E)/(1-e*cos(E)). curve_fit applies the sigma weighting.
    """
    time = np.asarray(time, dtype=np.float64)
    E, _, radius = orbital_geometry(time-t_ref, P_orb, e, T0-t_ref, last)
    sin_E, cos_E = np.sin(E), np.cos(E)
    q = np.sqrt(1-e*e)
    sin_w, cos_w = np.sin(omega), np.cos(omega)
    shape = (cos_E-e)*sin_w + q*sin_E*cos_w
    d_shape_dE = -sin_E*sin_w + q*cos_E*cos_w
    dE_dP = -TWO_PI*(time-T0)/(P_orb**2*radius)
    dE_dT0 = -TWO_PI/(P_orb*radius)
    d_shape_de = d_shape_dE*sin_E/radius - sin_w - e/q*sin_E*cos_w
    return np.stack([
        -a1_sini_c*d_shape_dE*dE_dP,
        -shape,
        -a1_sini_c*d_shape_de,
        -a1_sini_c*((cos_E-e)*cos_w-q*sin_E*sin_w),
        -a1_sini_c*d_shape_dE*dE_dT0,
        np.ones_like(time),
        time-t_ref,
    ], axis=-1)

def phase_to_delay(phase, phase_error, f_puls, *, unit="rad", sign=1):
    """Convert phase and 1-sigma error to seconds; f_puls is cycles/day.

    f_puls is treated as known exactly. The sign only changes the delay,
    never the standard deviation. No automatic phase unwrapping is attempted.
    """
    if not np.isfinite(f_puls) or f_puls <= 0:
        raise ValueError("f_puls must be positive and expressed in cycles/day.")
    if unit not in ("rad", "cycles") or sign not in (-1, 1):
        raise ValueError("Phase unit must be rad/cycles and sign must be -1/+1.")
    factor = DAY / (f_puls * (TWO_PI if unit == "rad" else 1.0))
    return sign * np.asarray(phase) * factor, np.asarray(phase_error) * factor


@dataclass
class TimingData:
    """Rows in segment blocks, with a sparse inverse Cholesky whitening matrix."""
    rows: list[dict]
    blocks: list[np.ndarray]
    notes: list[str] = field(default_factory=list)
    rejected: list[dict] = field(default_factory=list)
    covariance_kind: str = "segment_fit_covariance"
    joint_info: dict = field(default_factory=dict)

    def initialize(self, min_segments=12):
        self.time = np.array([r["time"] for r in self.rows], dtype=float)
        self.tau = np.array([r["tau"] for r in self.rows], dtype=float)
        self.sigma = np.array([r["sigma"] for r in self.rows], dtype=float)
        if (len(self.time) < min_segments or not np.all(np.isfinite([self.time, self.tau, self.sigma]))
                or np.any(self.sigma <= 0) or np.ptp(self.time) <= 0):
            raise ValueError("Nedostatek konečných měření, nulový rozsah času nebo nekladné sigma.")
        self.modes = sorted({r["mode"] for r in self.rows})
        self.mode_index = np.array([self.modes.index(r["mode"]) for r in self.rows])
        self.n_segments = len({r["segment"] for r in self.rows})
        if self.n_segments < min_segments:
            raise ValueError(f"Pouze {self.n_segments} různých segmentů, potřebuji {min_segments}.")
        for mode in self.modes:
            if sum(r["mode"] == mode for r in self.rows) < min_segments:
                raise ValueError(f"Mód {mode} má méně než {min_segments} segmentů.")
        self.t_ref = float(self.time[0] + np.average(self.time-self.time[0], weights=1/self.sigma**2))
        self.span = float(np.ptp(self.time))
        whitening = []
        if sum(len(b) for b in self.blocks) != len(self.rows):
            raise ValueError("Kovarianční bloky neodpovídají počtu měření.")
        offset = 0
        for covariance in self.blocks:
            n = len(covariance)
            if not np.allclose(covariance, covariance.T, rtol=1e-9, atol=1e-12):
                raise ValueError("Nesymetrická kovariance segmentu.")
            if not np.allclose(np.diag(covariance), self.sigma[offset:offset+n]**2, rtol=1e-5):
                raise ValueError("Kovariance segmentu neodpovídá exportovaným sigma.")
            try:
                lower = cholesky(covariance, lower=True)
                whitening.append(solve_triangular(lower, np.eye(n), lower=True))
            except np.linalg.LinAlgError as exc:
                raise ValueError("Kovariance segmentu není pozitivně definitní.") from exc
            offset += n
        self.W = sparse_block_diag(whitening, format="csr")
        starts = np.array([r.get("start", r["time"]) for r in self.rows])
        ends = np.array([r.get("end", r["time"]) for r in self.rows])
        if np.any(ends < starts) or not np.all(np.isfinite([starts, ends])):
            raise ValueError("Neplatné hranice PM segmentů.")
        self.widths = ends - starts
        self.sample_times = (0.5*(starts+ends))[:, None] + 0.5*self.widths[:, None]*QUAD_NODES
        self.relative_samples = self.sample_times - self.t_ref
        # Módy téhož segmentu mají stejné časy: orbita se počítá jednou pro každé okno a pak rozkopíruje.
        _, first, back = np.unique(np.column_stack([starts, ends]), axis=0, return_index=True, return_inverse=True)
        self.window_samples, self.window_of_row = self.relative_samples[first], np.asarray(back).reshape(-1)
        self.last_geometry = {}
        # Overlapping segments of the same light curve violate block independence.
        intervals = {}
        for row in self.rows:
            intervals[row["segment"]] = (row.get("observed_start", row.get("start", row["time"])),
                                         row.get("observed_end", row.get("end", row["time"])))
        end_so_far = -math.inf
        for start, end in sorted(intervals.values()):
            if start < end_so_far - 1e-6:
                raise ValueError("PM segmenty se překrývají; mezisegmentová kovariance není k dispozici.")
            end_so_far = max(end_so_far, end)

    def nuisance_design(self, drift=True):
        indicator = np.eye(len(self.modes))[self.mode_index]
        return np.column_stack([indicator, indicator*(self.time-self.t_ref)[:, None]]) if drift else indicator


def covariance_from_checkpoint(checkpoint, chosen):
    """Reconstruct C_tau = G C_ab G^T using the saved simultaneous PM fit.

    Every chosen CSV row must match the checkpoint. Stale checkpoint copies
    are not selected by mtime. A mismatch cannot silently reduce to diagonal sigma.
    """
    payload = checkpoint["payload"]; fit = payload["fit"]
    saved = {r["mode"]: r for r in payload["rows"]}
    if fit.get("free_frequencies"):
        raise ValueError("Checkpoint není PM fit s pevnými frekvencemi.")
    gradients = []
    for row in chosen:
        old = saved.get(row["mode"])
        if old is None: raise ValueError("Mód chybí v checkpointu.")
        for name in ("time_delay_wrapped_s", "sigma_time_delay_conditional_s", "t_mid_btjd", "f_reference_d_inv"):
            if not np.isclose(number(old.get(name)), number(row["source"].get(name)), rtol=1e-10, atol=1e-9):
                raise ValueError("Checkpoint neodpovídá aktuálnímu pm.csv.")
        if row["segment"] != old.get("segment"): raise ValueError("Jiný segment v checkpointu.")
        index = next((i for i, m in enumerate(fit["modes"]) if m["mode"] == row["mode"]), None)
        if index is None: raise ValueError("Mód nenalezen v kovariančním fitu.")
        a, b = np.asarray(fit["coefficients"])[1+2*index:3+2*index]
        if a*a+b*b <= 0: raise ValueError("Nulová amplituda v checkpointu.")
        gradient = np.zeros(len(fit["covariance"]))
        gradient[1+2*index:3+2*index] = -DAY/row["frequency"] * np.array([-b, a])/(TWO_PI*(a*a+b*b))
        gradients.append(gradient)
    g = np.array(gradients); covariance = g @ np.asarray(fit["covariance"], dtype=float) @ g.T
    if not np.allclose(np.diag(covariance), np.array([r["sigma"]**2 for r in chosen]), rtol=1e-5):
        raise ValueError("Kovariance checkpointu nesouhlasí s chybami v CSV.")
    return covariance


def load_pipeline(folder, args, snapshot, selected_modes=None):
    folder = Path(folder)
    state_path = folder / "exports_state.json"
    if not state_path.is_file(): raise ValueError("Chybí exports_state.json; nelze ověřit dokončení PM exportu.")
    state = snapshot.json(state_path)
    if state.get("state") not in ("completed", "needs_attention"):
        raise ValueError(f"Exporty nejsou dokončené (stav {state.get('state')}); nejdřív dokonči TESS analýzu.")
    reference = snapshot.json(folder / "reference.json")
    reference_modes = {r['mode']: r for r in reference.get('modes', [])}
    raw = snapshot.csv(folder / "pm.csv")
    if not raw: raise ValueError("Prázdné pm.csv.")
    cadence = cadence_seconds(folder.name)
    for row in raw:
        saved_cadence = number(row.get('cadence_s'))
        if np.isfinite(saved_cadence) and cadence is not None and not np.isclose(saved_cadence, cadence, rtol=.01):
            raise ValueError("Kadence uvnitř pm.csv neodpovídá složce výsledků.")
    known = {r["mode"] for r in raw}
    wanted = set(args.modes or selected_modes or known)
    if wanted - known: raise ValueError("Chybějí zvolené módy: " + ", ".join(sorted(wanted-known)))
    rejected, kept = [], []
    for original in raw:
        reasons = []
        mode = original.get("mode", "")
        t = number(original.get("t_mid_btjd")); y = number(original.get("time_delay_wrapped_s"))
        sigma = number(original.get("sigma_time_delay_conditional_s")); f = number(original.get("f_reference_d_inv"))
        phase = number(original.get("delta_phase_wrapped_cycles")); start = number(original.get("t_start_btjd"))
        end = number(original.get("t_end_btjd")); flags = set(labels(original.get("flags")))
        if mode not in wanted: reasons.append("mode_not_selected")
        if original.get("analysis", "pm") != "pm": reasons.append("not_pm")
        if not all(np.isfinite(v) for v in (t, y, sigma, f, phase, start, end)) or sigma <= 0 or f <= 0:
            reasons.append("missing_or_invalid_measurement")
        if end <= start or not start <= t <= end: reasons.append("invalid_segment_interval")
        if flags & BAD_FLAGS: reasons += sorted(flags & BAD_FLAGS)
        if abs(phase) >= args.phase_limit: reasons.append("phase_outside_safe_wrapped_interval")
        if f > 0 and not np.isclose(y, -DAY*phase/f, rtol=1e-8, atol=1e-6): reasons.append("phase_delay_sign_or_units_mismatch")
        if number(original.get("coverage"), 0) < args.min_coverage: reasons.append("low_segment_coverage")
        amp, sa = number(original.get("amplitude")), number(original.get("sigma_amplitude"))
        significance = amp/sa if sa > 0 else number(original.get("amplitude_significance"))
        if not np.isfinite(significance) or significance < args.min_significance: reasons.append("low_pulsation_amplitude_significance")
        row = dict(time=t, tau=y, sigma=sigma, mode=mode, segment=original.get("segment", ""),
                   start=start, end=end, observed_start=start, observed_end=end,
                   frequency=f, source=original, source_flags=sorted(flags))
        if mode in wanted and not reasons:
            ref = reference_modes.get(mode)
            if ref is None or not np.isclose(number(ref.get('frequency_d_inv')), f, rtol=1e-11, atol=1e-10):
                raise ValueError(f"Referenční frekvence módu {mode} neodpovídá pm.csv; exporty nejsou konzistentní.")
            expected = (number(ref.get('phase_cycles')) + f*(t-number(reference.get('epoch')))) % 1
            saved_expected = number(original.get('phase_expected_cycles'))
            if not np.isfinite(expected) or not np.isfinite(saved_expected) or abs((expected-saved_expected+.5) % 1-.5) > 1e-7:
                raise ValueError(f"Referenční fáze módu {mode} neodpovídá pm.csv; exporty nejsou konzistentní.")
        if reasons: rejected.append(dict(original, rejection_reason=";".join(reasons)))
        else: kept.append(row)
    for mode in sorted(wanted):
        records = sorted((r for r in kept if r["mode"] == mode), key=lambda r: r["time"])
        if len({r["segment"] for r in records}) != len(records): raise ValueError(f"Duplicitní PM řádky módu {mode}.")
        if len(records) < args.min_segments:
            rejected.extend(dict(r["source"], rejection_reason="mode_has_too_few_good_segments") for r in records)
            kept = [r for r in kept if r["mode"] != mode]
            continue
        phases = np.array([-r["tau"]*r["frequency"]/DAY for r in records])
        if np.any(np.abs(np.diff(phases)) > args.phase_limit):
            raise ValueError(f"Mód {mode}: podezření na skok zabalené fáze. Vyřeš počty cyklů nebo zvol jiné --modes.")
    if not kept: raise ValueError("Po kontrole kvality nezůstala použitelná PM měření.")
    # Source intervals must agree for every row of the same segment.
    grouped = defaultdict(list)
    for row in kept: grouped[row["segment"]].append(row)
    for segment, group in grouped.items():
        if not segment or any(not np.allclose([r['time'],r['start'],r['end']],
                                             [group[0]['time'],group[0]['start'],group[0]['end']], atol=1e-7, rtol=0) for r in group):
            raise ValueError(f"Nesouhlasí časy pulsací stejného segmentu: {segment}")
    rows, blocks = [], []
    used_checkpoint_paths = []
    dbpath = folder / STORE_NAME
    with (Store(dbpath) if dbpath.is_file() and args.covariance != "diagonal" else nullcontext(None)) as db:
        for segment, group in sorted(grouped.items(), key=lambda item: item[1][0]["time"]):
            group = sorted(group, key=lambda r: r["mode"])
            if len(group) == 1 or args.covariance == "diagonal":
                covariance = np.diag([r["sigma"]**2 for r in group])
            else:
                matches = []
                stem = "pm_" + Path(segment).stem + "_"
                sources = [(None,p) for p in sorted((folder/"jobs").glob(stem+"*/done.json"))]
                if db is not None:
                    sources.extend((db,n) for n in db.names("jobs/"+stem)
                                   if n.endswith("/done.json") and n.count("/")==2)
                for store,path in sources:
                    try:
                        checkpoint = snapshot.json(path) if store is None else snapshot.db_json(store,path)
                        payload = checkpoint["payload"]
                        checksum = hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False,
                                                      allow_nan=False).encode()).hexdigest()
                        if checkpoint.get("checksum") != checksum: continue
                        name = str(path) if store is None else f"{store.path}::{path}"
                        matches.append((name, covariance_from_checkpoint(checkpoint, group)))
                    except (ValueError, KeyError, TypeError, OSError, StopIteration): continue
                if not matches:
                    raise ValueError(f"Chybí platná mezimódová kovariance pro {segment}. Zkontroluj {STORE_NAME} "
                                     "nebo původní jobs/pm_*/done.json. Diagonální aproximace je možná jen výslovnou volbou.")
                if any(not np.allclose(matches[0][1], m[1], rtol=1e-6, atol=1e-9) for m in matches[1:]):
                    raise ValueError(f"Více různých kompatibilních kovariancí pro {segment}; zkontroluj checkpointy.")
                used_checkpoint_paths.append(matches[0][0]); covariance = matches[0][1]
            rows.extend(group); blocks.append(covariance)
    notes = ["Sigma a kovariance jsou podmíněné na referenci; společná mezisegmentová kovariance reference není zahrnuta.",
             "Fáze nebyly rozbaleny. Počty cyklů přes dlouhé mezery nejsou určeny tímto fitem."]
    if reference.get("reference_status") == "requires_review": notes.append("Referenční pulsace stále vyžadují kontrolu.")
    if state.get("state") == "needs_attention": notes.append("Hlavní běh má needs_attention; zkontroluj podrobný stav a chyby běhu LS.")
    if args.covariance == "diagonal": notes.append("Výslovná aproximace: mezimódové kovariance byly zanedbány.")
    if args.window == "midpoint":
        for row in rows: row["start"] = row["end"] = row["time"]
        notes.append("Orbita vyhodnocena v t_mid; potlačení amplitudy přes PM segment není korigováno.")
    else: notes.append("PM okno aproximováno rovnoměrným průměrem přes skutečný rozsah každého segmentu; není to přesná odezva fázového fitu.")
    data = TimingData(rows, blocks, notes, rejected,
        "diagonal_approximation" if args.covariance == "diagonal" else "segment_fit_covariance")
    data.initialize(args.min_segments)
    data.checkpoints = used_checkpoint_paths
    return data


def cadence_tag(seconds):
    return f"{float(seconds):g}s"


def combine_cadences(loaded, args):
    """One common orbit, separate nuisance terms for each cadence:mode.

    No cross-cadence covariance is available. Select non-overlapping *whole*
    PM blocks before fitting, by a fixed shortest-cadence-first rule. This is
    conservative data selection, not a claim that short cadence is always best.
    Within each retained block preserve the original covariance submatrix.
    """
    if not loaded: raise ValueError('Žádná data pro společný fit.')
    cadences = [job['cadence_s'] for job, _ in loaded]
    if len(set(cadences)) != len(cadences): raise ValueError('Opakovaná kadence ve společném fitu.')
    if len({job['tic'] for job, _ in loaded}) != 1: raise ValueError('Nelze spojit různá TIC.')
    chosen_blocks, occupied, rejected, notes, sources, mode_map = [], [], [], [], [], []
    for job, data in sorted(loaded, key=lambda x: x[0]['cadence_s']):
        tag = cadence_tag(job['cadence_s'])
        notes.extend(data.notes)
        rejected.extend(dict(r, source_cadence=job['cadence'], source_cadence_s=job['cadence_s'],
                             source_folder=str(job['folder'])) for r in data.rejected)
        pending, offset, overlap_segments = [], 0, 0
        for covariance in data.blocks:
            group = data.rows[offset:offset+len(covariance)]; offset += len(covariance)
            first = group[0]
            start = first.get('observed_start', first['start'])
            end = first.get('observed_end', first['end'])
            overlaps = [label for a,b,label in occupied if max(a,start) < min(b,end)-1e-6]
            if overlaps:
                if args.joint_overlap == 'error':
                    raise ValueError(f"Překryv kadencí: {tag}/{first['segment']} a {', '.join(overlaps)}. "
                                     "Mezikadencová kovariance není dostupná; pro výběr kratší kadence použij --joint-overlap prefer-shorter.")
                overlap_segments += 1
                for r in group:
                    rejected.append(dict(r.get('source', {}), source_cadence=job['cadence'],
                        source_cadence_s=job['cadence_s'], source_folder=str(job['folder']),
                        source_mode=r['mode'], source_segment=r['segment'],
                        rejection_reason='joint_overlap_prefer_shorter_cadence', overlap_with=';'.join(overlaps)))
            else: pending.append((group, covariance, start, end))
        counts = Counter(r['mode'] for group,_,_,_ in pending for r in group)
        useful = {m for m,n in counts.items() if n >= args.min_segments}
        too_short = sorted(set(data.modes)-useful)
        kept_segments, kept_measurements, empty_blocks = 0, 0, 0
        for group, covariance, start, end in pending:
            indices = [i for i,r in enumerate(group) if r['mode'] in useful]
            for r in group:
                if r['mode'] not in useful:
                    rejected.append(dict(r.get('source', {}), source_cadence=job['cadence'],
                        source_cadence_s=job['cadence_s'], source_folder=str(job['folder']),
                        source_mode=r['mode'], source_segment=r['segment'],
                        rejection_reason='joint_mode_too_few_segments_after_overlap_selection'))
            if not indices:
                empty_blocks += 1
                continue
            selected = [dict(group[i], mode=tag+':'+group[i]['mode'],
                        segment=tag+':'+group[i]['segment'], source_mode=group[i]['mode'],
                        source_segment=group[i]['segment'], source_cadence=job['cadence'],
                        source_cadence_s=job['cadence_s'], source_folder=str(job['folder'])) for i in indices]
            chosen_blocks.append((selected, covariance[np.ix_(indices, indices)]))
            # Only blocks that will actually enter the likelihood suppress a
            # longer cadence. Removed low-count modes cannot reserve intervals.
            occupied.append((start, end, selected[0]['segment']))
            kept_segments += 1; kept_measurements += len(selected)
        for mode in sorted(useful):
            frequencies = sorted({r['frequency'] for r in data.rows if r['mode']==mode and 'frequency' in r})
            mode_map.append(dict(series=tag+':'+mode, cadence=job['cadence'], cadence_s=job['cadence_s'],
                                 original_mode=mode, frequencies_d_inv=frequencies))
        sources.append(dict(cadence=job['cadence'], cadence_s=job['cadence_s'], source_folder=str(job['folder']),
            selected_modes=job.get('suggested_modes') or 'all_quality_modes', good_modes_before_overlap=data.modes,
            used_modes=sorted(useful), good_segments_before_overlap=data.n_segments,
            used_segments=kept_segments, used_measurements=kept_measurements,
            excluded_overlap_segments=overlap_segments, excluded_low_count_segments=empty_blocks,
            modes_below_minimum_after_overlap=too_short,
            status='used' if kept_segments else 'no_nonoverlapping_data_with_enough_segments'))
    if not chosen_blocks: raise ValueError('Po odstranění překryvů nezůstala použitelná data pro společný fit.')
    chosen_blocks.sort(key=lambda x: (x[0][0]['time'], x[0][0]['segment']))
    combined_rows = [r for group,_ in chosen_blocks for r in group]
    combined_covariances = [cov for _,cov in chosen_blocks]
    notes = list(dict.fromkeys(notes))
    notes += ['Společná orbita předpokládá, že všechny použité pulsace patří téže složce dvojhvězdy.',
              'Každá série kadence:mód má vlastní nulový bod a případně trend; stejné F v různých kadencích není identifikace stejné pulsace.',
              'Mezikadencová kovariance není modelována. Do likelihood vstupují jen nepřekrývající se PM intervaly; referenční řešení jsou podmíněná stejně jako u jednotlivých fitů.']
    if args.joint_overlap == 'prefer-shorter':
        notes.append('Překryvy: předem daná priorita kratší kadence. Vyřazují se celé PM segmenty; jejich hranice se nezkracují. Viz kontrola_kadenci.csv a vyrazena_pm.csv.')
    used_cadences = [s['cadence_s'] for s in sources if s['used_segments']]
    if len(used_cadences)==1:
        notes.append('Po kontrole překryvů přispívá pouze jedna kadence. Tento běh nepřidává nezávislá měření z ostatních kadencí.')
    for s in sources:
        if not s['used_segments']:
            notes.append(f"Kadence {s['cadence']}: žádná použitá měření po kontrole překryvů a počtu segmentů.")
    info = dict(overlap_policy=args.joint_overlap, sources=sources, series=mode_map,
                requested_cadences_s=sorted(cadences), used_cadences_s=used_cadences,
                n_cadences_used=len(used_cadences))
    result = TimingData(combined_rows, combined_covariances, notes, rejected,
                        'joint_nonoverlapping_'+loaded[0][1].covariance_kind, info)
    result.initialize(args.min_segments)
    return result


def load_joint_pipeline(job, args, snapshot):
    loaded = []
    for member in job['members']:
        if member.get('missing'):
            raise ValueError(f"V seznamu je {member['tic']}/{member['cadence']}, ale jeho pm.csv nebylo nalezeno. Společný fit nevynechá schválenou kadenci bez upozornění.")
        if str(member.get('candidate', {}).get('possible_pb2', '')).lower() in ('true','1'):
            raise ValueError(f"{member['cadence']}: starý seznam hlásí možné dvě pulsující složky. Použij ručně revidovaný seznam s módy jedné složky.")
        try: data = load_pipeline(member['folder'], args, snapshot, member.get('suggested_modes'))
        except (ValueError, OSError, KeyError, TypeError) as exc:
            raise ValueError(f"Nelze zařadit kadenci {member['cadence']}: {exc}") from exc
        loaded.append((member, data))
    return combine_cadences(loaded, args)


def load_generic(args, snapshot):
    """Original three-column delays/phase interface, with explicit phase convention."""
    lines = [v for v in snapshot.read(args.input).decode("utf-8-sig").splitlines()
             if v.strip() and not v.lstrip().startswith("#")]
    if not lines: raise ValueError("Vstupní CSV/TXT je prázdné.")
    delimiter = {"tab": "\t", "whitespace": None}.get(args.delimiter, args.delimiter)
    if args.delimiter is None: delimiter = next((d for d in (",", ";", "\t") if d in lines[0]), None)
    if delimiter is not None and len(delimiter) != 1: raise ValueError("Neplatný oddělovač.")
    records = list(csv.reader(lines, delimiter=delimiter)) if delimiter else [v.split("#")[0].split() for v in lines]
    def numeric(value):
        try: float(value); return True
        except ValueError: return False
    header = records.pop(0) if not all(numeric(v) for v in records[0]) else None
    if header: header = [v.strip() for v in header]
    if header and (len(set(header)) != len(header) or any(len(r) != len(header) for r in records)):
        raise ValueError("Duplicitní hlavička nebo nesouhlasící počet sloupců.")
    if header and "mode" in header:
        i = header.index("mode"); available = {v[i] for v in records}
        if len(available) > 1 and (not args.modes or len(args.modes) != 1):
            raise ValueError("Obecné CSV obsahuje více módů; zvol jeden pomocí --modes F1.")
        if args.modes: records = [r for r in records if r[i] in args.modes]
    def column(option, aliases, fallback):
        if option is not None:
            if option.isdigit(): return int(option)
            if header and option in header: return header.index(option)
            raise ValueError(f"Sloupec neexistuje: {option}")
        if header:
            for name in aliases:
                if name in header: return header.index(name)
            raise ValueError(f"Chybí sloupec {aliases}; použij přepínač pro jeho název.")
        return fallback
    phase = args.input_kind == "phase"
    indices = [column(args.time_col, ("time", "t_mid_btjd"), 0),
               column(args.value_col, ("delta_phi",) if phase else ("tau",), 1),
               column(args.error_col, ("phi_err",) if phase else ("tau_err",), 2)]
    try: values = np.asarray([[float(r[i]) for i in indices] for r in records])
    except (ValueError, IndexError) as exc: raise ValueError("Nečíselná hodnota v CSV/TXT.") from exc
    if not len(values): raise ValueError("Po výběru nezůstala data.")
    t, y, s = values.T
    if phase:
        if args.f_puls is None or args.phase_unit is None or args.phase_sign is None:
            raise ValueError("Fázový vstup vyžaduje --f-puls, --phase-unit rad/cycles a --phase-sign -1/1.")
        y, s = phase_to_delay(y, s, args.f_puls, unit=args.phase_unit, sign=args.phase_sign)
    rows = []
    for i in np.argsort(t, kind="stable"):
        rows.append(dict(time=float(t[i]), tau=float(y[i]), sigma=float(s[i]),
            mode=(args.modes or ["PM"])[0], segment=f"measurement_{i+1:06d}",
            start=float(t[i]-args.bin_width_days/2), end=float(t[i]+args.bin_width_days/2),
            frequency=args.f_puls, source_flags=[]))
    notes = ["Obecný CSV/TXT vstup: nezávislé zadané směrodatné chyby, bez automatické filtrace kvality a bez unwrappingu."]
    if args.window == 'midpoint':
        for row in rows: row['start'] = row['end'] = row['time']
    data = TimingData(rows, [np.diag([r["sigma"]**2]) for r in rows], notes, covariance_kind="independent_input_sigma")
    data.initialize(args.min_segments)
    return data


def synthetic_data(seed=42):
    """Variable segment widths, TESS-like long gaps, correlated modes, mode trends."""
    rng = np.random.default_rng(seed)
    times = 1500. + np.r_[np.arange(0, 210, 10.), np.arange(360, 580, 10.), np.arange(730, 1060, 10.)]
    widths = rng.uniform(5, 9, len(times))
    modes = ["F1", "F2", "F3"]
    t_ref = float(np.mean(times)); truth = np.array([167.4, 110., .38, 1.13, 1532.])
    offsets = np.array([5., -8., 12.]); slopes = np.array([.008, -.014, .003])
    rows, blocks = [], []
    for i, (t, width) in enumerate(zip(times, widths)):
        sigma = rng.uniform(3, 6, 3)
        corr = np.full((3, 3), .25); np.fill_diagonal(corr, 1.)
        covariance = sigma[:, None]*corr*sigma[None, :]
        samples = t + .5*width*QUAD_NODES
        orbital = .5*np.sum(QUAD_WEIGHTS*ltte_model(samples, *truth, 0.))
        obs = orbital + offsets + slopes*(t-t_ref) + rng.multivariate_normal(np.zeros(3), covariance)
        for j, mode in enumerate(modes):
            rows.append(dict(time=float(t), tau=float(obs[j]), sigma=float(sigma[j]), mode=mode,
                segment=f"segment_{i+1:04d}.txt", start=float(t-width/2), end=float(t+width/2),
                frequency=[15.088, 12.299, 17.020][j], source_flags=[]))
        blocks.append(covariance)
    data = TimingData(rows, blocks, ["Syntetická data: známé korelace, tři módy, nepravidelné segmenty."],
                      covariance_kind="known_synthetic_covariance")
    data.initialize()
    data.truth = dict(P_orb_days=truth[0], a1_sini_c_s=truth[1], e=truth[2], omega_rad=truth[3], T0_days=truth[4])
    return data


def orbit_average(data, orbital, jac=False):
    """Orbital T0 is relative to t_ref here. No ephemeris terms in this function."""
    samples = data.window_samples
    if jac:
        values = ltte_jacobian(samples, *orbital, 0., last=data.last_geometry)[..., :5]
        return (.5*np.sum(values*QUAD_WEIGHTS[None, :, None], axis=1))[data.window_of_row]
    return (.5*np.sum(ltte_model(samples, *orbital, 0., last=data.last_geometry)*QUAD_WEIGHTS, axis=1))[data.window_of_row]


def fit_linear(design, y, W):
    wd = W @ design; wy = W @ y
    coef, _, rank, _ = np.linalg.lstsq(wd, wy, rcond=None)
    if rank != design.shape[1]: raise ValueError("Lineární model je degenerovaný (časové pokrytí/módy).")
    return coef, float(np.sum((wy-wd@coef)**2))


def period_bounds(data, args):
    typical_steps = []
    for mode in data.modes:
        steps = np.diff(np.sort(data.time[data.mode_index == data.modes.index(mode)]))
        typical_steps.extend(steps[steps > 0])
    pmin = args.period_min if args.period_min is not None else max(20., 4*np.median(typical_steps), 2*np.median(data.widths))
    pmax = args.period_max if args.period_max is not None else .5*data.span
    if not (math.isfinite(pmin) and math.isfinite(pmax) and 0 < pmin < pmax):
        raise ValueError(f"Neplatný rozsah period [{pmin:g}, {pmax:g}] d. "
                         "Výchozí rozsah vyžaduje časový základ přes dvě periody; případně nastav --period-min/--period-max.")
    return float(pmin), float(pmax)


def estimate_periods(data, nuisance, pmin, pmax, args, extra_guess=None):
    """Weighted Astropy LS on a segment-level GLS proxy; fit keeps every mode.

    Per-mode trends are removed only for seeding. Their coefficients are refitted
    with the orbit. This LS proxy and its powers do not define a detection FAP.
    """
    coef, _ = fit_linear(nuisance, data.tau, data.W)
    detrended = data.tau - nuisance@coef
    times, delays, sigma = [], [], []
    offset = 0
    for covariance in data.blocks:
        n = len(covariance); inv_one = np.linalg.solve(covariance, np.ones(n)); denominator = np.sum(inv_one)
        times.append(data.time[offset]); delays.append(inv_one@detrended[offset:offset+n]/denominator)
        sigma.append(np.sqrt(1/denominator)); offset += n
    t = np.array(times)-data.t_ref; y = np.array(delays); s = np.array(sigma)
    n_grid = max(150, int(np.ceil((1/pmin-1/pmax)*data.span*args.samples_per_peak))+1)
    if n_grid > 200000: raise ValueError("Periodogram by měl přes 200 000 frekvencí; zuž rozsah period.")
    frequency = np.linspace(1/pmax, 1/pmin, n_grid)
    power = np.asarray(LombScargle(t, y, dy=s, fit_mean=True).power(frequency))
    if not np.all(np.isfinite(power)): raise ValueError("Nekonečný/neurčený LS periodogram.")
    candidates = np.unique(np.r_[find_peaks(power)[0], 0, len(power)-1, np.argmax(power)])
    peaks = []
    for idx in candidates[np.argsort(power[candidates])[::-1]]:
        if all(abs(frequency[idx]-frequency[j]) > 1/data.span for j in peaks): peaks.append(int(idx))
        if len(peaks) >= args.period_peaks: break
    seeds = []
    def add(period):
        if pmin <= period <= pmax and all(abs(1/period-1/p) > .20/data.span for p in seeds): seeds.append(float(period))
    if args.period_guess is not None:
        if not pmin <= args.period_guess <= pmax: raise ValueError("--period-guess leží mimo rozsah period.")
        add(args.period_guess)
    if extra_guess is not None and np.isfinite(extra_guess): add(extra_guess)
    for idx in peaks:
        for factor in (1., 2., .5): add(factor/frequency[idx])
    return float(1/frequency[np.argmax(power)]), seeds, frequency, power


def initial_guesses(data, nuisance, period, emax):
    """Linear amplitude/angle/nuisance solution at each coarse e,T0 grid point."""
    scored = []
    for ecc in np.unique(np.minimum([.02, .3, .6, .85], .9*emax)):
        for fraction in np.linspace(-.5, .5, 12, endpoint=False):
            epoch = fraction*period
            E, _, _ = orbital_geometry(data.relative_samples, period, ecc, epoch)
            cosine = .5*np.sum((np.cos(E)-ecc)*QUAD_WEIGHTS, axis=1)
            sine = .5*np.sum(np.sqrt(1-ecc*ecc)*np.sin(E)*QUAD_WEIGHTS, axis=1)
            design = np.column_stack([cosine, sine, nuisance])
            coef, score = fit_linear(design, data.tau, data.W)
            amplitude = max(float(np.hypot(coef[0], coef[1])), 1e-6)
            theta = np.r_[period, amplitude, ecc, np.arctan2(-coef[0], -coef[1]), epoch, coef[2:]]
            scored.append((score, theta))
    return [v for _, v in sorted(scored, key=lambda item: item[0])]


@dataclass
class FitResult:
    parameters: np.ndarray
    covariance: np.ndarray
    parameter_names: list[str]
    chi2: float
    dof: int
    t_ref: float
    drift: bool
    ls_period: float
    alternatives: list[dict]
    notes: list[str]
    diagnostics: dict
    frequency: np.ndarray
    power: np.ndarray

    @property
    def errors(self): return np.sqrt(np.maximum(0, np.diag(self.covariance)))

    def predict(self, data):
        orbital = self.parameters[:5].copy(); orbital[4] -= self.t_ref
        return orbit_average(data, orbital) + data.nuisance_design(self.drift)@self.parameters[5:]


def fit_orbit(data, args, progress=None, extra_guess=None):
    pmin, pmax = period_bounds(data, args)
    drift = not args.no_drift; nuisance = data.nuisance_design(drift)
    names = ["P_orb_days", "a1_sini_c_s", "e", "omega_rad", "T0_days"]
    names += ["offset_"+m+"_s" for m in data.modes]
    if drift: names += ["drift_"+m+"_s_per_day" for m in data.modes]
    if len(data.time) <= len(names)+2: raise ValueError("Málo měření pro počet parametrů orbity a nulových bodů.")
    _, null_chi2 = fit_linear(nuisance, data.tau, data.W)
    ls_period, seeds, frequency, power = estimate_periods(data, nuisance, pmin, pmax, args, extra_guess)
    if progress: progress.update(stage="mřížka počátečních orbit", start=0, starts=len(seeds)*args.starts_per_period, evaluations=0)
    print(f"  {data.n_segments} segmentů, módy {', '.join(data.modes)}, P=[{pmin:.3f}, {pmax:.3f}] d, LS={ls_period:.5f} d", flush=True)
    lower = np.r_[pmin, 1e-9, 0., -np.inf, -.5*pmax, np.full(nuisance.shape[1], -np.inf)]
    upper = np.r_[pmax, np.inf, args.e_max, np.inf, .5*pmax, np.full(nuisance.shape[1], np.inf)]
    solutions, failures, evaluated = [], [], 0
    scale = max(float(np.std(data.tau)), float(np.median(data.sigma)), 1.)
    def model(theta): return orbit_average(data, theta[:5]) + nuisance@theta[5:]
    def residual(theta):
        nonlocal evaluated
        evaluated += 1
        if progress: progress.update(evaluations=evaluated)
        return data.W@(model(theta)-data.tau)
    def jacobian(theta):
        return data.W@np.column_stack([orbit_average(data, theta[:5], jac=True), nuisance])
    start = 0
    for period in seeds:
        guesses = initial_guesses(data, nuisance, period, args.e_max)[:args.starts_per_period]
        for theta in guesses:
            start += 1
            if progress: progress.update(stage="Keplerův fit", start=start, seed_period=period)
            theta[0] = np.clip(theta[0], pmin+1e-8*(pmax-pmin), pmax-1e-8*(pmax-pmin))
            theta[4] = np.clip(theta[4], -.499999*pmax, .499999*pmax)
            scales = np.r_[period, max(theta[1], scale), .3, 1., period,
                           np.full(len(data.modes), scale)]
            if drift: scales = np.r_[scales, np.full(len(data.modes), scale/data.span)]
            try:
                fit = least_squares(residual, theta, jac=jacobian, bounds=(lower, upper),
                    method="trf", x_scale=scales, max_nfev=args.max_nfev,
                    ftol=1e-9, xtol=1e-9, gtol=1e-9)
                if not fit.success or not np.all(np.isfinite(fit.x)):
                    failures.append(dict(seed=period, reason=fit.message)); continue
                score = float(np.sum(fit.fun**2)); solutions.append((score, fit))
                if progress: progress.update(best_chi2=round(min(v[0] for v in solutions), 3))
            except (ValueError, RuntimeError, FloatingPointError, np.linalg.LinAlgError) as exc:
                failures.append(dict(seed=period, reason=str(exc)))
        if not args.quiet:
            print(f"  [{start}/{len(seeds)*args.starts_per_period}] P start={period:.4f} d; "
                  f"chi2={min((v[0] for v in solutions), default=math.nan):.3f}", flush=True)
    if not solutions: raise ValueError("Žádný orbitální fit nekonvergoval; zkontroluj data, periody a max-nfev.")
    solutions.sort(key=lambda v: v[0]); score, best = solutions[0]
    theta = best.x.copy(); jac = best.jac
    # A narrow periastron spike can require more quadrature nodes than a smooth orbit.
    nodes_hi, weights_hi = leggauss(2*len(QUAD_NODES))
    centers = np.array([.5*(r['start']+r['end']) for r in data.rows])-data.t_ref
    sample_hi = centers[:,None]+.5*data.widths[:,None]*nodes_hi
    average_hi = .5*np.sum(ltte_model(sample_hi, *theta[:5], 0.)*weights_hi, axis=1)
    quadrature_error_sigma = float(np.max(np.abs(average_hi-orbit_average(data, theta[:5]))/data.sigma))
    if quadrature_error_sigma > .05:
        raise ValueError(f"Kvadratura PM okna není dost přesná ({quadrature_error_sigma:.3g} sigma). "
                         "Zvyš --quadrature-points na 64, 128 nebo 256 a zopakuj fit.")
    # Use a column-scaled SVD: physical parameter units differ by many orders.
    norms = np.linalg.norm(jac, axis=0); norms = np.where(norms > 0, norms, 1.)
    _, singular, vt = np.linalg.svd(jac/norms, full_matrices=False)
    rank = int(np.sum(singular > singular[0]*1e-11))
    covariance = np.full((len(theta), len(theta)), np.nan)
    if rank == len(theta): covariance = (vt.T/singular**2)@vt / np.outer(norms, norms)
    cycles = int(np.rint(theta[4]/theta[0])); theta[4] += data.t_ref-cycles*theta[0]
    transform = np.eye(len(theta)); transform[4, 0] = -cycles
    covariance = transform@covariance@transform.T; theta[3] %= TWO_PI
    alternatives = []
    for alternative_score, sol in solutions[1:]:
        p = sol.x[0]
        if abs(1/p-1/theta[0]) > .5/data.span and all(abs(1/p-1/a['P_orb_days']) > .5/data.span for a in alternatives):
            alternatives.append(dict(P_orb_days=float(p), e=float(sol.x[2]), delta_chi2=alternative_score-score))
    errors = np.sqrt(np.maximum(0, np.diag(covariance))); notes = list(data.notes)
    dof = len(data.time)-len(theta)
    if rank < len(theta): notes.append("Degenerovaný fit: lokální kovarianční chyby nejsou k dispozici.")
    if singular[-1] == 0 or singular[0]/singular[-1] > 1e7: notes.append("Špatně podmíněný Jacobian; silné degenerace parametrů.")
    if theta[2] < .02 or theta[2] < 3*errors[2]: notes.append("Excentricita slučitelná s nulou; omega a T0 nejsou spolehlivě určeny.")
    if theta[2] > .97*args.e_max or theta[2]+3*errors[2] >= args.e_max: notes.append("Excentricita blízko horní meze; ověř meze a profil likelihood.")
    if min(theta[0]-pmin, pmax-theta[0]) < max(number(errors[0], 0), .002*(pmax-pmin)):
        notes.append("Perioda u hranice prohledávaného intervalu.")
    cycles_covered = data.span/theta[0]
    phases = np.unique(((data.time-theta[4])/theta[0]) % 1)
    phase_gap = float(np.max(np.diff(np.r_[np.sort(phases), np.min(phases)+1])))
    if cycles_covered < 2: notes.append("Pozorováno méně než dvě orbity; možná degenerace s trendem.")
    if phase_gap > .35: notes.append("Velká mezera v orbitální fázi; e a orientace mohou být špatně určeny.")
    if score/dof > 2: notes.append("Redukované chi2 > 2; zkontroluj pulsace, chyby a korelace. Sigma nebyla automaticky zvětšena.")
    if alternatives and min(a['delta_chi2'] for a in alternatives) < 9: notes.append("Konkurenční perioda s delta chi2 < 9; lokální chyba nezahrnuje aliasovou nejednoznačnost.")
    if len(data.modes) == 1: notes.append("Pouze jeden pulsující mód; chybí nezávislá kontrola společného PM průběhu.")
    if np.max(data.widths)/theta[0] > .1: notes.append("Některé segmenty přesahují 10 % orbity; ověř aproximaci PM okna kratšími segmenty.")
    # Same covariance, same data, nested null model. Delta BIC is descriptive only.
    delta_bic = (null_chi2+nuisance.shape[1]*np.log(len(data.time))) - (score+len(theta)*np.log(len(data.time)))
    diagnostics = dict(period_bounds_days=[pmin,pmax], period_seeds_days=seeds,
        cycles_covered=cycles_covered, maximum_orbital_phase_gap=phase_gap,
        maximum_segment_days=float(np.max(data.widths)),
        null_ephemeris_chi2=null_chi2, delta_BIC_null_minus_orbit=delta_bic,
        covariance_rank=rank, n_parameters=len(theta), converged_starts=len(solutions),
        maximum_quadrature_difference_sigma=quadrature_error_sigma,
        failed_starts=failures, evaluations=evaluated,
        detection_note="Delta BIC ani LS power nejsou kalibrovaný test binarity; nulová hypotéza má neidentifikované orbitální parametry.")
    return FitResult(theta, covariance, names, score, dof, data.t_ref, drift,
                     ls_period, alternatives, notes, diagnostics, frequency, power)


def derived_parameters(result, primary_mass=None):
    """Propagate the full local covariance; f(M) is not the secondary mass."""
    p, x, e = result.parameters[:3]
    mass_function = 4*np.pi**2*(C_SI*x)**3/(G_SI*(DAY*p)**2*MSUN_SI)
    velocity = TWO_PI*C_SI*x/(DAY*p*np.sqrt(1-e*e))/1000
    axis = C_SI*x/au.value
    def quantity(value, gradient, unit):
        gradient = np.asarray(gradient, float); support = np.flatnonzero(gradient)
        covariance = result.covariance[np.ix_(support, support)]
        var = gradient[support]@covariance@gradient[support] if np.all(np.isfinite(covariance)) else math.nan
        return dict(value=float(value), sigma=float(np.sqrt(max(0, var))) if math.isfinite(var) else None, unit=unit)
    output = dict(
        mass_function=quantity(mass_function, [-2*mass_function/p, 3*mass_function/x, 0], "M_sun"),
        K1=quantity(velocity, [-velocity/p, velocity/x, velocity*e/(1-e*e)], "km/s"),
        a1_sini=quantity(axis, [0, axis/x, 0], "AU"))
    if primary_mass is not None:
        m2 = brentq(lambda m: m**3/(primary_mass+m)**2-mass_function, 1e-10,
                    max(1., primary_mass, mass_function)*1000)
        sigma_f = output['mass_function']['sigma']
        derivative = mass_function*(3/m2-2/(primary_mass+m2))
        output['M2_min_given_M1'] = dict(value=m2, sigma=(sigma_f/derivative if sigma_f is not None else None),
            unit="M_sun", primary_mass_Msun=primary_mass,
            note="sin(i)=1; M1 považována za přesně známou. Chyba M1 není zahrnuta.")
    return output


def classify_mode_check(scale, sigma_scale, chi2, dof):
    """Separate common amplitude and residual scatter; neither proves binarity.

    The red-chi2 > 2 threshold is a diagnostic working rule. The orbit was
    estimated from these same data, so this is not an independent goodness-of-fit
    hypothesis test and its fixed-orbit dof does not account for orbital errors.
    """
    if (dof <= 0 or not all(np.isfinite(v) for v in (scale, sigma_scale, chi2))
            or sigma_scale <= 0 or chi2 < 0):
        return dict(status='degenerate_waveform_check', diagnostic_flags=['invalid_waveform_diagnostic'],
                    common_amplitude_compatible=None, excess_residual_scatter=None)
    antiphase = bool(scale+3*sigma_scale < 0)
    inconsistent = bool(abs(scale-1) > max(3*sigma_scale, .3))
    excess = bool(chi2/dof > 2.)
    flags = []
    if antiphase: flags.append('antiphase')
    if inconsistent: flags.append('different_delay_amplitude')
    if excess: flags.append('excess_residual_scatter')
    status = ('antiphase_review' if antiphase else 'different_amplitude_review' if inconsistent
              else 'excess_residual_scatter_review' if excess else 'compatible_conditional_waveform')
    return dict(status=status, diagnostic_flags=flags,
                common_amplitude_compatible=not antiphase and not inconsistent,
                excess_residual_scatter=excess)


def mode_diagnostics(data, result):
    """Conditional waveform comparison. Orbital parameters fixed at joint solution.

    It can flag antiphase/inconsistent modes. It is not independent confirmation,
    a full leave-one-mode-out fit, or a calibration of statistical significance.
    """
    orbit = result.predict(data)-data.nuisance_design(result.drift)@result.parameters[5:]
    output = []
    for index, mode in enumerate(data.modes):
        mask = data.mode_index == index; y = data.tau[mask]; s = data.sigma[mask]
        design = np.column_stack([orbit[mask], np.ones(sum(mask))])
        if result.drift: design = np.column_stack([design, data.time[mask]-data.t_ref])
        wd = design/s[:, None]
        coef, _, rank, _ = np.linalg.lstsq(wd, y/s, rcond=None)
        if rank < design.shape[1]:
            output.append(dict(mode=mode, n_segments=int(sum(mask)), status="degenerate_waveform_check")); continue
        covariance = np.linalg.inv(wd.T@wd); sigma_scale = np.sqrt(covariance[0, 0])
        chi2 = float(np.sum(((y-design@coef)/s)**2)); dof = int(sum(mask)-len(coef))
        classification = classify_mode_check(coef[0], sigma_scale, chi2, dof)
        output.append(dict(mode=mode, n_segments=int(sum(mask)), scale_of_common_delay=float(coef[0]),
            sigma_scale_conditional=float(sigma_scale), chi2=chi2, dof=dof,
            reduced_chi2=chi2/dof, **classification,
            note="Kontrola tvaru při fixní orbitě; chyby orbity nejsou zahrnuty. Není to nezávislý test binarity."))
    return output


def fit_relations(data, job):
    """Násobky a součty frekvencí mezi sériemi fitu (jen popisky v grafu; chybějící podklady → bez nich)."""
    import kombinace
    folders = {str(s.get('cadence')): s.get('source_folder') for s in (data.joint_info or {}).get('sources', [])}
    if not folders and job.get('folder'):
        folders = {str(job['cadence']): job['folder']}
    def reference(cadence):
        try: return json.loads((Path(folders[cadence])/'reference.json').read_text(encoding='utf-8'))
        except (KeyError, TypeError, OSError, ValueError): return None
    return kombinace.for_series(data.joint_info, job.get('cadence'), data.modes, reference)


def plot_fit(data, result, output, title, show=False, relations=None):
    """relations: {'120s:F3': '2×F1'} – vztahy frekvencí do legendy. Jednotky a popisky určuje styl_grafu."""
    import matplotlib
    if not show: matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    import anglicky
    import styl_grafu
    st = styl_grafu.current()
    p = result.parameters; offset = data.nuisance_design(result.drift)@p[5:]
    observed = data.tau-offset; averaged = result.predict(data)-offset
    grid = np.linspace(np.min(data.time), np.max(data.time), 3000)
    exact = ltte_model(grid, *p[:5], 0., t_ref=data.t_ref)
    phases = ((data.time-p[4])/p[0]) % 1
    pg = np.linspace(0, 1, 1000)
    with plt.rc_context({"font.size": st.font, "axes.spines.top": False, "axes.spines.right": False}):
        fig, axs = plt.subplots(2, 2, figsize=(13, 8.5), constrained_layout=True)
        tic, _, cadence = str(title).partition("/")
        heading = st.heading("orbit", f"{title} | P={p[0]:.4f} d, e={p[2]:.3f}, x={p[1]:.2f} s, "
                             rf"$\chi^2_\nu$={result.chi2/result.dof:.2f}", tic=tic.replace("_", " ").strip(), cadence=cadence.strip(),
                             P=f"{p[0]:.4f} d", e=f"{p[2]:.3f}", x=f"{p[1]:.2f} s", chi2=f"{result.chi2/result.dof:.2f}")
        if heading: fig.suptitle(heading)
        palette = plt.get_cmap("tab10")
        for i, mode in enumerate(data.modes):
            mask = data.mode_index == i
            style = dict(fmt="o", ms=3, color=palette(i % 10), alpha=.75, elinewidth=.65, capsize=0)
            relation = (relations or {}).get(mode) if st.tags else None
            label = f"{mode} ≈ {relation}" if relation else mode
            axs[0, 0].errorbar(st.t(data.time[mask]), st.tau(observed[mask]), yerr=st.tau(data.sigma[mask]), label=label, **style)
            axs[0, 1].errorbar(phases[mask], st.tau(observed[mask]), yerr=st.tau(data.sigma[mask]), **style)
            axs[1, 0].errorbar(st.t(data.time[mask]), st.tau((data.tau-result.predict(data))[mask]), yerr=st.tau(data.sigma[mask]), **style)
        axs[0, 0].plot(st.t(grid), st.tau(exact), "k-", lw=1.2, label="Instantaneous orbit")
        axs[0, 0].plot(st.t(data.time), st.tau(averaged), "kx", ms=3, alpha=.5, label="PM segment model")
        axs[0, 0].set(xlabel=st.label("time", "time"), ylabel=st.label("orbit_delay", "delay"))
        axs[0, 0].legend(fontsize=st.size(7 if len(data.modes)>8 else 8), ncol=3 if len(data.modes)>8 else 2)
        axs[0, 1].plot(pg, st.tau(ltte_model(p[4]+pg*p[0], *p[:5], 0., t_ref=data.t_ref)), "k-", lw=1.2)
        axs[0, 1].set(xlabel=st.label("phase"), ylabel=st.label("orbit_delay", "delay"), xlim=(0, 1))
        axs[1, 0].axhline(0, color="k", lw=.8, ls="--")
        axs[1, 0].set(xlabel=st.label("time", "time"), ylabel=st.label("residual", "delay"))
        st.ticks(axs[0, 0], axs[1, 0])
        # Periodogram ve frekvenci (rovnoměrná mřížka), perioda pro orientaci na horní ose.
        order = np.argsort(result.frequency)
        axs[1, 1].plot(st.f(result.frequency[order]), result.power[order], color="#176b91", lw=1)
        axs[1, 1].axvline(st.f(1/p[0]), color="#cb4a25", lw=1.2,
                          label=f"Best orbit: f = {st.f(1/p[0]):.5f} {st.unit('frequency')} (P = {p[0]:.2f} d)")
        axs[1, 1].set(xlabel=st.label("orbital_frequency", "frequency"), ylabel="LS power (initialisation only)")
        turn = float(st.f(1.))      # osa period: P = turn / f v kterékoli jednotce frekvence
        def _inverse(x):
            x = np.asarray(x, dtype=float)
            with np.errstate(divide="ignore", invalid="ignore"):
                return np.where(np.abs(x) > 1e-12, turn/np.where(np.abs(x) > 1e-12, x, 1), np.inf)
        top = axs[1, 1].secondary_xaxis("top", functions=(_inverse, _inverse))
        top.set_xlabel("Period [d]", fontsize=st.size(9))
        # Popisky period rozmístěné tak, aby se na ose frekvence nepřekrývaly.
        f_lo, f_hi = axs[1, 1].get_xlim()
        width = max(f_hi - f_lo, 1e-12)
        nice = sorted({m * 10**k for k in range(-1, 5) for m in (1, 1.5, 2, 3, 5, 7)}, reverse=True)
        ticks, last = [], None
        for period in nice:
            f = turn/period
            if f_lo < f < f_hi and (last is None or f - last > .09*width):
                ticks.append(period); last = f
        if ticks:
            top.set_xticks(ticks)
            top.set_xticklabels([f"{t:g}" for t in ticks], fontsize=st.size(8))
        axs[1, 1].legend(fontsize=st.size(8))
        for ax in axs.flat: ax.grid(alpha=.18)
        fig.savefig(output, dpi=170, metadata=anglicky.png_metadata(st.note()))
        if show: plt.show()
        plt.close(fig)


REJECTION_TEXT = {
    "mode_not_selected": "mode not selected (manual review or --modes)",
    "not_pm": "not a PM measurement",
    "missing_or_invalid_measurement": "missing or invalid measurement",
    "invalid_segment_interval": "invalid segment boundaries",
    "phase_outside_safe_wrapped_interval": "phase outside the safe range (risk of a cycle slip)",
    "phase_delay_sign_or_units_mismatch": "phase and delay inconsistent in the export",
    "low_segment_coverage": "low data coverage of the segment",
    "low_pulsation_amplitude_significance": "weak pulsation amplitude in the segment",
    "mode_has_too_few_good_segments": "mode has too few segments after the quality checks",
    "joint_overlap_prefer_shorter_cadence": "overlap with a shorter cadence (same photons)",
    "joint_mode_too_few_segments_after_overlap_selection": "too few segments of the mode after removing overlaps",
    "weak_amplitude_formal_significance": "analysis flag: weak amplitude",
    "phase_poorly_constrained": "analysis flag: poorly constrained phase",
}
REJECTION_FIELDS = ["cadence", "mode", "segment", "t_start_btjd", "t_mid_btjd", "t_end_btjd", "reason", "reason_code", "overlaps_with"]


def save_rejections(output, data, job):
    """Úsporně: vyřazená měření PM s důvodem (vyrazena_pm.csv) a přehled kadencí společného fitu
    (kontrola_kadenci.csv). Nevybrané módy jsou jedním řádkem za kadenci a mód, ne po segmentech."""
    rows, unselected = [], {}
    for r in data.rejected:
        cadence = str(r.get('source_cadence') or job.get('cadence') or '')
        mode = str(r.get('source_mode') or r.get('mode') or '')
        codes = [c for c in str(r.get('rejection_reason') or '').split(';') if c]
        if codes == ['mode_not_selected']:
            unselected[(cadence, mode)] = unselected.get((cadence, mode), 0) + 1
            continue
        rows.append(dict(cadence=cadence, mode=mode, segment=r.get('source_segment') or r.get('segment', ''),
                         t_start_btjd=r.get('t_start_btjd', ''), t_mid_btjd=r.get('t_mid_btjd', ''), t_end_btjd=r.get('t_end_btjd', ''),
                         reason='; '.join(REJECTION_TEXT.get(c, c) for c in codes), reason_code=';'.join(codes),
                         overlaps_with=r.get('overlap_with', '')))
    rows.sort(key=lambda r: (r['cadence'], r['mode'], number(r['t_mid_btjd'], 0)))
    rows = [dict(cadence=c, mode=m, segment=f"all {n} segments", reason=REJECTION_TEXT['mode_not_selected'],
                 reason_code='mode_not_selected') for (c, m), n in sorted(unselected.items())] + rows
    save_csv(output/'vyrazena_pm.csv', rows, REJECTION_FIELDS)
    if data.joint_info:
        fields = ['cadence', 'cadence_s', 'status', 'used_segments', 'used_measurements', 'excluded_overlap_segments',
                  'excluded_low_count_segments', 'good_segments_before_overlap', 'used_modes', 'modes_below_minimum_after_overlap']
        save_csv(output/'kontrola_kadenci.csv',
                 [{k: (' '.join(map(str, s.get(k))) if isinstance(s.get(k), list) else s.get(k, '')) for k in fields}
                  for s in data.joint_info['sources']], fields)


def save_outputs(data, result, output, job, args, snapshot, key):
    output.mkdir(parents=True, exist_ok=True)
    diagnostics = mode_diagnostics(data, result)
    amplitude_mismatch = [r['mode'] for r in diagnostics if r.get('common_amplitude_compatible') is False]
    excess_scatter = [r['mode'] for r in diagnostics if r.get('excess_residual_scatter')]
    if amplitude_mismatch:
        result.notes.append("Nesouhlas amplitudy/znaménka společného PM: "+', '.join(amplitude_mismatch)+"; viz mode_checks ve fit_result.json. Prověř intrinsickou proměnnost nebo dvě pulsující složky.")
    if excess_scatter:
        result.notes.append("Nadměrná rezidua při fixní společné orbitě (pracovní mez chi2/dof > 2): "+', '.join(excess_scatter)+". Shoda amplitudy sama neznamená přijatelný fit; prověř model, chyby a pulsace.")
    if any(r['status'] == 'degenerate_waveform_check' for r in diagnostics):
        result.notes.append("Některé diagnostiky pulsací jsou degenerované; viz mode_checks ve fit_result.json.")
    derived = derived_parameters(result, args.primary_mass)
    units = ["day", "s", "", "rad", "day"] + ["s"]*len(data.modes)
    if result.drift: units += ["s/day"]*len(data.modes)
    payload = dict(version=VERSION, created_utc=utc_now(), target=job['tic'], cadence=job['cadence'],
        status="fitted_requires_review", key=key,
        parameters={name: dict(value=float(p), sigma=float(s), unit=u) for name, p, s, u in
                    zip(result.parameter_names, result.parameters, result.errors, units)},
        covariance_parameter_order=result.parameter_names, covariance=result.covariance,
        derived=derived, modes=data.modes, n_measurements=len(data.rows), n_segments=data.n_segments,
        t_ref_days=data.t_ref, chi2=result.chi2, dof=result.dof, reduced_chi2=result.chi2/result.dof,
        ls_initial_period_days=result.ls_period, alternatives=result.alternatives,
        diagnostics=result.diagnostics, mode_checks=diagnostics, notes=result.notes,
        source_hashes=snapshot.hashes, source_folder=str(job['folder']) if job.get('folder') else None if job.get('members') else str(args.input or 'synthetic'),
        source_folders=[str(m['folder']) for m in job.get('members', [])],
        fit_kind='joint_cadences' if data.joint_info else 'single_dataset', joint_cadences=data.joint_info,
        window=args.window, covariance_kind=data.covariance_kind,
        time_system="BTJD/TDB as supplied" if job.get('pipeline') else "as supplied, no conversion",
        error_assumptions="Local covariance, absolute input sigma, segment blocks independent conditional on reference; no alias/cycle ambiguity or red noise included.",
        arguments=vars(args), synthetic_truth=getattr(data, 'truth', None))
    model = result.predict(data)
    if data.joint_info:
        whitened = data.W@(data.tau-model)
        cadence_checks = []
        for source in data.joint_info['sources']:
            mask = np.array([r['source_cadence_s']==source['cadence_s'] for r in data.rows])
            rms = float(np.sqrt(np.average((data.tau[mask]-model[mask])**2, weights=1/data.sigma[mask]**2))) if np.any(mask) else None
            cadence_checks.append(dict(source, chi2_contribution=float(np.sum(whitened[mask]**2)), weighted_residual_rms_s=rms))
        payload['cadence_checks'] = cadence_checks
    plot_fit(data, result, output/'orbita.png', f"{job['tic']} / {job['cadence']}", args.show, fit_relations(data, job))
    save_rejections(output, data, job)
    snapshot.verify()
    save_json(output/'fit_result.json', payload)
    names = ['fit_result.json', 'orbita.png']
    save_json(output/'hotovo.json', dict(key=key, files={n:hashlib.sha256((output/n).read_bytes()).hexdigest() for n in names}))
    return payload


def cached_result(output, key):
    try:
        marker = json.loads((output/'hotovo.json').read_text())
        if marker['key'] != key: return None
        if any(hashlib.sha256((output/n).read_bytes()).hexdigest() != h for n, h in marker['files'].items()): return None
        payload = json.loads((output/'fit_result.json').read_text())
        return payload if payload['key'] == key else None
    except (OSError, ValueError, KeyError): return None


def tic_name(value):
    match = re.fullmatch(r"(?:TIC[_\s]*)?(\d+)", str(value), re.I)
    if not match: raise ValueError(f"Neplatné TIC: {value}")
    return "TIC_"+str(int(match[1]))


def cadence_seconds(value):
    match = re.fullmatch(r"(\d+(?:\.\d+)?)(s|sec|min)", str(value), re.I)
    return float(match[1])*(60 if match[2].lower() == 'min' else 1) if match else None


def discover(root, output, args):
    """Both TIC/tess_ls_results/cadence and run/TIC/cadence layouts."""
    groups = defaultdict(list)
    for current, dirs, files in os.walk(root, followlinks=False):
        folder = Path(current)
        dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS and not d.startswith('.')
                         and not (folder/d).resolve().is_relative_to(output))
        source = folder
        if POINTER in files:   # knihovna hvězd: analýza staršího projektu se jen čte
            source = read_folder(folder); dirs[:] = []
            try: files = os.listdir(source)
            except OSError: continue
        if 'pm.csv' not in files: continue
        if folder.parent.name in ('tess_ls_results', 'analyza'): star = folder.parent.parent.name; preferred = True
        else: star = folder.parent.name; preferred = False
        if not re.fullmatch(r'TIC_\d+', star, re.I): continue
        tic = tic_name(star); seconds = cadence_seconds(folder.name)
        if seconds is None: continue
        if args.tic and tic not in {tic_name(v) for v in args.tic}: continue
        if args.cadences and not any(math.isclose(seconds, v) for v in args.cadences): continue
        groups[(tic, seconds)].append(dict(tic=tic, cadence=folder.name, cadence_s=seconds,
                                          folder=source.resolve(), pipeline=True, preferred=preferred))
    selected = []
    for key, options in groups.items():
        preferred = max(v['preferred'] for v in options)
        options = [v for v in options if v['preferred'] == preferred]
        if len(options) != 1: raise ValueError(f"Více výsledků pro {key}: zvol užší --root.")
        selected.append(options[0])
    return sorted(selected, key=lambda r: (int(r['tic'][4:]), r['cadence_s']))


def select_jobs(args, output):
    if args.demo: return [dict(tic='DEMO', cadence='synthetic', pipeline=False)]
    if args.input:
        if not args.input.is_file(): raise ValueError(f"Vstup neexistuje: {args.input}")
        if args.input.name == 'pm.csv':
            jobs = discover(args.input.parent, output, args)
            if len(jobs) != 1: raise ValueError("pm.csv musí ležet v TIC_.../[tess_ls_results/]kadence/.")
            return jobs
        if args.input.name == 'pm_combined.csv':
            raise ValueError("Pro společný fit použij sousední pm.csv; pm_combined.csv nemá oddělené nulové body módů ani úplné příznaky kvality.")
        return [dict(tic='CSV_'+re.sub(r'[^\w-]', '_', args.input.stem), cadence='input', pipeline=False)]
    if not args.root.is_dir(): raise ValueError(f"Kořen dat neexistuje: {args.root}")
    jobs = discover(args.root, output, args)
    if not jobs: raise ValueError("Nenalezeny pm.csv vybraných TIC/kadencí. --root má být kořen TESS dat nebo hotového běhu.")
    candidate_path = args.candidates
    if candidate_path is None:
        paths = [args.root/'trideni_vysledku/kandidati_dvojhvezd.csv',
                 args.root.parent/'trideni_vysledku/kandidati_dvojhvezd.csv']
        candidate_path = next((p for p in paths if p.is_file()), None)
    candidate_map = {}
    if candidate_path:
        with candidate_path.open(encoding='utf-8-sig', newline='') as f: candidates = list(csv.DictReader(f))
        for row in candidates:
            tic = tic_name(row.get('tic', '')); cadence = number(row.get('cadence_s'), cadence_seconds(row.get('cadence')) or math.nan)
            if not np.isfinite(cadence): raise ValueError("V tabulce kandidátů chybí kadence.")
            key = (tic, cadence)
            if key in candidate_map: raise ValueError(f"Duplicitní kandidát: {key}")
            candidate_map[key] = row
    if not (args.tic or args.all):
        if candidate_path is None:
            raise ValueError("Chybí kandidati_dvojhvezd.csv. Spusť třídění, zadej --candidates ABSOLUTNI_CESTA, "
                             "vyber --tic 308396022 nebo výslovně --all.")
        jobs = [j for j in jobs if (j['tic'], j['cadence_s']) in candidate_map]
        if getattr(args, 'joint_cadences', False):
            found = {(j['tic'],j['cadence_s']) for j in jobs}
            for (tic,sec),row in candidate_map.items():
                if args.cadences and not any(math.isclose(sec,v) for v in args.cadences): continue
                if (tic,sec) not in found:
                    jobs.append(dict(tic=tic,cadence=cadence_tag(sec),cadence_s=sec,
                                     pipeline=True,folder=None,missing=True))
        if not jobs: raise ValueError("Žádný kandidát ze zvolené tabulky nemá nalezené PM výsledky.")
    for job in jobs:
        row = candidate_map.get((job['tic'], job['cadence_s']), {})
        job['candidate'] = row
        job['period_hint'] = number(row.get('pm_period_screen_days'))
        job['suggested_modes'] = labels(row.get('pm_support_modes')) or None
    if args.tic:
        missing = {tic_name(v) for v in args.tic}-{j['tic'] for j in jobs}
        if missing: raise ValueError("Nenalezeny vybrané TIC: "+', '.join(sorted(missing)))
    if getattr(args, 'joint_cadences', False):
        by_tic = defaultdict(list)
        for job in jobs: by_tic[job['tic']].append(job)
        grouped = []
        for tic,members in sorted(by_tic.items(),key=lambda x:int(x[0][4:])):
            members.sort(key=lambda x:x['cadence_s'])
            if len(members)==1:
                grouped.append(members[0])
            else:
                grouped.append(dict(tic=tic,cadence='joint_'+'_'.join(cadence_tag(m['cadence_s']) for m in members),
                                    pipeline=True,members=members))
        return grouped
    return jobs


def summary_row(payload, path, cached=False):
    row = dict(tic=payload['target'], cadence=payload['cadence'], status='reused' if cached else payload['status'],
        modes=payload['modes'], n_segments=payload['n_segments'], n_measurements=payload['n_measurements'],
        reduced_chi2=payload['reduced_chi2'], result_folder=str(path),
        cycles_covered=payload['diagnostics']['cycles_covered'],
        delta_BIC_null_minus_orbit=payload['diagnostics']['delta_BIC_null_minus_orbit'])
    if payload.get('joint_cadences'):
        j = payload['joint_cadences']
        row.update(fit_kind='joint_cadences',n_cadences_used=j['n_cadences_used'],
                   used_cadences_s=j['used_cadences_s'],requested_cadences_s=j['requested_cadences_s'])
    for name in ('P_orb_days', 'a1_sini_c_s', 'e', 'omega_rad', 'T0_days'):
        item = payload['parameters'][name]; row[name] = item['value']; row['sigma_'+name] = item['sigma']
    row['mass_function_Msun'] = payload['derived']['mass_function']['value']
    row['K1_km_s'] = payload['derived']['K1']['value']
    row['notes'] = ' | '.join(payload['notes'])
    return row


def build_parser():
    p = argparse.ArgumentParser(description='Orbitální PM/LTTE fit hotových výsledků TESS; vstupy se nemění.',
                                formatter_class=argparse.ArgumentDefaultsHelpFormatter)
    selection = p.add_mutually_exclusive_group()
    selection.add_argument('--tic', nargs='+', help='Vybrané TIC; např. 308396022. Můžeš zadat více čísel.')
    selection.add_argument('--all', action='store_true', help='Výslovně zpracovat všechny nalezené dvojice, nikoli pouze kandidáty.')
    selection.add_argument('--demo', action='store_true', help='Pouze syntetický společný orbitální fit tří pulsací.')
    selection.add_argument('--input', type=Path, help='Jeden pm.csv nebo obecný CSV/TXT.')
    p.add_argument('--root', type=Path, default=DEFAULT_ROOT, help='Kořen TESS dat nebo běhu s hotovými pm.csv.')
    p.add_argument('--candidates', type=Path, help='CSV z ruční revize nebo třídění: tic, cadence_s, pm_support_modes. Jinak se hledá ROOT/trideni_vysledku/kandidati_dvojhvezd.csv.')
    p.add_argument('--cadences', nargs='+', type=float, help='Kadence V SEKUNDÁCH, např. 120 600. Standardně oddělené fity, s --joint-cadences společná orbita.')
    p.add_argument('--joint-cadences', action='store_true', help='Jedna společná orbita pro vybrané kadence stejného TIC. Výběr podle candidates CSV, pokud jej nepřepíše --tic/--all; cíle s jednou kadencí fituje jednotlivě.')
    p.add_argument('--joint-overlap', choices=('prefer-shorter','error'), default='prefer-shorter', help='Ve společném fitu vyřadit celé překrývající se PM segmenty delší kadence, nebo při překryvu objekt odložit. Kratší kadence má předem danou prioritu.')
    p.add_argument('--modes', '--mode', nargs='+', help='Použít vybrané pulsace jedné složky, např. F1 F2; jinak podporující módy třídění nebo všechny kvalitní.')
    p.add_argument('--output-dir', '--out', type=Path, help='Samostatná výstupní složka; jinak ROOT/orbitalni_fity, se společnými kadencemi ROOT/orbitalni_fity_spolecne.')
    p.add_argument('--list', action='store_true', help='Vypsat vybranou práci bez fitování a bez tvorby výstupů.')
    p.add_argument('--period-min', type=float, help='Nejkratší perioda [d]; jinak max(20, 4*typický krok PM, 2*typická délka segmentu).')
    p.add_argument('--period-max', type=float, help='Nejdelší perioda [d]; jinak polovina časového základu.')
    p.add_argument('--period-guess', type=float, help='Dodatečný počáteční odhad [d], perioda se stále fituje.')
    p.add_argument('--period-peaks', type=int, default=3, help='Počet oddělených LS píků; zkouší se i P/2 a 2P.')
    p.add_argument('--samples-per-peak', type=int, default=12)
    p.add_argument('--starts-per-period', type=int, default=3)
    p.add_argument('--max-nfev', type=int, default=1500)
    p.add_argument('--e-max', type=float, default=.99)
    p.add_argument('--no-drift', action='store_true', help='Pevně nulový trend všech pulsací; standardně se trend každého módu fituje.')
    p.add_argument('--window', choices=('uniform', 'midpoint'), default='uniform', help='Průměr přes délku každého PM segmentu, nebo okamžitý model v t_mid.')
    p.add_argument('--quadrature-points', type=int, choices=(32,64,128,256), default=32, help='Počet bodů kvadratury PM okna. Přesnost výsledného modelu se ověří dvojnásobným počtem.')
    p.add_argument('--covariance', choices=('checkpoint', 'diagonal'), default='checkpoint', help='Mezimódové kovariance z PM checkpointů, nebo výslovná diagonální aproximace.')
    p.add_argument('--min-segments', type=int, default=12)
    p.add_argument('--min-coverage', type=float, default=.5)
    p.add_argument('--min-significance', type=float, default=5., help='Minimum amplituda pulsace / její formální chyba; není to spektrální SNR.')
    p.add_argument('--phase-limit', type=float, default=.4, help='Bezpečný absolutní fázový rozdíl v cyklech, menší než 0.5.')
    p.add_argument('--primary-mass', type=float, help='Volitelná známá hmotnost primáru [M_sun] pro M2_min; bez ní se hmotnost nehádá.')
    p.add_argument('--progress-every', type=float, default=10.)
    p.add_argument('--no-cache', action='store_true', help='Znovu fitovat orbity. Původní pulsace se nikdy nepřepočítávají.')
    p.add_argument('--show', action='store_true', help='Otevřít graf; standardně se jen uloží PNG, bez blokování běhu.')
    p.add_argument('--no-show', action='store_true', help=argparse.SUPPRESS)
    p.add_argument('--quiet', action='store_true', help='Omezit terminálové hlášení; soubory s průběhem zůstávají.')
    p.add_argument('--seed', type=int, default=42, help='Pouze --demo.')
    p.add_argument('--input-kind', choices=('delay', 'phase'), default='delay')
    p.add_argument('--time-col'); p.add_argument('--value-col'); p.add_argument('--error-col')
    p.add_argument('--delimiter', help='Znak oddělovače, tab nebo whitespace; jinak automaticky.')
    p.add_argument('--f-puls', type=float, help='Pro obecný fázový vstup, v cyklech za den.')
    p.add_argument('--phase-unit', choices=('rad', 'cycles'))
    p.add_argument('--phase-sign', choices=(-1, 1), type=int, help='Pro obecný fázový vstup. Pipeline sin(2*pi*f*t+phi): -1.')
    p.add_argument('--bin-width-days', type=float, default=0., help='Pouze obecný CSV/TXT; pevná délka průměrovacího okna v dnech.')
    return p


def main(argv=None):
    global QUAD_NODES, QUAD_WEIGHTS
    parser = build_parser(); args = parser.parse_args(argv)
    QUAD_NODES, QUAD_WEIGHTS = leggauss(args.quadrature_points)
    for key in ('root', 'input', 'candidates', 'output_dir'):
        value = getattr(args, key)
        if value is not None: setattr(args, key, value.expanduser().resolve())
    if args.no_show: args.show = False
    for name in ('period_min', 'period_max', 'period_guess', 'primary_mass'):
        value = getattr(args, name)
        if value is not None and (not np.isfinite(value) or value <= 0): parser.error(name+' musí být kladné konečné číslo.')
    for name in ('period_peaks', 'samples_per_peak', 'starts_per_period', 'max_nfev', 'progress_every', 'min_significance'):
        if not np.isfinite(getattr(args, name)) or getattr(args, name) <= 0: parser.error(name+' musí být kladné.')
    if not np.isfinite(args.e_max) or not 0 < args.e_max < 1: parser.error('e-max musí být mezi 0 a 1.')
    if args.min_segments < 12: parser.error('min-segments musí být alespoň 12.')
    if not 0 < args.min_coverage <= 1 or not 0 < args.phase_limit < .5: parser.error('Neplatné min-coverage/phase-limit.')
    if not np.isfinite(args.bin_width_days) or args.bin_width_days < 0: parser.error('Neplatné bin-width-days.')
    if args.cadences and any(not np.isfinite(v) or v <= 0 for v in args.cadences): parser.error('Neplatné kadence v sekundách.')
    if args.modes and (len(set(args.modes)) != len(args.modes) or any(not re.fullmatch(r'[A-Za-z0-9_-]+', m) for m in args.modes)):
        parser.error('Módy musí být různé jednoduché názvy, například F1 F2.')
    if args.joint_cadences and (args.demo or args.input or args.modes):
        parser.error('--joint-cadences použij s --root a výběrem dvojic z --candidates, případně --tic/--all. Módy různých kadencí vybírej v CSV, ne globálním --modes.')
    output = args.output_dir or (args.root/('orbitalni_fity_demo' if args.demo else 'orbitalni_fity_spolecne' if args.joint_cadences else 'orbitalni_fity'))
    try:
        jobs = select_jobs(args, output)
        if args.list:
            for job in jobs:
                if job.get('members'):
                    print(f"{job['tic']} / společný fit {len(job['members'])} kadencí; překryvy: {args.joint_overlap}")
                for member in job.get('members',[job]):
                    print(f"  {member['tic']} / {member['cadence']} | {member.get('folder', args.input or 'synthetic')} | "
                          f"módy: {args.modes or member.get('suggested_modes') or 'všechny kvalitní'}"+
                          (' | CHYBÍ PM' if member.get('missing') else ''))
            print(f"Celkem {len(jobs)} {'úloh podle TIC' if args.joint_cadences else 'dvojic'}. Výstup: {output}")
            return 0
        if any(job.get('pipeline') for job in jobs) and (args.input_kind != 'delay' or args.bin_width_days != 0):
            raise ValueError('Pipeline má hotové sekundy a vlastní hranice segmentů; nepoužívej input-kind phase nebo bin-width-days.')
        if args.show and len(jobs) > 1: raise ValueError('--show používej jen pro jednu dvojici TIC/kadence.')
        # Every write is below a distinct output tree. Do not allow output over sources.
        for job in jobs:
            for member in job.get('members',[job]):
                folder = member.get('folder')
                if folder and (folder.is_relative_to(output) or output.is_relative_to(folder)):
                    raise ValueError('Výstupní složka se nesmí překrývat se složkou vstupních PM výsledků.')
        if args.input and args.input.is_relative_to(output): raise ValueError('Vstupní soubor nesmí ležet uvnitř výstupu.')
        output.mkdir(parents=True, exist_ok=True)
        # Lock prevents concurrent writes to summaries/heartbeat (Linux, macOS, Windows).
        from portable import exclusive_lock
        try: output_lock = exclusive_lock(output/'orbity.lock'); output_lock.__enter__()
        except BlockingIOError: raise ValueError('Do stejné výstupní složky právě běží jiné orbitální fitování.')
        with ExitStack() as release:
            release.callback(output_lock.__exit__, None, None, None)
            rows, errors = [], []
            with Progress(output, args.progress_every, args.quiet) as progress:
                progress.update(total=len(jobs))
                print(f"Orbitální fit: {len(jobs)} {'úloh podle TIC' if args.joint_cadences else 'dvojic'}. Výstup: {output}", flush=True)
                try:
                    for index, job in enumerate(jobs):
                        progress.update(target=f"{job['tic']}/{job['cadence']}", stage='načítání a kontrola PM', start=0, starts=0, evaluations=0, best_chi2=None)
                        print(f"[{index+1}/{len(jobs)}] {job['tic']}/{job['cadence']}", flush=True)
                        try:
                            if str(job.get('candidate', {}).get('possible_pb2', '')).lower() in ('true', '1') and not args.modes:
                                raise ValueError('Třídění hlásí možné dvě pulsující složky v protifázi. Vyber --modes patřící jedné složce.')
                            snapshot = Snapshot()
                            if job.get('missing'): raise ValueError(f"Chybí pm.csv schválené dvojice {job['tic']}/{job['cadence']}.")
                            if job.get('members'):
                                data = load_joint_pipeline(job, args, snapshot)
                                for entry in data.joint_info['sources']:
                                    print(f"  {entry['cadence']}: použito {entry['used_segments']}/{entry['good_segments_before_overlap']} segmentů; "
                                          f"překryvů vyřazeno {entry['excluded_overlap_segments']}; módy {', '.join(entry['used_modes']) or 'žádné'}",flush=True)
                            elif job.get('pipeline'): data = load_pipeline(job['folder'], args, snapshot, job.get('suggested_modes'))
                            elif args.demo:
                                data = synthetic_data(args.seed)
                                if args.window == 'midpoint':
                                    for row in data.rows: row['start'] = row['end'] = row['time']
                                    data.initialize(args.min_segments)
                                    data.notes.append('Kontrolní fit v t_mid; syntetická měření byla generována s konečnou délkou PM segmentu.')
                            else: data = load_generic(args, snapshot)
                            if args.no_drift: data.notes.append('Lineární trendy byly výslovně fixovány na nulu.')
                            settings = {k:v for k,v in vars(args).items() if k not in
                                        ('quiet','progress_every','list','show','no_show','no_cache','output_dir','tic','all','candidates','root','input')}
                            key = digest([VERSION, snapshot.hashes, settings, job,
                                          np.__version__, scipy.__version__, [dict(r, source=None) for r in data.rows]])
                            destination = output/job['tic']/job['cadence']/('fit_'+key[:12])
                            payload = None if args.no_cache else cached_result(destination, key)
                            reused = payload is not None
                            if payload is None:
                                result = fit_orbit(data, args, progress, job.get('period_hint'))
                                progress.update(stage='grafy a export výsledků')
                                payload = save_outputs(data, result, destination, job, args, snapshot, key)
                            else:
                                snapshot.verify(); print('  Převzato hotové orbitální řešení se shodnými vstupy a nastavením.', flush=True)
                            rows.append(summary_row(payload, destination, reused))
                            print(f"  P={payload['parameters']['P_orb_days']['value']:.6f} d, "
                                  f"e={payload['parameters']['e']['value']:.4f}; {destination/'orbita.png'}", flush=True)
                        except (ValueError, OSError, KeyError, TypeError, sqlite3.Error, np.linalg.LinAlgError) as exc:
                            message = str(exc); print('  ODLOŽENO: '+message, file=sys.stderr, flush=True)
                            errors.append(dict(tic=job['tic'], cadence=job['cadence'], error=message))
                            rows.append(dict(tic=job['tic'], cadence=job['cadence'], status='not_fitted', error=message))
                        save_csv(output/'souhrn_orbit.csv', rows)
                        save_csv(output/'chyby.csv', errors, ['tic','cadence','error'])
                        progress.update(completed=index+1)
                    progress.update(state='needs_attention' if errors else 'completed', stage='hotovo')
                except KeyboardInterrupt:
                    progress.update(state='interrupted', stage='přerušeno')
                    save_csv(output/'souhrn_orbit.csv', rows)
                    save_csv(output/'chyby.csv', errors, ['tic','cadence','error'])
                    print('\nPřerušeno. Zopakuj stejný příkaz; dokončené orbity se převezmou. Rozpracovaný orbitální fit se zopakuje.', file=sys.stderr)
                    return 130
                if progress.thread_error: print('CHYBA průběhu: '+progress.thread_error, file=sys.stderr)
            print(f"Hotovo: {len(rows)-len(errors)} fitů, {len(errors)} odložených úloh. {output/'souhrn_orbit.csv'}")
            return 1 if errors else 0
    except (OSError, ValueError, KeyError) as exc:
        parser.exit(2, 'CHYBA: '+str(exc)+'\n')


if __name__ == '__main__':
    sys.exit(main())
