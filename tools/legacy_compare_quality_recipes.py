"""Fit and verify only on intact quality-block batches. Never train on length corrections."""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor, as_completed
from pathlib import Path
import time

from tools import legacy_compare_quality_match as match

q,rec,trial,jobs = match.q,match.rec,match.trial,match.jobs
VERSION = 1
MINIMUM = trial.cleanup.MINIMUM


def validate(rows, plan, source, ids, info, slots):
    passed, overrides = [], {}
    for n in ids:
        row = rows[n]
        errors = rec.validate(match.store,row,plan,source)
        if errors:
            folder,files = info[n]
            urls = [(Path(folder)/name).as_uri() for name in files]
            entries = rec.history_cells(dict(slots=slots,samples=[dict(images=urls)]),0,row,plan,source,errors)
            if len(entries)!=len(errors):
                continue
            cells = {str(e["slot"]):{"cellOverride":e["cellOverride"]} for e in entries}
            if rec.validate(match.store,row,plan,source,cells):
                continue
            overrides[n] = [[e["slot"],e["reason"]] for e in entries]
        passed.append(n)
    return passed, overrides


def propose(rows, ids, slots, artist):
    """Rank by fit on a small grid, then check every batch against the chosen recipe."""
    test = [rows[ids[i]] for i in sorted(jobs.sample_indices(len(ids),7))]
    choices = []
    for src in range(len(slots)):
        plan,misses = rec.propose(test,slots,src,Path(match.temp.name))
        for j,v in enumerate(plan):
            if src==j:
                continue
            pairs = [(r[src][0]["prompt"],r[j][0]["prompt"]) for r in test]
            better = rec.style_rule(pairs,v.get("promptDiff"),trial.edges(artist))
            if better:
                v["promptDiff"]=better[0]
        if any(v.get("vibeOverride",{}).get("paths") for v in plan):
            raise ValueError("Unexpected embedded reference change")
        errors = [rec.validate(match.store,r,plan,src) for r in test]
        score = sum(map(bool,errors)),sum(map(len,errors)),misses,src
        choices.append((score,src,plan))
        if not score[0]:
            break
    return min(choices)[1:]


def fit(job):
    dest,artist,slots,profile,inputs = job
    rows,info = {},{}
    for n,original,kept,folder,files in inputs:
        rows[n] = match.batch(n,original,dict(kept=kept,missing=[]))
        info[n] = folder,[files[original.index(k)] for k in kept]
    results = []
    def attempt(ids):
        src,plan = propose(rows,ids,slots,artist)
        passed,overrides = validate(rows,plan,src,ids,info,slots)
        if passed:
            key = jobs.digest([profile,src,plan])
            results.append(dict(id=key,plan=plan,source=src,ids=passed,overrides=overrides))
        return sorted(set(ids)-set(passed))
    remaining = attempt(list(rows))
    # The normalized edit signature can hide different underscore spellings.
    # Split a failed fit only on literal edit spans, never on seed or character.
    if remaining and len(rows)>1:
        exact = defaultdict(list)
        for n in remaining:
            prompts = [tuple(rec.TOKEN(m[0]["prompt"])) for m in rows[n]]
            signature = tuple(tuple((a,b) for a,b,_,_ in trial.review.blocks(prompts[0],other))
                              for other in prompts[1:])
            exact[signature].append(n)
        if len(exact)>1 or len(remaining)<len(rows):
            remaining = [n for ids in exact.values() for n in attempt(ids)]
    rec.audit.write(dest,jobs.canonical(dict(results=results,failed=remaining)))


def logical(f):
    return [slot-sum(x<slot for x,_ in f["duplicates"]) for slot in f["kept"]]


def common(features, ids):
    values = [{(k,tuple(order)) for k,order in features[n]["hits"]} for n in ids]
    return set.intersection(*values)


def rebuild(out, data, features, prior, workers):
    directory = out/"quality"/"recipes"
    directory.mkdir(exist_ok=True)
    todo,known = defaultdict(list),defaultdict(list)
    for n,f in features.items():
        if f["status"]!=q.NORMAL or "shape" not in f:
            continue
        (known if f["hits"] else todo)[f["shape"]].append(n)
    experiments = {}
    failures = {}
    for ids in known.values():
        intersection = common(features,ids)
        for n in ids:
            hits = features[n]["hits"]
            if len(hits)==1:
                k,order = hits[0]
            elif len(intersection)==1:
                k,order = next(iter(intersection))
            else:
                failures[n]="多个旧配方均可还原"
                continue
            c = prior[k]
            e = experiments.setdefault(k,dict(id=k,old=True,source=c["source"],plan=c["plan"],ids=[],
                                              orders={},overrides={},priorSeeds=c["seeds"]))
            e["ids"].append(n)
            if list(order)!=list(range(len(order))):
                e["orders"][n]=list(order)
    pending,files = [],[]
    for shape,ids in sorted(todo.items(),key=lambda pair:-len(pair[1])):
        ids.sort()
        f = features[ids[0]]
        inputs = []
        for n in ids:
            gi,_,folder,_,files0 = data["rows"][n]
            inputs.append((n,data["groups"][gi]["slots"],features[n]["kept"],folder,files0))
        key = jobs.digest([VERSION,data["key"],rec.VERSION,shape,
                           [(n,features[n]["original"],features[n]["stamp"]) for n in ids]])
        dest = directory/(key+".json")
        files.append(dest)
        if not dest.exists():
            pending.append((dest,f["artist"],logical(f),f["profile"],inputs))
    if pending:
        start = time.monotonic()
        with ProcessPoolExecutor(max_workers=workers,initializer=match.open_worker,initargs=(out,{})) as pool:
            fs = [pool.submit(fit,job) for job in pending]
            for i,future in enumerate(as_completed(fs),1):
                future.result()
                if i%100==0 or i==len(fs):
                    print("Checked normal groups",i,len(fs),round(time.monotonic()-start,1),flush=True)
    for path in files:
        batch = q.scan.read(path)
        for n in batch["failed"]:
            failures[n]="整批请求不一致"
        for part in batch["results"]:
            key = part["id"]
            e = experiments.setdefault(key,dict(id=key,old=False,source=part["source"],plan=part["plan"],
                                                ids=[],orders={},overrides={},priorSeeds=0))
            e["ids"].extend(part["ids"])
            e["overrides"].update({int(n):cells for n,cells in part["overrides"].items()})
    for e in experiments.values():
        e["ids"].sort()
        clean = [n for n in e["ids"] if n not in e["overrides"]]
        e["seeds"]=len({data["rows"][n][3] for n in clean})
        e["allSeeds"]=len({data["rows"][n][3] for n in e["ids"]})
    all_ids = [n for e in experiments.values() for n in e["ids"]]+list(failures)
    if (len(set(all_ids))!=len(all_ids) or
            set(all_ids)!={n for group in (known,todo) for ids in group.values() for n in ids}):
        raise ValueError("Normal recipes overlap or some inputs are missing")
    return experiments,failures


def run(out, workers, partial=False):
    data = q.load(out)
    prior = trial.catalog(out)
    features = match.collect(out,data,prior,partial=partial)
    print("Features",len(features),sum("shape" in f for f in features.values()),flush=True)
    exps,failed = rebuild(out,data,features,prior,workers)
    print("Ready",len(exps),sum(len(e["ids"]) for e in exps.values()),
          "threshold",sum(e["seeds"]>=MINIMUM for e in exps.values()),"other",Counter(failed.values()),flush=True)
    return data,features,prior,exps,failed


if __name__=="__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out",type=Path,default=jobs.DEFAULT_OUT)
    parser.add_argument("--workers",type=int,default=4)
    parser.add_argument("--partial",action="store_true")
    args = parser.parse_args()
    run(args.out.resolve(),args.workers,args.partial)
