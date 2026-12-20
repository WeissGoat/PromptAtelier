from tools import legacy_compare_review as review


def test_same_action_in_different_context_but_not_different_position_or_weight():
    assert review.aligned(("abc", "a", "b"), ("abc", "a", "x", "b"),
                          ("a", "b"), ("a", "x", "b"))
    a = ("a", "b", "c")
    assert not review.aligned(a, ("x", *a), a, (*a, "x"))
    assert not review.aligned(a, ("{x}", *a), a, ("x", *a))
    assert review.inserted_once(("head", "tail", "x"), ("head", "x", "y", "tail"),
                                ("head", "tail"), ("head", "x", "y", "tail"))
    assert not review.inserted_once(("a", "x"), ("x", "a"), ("a",), ("x", "a"))
    assert review.replay_replace(("hi", "{hi}"), ("{hi}", "{{hi}}"), ("hi",), ("{hi}",))
    assert not review.replay_replace(("hi", "{hi}"), ("{hi}", "other"), ("hi",), ("{hi}",))


def test_matching_negative_templates_are_not_folded_as_identical_recipes():
    x = {"负面": (("one",), ("t1",), ("t2",))}
    y = {"负面": (("another",), ("t1",), ("t2",))}
    reasons = review.compare_captions(x, y)
    assert reasons and any("负面词全文" in reason for reason in reasons)
    assert not review.compare_captions(x, {"负面": (("another",), ("t2",), ("t1",))})


def test_every_batch_requires_two_same_stream_witnesses_and_preserves_details():
    def group(name, count):
        return dict(id=name, artist="a", model="m", slots=[0,1], batches=count,
                    edits={"0":[[{"正面":{"+":["x"],"插入位置":[["x",1 if count==2 else 2]]}},{}]]},
                    samples=[dict(folder=f"job_1111111111_3_{i}", diff="0", seed=i) for i in range(count)])

    small, main = group("small", 2), group("main", 8)

    def read(e, i):
        return {"正面": (("base",), ("base", "x"))}

    assert review.classify(small, main, read)[0] == review.MERGE
    other = group("other", 8)
    other["edits"]["0"][0][1]["scale"] = [5, 8]
    assert not review.evidence(small, other, read)
    small["samples"][1]["folder"] = "job_1111111111_2_1"
    assert not review.evidence(small, main, read)
    main["samples"][1]["folder"] = "job_1111111111_2_1"
    assert not review.evidence(small, main, read)
    main["samples"][2]["folder"] = "job_1111111111_2_2"
    assert review.evidence(small, main, read)
    merged, = review.folded_gallery([small, main], [dict(id="small", parent="main", state=review.MERGE)])
    assert merged["batches"] == 10 and main["batches"] == len(main["samples"]) == 8
    last = merged["samples"][-1]
    assert merged["edits"][last["diff"]] == small["edits"]["0"]
    assert last["original"] == "small" and last["originalIndex"] == 1


def test_action_must_explain_destination_and_original_deletion():
    a = ("head", "x", "left", "right", "tail")
    b = ("head", "left", "x", "right", "tail")
    assert review.action_anchor(("left", "x", "right"), "x", a, b)
    assert not review.action_anchor(("wrong", "x", "right"), "x", a, b)
    assert not review.action_anchor((), "x", a, b)
    assert not review.action_anchor(("left", "x", "right"), "x", b, a)
    ref = {"正面": (("head", "x", "other"), ("head", "other"))}
    assert review.same_after_correction({"正面": (a, b)}, ref, 1, "移", "x")
    assert not review.same_after_correction({"正面": (a, (*b, "new"))}, ref, 1, "移", "x")
    assert not review.same_after_correction({"正面": (a, b)}, {"正面": (a, b)}, 1, "移", "x")


def test_weighted_insertion_keeps_weights_and_checks_all_slots():
    ref = {"正面": (("a",), ("a", "{{x}}", "y"), ("a",))}
    small = {"正面": (("a", "x"), ("a", "{{x}}", "y"), ("a", "x"))}
    assert review.same_after_correction(small, ref, 1, "-", "x")
    for variant in [("a", "{x}", "y"), ("a", "y", "{{x}}"), ("a",)]:
        changed = {"正面": (small["正面"][0], variant, small["正面"][2])}
        assert not review.same_after_correction(changed, ref, 1, "-", "x")
    assert not review.same_after_correction(dict(small, 负面=((), ("x",), ())), ref, 1, "-", "x")
    assert not review.weighted_insertion("x", ("a",), ("a", "{x}"))
    assert not review.weighted_insertion("x", ("a",), ("a", "{x", "y}"))


def test_fixed_targets_require_consensus_beyond_nearest_two():
    a = {"samples": [{"folder": "job_1"}]}
    parent = {"samples": [{"folder": f"job_{i}"} for i in range(2, 5)]}
    rows = [{"负面": (("control",), ("x",), ("y",))} for _ in parent["samples"]]

    def read(group, i):
        return {"负面": (("other",), ("x",), ("y",))} if group is a else rows[i]

    assert review.fixed_targets(a, parent, read) == 3
    rows[2]["负面"] = (("control",), ("y",), ("x",))
    assert not review.fixed_targets(a, parent, read)
    rows[2] = {**rows[0], "正面": ((), ("z",), ())}
    assert not review.fixed_targets(a, parent, read)


def test_correction_hint_requires_a_single_explainable_change():
    ref = {"正面": (("a", "x"), ("a", "{{y}}"))}
    row = {"正面": (("a", "x", "b", "c"), ("a", "{{y}}", "b", "x", "c"))}
    assert review.correction_hint(row, ref) == (1, "移", "x")
    assert not review.correction_hint(row, {"正面": (("a", "x"), ("a", "{y}"))})
    assert not review.correction_hint(dict(row, 负面=((), ("z",))), ref)


def test_all_groups_use_direct_witnesses_without_origin_or_size_gate():
    def group(sid, n, job="same"):
        return dict(id=sid, artist="artist", model="m", slots=[0,1], batches=n,
                    types=["正面"], edits={"0":[[{"正面": {"+":["x"]}},{}]]},
                    samples=[dict(folder=f"{job}_1_{i}", diff="0") for i in range(n)])

    def read(e, i):
        return {"正面": (("a",), ("a", "x"))}

    big, medium, small, other = group("a", 12), group("b", 9), group("c", 6), group("d", 10, "other")
    data = [small, medium, big, other]
    rows = review.review_all(data, [], read)
    merged = {r["id"]:r["parent"] for r in rows if r["state"] == review.MERGE}
    assert merged == {"b":"a", "c":"a"}
    assert len(rows) == 4 and not next(r for r in rows if r["id"] == "d")["candidates"]
    folded = review.folded_gallery(data, rows)
    assert sum(s.get("expanded", False) for e in folded for s in e["samples"]) == 15

    # One unsupported source blocks folding the whole group.
    small["samples"][-1]["folder"] = "other_1_1"
    rows = review.review_all(data, [], read)
    assert next(r for r in rows if r["id"] == "c")["state"] != review.MERGE


def test_all_groups_do_not_chain_through_a_folded_group(monkeypatch):
    def group(sid, count):
        return dict(id=sid, artist="a", model="m", slots=[0,1], batches=count,
                    types=["正面"], edits={"0":[[{},{}]]},
                    samples=[dict(folder=f"job_{i}") for i in range(count)])

    def check(e, parent, read, root):
        if (e["id"], parent["id"]) in {("b","a"), ("c","b")}:
            return dict(state=review.MERGE, reason="ok", links=[[0,1]]*e["batches"])
        return dict(state=review.CHECK, reason="no")

    monkeypatch.setattr(review, "check_pair", check)
    rows = review.review_all([group("a", 9), group("b", 7), group("c", 6)], [], None)
    assert [(r["id"],r["parent"]) for r in rows if r["state"] == review.MERGE] == [("b","a")]
