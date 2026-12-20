from tools import legacy_compare_analysis as analysis


def test_moving_weight_boundary_is_not_just_reordering_tags():
    assert analysis.action(("5::", "a", "b", "::"), ("5::", "a", "::", "b")) == "权重或括号"
    assert analysis.action(("a", "b"), ("b", "a")) == "仅换序"
    assert analysis.action(("b", "a"), ("a", "b", "x")) == "替换或多项"
    assert analysis.action(("a", "b"), ("a", "b", "b")) == "仅添加"


def test_negative_suffix_must_be_shared_including_control():
    row = {"负面": (("a", "tail"), ("b", "tail"), ("c", "tail"))}
    assert analysis.negative_core(row) == (("负面", (("a",), ("b",), ("c",))),)
    row["负面"] = (("a",), ("b", "tail"), ("c", "tail"))
    assert analysis.negative_core(row) == (("负面", row["负面"]),)


def test_parameter_controls_include_neighboring_variants():
    edits = [({}, {"p": [None, 19]}), ({}, {"p": [None, 19], "q": [0, 0.3]})]
    pairs = analysis.parameter_controls(edits, [0, 1, 4])
    assert len(pairs) == 2 and pairs[1].startswith("1 → 4 号　q")


def test_triage_uses_folded_destination_without_claiming_unchecked_batches():
    row = dict(slots=[0, 1], artists=["a"], characters=["c"], types=["负面"])
    group = dict(task="task", worker="1", slots=[0, 1], size=50, after="仅类型一致",
                 rows=[dict(row, content="a"), dict(row, content="b")])
    item = analysis.triage(group, {"a":"a", "b":"a"})
    assert item["label"] == "全部样本指向同组" and item["hits"] == {"a":2}
    assert item["sampled"] == 2 and item["size"] == 50
    group["rows"].append({"error":"missing"})
    assert analysis.triage(group, {"a":"a", "b":"a"})["label"] == "样本有异常"
