"""Test whole-group consolidation in the historical catalogue, never single-link chaining."""
from __future__ import annotations

import argparse
from collections import Counter,defaultdict
from itertools import combinations
from pathlib import Path
from tools import legacy_compare_final_verify as verify

audit,jobs,sp,rec,trial,rc,match=verify.audit,verify.jobs,verify.sp,verify.rec,verify.trial,verify.rc,verify.match
read,save=verify.read,verify.save
VERSION=1
LARGE=10


def fingerprint(e):
    # Compare the runnable instructions without display names or historical column labels.
    variants=[{a:b for a,b in v.items() if a not in ("id","order","name")} for v in e["plan"]]
    src=e["source"]
    return jobs.digest([e["artist"],e["model"],variants[src],sorted(jobs.canonical(v) for j,v in enumerate(variants) if j!=src)])


def indexed_pairs(entries):
    """Align complete parameter and negative changes. Optionally isolate one repeated positive word."""
    exact=defaultdict(set)
    partial=defaultdict(set)
    for k,(profile,signatures) in entries.items():
        for sig in signatures:
            exact[profile,tuple(sorted(sig))].add(k)
            effects=rc.context.by_word(sig)
            base=profile,tuple(t[:2] for t in sig)
            partial[base,effects].add((k,None))
            for term in effects:
                partial[base,effects-{term}].add((k,term[0]))
    pairs=set()
    for keys in exact.values():
        pairs.update(combinations(sorted(keys),2))
    equal=len(pairs)
    for bucket in partial.values():
        parents={k for k,w in bucket if w is None}
        words=defaultdict(set)
        for k,w in bucket:
            if w is not None:
                words[w].add(k)
        for group in words.values():
            pairs.update(combinations(sorted(group),2))
            pairs.update(tuple(sorted((a,b))) for a in parents for b in group if a!=b)
    return sorted(pairs),equal


def reordered(f,order):
    return {attr:[f[attr][j] for j in order] for attr in ("p","n","params")}


def same_op(left,right,source,repeat):
    p,n=left["p"],left["n"]
    x,y=right["p"],right["n"]
    if repeat:
        return (match.edits(p,n)[len(p)-1:]==match.edits(x,y)[len(x)-1:]
                and bool(rc.rules.repeated(p,x,source)))
    return match.edits(p,n)==match.edits(x,y) or match.movement(p,n)==match.movement(x,y)


def evaluate(src,target,examples,features,items,plans):
    """Only a single fixed column permutation can move a group. No per-row recipes."""
    k=target["id"]
    s=target["source"]
    plan=plans[k]
    def options(i):
        f=features[i]
        sig=match.signature(f)
        for other,refs in examples[k].items():
            repeated=rc.rules.duplicate_projection(sig,other)
            mappings=[tuple(range(len(sig)))] if repeated else match.alignments(sig,other)
            for order in mappings:
                src_col=order[s]
                p,n=rc.apply_plan(target,f["p"][src_col],f["n"][src_col])
                if not rc.active(target,p,n):
                    continue
                aligned=reordered(f,order)
                if any(match.tokens(a)!=match.tokens(b) for a,b in zip(p+n,aligned["p"]+aligned["n"],strict=True)):
                    continue
                seeds={items[i]["s"]}
                for j in refs:
                    if items[j]["s"] in seeds:
                        continue
                    if same_op(aligned,features[j],s,repeated):
                        seeds.add(items[j]["s"])
                    if len(seeds)>=(3 if repeated else 2):
                        yield order
                        break
    allowed=None
    for i in src["rows"]:
        if i not in features:
            features[i]=reordered(sp.feature(i,items[i],src["artist"],src["model"]),verify.ordered(items[i]))
        orders=set(options(i))
        allowed=orders if allowed is None else allowed&orders
        if not allowed:
            return "不可逐批还原",None
    if len(allowed)!=1:
        return "列对应不唯一",None
    order=next(iter(allowed))
    for i in src["rows"]:
        x=items[i]
        mapping=verify.ordered(x)
        if verify.replay(i,dict(x,corrections=[]),plan,s,[mapping[j] for j in order]):
            return "完整请求不一致",None
    return "全部还原",list(order)


def resolve(nodes,arcs,rank):
    # A component is safe only when one recipe explains every member directly.
    neighbors=defaultdict(set)
    for a,b in arcs:
        neighbors[a].add(b)
        neighbors[b].add(a)
    seen=set()
    decisions={}
    conflicts=[]
    for k in sorted(nodes):
        if k in seen or not neighbors[k]:
            continue
        component=set()
        todo=[k]
        while todo:
            j=todo.pop()
            if j in component:
                continue
            component.add(j)
            todo.extend(neighbors[j]-component)
        seen.update(component)
        targets=[b for b in component if all(a==b or (a,b) in arcs for a in component)]
        if not targets:
            conflicts.append(sorted(component))
            continue
        b=min(targets,key=rank)
        for a in sorted(component-{b}):
            decisions[a]=dict(target=b,order=arcs[a,b])
    return decisions,conflicts


def apply(groups,items,decisions):
    moved=defaultdict(list)
    for k,d in decisions.items():
        t=d["target"]
        if t in decisions or groups[k]["ready"]!=groups[t]["ready"]:
            raise ValueError("Overlapping or cross-tier consolidation")
        src=groups.pop(k)
        dst=groups[t]
        for i in src["rows"]:
            x=items[i]
            prev=verify.ordered(x)
            x["order"]=[prev[j] for j in d["order"]]
            x.pop("corrections",None)
            dst["rows"].append(i)
        moved[t].append(k)
        dst["count"]=len(dst["rows"])
    for t,keys in moved.items():
        g=groups[t]
        g.setdefault("merged",[]).extend(keys)
        g["directSeeds"]=len({items[i]["s"] for i in g["rows"] if items[i]["direct"]})
        g["ready"]=g["ready"] or g["directSeeds"]>=match.MINIMUM
    return moved


def integrate(out,scope,groups,items,moves):
    moved=apply(groups,items,moves)
    promoted=[]
    for k in moved:
        g=groups[k]
        g["seeds"]=g["directSeeds"]
        if g["ready"]:
            promoted.append(k)
    queues={}
    archive=read(out/"archive.json")
    upgrades={x["n"] for x in archive["qualityUpdates"]}
    for prefix in "qrs":
        d=read(out/"final"/(prefix+".json"))
        if d["base"]!=scope:
            raise ValueError("Invalid pending checkpoint")
        results=d["rows"]
        queues[prefix]=results
        if prefix!="s":
            doc=archive if prefix=="r" else read(out/"quality.json")
            batch=audit.queue(prefix,doc,upgrades)
            if batch.keys()!=results.keys():
                raise ValueError("Pending set changed")
        for i,r in results.items():
            if i in items:
                raise ValueError(f"Previously assigned pending row {i}")
            if r.get("state")!=match.MOVE:
                continue
            x=dict(r["item"]) if prefix=="s" else batch[i]
            if prefix!="s":
                x.pop("urls")
                x.pop("reason")
            if r.get("artistProof"):
                x["inferred"]=r["artistProof"]
            x.update(direct=False,order=r["order"])
            g=groups[r["target"]]
            if not g["ready"] or r.get("evidence"):
                raise ValueError("A new assignment must have a direct main recipe")
            g["rows"].append(i)
            g["count"]+=1
            items[i]=x
    if sum(map(len,queues.values()))!=archive["summary"]["pending"]:
        raise ValueError("Incomplete queue")
    return queues,sorted(promoted)


def run(out,workers):
    scope,groups,items=verify.base(out)
    data=sp.inputs(out)
    features={}
    examples=defaultdict(lambda:defaultdict(list))
    owners={i:k for k,g in groups.items() for i in g["rows"]}
    for i,f in sp.read_features(sp.index(out,data,workers)):
        if i not in owners:
            continue
        k=owners[i]
        if k!=data["small"].get(i,data["controls"].get(i))["k"]:
            continue
        x=items[i]
        f=features[i]=reordered(f,verify.ordered(x))
        if x["direct"]:
            examples[k][match.signature(f)].append(i)
    sp.start(out)
    plans={k:trial.small.plans(g,out/"recipe_assets") for k,g in groups.items()}
    for k,g in groups.items():
        if examples[k]:
            continue
        for i in g["rows"]:
            if items[i]["direct"]:
                f=features[i]=reordered(sp.feature(i,items[i],g["artist"],g["model"]),verify.ordered(items[i]))
                examples[k][match.signature(f)].append(i)
    report=dict(base=scope,version=VERSION)
    dependency=None
    for ready,stage in ((False,"small"),(True,"main")):
        if ready:
            queues,promoted=integrate(out,scope,groups,items,report["small"]["merged"])
            dependency=jobs.digest([report["small"]["merged"],queues])
            report.update(promoted=promoted,dependency=dependency)
            for k in promoted:
                examples[k].clear()
                for i in groups[k]["rows"]:
                    x=items[i]
                    if not x["direct"]:
                        continue
                    f=features[i]=reordered(sp.feature(i,x,groups[k]["artist"],groups[k]["model"]),verify.ordered(x))
                    examples[k][match.signature(f)].append(i)
        tier={k:g for k,g in groups.items() if g["ready"]==ready}
        large={k for k,g in tier.items() if g["seeds"]>=LARGE}
        entries={k:((g["artist"],g["model"]),examples[k]) for k,g in tier.items()}
        pairs,equal=indexed_pairs(entries)
        print(stage,len(tier),"groups",len(large),"large",len(pairs),"candidate pairs",equal,"exact",flush=True)
        plans_by_hash=defaultdict(list)
        for k,g in tier.items():
            plans_by_hash[fingerprint(g)].append(k)
        repeated=[v for v in plans_by_hash.values() if len(v)>1]
        if ready:
            # The variant may be identical while the original Vibe or base conditions differ.
            also={p for v in repeated for p in combinations(sorted(v),2)}
            pairs=sorted(set(pairs)|also)
        arcs={}
        counts=Counter()
        records=[]
        path=out/"final"/"pairs"
        path.mkdir(exist_ok=True)
        rank=lambda k:(-tier[k]["seeds"],-tier[k]["count"],k)
        pairs.sort(key=lambda pair:(min(rank(k) for k in pair),pair))
        for j in range(0,len(pairs),64):
            batch=pairs[j:j+64]
            token=jobs.digest([scope,VERSION,rec.VERSION,rc.rules.VERSION,stage,batch])
            if ready:
                token=jobs.digest([token,dependency])
            file=path/(token+".json")
            if not file.exists():
                result=[]
                for a,b in batch:
                    for x,y in ((a,b),(b,a)):
                        label,order=evaluate(tier[x],tier[y],examples,features,items,plans)
                        result.append([x,y,label,order])
                save(file,result)
            for a,b,label,order in read(file):
                counts[label]+=1
                if order is not None:
                    arcs[a,b]=order
                records.append([a,b,label,order])
            if j%640==0:
                print(stage,j,counts,flush=True)
        moves,conflicts=resolve(tier,arcs,rank)
        result=dict(groups=len(tier),large=len(large),pairs=len(pairs),equal=equal,tests=counts,merged=moves,
                    affected=sum(tier[k]["count"] for k in moves),mergedLarge=len(large&moves.keys()),
                    conflicts=conflicts,identical=repeated,unproven=[k for k in tier if not examples[k]])
        report[stage]=result
        print(stage,"merged",len(moves),"batches",result["affected"],"conflicts",len(conflicts),
              "same instructions",len(repeated),"missing direct",len(result["unproven"]),flush=True)
        save(out/"final"/(stage+"_tests.json"),dict(base=scope,checks=records))
        if ready:
            save(out/"final"/"merge.json",report)
    return report


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out",type=Path,default=jobs.DEFAULT_OUT)
    parser.add_argument("--workers",type=int,default=3)
    args=parser.parse_args()
    run(args.out.resolve(),args.workers)
