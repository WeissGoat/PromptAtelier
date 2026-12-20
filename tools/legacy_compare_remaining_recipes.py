"""Fit reusable plans across archive tasks and replay every candidate against Studio."""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor, as_completed
from contextlib import closing
from hashlib import sha256
import json
from pathlib import Path
import os
import time
import zlib

from tools import legacy_compare_remaining as rem

rec,trial,jobs,source = rem.rec,rem.trial,rem.jobs,rem.source
VERSION = 1
FAILED = "配方未通过"
AMBIGUOUS = "多个实验匹配"
OLD = "旧实验样本充足"
KEEP = "保留"
CORRECTED = "历史修正"
ERROR = "待核"
SHARED = "多个旧实验均已覆盖"


def direct_edits(out):
    """Get actually observed edits from uncorrected rows, independently of recipe direction."""
    path=out/source.BUCKET/"direct_edits.json"
    stamp=jobs.digest([2,VERSION,[rem.scan.stamp(out/f) for f in ("gallery_curated.html","recipes_curated.json")]])
    if path.exists():
        old=rem.scan.read(path)
        if old["stamp"]==stamp:
            return old["blocks"]
    gallery=trial.review.read_data(out/"gallery_curated.html")
    groups=rem.scan.read(out/"recipes_curated.json")["groups"]
    result={}
    for e,g in zip(gallery,groups,strict=True):
        if e["id"]!=g["id"]:
            raise ValueError("Mismatched curated gallery")
        changes={str(e["samples"][i]["diff"]) for i in trial.cleanup.clean_indices(e,g)}
        by_edit={x:rem.q.fingerprint(dict(artists=[e["artist"]],model=e["model"],
                           slots=e["slots"],edits=edits)) for x,edits in e["edits"].items()}
        result[e["id"]]=dict(direct=sorted({by_edit[x] for x in changes}),all=sorted(set(by_edit.values())))
    rem.audit.write(path,jobs.canonical(dict(stamp=stamp,blocks=result)))
    return result


def active(item,order,texts):
    """A regex that changed nothing in one channel is not evidence for a two-channel test."""
    src=order[item["source"]]
    return all(not v.get(field+"Diff") or texts[j][i]!=texts[src][i]
               for j,v in zip(order,item["plan"],strict=True)
               for i,field in enumerate(("prompt","negative")))


def in_order(entry,meta,f,order,slots):
    if order==list(range(len(order))):
        return f["block"]
    _,_,folder,seed,files=entry
    positions=[f["positions"][i] for i in order]
    row=jobs.Row(Path(folder),seed,tuple(Path(folder)/files[i] for i in positions))
    result=jobs.inspect_row(None,row,slots,full=True,metadata=[meta[i] for i in positions])
    return rem.q.fingerprint(result)


def observed_hits(hits,observed,blocks,previous):
    """Do not mistake a partially applicable reverse deletion for an earlier experiment."""
    direct=[h for h in hits if blocks[h[0]] in observed[h[0]]["direct"]]
    if direct:
        return direct,direct
    permitted=[h for h in hits if blocks[h[0]] in observed[h[0]]["all"] or h[0]==previous]
    # Only a single hit may be taken from previously folded examples.
    return (permitted if len(permitted)==1 else hits if len(hits)>1 else []),[]


def refine(out,data,features,catalog):
    observed=direct_edits(out)
    prior={(r["path"],r["seed"]):r["target"] for r in rem.scan.read(out/"type_discarded.json")["rows"]}
    counts=Counter()
    with closing(source.metadata(out,data)) as db:
        for n,f in features.items():
            hits=f.get("hits")
            if not hits:
                continue
            body,=db.execute("SELECT body FROM batches WHERE id=?",(n,)).fetchone()
            meta=json.loads(zlib.decompress(body))
            texts=[]
            for pos in f["positions"]:
                p=rec.studio.resolve_actual_prompts(meta[pos]["parameters"])
                def caption(key,flat):
                    return rec.TOKEN(((p.get(key) or {}).get("caption") or {}).get("base_caption",flat))
                texts.append([caption("v4_prompt",p["prompt"]),
                              caption("v4_negative_prompt",p.get("uc",p.get("negative_prompt","")))])
            keep=[h for h in hits if active(catalog[h[0]],h[1],texts)]
            if len(keep)!=len(hits):
                f["inactive"]=[k for k,order in hits if [k,order] not in keep]
                counts["inactive"]+=1
            if keep and all(k in observed for k,_ in keep):
                entry=data["rows"][n]
                blocks={k:in_order(entry,meta,f,o,catalog[k]["slots"]) for k,o in keep}
                previous=prior.get((entry[2],entry[3]))
                selected,exact=observed_hits(keep,observed,blocks,previous)
                if len(exact)>1:
                    f["observed"]=[k for k,_ in exact]
                if len(selected)<len(keep):
                    counts["edits"]+=1
                if not selected:
                    f["different"]=[k for k,_ in keep]
                    counts["different"]+=1
                keep=selected
            f["hits"]=keep
    print("Visible edits",dict(counts),flush=True)


def save_plan(plan,assets):
    """Move no historical files. Publish the verified bytes once per Vibe digest."""
    for variant in plan:
        vibe=variant.get("vibeOverride",{})
        if "paths" not in vibe:
            continue
        names=[]
        for path in map(Path,vibe["paths"]):
            content=path.read_bytes()
            if not content or sha256(content).hexdigest()!=path.stem:
                raise ValueError("Vibe material digest mismatch")
            dest=assets/path.name
            if not dest.exists():
                tmp=dest.with_suffix(f".{os.getpid()}.tmp")
                tmp.write_bytes(content)
                tmp.replace(dest)
            elif dest.read_bytes()!=content:
                raise ValueError("Vibe cache conflict")
            names.append(dest.name)
        vibe["paths"]=names
    return plan


def propose(test,slots,artist):
    """Choose a direction on a deterministic grid, never write per-image prompt recipes."""
    choices=[]
    for src in range(len(slots)):
        try:
            plan,missed=rec.propose(test,slots,src,Path(rem.temp.name))
            for j,v in enumerate(plan):
                if src==j or not v.get("promptDiff"):
                    continue
                pairs=[(r[src][0]["prompt"],r[j][0]["prompt"]) for r in test]
                better=rec.style_rule(pairs,v.get("promptDiff"),trial.edges(artist))
                if better:
                    v["promptDiff"]=better[0]
            errors=[rec.validate(rem.store,row,plan,src) for row in test]
        except (ValueError,KeyError,TypeError,IndexError):
            continue
        score=sum(map(bool,errors)),sum(map(len,errors)),missed,src
        choices.append((score,src,plan))
        if not score[0]:
            break
    return min(choices)[1:] if choices else (None,None)


def validate(row,entry,positions,slots,plan,src):
    errors=rec.validate(rem.store,row,plan,src)
    if not errors:
        return [],None
    folder,files=entry[2],entry[4]
    urls=[(Path(folder)/files[i]).as_uri() for i in positions]
    evidence=rec.history_cells(dict(slots=slots,samples=[dict(images=urls)]),0,row,plan,src,errors)
    if len(evidence)==len(errors):
        cells={str(e["slot"]):dict(cellOverride=e["cellOverride"]) for e in evidence}
        errors=rec.validate(rem.store,row,plan,src,cells)
        if not errors:
            return [{k:v for k,v in e.items() if k not in ("sourceImage","targetImage","cellOverride","batch","seed")}
                    for e in evidence],None
    return None," / ".join(dict.fromkeys(errors.values()))[:200]


def literal(row):
    signature=[]
    for field in ("prompt","negative"):
        words=[tuple(rec.TOKEN(m[0][field])) for m in row]
        for other in words[1:]:
            signature.append(tuple((a,b) for a,b,_,_ in trial.review.blocks(words[0],other)))
    return jobs.digest(signature)


def fit(job):
    path,assets,artist,profile,slots,inputs=job
    records={n:(positions,entry) for n,positions,entry in inputs}
    def load(n):
        return rem.batch(n,records[n][0])
    parts=[]
    failures={}
    def attempt(ids,split=True):
        indices=sorted(jobs.sample_indices(len(ids),7))
        samples={ids[i]:load(ids[i]) for i in indices}
        src,plan=propose(list(samples.values()),slots,artist)
        passed,overrides=[],{}
        retry=defaultdict(list)
        for n in ids:
            row=samples.get(n) or load(n)
            positions,entry=records[n]
            if plan is None:
                evidence,error=None,"未找到可用的生成方向"
            else:
                try:
                    evidence,error=validate(row,entry,positions,slots,plan,src)
                except (ValueError,KeyError,TypeError,IndexError) as exc:
                    evidence,error=None,str(exc)[:200]
            if error is not None:
                failures[n]=error
                if split and len(ids)>1:
                    retry[literal(row)].append(n)
                continue
            failures.pop(n,None)
            passed.append(n)
            if evidence:
                overrides[n]=evidence
        if passed:
            portable=save_plan(plan,assets)
            key=jobs.digest([profile,src,portable])
            parts.append(dict(id=key,ids=passed,source=src,plan=portable,overrides=overrides))
        if retry and (passed or len(retry)>1):
            for group in retry.values():
                attempt(group,False)
    attempt(list(records))
    rem.audit.write(path,jobs.canonical(dict(parts=parts,failed=failures)))


def fit_all(out,data,features,workers):
    directory=out/source.BUCKET/"recipes"
    directory.mkdir(exist_ok=True)
    assets=out/"recipe_assets"
    assets.mkdir(exist_ok=True)
    blocks=defaultdict(list)
    for n,f in features.items():
        if "error" not in f and not f["hits"]:
            blocks[f["block"]].append(n)
    pending=[]
    paths=[]
    for block,ids in sorted(blocks.items(),key=lambda p:-len(p[1])):
        f=features[ids[0]]
        token=jobs.digest([VERSION,rec.VERSION,block,[(n,features[n]["stamp"]) for n in ids]])
        path=directory/(token+".json")
        paths.append((path,ids))
        if not path.exists():
            inputs=[(n,features[n]["positions"],data["rows"][n]) for n in ids]
            pending.append((path,assets,f["artist"],f["profile"],f["logical"],inputs))
    print("Fit",len(blocks),"blocks",len(pending),"pending",sum(map(len,blocks.values())),"batches",flush=True)
    if pending:
        start=time.monotonic()
        with ProcessPoolExecutor(max_workers=workers,initializer=rem.open_worker,initargs=(out,{})) as pool:
            work={pool.submit(fit,job):len(job[-1]) for job in pending}
            count=0
            for i,future in enumerate(as_completed(work),1):
                future.result()
                count+=work[future]
                if i%250==0 or i==len(work):
                    print("Fitted",i,"/",len(work),count,"batches",round(time.monotonic()-start,1),flush=True)
    return paths


def sample_audit(out,data,features):
    """Confirm that the earlier sample still points to the same source file and edit."""
    audit=rem.scan.read(out/"audit_samples.json")["groups"]
    sample={}
    for g,group in enumerate(data["groups"]):
        for r in audit[group["audit"]]["rows"]:
            sample[g,r["index"]]=r
    verified,errors=0,0
    for n,f in features.items():
        g,i,folder,seed,_=data["rows"][n]
        r=sample.get((g,i))
        if not r:
            continue
        if r["path"]!=folder or r["seed"]!=seed:
            raise ValueError(f"Sample changed {n}")
        if r.get("error") or not f.get("strict"):
            errors+=1
        elif (r["strict"],r["content"])!=(f["strict"],f["content"]):
            raise ValueError(f"Prompt/parameter drift {n}")
        else:
            verified+=1
    return dict(verified=verified,incomplete=errors)


def assign(out,data,features,catalog,paths,*,partial=False):
    previous={(r["path"],r["seed"]):r for r in rem.scan.read(out/"type_discarded.json")["rows"]}
    exps={}
    decisions={}
    streams=defaultdict(list)
    def attach(k,n,src,plan,stage,*,order=None,evidence=None):
        if n in decisions:
            raise ValueError(f"Duplicate assignment {n}")
        e=exps.setdefault(k,dict(id=k,stage=stage,ids=[],source=src,plan=plan,overrides={},orders={}))
        if (src,plan)!=(e["source"],e["plan"]):
            raise ValueError(f"Plan identity mismatch {n}")
        e["ids"].append(n)
        if evidence:
            e["overrides"][n]=evidence
        if order and order!=list(range(len(order))):
            e["orders"][n]=order
        decisions[n]=dict(target=k,state=CORRECTED if evidence else KEEP)
    for n,f in features.items():
        if "error" in f:
            decisions[n]=dict(state=ERROR,reason=f["error"],detail=f.get("detail"))
        else:
            streams[data["rows"][n][0]].append(n)
    for ids in streams.values():
        common=rem.match.trial.shared_match([[dict(id=k,order=o) for k,o in features[n]["hits"]] for n in ids])
        for n in ids:
            _,_,folder,seed,_=data["rows"][n]
            hits=features[n]["hits"]
            prior=previous.get((folder,seed))
            if prior:
                pick=next(((k,o) for k,o in hits if k==prior["target"] and o==prior["order"]),None)
                if not pick:
                    raise ValueError(f"Previous disposal no longer matches {n}")
            elif not hits:
                continue
            elif len(hits)==1:
                pick=hits[0]
            elif not partial and len(common)==1 and len(ids)==data["groups"][data["rows"][n][0]]["size"]:
                pick=common[0][0],list(common[0][1])
            elif features[n].get("observed") and all(catalog[k]["stage"]=="stable" and
                                                      catalog[k]["seeds"]>=trial.cleanup.MINIMUM for k,_ in hits):
                # Multiple exact prior experiments. Exclude this redundant batch without
                # inventing a winner or adding it to any experiment's seed count.
                decisions[n]=dict(state=SHARED,matches=[k for k,_ in hits])
                continue
            else:
                decisions[n]=dict(state=AMBIGUOUS,matches=[k for k,_ in hits])
                continue
            k,order=pick
            c=catalog[k]
            attach(k,n,c["source"],c["plan"],c["stage"],order=order)
            if c["stage"]=="stable" and c["seeds"]>=trial.cleanup.MINIMUM:
                decisions[n].update(state=OLD,previous=bool(prior),seeds=c["seeds"])
            if len(hits)>1:
                decisions[n]["note"]="沿用抽样时唯一共同匹配" if prior else "同一原分组唯一共同配方"
    for path,ids in paths:
        part=rem.scan.read(path)
        seen=[]
        for n,err in part["failed"].items():
            decisions[int(n)]=dict(state=FAILED,reason=err)
            seen.append(int(n))
        for group in part["parts"]:
            k=group["id"]
            stage=catalog[k]["stage"] if k in catalog else "new"
            for n in group["ids"]:
                attach(k,n,group["source"],group["plan"],stage,evidence=group["overrides"].get(str(n)))
                seen.append(n)
        if sorted(seen)!=ids:
            raise ValueError("Recipe checkpoint does not cover original inputs")
    if set(decisions)!=set(features):
        raise ValueError("Missing decisions")
    for k,e in exps.items():
        e["ids"].sort()
        direct=[i for i in e["ids"] if i not in e["overrides"] and not decisions[i].get("note")]
        e["seeds"]=len({data["rows"][n][3] for n in direct})
        e["allSeeds"]=len({data["rows"][n][3] for n in e["ids"]})
    return exps,decisions


def run(out,workers,partial=False):
    data=source.load(out)
    catalog=rem.catalog(out)
    features=rem.collect(out,data,catalog,partial=partial)
    samples=sample_audit(out,data,features)
    print("Sample alignment",samples,"rows",len(features),flush=True)
    refine(out,data,features,catalog)
    paths=fit_all(out,data,features,workers)
    exps,decisions=assign(out,data,features,catalog,paths,partial=partial)
    print(Counter(r["state"] for r in decisions.values()),
          Counter((e["stage"],e["seeds"]>=trial.cleanup.MINIMUM) for e in exps.values()),flush=True)
    return data,features,catalog,exps,decisions,samples


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out",type=Path,default=jobs.DEFAULT_OUT)
    parser.add_argument("--workers",type=int,default=4)
    parser.add_argument("--partial",action="store_true")
    args=parser.parse_args()
    run(args.out.resolve(),args.workers,args.partial)
