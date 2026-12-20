"""Combine the offline rehearsal, source inventory and the real image resolver checks. No live writes."""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime
from html import escape
from pathlib import Path
from tempfile import gettempdir

from PIL import Image

from tags_machine_core.web.services.result_index import ResultIndex
from tools import legacy_compare_studio_rehearsal as rehearsal

files, jobs, sp = rehearsal.files, rehearsal.jobs, rehearsal.sp


def web_unchanged(out, web):
    proof = sp.read(out / "web_plan_evidence.json")["digest"]
    index = sp.read(web / "index.json")
    paths = {e["id"]: web / "experiments" / (e["id"] + ".json") for e in index["experiments"]}
    return (proof["webIndex"] == files.checksum(web / "index.json")
            and all(p.is_file() and not p.with_suffix(".sqlite3").exists() for p in paths.values())
            and proof["experiments"] == jobs.digest({k: files.checksum(p) for k, p in paths.items()}))


def day_roots(rows):
    # Register only the dated folders present in the one-off manifest, never their parent disks.
    parents = {url.rsplit("/", 2)[0] for batch in rows.values() for row in batch for url in row["images"]}
    result = []
    for url in sorted(parents):
        path = files.image_path(url)
        if not path.is_absolute() or len(path.name) != 8 or not path.name.isdigit():
            raise ValueError(f"Unexpected calendar folder {path}")
        date.fromisoformat(path.name)
        result.append(str(path))
    return result


def inspect(root, k, group, batch, index):
    db = rehearsal.v2.CompareV2Store(root)._rows("legacy_" + k)
    errors = []
    with db.connection() as conn:
        header, summary = db.meta(conn)
        quick = conn.execute("PRAGMA quick_check").fetchone()[0]
        if quick != "ok":
            errors.append(quick)
        if (summary["caseCount"] != len(batch) or summary["variantCount"] != len(group["plan"])
                or summary.get("pendingCount") or summary["succeededCount"] != len(group["plan"]) * len(batch)
                or summary["runnableCount"] != summary["succeededCount"]):
            errors.append("存储计数不一致")
    page = db.read(limit=1)
    case = page["cases"][0]
    sample = page["cells"][case["id"]]
    for cell in sample.values():
        try:
            path = index.resolve_image(cell["resultImage"]["path"])
            with Image.open(path) as image:
                if min(image.size) < 1:
                    raise ValueError("Invalid dimensions")
        except (OSError, ValueError) as exc:
            errors.append(str(exc)[:160])
    return dict(id=k, aliases=group.get("aliases", []), artist=group["artist"], title=header["name"],
                model=case["template"]["model"], source=group["source"], cases=len(batch),
                cells=summary["succeededCount"], columns=len(sample), checkedRef=batch[0]["ref"],
                corrections=sum(bool(x.get("corrections")) for x in batch), errors=errors)


def report(out, web):
    save = out / "studio_check"
    token, groups, rows = rehearsal.inputs(out)
    checked, samples, stats = [sp.read(save / (k + ".json")) for k in ("checks", "samples", "files")]
    root = Path(checked["root"]).resolve()
    stamp = jobs.digest([rehearsal.VERSION, token, rehearsal.rec.VERSION, list(groups)])
    if (root != (Path(gettempdir()) / ("compare-rehearsal-" + stamp[:16])).resolve()
            or (root / "rehearsal").read_text(encoding="utf8") != stamp or root == web.resolve()
            or any(a["token"] != token for a in (checked, samples, stats))
            or checked["stamp"] != stamp or samples["stamp"] != stamp
            or checked["checked"] != stats["rows"] or stats["rows"] != sum(map(len, rows.values()))
            or samples["checked"] != len(groups) or stats["images"] != checked["cells"]):
        raise ValueError("Incomplete or stale check results")
    unchanged = web_unchanged(out, web)
    paths = day_roots(rows)
    index = sp.read(root / "index.json")
    index["external_roots"] = paths
    sp.write(root / "index.json", jobs.canonical(index))
    # Exercise the same root list and path checks as the Web image handler, in isolation.
    resolver = ResultIndex(roots=rehearsal.v2.CompareV2Store(root).list_external_roots())
    with ThreadPoolExecutor(max_workers=3) as pool:
        futures = [pool.submit(inspect, root, k, group, rows[k], resolver) for k, group in groups.items()]
        items = [f.result() for f in futures]
    for item in items:
        k = item["id"]
        for check in (stats, checked, samples):
            if k in check.get("blocked", []):
                item["errors"].append("回放校验未通过")
            for row in rows[k]:
                ref = row["ref"]
                if ref in check["errors"]:
                    item["errors"].append(f'{ref} {check["errors"][ref]}')
    items.sort(key=lambda x: (not x["errors"], -x["cases"], x["id"]))
    brief = dict(date=datetime.now().isoformat(timespec="seconds"), inputs=len(groups)+1,
                 groups=len(items), ready=sum(not x["errors"] for x in items),
                 rows=stats["rows"], cells=stats["images"], assetCount=checked["assets"],
                 days=len(paths), samples=samples["checked"], sampleImages=sum(x["columns"] for x in items),
                 corrections=sum(x["corrections"] for x in items), webUnchanged=unchanged,
                 nonzeroSource=sum(x["source"] != 0 for x in items), token=token)
    if brief["cells"] != sum(x["cells"] for x in items):
        raise ValueError("Stored cell counts differ from manifest")
    print(brief)
    sp.write(save / "report.json", jobs.canonical(dict(summary=brief, experiments=items)))
    (save / "report.html").write_text(html(brief, items), encoding="utf8")
    return brief


def html(b, groups):
    table = []
    for x in groups:
        label = "通过" if not x["errors"] else "待处理"
        sources = "、".join([x["id"][:8], *(a[:8] for a in x["aliases"])])
        title = escape(x["title"])
        details = escape(" / ".join(x["errors"]))
        table.append(f"""<tr><td class="{'bad' if details else 'ok'}">{label}</td>
<td>{escape(x["artist"])}<small>{escape(x["model"])}</small></td>
<td>{title}<small>{sources} · 抽查 {escape(x["checkedRef"])} {details}</small></td>
<td>{x["source"]} 号</td><td>{x["columns"]}</td>
<td>{x["cases"]:,}</td><td>{x["cells"]:,}</td><td>{x["corrections"]:,}</td></tr>""")
    status = "与预检快照一致" if b["webUnchanged"] else "已变更，需重新核对去重结果"
    return f"""<!DOCTYPE html><html lang="zh-CN"><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Compare Studio · 迁移预检</title><style>
body{{margin:0;background:#f3f6f7;color:#142d3a;font:15px/1.6 system-ui,sans-serif}}
main{{max-width:1380px;margin:auto;padding:28px 4vw}}h1{{font-size:28px;margin:8px 0}}
small,header{{display:block;color:#516577;font-size:13px}}small{{margin-top:4px}}
.ok,b{{color:#056d63}}.bad{{color:#b52f22}}article{{background:white;border:1px solid #d6e0e3;border-radius:12px;padding:16px 24px}}
nav{{display:flex;flex-wrap:wrap;gap:10px;align-items:center;margin:20px 0 10px}}
input,select{{padding:9px 12px;border-radius:7px;border:1px solid #bbc9d0;background:white;color:inherit}}
input{{width:min(360px,75%)}}table{{border-collapse:collapse;width:100%;background:white;font-size:14px}}
td,th{{padding:12px;border-bottom:1px solid #dce5e7;text-align:left;vertical-align:top}}
th{{background:#e3ecee;position:sticky;top:0}}td:nth-child(n+4),th{{white-space:nowrap}}
td:nth-child(n+5){{text-align:right;font-variant-numeric:tabular-nums}}td:nth-child(3){{overflow-wrap:anywhere;min-width:190px}}
</style><main><header>COMPARE STUDIO　/　一次性迁移预检　·　{b["date"].replace('T',' ')}　·　未正式导入</header>
<h1>{b["ready"]} / {b["groups"]} 组通过隔离库验证</h1>
<article>原清单 {b["inputs"]} 组，合并一对模型别名。共 <b>{b["rows"]:,}</b> 批、<b>{b["cells"]:,}</b> 个图位。
其中 {b["nonzeroSource"]} 组从非 0 号出发，{b["corrections"]:,} 批用到了已记录的行级修正。
<p>全量检查覆盖文件大小、修改时间、数据库完整性和逐格生成请求。回放时使用扫描缓存中的原图参数，检查 {b["assetCount"]} 份 Vibe 编码。</p>
直接读取每组第一批原图，共 {b["samples"]} 批。通过 Web 的图片路径校验并读取 {b["sampleImages"]:,} 张样本的图片头。
隔离库只登记涉及的 {b["days"]} 个日期目录。正式库{status}。
<small>报告不执行出图。通过表示当前清单可以按已验证的配方迁移，未逐张重新解码全部图像。</small></article>
<nav><input id="q" type="search" placeholder="搜索画风、模型、标题或组编号">
<select id="state"><option value="">全部状态</option><option>待处理</option><option>通过</option></select><span id="count"></span></nav>
<table><thead><tr><th>状态</th><th>画风 / 模型</th><th>实验 / 原组编号</th><th>起点</th><th>列</th><th>批次</th><th>图位</th><th>修正批次</th></tr></thead>
<tbody>{''.join(table)}</tbody></table></main>
<script>
const q=document.querySelector('#q'), state=document.querySelector('#state');
const rows=Array.from(document.querySelectorAll("tbody tr"));
function filter() {{
 let n=0;
 for (const row of rows) {{
  row.hidden=(state.value && row.cells[0].textContent!==state.value) ||
    !row.textContent.toLowerCase().includes(q.value.toLowerCase().trim());
  if (!row.hidden) n++;
 }}
 document.querySelector('#count').textContent=n+' 组';
}}
q.oninput=state.onchange=filter;
filter();
</script></html>"""


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--out", type=Path, default=jobs.DEFAULT_OUT)
    cli.add_argument("--web", type=Path, default=rehearsal.v2.COMPARE_V2_ROOT)
    args = cli.parse_args()
    report(args.out.resolve(), args.web.resolve())
