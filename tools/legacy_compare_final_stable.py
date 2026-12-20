"""Recheck the two exclusions outside the later archive queues, using original stable samples."""
from collections import Counter,defaultdict
import argparse
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import zlib

from tools import legacy_compare_final_verify as verify

audit,jobs,sp,rec,trial,rc,match=verify.audit,verify.jobs,verify.sp,verify.rec,verify.trial,verify.rc,verify.match
read,save=verify.read,verify.save


def lookup(t):
    prefix=t["path"]+"\\"
    payloads=sp.db["s"].execute("select payload from full_rows where base>=? and base<?",(prefix,prefix+"\uffff"))
    rows=[json.loads(zlib.decompress(r)) for r, in payloads]
    matches=[r for r in rows if r["seed"]==t["seed"]]
    if len(matches)!=1:
        raise ValueError("Missing or ambiguous stable checkpoint")
    return matches[0]


def rejected(out,entry,i,plans,refs):
    r=lookup(entry)
    urls=[(Path(r["path"])/f).as_uri() for f in r["files"]]
    x=dict(s=r["seed"],urls=urls,pos=list(range(len(urls))),slots=r["slots"],direct=False)
    if r.get("error"):
        return dict(reason="空文件" if "空文件" in r["error"] else "图片无法读取",item=x)
    raw=sp.metadata(i,x)
    labels={m["png_text"].get("artist_path") or m["png_text"].get("artist") or "" for m in raw}-{""}
    if len(labels)!=1 or not (fixed:=audit.styles.infer(raw,next(iter(labels)))):
        return dict(reason="未找到可靠的同批画风",item=x)
    missing,meta=fixed
    folder=Path(r["path"])
    row=jobs.Row(folder,r["seed"],tuple(folder/z for z in r["files"]))
    found=jobs.inspect_row(None,row,r["slots"],full=True,metadata=meta)
    k=found.get("content")
    if k not in plans:
        return dict(reason="补全画风后无对应稳定配方",item=x)
    e=plans[k]
    order=[r["slots"].index(s) for s in jobs.kept_slots(found)]
    x.update(pos=order,urls=[urls[j] for j in order],slots=jobs.kept_slots(found))
    proof=dict(artist=e["artist"],slot=r["slots"][missing])
    x["inferred"]=proof
    if len(order)!=len(e["plan"]) or found["artists"]!=[e["artist"]] or found["model"]!=e["model"]:
        return dict(reason="画风、模型或有效列不符",item=x)
    plan=trial.small.plans(e,out/"recipe_assets")
    if verify.replay(i,x,plan,e["source"],verify.ordered(x)):
        return dict(reason="完整请求校验失败",item=x)
    def operation(i,x):
        f=sp.feature(i,x,e["artist"],e["model"])
        return match.signature(f),match.edits(f["p"],f["n"])
    signed=operation(i,x)
    seeds={x["s"]}
    controls=[]
    for j,y in refs[k,folder.name.rsplit("_",1)[0]]:
        if y["s"] in seeds or operation(j,y)!=signed or rec.validate(sp.store,sp.load(j,y),plan,e["source"]):
            continue
        controls.append(j)
        seeds.add(y["s"])
        if len(controls)==2:
            proof["proof"]=controls
            return dict(reason="缺失画风由同批其余列及两批独立对照证实",item=x,proof=controls,
                        order=verify.ordered(x),target=k,state=match.MOVE,artistProof=proof)
    return dict(reason="缺少两批相同改动的对照",item=x)


def retry(out,g,old):
    entries={}
    for n,r in enumerate(g["samples"]):
        entries["st"+g["id"]+"."+str(n)]=dict(s=r["seed"],urls=trial.review.images(g,n),slots=g["slots"],
                                               pos=list(range(len(g["slots"]))),direct=False)
    rows=[sp.load(i,x) for i,x in entries.items()]
    attempts=[]
    with TemporaryDirectory(prefix="archived_dry_") as tmp:
        plans=[(old["source"],[dict(v["recipe"],id=str(v["slot"]),order=j+1,name=str(v["slot"])) for j,v in enumerate(old["columns"])])]
        for source in range(len(g["slots"])):
            plan,_=rec.propose(rows,g["slots"],source,Path(tmp))
            plans.append((source,plan))
        for source,plan in plans:
            failures=[rec.validate(sp.store,row,plan,source) for row in rows]
            attempts.append((sum(map(bool,failures)),source,failures,plan))
    failed,source,issues,plan=min(attempts,key=lambda x:x[0])
    if not failed:
        raise ValueError("A previously skipped group now passes. Include it as a separate validated group.")
    return {i:dict(reason="整组未通过，正面提示词不符" if errors else "本批可还原，同组未全部通过",
                   item=x,whole=g["id"],source=source,failed=failed,slots=list(errors))
            for (i,x),errors in zip(entries.items(),issues,strict=True)}


def run(out):
    a=read(out/"archive.json")
    bad=read(out/"full.json")["rejected"]
    kept={e["id"]:e for e in a["experiments"] if e["stable"]}
    gallery=trial.review.read_data(out/"gallery_curated.html")
    stable=read(out/"recipes_curated.json")
    if jobs.digest(gallery)!=stable["gallery"]:
        raise ValueError("Mismatched stable gallery")
    refs=defaultdict(list)
    candidates={x["source"] for x in bad}
    for e,c in zip(gallery,stable["groups"],strict=True):
        k=e["id"]
        if k not in candidates:
            continue
        for n in trial.cleanup.clean_indices(e,c):
            r=e["samples"][n]
            refs[k,trial.review.stream(r)].append(("s"+k+"."+str(n),dict(s=r["seed"],urls=trial.review.images(e,n))))
    del gallery
    sp.start(out)
    answers={"sx"+str(n):rejected(out,t,"sx"+str(n),kept,refs) for n,t in enumerate(bad)}
    previous={c["id"]:c for c in read(out/"recipes.json")["groups"] if c["failed"]}
    for g in trial.review.read_data(out/"gallery_folded.html"):
        if g["id"] in previous:
            answers.update(retry(out,g,previous[g["id"]]))
    if len(answers)!=a["phases"][0]["pending"]:
        raise ValueError("Incomplete early queue")
    result=dict(rows=answers,base=a["scope"],reasons=Counter(r["reason"] for r in answers.values()),
                stats=Counter(r.get("state","待核") for r in answers.values()))
    print(result["stats"],result["reasons"],flush=True)
    save(out/"final"/"s.json",result)
    return result


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out",type=Path,default=jobs.DEFAULT_OUT)
    args=parser.parse_args()
    run(args.out.resolve())
