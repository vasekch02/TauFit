"""Statistika vzorku na malém syntetickém projektu knihovny (bez nového fitování).

TIC_1 stálé pulsace (jen šum), TIC_2 rostoucí amplituda F1 a frekvenční drift (TRACK), TIC_3 změna amplitudy
bez TRACK (frekvence nevyhodnocena), TIC_4 ve dvou kadencích (počítá se jednou, primární kadence s víc segmenty),
TIC_5 bez revize a TIC_6 kandidát bez fitu (dosud nevyhodnoceno – jen ve vzorku „vše“).
"""
import csv, json, math, sys, tempfile
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "engines"))
import knihovna             # noqa: E402
import statistika_vzorku as S   # noqa: E402

FREQS = {"F1": 12.0, "F2": 12.05, "F3": 17.3}          # F2 leží pod 1/T segmentu (T = 8 d) od F1


def star(P, tic, cadence, n=60, trend=0.0, drift=0.0, track=True, seed=0):
    rng = np.random.default_rng(seed)
    folder = P / "hvezdy" / tic / "analyza" / cadence
    folder.mkdir(parents=True, exist_ok=True)
    ref = [dict(mode=m, frequency_d_inv=f, amplitude=[2e-3, 4e-4, 1e-3][i], amplitude_significance=[200, 40, 100][i])
           for i, (m, f) in enumerate(FREQS.items())]
    (folder / "reference.json").write_text(json.dumps(dict(modes=ref, epoch=2000.0)), encoding="utf-8")
    pm, tr = [], []
    for k in range(n):
        t0 = 2000 + 10 * k; t1 = t0 + 8; tm = t0 + 4
        for i, (m, f) in enumerate(FREQS.items()):
            A0 = ref[i]["amplitude"]; sA = 2e-5
            A = A0 * (1 + (trend * (tm - 2000) / 600 if m == "F1" else 0)) + rng.normal(0, sA)
            pm.append(dict(mode=m, t_mid_btjd=tm, t_start_btjd=t0, t_end_btjd=t1, amplitude=A, sigma_amplitude=sA))
            sf = 1e-5
            tr.append(dict(mode=m, t_mid_btjd=tm, t_start_btjd=t0, t_end_btjd=t1,
                           frequency_d_inv=f + (drift * (tm - 2000) / 365.25 if m == "F1" else 0) + rng.normal(0, sf),
                           sigma_frequency_d_inv=sf, amplitude=A))
    knihovna.write_csv(folder / "pm.csv", pm)
    if track:
        knihovna.write_csv(folder / "track.csv", tr)


def main():
    with tempfile.TemporaryDirectory(prefix="taufit_stat_") as name:
        P = Path(name) / "knihovna"
        star(P, "TIC_1", "120s", seed=1)
        star(P, "TIC_2", "120s", trend=0.3, drift=2e-4, seed=2)
        star(P, "TIC_3", "120s", trend=0.3, track=False, seed=3)
        star(P, "TIC_4", "120s", n=30, seed=4); star(P, "TIC_4", "600s", n=60, seed=5)
        star(P, "TIC_5", "120s", seed=6); star(P, "TIC_6", "120s", seed=7)
        db = P / "prehled" / "revize" / "revize.sqlite3"; db.parent.mkdir(parents=True)
        with knihovna.sql(db) as con:
            con.execute("CREATE TABLE reviews (id TEXT PRIMARY KEY, tic TEXT, cad TEXT, sec REAL, status TEXT, modes TEXT, reason TEXT, note TEXT, stamp TEXT, fit_problem TEXT, updated TEXT, rev INTEGER, snapshot TEXT)")
            for i, (tic, st) in enumerate([("1", "none"), ("2", "none"), ("3", "none"), ("4", "none"), ("6", "candidate")]):
                con.execute("INSERT INTO reviews VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                            (str(i), tic, "120s", 120, st, "", "", "", "", "", "2030-01-01T00:00:00+00:00", 1, ""))
        folder, meta = S.run(P, dict(bootstrap=200), log=lambda m: None)
        stars = {r["tic"]: r for r in csv.DictReader((folder / "statistika_hvezd.csv").open(encoding="utf-8"))}
        modes = list(csv.DictReader((folder / "statistika_modu.csv").open(encoding="utf-8")))
        m = {(r["tic"], r["cadence"], r["mode"]): r for r in modes}
        assert len(stars) == 6 and sorted(stars) == [f"TIC_{i}" for i in range(1, 7)], stars.keys()
        assert {t: stars[t]["trida"] for t in stars} == {"TIC_1": "D", "TIC_2": "D", "TIC_3": "D", "TIC_4": "D", "TIC_5": "N", "TIC_6": "N"}
        # stable star: no change, spread within noise, stable under leave-one-segment-out
        f1 = m[("TIC_1", "120s", "F1")]
        assert f1["A_variable"] == "False" and f1["A_below_noise"] == "True" and f1["f_variable"] == "False" and f1["A_jackknife"] == "stabilní"
        assert stars["TIC_1"]["kategorie_dominantni"] == "žádná"
        # amplitude trend and frequency drift: detected, df/dt recovered within 3σ, R_A ≈ 30 % of the trend range
        f2 = m[("TIC_2", "120s", "F1")]
        assert f2["A_variable"] == "True" and f2["f_variable"] == "True" and float(f2["A_q"]) < 1e-6, f2
        slope, err = float(f2["dfdt_d_inv_per_yr"]), float(f2["sigma_dfdt_d_inv_per_yr"])
        assert abs(slope - 2e-4) < 3 * err + 1e-6, (slope, err)
        assert 15 < float(f2["R_A_pct"]) < 30, f2["R_A_pct"]
        assert stars["TIC_2"]["kategorie_dominantni"] == "A i f"
        # missing TRACK → frequency not evaluated (never "no change")
        f3 = m[("TIC_3", "120s", "F1")]
        assert f3["f_status"].startswith("frekvence nevyhodnocena") and stars["TIC_3"]["kategorie_dominantni"] == "změna A"
        # close peak below 1/T, isolated mode, dominant mode by reference amplitude
        assert f1["peak_group"] == "< 1/T" and m[("TIC_1", "120s", "F3")]["peak_group"] == "≥ 2/T" and f1["dominant"] == "True"
        # two cadences: counted once, primary = more segments; the other cadence is only a cross-check
        assert stars["TIC_4"]["primarni_kadence"] == "600s" and stars["TIC_4"]["dalsi_kadence"] == "120s"
        assert m[("TIC_4", "120s", "F1")]["primary_cadence"] == "False"
        # samples: main D = 4 TIC, all = 6; not-yet-evaluated reported
        summ = {s["vzorek"]: s for s in meta["souhrn"]}
        assert summ["hlavní (D)"]["TIC"] == 4 and summ["vše – před vyloučením kandidátů"]["TIC"] == 6
        assert summ["vše – před vyloučením kandidátů"]["dosud_nevyhodnoceno"] == 2 and summ["hlavní (D)"]["pouzitelne_f"] == 3
        four = summ["hlavní (D)"]["čtyřcestně (A i f vyhodnoceno): A i f"]
        assert four["n"] == 1 and 0 < four["CI95"][0] < four["podil"] < four["CI95"][1] < 1
        # time scales: |ΔA| grows with separation for the trend stars, TIC counted per bin, bootstrap interval
        scales = [r for r in csv.DictReader((folder / "statistika_casovych_skal.csv").open(encoding="utf-8"))
                  if r["vzorek"] == "hlavní (D)" and r["velicina"].startswith("|ΔA|") and r.get("median")]
        first, last = scales[0], scales[-1]
        assert first["interval"] == "10–30 d" and int(first["n_TIC"]) == 4 and float(last["median"]) > float(first["median"])
        assert float(first["CI95_dolni"]) <= float(first["median"]) <= float(first["CI95_horni"])
        # beating simulation: modulation strong below 1/T, weak above 2/T
        sim = meta["simulace_zaznezu"]
        below = [r["R_A_pct"] for r in sim if r["delta_f_krat_T"] < 0.5]
        above = [r["R_A_pct"] for r in sim if r["delta_f_krat_T"] >= 2]
        assert min(below) > 3 * max(above), (below, above)
        for name in ("rozdeleni_RA_Rf.png", "casove_skaly.png", "porovnani_modu.png", "simulace_zaznezu.png"):
            assert (folder / "grafy" / name).is_file() and (P / "prehled" / "statistika" / "grafy" / name).is_file()
    print("Statistika vzorku: stálá hvězda, trend amplitudy a drift frekvence, chybějící TRACK, dvě kadence jednou, vzorky D / D+C / vše, časové škály, simulace záznějů ověřeny.")


if __name__ == "__main__":
    main()
