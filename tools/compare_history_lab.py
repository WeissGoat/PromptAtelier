"""Offline Custom Compare experiment. Run with python -m tools.compare_history_lab."""
import argparse
from collections import Counter
from contextlib import closing
from html import escape
import json
from pathlib import Path
import sqlite3

from tags_machine_core.web.services.compare_history_diff import (
    analyse, canonical, compare, digest, prompt_side, read_sample, side_key,
)
from tags_machine_core.web.services.compare_history_support import studio_support

ROOT = Path(__file__).resolve().parents[1]


def save_pairs(report, database):
    # A source pair can be processed repeatedly; reanalysis updates its grouping.
    with closing(sqlite3.connect(database)) as db, db:
        db.execute("CREATE TABLE IF NOT EXISTS pairs "
                   "(source TEXT PRIMARY KEY, experiment TEXT NOT NULL, data TEXT NOT NULL)")
        for key, exp in report["experiments"].items():
            for pair in exp["pairs"]:
                # Previous versions stored compares/ batches under their basename.
                run_key = pair["run"].removeprefix("compares/") if "/" in pair["run"] else "./" + pair["run"]
                source = [run_key, pair["group"], Path(pair["left"]).name, Path(pair["right"]).name]
                data = {k: v for k, v in exp.items() if k != "pairs"}
                db.execute("INSERT INTO pairs VALUES (?, ?, ?) ON CONFLICT(source) DO UPDATE SET "
                           "experiment=excluded.experiment, data=excluded.data",
                           (canonical(source), key, canonical({**data, **pair})))
        return db.execute("SELECT count(DISTINCT experiment), count(*) FROM pairs").fetchone()


def pretty(value):
    return escape(json.dumps(value, ensure_ascii=False, indent=1))


def changes_html(changes):
    pieces = []
    for channel, change in changes.items():
        parts = []
        for sign, words in change.items():
            if sign == "顺序":
                parts.append("顺序：" + " → ".join(", ".join(row) for row in words))
            elif sign in {"移位", "位置对比"}:
                arrow = " ↔ " if sign == "位置对比" else " → "
                parts.extend(f"{word}（{position_label(i)}{arrow}{position_label(j)}）" for word, i, j in words)
            elif sign in {"插入位置", "删除位置"}:
                action = "插入" if sign == "插入位置" else "删除"
                parts.extend(f"{action} {word}（{position_label(pos)}）" for word, pos in words)
            elif (sign == "+" and "插入位置" in change) or (sign == "-" and "删除位置" in change):
                continue
            else:
                parts.append(sign + " " + ", ".join(words))
        pieces.append(f"<li><b>{escape(channel)}</b>　{escape('　'.join(parts))}</li>")
    return "<ul>" + "".join(pieces) + "</ul>" if pieces else "<p>无</p>"


def position_label(pos):
    return f"第 {pos} 位" if pos > 0 else f"倒数第 {-pos} 位"


def parameter_table(params):
    if not params:
        return "<p>无</p>"
    rows = ['<table><tr><th>参数</th><th>A</th><th>B</th></tr>']
    for name, (before, after) in params.items():
        rows.append(f"<tr><td>{escape(name)}</td><td>{escape(canonical(before))}</td>"
                    f"<td>{escape(canonical(after))}</td></tr>")
    return "".join(rows) + "</table>"


def render(report):
    experiments = sorted(report["experiments"].values(), key=lambda e: -len(e["pairs"]))
    capability = [studio_support(exp) for exp in experiments]
    support_counts = Counter(status for status, _, _ in capability)
    runs = report["runs"]
    sizes = Counter(len(exp["pairs"]) for exp in experiments)
    raw_prompts = {canonical([exp["artist"], pair["raw"]]) for exp in experiments for pair in exp["pairs"]}
    clean_prompts = {
        (exp["artist"], *sorted(digest(prompt_side(exp["prompts"], side)) for side in (0, 1)))
        for exp in experiments
    }
    html = ['<!doctype html><html lang="zh"><meta charset="utf-8"><title>历史 Compare 实验</title>',
            '<style>body{max-width:1040px;margin:2em auto;padding:0 1em;font:16px/1.55 system-ui;color:#222}'
            'details{margin:1em 0;padding:.75em;border:1px solid #ccc;border-radius:6px}summary{cursor:pointer}'
            '.groups>summary h2{display:inline;font-size:1.25em}.group{margin:.4em 0;padding:.45em .7em}'
            '.group>summary{overflow-wrap:anywhere}.group>summary small{color:#555}'
            '.support{display:inline-block;padding:.05em .5em;border-radius:.3em;font-size:.85em;background:#eceff2;color:#394351}'
            '.supported{background:#dff3e6;color:#145332}.oneway,.conditional{background:#fff0cd;color:#704500}'
            '.unsupported{background:#fde7e4;color:#822f24}'
            'pre{white-space:pre-wrap;overflow-wrap:anywhere}img{width:135px;height:155px;object-fit:contain}'
            'table{border-collapse:collapse}th,td{padding:.4em .75em;border-bottom:1px solid #ddd;text-align:left}'
            'code{overflow-wrap:anywhere}</style><h1>历史 Compare 实验</h1>',
            f'<p><b>{len(runs)} 批 · {sum(r["images"] for r in runs):,} 张图 · '
            f'{sum(r["pairs"] for r in runs):,} 对</b></p>',
            f'<p>共 {len(experiments)} 个实验组，其中 1 对组 {sizes[1]} 个，2 对组 {sizes[2]} 个。</p>',
            '<p>同组、同画风、同 seed 配对。按扣除角色节点匹配词后的词差与参数差异归组。'
            '同一改动的两个方向归入一组。展开样本可查看原始方向和图片。</p>',
            '<details><summary>逐批统计和读取提示</summary><table><tr><th>批次</th><th>图片</th>'
            '<th>配对</th><th>单图组</th><th>仅跨画风组</th><th>无法解析</th><th>失败任务项</th></tr>']
    for run in report["runs"]:
        html.append("<tr>" + "".join(f"<td>{escape(str(run[k]) if run[k] is not None else '未知')}</td>"
                                     for k in ("run", "images", "pairs", "single", "styleOnly", "unreadable", "failed")) + "</tr>")
    html.append("</table>")
    for run in report["runs"]:
        if run["issues"]:
            html.append(f'<details><summary>{escape(run["run"])} · 读取提示</summary><pre>{pretty(run["issues"])}</pre></details>')
    html.append(f'</details><details class="groups" open><summary><h2>差异分组 · {len(experiments)}</h2></summary>')
    node_count = len({ref for exp in experiments for pair in exp["pairs"] for ref in pair["nodes"]})
    html.append(f"<p>样本涉及 {node_count} 个角色节点。按画风和原始方向统计，原始词差 {len(raw_prompts)} 种；"
                f"扣除角色词并合并正反方向后，词差 {len(clean_prompts)} 种。</p>")
    html.append("<p>扣除依据是词与节点内容匹配。同一词也可能出现在动作提示中，可展开样本核对。</p>")
    labels = {"supported": "支持", "conditional": "有条件或待核对",
              "unsupported": "不支持完整重生成", "noop": "无有效差异"}
    html.append("<p><b>Compare Studio 重生成</b>　" + "　".join(
        f'{label} {support_counts[status]} 组' for status, label in labels.items() if support_counts[status]) + "</p>")
    html.append("<p>至少一个方向能构造重生成配方，即标为支持。箭头起点是建议的底图。"
                "文本配方和目标图内嵌 Vibe 按每组首对样本核对，未实际出图。</p>")
    for exp, (status, support_label, reason) in zip(experiments, capability):
        fields = list(exp["prompts"]) + list(exp["params"])
        label = "、".join(fields[:3]) or "无词差或参数差异"
        if len(fields) > 3:
            label += f" 等 {len(fields)} 项"
        html.append(f'<details class="group"><summary><b>{escape(Path(exp["artist"]).name)}</b>'
                    f' · {len(exp["pairs"])} 对　<span class="support {status}">{escape(support_label)}</span>'
                    f'　<small>{escape(label)}</small></summary>')
        html.append(f'<p><b>Studio 重生成</b>　{escape(reason)}</p>')
        html.append("<b>提示词变化（A → B）</b>" + changes_html(exp["prompts"]))
        html.append("<b>参数变化</b>" + parameter_table(exp["params"]))
        for pair in exp["pairs"]:
            html.append(f'<details><summary>{escape(pair["run"])} / {escape(pair["group"])} · seed {pair["seed"]}</summary>')
            baseline = pair["baselineSide"]
            html.append(f'<p>历史基准为 {baseline}（{escape(pair["basis"])}）。原始词差按历史方向显示。</p>')
            for key, name in zip(("left", "right") if baseline == "A" else ("right", "left"), ("A", "B")):
                uri = escape(Path(pair[key]).as_uri(), quote=True)
                html.append(f'<a href="{uri}">{name} <img loading="lazy" alt="{name}" src="{uri}"></a> ')
            for key, label in (("excluded", "扣除的节点词"), ("raw", "原始提示词变化")):
                html.append(f'<h4>{label}</h4>' + changes_html(pair[key]))
            html.append(f'<h4>角色节点来源</h4><pre>{pretty(pair["nodes"])}</pre>')
            html.append('</details>')
        html.append('</details>')
    html.append('</details>')
    return "\n".join(html) + "</html>"


def main():
    parser = argparse.ArgumentParser(description="按实际词差分析本地 Custom Compare 历史，输出独立审阅报告。")
    parser.add_argument("--output-root", type=Path, default=ROOT / "outputs", help="扫描此目录和 compares/ 下的 compare_* 批次")
    parser.add_argument("--run", help="只分析指定的 compare_* 批次名")
    parser.add_argument("--out", type=Path, default=ROOT / "output" / "compare_history_lab", help="实验报告目录")
    parser.add_argument("--save", action="store_true", help="确认将本次配对归档到报告目录的独立 SQLite 库")
    args = parser.parse_args()
    if not args.output_root.is_dir():
        parser.error("找不到出图根目录")
    report = analyse(args.output_root.resolve(), args.run)
    if not report["runs"]:
        parser.error("没有匹配的 Compare 批次")
    args.out.mkdir(parents=True, exist_ok=True)
    (args.out / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    (args.out / "report.html").write_text(render(report), encoding="utf-8")
    print(f'{len(report["runs"])} runs, {sum(r["pairs"] for r in report["runs"])} pairs, '
          f'{len(report["experiments"])} diff groups. {args.out / "report.html"}')
    if args.save:
        print("Saved (groups, pairs):", save_pairs(report, args.out / "experiments.sqlite3"))


if __name__ == "__main__":
    main()
