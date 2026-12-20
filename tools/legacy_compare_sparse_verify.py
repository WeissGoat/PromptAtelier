"""Confirm every changed assignment from the source metadata and both frozen historical controls."""
from __future__ import annotations

import argparse
from collections import Counter
from concurrent.futures import ProcessPoolExecutor,as_completed
from pathlib import Path

from tools import legacy_compare_sparse_secondary as secondary

match,sp,rec,trial,jobs=secondary.match,secondary.sp,secondary.rec,secondary.trial,secondary.jobs
VERSION=1
OLD="稳定实验样本充足"


def apply_policy(result,experiments):
    if result["state"]==match.MOVE:
        e=experiments[result["target"]]
        if e["stage"]=="stable" and e["seeds"]>=match.MINIMUM:
            return dict(result,state=match.DISCARD,reason=OLD)
    return result


def direct_record(rid,k,sources,controls):
    if rid in controls:
        record=controls[rid]
        if record["k"]!=k:
            raise ValueError("Control assigned to wrong owner")
        return record
    obj=sources[rid[0]]
    r=obj["rows"][int(rid[1:])]
    g=obj["groups"][r["g"]]
    if (r["c"]!=0 or obj["experiments"][r["e"]]["id"]!=k or
            any(r.get(x) for x in ("rule","note","order","corrections","assisted","artistProof"))):
        raise ValueError("Not an original direct control")
    drop={slot for slot,_ in r.get("duplicates",[])}
    pos=[i for i,slot in enumerate(g["slots"]) if slot not in drop]
    return dict(k=k,s=r["s"],pos=pos,g=rid[0]+str(r["g"]),urls=r["u"] if isinstance(r["u"],list) else [r["u"]])


def controls_valid(item,ctrls,hit):
    if len(ctrls)!=2 or len({item["s"],*(c["s"] for c in ctrls)})!=3:
        return False
    if hit["evidence"] and ctrls[0]["g"]!=item["g"]:
        return False
    if hit.get("between"):
        if ctrls[1]["g"]!=item["g"]:
            return False
        if not secondary.when(ctrls[0]["urls"][0])<secondary.when(item["urls"][0])<secondary.when(ctrls[1]["urls"][0]):
            return False
    return True


def verify_hit(rid,item,actual,hit,controls,main,state,assets,*,context=False):
    if context:
        from tools import legacy_compare_sparse_rules as rules
    if not main["ready"] or (state==match.DISCARD and main["seeds"]<match.MINIMUM):
        raise ValueError("Insufficient main experiment")
    if not controls_valid(item,[r for _,r in controls],hit):
        raise ValueError(f"Missing direct corroboration at {rid}")
    order=hit["order"]
    if sorted(order)!=list(range(len(actual))):
        raise ValueError("Incomplete column mapping")
    plan=trial.small.plans(main,assets)
    source=main["source"]
    row=[actual[i] for i in order]
    base=row[source][0]
    proposed=[rec.v2.apply_tag_diff(base["prompt"],v.get("promptDiff")) for v in plan]
    negatives=[rec.v2.apply_tag_diff(base["negative"],v.get("negativeDiff")) for v in plan]
    restored=None
    if context and hit.get("restored"):
        restored=rules.restore_source(base["prompt"],proposed,[r[0]["prompt"] for r in row])
        if (not restored or state!=match.DISCARD or not hit.get("between")
                or restored[1]!=hit["evidence"].get(str(source))):
            raise ValueError(f"Unproven source reconstruction {rid}")
        raw=dict(row[source][1],prompt=restored[0])
        base=dict(base,prompt=restored[0],raw_parameters=raw)
        row[source]=(base,raw,row[source][2])
        proposed=[rec.v2.apply_tag_diff(base["prompt"],v.get("promptDiff")) for v in plan]
    cells={}
    for j,v in enumerate(plan):
        target=row[j][0]["prompt"]
        if match.tokens(negatives[j])!=match.tokens(row[j][0]["negative"]):
            raise ValueError(f"Negative mismatch {rid}")
        if match.tokens(proposed[j])==match.tokens(target):
            continue
        if state!=match.DISCARD or j==source:
            raise ValueError(f"Would require an override to retain {rid}")
        evidence=hit["evidence"].get(str(j))
        if context:
            proof=rules.explain(item,order,source,j,proposed[j],target,base["prompt"],main["model"]==rec.LEGACY,hit["between"])
        elif hit.get("between"):
            proof=secondary.extra(base["prompt"],proposed[j],target)
        else:
            proof=match.correction(item,order,source,j,proposed[j],target,base["prompt"],main["model"]==rec.LEGACY)
        if not proof or jobs.canonical(proof)!=jobs.canonical(evidence):
            raise ValueError(f"Unverified residual {rid} column {j}")
        cells[v["id"]]=dict(cellOverride=dict(prompt=target))
    if len(cells)+int(bool(restored))!=len(hit["evidence"]) or rec.validate(sp.store,row,plan,source,cells):
        raise ValueError(f"Failed full replay {rid}")
    wanted=match.edits(proposed,negatives)
    def vector(i,x):
        raw=sp.metadata(i,x)
        if i==rid and hit.get("artistProof"):
            from tools import legacy_compare_archive_styles as styles
            fixed=styles.infer(raw,main["artist"])
            if not fixed or x["slots"][fixed[0]]!=hit["artistProof"]["slot"]:
                raise ValueError(f"Invalid local style inference at {rid}")
            raw=fixed[1]
        return sp.vectors([jobs.sample_from_metadata(Path("."),m).params for m in raw])
    params=vector(rid,item)
    predicted=match.signature(dict(params=[params[i] for i in order],p=proposed,n=negatives))
    repeated=hit.get("repeat")
    counts=[]
    if repeated:
        if (not context or hit["evidence"] or
                len({x["g"] for _,x in controls}|{item["g"]})==2 and all(x["g"]!=item["g"] for _,x in controls)):
            raise ValueError(f"Invalid duplicate controls {rid}")
        counts.append([match.words(text).count(repeated) for text in proposed])
    for i,x in controls:
        control=sp.load(i,x)
        if rec.validate(sp.store,control,plan,source):
            raise ValueError(f"Control failed direct replay {i}")
        p=[m[0]["prompt"] for m in control]
        n=[m[0]["negative"] for m in control]
        op=match.signature(dict(params=vector(i,x),p=p,n=n))
        if repeated:
            if (not rules.duplicate_projection(predicted,op) or rules.repeated(proposed,p,source)!=repeated
                    or wanted[len(plan)-1:]!=match.edits(p,n)[len(plan)-1:]):
                raise ValueError(f"Duplicate change differs at {rid} vs {i}")
            counts.append([match.words(text).count(repeated) for text in p])
        elif (predicted!=op or
                (wanted!=match.edits(p,n) and match.movement(proposed,negatives)!=match.movement(p,n))):
            raise ValueError(f"Historical operation mismatch {rid} vs {i}")
    if context:
        common=set().union(*(rules.residuals(j,proposed[j],actual[order[j]][0]["prompt"])
                             for j in range(len(plan))))
        return counts,common


def verify_chunk(job):
    path,rows,assets=job
    for rid,item,state,candidates in rows:
        row=sp.load(rid,item)
        for hit,proof,main in candidates:
            verify_hit(rid,item,row,hit,proof,main,state,assets)
    sp.write(path,jobs.canonical([r[0] for r in rows]))


def run(out,workers):
    data,decisions=secondary.run(out,workers)
    directory=out/"sparse"
    sources={"r":sp.read(directory/"base"/"archive.json"),"q":sp.read(directory/"base"/"quality.json")}
    plans=data["experiments"]
    pending=[]
    for rid,r in sorted(decisions.items()):
        if r["state"]==match.HOLD:
            continue
        r=decisions[rid]=apply_policy(r,plans)
        candidates=[]
        for hit in r.get("alternatives",[r]):
            k=hit["target"]
            proof=[(n,direct_record(n,k,sources,data["controls"])) for n in hit["proof"]]
            candidates.append((hit,proof,plans[k]))
        pending.append((rid,data["small"][rid],r["state"],candidates))
    target=directory/"verify"
    target.mkdir(exist_ok=True)
    tasks=[]
    for start in range(0,len(pending),32):
        rows=pending[start:start+32]
        path=target/(jobs.digest([VERSION,match.VERSION,secondary.VERSION,rec.VERSION,data["token"],rows])+".json")
        if not path.exists() or sp.read(path)!=[r[0] for r in rows]:
            tasks.append((path,rows,out/"recipe_assets"))
    print("Verify",len(pending),"changed rows",len(tasks),"pending chunks",flush=True)
    if tasks:
        with ProcessPoolExecutor(max_workers=workers,initializer=sp.start,initargs=(out,)) as pool:
            for i,task in enumerate(as_completed([pool.submit(verify_chunk,j) for j in tasks]),1):
                task.result()
                if i%20==0:
                    print("Verified",i,"/",len(tasks),flush=True)
    sp.write(directory/"verified.json",jobs.canonical(dict(token=data["token"],rows=decisions)))
    print(Counter(r["state"] for r in decisions.values()),flush=True)
    return data,decisions


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--out",type=Path,default=jobs.DEFAULT_OUT)
    p.add_argument("--workers",type=int,default=5)
    args=p.parse_args()
    run(args.out.resolve(),args.workers)
