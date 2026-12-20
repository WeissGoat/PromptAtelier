"""Characterize the seven-tag quality cohort. Resume against the frozen batch inventory."""
from __future__ import annotations

import argparse
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from contextlib import closing
from functools import lru_cache
import json
from pathlib import Path
import sqlite3
import time
import zlib

from tools import legacy_compare_full as full
from tools import legacy_compare_quality_scan as scan
from tools import legacy_compare_tasks as jobs
from tools import legacy_compare_type_review as trial

NORMAL, LENGTH, SPELLING, UNCERTAIN, BLOCKED = "normal", "length", "spelling", "uncertain", "blocked"
VERSION = 1


def load(out):
    data = scan.read(out/"quality"/"plan.json")
    trace = scan.read(out/"type_review.json")
    groups = [g for g in trace["groups"] if g["quality"]]
    for g,old in zip(data["groups"],groups,strict=True):
        if any(g[k]!=old[k] for k in ("task","worker","slots","size")):
            raise ValueError("Cohort changed since scan")
        g["wanted"] = sorted({x["slot"] for x in old["quality"]})
    data["key"] = jobs.digest([VERSION, data["token"],data["groups"],trial.QUALITY])
    return data


def metadata(out, data):
    db = sqlite3.connect(scan.database(out).as_uri()+"?mode=ro",uri=True)
    if db.execute("SELECT token FROM scope").fetchone() != (data["token"],):
        db.close()
        raise ValueError("Unexpected scan token")
    return db


def probe(text):
    tokens = trial.rec.TOKEN(text)
    if all(x in tokens for x in trial.QUALITY):
        full = ["absurdres"]+trial.QUALITY+[trial.ANCHOR]
        return dict(kind=NORMAL, paired=any(tokens[i:i+len(full)]==full for i,x in enumerate(tokens) if x==full[0]))
    result = trial.length_probe(tokens)
    if not result:
        return dict(kind=UNCERTAIN, reason="只缺部分或定位不符")
    kind = LENGTH if result["reproduced"] else SPELLING if result["spellingOnly"] else UNCERTAIN
    return dict(kind=kind, tokens=result["tokens"])


def restore(meta, missing):
    """Counterfactual used for matching only. Never modify the stored generation parameters."""
    result = list(meta)
    for i in missing:
        p = meta[i]["parameters"]
        tokens = trial.rec.TOKEN(p["prompt"])
        j = tokens.index(trial.ANCHOR)
        result[i] = dict(meta[i], parameters=dict(p,prompt=", ".join(tokens[:j]+trial.QUALITY+tokens[j:])))
    return result


def key_parts(r):
    pairs = [p for _,p in r["edits"]]
    return [r["artists"][0],r["model"],jobs.logical_slots(r),pairs]


def fingerprint(r):
    return jobs.digest([key_parts(r), sorted(trial.delta(r).items())])


def feature(g, row, meta):
    slots = g["slots"]
    r = jobs.inspect_row(None,row,slots,full=True,metadata=meta)
    reason = full.exclusion(r)
    state = dict(duplicates=r.get("duplicates",[]))
    if reason:
        return dict(state, status=BLOCKED, reason=reason, error=r.get("error"))
    kept = jobs.kept_slots(r)
    state.update(original=r["content"], kept=kept, artist=r["artists"][0],model=r["model"])
    if not set(g["wanted"])<=set(kept) or r["model"]!=trial.rec.LEGACY:
        return dict(state,status=UNCERTAIN,reason="目标列被去重或模型变化")
    checks = {slot:probe(meta[slots.index(slot)]["parameters"]["prompt"]) for slot in g["wanted"]}
    state["checks"] = checks
    kinds = {c["kind"] for c in checks.values()}
    if UNCERTAIN in kinds:
        return dict(state,status=UNCERTAIN,reason="缺词且未通过长度复核")
    status = SPELLING if SPELLING in kinds else LENGTH if LENGTH in kinds else NORMAL
    missing = [slots.index(k) for k,c in checks.items() if c["kind"]!=NORMAL]
    if missing:
        corrected = restore(meta,missing)
        r = jobs.inspect_row(None,row,slots,full=True,metadata=corrected)
        if full.exclusion(r) or kept!=jobs.kept_slots(r):
            return dict(state,status=UNCERTAIN,reason="补词后列不一致")
    return dict(state,status=status, missing=missing, content=r["content"], block=fingerprint(r),
                profile=jobs.digest(key_parts(r)), types=r["types"])


def calculate(batch):
    results = []
    for n,source,g,body,err,token in batch:
        _,_,folder,seed,names = source
        if err:
            f = dict(status=BLOCKED,reason="读取失败",error=err)
        else:
            row = jobs.Row(Path(folder),seed,tuple(Path(folder)/p for p in names))
            f = feature(g,row,json.loads(zlib.decompress(body)))
        results.append((n,token,jobs.canonical(f)))
    return results


def signature(data,n,stamp,error):
    return jobs.digest([data["key"],n,stamp,error])


def analyze(out, data, workers, follow):
    start = time.monotonic()
    src = out/"quality"/"features.sqlite3"
    with closing(metadata(out,data)) as db, closing(jobs.connect(src)) as dest:
        dest.execute("PRAGMA journal_mode=WAL")
        dest.execute("CREATE TABLE IF NOT EXISTS features(id INTEGER PRIMARY KEY, token TEXT, result TEXT)")
        old = dict(dest.execute("SELECT id,token FROM features"))
        states = Counter()
        first = True
        with ProcessPoolExecutor(max_workers=workers) as pool:
            while True:
                pending = []
                for n,stamp,error in db.execute("SELECT id,stamp,error FROM batches"):
                    if not first and n in old:
                        continue
                    token = signature(data,n,stamp,error)
                    if old.get(n)!=token:
                        pending.append((n,token))
                first = False
                for base in range(0,len(pending),workers*256):
                    inputs = []
                    for n,token in pending[base:base+workers*256]:
                        row = data["rows"][n]
                        body,err = db.execute("SELECT body,error FROM batches WHERE id=?",(n,)).fetchone()
                        inputs.append((n,row,data["groups"][row[0]],body,err,token))
                    chunks = [inputs[j:j+64] for j in range(0,len(inputs),64)]
                    for batch in pool.map(calculate,chunks):
                        with dest:
                            dest.executemany("INSERT OR REPLACE INTO features VALUES (?,?,?)",batch)
                        for n,t,f in batch:
                            old[n]=t
                            states[json.loads(f)["status"]]+=1
                if pending:
                    print("Analyzed",len(old),dict(states),round(time.monotonic()-start,1),flush=True)
                if not follow or len(old)==len(data["rows"]):
                    break
                time.sleep(12)


def features(out,data,*,partial=False):
    src = out/"quality"/"features.sqlite3"
    with closing(metadata(out,data)) as db, closing(sqlite3.connect(src.as_uri()+"?mode=ro",uri=True)) as dest:
        valid = {n:signature(data,n,stamp,err) for n,stamp,err in db.execute("SELECT id,stamp,error FROM batches")}
        result = {n:json.loads(value) for n,t,value in dest.execute("SELECT * FROM features") if valid.get(n)==t}
    if not partial and set(result)!=set(range(len(data["rows"]))):
        raise ValueError("Incomplete quality analysis")
    return result


if __name__=="__main__":
    arg = argparse.ArgumentParser(description=__doc__)
    arg.add_argument("--out",type=Path,default=jobs.DEFAULT_OUT)
    arg.add_argument("--workers",type=int,default=4)
    arg.add_argument("--follow",action="store_true")
    args = arg.parse_args()
    out = args.out.resolve()
    analyze(out,load(out),args.workers,args.follow)
