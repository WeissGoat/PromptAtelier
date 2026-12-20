"""Resume the full scan of the quality-block cohort without changing the original scan."""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import threading
import time
import zlib

from tools import legacy_compare_audit as audit
from tools import legacy_compare_tasks as jobs


def read(path):
    return json.loads(path.read_text("utf8"))


def stamp(path):
    f = path.stat()
    return f.st_size, f.st_mtime_ns


def cohort(out):
    return [dict(task=g["task"], worker=g["worker"], slots=g["slots"], size=g["size"],
                 examples=[[r["index"],r["path"],r["seed"]] for r in g["rows"]])
            for g in read(out/"type_review.json")["groups"] if g["quality"]]


def plan(out, *, groups=None, bucket="quality"):
    dest = out/bucket/"plan.json"
    dest.parent.mkdir(exist_ok=True)
    if groups is None:
        groups = cohort(out)
    if not groups:
        raise ValueError("Missing quality cohort")
    inventory = out/"inventory.sqlite3"
    wal = inventory.with_suffix(".sqlite3-wal")
    def signature():
        return jobs.digest([1, jobs.VERSION, groups, stamp(inventory),
                            stamp(wal) if wal.exists() and wal.stat().st_size else None])
    token = signature()
    if dest.exists():
        prior = read(dest)
        if prior["token"] == token:
            return prior
    pools, _ = jobs.inventory_pools(out)
    selected = {}
    for g in groups:
        key = (*g["task"].rsplit("_",1),g["worker"],tuple(g["slots"]))
        if key in selected or len(pools[key]) != g["size"]:
            raise ValueError(f"Inventory mismatch {key}")
        for i,path,seed in g["examples"]:
            _,root,day,rel,_,actual = pools[key][i]
            if Path(root,day,rel)!=Path(path) or actual!=seed:
                raise ValueError(f"Sample mismatch {path}")
        selected[key] = range(g["size"])
    rows = []
    for n,(_, group) in enumerate(jobs.select_rows(out,pools,selected).values()):
        for i,r in enumerate(group):
            rows.append([n,i,str(r.folder),r.seed,[p.name for p in r.files]])
    rows.sort(key=lambda x:(Path(x[2]).parent,x[2].rsplit("_",1)[-1]))
    if signature()!=token or len({(r[2],r[4][0]) for r in rows})!=len(rows):
        raise ValueError("Ambiguous or changing inventory")
    data = dict(token=token, groups=groups, rows=rows)
    audit.write(dest,jobs.canonical(data))
    return data


def database(out,bucket="quality"):
    return out/bucket/"metadata.sqlite3"


def scan(out, data, workers, refresh, *, bucket="quality", on_image=None):
    src = (out/"task_samples.sqlite3").as_uri()+"?mode=ro"
    token = data["token"]
    local = threading.local()
    started = time.monotonic()
    total = Counter()
    def collect(entry):
        n, (g,i,path,seed,files), prior = entry
        folder = Path(path)
        counts = Counter()
        try:
            stats = jobs.canonical([stamp(folder/f) for f in files])
            if stats == prior:
                return None, Counter(unchanged=1)
            batch = []
            for name,(size,mtime) in zip(files,json.loads(stats),strict=True):
                file = folder/name
                meta = None
                if i in points[g]:
                    if not hasattr(local,"db"):
                        local.db = sqlite3.connect(src,uri=True)
                    found = local.db.execute("""SELECT payload FROM samples WHERE path=? AND size=? AND modified=?
                                             AND version=? AND error IS NULL""",(str(file),size,mtime,jobs.VERSION)).fetchone()
                    if found:
                        meta = json.loads(zlib.decompress(found[0]))
                        counts["reused"] += 1
                if meta is None:
                    meta = jobs.metadata(file)
                    counts["read"] += 1
                if int(meta["parameters"]["seed"])!=seed:
                    raise ValueError(f"Seed mismatch: {file}")
                if on_image is not None:
                    on_image(file,meta)
                batch.append(meta)
            body = zlib.compress(jobs.canonical(batch).encode(),1)
            return (n,stats,body,None), counts
        except (OSError, ValueError, KeyError, TypeError, zlib.error) as exc:
            if not Path(folder.anchor).exists():
                raise
            counts["errors"] += 1
            return (n,None,None,str(exc)[:400]), counts

    points = [{p[0] for p in g["examples"]} for g in data["groups"]]
    with closing(jobs.connect(database(out,bucket))) as db:
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("CREATE TABLE IF NOT EXISTS scope(token TEXT PRIMARY KEY)")
        db.execute("CREATE TABLE IF NOT EXISTS batches(id INTEGER PRIMARY KEY, stamp TEXT, body BLOB, error TEXT)")
        with db:
            if list(db.execute("SELECT token FROM scope")) not in ([],[(token,)]):
                raise ValueError("Scan scope changed. Preserve the previous quality directory before rebuilding.")
            db.execute("INSERT OR IGNORE INTO scope VALUES(?)",(token,))
        done = dict(db.execute("SELECT id,stamp FROM batches WHERE error IS NULL"))
        by_drive = defaultdict(list)
        for n,r in enumerate(data["rows"]):
            if refresh or n not in done:
                by_drive[Path(r[2]).drive].append((n,r,done.get(n)))
        print("Resumed", 0 if refresh else len(done), "pending", {d:len(v) for d,v in by_drive.items()}, flush=True)
        mutex = threading.Lock()
        stop = threading.Event()
        def drive_run(drive, pending):
            with closing(jobs.connect(database(out,bucket))) as conn, ThreadPoolExecutor(max_workers=workers) as pool:
                counts = Counter()
                for start in range(0,len(pending),96):
                    if stop.is_set():
                        return
                    portion = pending[start:start+96]
                    saved = []
                    for item,delta in pool.map(collect,portion):
                        counts.update(delta)
                        if item is not None:
                            saved.append(item)
                    with conn:
                        conn.executemany("INSERT OR REPLACE INTO batches VALUES(?,?,?,?)",saved)
                    counts["checked"] += len(portion)
                    if start%960==0 or counts["checked"]==len(pending):
                        print(drive, counts["checked"],"/",len(pending),dict(counts),round(time.monotonic()-started,1),flush=True)
                with mutex:
                    total.update(counts)
        with ThreadPoolExecutor(max_workers=max(1,len(by_drive))) as drives:
            futures = [drives.submit(drive_run,d,pending) for d,pending in by_drive.items()]
            try:
                for f in futures:
                    f.result()
            finally:
                stop.set()
        if db.execute("SELECT count(*) FROM batches").fetchone()[0]!=len(data["rows"]):
            raise ValueError("Missing scan rows")
        print("Completed",dict(total), flush=True)


if __name__=="__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out",type=Path,default=jobs.DEFAULT_OUT)
    parser.add_argument("--workers",type=int,default=6)
    parser.add_argument("--refresh",action="store_true")
    args = parser.parse_args()
    out = args.out.resolve()
    with closing(sqlite3.connect(out/"scan.lock",timeout=0)) as lock:
        lock.execute("BEGIN EXCLUSIVE")
        scan(out,plan(out),args.workers,args.refresh)
