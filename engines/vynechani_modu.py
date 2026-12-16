#!/usr/bin/env python3
"""Kontrola orbity vynecháním jednoho nezávislého módu (volitelná, spouští se ručně).

Pro uložený fit (fit_result.json) se znovu načtou a ověří jeho podklady (otisky, χ² s uloženými parametry).
Pro každou nezávislou pulsaci g:
  1. z dat se odstraní všechny série pulsace g (stejná frekvence ve všech kadencích) a pro jistotu i všechny
     harmonické/kombinační série (nesou stejnou fázovou modulaci a vynechanou informaci by do fitu vrátily),
  2. orbita se ZNOVU NAJDE ze zbývajících módů stejným fitterem a se stejným nastavením, včetně hledání periody,
  3. vynechaná série se předpoví: τ_g(t) = b + c (t − t_ref) + s·τ_orb(t) s vlastním posunem a trendem;
     nejistota předpovědi orbity (lokální kovariance P, x, e, ω, T0 ze zbývajících módů) se přičte ke kovarianci
     vynechaných měření: V = diag(σ²) + J C Jᵀ,
  4. porovná se χ² předpovědi (s = 1) s H0 vynechané série (jen posun a trend) při stejné kovarianci V:
     Δχ²_pred = χ²_H0 − χ²_pred; volná škála s ± σ_s ukazuje, zda má vynechaná série stejnou amplitudu zpoždění,
  5. stabilita: rozdíl P a x proti úplnému fitu v násobcích kombinované chyby, aliasy (2P, P/2, roční).

Omezení (podmíněná diagnostika): korelace mezi vynechanou sérií a zbývajícími módy v tomtéž segmentu se zanedbává;
nejistoty jsou lokální (bez aliasové nejednoznačnosti) a podmíněné referenčním fitem pulsací. Při nedostatku dat
(méně než dvě nezávislé pulsace, málo segmentů) je výsledek „nelze vyhodnotit“.
"""
from __future__ import annotations

import argparse
import copy
from datetime import datetime
import json
import math
import os
from pathlib import Path
import sys

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
import knihovna                         # noqa: E402
import klasifikace_dvojhvezd as K       # noqa: E402

YEAR = 365.25
CODE_VERSION = "vynechani-1"


def subset(F, data, keep):
    """Nová TimingData jen s řádky, kde keep[i]; kovarianční bloky segmentů se zúží (zachovají kovariance)."""
    rows, blocks, offset = [], [], 0
    for cov in data.blocks:
        n = len(cov)
        idx = [i for i in range(n) if keep[offset + i]]
        if idx:
            rows.extend(data.rows[offset + i] for i in idx)
            blocks.append(np.asarray(cov)[np.ix_(idx, idx)])
        offset += n
    out = F.TimingData(rows, blocks, list(data.notes), [], data.covariance_kind, data.joint_info)
    return out


def segment_average(F, t_start, t_end, func):
    centers, widths = 0.5 * (t_start + t_end), (t_end - t_start)
    samples = centers[:, None] + 0.5 * widths[:, None] * F.QUAD_NODES
    values = func(samples)
    if values.ndim == 3:
        return 0.5 * np.sum(values * F.QUAD_WEIGHTS[None, :, None], axis=1)
    return 0.5 * np.sum(values * F.QUAD_WEIGHTS, axis=1)


def gls(design, y, V):
    """Zobecněné nejmenší čtverce s plnou kovariancí V: (koeficienty, kovariance, χ²)."""
    L = np.linalg.cholesky(V)
    A = np.linalg.solve(L, design)
    b = np.linalg.solve(L, y)
    coef, *_ = np.linalg.lstsq(A, b, rcond=None)
    cov = np.linalg.inv(A.T @ A)
    return coef, cov, float(np.sum((b - A @ coef) ** 2))


def predict_left_out(F, rows, theta, cov5, t_ref):
    """Předpověď vynechané série orbitou ze zbývajících módů (průměr přes segment, se šířením nejistoty orbity)."""
    t = np.array([r["time"] for r in rows]); y = np.array([r["tau"] for r in rows]); s = np.array([r["sigma"] for r in rows])
    a = np.array([r.get("start", r["time"]) for r in rows]); b = np.array([r.get("end", r["time"]) for r in rows])
    orbit = segment_average(F, a, b, lambda x: F.ltte_model(x, *theta[:5], 0.0))
    J = segment_average(F, a, b, lambda x: F.ltte_jacobian(x, *theta[:5], 0.0)[..., :5])
    V = np.diag(s ** 2)
    propagated = bool(np.all(np.isfinite(cov5)))
    if propagated:
        V = V + J @ cov5 @ J.T
    trend = np.column_stack([np.ones_like(t), t - t_ref])
    _, _, chi_pred = gls(trend, y - orbit, V)
    _, _, chi_null = gls(trend, y, V)
    coef, cov, chi_scale = gls(np.column_stack([orbit, trend]), y, V)
    dof = len(t) - 2
    return dict(n=len(t), chi2_pred=chi_pred, chi2_null=chi_null, delta_chi2_pred=chi_null - chi_pred,
                reduced_chi2_pred=chi_pred / dof if dof > 0 else None, scale=float(coef[0]),
                sigma_scale=float(np.sqrt(cov[0, 0])), chi2_scale=chi_scale, prediction_uncertainty=propagated)


def alias_of(P, ref):
    for label, value in (("2P", 2 * ref), ("P/2", ref / 2), ("roční alias +", 1 / abs(1 / ref + 1 / YEAR)),
                         ("roční alias −", 1 / abs(1 / ref - 1 / YEAR) if abs(1 / ref - 1 / YEAR) > 1e-9 else math.inf)):
        if math.isfinite(value) and abs(P - value) <= 0.02 * value:
            return label
    return ""


def run_fit(F, data, args, rules, groups, full_payload):
    """Vlastní kontrola na načtených datech (TimingData) – testovatelné i na syntetických datech."""
    loo = rules.get("loo", {})
    need, kmax = loo.get("prediction_delta_chi2_min", 9.0), loo.get("parameter_sigma_max", 3.0)
    ksig = rules["support"]["scale_sigma_k"]; snr_min = rules["support"]["scale_snr_min"]
    params = full_payload["parameters"]
    P0, sP0 = params["P_orb_days"]["value"], params["P_orb_days"]["sigma"]
    x0, sx0 = params["a1_sini_c_s"]["value"], params["a1_sini_c_s"]["sigma"]
    series = np.array([r["mode"] for r in data.rows])
    dependent = {m["series"] for g in groups for m in g["rows"] if m["combination"]}
    independent = [g for g in groups if not any(m["combination"] for m in g["rows"])]
    out = dict(groups=[], dependent_removed=sorted(dependent), version=CODE_VERSION,
               created=datetime.now().astimezone().isoformat(timespec="seconds"), fit_key=full_payload.get("key"),
               note="Podmíněná diagnostika: zanedbána korelace vynechané série se zbývajícími módy v témže segmentu; "
                    "nejistoty lokální, bez aliasové nejednoznačnosti.")
    if len(independent) < 2:
        out.update(stable=None, summary="nelze vyhodnotit (méně než dvě nezávislé pulsace)")
        return out
    quiet = copy.copy(args); quiet.quiet = True
    for g in independent:
        left = {m["series"] for m in g["rows"]}
        keep = np.array([s not in left and s not in dependent for s in series])
        entry = dict(group=g["id"], series=sorted(left), frequency=g.get("frequency"),
                     supports=any(m["supports"] for m in g["rows"]))
        try:
            rest = subset(F, data, keep)
            rest.initialize(args.min_segments)
            result = F.fit_orbit(rest, quiet)
        except (ValueError, np.linalg.LinAlgError, FloatingPointError) as exc:
            entry.update(state="nelze vyhodnotit", reason=str(exc)[:300])
            out["groups"].append(entry); continue
        theta, cov = result.parameters, result.covariance
        err = result.errors
        P, x = float(theta[0]), float(theta[1])
        dP = abs(P - P0) / math.hypot(sP0 or 0, err[0]) if math.hypot(sP0 or 0, err[0]) > 0 else math.inf
        dx = abs(x - x0) / math.hypot(sx0 or 0, err[1]) if math.hypot(sx0 or 0, err[1]) > 0 else math.inf
        left_rows = [r for r, s in zip(data.rows, series) if s in left]
        try:
            pred = predict_left_out(F, left_rows, theta, cov[:5, :5], rest.t_ref)
        except np.linalg.LinAlgError as exc:
            entry.update(state="nelze vyhodnotit", reason="předpověď: " + str(exc))
            out["groups"].append(entry); continue
        consistent = abs(pred["scale"] - 1) <= ksig * pred["sigma_scale"]
        informative = abs(pred["scale"]) / pred["sigma_scale"] >= snr_min if pred["sigma_scale"] > 0 else False
        predicted = consistent and informative and pred["delta_chi2_pred"] >= need
        params_ok = dP <= kmax and dx <= kmax
        state = ("předpověď potvrzena" if predicted and params_ok else
                 "v rozporu" if (informative and not consistent) or (informative and not params_ok) else
                 "nestabilní parametry" if not params_ok else "neinformativní (slabá série)")
        rivals = [a for a in result.alternatives if a["delta_chi2"] < 9]
        entry.update(state=state, P=P, sigma_P=float(err[0]), x=x, sigma_x=float(err[1]), e=float(theta[2]),
                     delta_P_sigma=dP, delta_x_sigma=dx, alias=alias_of(P, P0), competing_periods=rivals,
                     chi2=result.chi2, dof=result.dof, n_used=len(rest.rows), **pred)
        out["groups"].append(entry)
    supporting = [e for e in out["groups"] if e["supports"]]
    if any(e["state"] in ("v rozporu", "nestabilní parametry") for e in out["groups"]):
        stable = False
    elif not supporting or any(e["state"] == "nelze vyhodnotit" for e in supporting):
        stable = None
    else:
        stable = all(e["state"] == "předpověď potvrzena" for e in supporting)
    counts = {}
    for e in out["groups"]:
        counts[e["state"]] = counts.get(e["state"], 0) + 1
    out.update(stable=stable, summary=("stabilní" if stable else "nestabilní" if stable is False else "nelze vyhodnotit")
               + " (" + ", ".join(f"{k}: {v}" for k, v in counts.items()) + ")")
    return out


def run_star(project, tic, rules=None, star_rows=None):
    project = Path(project)
    rules = rules or K.load_rules(project)
    tic = knihovna.tic_name(tic)
    star_rows = star_rows if star_rows is not None else knihovna.star_status(project)
    data = K.classify_project(project, [r for r in star_rows if r["tic"] == tic], rules)
    row = data["rows"][0] if data["rows"] else None
    if not row or not row.get("fit"):
        raise ValueError(f"{tic}: hvězda nemá aktuální orbitální fit")
    F, payload, args, timing, _ = knihovna.load_fit_data(row["fit"]["folder"], knihovna.stars_dir(project) / tic)
    result = run_fit(F, timing, args, rules, row["evaluation"]["groups"], payload)
    result.update(tic=tic, fit=row["fit"]["id"], rules_version=K.rules_id(rules))
    if not payload.get("_inputs_identical", True):
        result["note"] += " Soubory podkladů byly od fitu znovu zapsány; měření ověřena shodou χ² s uloženými parametry."
    folder = K.classification_dir(project) / "vynechani_modu"
    folder.mkdir(parents=True, exist_ok=True)
    tmp = folder / f"{tic}.json.tmp"
    tmp.write_text(json.dumps(result, ensure_ascii=False, indent=1, default=float), encoding="utf-8")
    os.replace(tmp, folder / f"{tic}.json")
    return result


def main(argv=None):
    p = argparse.ArgumentParser(description="Kontrola orbity vynecháním jednoho módu (znovu najde orbitu ze zbývajících módů).")
    p.add_argument("--project", required=True)
    p.add_argument("--tic", nargs="+", required=True)
    a = p.parse_args(argv)
    errors = 0
    rows = knihovna.star_status(a.project)
    rules = K.load_rules(a.project)
    for i, tic in enumerate(a.tic, 1):
        print(f"[{i}/{len(a.tic)}] {tic}", flush=True)
        try:
            r = run_star(a.project, tic, rules, rows)
            print(f"  {r['summary']}", flush=True)
            for g in r["groups"]:
                print(f"  {g['group']} ({', '.join(g['series'])}): {g['state']}"
                      + (f"; P = {g['P']:.4f} d ({g['delta_P_sigma']:.1f}σ), Δχ²_pred = {g['delta_chi2_pred']:.1f}, s = {g['scale']:.3f} ± {g['sigma_scale']:.3f}"
                         if "P" in g else f"; {g.get('reason', '')}"), flush=True)
        except (ValueError, OSError, KeyError) as exc:
            errors += 1
            print(f"  NELZE: {exc}", file=sys.stderr, flush=True)
    print(f"[VYNECHÁNÍ MÓDU] Hotovo: {len(a.tic) - errors} hvězd, {errors} nelze.", flush=True)
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
