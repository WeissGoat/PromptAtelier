"""Combine three disjoint archive scans. The Web database and all images remain untouched."""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from contextlib import closing
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
import zlib

from tools import legacy_compare_remaining_review as review
from tools import legacy_compare_quality_report as quality_report
from tools import legacy_compare_recipe_report as report
from tools import legacy_compare_archive_verify as verify

fit,rem,rec,trial,jobs=review.fit,review.rem,review.rec,review.trial,review.jobs
scan,source,audit,vibes=rem.scan,rem.source,rem.audit,report.vibes
VERSION=2
STATES=[*review.ACCEPTED,*review.DISCARDED,fit.AMBIGUOUS,fit.FAILED,fit.ERROR]


def direct(r):
    return not any(k in r for k in ("assisted","note","rule")) and r.get("state",fit.KEEP)==fit.KEEP


def portable(plan):
    return [
        dict(v,vibeOverride=dict(v["vibeOverride"],paths=[Path(p).name for p in v["vibeOverride"]["paths"]]))
        if "paths" in v.get("vibeOverride",{}) else v for v in plan]


def check_assets(out,groups):
    names={p for e in groups for v in e["plan"] for p in v.get("vibeOverride",{}).get("paths",[])}
    for name in sorted(names):
        if Path(name).name!=name or not name.endswith(".bin"):
            raise ValueError("Nonportable reference")
        raw=(out/"recipe_assets"/name).read_bytes()
        if not raw or sha256(raw).hexdigest()!=Path(name).stem:
            raise ValueError(f"Invalid Vibe asset {name}")
    return sorted(names)


def phase(name,groups,images,retained,discarded,*,states=None):
    total=sum(g["size"] for g in groups)
    pending=total-retained-discarded
    if pending<0 or (states and sum(states.values())!=total):
        raise ValueError(f"Counts disagree in {name}")
    return dict(name=name,groups=len(groups),total=total,images=images,kept=retained,discarded=discarded,
                pending=pending,states=states or {})


def previous(out,catalog,data):
    original=scan.read(out/"audit_samples.json")["groups"]
    stable=[g for g in original if audit.candidate(g)]
    q=scan.read(out/"quality.json")
    qc=scan.read(out/"quality_recipes.json")
    full=scan.read(out/"full.json")
    before=scan.read(out/"recipes.json")
    curated=scan.read(out/"recipes_curated.json")
    experiments={}
    seeds=defaultdict(set)
    keys=[source.key(g) for groups in (stable,q["groups"],data["groups"]) for g in groups]
    if len(set(keys))!=len(keys) or sorted(keys)!=sorted(source.key(g) for g in original):
        raise ValueError("Overlapping tasks or missing archive groups")
    if (q["scope"]!=qc["scope"] or q["scope"]["audit"]!=jobs.digest(trial.selection(out))
            or q["scope"]["minimum"]!=review.MINIMUM):
        raise ValueError("Incompatible archive snapshot")
    gallery=trial.review.read_data(out/"gallery_curated.html")
    if jobs.digest(gallery)!=curated["gallery"]:
        raise ValueError("Stale stable list")
    for e,c in zip(gallery,curated["groups"],strict=True):
        k=e["id"]
        if k!=c["id"] or c["count"]!=c["passed"] or len(e["samples"])!=c["count"]:
            raise ValueError("Incomplete curated recipe")
        seeds[k].update(e["samples"][i]["seed"] for i in trial.cleanup.clean_indices(e,c))
        experiments[k]=dict(stable=c["count"],quality=0,types=c["types"],
                            columns=[[v["slot"]," · ".join(" ".join(x) for x in v["description"])]
                                     for v in c["columns"] if v["description"]])
    del gallery
    retained=set()
    qe={e["id"]:e for e in q["experiments"]}
    for c in qc["groups"]:
        k=c["id"]
        if (catalog[k]["plan"],catalog[k]["source"])!=(c["plan"],c["source"]):
            raise ValueError("Conflicting cross-stage recipe")
        meta=experiments.setdefault(k,dict(stable=0,quality=0,types=["正面"],columns=qe[k]["columns"]))
        meta["quality"]=len(c["rows"])
        for i in c["rows"]:
            r=q["rows"][i]
            if i in retained or q["experiments"][r["e"]]["id"]!=k or q["states"][r["c"]]!=quality_report.review.KEEP:
                raise ValueError("Invalid quality batch assignment")
            retained.add(i)
            if direct(r):
                seeds[k].add(r["s"])
    if set(experiments)!=set(catalog) or len(retained)!=q["summary"]["states"][quality_report.review.KEEP]:
        raise ValueError("Prior candidate mismatch")
    cleanup=before["cleanup"]
    kept=sum(e["stable"] for e in experiments.values())
    skipped=sum(e["count"] for e in before["groups"] if e["failed"])
    dropped=sum(e["count"] for e in before["groups"] if e["id"] in cleanup["previous"]
                or "reason" in cleanup["discarded"].get(e["id"],{}))+cleanup["partial"]
    if (kept+dropped+skipped!=full["total"]["included"] or kept!=cleanup["batches"]
            or len(q["rows"])!=q["summary"]["total"] or len(scan.read(out/"quality_discarded.json")["rows"])!=q["summary"]["discarded"]):
        raise ValueError("Prior totals changed")
    phases=[phase("稳定差异",stable,full["total"]["images"],kept,dropped),
            phase("画质词专项",q["groups"],q["summary"]["images"],len(retained),q["summary"]["discarded"],
                  states=Counter(q["states"][r["c"]] for r in q["rows"]))]
    if phases[0]["total"]!=full["total"]["checked"] or phases[1]["total"]!=len(q["rows"]):
        raise ValueError("Prior scope changed")
    return experiments,seeds,phases,q["scope"],q["summary"]["previous"]


def read_batch(db,out,n,positions):
    body,=db.execute("SELECT body FROM batches WHERE id=?",(n,)).fetchone()
    meta=json.loads(zlib.decompress(body))
    return [rec.image(meta[i],out/"recipe_cache") for i in positions]


def describe(db,out,n,f):
    row=read_batch(db,out,n,f["positions"])
    images=[[vibes.encoding_id(enc) for enc in m[1].get(vibes.MATERIAL) or []] for m in row]
    power=[m[1].get("reference_strength_multiple") or [] for m in row]
    cols,short=[],[]
    for j,(info,params,_) in enumerate(row[1:],1):
        parts=[]
        for label,key in (("正面","prompt"),("负面","negative")):
            edit=report.prompt_label(label,row[0][0][key],info[key])
            if edit:
                parts.append(" ".join(edit))
        for key in sorted(rec.studio.SCALAR):
            a,b=row[0][1].get(key),params.get(key)
            if a!=b:
                parts.append(f"{report.FIELDS.get(key,key)} {a} → {b}")
        if "Vibe" in f["types"]:
            parts.extend(" ".join(x) for x in report.vibe_labels(images[0],images[j],(power[0],power[j])))
            for key in sorted(rec.VIBE-{vibes.MATERIAL,"reference_strength_multiple"}):
                a,b=row[0][1].get(key),params.get(key)
                if a!=b:
                    parts.append(f"{key} {jobs.short(str(a),80)} → {jobs.short(str(b),80)}")
        text=" · ".join(parts) or "、".join(f["types"])
        cols.append([f["logical"][j],text])
        short.append(str(f["logical"][j])+" 号 "+jobs.short(text,57))
    return dict(columns=cols,title=" / ".join(short),materials=images if "Vibe" in f["types"] else [],
                types=f["types"],example=n,artist=f["artist"],model=f["model"])


def tally(data,decisions,section):
    groups=[g for g in data["groups"] if g["section"]==section]
    ids=[i for i,row in enumerate(data["rows"]) if data["groups"][row[0]]["section"]==section]
    counts=Counter(decisions[n]["state"] for n in ids)
    return phase(section,groups,sum(len(data["rows"][n][4]) for n in ids),
                 sum(counts[x] for x in review.ACCEPTED),sum(counts[x] for x in review.DISCARDED),states=counts)


def combine(out,data,features,catalog,exps,decisions):
    experiments,seeds,phases,scope,prior=previous(out,catalog,data)
    phases.extend(tally(data,decisions,section) for section in (source.TYPE,source.SINGLE,source.OTHER))
    ids=defaultdict(list)
    for n,r in sorted(decisions.items()):
        if r["state"] in review.ACCEPTED:
            k=r["target"]
            ids[k].append(n)
            if direct(r):
                seeds[k].add(data["rows"][n][3])
    records={}
    with closing(source.metadata(out,data)) as db:
        for k in sorted(set(catalog)|set(ids)):
            original=catalog.get(k)
            batch_ids=ids[k]
            if original:
                c=original
                meta=dict(experiments[k],artist=c["artist"],model=c["model"],title=c["title"])
            else:
                c=exps[k]
                n=next((n for n in batch_ids if direct(decisions[n])),batch_ids[0])
                meta=dict(describe(db,out,n,features[n]),stable=0,quality=0)
            plan=portable(c["plan"])
            count=meta["stable"]+meta["quality"]+len(batch_ids)
            enough=bool(meta["stable"]) or len(seeds[k])>=review.MINIMUM
            meta.update(id=k,stage=c["stage"],source=c["source"],plan=plan,count=count,seeds=len(seeds[k]),
                        ready=enough,extra=len(batch_ids))
            experiments[k]=meta
            e=exps.get(k,{})
            records[k]=dict(id=k,source=c["source"],plan=plan,artist=meta["artist"],model=meta["model"],
                            count=count,seeds=len(seeds[k]),ready=enough,stable=meta["stable"],quality=meta["quality"],
                            rows=batch_ids,orders={str(n):e["orders"][n] for n in batch_ids if n in e["orders"]},
                            artistProofs={str(n):decisions[n]["artistProof"] for n in batch_ids if "artistProof" in decisions[n]},
                            corrections={str(n):e["overrides"][n] for n in batch_ids
                                         if decisions[n]["state"]==fit.CORRECTED})
    keys=sorted(records,key=lambda k:(not records[k]["ready"],-records[k]["count"],k))
    return [experiments[k] for k in keys],[records[k] for k in keys],phases,scope,prior


def rows_index(out,data,features,decisions,exps,experiments,previous_count):
    indexes={e["id"]:i for i,e in enumerate(experiments)}
    groups=[{k:v for k,v in g.items() if k!="examples"} for g in data["groups"]]
    rows=[]
    discarded=[]
    counts=Counter()
    prior={(r["path"],r["seed"]):r["target"] for r in scan.read(out/"type_discarded.json")["rows"]}
    for n,(g,i,folder,seed,files) in enumerate(data["rows"]):
        counts[g]+=1
        f,r=features[n],decisions[n]
        state=r["state"]
        k=r.get("target")
        item=dict(g=g,i=i,s=seed,c=STATES.index(state),u=quality_report.source_urls(folder,files,groups[g]["slots"]))
        if k:
            item["e"]=indexes[k]
            if n in exps[k]["orders"]:
                item["order"]=exps[k]["orders"][n]
            if state==fit.CORRECTED:
                item["corrections"]=exps[k]["overrides"][n]
        for key in ("reason","review","seeds","previous","note","rule","detail","artistProof"):
            if r.get(key):
                item[key]=r[key]
        if r.get("matches"):
            item["matches"]=[indexes[m] for m in r["matches"]]
        if f.get("duplicates"):
            item["duplicates"]=f["duplicates"]
        if f.get("inactive"):
            item["inactive"]=[indexes[m] for m in f["inactive"]]
        if f.get("different"):
            item["different"]=[indexes[m] for m in f["different"]]
        if f.get("error")=="读取或校验失败":
            missing=[str(s) for s,file in zip(groups[g]["slots"],files,strict=True)
                     if (Path(folder)/file).is_file() and (Path(folder)/file).stat().st_size==0]
            if missing:
                item["reason"]="、".join(missing)+" 号原图为空文件"
        if (folder,seed) in prior and (not r.get("previous") or state!=fit.OLD or prior[folder,seed]!=k):
            raise ValueError(f"Lost prior exclusion at {n}")
        if state in review.DISCARDED:
            discarded.append(dict(n=n,path=folder,seed=seed,**r))
        rows.append(item)
    if previous_count+sum(bool(d.get("previous")) for d in discarded)!=len(prior):
        raise ValueError("Existing exclusions are not accounted for exactly once")
    if any(counts[i]!=g["size"] for i,g in enumerate(groups)):
        raise ValueError("Group coverage mismatch")
    return groups,rows,discarded


def threshold_review(quality,experiments):
    """Only revisit cases already proven to be length failures with insufficient controls."""
    accepted={e["id"]:e for e in experiments}
    records=quality["rows"]
    result=[]
    for i,r in enumerate(records):
        if quality["states"][r["c"]]!=quality_report.review.SHORT or "e" not in r:
            continue
        prior=quality["experiments"][r["e"]]
        key=prior["id"]
        current=accepted.get(key)
        if (not current or current["seeds"]<review.MINIMUM or prior["seeds"]>=review.MINIMUM
                or not current["extra"] or not current["quality"]):
            continue
        proof=r.get("proof",[])
        if (not r.get("checks") or min(r["checks"].values())<225 or len(proof)!=2
                or len({records[n]["s"] for n in [i,*proof]})!=3):
            continue
        controls=[records[n] for n in proof]
        if not all(quality["states"][p["c"]]==quality_report.review.KEEP and p["e"]==r["e"]
                   and direct(p) for p in controls):
            continue
        result.append(dict(n=i,seed=r["s"],target=key,priorSeeds=prior["seeds"],seeds=current["seeds"],
                           checks=r["checks"],proof=proof,rule=r["rule"],state=quality_report.review.LENGTH))
    return result


def assemble(out,data,features,catalog,exps,decisions,stats,verified):
    if set(decisions)!=set(range(len(data["rows"]))) or set(features)!=set(decisions):
        raise ValueError("Cannot publish partial archive")
    experiments,recipes,phases,prior_scope,num_previous=combine(out,data,features,catalog,exps,decisions)
    upgrades=threshold_review(scan.read(out/"quality.json"),experiments)
    q=phases[1]
    q["discarded"]+=len(upgrades)
    q["pending"]-=len(upgrades)
    q["states"][quality_report.review.SHORT]-=len(upgrades)
    q["states"][quality_report.review.LENGTH]+=len(upgrades)
    groups,rows,discarded=rows_index(out,data,features,decisions,exps,experiments,num_previous)
    totals={k:sum(p[k] for p in phases) for k in ("total","groups","images","kept","discarded","pending")}
    if (sum(r["count"] for r in recipes)!=totals["kept"] or len(discarded)!=sum(p["discarded"] for p in phases[2:])
            or verified!=sum(p["kept"] for p in phases[2:])+stats["states"][review.splits.ANOMALY]):
        raise ValueError("Final archive counts disagree")
    ready=[e for e in recipes if e["ready"]]
    reason=Counter((r.get("reason") or STATES[r["c"]]) for r in rows
                   if STATES[r["c"]] in (fit.ERROR,fit.AMBIGUOUS,fit.FAILED))
    scope=dict(version=VERSION,quality=prior_scope,remaining=data["token"],minimum=review.MINIMUM,
               decisions=jobs.digest([rows,recipes,upgrades]))
    summary=dict(stats,**totals,portable=verified,dupes=sum(len(r.get("duplicates",[])) for r in rows),
                 prior=sum(bool(r.get("previous")) for r in rows),inactive=sum("inactive" in r for r in rows),
                 edits=sum("observed" in f for f in features.values()),reasons=reason,
                 different=sum("different" in f for f in features.values()),
                 ready=len(ready),readyBatches=sum(r["count"] for r in ready),
                 experiments=len(recipes),new=sum(e["stage"]=="new" for e in experiments),
                 threshold=len(upgrades),thresholdGroups=len({u["target"] for u in upgrades}),
                 joined=sum(bool(e["extra"] and e["stage"]!="new") for e in experiments),
                 existingBatches=sum(e["extra"] for e in experiments if e["stage"]!="new"),
                 singles=sum(e["seeds"]==1 for e in experiments),
                 stageReady=Counter(e["stage"] for e in experiments if e["ready"]))
    materials={key for e in experiments for group in e.get("materials",[]) for key in group}
    thumbs=vibes.artwork(materials,vibes.ROOTS) if materials else {}
    summary.update(vibes=len(materials),thumbnails=sum(bool(m["thumb"]) for m in thumbs.values()))
    snapshot=dict(scope=scope,phases=phases,summary=summary,states=STATES,groups=groups,rows=rows,
                  experiments=experiments,art=thumbs,qualityUpdates=upgrades)
    ledger=dict(scope=scope,previous=["recipes.json","discarded.json","quality_discarded.json"],
                total=totals["discarded"],rows=discarded,qualityIndex="quality.json",qualityUpdates=upgrades)
    def manifest(groups):
        return dict(scope=scope,stable="recipes_curated.json",quality="quality_recipes.json",index="archive.json",
                    plan="remaining/plan.json",assetDirectory="recipe_assets",assets=check_assets(out,groups),
                    batches=sum(r["count"] for r in groups),groups=groups)
    return snapshot,ledger,manifest(recipes),manifest(ready)


def render(snapshot,*,final=False):
    template=Path(__file__).with_suffix(".html").read_text("utf8")
    if final:
        template=template.replace('<div id="cards"', '<section class="box"><b>本页保留复核前的分组与批次。</b>　'
                       '<a href="final.html">查看四阶段复核后的主实验与候选清单 ↗</a></section><div id="cards"',1)
    return template.replace("__DATA__",jobs.canonical(snapshot).replace("<","\\u003c"))


def publish(out,snapshot,ledger,recipes,ready):
    html=render(snapshot)
    coverage=dict(audit=snapshot["scope"]["quality"]["audit"],summary=snapshot["summary"],
                  phases=snapshot["phases"],groups={str(g["origin"]):i for i,g in enumerate(snapshot["groups"])
                                                    if g["origin"] is not None})
    for name,obj in (("archive.json",snapshot),("archive_discarded.json",ledger),("archive_recipes.json",recipes),
                     ("archive_ready.json",ready),("remaining/coverage.json",coverage)):
        audit.write(out/name,jobs.canonical(obj))
    audit.write(out/"archive.html",html)
    audit.write(out/"type_review.html",trial.render(out,scan.read(out/"type_review.json")))
    audit.write(out/"quality.html",quality_report.render(scan.read(out/"quality.json"),archive=True,
                                                        threshold=len(snapshot["qualityUpdates"]),
                                                        sparse=snapshot.get("sparse",{}).get("quality",0)))
    print("Archive",snapshot["phases"],snapshot["summary"],flush=True)


def run(out,workers,resume=False,refresh=False):
    from tools import legacy_compare_archive_styles as styles
    if resume or refresh:
        data=source.run(out,workers,refresh=refresh)
        rem.analyze(out,data,rem.catalog(out),workers)
    result=review.run(out,workers)
    data,features,_,exps,decisions,_=result
    styles.recover(out,*result,workers)
    verified=verify.verify(out,data,features,exps,decisions,workers)
    bundle=assemble(out,*result,verified)
    base=out/"sparse"/"base"/"stamp.json"
    if base.exists() and (out/"sparse"/"verified.json").exists():
        if scan.read(base)!=bundle[0]["scope"]:
            raise ValueError("Archive scope changed. Preserve the old sparse review before starting a new one.")
        from tools import legacy_compare_sparse_report
        del result,data,features,exps,decisions,bundle
        legacy_compare_sparse_report.run(out,workers)
    else:
        publish(out,*bundle)


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out",type=Path,default=jobs.DEFAULT_OUT)
    parser.add_argument("--workers",type=int,default=4)
    parser.add_argument("--resume",action="store_true",help="Read missing or failed batches and resume comparison")
    parser.add_argument("--refresh",action="store_true",help="Also check file sizes and mtimes in this inventory")
    args=parser.parse_args()
    out=args.out.resolve()
    with closing(sqlite3.connect(out/"scan.lock",timeout=0)) as lock:
        lock.execute("BEGIN EXCLUSIVE")
        run(out,args.workers,args.resume,args.refresh)
