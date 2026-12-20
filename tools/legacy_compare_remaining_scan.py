"""Finish the frozen legacy archive. Keep all previous review checkpoints separate."""
from __future__ import annotations

import argparse
from collections import Counter
from contextlib import closing
from pathlib import Path
import sqlite3
from threading import Lock

from tools import legacy_compare_quality_scan as scan
from tools import legacy_compare_pack as pack

audit, jobs = scan.audit, scan.jobs
BUCKET = "remaining"
TYPE, SINGLE, OTHER = "词差待核", "原任务仅一批", "混合及其他"


def key(g):
    return g["task"], g["worker"], tuple(g["slots"])


def cohort(out):
    grouped = scan.read(out/"audit_samples.json")["groups"]
    typed = scan.read(out/"type_review.json")["groups"]
    lookup = {key(g):(i,g) for i,g in enumerate(typed)}
    quality = {key(g) for g in scan.read(out/"quality"/"plan.json")["groups"]}
    if len(lookup)!=len(typed) or quality!={key(g) for g in typed if g["quality"]}:
        raise ValueError("Type review and quality cohort disagree")
    result = []
    for i,g in enumerate(grouped):
        if audit.candidate(g):
            continue
        origin = None
        reason = g["after"]
        if reason==audit.TYPE_ONLY:
            origin,source = lookup.pop(key(g))
            if key(g) in quality:
                continue
            section,reason = TYPE,source["reason"]
        else:
            section = SINGLE if reason==audit.SINGLE else OTHER
        result.append(dict(task=g["task"], worker=g["worker"], slots=g["slots"], size=g["size"],
                           audit=i,origin=origin,section=section,reason=reason,
                           examples=[[r["index"],r["path"],r["seed"]] for r in g["rows"]]))
    if lookup:
        raise ValueError("Type review is from another sample inventory")
    return result


def metadata(out,data):
    db = sqlite3.connect(scan.database(out,BUCKET).as_uri()+"?mode=ro",uri=True)
    if db.execute("SELECT token FROM scope").fetchone()!=(data["token"],):
        db.close()
        raise ValueError("Stale metadata scope")
    return db


def load(out):
    data=scan.read(out/BUCKET/"plan.json")
    if data["groups"]!=cohort(out):
        raise ValueError("Rebuild the remaining scan plan before proceeding")
    return data


def run(out,workers,refresh=False):
    groups=cohort(out)
    print("Groups",Counter(g["section"] for g in groups),flush=True)
    data=scan.plan(out,groups=groups,bucket=BUCKET)
    print("Batches",len(data["rows"]),"images",sum(len(r[4]) for r in data["rows"]),flush=True)
    directory=out/"recipe_cache"
    directory.mkdir(exist_ok=True)
    known={p.stem for p in directory.glob("*.json")}
    lock=Lock()
    def reference(file,meta):
        for field in pack.HEAVY:
            ref=meta["parameters"].get(field)
            if not isinstance(ref,dict) or "sha256" not in ref or ref["sha256"] in known:
                continue
            with lock:
                pack.extract(file.as_uri(),field,ref["sha256"],directory)
                known.add(ref["sha256"])
    scan.scan(out,data,workers,refresh,bucket=BUCKET,on_image=reference)
    return data


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out",type=Path,default=jobs.DEFAULT_OUT)
    parser.add_argument("--workers",type=int,default=5)
    parser.add_argument("--refresh",action="store_true")
    args=parser.parse_args()
    out=args.out.resolve()
    with closing(sqlite3.connect(out/"scan.lock",timeout=0)) as lock:
        lock.execute("BEGIN EXCLUSIVE")
        run(out,args.workers,args.refresh)
