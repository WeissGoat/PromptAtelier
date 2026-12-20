"""Replay curated experiments and index ordered edits for the length review."""
from __future__ import annotations

import argparse
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from contextlib import closing
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import time
import zlib

from tools import legacy_compare_quality as q
from tools import legacy_compare_type_review as trial

jobs,rec,small = q.jobs, trial.rec, trial.small
VERSION = 1


def open_worker(out, candidates):
    global cache, temp, db, store, prior
    cache = out/"recipe_cache"
    temp = TemporaryDirectory(prefix="quality_replay_")
    store = rec.v2.CompareV2Store(root=temp.name)
    db = sqlite3.connect(q.scan.database(out).as_uri()+"?mode=ro",uri=True)
    prior = trial.index_plans(candidates)


def batch(n, slots, f):
    payload, = db.execute("SELECT body FROM batches WHERE id=?", (n,)).fetchone()
    raw = json.loads(zlib.decompress(payload))
    if f["missing"]:
        raw = q.restore(raw,f["missing"])
    return [rec.image(raw[slots.index(slot)],cache) for slot in f["kept"]]


def edits(row, trim=False):
    """Preserve the ordered edit blocks, abstracting over position and word separators."""
    result = []
    for field in ("prompt","negative"):
        words = [rec.words(m[0][field]) for m in row]
        if trim and field=="prompt":
            words = [tuple(w for w in text if "blush" not in w) for text in words]
        for other in words[1:]:
            result.append(tuple((old,new) for old,new,_,_ in trial.review.blocks(words[0],other)))
    return result


def existing(row, f):
    # Every group in this cohort was selected by prompt changes. Check the parameter
    # profile before using that shortcut, including any unexpected mixed batches.
    slots = [v-sum(other<v for other,_ in f["duplicates"]) for v in f["kept"]]
    if jobs.digest([f["artist"],f["model"],slots,[{} for _ in slots[1:]]])!=f["profile"]:
        return []
    hits = []
    params = [{} for _ in slots]
    for k,c in prior.get(trial.lookup(f["artist"],f["model"],params),()):
        for field in ("prompt","negative"):
            if not any(v.get(field+"Diff") for v in c["plan"]) and any(
                rec.TOKEN(m[0][field])!=rec.TOKEN(row[0][0][field]) for m in row[1:]):
                break
        else:
            order = small.replay(store,[row],params,c["params"],c["source"],c["plan"])
            if order:
                hits.append([k,order])
    return hits


def run_chunk(inputs):
    values = []
    for n,token,slots,f in inputs:
        row = batch(n,slots,f)
        shape = jobs.digest([f["profile"],edits(row)])
        trimmed = jobs.digest([f["profile"],edits(row,True)])
        matches = existing(row,f) if f["status"]==q.NORMAL else []
        result = dict(shape=shape, trimmed=trimmed, hits=matches)
        values.append((n,token,jobs.canonical(result)))
    return values


def key(candidates):
    return jobs.digest([candidates,rec.VERSION,VERSION])


def run(out, data, candidates, workers, follow):
    start = time.monotonic()
    stamp = key(candidates)
    with closing(jobs.connect(out/"quality"/"matches.sqlite3")) as dest, closing(
        sqlite3.connect((out/"quality"/"features.sqlite3").as_uri()+"?mode=ro",uri=True)) as feats:
        dest.execute("PRAGMA journal_mode=WAL")
        dest.execute("CREATE TABLE IF NOT EXISTS matches(id INTEGER PRIMARY KEY, token TEXT, result TEXT)")
        old = dict(dest.execute("SELECT id,token FROM matches"))
        first = True
        checked = set()
        stats = Counter()
        with ProcessPoolExecutor(max_workers=workers,initializer=open_worker,initargs=(out,candidates)) as pool:
            while True:
                pending = []
                for n,t,value in feats.execute("SELECT * FROM features"):
                    if not first and n in checked:
                        continue
                    checked.add(n)
                    token = jobs.digest([stamp,t])
                    if old.get(n)==token:
                        continue
                    f = json.loads(value)
                    if f["status"] in (q.UNCERTAIN,q.BLOCKED):
                        continue
                    slots = data["groups"][data["rows"][n][0]]["slots"]
                    pending.append((n,token,slots,f))
                first = False
                for base in range(0,len(pending),4096):
                    part = pending[base:base+4096]
                    chunks = [part[j:j+32] for j in range(0,len(part),32)]
                    for results in pool.map(run_chunk,chunks):
                        with dest:
                            dest.executemany("INSERT OR REPLACE INTO matches VALUES(?,?,?)",results)
                        for n,t,v in results:
                            old[n]=t
                            stats[len(json.loads(v)["hits"])]+=1
                    print("Indexed",len(old),dict(stats),round(time.monotonic()-start,1),flush=True)
                if not follow or len(checked)==len(data["rows"]):
                    break
                time.sleep(15)


def collect(out, data, candidates, *, partial=False):
    features = q.features(out,data,partial=partial)
    stamp = key(candidates)
    with closing(sqlite3.connect((out/"quality"/"matches.sqlite3").as_uri()+"?mode=ro",uri=True)) as db:
        db.execute("ATTACH DATABASE ? AS f", ((out/"quality"/"features.sqlite3").as_uri()+"?mode=ro",))
        for n,t,v,src in db.execute("SELECT a.id,a.token,a.result,b.token FROM matches a JOIN f.features b ON a.id=b.id"):
            if n in features and jobs.digest([stamp,src])==t:
                features[n].update(json.loads(v))
                features[n]["stamp"]=t
    if not partial and any("shape" not in f and f["status"] not in (q.UNCERTAIN,q.BLOCKED) for f in features.values()):
        raise ValueError("Complete the edit index before publishing")
    return features


if __name__=="__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out",type=Path,default=jobs.DEFAULT_OUT)
    parser.add_argument("--workers",type=int,default=4)
    parser.add_argument("--follow",action="store_true")
    args = parser.parse_args()
    out = args.out.resolve()
    run(out,q.load(out),trial.catalog(out),args.workers,args.follow)
