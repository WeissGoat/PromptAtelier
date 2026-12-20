"""Offline reconciliation of the two unresolved task queues, against frozen observations."""
from __future__ import annotations

import argparse
from collections import Counter
from concurrent.futures import ProcessPoolExecutor,as_completed
from pathlib import Path

from tools import legacy_compare_sparse_report as report
from tools import legacy_compare_archive_styles as styles

rc,sp,archive=report.recheck,report.sp,report.archive
jobs,rec,match,trial=rc.jobs,rc.rec,rc.match,rc.trial
read,write=sp.read,sp.write
VERSION=1
OUTCOMES={"no_profile":"没有同条件的对照","unexplained":"词差未能完整还原","ambiguous":"主实验归属不唯一",
          "request":"完整请求校验失败","proof":"缺少两批相同改动的对照","verified":"已核实"}


def save(path,obj):
    write(path,jobs.canonical(obj))


def inputs(out):
    data=sp.inputs(out)
    a=read(out/"archive.json")
    q=read(out/"quality.json")
    if a["scope"]["quality"]!=q["scope"] or a["scope"]["sparse"]["input"]!=data["token"]:
        raise ValueError("Rebuild the archive before final review")
    return data,a,q


def item(prefix,n,r,doc):
    g=doc["groups"][r["g"]]
    slots=g["slots"]
    ignored={a for a,_ in r.get("duplicates",[])}
    pos=[j for j,s in enumerate(slots) if s not in ignored]
    urls=r["u"] if isinstance(r["u"],list) else [r["u"]+f"_{s}.png" for s in slots]
    return dict(s=r["s"],g=prefix+str(r["g"]),pos=pos,urls=[urls[j] for j in pos],
                slots=[slots[j] for j in pos],reason=r.get("reason") or doc["states"][r["c"]])


def queue(prefix,doc,upgrades):
    low,high=(3,8) if prefix=="q" else (5,7)
    return {prefix+str(i):item(prefix,i,r,doc) for i,r in enumerate(doc["rows"])
            if low<=r["c"]<=high and not (prefix=="q" and i in upgrades)}


def assess(i,x):
    reason=x["reason"]
    if "为空文件" in reason or reason in ("整批生成条件相同","缺少底图","无有效变化","至少一个变体无可见差异"):
        return dict(reason=reason)
    try:
        raw=sp.metadata(i,x)
        artists={z["png_text"].get("artist_path") or z["png_text"].get("artist") or "" for z in raw}
        missing="" in artists
        if missing:
            rest=artists-{""}
            if len(rest)!=1 or not (inferred:=styles.infer(raw,next(iter(rest)))):
                return dict(reason="未找到可靠的同批画风")
            missing_slot=x["slots"][inferred[0]]
            raw=inferred[1]
        samples=[jobs.sample_from_metadata(Path("."),z) for z in raw]
        profiles={(s.artist,s.params["model"]) for s in samples}
        if len(profiles)!=1 or len(raw)<2:
            return dict(reason="画风、模型或有效列不符")
        artist,model=next(iter(profiles))
        images=[rec.image(z,sp.cache) for z in raw]
        f=rc.signature((images,sp.vectors([s.params for s in samples])))
    except (KeyError,TypeError,ValueError,OSError,IndexError) as exc:
        return dict(reason="元数据不完整",detail=str(exc)[:100])
    if missing:
        return style_check(i,x,artist,model,f,missing_slot)
    decision,verdict=rc.inspector.inspect(i,x,dict(artist=artist,model=model),f,{})
    if not decision:
        return dict(reason=OUTCOMES[verdict])
    return decision


def style_check(i,x,artist,model,f,slot):
    # Only one missing column, two local controls, full direct replay.
    inspector=rc.inspector
    sig=match.signature(f)
    options=inspector.book.local.get(((artist,model,len(sig)),x["g"],tuple(v[:2] for v in sig)),())
    edits=jobs.digest(match.edits(f["p"],f["n"]))
    hits=[]
    for k in sorted(options):
        pair=inspector.book.proof(x,k,sig,edits,local=True)
        if not pair or any(inspector.book.sequence[ref][1]!=x["g"] for ref in pair[0]):
            continue
        e=inspector.main[k]
        p,n=rc.apply_plan(e,f["p"][e["source"]],f["n"][e["source"]])
        if not rc.active(e,p,n) or any(match.tokens(a)!=match.tokens(b) for a,b in zip(p+n,f["p"]+f["n"],strict=True)):
            continue
        if rec.validate(sp.store,sp.load(i,x),e["plan"],e["source"]):
            continue
        hit=dict(target=k,proof=pair[0],between=pair[1],order=list(range(len(sig))),evidence={},seeds=e["seeds"],
                 state=match.MOVE,reason="一列缺画风，同批其余列和同任务两批一致",artistProof=dict(artist=artist,slot=slot,proof=pair[0]))
        hit["redundantProof"]=[ref for ref in pair[0] if ref not in inspector.book.active]
        hits.append(hit)
    if len(hits)==1:
        return rc.verify.apply_policy(hits[0],inspector.main)
    return dict(reason="缺画风且无唯一的本地对照")


def chunk(job):
    path,items=job
    rows={i:assess(i,x) for i,x in items}
    save(path,rows)


def run(out,workers,prefix):
    data,a,q=inputs(out)
    ids=queue(prefix,q if prefix=="q" else a,{r["n"] for r in a["qualityUpdates"]})
    extra=rc.context.inventory(out,data)
    records=rc.context.records(out,data,extra,workers)
    lookup=data["controls"]|extra["controls"]
    if ids.keys()&lookup.keys():
        raise ValueError("Pending case also used as its own control")
    token=jobs.digest([a["scope"],prefix,VERSION,rc.VERSION,rc.rules.VERSION,rec.VERSION,ids,jobs.digest(records)])
    directory=out/"final"/prefix/token
    directory.mkdir(parents=True,exist_ok=True)
    seq=list(ids.items())
    files=[]
    tasks=[]
    for j in range(0,len(seq),64):
        path=directory/f"{j:06}.json"
        files.append(path)
        if not path.exists():
            tasks.append((path,seq[j:j+64]))
    print(prefix,len(seq),"pending cases,",len(tasks),"chunks remaining",flush=True)
    if tasks:
        controls={i:{key:x[key] for key in ("k","s","pos","urls") if key in x and (key!="urls" or i[0]=="s")}
                  for i,x in lookup.items()}
        plans={k:v for k,v in data["experiments"].items() if v["ready"]}
        with ProcessPoolExecutor(max_workers=workers,initializer=rc.initialize,initargs=(out,plans,records,controls)) as pool:
            for j,future in enumerate(as_completed([pool.submit(chunk,t) for t in tasks]),1):
                future.result()
                if j%50==0 or j==len(tasks):
                    print("Reviewed",j,"/",len(tasks),flush=True)
    results={i:r for path in files for i,r in read(path).items()}
    if ids.keys()!=results.keys():
        raise ValueError("Incomplete reconciliation")
    changes={i:r for i,r in results.items() if r.get("state")}
    rc.audit(out,workers,dict(data,small=ids),extra,changes,token)
    stats=Counter(r.get("state","待核") for r in results.values())
    reasons=Counter(r["reason"] for r in results.values())
    print(prefix,stats,reasons.most_common(14),flush=True)
    result=dict(token=token,base=a["scope"],stats=stats,reasons=reasons,rows=results)
    save(out/"final"/(prefix+".json"),result)
    return result


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("phase",choices=["q","r"])
    parser.add_argument("--out",type=Path,default=jobs.DEFAULT_OUT)
    parser.add_argument("--workers",type=int,default=5)
    args=parser.parse_args()
    run(args.out.resolve(),args.workers,args.phase)
