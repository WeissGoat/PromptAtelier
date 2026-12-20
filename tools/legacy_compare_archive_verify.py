"""Independently resolve portable plans against the cached source requests, with checkpoints."""
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor,as_completed
from pathlib import Path
import time

from tools import legacy_compare_remaining_review as review

fit,rem,rec,trial,jobs=review.fit,review.rem,review.rec,review.trial,review.jobs
VERSION=1


def verify_chunk(job):
    path,plans,inputs=job
    for n,k,positions,order,slots in inputs:
        row=rem.batch(n,positions)
        if order:
            row=[row[i] for i in order]
        source,plan=plans[k]
        cells={v["id"]:dict(cellOverride=dict(prompt=row[j][0]["prompt"])) for j,v in enumerate(plan)
               if int(v["id"]) in slots}
        if len(cells)!=len(slots) or plan[source]["id"] in cells:
            raise ValueError(f"Invalid historical correction {n}")
        failures=rec.validate(rem.store,row,plan,source,cells)
        if failures:
            raise ValueError(f"Portable plan mismatch for {n} in {k}: {failures}")
    rem.audit.write(path,jobs.canonical([i[0] for i in inputs]))
    return len(inputs)


def verify(out,data,features,exps,decisions,workers):
    directory=out/rem.source.BUCKET/"verified"
    directory.mkdir(exist_ok=True)
    groups=defaultdict(list)
    plans={}
    for n,r in sorted(decisions.items()):
        if r["state"] not in review.ACCEPTED and r["state"]!=review.splits.ANOMALY:
            continue
        k=r["target"]
        e=exps[k]
        if k not in plans:
            plans[k]=e["source"],trial.small.plans(e,out/"recipe_assets")
        slots=[]
        if r["state"]==fit.CORRECTED:
            slots=[cell["slot"] for cell in e["overrides"][n]]
        elif r["state"]==review.splits.ANOMALY:
            slots=[int(e["plan"][int(j)]["id"]) for j in r["review"]["evidence"]]
        groups[n//128].append((n,k,features[n]["positions"],e["orders"].get(n),slots))
    jobs_left=[]
    total=sum(map(len,groups.values()))
    for inputs in groups.values():
        selected={k:plans[k] for _,k,*_ in inputs}
        ids=[n for n,*_ in inputs]
        key=jobs.digest([VERSION,rec.VERSION,data["token"],inputs,selected,[features[n]["stamp"] for n in ids]])
        path=directory/(key+".json")
        if not path.exists() or rem.scan.read(path)!=ids:
            jobs_left.append((path,selected,inputs))
    print("Portable replay",total,"batches",len(jobs_left),"pending chunks",flush=True)
    if jobs_left:
        start=time.monotonic()
        with ProcessPoolExecutor(max_workers=workers,initializer=rem.open_worker,initargs=(out,{})) as pool:
            tasks=[pool.submit(verify_chunk,j) for j in jobs_left]
            count=0
            for i,future in enumerate(as_completed(tasks),1):
                count+=future.result()
                if i%100==0 or i==len(tasks):
                    print("Replayed",i,"/",len(tasks),count,"batches",round(time.monotonic()-start,1),flush=True)
    return total


if __name__=="__main__":
    import argparse
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out",type=Path,default=jobs.DEFAULT_OUT)
    parser.add_argument("--workers",type=int,default=4)
    parser.add_argument("--partial",action="store_true")
    args=parser.parse_args()
    out=args.out.resolve()
    data,features,catalog,exps,decisions,_=review.run(out,args.workers,args.partial)
    verify(out,data,features,exps,decisions,args.workers)
