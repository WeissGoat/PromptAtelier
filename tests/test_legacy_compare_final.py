from __future__ import annotations

import json

import pytest

from tools import legacy_compare_final_report as report

merge = report.merge
audit = report.audit
verify = report.verify
match = report.match


def test_pending_inventory_excludes_already_decided_and_duplicate_columns():
    queue = dict(groups=[dict(slots=[0, 1, 2])], states=[""] * 10, rows=[
        dict(g=0, s=n, c=code, duplicates=[[1, 0]], u="file:///d:/a/seed") for n, code in enumerate([0, 3, 4, 8, 9])
    ])
    rows = audit.queue("q", queue, {2})
    assert set(rows) == {"q1", "q3"}
    assert rows["q1"]["pos"] == rows["q1"]["slots"] == [0, 2]
    assert rows["q1"]["urls"] == ["file:///d:/a/seed_0.png", "file:///d:/a/seed_2.png"]


def test_never_infer_multiple_missing_labels_or_different_styles():
    def row(value):
        return dict(png_text=dict(artist=value))
    raw = [row("test"), row(""), row("test")]
    index, inferred = audit.styles.infer(raw, "test")
    assert index == 1 and not raw[1]["png_text"]["artist"]
    assert inferred[1]["png_text"]["artist"] == "test"
    assert not audit.styles.infer(raw + [row("")], "test")
    assert not audit.styles.infer(raw + [row("different")], "test")


def test_partial_word_index_does_not_cross_profiles_or_parameters():
    def data(w="x", artist="a", model="m", vibe="s", scale=1.0000001, neg="bad"):
        f = dict(params=[{}, dict(vibe=vibe, scale=scale)], p=["person", "person,"+w], n=["", neg])
        return ((artist, model), [match.signature(f)])
    rows = dict(a=data(), b=data("x,x"), c=data(artist="other"), d=data(model="other"),
                e=data(vibe="different"), f=data(scale=1.0000002), g=data(neg="other"))
    pairs, equal = merge.indexed_pairs(rows)
    assert pairs == [("a", "b")] and equal == 0


def test_no_transitive_merges_or_arbitrary_choice():
    edges = {("x", "y"): [0, 1], ("y", "z"): [1, 0]}
    assert merge.resolve("xyz", edges, str) == ({}, [["x", "y", "z"]])
    edges["x", "z"] = [1, 0]
    changes, conflicts = merge.resolve("xyz", edges, str)
    assert not conflicts
    assert changes == {i: dict(target="z", order=[1, 0]) for i in "xy"}
    assert not merge.resolve("xyz", {("x", "y"): [1, 0], ("x", "z"): [0, 1]}, str)[0]


def test_promotion_uses_unique_unassisted_seeds_and_composes_column_order():
    items = {str(i): dict(s=i, direct=True, pos=[0, 1, 2]) for i in range(match.MINIMUM - 1)}
    groups = dict(a=dict(ready=False, rows=list(items)), b=dict(ready=False, rows=["extra", "repeat"]))
    items.update(extra=dict(s=99, direct=False, pos=[0, 1, 2], order=[2, 1, 0], corrections=[1]),
                 repeat=dict(s=0, direct=True, pos=[0, 1, 2]))
    merge.apply(groups, items, {"b": dict(target="a", order=[1, 2, 0])})
    assert not groups["a"]["ready"] and groups["a"]["directSeeds"] == match.MINIMUM - 1
    assert items["extra"]["order"] == [1, 0, 2] and "corrections" not in items["extra"]
    groups["c"] = dict(ready=False, rows=["new"])
    items["new"] = dict(s=99, direct=True, pos=[0, 1, 2])
    merge.apply(groups, items, {"c": dict(target="a", order=[0, 1, 2])})
    assert groups["a"]["ready"] and groups["a"]["directSeeds"] == match.MINIMUM


def test_one_failed_batch_blocks_whole_merge(monkeypatch):
    example = dict(params=[{}, {}], p=["art", "art,x"], n=["", ""])
    data = {i: example for i in "abc"}
    items = {i: dict(pos=[0, 1], s=n) for n,i in enumerate(data)}
    monkeypatch.setattr(merge.rc, "apply_plan", lambda *a: (example["p"], example["n"]))
    monkeypatch.setattr(merge.verify, "replay", lambda i,*a: {1:"错误"} if i == "b" else {})
    target = dict(id="target", source=0, plan=[{}, dict(promptDiff={"add":"x"})])
    controls = {"target": {match.signature(example): ["c"]}}
    state, order = merge.evaluate(dict(rows=["a", "b"]), target, controls, data, items, {"target":target["plan"]})
    assert order is None and state == "完整请求不一致"


def test_old_skips_and_held_batches_cannot_be_counted_twice():
    before = dict(total=5, kept=1, pending=3, discarded=1)
    queues = dict(q={"q1": dict(state=match.MOVE), "q2": dict(state=match.DISCARD)}, s={"sx3": {}})
    owners = {"q1":"a", "s1":"a"}
    result = report.conservation(before, queues, owners)
    assert result == dict(total=5, kept=2, discarded=2, pending=1, joined=1, dropped=1)
    with pytest.raises(ValueError):
        report.conservation(before, queues, dict(owners, q2="a"))
    with pytest.raises(ValueError):
        report.memberships(dict(a=dict(rows=["q1"]), b=dict(rows=["q1"])))


def test_export_batch_paths_are_in_recipe_order_and_physically_unique(tmp_path):
    x = dict(s=13, pos=[0, 2], slots=[0, 2], direct=True, order=[1, 0])
    docs = {"r":dict(rows=[dict(s=13, u="file:///d:/dir/a")])}
    report.export_batches(tmp_path, {"test":dict(rows=["r0"])}, {"r0":x}, docs)
    path = tmp_path/"final_batches.jsonl"
    record = json.loads(path.read_bytes())
    assert record["images"] == ["file:///d:/dir/a_2.png", "file:///d:/dir/a_0.png"]
    with pytest.raises(ValueError):
        report.export_batches(tmp_path, {"a":dict(rows=["r0", "sx1"])},
                              {"r0":x, "sx1":dict(x,urls=record["images"])}, docs)
    assert json.loads(path.read_bytes()) == record


def test_report_is_offline_and_embedded_text_cannot_close_script():
    data = dict(title="test</script><script>alert(1)</script>")
    html = report.render(data)
    assert data["title"] not in html and "__STYLE__" not in html
    raw = html.split('<script id="data" type="application/json">')[1].split("</script>", 1)[0]
    assert json.loads(raw) == data
    assert "fetch(" not in html and "XMLHttpRequest" not in html
    assert 'href="final.html"' in audit.archive.render({}, final=True)
    assert 'href="final.html"' not in audit.archive.render({})
