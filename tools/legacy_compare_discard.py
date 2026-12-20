"""Apply an approved cleanup once and keep historical URLs and source checkpoints stable."""
from collections import defaultdict
from copy import deepcopy
import json
from pathlib import Path
import sqlite3
from contextlib import closing

from tools import legacy_compare_cleanup as cleanup
from tools import legacy_compare_review as review
from tools import legacy_compare_recipes as rec
from tools import legacy_compare_recipe_report as recipes

RETIRED = "已废弃"


def approve(report, baseline):
    if report["gallery"] != baseline["gallery"]:
        raise ValueError("Review refers to a different gallery")
    groups = {g["id"]:g for g in baseline["groups"]}
    selection = cleanup.selection(report,groups)
    if selection != report["selection"]:
        raise ValueError("Reviewed rows and selection differ")
    result = deepcopy(report)
    for key in ("short","folded"):
        for item in result[key]:
            if item["state"]==cleanup.DROP:
                item["state"] = RETIRED
    return dict(result, applied=True, baseline=rec.jobs.digest(baseline))


def trim(e, g, dropped):
    samples = e["samples"]
    for i,entry in dropped.items():
        if i<=0 or i>=len(samples) or not samples[i].get("original") or any(
                samples[i][field]!=entry[field] for field in ("folder","seed","original")):
            raise ValueError(f"Wrong original batch {e['id']} / {i}")
    order = [i for i in range(len(samples)) if i not in dropped]
    positions = {old:new for new,old in enumerate(order)}
    kept = [samples[i] for i in order]
    # The first row and all native rows are retained. Original sample indices
    # in gallery.html and the full gallery remain unchanged.
    used = {s["diff"] for s in kept}
    edits = {key:value for key,value in e["edits"].items() if key in used}
    current = dict(e, samples=kept, edits=edits, batches=len(kept),
                   folded=len({s["original"] for s in kept if s.get("original")}))
    if "legacy" in e:
        current["legacy"] = [positions.get(i) for i in e["legacy"]]
    cells = []
    for cell in g["historyOverrides"]:
        if cell["batch"] in positions:
            i = positions[cell["batch"]]
            urls = review.images(current,i)
            if (cell["seed"]!=kept[i]["seed"] or cell["targetImage"]!=urls[e["slots"].index(cell["slot"])]
                    or cell["sourceImage"]!=urls[g["source"]]):
                raise ValueError("History override mismatch")
            cells.append(dict(cell,batch=i))
    recipe = dict(g, count=len(kept), passed=len(kept), historyOverrides=cells,
                  skipped=sum(len(s.get("duplicates",[])) for s in kept), sourceBatchIndices=order)
    return current, recipe


def filter_snapshot(data, baseline, ledger):
    if (not ledger.get("applied") or ledger["baseline"]!=rec.jobs.digest(baseline) or
            ledger["gallery"]!=baseline["gallery"] or rec.jobs.digest(data)!=baseline["gallery"]):
        raise ValueError("Discard decisions do not match this gallery and candidate snapshot")
    selected = ledger["selection"]
    retired = {r["id"]:r for r in ledger["short"] if r["state"]==RETIRED}
    by_id = defaultdict(dict)
    for row in ledger["folded"]:
        if row["state"]==RETIRED and row["id"] not in retired:
            by_id[row["id"]][row["index"]] = row
    if (sorted(retired)!=selected["excludeGroups"] or
            {k:sorted(v) for k,v in by_id.items()}!=selected["excludeIndices"]):
        raise ValueError("Incomplete discard ledger")
    source = {e["id"]:e for e in data}
    active, gallery = [], []
    for g in baseline["groups"]:
        k = g["id"]
        e = source[k]
        if e["batches"]!=len(e["samples"]) or g["count"]!=e["batches"] or g["failed"]:
            raise ValueError("Unexpected batch count or validation failure")
        if k in retired:
            if retired[k]["count"]!=e["batches"]:
                raise ValueError("Discarded group size changed")
            continue
        if k in by_id:
            e,g = trim(e,g,by_id[k])
        gallery.append(e)
        active.append(g)
    tiny = [g for g in active if g["count"]<=cleanup.small.LIMIT]
    for rows,field in ((active,""),(tiny,"small")):
        if (len(rows)!=selected[field+"Groups" if field else "groups"] or
                sum(g["count"] for g in rows)!=selected[field+"Batches" if field else "batches"]):
            raise ValueError("Post-cleanup totals differ from review")
    snapshot = dict(baseline,groups=active,gallery=rec.jobs.digest(gallery),
                    galleryFile="gallery_curated.html",sourceGallery=baseline["gallery"])
    marks = {k:dict(reason=r["category"],note=r["note"]) for k,r in retired.items()}
    for k,items in by_id.items():
        marks[k] = dict(batches={str(i):r["category"]+" · "+r["note"] for i,r in items.items()})
    return gallery,snapshot,marks


def recipe_page(snapshot):
    body = json.dumps(snapshot,ensure_ascii=False,separators=(",",":")).replace("<","\\u003c")
    return Path(recipes.__file__).with_suffix(".html").read_text("utf-8").replace("__REPORT__",body)


def publish(out, data, baseline, raw, previous, ledger):
    gallery,active,marks = filter_snapshot(data,baseline,ledger)
    selection = ledger["selection"]
    status = dict(groups=selection["groups"],batches=selection["batches"],
                  whole=len(selection["excludeGroups"]),partial=sum(map(len,selection["excludeIndices"].values())),
                  discarded=marks,previous=list(previous))
    history = dict(raw,cleanup=status)
    total = json.loads((out/"review_all.json").read_text("utf-8"))["total"]
    active_total = dict(total,curated=True,included=selection["batches"],
                        folded=sum(e.get("folded",0) for e in gallery),
                        expanded=len({s["original"] for e in gallery for s in e["samples"] if s.get("expanded")}),
                        duplicates=sum(g["skipped"] for g in active["groups"]))
    # Render all derived files before replacing either candidate list.
    files = {
        "gallery_curated.html": review.gallery.render(gallery,full=active_total,out=out,snapshot=active),
        "gallery_folded.html": review.gallery.render(data,full=total,out=out,snapshot=history),
        "recipes.html": recipe_page(history),
        "curated.html": recipe_page(dict(active,cleanup=status)),
        "cleanup_review.html": cleanup.render(ledger,{g["id"]:g for g in baseline["groups"]}),
        "recipes_before_cleanup.json":rec.jobs.canonical(baseline),
        "cleanup_review.json":rec.jobs.canonical(ledger),
        "recipes.json":rec.jobs.canonical(history),
    }
    body = rec.jobs.canonical(active)
    rec.audit.write(out/"discarded.json",files["cleanup_review.json"])
    for filename,content in files.items():
        rec.audit.write(out/filename,content)
    for name in ("recipes_ready.json","recipes_curated.json"):
        rec.audit.write(out/name,body)
    print(selection["groups"],selection["batches"],status["whole"],status["partial"])


def apply(out):
    def load(filename):
        return json.loads((out/filename).read_text("utf-8"))
    existing = (out/"discarded.json").exists()
    baseline = load("recipes_before_cleanup.json" if existing else "recipes_curated.json")
    ledger = load("discarded.json") if existing else approve(load("cleanup_review.json"),baseline)
    raw = load("recipes.json")
    if raw["gallery"]!=baseline["gallery"]:
        raise ValueError("Stale recipe history")
    keys = {g["id"] for g in baseline["groups"]}
    previous = [g["id"] for g in raw["groups"] if not g["failed"] and g["id"] not in keys]
    publish(out,review.read_data(out/"gallery_folded.html"),baseline,raw,previous,ledger)


if __name__=="__main__":
    out = rec.jobs.DEFAULT_OUT
    with closing(sqlite3.connect(out/"scan.lock",timeout=0)) as lock:
        lock.execute("BEGIN EXCLUSIVE")
        apply(out)
