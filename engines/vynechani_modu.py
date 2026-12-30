#!/usr/bin/env python3
"""Kontrola orbity vynecháním jednoho nezávislého módu (volitelná, spouští se ručně).

Pro uložený fit (fit_result.json) se znovu načtou a ověří jeho podklady (otisky, χ² s uloženými parametry).
Pro každou nezávislou pulsaci g:
  1. z dat se odstraní všechny série pulsace g (stejná frekvence ve všech kadencích) a pro jistotu i všechny
     harmonické/kombinační série (nesou stejnou fázovou modulaci a vynechanou informaci by do fitu vrátily),
  2. orbita se ZNOVU NAJDE ze zbývajících módů stejným fitterem a se stejným nastavením, včetně hledání periody,
  3. vynechaná pulsace se předpoví: τ_jk(t) = b_jk + c_jk (t − t_ref) + s·τ_orb(t). Škála s je pro pulsaci jedna,
     posun b_jk a trend c_jk má každá série kadence:mód vlastní, stejně jako v hlavním fitu (bez trendu při --no-drift);
     nejistota předpovědi orbity (lokální kovariance P, x, e, ω, T0 ze zbývajících módů) se přičte ke kovarianci
     vynechaných měření: V = diag(σ²) + J C Jᵀ,
  4. porovná se χ² předpovědi (s = 1) s H0 vynechané pulsace (jen posuny a trendy sérií) při stejné kovarianci V:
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
from pathlib import Path
import re
import shutil
import sys

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
import knihovna                         # noqa: E402
import klasifikace_dvojhvezd as K       # noqa: E402

YEAR = 365.25
CODE_VERSION = K.LOO_VERSION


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


def series_design(rows, t_ref, drift):
    """Pomocné parametry vynechané pulsace – totéž co TimingData.nuisance_design: vlastní posun a (při zapnutém
    driftu) vlastní trend každé série kadence:mód. Kadence mají různé referenční frekvence a fáze, takže jedna
    společná přímka by jejich rozdíl vydávala za nesouhlas s orbitou."""
    t = np.array([r["time"] for r in rows], dtype=float)
    labels, index = np.unique([str(r["mode"]) for r in rows], return_inverse=True)
    offsets = np.eye(len(labels))[np.asarray(index).reshape(-1)]
    return np.column_stack([offsets, offsets * (t - t_ref)[:, None]]) if drift else offsets


def predict_left_out(F, rows, theta, cov5, t_ref, *, drift):
    """Předpověď vynechané pulsace orbitou ze zbývajících módů (průměr přes segment, se šířením nejistoty orbity)."""
    t = np.array([r["time"] for r in rows]); y = np.array([r["tau"] for r in rows]); s = np.array([r["sigma"] for r in rows])
    a = np.array([r.get("start", r["time"]) for r in rows]); b = np.array([r.get("end", r["time"]) for r in rows])
    orbit = segment_average(F, a, b, lambda x: F.ltte_model(x, *theta[:5], 0.0))
    J = segment_average(F, a, b, lambda x: F.ltte_jacobian(x, *theta[:5], 0.0)[..., :5])
    V = np.diag(s ** 2)
    propagated = bool(np.all(np.isfinite(cov5)))
    if propagated:
        V = V + J @ cov5 @ J.T
    trend = series_design(rows, t_ref, drift)
    design = np.column_stack([orbit, trend])
    dof_pred, dof_scale = len(t) - trend.shape[1], len(t) - design.shape[1]
    if dof_scale <= 0:
        raise np.linalg.LinAlgError(f"málo měření ({len(t)}) pro {trend.shape[1]} posunů a trendů a škálu")
    norms = np.linalg.norm(design, axis=0)
    if np.any(norms == 0) or np.linalg.matrix_rank(design / norms, tol=1e-8) < design.shape[1]:
        raise np.linalg.LinAlgError("škálu nelze oddělit od posunů a trendů sérií")
    _, _, chi_pred = gls(trend, y - orbit, V)
    _, _, chi_null = gls(trend, y, V)
    coef, cov, chi_scale = gls(design, y, V)
    return dict(n=len(t), chi2_pred=chi_pred, chi2_null=chi_null, delta_chi2_pred=chi_null - chi_pred,
                reduced_chi2_pred=chi_pred / dof_pred, dof_pred=dof_pred, scale=float(coef[0]),
                sigma_scale=float(np.sqrt(cov[0, 0])), chi2_scale=chi_scale, dof_scale=dof_scale, n_series=len({r["mode"] for r in rows}),
                prediction_uncertainty=propagated)


def alias_of(P, ref):
    for label, value in (("2P", 2 * ref), ("P/2", ref / 2), ("roční alias +", 1 / abs(1 / ref + 1 / YEAR)),
                         ("roční alias −", 1 / abs(1 / ref - 1 / YEAR) if abs(1 / ref - 1 / YEAR) > 1e-9 else math.inf)):
        if math.isfinite(value) and abs(P - value) <= 0.02 * value:
            return label
    return ""


def run_fit(F, data, args, rules, groups, full_payload):
    """Vlastní kontrola na načtených datech (TimingData) – testovatelné i na syntetických datech."""
    params = full_payload["parameters"]
    P0, sP0 = params["P_orb_days"]["value"], params["P_orb_days"]["sigma"]
    x0, sx0 = params["a1_sini_c_s"]["value"], params["a1_sini_c_s"]["sigma"]
    series = np.array([r["mode"] for r in data.rows])
    dependent = K.dependent_series(groups)
    independent = [g for g in groups if not any(m["combination"] for m in g["rows"])]
    diag = full_payload.get("diagnostics") or {}
    full = dict(P=P0, x=x0, e=(params.get("e") or {}).get("value"), N=full_payload.get("n_measurements"),
                delta_bic=diag.get("delta_BIC_null_minus_orbit"), reduced_chi2=full_payload.get("reduced_chi2"))
    out = dict(groups=[], full=full, dependent_removed=sorted(dependent), version=CODE_VERSION,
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
            pred = predict_left_out(F, left_rows, theta, cov[:5, :5], rest.t_ref, drift=not args.no_drift)
        except np.linalg.LinAlgError as exc:
            entry.update(state="nelze vyhodnotit", reason="předpověď: " + str(exc))
            out["groups"].append(entry); continue
        rivals = [a for a in result.alternatives if a["delta_chi2"] < rules["orbit"]["alternative_delta_chi2_min"]]
        entry.update(delta_bic=K.num(result.diagnostics.get("delta_BIC_null_minus_orbit")), N=len(rest.rows),
                     reduced_chi2=result.chi2 / result.dof if result.dof > 0 else None)
        entry.update(P=P, sigma_P=K.num(err[0]), x=x, sigma_x=K.num(err[1]), e=float(theta[2]),
                     delta_P_sigma=K.num(dP), delta_x_sigma=K.num(dx), alias=alias_of(P, P0), competing_periods=rivals,
                     chi2=result.chi2, dof=result.dof, n_used=len(rest.rows), **pred)
        entry["state"] = K.prediction_state(entry, rules)
        out["groups"].append(entry)
    return K.summarize_loo(out)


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
    import historie_fitu
    historie_fitu.keep_older(folder, tic, result["fit"])      # výsledek předchozího fitu zůstane pro porovnání
    keep_old_version(folder, tic)
    with knihovna.atomic_output(folder / f"{tic}.json") as stream:
        json.dump(result, stream, ensure_ascii=False, indent=1, default=float, allow_nan=False)
    return result


def keep_old_version(folder, tic):
    """Výsledek starší verze výpočtu (i téhož fitu) se před přepsáním zkopíruje do starsi_vypocet/."""
    saved = K._json(folder / f"{tic}.json")
    if not isinstance(saved, dict) or saved.get("version") == CODE_VERSION:
        return
    clean = lambda v: re.sub(r"[^\w.-]", "_", str(v or "neznamy"))
    name = f"{tic}__{clean(Path(str(saved.get('fit') or '')).name)}__{clean(saved.get('version'))}.json"
    dest = folder / "starsi_vypocet"
    dest.mkdir(exist_ok=True)
    if not (dest / name).exists():
        shutil.copy2(folder / f"{tic}.json", dest / name)


def describe(g):
    """Řádek do protokolu. Nejistoty orbity bez módu můžou chybět (perioda na okraji rozsahu, singulární kovariance)."""
    n = lambda key, digits: "—" if K.num(g.get(key)) is None else f"{K.num(g[key]):.{digits}f}"
    text = f"  {g['group']} ({', '.join(g['series'])}): {g['state']}"
    if "P" not in g:
        return text + f"; {g.get('reason', '')}"
    return (text + f"; P = {n('P', 4)} d ({n('delta_P_sigma', 1)}σ), Δχ²_pred = {n('delta_chi2_pred', 1)}, "
            f"s = {n('scale', 3)} ± {n('sigma_scale', 3)}"
            + ("" if K.num(g.get("delta_P_sigma")) is not None and K.num(g.get("delta_x_sigma")) is not None
               else "; orbita ze zbývajících módů nemá určenou nejistotu"))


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
                print(describe(g), flush=True)
        except Exception as exc:            # jedna hvězda nesmí ukončit celou (noční) dávku
            errors += 1
            print(f"  NELZE: {type(exc).__name__}: {exc}", file=sys.stderr, flush=True)
    print(f"[VYNECHÁNÍ MÓDU] Hotovo: {len(a.tic) - errors} hvězd, {errors} nelze.", flush=True)
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
