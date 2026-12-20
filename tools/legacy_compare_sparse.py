"""Freeze the complete pre-review archive and index every sparse batch and its independent controls."""
from __future__ import annotations

import argparse
from collections import Counter,defaultdict
from concurrent.futures import ProcessPoolExecutor,as_completed
from contextlib import closing
import json
from pathlib import Path
import shutil
import sqlite3
import time
import zlib
from tempfile import TemporaryDirectory

from tools import legacy_compare_archive as archive
from tools import legacy_compare_quality_splits as splits

rec,trial,jobs=archive.rec,archive.trial,archive.jobs
read,write=archive.scan.read,archive.audit.write
VERSION=1
FILES=("archive.json","archive_ready.json","archive_recipes.json","archive_discarded.json","quality.json",
       "quality_recipes.json","recipes_curated.json")


def freeze(out):
    directory=out/"sparse"/"base"
    directory.mkdir(exist_ok=True,parents=True)
    if not (directory/"stamp.json").exists():
        src=read(out/"archive.json")
        if "sparse" in src:
            raise ValueError("The unreviewed snapshot is required")
        for name in FILES:
            temp=directory/(name+".tmp")
            shutil.copyfile(out/name,temp)
            temp.replace(directory/name)
        write(directory/"stamp.json",jobs.canonical(src["scope"]))
    return directory


def ro(path):
    return sqlite3.connect(path.as_uri()+"?mode=ro",uri=True)


def inputs(out):
    directory=freeze(out)
    stamp=read(directory/"stamp.json")
    target=directory.parent/"inputs.json"
    deps=["remaining/metadata.sqlite3","quality/metadata.sqlite3","task_samples.sqlite3","gallery_curated.html"]
    token=jobs.digest([VERSION,stamp,[(name,archive.scan.stamp(out/name)) for name in deps]])
    if target.exists():
        data=read(target)
        if data["token"]==token:
            return data
    a,q,recipes=(read(directory/(name+".json")) for name in ("archive","quality","archive_recipes"))
    if (a["scope"]!=stamp or recipes["scope"]!=stamp or stamp["quality"]!=q["scope"]
            or jobs.digest([a["rows"],recipes["groups"],a["qualityUpdates"]])!=stamp["decisions"]):
        raise ValueError("Incompatible base snapshots")
    qc={e["id"]:e for e in read(directory/"quality_recipes.json")["groups"]}
    catalog={e["id"]:e for e in a["experiments"]}
    bykey={}
    controls={}
    small={}
    def add(k,rid,item,control=False):
        store=controls if control else small
        if rid in store:
            raise ValueError("Duplicate input reference")
        store[rid]=dict(item,k=k)
    for stage,obj in (("r",a),("q",q)):
        path,table=("remaining/features.sqlite3","features") if stage=="r" else ("quality/matches.sqlite3","matches")
        with closing(ro(out/path)) as db:
            shapes={i:shape for i,shape in db.execute(f"select id,json_extract(result,'$.shape') from {table}")}
        for c in recipes["groups"]:
            k=c["id"]
            e=catalog[k]
            bykey[k]={key:e[key] for key in ("artist","model","ready","seeds","plan","source","count","stage")}
            indices=c["rows"] if stage=="r" else qc.get(k,{}).get("rows",[])
            if len(indices)!=(e["extra"] if stage=="r" else e["quality"]):
                raise ValueError("Batch count mismatch")
            seen=defaultdict(set)
            for n in indices:
                r=obj["rows"][n]
                if obj["experiments"][r["e"]]["id"]!=k or r["c"]>int(stage=="r"):
                    raise ValueError("Source recipe mismatch")
                if e["ready"]:
                    if r["c"] or any(r.get(x) for x in ("rule","note","order","corrections","assisted","artistProof")):
                        continue
                    seeds=seen[r["g"],shapes[n]]
                    if len(seeds)>=4 or r["s"] in seeds:
                        continue
                    seeds.add(r["s"])
                g=obj["groups"][r["g"]]
                dropped={s for s,_ in r.get("duplicates",[])}
                pos=[j for j,s in enumerate(g["slots"]) if s not in dropped]
                if len(pos)!=len(c["plan"]):
                    raise ValueError("Wrong number of variants")
                urls=r["u"] if isinstance(r["u"],list) else [r["u"]+f"_{s}.png" for s in g["slots"]]
                item=dict(s=r["s"],g=stage+str(r["g"]),stream=g["task"]+"_"+g["worker"],
                          pos=pos,urls=[urls[j] for j in pos],inferred=r.get("artistProof"))
                add(k,stage+str(n),item,e["ready"])
    curated=read(directory/"recipes_curated.json")
    gallery=trial.review.read_data(out/"gallery_curated.html")
    if jobs.digest(gallery)!=curated["gallery"]:
        raise ValueError("Mismatched stable gallery")
    for e,c in zip(gallery,curated["groups"],strict=True):
        k=e["id"]
        seen=defaultdict(set)
        for i in trial.cleanup.clean_indices(e,c):
            s=e["samples"][i]
            seeds=seen[s["diff"]]
            if len(seeds)>=4 or s["seed"] in seeds:
                continue
            seeds.add(s["seed"])
            add(k,"s"+k+"."+str(i),dict(s=s["seed"],g="s"+k,stream=trial.review.stream(s),
                 urls=trial.review.images(e,i)),True)
    if len(small)!=sum(v["count"] for v in bykey.values() if not v["ready"]) or set(small)&set(controls):
        raise ValueError("Incomplete small batch inventory")
    result=dict(token=token,experiments=bykey,controls=controls,small=small)
    write(target,jobs.canonical(result))
    # Use the canonical key order on the initial pass as well as on resume.
    return read(target)


def start(out):
    global db,cache,temp,store
    db={k:ro(out/name) for k,name in (("q","quality/metadata.sqlite3"),("r","remaining/metadata.sqlite3"),
                                      ("s","task_samples.sqlite3"))}
    cache=out/"recipe_cache"
    temp=TemporaryDirectory(prefix="sparse_dry_")
    store=rec.v2.CompareV2Store(root=temp.name)


def metadata(rid,item):
    if rid[0]=="s":
        records=[db["s"].execute("select payload from samples where path=? and version=? and error is null",
                    (str(archive.vibes.image_path(u)),jobs.VERSION)).fetchone() for u in item["urls"]]
        raw=[json.loads(zlib.decompress(r[0])) for r in records]
    else:
        body,=db[rid[0]].execute("select body from batches where id=?",(int(rid[1:]),)).fetchone()
        meta=json.loads(zlib.decompress(body))
        raw=[meta[i] for i in item["pos"]]
    if any(int(m["parameters"]["seed"])!=item["s"] for m in raw):
        raise ValueError(f"Seed changed at {rid}")
    return raw


def load(rid,item):
    return [rec.image(m,cache) for m in metadata(rid,item)]


def vectors(params):
    fields={k for p in params for k in p if any(p.get(k,"〈未记录〉")!=q.get(k,"〈未记录〉") for q in params)}
    return [{k:p.get(k,"〈未记录〉") for k in fields} for p in params]


def feature(rid,item,artist,model):
    raw=metadata(rid,item)
    samples=[]
    for m in raw:
        if item.get("inferred") and not any(m["png_text"].get(k) for k in ("artist","artist_path")):
            m=dict(m,png_text=dict(m["png_text"],artist=item["inferred"]["artist"]))
        samples.append(jobs.sample_from_metadata(Path("."),m))
    if any(s.artist!=artist or s.params.get("model")!=model for s in samples):
        raise ValueError(f"Artist or model mismatch at {rid}")
    params=vectors([s.params for s in samples])
    row=[rec.image(m,cache)[0] for m in raw]
    return dict(params=params,p=[m["prompt"] for m in row],n=[m["negative"] for m in row])


def chunk(job):
    path,entries=job
    obj={rid:feature(rid,item,a,m) for rid,item,a,m in entries}
    tmp=path.with_suffix(".tmp")
    tmp.write_bytes(zlib.compress(jobs.canonical(obj).encode(),2))
    tmp.replace(path)


def index(out,data,workers):
    directory=out/"sparse"/"index"/data["token"]
    directory.mkdir(exist_ok=True,parents=True)
    catalog=data["experiments"]
    groups=list(data["small"].items())+list(data["controls"].items())
    todo=[]
    paths=[]
    for start_at in range(0,len(groups),128):
        group=groups[start_at:start_at+128]
        path=directory/(jobs.digest(group)+".z")
        paths.append(path)
        if not path.exists():
            todo.append((path,[(rid,x,catalog[x["k"]]["artist"],catalog[x["k"]]["model"]) for rid,x in group]))
    print("Index",len(data["small"]),"sparse rows",len(data["controls"]),"controls",len(todo),"pending chunks",flush=True)
    if todo:
        t=time.monotonic()
        with ProcessPoolExecutor(max_workers=workers,initializer=start,initargs=(out,)) as pool:
            for j,task in enumerate(as_completed([pool.submit(chunk,x) for x in todo]),1):
                task.result()
                if j%50==0 or j==len(todo):
                    print("Indexed",j,"/",len(todo),round(time.monotonic()-t,1),flush=True)
    return paths


def read_features(paths):
    for path in paths:
        yield from json.loads(zlib.decompress(path.read_bytes())).items()


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--out",type=Path,default=jobs.DEFAULT_OUT)
    p.add_argument("--workers",type=int,default=5)
    args=p.parse_args()
    out=args.out.resolve()
    data=inputs(out)
    index(out,data,args.workers)
