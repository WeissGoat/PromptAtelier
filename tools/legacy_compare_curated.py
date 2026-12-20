"""Build an optional, smaller import preview. Leave the full gallery and ready list intact."""
import argparse
from html import escape
import json

from tools import legacy_compare_streams as streams
from tools import legacy_compare_review as review
from tools import legacy_compare_recipes as rec


def exclusions(results, ready, gallery, minimum):
    reasons = {streams.LENGTH, streams.BRACE, streams.REPLACE, streams.NODE}
    removed = {}
    for result in results:
        key, parent = result["id"], result["parent"]
        if key not in ready or parent not in ready or key == parent:
            continue
        batches = result["batches"]
        size = ready[key]["count"]
        if (result["count"] != size or len(batches) != size or
                {b["i"] for b in batches} != set(range(size)) or
                not all(b["state"] in reasons for b in batches)):
            continue
        skip = {x["batch"] for x in ready[parent]["historyOverrides"]}
        seeds = {s["seed"] for i,s in enumerate(gallery[parent]["samples"])
                 if i not in skip and not s.get("original")}
        if len(seeds) >= minimum:
            removed[key] = dict(parent=parent, count=size, seeds=len(seeds),
                                reasons=sorted({b["state"] for b in batches}))
    # Never remove both the evidence group and its source.
    for parent in {v["parent"] for v in removed.values()}:
        removed.pop(parent,None)
    return removed


def publish(out, minimum, *, data=None, raw=None):
    from tools.legacy_compare_recipe_report import ready_only
    raw = raw if raw is not None else json.loads((out/"recipes.json").read_text("utf-8"))
    ready = ready_only({k:v for k,v in raw.items() if k!="cleanup"})
    groups = {g["id"]:g for g in ready["groups"]}
    data = data if data is not None else review.read_data(out/"gallery_folded.html")
    if rec.jobs.digest(data) != ready["gallery"]:
        raise ValueError("Refresh the recipe report before filtering")
    report = json.loads((out/"streams.json").read_text("utf-8"))
    gallery = {e["id"]:e for e in data}
    removed = exclusions(report["results"],groups,gallery,minimum)
    kept = [g for k,g in groups.items() if k not in removed]
    if (out/"discarded.json").exists():
        from tools import legacy_compare_discard
        ledger = json.loads((out/"discarded.json").read_text("utf-8"))
        return legacy_compare_discard.publish(out,data,dict(ready,groups=kept),raw,removed,ledger)
    rec.audit.write(out/"recipes_curated.json",rec.jobs.canonical(dict(ready,groups=kept)))
    count = sum(g["count"] for g in kept)
    summary = f"保留 {len(kept)} 组、{count:,} 批，排除 {len(removed)} 组、{sum(v['count'] for v in removed.values())} 批"
    rows = []
    for key,v in sorted(removed.items(),key=lambda pair: (pair[1]["parent"],-pair[1]["count"])):
        parent = v["parent"]
        rows.append(f'<tr><td><a href="recipes.html#{parent}">{parent[:8]}</a></td><td>{v["seeds"]}</td>'
                    f'<td><a href="streams.html#{key}">{key[:8]}</a></td><td>{v["count"]}</td>'
                    f'<td>{escape("、".join(v["reasons"]))}</td><td>{escape(groups[key]["title"])}</td></tr>')
    html = f"""<!doctype html><html lang="zh-CN"><meta charset="utf-8"><title>精简候选预览</title>
<style>body{{max-width:1100px;margin:30px auto;font:15px/1.6 system-ui;color:#15374c}}a{{color:#006969}}
table{{border-collapse:collapse;width:100%}}td,th{{padding:10px;border-bottom:1px solid #dae4ea;text-align:left}}
th{{white-space:nowrap;background:#eef5f6;position:sticky;top:0}}td:last-child{{overflow-wrap:anywhere}}</style>
<a href="recipes_curated.json">精简候选清单</a>　<a href="recipes.html">完整配方报告</a>　<a href="streams.html">拆分复核</a>
<h1>{summary}</h1>
<p>主组自身至少保有 {minimum} 个不同种子，扣除此前归回的批次和需要历史覆盖的批次。只排除整组有记录的旧脚本变化及分隔符残留。
分隔符残留只确认词差，不确定产生原因。样本量按种子计算，未要求角色种类。原图及原分组均保留。</p>
<h2>本次排除</h2><table><thead><tr><th>主组</th><th>主组独立种子</th><th>排除组</th><th>批数</th>
<th>原因</th><th>实验内容</th></tr></thead><tbody>{"".join(rows)}</tbody></table></html>"""
    rec.audit.write(out/"curated.html",html)
    print(summary)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--minimum",type=int,default=30)
    args = parser.parse_args()
    if args.minimum < 1:
        parser.error("minimum must be positive")
    publish(rec.jobs.DEFAULT_OUT,args.minimum)
