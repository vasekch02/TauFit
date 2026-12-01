"""Integration check. Optional --compute runs PM+TRACK and orbital fit on fixtures."""
import argparse
import contextlib
import csv
from html.parser import HTMLParser
import json
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

STUDIO = Path(__file__).resolve().parents[1]
TIC, ANOTHER = "900000001", "900000098"


def http(url, method="GET", headers=(), data=None):
    if data is not None:
        data = json.dumps(data).encode()
    try:
        with urlopen(Request(url, data=data, method=method, headers=dict(headers)), timeout=40) as r:
            return r.status, r.read(), dict(r.headers)
    except HTTPError as e:
        return e.code, e.read(), dict(e.headers)


def until(fn, timeout=100):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        v = fn()
        if v:
            return v
        time.sleep(.28)
    raise AssertionError("Vypršel čas testu.")


class Ids(HTMLParser):
    def __init__(self):
        super().__init__()
        self.ids = set()

    def handle_starttag(self, _tag, attrs):
        id = dict(attrs).get("id")
        if id:
            assert id not in self.ids, id
            self.ids.add(id)


@contextlib.contextmanager
def app(stored, disk):
    with (stored.parent / "server.log").open("w+", encoding="utf-8") as log:
        proc = subprocess.Popen([sys.executable, "-u", str(STUDIO/"studio.py"), "--port", "0", "--no-open",
                                 "--state-dir", str(stored), "--disk", str(disk)],
                                stdout=log, stderr=subprocess.STDOUT, cwd=disk)
        try:
            def address():
                m = re.search(r"TESS Studio: (http://127\.0\.0\.1:\d+)", Path(log.name).read_text())
                if proc.poll() is not None:
                    raise AssertionError(Path(log.name).read_text())
                return m.group(1) if m else None
            yield until(address, 12)
        finally:
            proc.send_signal(signal.SIGINT)
            proc.wait(timeout=12)


def run(legacy_fixture, raw_fixture, calc=False, joint_fixture=None):
    parser = Ids()
    parser.feed((STUDIO/"web/index.html").read_text())
    js = (STUDIO/"web/studio.js").read_text()
    for id in re.findall(r"\$\('([^']+)'\)", js):
        assert id in parser.ids or id.startswith("s-"), id
    with tempfile.TemporaryDirectory(prefix="tess_studio_kontrola_") as name:
        base = Path(name)
        disk = base / "Disk s mezerami a diakritikou"
        disk.mkdir()
        state = base / "state"
        raw = disk / "vstup"
        raw.mkdir()
        source = raw_fixture/("TIC_"+TIC)/"120s"
        for t in (TIC, ANOTHER):
            shutil.copytree(source, raw/("TIC_"+t)/"120s")
        pm = disk/"ulozene PM"
        shutil.copytree(legacy_fixture, pm)
        shutil.copytree(pm/("TIC_"+TIC), pm/("TIC_"+ANOTHER))
        analysis = disk/"analyza"
        review = disk/"revize"
        main_orbits = disk/"orbitalni hlavni"
        main_orbits.mkdir()
        main_summary=main_orbits/"souhrn_orbit.csv"
        main_summary.write_text("tic,cadence,status,error\nTIC_900000098,120s,not_fitted,historicky zaznam\n")
        stored = base/"state"

        with app(stored,disk) as url:
            code, page, _ = http(url+"/")
            assert code == 200 and b"TESS Studio" in page and b"__TESS_SESSION__" not in page
            token = re.search(rb'name="tess-session" content="([^"]+)',page)[1].decode()
            session={"X-Tess-Session":token,"Origin":url}
            meta={**session,"Content-Type":"application/json"}

            def get(path, **q):
                status, body, hdr = http(url+path+("?"+urlencode(q) if q else ""),headers=session)
                assert status==200, (status, body[:1000], path)
                return body, hdr

            def read(path, **q):
                return json.loads(get(path,**q)[0])

            def post(path, body, expected=200):
                actual, content, _ = http(url+path,"POST",meta,body)
                assert actual==expected,(actual,content[:1200],path)
                return json.loads(content)

            def job(kind, expected=(0,), **options):
                data=post("/api/start",{"id":pid,"kind":kind,"options":options},201)
                ended=until(lambda: (j if (j:=read("/api/job",job=data["id"]))["code"] is not None else None),180)
                assert ended["code"] in expected, ended
                return ended

            def set_targets(mode, text="", expected=200):
                return post("/api/targets",{"id":pid,"mode":mode,"text":text},expected)

            status, _, _ = http(url+"/api/projects")
            assert status==403
            assert set(read("/api/projects"))=={"jih","sever"}
            created=post("/api/projects",{"name":"Zkouška", "data":str(raw),"analysis":str(analysis),"pm":str(pm),
                         "review":str(review),"candidates":"","orbits":str(main_orbits),"orbit_engine":"compact","ls_engine":"auto"})
            pid=created["id"]
            assert "Řádek 2" in set_targets("txt",TIC+"\nnone",400)["error"]
            assert set_targets("txt","\ufeffTIC "+TIC+"\r\n# poznámka\r\n"+ANOTHER+"\r\n"+TIC)["targets"]==[TIC,ANOTHER]
            assert set_targets("single","TIC_"+TIC)["targets"]==[TIC]
            state_now=read("/api/state", id=pid)
            scoped=Path(state_now["analysis_used"])
            assert scoped!=analysis and scoped.name=="TIC_"+TIC
            known=read("/api/analysis-index",id=pid)
            assert known and all(r["tic"]=="TIC_"+TIC for r in known),known
            j=job("analysis_list",modes=["pm","track"],cadences=["120"])
            assert "TIC_"+TIC+"/120s" in "\n".join(j["log"]) and ANOTHER not in "\n".join(j["log"])
            assert not scoped.exists()
            if calc:
                run_job=job("analysis_new",expected=(0,1),modes=["pm","track","fm"],cadences=["120"])
                assert (scoped/"run.json").is_file(),run_job
                run=json.loads((scoped/"run.json").read_text())
                assert run["studio_tics"]==[TIC]
                assert len(run["groups"])==1 and run["groups"][0]["star"]=="TIC_"+TIC
                resumed=job("analysis_resume",expected=(0,1))
                assert "--resume" in resumed["command"]
                assert all(ANOTHER not in str(g) for g in json.loads((scoped/"run.json").read_text())["groups"])
                scoped_index=read("/api/analysis-index",id=pid,source="scoped")
                assert scoped_index and scoped_index[0]["id"]==f"TIC_{TIC}/120s",run_job
                assert "fm" in scoped_index[0]["files"],run_job
                pm_png,_=get("/api/analysis-file",id=pid,source="scoped",group=scoped_index[0]["id"],file="pm_plot")
                assert pm_png.startswith(b"\x89PNG")
            for style in ("manual","auto"):
                data=post("/api/start",{"id":pid,"kind":"review","options":{"style":style}},201)
                def review_address():
                    info=read("/api/job",job=data["id"])
                    if info["code"] is not None: raise AssertionError(info)
                    return info["address"]
                child=until(review_address)
                code,page,hdr=http(child)
                assert code==200 and "frame-ancestors "+url in hdr["Content-Security-Policy"],hdr
                cat=json.loads(http(child+"api/catalog")[1])
                assert cat["items"] and {r["tic"] for r in cat["items"]}=={"TIC_"+TIC}
                if style=="auto":assert "auto_labels" in cat
                if style=="manual":
                    item=next(row for row in cat["items"] if row["cadence"]=="120s")
                    detail=json.loads(http(child+"api/item?"+urlencode({"id":item["id"]}))[1])
                    assert not detail.get("fit_problem"), detail.get("fit_problem")
                    rt=re.search(rb"'X-Revize':'([A-Za-z0-9_-]+)'",page)[1].decode()
                    cs={"Origin":child.rstrip("/"),"X-Revize":rt,"Content-Type":"application/json"}
                    save={"id":item["id"],"state":"candidate","revision":item["revision"],"stamp":detail["stamp"],
                          "modes":[],"reason":"","note":"Ověření aplikace"}
                    code,response,_=http(child+"api/save","POST",cs,save)
                    assert code==200 and json.loads(response)["item"]["ready"],response
                post("/api/stop",{"job":data["id"]})
                until(lambda:read("/api/job",job=data["id"])["code"] is not None)
            f=review/"kandidati_pro_fit.csv"
            rows=list(csv.DictReader(f.open(encoding="utf-8-sig")))
            assert len(rows)==1 and rows[0]["tic"]=="TIC_"+TIC and "F1" in rows[0]["pm_support_modes"],rows
            # A different previously approved TIC must not enter this scoped fit.
            with f.open("a",encoding="utf-8",newline="") as out:
                w=csv.DictWriter(out,rows[0].keys())
                w.writerow(rows[0] | {"tic":"TIC_"+ANOTHER})
            out=scoped/"orbitalni_fity_vybrane_zvlast"
            check=job("fit_list",out=str(out),cadences=["120"])
            assert "TIC_"+TIC+"/" in ("".join(check["log"]).replace(" / ","/")) and ANOTHER not in "".join(check["log"]),check
            if calc:
                fit=job("fit",out=str(out),cadences=["120"])
                results=read("/api/gallery",id=pid,directory=str(out))
                found=[r for r in results["items"] if r["kind"]=="fit"]
                assert len(found)==1 and found[0]["tic"]=="TIC_"+TIC,fit
                r=found[0]
                body,h=get("/api/artifact",id=pid,directory=str(out),fit=r["id"],file="fit_result.json")
                payload=json.loads(body)
                assert abs(payload["parameters"]["P_orb_days"]["value"]-510)<25,payload["parameters"]
                replot=job("gallery_export",directory=str(out))
                assert list(out.glob("prehled_orbit_vyber_*.html")),replot
                demo=job("demo")
                synth=read("/api/gallery",id=pid,directory=demo["output"])
                assert len(synth["items"])==1 and synth["items"][0]["kind"]=="fit",synth
            if joint_fixture:
                shared=read("/api/gallery",id=pid,directory=str(joint_fixture))
                assert not shared["items"]
                set_targets("single","900009991")
                shared=read("/api/gallery",id=pid,directory=str(joint_fixture))
                assert any(r["kind"]=="fit" for r in shared["items"]),shared
            assert main_summary.read_text().endswith("historicky zaznam\n")
            set_targets("single",TIC)
        with app(stored,disk) as url:
            a = http(url+"/")[1]
            token = re.search(rb'name="tess-session" content="([^"]+)',a)[1].decode()
            p=json.loads(http(url+"/api/projects",headers={"X-Tess-Session":token})[1])
            assert p[pid]["targets"]==[TIC]
    print("Ověřeno: výběr jednoho TIC i TXT, uložení projektu, PM revize, výběr kandidátů, log a filtry."
          + (" PM, FM a TRACK, navázání a oba testy orbitálního fitu prošly." if calc else ""))


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--pm",required=True,type=Path,help="Syntetické pilotní PM výsledky")
    p.add_argument("--raw",required=True,type=Path,help="Syntetický vstup pilotního běhu")
    p.add_argument("--joint",type=Path,help="Dříve uložený syntetický společný fit")
    p.add_argument("--compute",action="store_true")
    a=p.parse_args()
    run(a.pm,a.raw,a.compute,a.joint)
