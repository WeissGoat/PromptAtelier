"""Re-evaluate every remaining sparse assignment against independently observed main recipes."""
from __future__ import annotations

import argparse
from collections import Counter
from concurrent.futures import ProcessPoolExecutor,as_completed
from functools import lru_cache
from pathlib import Path

from tools import legacy_compare_sparse_context as context
from tools import legacy_compare_sparse_rules as rules
from tools import legacy_compare_sparse_verify as verify

match,sp,rec,trial,jobs=verify.match,verify.sp,verify.rec,verify.trial,verify.jobs
VERSION=2
AUDIT_VERSION=1


def apply_plan(e,source,negative):
    return ([rec.v2.apply_tag_diff(source,v.get("promptDiff")) for v in e["plan"]],
            [rec.v2.apply_tag_diff(negative,v.get("negativeDiff")) for v in e["plan"]])


def active(e,p,n):
    s=e["source"]
    return all(not v.get(key) or match.tokens(seq[j])!=match.tokens(seq[s])
               for j,v in enumerate(e["plan"]) for key,seq in (("promptDiff",p),("negativeDiff",n)))


def classify(hits,prior,common):
    """A shared exclusion needs the same observed defect for every corroborated alternative."""
    if not hits:
        return
    if prior.get("matches") and not {h["target"] for h in hits}>=set(prior["matches"]):
        return
    result=match.decision(hits,match.AMBIGUOUS)
    if (result["state"]==match.HOLD and len(hits)>1 and common and
            all(h["evidence"] and h["seeds"]>=match.MINIMUM for h in hits)):
        result=dict(state=match.DISCARD,reason=rules.COMMON,alternatives=hits,
                    matches=[h["target"] for h in hits],common=sorted(common))
    if result["state"]==match.HOLD:
        return
    if result.get("repeat"):
        result["reason"]=rules.REPEATED
    return result


def signature(row):
    samples=row[0]
    return dict(p=[a["prompt"] for a,b,c in samples],n=[a["negative"] for a,b,c in samples],params=row[1])


def load_images(i,x):
    raw=sp.metadata(i,x)
    images=[rec.image(m,sp.cache) for m in raw]
    params=sp.vectors([jobs.sample_from_metadata(Path("."),m).params for m in raw])
    return images,params


class Inspector:
    def __init__(self,out,experiments,book,controls):
        self.book=book
        self.controls=controls
        self.main={k:dict(e,plan=trial.small.plans(e,out/"recipe_assets"))
                   for k,e in experiments.items() if e["ready"]}
        self.reference=lru_cache(maxsize=512)(self._reference)
        self.forms={}

    def _reference(self,i):
        x=self.controls[i]
        images,params=load_images(i,x)
        e=self.main[x["k"]]
        if rec.validate(sp.store,images,e["plan"],e["source"]):
            return
        raw=signature((images,params))
        return raw,match.signature(raw),jobs.digest(match.edits(raw["p"],raw["n"]))

    def repeated_proof(self,item,k,sig,p,n):
        s=self.main[k]["source"]
        pairs=[]
        for other,h in sorted(self.book.repeats[k]):
            if not rules.duplicate_projection(sig,other):
                continue
            answer=self.book.proof(item,k,other,h)
            if not answer:
                continue
            pair,between=answer
            groups={self.book.sequence[i][1] for i in pair}
            if item["g"] not in groups:
                # A cross-task repeat needs support in two independent
                # historical groups, not just two seeds of one other task.
                sources=self.book.traces[k,other,h]
                alt=next((i for g,seq in sources.items() if g!=self.book.sequence[pair[0]][1]
                          for _,i,seed,old in seq if not old and seed not in
                          (item["s"],self.book.sequence[pair[0]][3])),None)
                if not alt:
                    continue
                pair=[pair[0],alt]
            pairs.append((not between,item["g"] not in groups,pair,other,h))
        for unbracketed,_,pair,other,h in sorted(pairs):
            words=set()
            for i in pair:
                ref=self.reference(i)
                if not ref or ref[1:]!=(other,h):
                    break
                if match.edits(p,n)[len(p)-1:]!=match.edits(ref[0]["p"],ref[0]["n"])[len(p)-1:]:
                    break
                if not (word:=rules.repeated(p,ref[0]["p"],s)):
                    break
                words.add(word)
            else:
                if len(words)==1:
                    return pair,words.pop(),not unbracketed

    def inspect(self,i,item,e,f,old):
        sig=match.signature(f)
        identity=tuple(range(len(sig)))
        choices=self.book.choices(item,e,sig)
        if not choices:
            return None,"no_profile"
        result=[]
        overlap=None
        seen=set()
        incomplete=False
        direct_unproven=False
        @lru_cache(None)
        def predict(source,key,field):
            return rec.v2.apply_tag_diff(f[field][source],self.forms[key])
        @lru_cache(None)
        def apply(k,source):
            def column(v,field):
                rule=v.get("promptDiff" if field=="p" else "negativeDiff")
                if not rule:
                    return f[field][source]
                key=str(rule)
                self.forms[key]=rule
                return predict(source,key,field)
            plan=self.main[k]["plan"]
            return [column(v,"p") for v in plan],[column(v,"n") for v in plan]
        for k,order in choices:
            if k in seen:
                continue
            main=self.main[k]
            s=main["source"]
            p,n=apply(k,order[s])
            if any(match.tokens(n[j])!=match.tokens(f["n"][z]) for j,z in enumerate(order)):
                continue
            if not active(main,p,n):
                continue
            actual=[f["p"][z] for z in order]
            bad=[j for j in identity if match.tokens(p[j])!=match.tokens(actual[j])]
            legacy=main["model"]==rec.LEGACY
            if bad and (order!=identity or main["seeds"]<match.MINIMUM):
                continue
            restored=None
            repeat=None
            evidence={}
            proposed=match.signature(dict(f,p=p,n=n)) if bad else tuple(sig[z] for z in order)
            local=self.book.deltas.get((k,item["g"]),())
            proof=None
            if not bad or proposed in local:
                proof=self.book.proof(item,k,proposed,jobs.digest(match.edits(p,n)),local=bool(bad))
            if not bad and not proof and order==identity:
                x=self.repeated_proof(item,k,proposed,p,n)
                if x:
                    proof=(x[0],x[2])
                    repeat=x[1]
            if not bad and not proof:
                direct_unproven=True
                continue
            if bad and not proof and legacy:
                restored=rules.restore_source(actual[s],p,actual)
                if restored:
                    p,n=apply_plan(main,restored[0],n[s])
                    if not active(main,p,n) or any(match.tokens(a)!=match.tokens(b)
                            for j,(a,b) in enumerate(zip(p,actual,strict=True)) if j!=s):
                        continue
                    proposed=match.signature(dict(f,p=p,n=n))
                    proof=self.book.proof(item,k,proposed,jobs.digest(match.edits(p,n)),bracket=True)
                    evidence[s]=restored[1]
            if not proof:
                continue
            pair,between=proof
            if bad and not restored:
                for j in bad:
                    info=rules.explain(item,order,s,j,p[j],actual[j],p[s],legacy,between)
                    if not info:
                        break
                    evidence[j]=info
                if len(evidence)!=len(bad):
                    continue
            if not self.check(i,item,f,k,order,p,n,evidence,pair,repeat,restored):
                incomplete=True
                continue
            common=set().union(*(rules.residuals(j,p[j],actual[j]) for j in evidence))
            overlap=common if overlap is None else overlap&common
            request=jobs.digest([[(match.tokens(p[j]),match.tokens(n[j])) for j in map(order.index,identity)],
                                  sorted(order[j] for j in evidence)])
            hit=dict(target=k,seeds=main["seeds"],order=list(order),evidence=evidence,proof=pair,
                     request=request,between=between)
            if repeat:
                hit["repeat"]=repeat
            if restored:
                hit["restored"]=True
            if redundant:=[z for z in pair if z not in self.book.active]:
                hit["redundantProof"]=redundant
            result.append(hit)
            seen.add(k)
        if result:
            decision=classify(result,old,overlap)
            if decision and not (direct_unproven and decision["state"]==match.DISCARD):
                return dict(verify.apply_policy(decision,self.main),context=True), "verified"
            return None,"ambiguous"
        return None,"request" if incomplete else "proof" if direct_unproven else "unexplained"

    def check(self,i,item,f,k,order,p,n,evidence,pair,repeat,restored):
        """Verify changes against original metadata, including both reference requests."""
        main=self.main[k]
        plan,s=main["plan"],main["source"]
        if len({item["s"],*(self.controls[r]["s"] for r in pair)})!=3:
            return False
        images,params=load_images(i,item)
        if signature((images,params))!=f:
            raise ValueError(f"Stale historical metadata {i}")
        row=[images[j] for j in order]
        if restored:
            template,raw,extra=row[s]
            raw=dict(raw,prompt=restored[0])
            row[s]=(dict(template,prompt=restored[0],raw_parameters=raw),raw,extra)
        proposed=apply_plan(main,row[s][0]["prompt"],row[s][0]["negative"])
        if (p,n)!=proposed or not active(main,p,n):
            return False
        cells={plan[j]["id"]:dict(cellOverride=dict(prompt=row[j][0]["prompt"])) for j in evidence if j!=s}
        if rec.validate(sp.store,row,plan,s,cells):
            return False
        sig=match.signature(dict(p=p,n=n,params=[params[j] for j in order]))
        digest=jobs.digest(match.edits(p,n))
        for r in pair:
            ref=self.reference(r)
            if not ref or self.controls[r]["k"]!=k:
                return False
            if repeat:
                if evidence or not rules.duplicate_projection(sig,ref[1]) or rules.repeated(p,ref[0]["p"],s)!=repeat:
                    return False
            elif ref[1:]!=(sig,digest):
                return False
        return True


def initialize(out,experiments,records,controls):
    global inspector
    sp.start(out)
    book=context.Book(experiments,records)
    inspector=Inspector(out,experiments,book,controls)


def chunk(task):
    path,subjects=task
    rows={}
    for i,item,e,f,old in subjects:
        changed,reason=inspector.inspect(i,item,e,f,old)
        rows[i]=dict(change=changed,reason=reason)
    sp.write(path,jobs.canonical(rows))
    return Counter(d["change"]["state"] for d in rows.values() if d["change"])


def audit_chunk(task):
    path,rows,assets=task
    counts={}
    for i,item,decision,targets in rows:
        observations=sp.load(i,item)
        shared=None
        for hit,controls,main in targets:
            for ref,x in controls:
                if (x["k"]!=hit["target"] or bool(x.get("redundant"))!=(ref in hit.get("redundantProof",[]))):
                    raise ValueError(f"Control assignment changed for {i}")
            detail,residuals=verify.verify_hit(i,item,observations,hit,controls,main,decision["state"],assets,context=True)
            shared=residuals if shared is None else shared&residuals
            if detail:
                counts[i]=detail
        if decision.get("common") and jobs.canonical(sorted(shared))!=jobs.canonical(decision["common"]):
            raise ValueError(f"Residual not common to all candidates {i}")
    sp.write(path,jobs.canonical(dict(ids=[r[0] for r in rows],counts=counts)))


def audit(out,workers,data,extra,changes,token):
    controls=data["controls"]|extra["controls"]
    root=out/"sparse"/"context"/"verified"/token
    root.mkdir(parents=True,exist_ok=True)
    jobs_to_run=[]
    files=[]
    ids=sorted(changes)
    for start in range(0,len(ids),32):
        rows=[]
        for i in ids[start:start+32]:
            d=changes[i]
            targets=[(h,[(ref,controls[ref]) for ref in h["proof"]],data["experiments"][h["target"]])
                     for h in d.get("alternatives",[d])]
            rows.append((i,data["small"][i],d,targets))
        path=root/(jobs.digest([AUDIT_VERSION,rows])+".json")
        files.append(path)
        if not path.exists() or sp.read(path)["ids"]!=ids[start:start+32]:
            jobs_to_run.append((path,rows,out/"recipe_assets"))
    print("Independent verification",len(ids),"changes",len(jobs_to_run),"chunks pending",flush=True)
    if jobs_to_run:
        with ProcessPoolExecutor(max_workers=workers,initializer=sp.start,initargs=(out,)) as pool:
            for task in as_completed([pool.submit(audit_chunk,t) for t in jobs_to_run]):
                task.result()
    for path in files:
        for i,counts in sp.read(path)["counts"].items():
            changes[i]["repeatCounts"]=counts


def run(out,workers,data,initial):
    selected={i:r for i,r in initial.items() if r["state"]==match.HOLD}
    extra=context.inventory(out,data)
    records=context.records(out,data,extra,workers)
    token=jobs.digest([VERSION,context.VERSION,rules.VERSION,match.VERSION,context.secondary.VERSION,
                       rec.VERSION,data["token"],jobs.digest(initial),jobs.digest(records)])
    directory=out/"sparse"/"context"/"checks"/token
    directory.mkdir(parents=True,exist_ok=True)
    files=[]
    tasks=[]
    ids=sorted(selected)
    for n in range(0,len(ids),64):
        part=ids[n:n+64]
        path=directory/(jobs.digest(part)+".json")
        if not path.exists():
            tasks.append((path,part))
        files.append(path)
    print("Detailed review",len(selected),"rows,",len(tasks),"chunks pending",flush=True)
    if tasks:
        features=dict(sp.read_features(sp.index(out,data,workers)))
        exps=data["experiments"]
        controls={i:{key:x[key] for key in ("k","s","pos","urls") if key in x and (key!="urls" or i[0]=="s")}
                  for i,x in (data["controls"]|extra["controls"]).items()}
        plans={k:v for k,v in exps.items() if v["ready"]}
        with ProcessPoolExecutor(max_workers=workers,initializer=initialize,
                                 initargs=(out,plans,records,controls)) as pool:
            futures=[]
            for path,part in tasks:
                group=[(i,data["small"][i],exps[data["small"][i]["k"]],features[i],initial[i]) for i in part]
                futures.append(pool.submit(chunk,(path,group)))
            for j,future in enumerate(as_completed(futures),1):
                future.result()
                if j%50==0:
                    print("Verified",j,"/",len(tasks),flush=True)
    results={i:r for path in files for i,r in sp.read(path).items()}
    if results.keys()!=selected.keys():
        raise ValueError("Incomplete detailed review")
    changes={i:r["change"] for i,r in results.items() if r["change"]}
    audit(out,workers,data,extra,changes,token)
    summary=dict(token=token,prior=jobs.digest(initial),controls=sum(len(x[-1]) for x in records),
                 checked=len(selected),outcomes=Counter(r["reason"] for r in results.values()),
                 changes=Counter(r["state"] for r in changes.values()))
    sp.write(out/"sparse"/"context"/"result.json",jobs.canonical(dict(summary=summary,rows=changes)))
    print("Rechecked",summary,flush=True)
    return initial|changes,summary


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--out",type=Path,default=jobs.DEFAULT_OUT)
    p.add_argument("--workers",type=int,default=5)
    args=p.parse_args()
    out=args.out.resolve()
    data=sp.inputs(out)
    prior=sp.read(out/"sparse"/"verified.json")
    if data["token"]!=prior["token"]:
        raise ValueError("Rebuild the preliminary review")
    run(out,args.workers,data,prior["rows"])
