"""Publish the completed length review without changing the original Studio candidates."""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from contextlib import closing
from pathlib import Path
import json
import sqlite3
import zlib

from tools import legacy_compare_quality_decisions as review
from tools import legacy_compare_quality_splits as splits
from tools import legacy_compare_quality_singles as singles
from tools import legacy_compare_recipe_report as recipe_report

q, rec, trial = review.q, review.rec, review.trial
jobs = q.jobs
STATES = [review.KEEP,review.LENGTH,review.OLD,review.SHORT,review.UNRESOLVED,review.SPELLING,
          review.OTHER,review.UNUSABLE,review.REVIEW,splits.ANOMALY]


def source_urls(folder,files,slots):
    urls = [(Path(folder)/f).as_uri() for f in files]
    prefix = urls[0].rsplit("_",1)[0]
    if urls == [f"{prefix}_{s}.png" for s in slots]:
        return prefix
    return urls


def describe(db,data,features,e):
    n = next((n for n in e["ids"] if n not in e["overrides"]),e["ids"][0])
    payload, = db.execute("SELECT body FROM batches WHERE id=?",(n,)).fetchone()
    raw = json.loads(zlib.decompress(payload))
    g = data["groups"][data["rows"][n][0]]
    slots = features[n]["kept"]
    prompts = [raw[g["slots"].index(slot)]["parameters"] for slot in slots]
    cols,short = [],[]
    for slot,p in zip(slots[1:],prompts[1:],strict=True):
        parts = [recipe_report.prompt_label(label,prompts[0].get(key,""),p.get(key,""))
                 for label,key in (("正面","prompt"),("负面","uc"))]
        desc = " · ".join(" ".join(item) for item in parts if item)
        cols.append([slot,desc])
        short.append(f"{slot} 号 "+jobs.short(desc,50))
    return dict(example=n,title=" / ".join(short),columns=cols)


def assemble(out,data,features,prior,exps,decisions,summary):
    if set(decisions)!=set(range(len(data["rows"]))) or len(features)!=len(decisions):
        raise ValueError("Refusing to publish a partial run")
    original = q.scan.read(out/"type_review.json")
    groups = [dict(task=g["task"],worker=g["worker"],slots=g["slots"],size=g["size"],
                   wanted=g["wanted"]) for g in data["groups"]]
    indices = [i for i,g in enumerate(original["groups"]) if g["quality"]]
    for i,g in zip(indices,groups,strict=True):
        g["origin"]=i
    prior_discard = {(r["path"],r["seed"]):r["target"] for r in q.scan.read(out/"type_discarded.json")["rows"]}
    discarded = []
    scope = dict(plan=data["token"],metadata=jobs.digest([f.get("stamp") for f in features.values()]),
                 audit=original["scope"]["audit"],minimum=review.MINIMUM)
    experiments = []
    recipes = []
    order = sorted(exps, key=lambda k:(-exps[k]["seeds"],-len(exps[k]["ids"]),k))
    indexes = {key:i for i,key in enumerate(order)}
    kept = defaultdict(list)
    checked = defaultdict(list)
    singles_checked = defaultdict(list)
    for n,r in sorted(decisions.items()):
        if r["state"]==review.KEEP:
            kept[r["target"]].append(n)
        if "split" in r and not r["split"]["length"]:
            checked[r["split"]["original"]].append(n)
        if "single" in r:
            singles_checked[r["single"]["original"]].append(n)
    if checked:
        scope["splitVersion"]=splits.VERSION
    if singles_checked:
        scope["singleVersion"]=singles.VERSION
    with closing(q.metadata(out,data)) as db:
        comparisons = dict(splits.comparisons(data,features,exps,decisions,checked,db)) if checked else {}
        if singles_checked:
            _,controls=singles.cohort(data["rows"],exps,decisions)
            contrasts=dict(splits.comparisons(data,features,exps,decisions,singles_checked,db,controls=controls))
        for k in order:
            e = exps[k]
            first = features[e["ids"][0]]
            info = {x:e[x] for x in ("id","old","seeds","allSeeds","source","plan","priorSeeds")}
            info.update(describe(db,data,features,e),artist=first["artist"],model=first["model"],
                        tasks=len({groups[data["rows"][n][0]]["task"] for n in e["ids"]}),
                        assisted=len(e["overrides"]),count=len(e["ids"]))
            if e["old"]:
                info["priorTitle"]=prior[k]["title"]
            ids = kept[k]
            info.update(retained=len(ids),retainedSeeds=len({data["rows"][n][3] for n in ids}))
            if k in checked:
                origin = checked[k]
                confirmed = {n:dict(target=decisions[n]["target"]) if decisions[n]["split"].get("check") else {}
                             for n in origin}
                info["split"] = dict(state=splits.classify(origin,confirmed),
                                     reasons=Counter(decisions[n]["split"]["reason"] for n in origin),
                                     moved=sum(decisions[n].get("rule")=="splitDirect" for n in origin),
                                     dropped=sum(decisions[n].get("rule")=="splitCorrection" for n in origin),
                                     targets=Counter(indexes[decisions[n]["target"]] for n in origin if confirmed[n]))
                if k in comparisons:
                    info["split"]["compare"]=comparisons[k]
            if k in singles_checked:
                info["single"]=dict(sample=singles_checked[k][0])
                if k in contrasts:
                    info["single"]["compare"]=contrasts[k]
                if info["example"]!=info["single"]["sample"]:
                    info["single"].update(describe(db,data,features,dict(ids=singles_checked[k],overrides={})))
            experiments.append(info)
            if ids:
                recipes.append(dict(id=k,source=e["source"],plan=e["plan"],prior=e["old"],
                                    rows=ids,orders={n:e["orders"][n] for n in ids if n in e["orders"]},
                                    corrections={n:e["overrides"][n] for n in ids if n in e["overrides"]}))
    rows = []
    counts = Counter()
    for n,(gi,i,folder,seed,files) in enumerate(data["rows"]):
        counts[gi]+=1
        g = groups[gi]
        f,r = features[n],decisions[n]
        state,key = r["state"],r.get("target")
        item = dict(g=gi,i=i,s=seed,u=source_urls(folder,files,g["slots"]),c=STATES.index(state))
        if key:
            item["e"]=indexes[key]
            if n in exps[key]["orders"]:
                item["order"]=exps[key]["orders"][n]
        for k in ("proof","rule","assisted","note"):
            if k in r:
                item[k]=r[k]
        for stage in ("split","single"):
            if stage not in r:
                continue
            details = r[stage]
            item[stage]=dict(details,original=indexes[details["original"]])
            if details.get("target"):
                item[stage]["target"]=indexes[details["target"]]
            if details.get("matches"):
                item[stage]["matches"]=[indexes[k] for k in details["matches"]]
        if f.get("duplicates"):
            item["duplicates"]=f["duplicates"]
        if state not in (review.KEEP,review.OLD,review.LENGTH,review.SHORT,review.SPELLING,review.UNRESOLVED):
            item["reason"]=f.get("error") or r.get("reason")
        if f["status"] not in (q.NORMAL,q.BLOCKED):
            item["checks"] = {j:c.get("tokens",0) for j,c in f.get("checks",{}).items() if c["kind"]!=q.NORMAL}
        if f.get("reason")=="读取失败":
            empty = [slot for slot,file in zip(g["slots"],files) if (Path(folder)/file).is_file() and (Path(folder)/file).stat().st_size==0]
            if empty:
                item["reason"]="、".join(map(str,empty))+" 号原图为空文件"
        if state in (review.OLD,review.LENGTH,splits.ANOMALY):
            old = prior_discard.get((folder,seed))
            if state==review.LENGTH:
                proof = r["proof"]
                if (len(proof)!=2 or len({data["rows"][a][3] for a in proof})!=2
                        or data["rows"][proof[0]][0]!=gi or any(decisions[a]["target"]!=key or
                        a in exps[key]["overrides"] or features[a]["status"]!=q.NORMAL for a in proof)
                        or exps[key]["seeds"]<review.MINIMUM or f["status"]!=q.LENGTH
                        or not item["checks"] or min(item["checks"].values())<225):
                    raise ValueError(f"Insufficient evidence for {n}")
            elif state==splits.ANOMALY:
                evidence = r.get("single") or r.get("split")
                if not evidence["evidence"] or f["status"]!=q.NORMAL or exps[key]["seeds"]<review.MINIMUM:
                    raise ValueError(f"Unproven anomaly for {n}")
            elif not exps[key]["old"] or exps[key]["priorSeeds"]<review.MINIMUM:
                raise ValueError(f"Insufficient prior samples for {n}")
            discarded.append(dict(n=n,task=g["task"],worker=g["worker"],slots=g["slots"],index=i,
                                  path=folder,seed=seed,files=files,state=state,experiment=key,
                                  previous=old is not None,seeds=exps[key]["seeds"],priorSeeds=exps[key]["priorSeeds"],
                                  checks=item.get("checks",{}),rule=r.get("rule"),proof=r.get("proof",[])))
            for stage in ("split","single"):
                if stage in r:
                    discarded[-1][stage]=r[stage]
        if (folder,seed) in prior_discard and (state!=review.OLD or key!=prior_discard[folder,seed]):
            raise ValueError("Previous disposal would be undone")
        rows.append(item)
    if (any(counts[i]!=g["size"] for i,g in enumerate(groups)) or len(discarded)!=summary["discarded"]
            or len(recipes)!=summary["active"]
            or sum(len(e["rows"]) for e in recipes)!=summary["states"][review.KEEP]):
        raise ValueError("Review counts disagree")
    summary.update(previous=sum(r["previous"] for r in discarded),
                   byRule=Counter(r["rule"] for r in discarded if r["rule"]),
                   sampled=sum(len(g["examples"]) for g in data["groups"]),
                   enoughRetained=sum(r["state"]==review.KEEP and exps[r["target"]]["seeds"]>=review.MINIMUM
                                      for r in decisions.values()),
                   invalid=Counter(f["reason"] for f in features.values() if f["status"]==q.BLOCKED),
                   droppedColumns=sum(len(f.get("duplicates",[])) for f in features.values()))
    snapshot = dict(scope=scope,summary=summary,states=STATES,groups=groups,experiments=experiments,rows=rows)
    return snapshot,dict(scope=scope,rows=discarded),dict(scope=scope,index="quality.json",groups=recipes)


def render(snapshot,archive=False,threshold=0,sparse=0):
    text = Path(__file__).with_suffix(".html").read_text("utf-8")
    if archive:
        text=text.replace('<a href="type_review.html">','<a href="archive.html">全部历史实验</a>　<a href="type_review.html">',1)
        if sparse:
            text=text.replace('</header>',f'</header><p class="hint">此页保留原判。后续少样本复核更新了本页 {sparse} 批的归属或状态。<a href="sparse.html#quality">查看更新批次和依据 ↗</a></p>',1)
        if threshold:
            text=text.replace('</header>',f'</header><p class="hint">本页保留画质词专项的阶段快照。合并其他任务后，有 {threshold} 批长度异常已达到废弃条件。<a href="archive.html#threshold">查看更新和对照依据 ↗</a></p>',1)
    return text.replace("__DATA__",jobs.canonical(snapshot).replace("<","\\u003c"))


def publish(out,snapshot,discarded,recipes):
    page = render(snapshot,archive=(out/"archive.html").exists())
    coverage = dict(snapshot["summary"],audit=snapshot["scope"]["audit"])
    overview = trial.render(out,q.scan.read(out/"type_review.json"),coverage)
    for name,obj in (("quality.json",snapshot),("quality_discarded.json",discarded),
                     ("quality_recipes.json",recipes),("quality/coverage.json",coverage)):
        rec.audit.write(out/name,jobs.canonical(obj))
    rec.audit.write(out/"quality.html",page)
    rec.audit.write(out/"type_review.html",overview)


if __name__=="__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out",type=Path,default=jobs.DEFAULT_OUT)
    parser.add_argument("--workers",type=int,default=5)
    parser.add_argument("--resume",action="store_true",help="Resume all stages, including metadata collection")
    parser.add_argument("--refresh",action="store_true",help="Recheck source file stamps and update changed batches")
    args = parser.parse_args()
    out = args.out.resolve()
    with closing(sqlite3.connect(out/"scan.lock",timeout=0)) as lock:
        lock.execute("BEGIN EXCLUSIVE")
        if args.resume or args.refresh:
            q.scan.scan(out,q.scan.plan(out),args.workers,args.refresh)
            data = q.load(out)
            q.analyze(out,data,args.workers,False)
            review.recipes.match.run(out,data,trial.catalog(out),args.workers,False)
        results = splits.refine(out,*review.run(out,args.workers))
        publish(out,*assemble(out,*singles.refine(out,*results)))
