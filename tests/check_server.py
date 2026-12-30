"""Smoke test of the Studio server: first-run project, picker, new options, stop, quit."""
import json, os, re, subprocess, sys, tempfile, time
from pathlib import Path
from urllib.request import Request, urlopen
from urllib.error import HTTPError

STUDIO = Path(__file__).resolve().parents[1]

def http(url, method="GET", headers=None, data=None):
    body = json.dumps(data).encode() if data is not None else None
    try:
        with urlopen(Request(url, data=body, method=method, headers=headers or {}), timeout=30) as r:
            return r.status, r.read()
    except HTTPError as e:
        return e.code, e.read()

def unexpected_error():
    """Chyba v programu se má vrátit jako srozumitelná odpověď 500, ne jako zavřené spojení."""
    sys.path[:0] = [str(STUDIO), str(STUDIO / "engines")]
    import contextlib, io, taufit
    handler = next(v for v in vars(taufit).values() if isinstance(v, type) and "call" in vars(v) and "route" in vars(v))
    h = handler.__new__(handler); sent = []
    h.path = "/api/classification/export?id=x"
    h.route = lambda method: [][1]
    h.obj = lambda data, status=200: sent.append((status, data["error"]))
    err = io.StringIO()
    with contextlib.redirect_stderr(err):
        h.call("POST")
    assert len(sent) == 1 and sent[0][0] == 500 and "TauFit běží dál" in sent[0][1] and "IndexError" in sent[0][1] and "check_server.py" in sent[0][1], sent
    assert "Traceback" in err.getvalue() and "/api/classification/export" in err.getvalue()


def main():
    unexpected_error()
    with tempfile.TemporaryDirectory(prefix="studio_server_") as name:
        # resolve(): Windows may hand out the short 8.3 form (C:/Users/RUNNER~1/...);
        # the app stores full paths, so compare against the full form too.
        base = Path(name).resolve(); state = base / "nastaveni"
        log = (base / "server.log").open("w+", encoding="utf-8")
        proc = subprocess.Popen([sys.executable, "-X", "utf8", str(STUDIO / "taufit.py"), "--port", "0", "--no-open", "--state-dir", str(state)],
                                stdout=log, stderr=subprocess.STDOUT)
        try:
            for _ in range(60):
                m = re.search(r"TauFit: (http://127\.0\.0\.1:\d+)", (base / "server.log").read_text(encoding="utf-8", errors="replace"))
                if m: break
                time.sleep(.2)
            url = m[1]
            page = http(url + "/")[1]
            token = re.search(rb'name="tess-session" content="([^"]+)', page)[1].decode()
            h = {"X-Tess-Session": token, "Origin": url}
            hj = {**h, "Content-Type": "application/json"}
            get = lambda path: json.loads(http(url + path, headers=h)[1])
            post = lambda path, data, code=200: (lambda r: (r[0] == code or (_ for _ in ()).throw(AssertionError((r[0], r[1][:500])))) and json.loads(r[1]))(http(url + path, "POST", hj, data))
            assert get("/api/projects") == {}, "first run must start without projects"
            assert json.loads((state / "server.json").read_text())["address"] == url + "/"
            folder = base / "Externí disk" / "TESS data"
            created = post("/api/projects/quick", {"name": "Moje hvězdy", "folder": str(folder)})
            pid = created["id"]; prof = created["projects"][pid]
            assert folder.is_dir() and prof["layout"] == "knihovna" and prof["pm"] == str(folder / "hvezdy"), prof
            st = get(f"/api/state?id={pid}")
            assert st["storage"]["data"] == "ok" and st["sep"] == os.sep
            from urllib.parse import urlencode
            picker = get("/api/picker?" + urlencode({"path": str(base), "kind": "dir"}))
            assert "drives" in picker and any(e["name"] == "Externí disk" for e in picker["entries"])
            post("/api/targets", {"id": pid, "mode": "txt", "text": "260353074\nTIC 279613634"})
            st = get(f"/api/state?id={pid}")
            assert st["library"] is True, st
            # nastavení grafů: výchozí, uložení do projektu, odmítnutí nesmyslu; fity neznámé hvězdy
            assert st["plots"] == st["plots_default"] and st["plots"]["amplitude"] == "percent" and "delay" in st["plots_labels"]
            assert post("/api/plots", {"id": pid, "values": {"delay": "min", "labels": {"delay": "O − C"}}})["plots"]["delay"] == "min"
            assert get(f"/api/state?id={pid}")["plots"]["labels"] == {"delay": "O − C"} and (folder / ".taufit" / "grafy.json").is_file()
            post("/api/plots", {"id": pid, "values": {"font": 500}}, 400); post("/api/plots", {"id": pid, "values": None}, 400)
            assert post("/api/fits/cleanup", {"id": pid, "tics": None, "dry": True})["fits"] == 0
            post("/api/fits", {"id": pid, "tic": "TIC_1", "action": "delete", "refs": ["odebrane:../fit_a"]}, 400)
            post("/api/fits", {"id": pid, "tic": "TIC_1", "action": "format", "refs": ["x"]}, 400); post("/api/fits/cleanup", {"id": pid, "tics": []}, 400)
            assert http(url + f"/api/fits/export?id={pid}", headers=hj)[0] == 404
            stars = get(f"/api/stars?id={pid}")
            assert stars["library"] and stars["stars"] == [] and stars["selected"] == ["260353074", "279613634"], stars
            assert get(f"/api/runs?id={pid}") == {"runs": []}
            # an older project (explicit paths, e.g. JIH/SEVER) keeps the original layout
            old = base / "Starý projekt"; pm = old / "analyza_usporna"
            made = post("/api/projects", {"name": "Starý", "data": str(old), "analysis": str(pm), "pm": str(pm),
                                          "review": str(pm / "PM_grafy" / "revize"), "orbits": str(pm / "orbitalni_fity_spolecne")})
            oid = made["id"]; assert made["projects"][oid].get("layout") != "knihovna", made
            post("/api/targets", {"id": oid, "mode": "txt", "text": "260353074\nTIC 279613634"})
            ost = get(f"/api/state?id={oid}")
            assert not ost["library"] and "vysledky_vyberu" in ost["analysis_used"] and "seznam_2_hvezd_" in ost["analysis_used"], ost
            assert get(f"/api/stars?id={oid}") == {"library": False, "stars": []}
            saved = post("/api/rating", {"id": oid, "key": "TIC_1/120s/fit_a", "value": "dobry"})
            assert Path(saved["file"]).is_file() and state in Path(saved["file"]).parents
            post("/api/start", {"id": pid, "kind": "stats", "options": {"seed": -1}}, 400)
            post("/api/start", {"id": pid, "kind": "mc", "options": {"tics": ["TIC_1"], "params": {"inj_e": []}}}, 400)
            post("/api/start", {"id": pid, "kind": "inventory", "expected_targets": ["1"]}, 409)
            post("/api/classification/rules", {"id": pid, "rules": {}, "expected_rules": "old"}, 409)
            post("/api/classification/rules", {"id": pid, "rules": None}, 400)
            outside = http(url + "/api/open", "POST", hj, {"id": pid, "path": str(base)})
            assert outside[0] == 403, outside
            job = post("/api/start", {"id": pid, "kind": "inventory", "options": {
                "mission": "both", "kepler_cadence": "both", "segment_by": "days", "lc_target": "6", "lc_min": "5", "lc_max": "8"}}, 201)
            assert "--mission both --kepler-cadence both" in job["command"] and "run_engine.py" in job["command"], job["command"]
            post("/api/stop", {"job": job["id"]})
            for _ in range(150):
                if get(f"/api/job?job={job['id']}")["code"] is not None: break
                time.sleep(.3)
            bad = http(url + "/api/start", "POST", hj, {"id": pid, "kind": "download", "options": {"segment_by": "points", "points_target": "100", "points_min": "200", "points_max": "300"}})
            assert bad[0] == 400 and "minimum" in json.loads(bad[1])["error"], bad
            down = post("/api/start", {"id": pid, "kind": "download", "options": {"mission": "kepler", "segment_by": "points",
                       "points_target": "500", "points_min": "400", "points_max": "700"}}, 201)
            assert "--segment-points 500 400 700" in down["command"], down["command"]
            post("/api/stop", {"job": down["id"]})
            for _ in range(150):
                if get(f"/api/job?job={down['id']}")["code"] is not None: break
                time.sleep(.3)
            assert post("/api/quit", {})["ok"]
            proc.wait(timeout=20)
            assert not (state / "server.json").exists()
        finally:
            if proc.poll() is None: proc.kill()
            log.close()
    print("Server: první spuštění, výběr složky, volby Kepler/segmentace, zastavení úlohy a ukončení ověřeny.")

if __name__ == "__main__":
    main()
