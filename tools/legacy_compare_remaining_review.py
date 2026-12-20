"""Recheck sparse archive recipes against independently reproduced historical controls."""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

from tools import legacy_compare_remaining_recipes as fit
from tools import legacy_compare_quality_splits as splits

rem, rec, trial, jobs = fit.rem, fit.rec, fit.trial, fit.jobs
MINIMUM = trial.cleanup.MINIMUM
VERSION = 2
DISCARDED = (fit.OLD,fit.SHARED,splits.ANOMALY)
ACCEPTED = (fit.KEEP,fit.CORRECTED)


class Inspector(splits.Inspector):
    """Limit the search to candidates that can satisfy the witness checks."""
    defer_corrections=True
    def __init__(self,*args,**kwargs):
        super().__init__(*args,**kwargs)
        self.shapes=defaultdict(set)
        for key,profile,shape in self.peers:
            self.shapes[profile,shape].add(key)

    def profile(self,n):
        return self.features[n]["profile"]

    def choices(self,n):
        p=self.profile(n)
        keys=self.shapes[p,self.features[n]["shape"]] | self.active[self.rows[n][0]]
        return {k:self.targets[p][k] for k in sorted(keys) if k in self.targets[p]}

    def read(self,n):
        items=[rec.image(m,self.out/"recipe_cache")[0] for m in self.raw(n)]
        return tuple(tuple(rec.words(m[key]) for m in items) for key in ("prompt","negative"))

    def correct(self,n,*args):
        # The 225-token pass was only reconstructed for the old NAI 3 workflow.
        if self.features[n]["model"]==rec.LEGACY:
            return splits.correction(*args)
        original,prediction,target,sample,src,j=args
        return rec.override_evidence(sample,0,src,j,original,prediction,target)


def cohort(rows,exps,decisions,minimum):
    controls,subjects={},{}
    for k,e in exps.items():
        retained=[n for n in e["ids"] if decisions[n].get("target")==k
                  and decisions[n]["state"] in ACCEPTED and not decisions[n].get("rule")]
        normal=[n for n in e["ids"] if decisions[n].get("target")==k
                and decisions[n]["state"] in (fit.KEEP,fit.OLD) and not decisions[n].get("rule")
                and not decisions[n].get("note") and n not in e["orders"] and n not in e["overrides"]]
        if len({rows[n][3] for n in normal})>=minimum:
            controls[k]=normal
        if e["stage"]!="new" or not retained:
            continue
        count=len({rows[n][3] for n in retained})
        if (minimum==MINIMUM and 2<=count and e["seeds"]<minimum) or (minimum==2 and count==1):
            subjects[k]=retained
        elif minimum==MINIMUM and k in controls:
            corrected=[n for n in retained if n in e["overrides"]]
            if corrected:
                subjects[k]=corrected
    return controls,subjects


def decide(n,old,result,rows,features,exps,controls,counts,stage):
    note=dict(original=old["target"],reason=splits.outcome(result),stage=stage)
    if "hold" in result:
        if "matches" in result:
            note["matches"]=result["matches"]
        return dict(old,review=note)
    k=result["target"]
    proof=result["proof"]
    evidence=result["evidence"]
    if (k not in controls or len(proof)!=2 or any(i not in controls[k] for i in proof)
            or len({rows[i][3] for i in [n,*proof]})!=3
            or any(features[i]["profile"]!=features[n]["profile"] for i in proof)
            or (evidence and rows[n][0]!=rows[proof[0]][0])):
        raise ValueError(f"Missing independent controls for {n}")
    note.update(target=k,proof=proof,check=result["check"],evidence=evidence,
                seeds=counts[k],common=result.get("common",False))
    if evidence and counts[k]<MINIMUM:
        return dict(old,review=dict(note,reason="目标实验正常样本不足"))
    if not evidence and k==old["target"]:
        return dict(old,review=note)
    return dict(state=splits.ANOMALY if evidence else fit.KEEP,rule="correction" if evidence else "direct",
                target=k,review=note)


def review(out,data,features,exps,decisions,minimum):
    stage="多 seed" if minimum==MINIMUM else "单 seed"
    controls,subjects=cohort(data["rows"],exps,decisions,minimum)
    counts={k:len({data["rows"][n][3] for n in ids}) for k,ids in controls.items()}
    ids=sorted(n for group in subjects.values() for n in group)
    keys=set(controls)|set(subjects)
    token=jobs.digest([VERSION,fit.VERSION,splits.VERSION,rec.VERSION,data["token"],minimum,
                       subjects,controls,[(k,exps[k]["source"],exps[k]["plan"]) for k in sorted(keys)],
                       [(n,features[n]["stamp"]) for n in sorted(set(ids).union(*controls.values()))]])
    print("Check",stage,len(controls),"targets",len(subjects),"subjects",len(ids),"batches",flush=True)
    plans={k:dict(exps[k],plan=trial.small.plans(exps[k],out/"recipe_assets")) for k in controls}
    with closing(rem.source.metadata(out,data)) as db, TemporaryDirectory(prefix="archive_check_") as tmp:
        engine=Inspector(out,data,features,plans,decisions,db,rec.v2.CompareV2Store(root=tmp),controls=controls)
        records=splits.checkpoints(out/rem.source.BUCKET/"review"/token,engine,ids,label=stage)
    frozen={k:set(group) for k,group in controls.items()}
    updated=decisions.copy()
    tally=Counter()
    for group in subjects.values():
        subsets=[group] if minimum==MINIMUM else [[n] for n in group]
        for subset in subsets:
            for n,result in splits.choose(records,subset):
                r=decide(n,decisions[n],result,data["rows"],features,exps,frozen,counts,stage)
                if r.get("rule")=="direct" and exps[r["target"]]["stage"]=="stable":
                    # Apply the same old-experiment threshold as the first pass.
                    if exps[r["target"]]["priorSeeds"]>=MINIMUM:
                        r.update(state=fit.OLD,seeds=exps[r["target"]]["priorSeeds"])
                updated[n]=r
                tally[r.get("rule","held")]+=1
    stats=dict(subjects=len(subjects),controls=len(controls),batches=len(ids),outcomes=tally)
    print(stage,stats,flush=True)
    return updated,stats


def run(out,workers,partial=False):
    data,features,catalog,exps,decisions,samples=fit.run(out,workers,partial)
    for f in features.values():
        f.setdefault("checks",{})
        f.setdefault("missing",[])
    for k,e in exps.items():
        e["priorSeeds"]=catalog.get(k,{}).get("seeds",0)
    decisions,multi=review(out,data,features,exps,decisions,MINIMUM)
    decisions,single=review(out,data,features,exps,decisions,2)
    tally=Counter(r["state"] for r in decisions.values())
    print("Reviewed",tally,flush=True)
    return data,features,catalog,exps,decisions,dict(samples=samples,multi=multi,single=single,states=tally)


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out",type=Path,default=jobs.DEFAULT_OUT)
    parser.add_argument("--workers",type=int,default=4)
    parser.add_argument("--partial",action="store_true")
    args=parser.parse_args()
    run(args.out.resolve(),args.workers,args.partial)
