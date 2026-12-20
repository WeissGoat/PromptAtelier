"""Review one-seed survivors after the multi-seed pass. No new match becomes a control."""
from collections import Counter, defaultdict
from contextlib import closing
from itertools import chain
from tempfile import TemporaryDirectory

from tools import legacy_compare_quality_splits as splits

q, rec, review, jobs = splits.q, splits.rec, splits.review, splits.jobs
VERSION = 1
INSUFFICIENT = "匹配实验样本不足"
RETAIN = "暂留"
DROP = "废弃异常"
MOVE = "归回保留"


def cohort(rows, exps, decisions):
    by_key = defaultdict(list)
    for n,r in sorted(decisions.items()):
        if r["state"]==review.KEEP:
            by_key[r["target"]].append(n)
    single,controls = {},{}
    for k,ids in by_key.items():
        if len({rows[n][3] for n in ids})==1:
            single[k]=ids
            continue
        # Freeze the original direct seeds only. Earlier reassignments and
        # corrections can never promote an experiment to the discard threshold.
        e = exps[k]
        controls[k] = [n for n in e["ids"] if decisions[n].get("target")==k
                       and decisions[n]["state"] in (review.KEEP,review.OLD)
                       and not decisions[n].get("note") and n not in e["overrides"]
                       and n not in e["orders"]]
    return single,controls


def scan(out,data,features,exps,decisions,single,controls):
    ids = sorted(n for group in single.values() for n in group)
    token = jobs.digest([VERSION,splits.VERSION,data["key"],review.MINIMUM,rec.VERSION,
                         splits.trial.QUALITY,single,controls,
                         [(k,exps[k]["source"],exps[k]["plan"]) for k in sorted(controls)],
                         [(n,features[n]["stamp"]) for n in chain(ids,chain.from_iterable(controls.values()))]])
    with closing(q.metadata(out,data)) as db, TemporaryDirectory(prefix="quality_single_") as tmp:
        engine = splits.Inspector(out,data,features,exps,decisions,db,rec.v2.CompareV2Store(root=tmp),
                                  controls=controls)
        records = splits.checkpoints(out/"quality"/"singles"/token,engine,ids,size=16,label="Single seed")
    # A single seed cannot settle ambiguity by voting across duplicate folders.
    return {n:r for i in ids for n,r in splits.choose(records,[i])}


def adjudicate(rows,features,exps,decisions,controls,picked):
    """Only direct, unique replays can join a recipe below the threshold."""
    updated = decisions.copy()
    eligible = {k:set(ids) for k,ids in controls.items()}
    seeds = {k:len({rows[n][3] for n in ids}) for k,ids in controls.items()}
    for n,result in picked.items():
        old = decisions[n]
        original = old["target"]
        if original in controls or old["state"]!=review.KEEP or features[n]["status"]!=q.NORMAL:
            raise ValueError(f"Not a retained single-seed row: {n}")
        info = dict(original=original,state=RETAIN,reason=splits.outcome(result))
        if "hold" in result:
            if "matches" in result:
                info.update(matches=result["matches"],reason="多个实验匹配")
            elif result["hold"]==splits.DIFFERENT:
                info["reason"]="已有配方不能还原"
            updated[n]=dict(old,single=info)
            continue

        key,proof = result["target"],result["proof"]
        evidence = result["evidence"]
        if (len(proof)!=2 or not eligible[key].issuperset(proof)
                or len({rows[i][3] for i in (n,*proof)})!=3
                or any(features[i]["status"]!=q.NORMAL or features[i]["profile"]!=features[n]["profile"]
                       or decisions[i].get("target")!=key for i in proof)
                or (evidence and rows[proof[0]][0]!=rows[n][0])):
            raise ValueError(f"Invalid controls for single-seed match: {n}")
        info.update(target=key,check=result["check"],evidence=evidence,seeds=seeds[key])
        if evidence and min(seeds[key],exps[key]["seeds"])<review.MINIMUM:
            info.update(reason=INSUFFICIENT,proof=proof)
            updated[n]=dict(old,single=info)
            continue
        info["state"]=DROP if evidence else MOVE
        decision = dict(state=splits.ANOMALY if evidence else review.KEEP,target=key,proof=proof,
                        rule="singleCorrection" if evidence else "singleDirect",single=info)
        if "split" in old:
            decision["split"]=old["split"]
        updated[n]=decision
    return updated


def refine(out,data,features,prior,exps,decisions,summary):
    rows=data["rows"]
    single,controls=cohort(rows,exps,decisions)
    picked=scan(out,data,features,exps,decisions,single,controls)
    if set(picked)!={n for group in single.values() for n in group}:
        raise ValueError("Incomplete single-seed review")
    updated=adjudicate(rows,features,exps,decisions,controls,picked)
    notes=[updated[n]["single"] for n in picked]
    outcomes=Counter(x["state"] for x in notes)
    states=Counter(r["state"] for r in updated.values())
    active={r["target"] for r in updated.values() if r["state"]==review.KEEP}
    stats=dict(groups=len(single),batches=len(picked),fromSplit=sum(any("split" in decisions[n] for n in ids)
               for ids in single.values()),compared=len(controls),outcomes=outcomes,
               reasons=Counter(x["reason"] for x in notes),
               targets=len({x["target"] for x in notes if x["state"]!=RETAIN}),
               moved=outcomes[MOVE],dropped=outcomes[DROP],retained=outcomes[RETAIN],
               movedSmall=sum(x["state"]==MOVE and x["seeds"]<review.MINIMUM for x in notes),
               remaining=len(set(single)&active),previous=summary["discarded"])
    if (states[review.KEEP]!=summary["states"][review.KEEP]-stats["dropped"] or
            states[splits.ANOMALY]!=summary["states"][splits.ANOMALY]+stats["dropped"] or
            len(active)!=summary["active"]-len(single)+stats["remaining"]):
        raise ValueError("Single-seed counts disagree")
    totals=dict(summary,states=states,singleReview=stats,active=len(active),
                discarded=summary["discarded"]+stats["dropped"])
    print("Single-seed review",stats,flush=True)
    return data,features,prior,exps,updated,totals
