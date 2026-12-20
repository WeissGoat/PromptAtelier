"""Resume per-batch comparison against the two prior offline recipe inventories."""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor
from contextlib import closing
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import time
import zlib

from tools import legacy_compare_remaining_scan as source
from tools import legacy_compare_quality_match as match

q,trial,rec,jobs = match.q, match.trial, match.rec, match.jobs
scan, audit = source.scan, source.audit
VERSION = 1


def catalog(out):
    """Preserve prior recipe ids. A quality match already in the curated list has one owner."""
    path=out/source.BUCKET/"catalog.json"
    dep=["recipes_curated.json","gallery_curated.html","recipe_checks.json","quality.json",
         "quality_recipes.json","quality/features.sqlite3","quality/matches.sqlite3"]
    token=jobs.digest([VERSION,str(out),[(p,scan.stamp(out/p)) for p in dep]])
    if path.exists():
        previous=scan.read(path)
        if previous["token"]==token:
            return previous["items"]
    items=trial.catalog(out)
    for item in items.values():
        item["stage"]="stable"
    quality=scan.read(out/"quality.json")
    candidates={e["id"]:e for e in scan.read(out/"quality_recipes.json")["groups"]}
    records=quality["rows"]
    with closing(sqlite3.connect((out/"quality"/"features.sqlite3").as_uri()+"?mode=ro",uri=True)) as db:
        db.execute("ATTACH DATABASE ? AS m",((out/"quality"/"matches.sqlite3").as_uri()+"?mode=ro",))
        for e in quality["experiments"]:
            key=e["id"]
            if key in items or key not in candidates:
                continue
            c=candidates[key]
            accepted=[i for i in c["rows"] if not any(k in records[i] for k in ("assisted","note","rule"))]
            signatures=set()
            for n in accepted or c["rows"][:1]:
                a,b=db.execute("SELECT f.result,m.result FROM features f JOIN m.matches m ON f.id=m.id WHERE f.id=?",(n,)).fetchone()
                signatures.add((json.loads(a)["block"],json.loads(b)["shape"]))
            slots=[int(v["id"]) for v in c["plan"]]
            if any(v.get("paramOverrides") or v.get("vibeOverride") for v in c["plan"]):
                raise ValueError("Unexpected parameter change in the quality inventory")
            items[key]=dict(stage="quality",artist=e["artist"],model=e["model"],source=c["source"],
                            count=len(c["rows"]),seeds=len({records[i]["s"] for i in accepted}),
                            slots=slots,params=[{} for _ in slots],plan=c["plan"],title=e["title"],
                            signatures=sorted(signatures))
    audit.write(path,jobs.canonical(dict(token=token,items=items)))
    return items


def open_worker(out,items):
    global db,cache,temp,store,index,quality
    db=sqlite3.connect(scan.database(out,source.BUCKET).as_uri()+"?mode=ro",uri=True)
    cache=out/"recipe_cache"
    temp=TemporaryDirectory(prefix="legacy_check_")
    store=rec.v2.CompareV2Store(root=temp.name)
    index=trial.index_plans({k:c for k,c in items.items() if c["stage"]=="stable"})
    quality=defaultdict(dict)
    for key,item in items.items():
        for pair in item.get("signatures",[]):
            for signature in pair:
                quality[signature][key]=item


def raw(n):
    payload,=db.execute("SELECT body FROM batches WHERE id=?",(n,)).fetchone()
    return json.loads(zlib.decompress(payload))


def batch(n,positions):
    meta=raw(n)
    return [rec.image(meta[i],cache) for i in positions]


def replay(row,f,params):
    hits=[]
    changed={field for field in ("prompt","negative") if any(
        rec.TOKEN(col[0][field])!=rec.TOKEN(row[0][0][field]) for col in row[1:])}
    options=index.get(trial.lookup(f["artist"],f["model"],params),())
    for key,item in options:
        if any(not any(v.get(field+"Diff") for v in item["plan"]) for field in changed):
            continue
        order=trial.small.replay(store,[row],params,item["params"],item["source"],item["plan"])
        if order:
            hits.append([key,order])
    if not hits:
        # These earlier groups were fitted on ordered prompt changes only.
        # Require the same edits to avoid vacuous matches of reverse deletions.
        for key,item in (quality.get(f["block"],{})|quality.get(f["shape"],{})).items():
            if item["slots"]!=f["logical"] or any(params):
                continue
            order=list(range(len(row)))
            if trial.small.matches(store,[row],item["source"],item["plan"],order):
                hits.append([key,order])
    return hits


def feature(n,entry,slots):
    _,_,folder,seed,files=entry
    folder=Path(folder)
    meta=raw(n)
    row=jobs.Row(folder,seed,tuple(folder/name for name in files))
    r=jobs.inspect_row(None,row,slots,full=True,metadata=meta)
    f=dict(duplicates=r.get("duplicates",[]),strict=r.get("strict"),content=r.get("content"),
           types=r.get("types",[]))
    if reason:=q.full.exclusion(r):
        return dict(f,error=reason)
    kept=jobs.kept_slots(r)
    positions=[slots.index(s) for s in kept]
    values=[rec.image(meta[i],cache) for i in positions]
    params=trial.small.params(dict(artist=r["artists"][0],model=r["model"],slots=kept,edits={"0":r["edits"]}))
    profile=jobs.digest(q.key_parts(r))
    f.update(kept=kept,logical=jobs.logical_slots(r),positions=positions,profile=profile,
             artist=r["artists"][0],model=r["model"],block=q.fingerprint(r),
             shape=jobs.digest([profile,match.edits(values)]))
    f["hits"]=replay(values,f,params)
    return f


def analyze_chunk(inputs):
    output=[]
    for n,token,entry,slots,err in inputs:
        if err:
            result=dict(error="读取或校验失败",detail=err)
        else:
            try:
                result=feature(n,entry,slots)
            except (ValueError,KeyError,TypeError,IndexError) as exc:
                result=dict(error="参数无法解析",detail=f"{type(exc).__name__} {exc}"[:250])
        output.append((n,token,jobs.canonical(result)))
    return output


def signature(data,items):
    return jobs.digest([VERSION,rec.VERSION,data["token"],items])


def analyze(out,data,items,workers,follow=False):
    start=time.monotonic()
    version=signature(data,items)
    with closing(source.metadata(out,data)) as db, closing(jobs.connect(out/source.BUCKET/"features.sqlite3")) as dest:
        dest.execute("PRAGMA journal_mode=WAL")
        dest.execute("CREATE TABLE IF NOT EXISTS features(id INTEGER PRIMARY KEY, token TEXT, result TEXT)")
        cached=dict(dest.execute("SELECT id,token FROM features"))
        seen=set()
        counts=Counter()
        with ProcessPoolExecutor(max_workers=workers,initializer=open_worker,initargs=(out,items)) as pool:
            while True:
                todo=[]
                for n,stamp,err in db.execute("SELECT id,stamp,error FROM batches"):
                    if n in seen:
                        continue
                    seen.add(n)
                    token=jobs.digest([version,n,stamp,err])
                    if cached.get(n)!=token:
                        entry=data["rows"][n]
                        todo.append((n,token,entry,data["groups"][entry[0]]["slots"],err))
                for base in range(0,len(todo),2048):
                    part=todo[base:base+2048]
                    for batch0 in pool.map(analyze_chunk,[part[i:i+32] for i in range(0,len(part),32)]):
                        with dest:
                            dest.executemany("INSERT OR REPLACE INTO features VALUES (?,?,?)",batch0)
                        for n,t,v in batch0:
                            cached[n]=t
                            f=json.loads(v)
                            counts[f.get("error") or ("known" if f["hits"] else "new")]+=1
                    print("Compared",len(cached),dict(counts),round(time.monotonic()-start,1),flush=True)
                if not follow or len(seen)==len(data["rows"]):
                    break
                time.sleep(12)


def collect(out,data,items,*,partial=False):
    version=signature(data,items)
    with closing(source.metadata(out,data)) as db:
        db.execute("ATTACH DATABASE ? AS f",((out/source.BUCKET/"features.sqlite3").as_uri()+"?mode=ro",))
        result={}
        for n,stamp,err,token,value in db.execute(
                "SELECT b.id,stamp,error,token,result FROM batches b JOIN f.features f ON b.id=f.id ORDER BY b.id"):
            if token==jobs.digest([version,n,stamp,err]):
                result[n]=dict(json.loads(value),stamp=token)
    if not partial and set(result)!=set(range(len(data["rows"]))):
        raise ValueError("Incomplete archive scan or comparison")
    return result


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out",type=Path,default=jobs.DEFAULT_OUT)
    parser.add_argument("--workers",type=int,default=4)
    parser.add_argument("--follow",action="store_true")
    args=parser.parse_args()
    directory=args.out.resolve()
    analyze(directory,source.load(directory),catalog(directory),args.workers,args.follow)
