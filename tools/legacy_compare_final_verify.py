"""Replay the portable ledger against cached historical requests in a disposable store."""
from __future__ import annotations

import argparse
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor,as_completed
from pathlib import Path
from tools import legacy_compare_final_pending as audit

jobs,sp,rec,trial,rc,match=audit.jobs,audit.sp,audit.rec,audit.trial,audit.rc,audit.match
read,save=audit.read,audit.save
VERSION=1


def base(out):
    a=read(out/"archive.json")
    q=read(out/"quality.json")
    y=read(out/"quality_recipes_reviewed.json")
    s=read(out/"recipes_curated.json")
    m=read(out/"archive_recipes.json")
    if (m["scope"]!=a["scope"] or y["archiveScope"]!=m["scope"] or
            jobs.digest(y["groups"])!=m["scope"]["sparse"]["quality"] or
            a["scope"]["quality"]!=q["scope"] or jobs.digest([a["rows"],m["groups"],a["qualityUpdates"]])!=m["scope"]["decisions"]):
        raise ValueError("Incompatible source ledgers")
    groups={e["id"]:dict(e,rows=[]) for e in a["experiments"]}
    items={}
    def add(k,i,x):
        if i in items:
            raise ValueError(f"Duplicate batch {i}")
        items[i]=x
        groups[k]["rows"].append(i)
        if len(x["pos"])!=len(groups[k]["plan"]):
            raise ValueError(f"Wrong column count at {i}")
    for prefix,doc,ledger in (("r",a,m),("q",q,y)):
        for g in ledger["groups"]:
            k=g["id"]
            for n in g["rows"]:
                r=doc["rows"][n]
                i=prefix+str(n)
                x=audit.item(prefix,n,r,doc)
                x.pop("reason")
                x.pop("urls")
                order=g["orders"].get(str(n))
                corr=g["corrections"].get(str(n),[])
                if order:
                    x["order"]=order
                if corr:
                    x["corrections"]=[int(c["slot"] if isinstance(c,dict) else c[0]) for c in corr]
                proof=g.get("artistProofs",{}).get(str(n))
                if proof:
                    x["inferred"]=proof
                x["direct"]=bool(not r["c"] and audit.archive.direct(r) and not proof and not corr and
                                 not r.get("sparse") and not (prefix=="q" and str(n) in y["reassigned"]))
                add(k,i,x)
    gallery=trial.review.read_data(out/"gallery_curated.html")
    if s["gallery"]!=jobs.digest(gallery):
        raise ValueError("Different stable sample inventory")
    for e,g in zip(gallery,s["groups"],strict=True):
        k=g["id"]
        if e["id"]!=k:
            raise ValueError("Stable inventory order changed")
        clean=set(trial.cleanup.clean_indices(e,g))
        corr=defaultdict(list)
        for c in g["historyOverrides"]:
            corr[c["batch"]].append(int(c["slot"]))
        for n,r in enumerate(e["samples"]):
            x=dict(s=r["seed"],urls=trial.review.images(e,n),slots=e["slots"],
                   pos=list(range(len(e["slots"]))),direct=n in clean)
            if n in corr:
                x["corrections"]=corr[n]
            add(k,"s"+k+"."+str(n),x)
    if len(items)!=a["summary"]["kept"] or any(len(g["rows"])!=g["count"] for g in groups.values()):
        raise ValueError("Active membership mismatch")
    return a["scope"],groups,items


def ordered(x):
    return x.get("order") or list(range(len(x["pos"])))


def replay(i,x,plan,source,order):
    if sorted(order)!=list(range(len(plan))) or len(plan)!=len(x["pos"]):
        raise ValueError(f"Invalid permutation {i}")
    loaded=sp.load(i,x)
    row=[loaded[j] for j in order]
    corr=x.get("corrections",[])
    cells={v["id"]:dict(cellOverride=dict(prompt=row[j][0]["prompt"])) for j,v in enumerate(plan)
           if int(v["id"]) in corr}
    if len(cells)!=len(corr) or plan[source]["id"] in cells:
        raise ValueError(f"Invalid history override {i}")
    return rec.validate(sp.store,row,plan,source,cells)


def chunk(job):
    path,plans,seq=job
    failures={}
    for i,x,k in seq:
        plan,src=plans[k]
        if err:=replay(i,x,plan,src,ordered(x)):
            failures[i]=err
    save(path,dict(count=len(seq),failures=failures))


def run(out,scope,groups,items,workers):
    assets=audit.archive.check_assets(out,groups.values())
    plans={k:(trial.small.plans(g,out/"recipe_assets"),g["source"]) for k,g in groups.items()}
    directory=out/"final"/"replay"
    directory.mkdir(parents=True,exist_ok=True)
    # Hash the rows by source identifier, so newly added rows don't shift previous checkpoints.
    blocks=defaultdict(list)
    for k,g in groups.items():
        for i in g["rows"]:
            if i.startswith("sx"):
                tag=("sx",int(i[2:])//128)
            elif i.startswith("s"):
                tag=(i[:5],int(i.split(".")[1])//128)
            else:
                tag=(i[0],int(i[1:])//128)
            blocks[tag].append((i,items[i],k))
    files=[]
    tasks=[]
    for batch in blocks.values():
        batch.sort(key=lambda z:z[0])
        variants={k:plans[k] for k in {t[2] for t in batch}}
        token=jobs.digest([VERSION,rec.VERSION,scope,variants,batch])
        path=directory/(token+".json")
        files.append(path)
        if not path.exists():
            tasks.append((path,variants,batch))
    print("Replay",len(items),"batches",len(assets),"Vibe assets",len(tasks),"/",len(files),"chunks remaining",flush=True)
    if tasks:
        with ProcessPoolExecutor(max_workers=workers,initializer=sp.start,initargs=(out,)) as pool:
            for j,f in enumerate(as_completed([pool.submit(chunk,t) for t in tasks]),1):
                f.result()
                if j%150==0 or j==len(tasks):
                    print("Replayed",j,"/",len(tasks),flush=True)
    total=0
    failures={}
    for path in files:
        obj=read(path)
        total+=obj["count"]
        failures.update(obj["failures"])
    if total!=len(items):
        raise ValueError("Missing replay results")
    print("Failures",len(failures),list(failures.items())[:2],flush=True)
    return dict(total=total,assets=assets,failures=failures,token=jobs.digest(sorted(p.name for p in files)))


if __name__=="__main__":
    cli=argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--out",type=Path,default=jobs.DEFAULT_OUT)
    cli.add_argument("--workers",type=int,default=5)
    args=cli.parse_args()
    out=args.out.resolve()
    save(out/"final"/"original.json",run(out,*base(out),args.workers))
