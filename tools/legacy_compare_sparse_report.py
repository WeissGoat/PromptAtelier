"""Publish a repeatable sparse review from a frozen, disjoint three-stage archive."""
from __future__ import annotations

import argparse
from collections import Counter,defaultdict
from contextlib import closing
from pathlib import Path
import sqlite3

from tools import legacy_compare_sparse_verify as verify
from tools import legacy_compare_sparse_recheck as recheck

match,sp,jobs=verify.match,verify.sp,verify.jobs
archive=sp.archive
MOVED,RETIRED,PARTIAL,KEPT="整组归回","整组废弃","部分废弃","原样保留"
PART_MOVE,MIXED="部分归回","归回及废弃"
OTHER,NEAR,UNSURE="对比条件或词差不同","相近，未完整还原","归属或证据不足"
MASK="少量词差，仅涉及质量或裁剪词"
VERSION=2


def cause(r):
    near=r.get("near")
    if (r["reason"]==match.NEAR and near and 0<near["distance"]<=3
            and all(word in verify.secondary.MASK for _,word,_ in near["extra"]+near["missing"])):
        return MASK
    return r["reason"]


def classify(ids,rows):
    counts=Counter(rows[i]["state"] for i in ids)
    if counts[match.HOLD]:
        state=KEPT if counts[match.HOLD]==len(ids) else PART_MOVE if counts[match.MOVE] else PARTIAL
        held=[i for i in sorted(ids) if rows[i]["state"]==match.HOLD]
        # Classify once by the most common unresolved reason, even if the
        # same experiment also has discarded batches.
        reason=Counter(rows[i]["reason"] for i in held).most_common(1)[0][0]
        if reason in (match.SAME,match.NEAR):
            family=NEAR
            if reason==match.NEAR:
                reason=Counter(cause(rows[i]) for i in held if rows[i]["reason"]==reason).most_common(1)[0][0]
        elif reason in (match.CHANGE,match.PARAM,match.NEG,match.SLOTS,match.ARTIST):
            family=OTHER
        else:
            family=UNSURE
    else:
        state=family=(MIXED if counts[match.MOVE] and counts[match.DISCARD] else
                      MOVED if counts[match.MOVE] else RETIRED)
        reason=Counter(rows[i]["reason"] for i in sorted(ids)).most_common(1)[0][0]
    return dict(status=state,reason=reason,family=family,counts=counts)


def round_stats(sparse,initial,context):
    """Count outcomes relative to the previously published small groups, including mixed groups."""
    rows=sparse["rows"]
    prior={i for i,d in initial.items() if d["state"]==match.HOLD}
    updated={i for i in prior if rows[i]["state"]!=match.HOLD}
    if (len(prior)!=context["checked"] or updated!={i for i,r in rows.items() if r.get("context")}
            or context["prior"]!=jobs.digest(initial)):
        raise ValueError("Detailed review inventory differs from previous assignments")
    statuses=Counter()
    masks=Counter()
    batches=Counter()
    for g in sparse["groups"]:
        ids=[i for i in g["rows"] if i in prior]
        if not ids:
            continue
        status=classify(ids,rows)["status"]
        statuses[status]+=1
        g["roundStatus"]=status
        g["priorReason"]=classify(ids,initial)["reason"]
        if g["priorReason"]==MASK:
            masks[status]+=1
        for i in ids:
            batches[rows[i]["state"]]+=1
            rows[i]["priorReason"]=cause(initial[i])
    held=batches[match.HOLD]
    if held!=sparse["summary"]["kept"] or sum(statuses.values())-sum(statuses[k] for k in
            (MOVED,RETIRED,MIXED))!=sparse["summary"]["remaining"]:
        raise ValueError("Round accounting failed")
    sparse["summary"]["round"]=dict(context,before=sum(statuses.values()),statuses=statuses,
        masks=masks,batches=batches,targets=len({rows[i]["target"] for i in updated if rows[i]["state"]==match.MOVE}),
        movedGroups=len({rows[i]["original"] for i in updated if rows[i]["state"]==match.MOVE}),
        discardedGroups=len({rows[i]["original"] for i in updated if rows[i]["state"]==match.DISCARD}),
        common=sum(rows[i]["reason"]==recheck.rules.COMMON for i in updated),
        repeats=sum(bool(rows[i].get("repeat")) and rows[i]["state"]==match.MOVE for i in updated),
        reasons=Counter(rows[i]["reason"] for i in updated))


def report(data,decisions,a,q):
    by=defaultdict(list)
    streams=defaultdict(set)
    members=defaultdict(set)
    rows={}
    witnesses={}
    small=data["small"]
    owners={e["id"]:e for e in a["experiments"]}
    main={k:{p:e[p] for p in ("artist","seeds","title","count")} for k,e in owners.items() if e["ready"]}
    if set(small)!=set(decisions) or set(main)!={item["k"] for item in data["controls"].values()}:
        raise ValueError("Incomplete sparse scan or main coverage")
    for tag,obj in (("q",q),("r",a)):
        for r in obj["rows"]:
            if r["c"]<=int(tag=="r") and (k:=obj["experiments"][r["e"]]["id"]) in main:
                members[tag+str(r["g"])].add(k)
    for i,item in sorted(small.items()):
        k=item["k"]
        r=decisions[i]
        by[k].append(i)
        streams[item["g"]].add(k)
        rows[i]=dict(r,original=k,seed=item["s"],stream=item["stream"],group=item["g"])
        for hit in r.get("alternatives",[r]):
            for ref in hit.get("proof",[]):
                if ref not in witnesses:
                    if ref in data["controls"]:
                        c=data["controls"][ref]
                        meta=dict(seed=c["s"],group=c["g"])
                        if ref.startswith("s"):
                            meta["file"]=c["urls"][0]
                    else:
                        row=(a if ref.startswith("r") else q)["rows"][int(ref[1:])]
                        meta=dict(seed=row["s"],group=ref[0]+str(row["g"]))
                    witnesses[ref]=meta
    groups=[]
    rank=[MOVED,MIXED,RETIRED,PART_MOVE,PARTIAL,KEPT]
    for k,ids in by.items():
        e=owners[k]
        if len(ids)!=e["count"] or e["ready"]:
            raise ValueError("Invalid source experiment")
        meta={p:e[p] for p in ("id","artist","title","seeds","types","columns","stage","model")}
        groups.append(dict(meta,rows=ids,**classify(ids,decisions)))
    groups.sort(key=lambda g:(rank.index(g["status"]),-len(g["rows"]),g["id"]))
    top=[]
    for g in sorted(streams,key=lambda g:(-len(streams[g]),g))[:10]:
        group=(a if g[0]=="r" else q)["groups"][int(g[1:])]
        top.append(dict(ref=g,task=group["task"],worker=group["worker"],slots=group["slots"],
                        small=len(streams[g]),main=len(members[g])))
    moved=[r for r in decisions.values() if r["state"]==match.MOVE]
    drops=[r for r in decisions.values() if r["state"]==match.DISCARD]
    def explained(r):
        return all(h["evidence"] for h in r.get("alternatives",[r]))
    retired=[g for g in groups if g["status"]==RETIRED]
    summary=dict(before=len(groups),main=len(main),batches=len(small),controls=len(data["controls"]),
                 same=len({k for g in streams if members[g] for k in streams[g]}),
                 top=len(set().union(*(streams[t["ref"]] for t in top))),
                 seeds=Counter(str(g["seeds"]) for g in groups),types=Counter("、".join(g["types"]) for g in groups),
                 statuses=Counter(g["status"] for g in groups),families=Counter(g["family"] for g in groups),
                 reasons=Counter(g["reason"] for g in groups if g["counts"][match.HOLD]),
                 remaining=sum(bool(g["counts"][match.HOLD]) for g in groups),
                 moved=len(moved),swapped=sum(r["order"]!=sorted(r["order"]) for r in moved),
                 destinations=len({r["target"] for r in moved}),discarded=len(drops),
                 droppedReasons=Counter(r["reason"] for r in drops),
                 anomalyGroups=sum(all(explained(rows[i]) for i in g["rows"]) for g in retired),
                 redundantGroups=sum(all(not explained(rows[i]) for i in g["rows"]) for g in retired),
                 anomalies=sum(explained(r) for r in drops),
                 partialDrops=sum(g["counts"][match.DISCARD] for g in groups if g["counts"][match.HOLD]),
                 shared=sum("alternatives" in r for r in drops),old=sum(r["reason"]==verify.OLD for r in drops),
                 kept=sum(r["state"]==match.HOLD for r in decisions.values()))
    return dict(summary=summary,groups=groups,rows=rows,main=main,witnesses=witnesses,top=top)


def revise(recipes,tag,decisions,small):
    """Keep the row addresses in each stage stable, even if a recipe disappears."""
    changed={int(i[1:]):r for i,r in decisions.items() if i[0]==tag and r["state"]!=match.HOLD}
    seen=set()
    for k,c in recipes.items():
        for n in c["rows"]:
            if n in changed:
                if n in seen or small[tag+str(n)]["k"]!=k:
                    raise ValueError("Incorrect batch ownership")
                seen.add(n)
                for key in ("orders","corrections","artistProofs"):
                    c.get(key,{}).pop(str(n),None)
        c["rows"]=[n for n in c["rows"] if n not in changed]
    if changed.keys()!=seen:
        raise ValueError("Unaccounted batch")
    for n,r in changed.items():
        if r["state"]==match.MOVE:
            c=recipes[r["target"]]
            if r["evidence"] or sorted(r["order"])!=list(range(len(c["plan"]))):
                raise ValueError("Only full direct reproductions may enter a main recipe")
            c["rows"].append(n)
            if r["order"]!=sorted(r["order"]):
                c["orders"][str(n)]=r["order"]
    for c in recipes.values():
        c["rows"].sort()
    return changed


def recount(out,a,q,recipes,qc,data):
    catalog={e["id"]:e for e in a["experiments"]}
    keys=[]
    with closing(sp.ro(out/"remaining/metadata.sqlite3")) as db:
        for k,c in recipes.items():
            e=catalog[k]
            rows=c["rows"]
            quality=qc.get(k,{}).get("rows",[])
            count=c["stable"]+len(quality)+len(rows)
            if not count:
                if e["ready"]:
                    raise ValueError("Lost a main experiment")
                continue
            if not e["ready"]:
                seeds={r["s"] for ids,source in ((quality,q),(rows,a)) for n in ids
                       if (r:=source["rows"][n])["c"]==0 and archive.direct(r)}
                e["seeds"]=c["seeds"]=len(seeds)
                if "example" in e and e["example"] not in rows:
                    n=next((n for n in rows if not a["rows"][n]["c"] and archive.direct(a["rows"][n])),rows[0])
                    f=dict(positions=data["small"]["r"+str(n)]["pos"],types=e["types"],
                           logical=[v["id"] for v in c["plan"]],artist=e["artist"],model=e["model"])
                    e.update(archive.describe(db,out,n,f))
            e.update(quality=len(quality),extra=len(rows),count=count)
            c.update(quality=len(quality),count=count)
            keys.append(k)
    keys.sort(key=lambda k:(not catalog[k]["ready"],-catalog[k]["count"],k))
    return [catalog[k] for k in keys],[recipes[k] for k in keys]


def retarget(a,experiments,changed,small):
    old=[e["id"] for e in a["experiments"]]
    index={e["id"]:j for j,e in enumerate(experiments)}
    for n,r in enumerate(a["rows"]):
        if n in changed:
            hit=changed[n]
            moved=hit["state"]==match.MOVE
            state=0 if moved else 2 if hit["reason"]==verify.OLD else 3 if hit.get("matches") else 4
            for key in ("review","rule","note","reason","order","e","corrections","matches","seeds"):
                r.pop(key,None)
            r.update(c=state,sparse=small["r"+str(n)]["k"],reason=hit["reason"],
                     rule="sparseDirect" if moved else "sparseDiscard")
            if "target" in hit:
                r.update(e=index[hit["target"]],seeds=hit["seeds"])
            if moved and hit["order"]!=sorted(hit["order"]):
                r["order"]=hit["order"]
        elif "e" in r:
            r["e"]=index[old[r["e"]]]
        for key in ("inactive","different","matches"):
            if key in r:
                refs=[old[x] for x in r[key]]
                r[key]=[index[k] for k in refs if k in index]
                if prior:=[k for k in refs if k not in index]:
                    r.setdefault("retired",{})[key]=prior
        if n in changed and "matches" in changed[n]:
            r["matches"]=[index[k] for k in changed[n]["matches"]]
        if "review" in r and any(j in changed for j in r["review"].get("proof",[])):
            r["historicalProof"]=True
    a["experiments"]=experiments


def discarded_rows(tag,changed,data):
    result=[]
    for n,r in sorted(changed.items()):
        if r["state"]==match.DISCARD:
            x=data["small"][tag+str(n)]
            result.append(dict(n=n,seed=x["s"],path=str(archive.vibes.image_path(x["urls"][0]).parent),
                               original=x["k"],**r))
    return result


def update_stats(a,rv,qv,q,sparse):
    phases=a["phases"]
    quality=phases[1]
    for n,hit in qv.items():
        if hit["state"]==match.DISCARD:
            reason=q["states"][2 if hit["reason"]==verify.OLD else 9]
            quality["states"][q["states"][0]]-=1
            quality["states"][reason]+=1
            quality["kept"]-=1
            quality["discarded"]+=1
    states=defaultdict(Counter)
    for r in a["rows"]:
        states[a["groups"][r["g"]]["section"]][a["states"][r["c"]]]+=1
    for p in phases[2:]:
        counts=states[p["name"]]
        p.update(states=counts,kept=sum(counts[k] for k in a["states"][:2]),
                 discarded=sum(counts[k] for k in a["states"][2:5]))
    for p in phases:
        if p["total"]!=p["kept"]+p["discarded"]+p["pending"] or p["states"] and sum(p["states"].values())!=p["total"]:
            raise ValueError("Stage accounting failed")
    e=a["experiments"]
    stats=a["summary"]
    stats.update(states=sum(states.values(),Counter()),kept=sum(p["kept"] for p in phases),
                 discarded=sum(p["discarded"] for p in phases),experiments=len(e),
                 ready=sum(x["ready"] for x in e),readyBatches=sum(x["count"] for x in e if x["ready"]),
                 new=sum(x["stage"]=="new" for x in e),joined=sum(x["stage"]!="new" and bool(x["extra"]) for x in e),
                 existingBatches=sum(x["extra"] for x in e if x["stage"]!="new"),singles=sum(x["seeds"]==1 for x in e))
    a["sparse"]=dict(sparse["summary"],quality=len(qv),extra=len(rv))
    if (stats["kept"]!=sum(x["count"] for x in e) or stats["ready"]!=a["sparse"]["main"]
            or stats["kept"]-stats["readyBatches"]!=a["sparse"]["kept"]
            or stats["experiments"]!=stats["ready"]+a["sparse"]["remaining"]):
        raise ValueError("Inconsistent final totals")


def prepare(out,data,decisions,initial=None,context=None):
    base=sp.freeze(out)
    a,q,m,qm,ledger=(sp.read(base/(name+".json")) for name in
                     ("archive","quality","archive_recipes","quality_recipes","archive_discarded"))
    if (a["scope"]!=sp.read(base/"stamp.json") or a["scope"]!=m["scope"] or a["scope"]!=ledger["scope"]
            or q["scope"]!=qm["scope"] or q["scope"]!=a["scope"]["quality"]
            or jobs.digest([a["rows"],m["groups"],a["qualityUpdates"]])!=a["scope"]["decisions"]):
        raise ValueError("Sparse base no longer matches the source manifests")
    sparse=report(data,decisions,a,q)
    if context is not None:
        round_stats(sparse,initial,context)
    recipes={c["id"]:c for c in m["groups"]}
    qc={c["id"]:c for c in qm["groups"]}
    for i,r in decisions.items():
        if i[0]=="q" and r["state"]==match.MOVE and r["target"] not in qc:
            c=recipes[r["target"]]
            qc[c["id"]]=dict(id=c["id"],source=c["source"],plan=c["plan"],prior=bool(c["stable"]),
                             rows=[],orders={},corrections={})
    rv=revise(recipes,"r",decisions,data["small"])
    qv=revise(qc,"q",decisions,data["small"])
    e,groups=recount(out,a,q,recipes,qc,data)
    retarget(a,e,rv,data["small"])
    update_stats(a,rv,qv,q,sparse)
    qm.update(groups=[c for c in qc.values() if c["rows"]],review="sparse.json",
              reassigned={str(n):r["target"] for n,r in qv.items() if r["state"]==match.MOVE})
    ready=[c for c in groups if c["ready"]]
    review=dict(version=VERSION,base=a["scope"]["decisions"],input=data["token"],
                verified=jobs.digest(decisions),quality=jobs.digest(qm["groups"]))
    if context is not None:
        review["context"]=context["token"]
    scope=dict(a["scope"],sparse=review,decisions=jobs.digest([a["rows"],groups,a["qualityUpdates"]]))
    qm.update(archiveScope=scope)
    a.update(scope=scope)
    sparse.update(scope=scope)
    ledger["rows"].extend(discarded_rows("r",rv,data))
    ledger.update(scope=scope,qualitySparse=discarded_rows("q",qv,data),review="sparse.json",
                  total=ledger["total"]+a["sparse"]["discarded"])
    if (ledger["total"]!=a["summary"]["discarded"] or
            sum(len(c["rows"]) for c in qm["groups"])!=a["phases"][1]["kept"] or
            len(ledger["rows"])!=sum(p["discarded"] for p in a["phases"][2:])):
        raise ValueError("Ledger or quality membership inconsistent")
    def manifest(entries):
        return dict(m,scope=scope,groups=entries,quality="quality_recipes_reviewed.json",
                    assets=archive.check_assets(out,entries),batches=sum(x["count"] for x in entries))
    return sparse,qm,(a,ledger,manifest(groups),manifest(ready))


def render(sparse):
    template=Path(__file__).with_suffix(".html").read_text("utf8")
    theme=Path(archive.__file__).with_suffix(".html").read_text("utf8").split("<style>",1)[1].split("</style>",1)[0]
    return template.replace("__STYLE__",theme).replace("__DATA__",jobs.canonical(sparse).replace("<","\\u003c"))


def run(out,workers):
    base=sp.freeze(out)
    current=sp.read(out/"archive.json")["scope"]
    stamp=sp.read(base/"stamp.json")
    if (current!=stamp and current.get("sparse",{}).get("base")!=stamp["decisions"]
            or sp.read(out/"quality.json")["scope"]!=stamp["quality"]):
        raise ValueError("The archive changed. Start a new review from the new snapshots.")
    match.run(out,workers)
    data,initial=verify.run(out,workers)
    decisions,context=recheck.run(out,workers,data,initial)
    sparse,qm,bundle=prepare(out,data,decisions,initial,context)
    page=render(sparse)
    sp.write(out/"sparse.json",jobs.canonical(sparse))
    sp.write(out/"sparse.html",page)
    sp.write(out/"quality_recipes_reviewed.json",jobs.canonical(qm))
    archive.publish(out,*bundle)
    print("Sparse",sparse["summary"]["statuses"],sparse["summary"]["families"],flush=True)


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--out",type=Path,default=jobs.DEFAULT_OUT)
    p.add_argument("--workers",type=int,default=5)
    args=p.parse_args()
    out=args.out.resolve()
    with closing(sqlite3.connect(out/"scan.lock",timeout=0)) as lock:
        lock.execute("BEGIN EXCLUSIVE")
        run(out,args.workers)
