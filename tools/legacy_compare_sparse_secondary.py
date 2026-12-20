"""Review extra quality and duplicate tags between two actual controls of the same stream."""
from __future__ import annotations

from bisect import bisect_left,bisect_right
from collections import Counter,defaultdict
from contextlib import closing
from functools import lru_cache
from concurrent.futures import ProcessPoolExecutor,as_completed
from pathlib import Path
import argparse
import time

from tools import legacy_compare_sparse_match as match

sp,rec,trial,jobs=match.sp,match.rec,match.trial,match.jobs
VERSION=1
MASK=set(trial.streams.MASK)|set(trial.QUALITY)|trial.cleanup.QUALITY


def when(url):
    return int(url.rsplit("/",2)[-2].rsplit("_",1)[-1])


def extra(base,prediction,target):
    """No arbitrary added tags or weight edits. Preserve spelling and order elsewhere."""
    x,a,b=map(match.tokens,(base,prediction,target))
    if a==b or a==x or abs(len(a)-len(b))>4 or len(a)==len(b):
        return
    large,small=(a,b) if len(a)>len(b) else (b,a)
    delta=Counter(large)-Counter(small)
    if not delta or delta.total()!=len(large)-len(small):
        return
    if not all(w in x for w in delta):
        return
    if len(delta)==1 and delta.total()==1:
        word=next(iter(delta))
        if small.count(word)==1 and large.count(word)==2 and any(
                w==word and large[:i]+large[i+1:]==small for i,w in enumerate(large)):
            return dict(reason="重复词少一份" if large==a else "重复词多一份",word=word)
    if (large==a and set(delta)<=MASK and all(x.count(w)==a.count(w)==1 for w in delta)
            and tuple(w for w in a if w not in delta)==b):
        length=trial.streams.tokens(",".join(a))
        if length>=225:
            return dict(reason="额外缺失质量或裁剪词",word=", ".join(delta),tokens=length)


def timeline(out,data):
    directory=out/"sparse"/"base"
    a=sp.read(directory/"archive.json")
    q=sp.read(directory/"quality.json")
    selected=set(x["g"] for x in data["small"].values())
    times=defaultdict(list)
    mapping={}
    for stage,source,table,path in (("q",q,"matches","quality/matches.sqlite3"),
                                    ("r",a,"features","remaining/features.sqlite3")):
        with closing(sp.ro(out/path)) as db:
            shapes={n:s for n,s in db.execute(f"select id,json_extract(result,'$.shape') from {table}")}
        for n,r in enumerate(source["rows"]):
            if r["c"] or any(r.get(field) for field in ("rule","corrections","assisted","artistProof","order","note")):
                continue
            k=source["experiments"][r["e"]]["id"]
            group=stage+str(r["g"])
            if group not in selected or not data["experiments"][k]["ready"]:
                continue
            rid=stage+str(n)
            url=r["u"][0] if isinstance(r["u"],list) else r["u"]
            t=when(url)
            sig=(k,group,shapes[n])
            if rid in data["controls"]:
                mapping[rid]=sig
            times[sig].append((t,rid,r["s"]))
    for seq in times.values():
        seq.sort()
    return times,mapping


def bracket(seq,t,seed):
    lo=bisect_left(seq,(t,))
    hi=bisect_right(seq,(t+1,))
    for i in range(lo-1,max(-1,lo-13),-1):
        for j in range(hi,min(hi+12,len(seq))):
            if len({seq[i][2],seq[j][2],seed})==3:
                return [seq[i][1],seq[j][1]]


def initialize(out,data,controls,sequence):
    global engine,times,mapping
    sp.start(out)
    engine=match.Inspector(out,data,controls)
    times,mapping=sequence


def inspect(rid,item,e,f):
    sig=match.signature(f)
    profile=e["artist"],e["model"],len(sig)
    options=engine.local.get((profile,item["g"],tuple(x[:2] for x in sig)),set())
    hits=[]
    t=when(item["urls"][0])
    operation=match.changes(sig)
    @lru_cache(None)
    def predicted(k,i,channel):
        main=engine.plans[k]
        key="promptDiff" if channel=="p" else "negativeDiff"
        return rec.v2.apply_tag_diff(f[channel][main["source"]],main["plan"][i].get(key))
    for k,ref in sorted(options):
        main=engine.plans[k]
        if main["seeds"]<match.MINIMUM or main["model"]!=rec.LEGACY:
            continue
        if len(operation^engine.operations[k,ref])>8:
            continue
        source,plan=main["source"],main["plan"]
        valid=engine.peers[k,ref][item["g"]]
        if not any(bracket(times[mapping[n]],t,item["s"]) for n in valid):
            continue
        p=[predicted(k,j,"p") for j in range(len(plan))]
        n=f["n"]
        if any(match.tokens(predicted(k,j,"n"))!=match.tokens(n[j]) for j in range(len(plan))):
            continue
        evidence={}
        cells={}
        for j,target in enumerate(f["p"]):
            if match.tokens(p[j])==match.tokens(target):
                continue
            info=extra(p[source],p[j],target)
            if not info:
                break
            evidence[j]=info
            cells[plan[j]["id"]]=dict(cellOverride=dict(prompt=target))
        else:
            if not evidence or match.signature(dict(f,p=p))!=ref:
                continue
            desired=match.edits(p,n)
            proof=None
            for ctrl in valid:
                if engine.describe(ctrl,match.edits)!=desired:
                    continue
                proof=bracket(times[mapping[ctrl]],t,item["s"])
                if proof:
                    break
            if not proof or rec.validate(sp.store,sp.load(rid,item),plan,source,cells):
                continue
            hits.append(dict(target=k,seeds=main["seeds"],order=list(range(len(plan))),proof=proof,
                             evidence=evidence,between=True,request=jobs.digest([p,n])))
    if len(hits)==1:
        return match.decision(hits,match.NO_PROOF)


def probe(job):
    path,group=job
    decisions={}
    for rid,x,e,f in group:
        result=inspect(rid,x,e,f)
        if result:
            decisions[rid]=result
    sp.write(path,jobs.canonical(decisions))


def run(out,workers):
    data=sp.inputs(out)
    initial=sp.read(out/"sparse"/"matches.json")
    expected=jobs.digest([match.VERSION,data["token"],rec.VERSION,match.splits.VERSION,match.MINIMUM])
    if expected!=initial["token"]:
        raise ValueError("Rebuild the primary sparse replay")
    candidates=[rid for rid,r in initial["rows"].items() if r["state"]==match.HOLD and r.get("near")
                and r["near"]["local"] and r["near"]["distance"]<=8 and not r.get("matches")]
    directory=out/"sparse"/"secondary"/jobs.digest([expected,VERSION])
    directory.mkdir(exist_ok=True,parents=True)
    files=[]
    pending=[]
    for i in range(0,len(candidates),96):
        part=candidates[i:i+96]
        path=directory/(jobs.digest(part)+".json")
        if not path.exists():
            pending.append((path,part))
        files.append(path)
    print("Bracketing",len(candidates),len(pending),"chunks pending",flush=True)
    if pending:
        start=time.monotonic()
        features=dict(sp.read_features(sp.index(out,data,workers)))
        controls={rid:features[rid] for rid in data["controls"]}
        context=dict(experiments=data["experiments"],controls=data["controls"])
        sequence=timeline(out,data)
        with ProcessPoolExecutor(max_workers=workers,initializer=initialize,initargs=(out,context,controls,sequence)) as pool:
            tasks=[]
            for path,part in pending:
                group=[(rid,data["small"][rid],data["experiments"][data["small"][rid]["k"]],features[rid]) for rid in part]
                tasks.append(pool.submit(probe,(path,group)))
            for i,f in enumerate(as_completed(tasks),1):
                f.result()
                if i%25==0 or i==len(tasks):
                    print(i,"/",len(tasks),round(time.monotonic()-start,1),flush=True)
    results={k:r for path in files for k,r in sp.read(path).items()}
    print("Between",Counter(r["reason"] for r in results.values()),flush=True)
    return data,initial["rows"]|results


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--out",type=Path,default=jobs.DEFAULT_OUT)
    p.add_argument("--workers",type=int,default=4)
    args=p.parse_args()
    run(args.out.resolve(),args.workers)
