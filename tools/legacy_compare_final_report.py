"""Publish one offline, replay-verified candidate list. Does not contact the Web application."""
from __future__ import annotations

import argparse
from collections import Counter,defaultdict
from pathlib import Path

from tools import legacy_compare_final_merge as merge
from tools import legacy_compare_final_stable as stable

verify,audit,jobs,sp,rec,trial,match=merge.verify,merge.audit,merge.jobs,merge.sp,merge.rec,merge.trial,merge.match
read,save=merge.read,merge.save
VERSION=1
RETAIN="归回"
DROP="废弃"
HOLD="暂留"


def memberships(groups):
    owners={}
    for k,g in groups.items():
        for i in g["rows"]:
            if i in owners:
                raise ValueError(f"Duplicate assignment at {i}")
            owners[i]=k
    return owners


def prepare(out,workers):
    scope,groups,items=verify.base(out)
    original=memberships(groups)
    decisions=read(out/"final"/"merge.json")
    if decisions["base"]!=scope or decisions["version"]!=merge.VERSION:
        raise ValueError("Obsolete group comparisons")
    initial=verify.run(out,scope,groups,items,workers)
    if initial["failures"]:
        raise ValueError("Original recipes do not pass")
    small=decisions["small"]["merged"]
    main=decisions["main"]["merged"]
    queues,promoted=merge.integrate(out,scope,groups,items,small)
    if decisions["dependency"]!=jobs.digest([small,queues]) or decisions["promoted"]!=promoted:
        raise ValueError("Recheck group comparisons after queue updates")
    merge.apply(groups,items,main)
    owners=memberships(groups)
    if owners.keys()!=items.keys() or original.keys()-owners.keys():
        raise ValueError("Incomplete final ledger")
    changed={i:items[i] for i,k in owners.items() if original.get(i)!=k}
    delta={k:dict(g,rows=rows) for k,g in groups.items() if (rows:=[i for i in g["rows"] if i in changed])}
    extra=verify.run(out,scope,delta,changed,workers)
    if extra["failures"]:
        raise ValueError("A changed row failed its final recipe")
    assets=audit.archive.check_assets(out,groups.values())
    stamps=dict(base=scope,version=VERSION,assignments=jobs.digest(owners),merges=jobs.digest(decisions),
                original=initial["token"],changed=extra["token"])
    validation=dict(total=len(owners),unchanged=len(owners)-len(changed),changed=len(changed),failures=0,
                    columns=sum(len(x["pos"]) for x in items.values()),assets=len(assets),
                    historical=sum("corrections" in x for x in items.values()))
    return groups,items,owners,decisions,queues,assets,stamps,validation


def count_decisions(rows):
    states=Counter(r.get("state") for r in rows.values())
    if any(k not in (None,match.MOVE,match.DISCARD) for k in states):
        raise ValueError("Unexpected decision")
    return dict(total=len(rows),joined=states[match.MOVE],dropped=states[match.DISCARD],held=states[None])


def conservation(before,queues,owners):
    joined={i for rows in queues.values() for i,r in rows.items() if r.get("state")==match.MOVE}
    other={i for rows in queues.values() for i,r in rows.items() if r.get("state")!=match.MOVE}
    if joined-owners.keys() or other&owners.keys():
        raise ValueError("Queue overlaps retained samples")
    changes=count_decisions({i:r for rows in queues.values() for i,r in rows.items()})
    counts=dict(total=before["total"],kept=len(owners),discarded=before["discarded"]+changes["dropped"],
                pending=changes["held"],joined=changes["joined"],dropped=changes["dropped"])
    if (counts["total"]!=sum(counts[k] for k in ("kept","discarded","pending"))
            or counts["kept"]!=before["kept"]+changes["joined"] or changes["total"]!=before["pending"]):
        raise ValueError("Final coverage mismatch")
    return counts


def index_row(i,x,docs):
    if i.startswith("s"):
        return x["urls"]
    doc=docs[i[0]]
    r=doc["rows"][int(i[1:])]
    if r["s"]!=x["s"]:
        raise ValueError("Seed mismatch")
    urls=r["u"]
    if isinstance(urls,list):
        return [urls[j] for j in x["pos"]]
    return [urls+f"_{slot}.png" for slot in x["slots"]]


def export_batches(out,groups,items,docs):
    seen=set()
    tmp=out/"final_batches.jsonl.tmp"
    with tmp.open("w",encoding="utf8",newline="\n") as f:
        for k,g in groups.items():
            for i in g["rows"]:
                x=items[i]
                order=verify.ordered(x)
                urls=index_row(i,x,docs)
                key=urls[0].rsplit("/",1)[0].casefold(),x["s"]
                if key in seen:
                    raise ValueError(f"Repeated historical batch at {i}")
                seen.add(key)
                if len(urls)!=len(order) or len(set(urls))!=len(urls):
                    raise ValueError(f"Historical image mismatch at {i}")
                record=dict(ref=i,experiment=k,seed=x["s"],direct=x["direct"],images=[urls[j] for j in order])
                if x.get("corrections"):
                    record["corrections"]=x["corrections"]
                if x.get("inferred"):
                    record["artistProof"]=x["inferred"]
                f.write(jobs.canonical(record)+"\n")
    if len(seen)!=len(items):
        raise ValueError("Incomplete export")
    tmp.replace(out/"final_batches.jsonl")


def catalog(groups,items):
    result=[]
    for k,g in groups.items():
        ids=g["rows"]
        seeds=len({items[i]["s"] for i in ids if items[i]["direct"]})
        if g["count"]!=len(ids) or (seeds>=match.MINIMUM and not g["ready"]):
            raise ValueError("Uncounted promotion or duplicate rows")
        fields={key:g[key] for key in ("id","title","model","artist","stage","types","source","plan","ready","rows")}
        overrides={i:items[i]["corrections"] for i in ids if items[i].get("corrections")}
        orders={i:x["order"] for i in ids if (x:=items[i]).get("order") and x["order"]!=list(range(len(x["pos"])))}
        result.append(dict(fields,seeds=seeds,count=len(ids),orders=orders,corrections=overrides,merged=g.get("merged",[]),
                           inferred=sum("inferred" in items[i] for i in ids),sources=Counter(i[0] for i in ids)))
    return sorted(result,key=lambda g:(not g["ready"],-g["count"],g["id"]))


def source_link(i):
    if i.startswith("r"):
        return "archive.html#"+i
    if i.startswith("q"):
        return "quality.html#r"+i[1:]
    if i.startswith("sx"):
        return "full.html"
    if i.startswith("st"):
        return "recipes.html#"+i[2:].split(".")[0]
    return "curated.html#"+i[1:].split(".")[0]


def simple_cases(queues,docs,owners):
    result=[]
    for prefix,rows in queues.items():
        for i,r in rows.items():
            state={match.MOVE:RETAIN,match.DISCARD:DROP,None:HOLD}[r.get("state")]
            row=docs[prefix]["rows"][int(i[1:])] if prefix!="s" else r["item"]
            if prefix!="s":
                g=docs[prefix]["groups"][row["g"]]
                task=g["task"]+"_"+g["worker"]
            else:
                task=row["urls"][0].split("/")[-2].rsplit("_",1)[0]
            proofs=[x["proof"] for x in r.get("alternatives",[r]) if x.get("proof")]
            targets=[x["target"] for x in r.get("alternatives",[r]) if x.get("target")]
            case=dict(ref=i,state=state,seed=row["s"],task=task,reason=r["reason"],link=source_link(i))
            if prefix=="s":
                case["urls"]=row["urls"]
            if targets:
                case.update(proofs=proofs,targets=targets)
            if state==RETAIN:
                case["destination"]=owners[i]
            if r.get("artistProof"):
                case["slot"]=r["artistProof"]["slot"]
            result.append(case)
    return result


def base_conditions(g,items):
    """Use one original control for the visible Vibe comparison."""
    i=next((r for r in g["rows"] if items[r]["direct"]),g["rows"][0])
    x=items[i]
    j=verify.ordered(x)[g["source"]]
    vibe=sp.load(i,x)[j][0]["vibeSummary"]
    return dict(ref=i,seed=x["s"],strengths=vibe["strengths"],extraction=vibe["infoExtracted"],
                assets=vibe["hashes"])


def summarize(groups,items,owners,decisions,queues,docs,validation):
    before=docs["r"]["summary"]
    brief=conservation(before,queues,owners)
    ready=[g for g in groups if g["ready"]]
    counts={k:count_decisions(v) for k,v in queues.items()}
    if before["ready"]+len(decisions["promoted"])-len(decisions["main"]["merged"])!=len(ready):
        raise ValueError("Priority group count changed")
    brief.update(groups=len(groups),ready=len(ready),readyBatches=sum(g["count"] for g in ready),
                 small=len(groups)-len(ready),smallBatches=sum(g["count"] for g in groups if not g["ready"]),
                 readyHistorical=sum(len(g["corrections"]) for g in ready),
                 readyColumns=sum(g["count"]*len(g["plan"]) for g in ready),
                 inferred=sum("inferred" in items[i] for g in ready for i in g["rows"]),
                 heldReasons=Counter(r["reason"] for v in queues.values() for r in v.values() if not r.get("state")))
    if brief["readyBatches"]+brief["smallBatches"]!=brief["kept"]:
        raise ValueError("Candidate count mismatch")
    cases=simple_cases(queues,docs,owners)
    bygroup=defaultdict(list)
    for c in cases:
        if c.get("destination"):
            bygroup[c["destination"]].append(c["ref"])
    main=decisions["main"]
    small=decisions["small"]
    before_groups={e["id"]:e for e in docs["r"]["experiments"]}
    extra=Counter(r["target"] for rows in queues.values() for r in rows.values() if r.get("state")==match.MOVE)
    merges=[]
    for stage,tier in (("main",main),("small",small)):
        for k,r in tier["merged"].items():
            old=before_groups[k]
            count=old["count"]+extra[k]
            if stage=="main":
                count+=sum(before_groups[x]["count"] for x,d in small["merged"].items() if d["target"]==k)
            merges.append(dict(id=k,tier=stage,target=r["target"],order=r["order"],title=old["title"],
                               artist=old["artist"],count=count,seeds=old["seeds"]))
        if sum(r["count"] for r in merges if r["tier"]==stage)!=tier["affected"]:
            raise ValueError("Merged batch count mismatch")
    aliases={r["id"]:r["target"] for r in merges}
    conflicts=[dict(tier=stage,groups=ids) for stage in ("main","small") for ids in decisions[stage]["conflicts"]]
    same=defaultdict(list)
    byid={g["id"]:g for g in groups}
    for g in groups:
        same[merge.fingerprint(g)].append(g["id"])
    checklist=[]
    for ids in same.values():
        if len(ids)<2:
            continue
        reason="相同变体指令，实际改动或位置不同"
        pair=dict(groups=ids)
        if all("Vibe" in byid[k]["types"] for k in ids):
            bases={k:base_conditions(byid[k],items) for k in ids}
            changed=[label for key,label in (("assets","素材"),("strengths","强度"),("extraction","提取量"))
                     if len({jobs.canonical(v[key]) for v in bases.values()})>1]
            reason="Vibe 变体配方相同，起始"+("、".join(changed) or "条件")+"不同"
            pair["bases"]=bases
        checklist.append(dict(pair,reason=reason))
    cards=[]
    for g in groups:
        k=g["id"]
        card={key:g[key] for key in ("id","artist","title","model","stage","types","seeds","source","count","ready","inferred","sources")}
        refs=bygroup[k]
        card.update(merged=[r["id"] for r in merges if r["target"]==k],promoted=k in decisions["promoted"],
                    joined=refs,corrections=len(g["corrections"]),plan=g["plan"],columns=before_groups[k].get("columns",[]))
        cards.append(card)
    review={stage:{key:decisions[stage][key] for key in ("groups","large","mergedLarge","affected","pairs","equal","tests","unproven")}
            for stage in ("small","main")}
    return dict(summary=brief,original={k:before[k] for k in ("ready","readyBatches","kept","discarded","pending","experiments")},
                review=review,checks=validation,phases=counts,groups=cards,aliases=aliases,conflicts=conflicts,identical=checklist,
                merges=sorted(merges,key=lambda r:(r["tier"],-r["count"],r["id"])),cases=cases,promoted=decisions["promoted"])


def render(data):
    template=Path(__file__).with_suffix(".html").read_text("utf8")
    theme=Path(audit.archive.__file__).with_suffix(".html").read_text("utf8").split("<style>",1)[1].split("</style>",1)[0]
    return template.replace("__STYLE__",theme).replace("__DATA__",jobs.canonical(data).replace("<","\\u003c"))


def publish(out,workers):
    allgroups,items,owners,decisions,queues,assets,stamps,validation=prepare(out,workers)
    groups=catalog(allgroups,items)
    docs={"q":read(out/"quality.json"),"r":read(out/"archive.json")}
    sp.start(out)
    result=summarize(groups,items,owners,decisions,queues,docs,validation)
    result["scope"]=stamps
    print("Summary",result["summary"],flush=True)
    print("Verification",validation,flush=True)
    print("Identical instructions",Counter(c["reason"] for c in result["identical"]),flush=True)
    page=render(result)
    export_batches(out,allgroups,items,docs)
    for name,selected in [("ready",[g for g in groups if g["ready"]]),("recipes",groups)]:
        manifest=dict(scope=stamps,index="final_batches.jsonl",assetDirectory="recipe_assets",groups=selected,
                      assets=audit.archive.check_assets(out,selected),batches=sum(g["count"] for g in selected))
        save(out/("final_"+name+".json"),manifest)
    rows={i:r for rows in queues.values() for i,r in rows.items()}
    drops={i:r for i,r in rows.items() if r.get("state")==match.DISCARD}
    held={i:r for i,r in rows.items() if not r.get("state")}
    prior=read(out/"archive_discarded.json")
    if prior["scope"]!=stamps["base"] or prior["total"]+len(drops)!=result["summary"]["discarded"]:
        raise ValueError("Discard ledger mismatch")
    save(out/"final_discarded.json",dict(scope=stamps,previous="archive_discarded.json",previousTotal=prior["total"],
         total=prior["total"]+len(drops),rows=drops))
    save(out/"final_pending.json",dict(scope=stamps,total=len(held),rows=held))
    save(out/"final.json",result)
    sp.write(out/"final.html",page)
    sp.write(out/"archive.html",audit.archive.render(docs["r"],final=True))
    return result


def run(out,workers):
    audit.run(out,workers,"q")
    audit.run(out,workers,"r")
    stable.run(out)
    merge.run(out,workers)
    return publish(out,workers)


if __name__=="__main__":
    cli=argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--out",type=Path,default=jobs.DEFAULT_OUT)
    cli.add_argument("--workers",type=int,default=5)
    cli.add_argument("--publish-only",action="store_true")
    args=cli.parse_args()
    (publish if args.publish_only else run)(args.out.resolve(),args.workers)
