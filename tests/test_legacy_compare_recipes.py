import base64
from pathlib import Path

from tools import legacy_compare_recipes as recipes
from tools import legacy_compare_recipe_report as report


def image(tmp_path, text, negative="old", model="NovelAI Diffusion V4.5", **extra):
    params = dict(prompt=text, uc=negative, width=832, height=1216, seed=45,
                  steps=28, sampler="k_euler", scale=5, cfg_rescale=0)
    params.update(extra)
    return recipes.image({"parameters":params, "png_text":{"Source":model}},tmp_path)


def test_shared_rule_and_offline_request_check(tmp_path):
    store = recipes.v2.CompareV2Store(tmp_path)
    rows = [[image(tmp_path, f"{name}, head, tail"),
             image(tmp_path, f"{name}, head, new, tail"),
             image(tmp_path, f"{name}, head, tail", scale=8)]
            for name in ("a","b")]
    source, plan = recipes.choose(store,rows,[0,1,4],tmp_path)
    assert [v["id"] for v in plan] == ["0","1","4"]
    assert all(not recipes.validate(store,row,plan,source) for row in rows)
    broken = list(rows[0])
    broken[(source+1)%3] = image(tmp_path,"wrong, target")
    assert recipes.validate(store,broken,plan,source)
    assert not (tmp_path/"experiments").exists()


def test_negative_template_keeps_variable_suffix_and_multiple_controls():
    pairs = [("first, bad, tail1","target, good, tail1"), ("second, bad, tail2","target, good, tail2")]
    rule, missed = recipes.prompt_rule(pairs, negative=True)
    assert not missed
    result = recipes.v2.apply_tag_diff("second, bad, another",rule)
    assert recipes.TOKEN(result) == ["target","good","another"]


def test_repeat_edits_keep_outer_weights_and_unrelated_words():
    for pairs in [
        [("sky, bright", "sky, {bright}"), ("{{blue, bright}}", "{{blue, {bright}}}"),
         ("bright, {blue, bright}, brighter", "{bright}, {blue, {bright}}, brighter")],
        [("wide, sun, cloud", "wide, cloud"),
         ("sun, soft sun light, sunlight", "soft light, sunlight")],
        [("sky, blue_sky", "sky, {{blue_sky}}"), ("sea, blue sky", "sea, {{blue sky}}")],
        [("sky, tail", "sky, red, green, tail"),
         ("sky, tail, green", "sky, red, green, tail")],
    ]:
        rule, missed = recipes.prompt_rule(pairs)
        assert not missed
        for source, target in pairs:
            assert recipes.TOKEN(recipes.v2.apply_tag_diff(source, rule)) == recipes.TOKEN(target)


def test_moving_a_tag_does_not_erase_its_new_copy():
    pairs = [("start, a, b, c, end, red", "start, red, blue, a, b, c, end"),
             ("start, a, b, other, end, red", "start, red, blue, a, b, other, end")]
    rule, missed = recipes.prompt_rule(pairs)
    assert not missed
    assert recipes.TOKEN(recipes.v2.apply_tag_diff("start, new, end, red", rule)) == [
        "start","red","blue","new","end"]


def test_skip_entire_group_if_one_row_cannot_share_the_recipe():
    _, missed = recipes.prompt_rule([("sky", "sky, red"), ("sky", "sky, green")])
    assert missed == 1
    good = dict(count=3, passed=3, failed=[])
    partial = dict(count=3, passed=2, failed=[1])
    snapshot = dict(groups=[good,partial],gallery="source")
    assert report.ready_only(snapshot) == dict(groups=[good],gallery="source")
    assert snapshot["groups"] == [good,partial]


def test_history_evidence_requires_exact_spelling_or_verified_context(monkeypatch):
    def check(predicted, target):
        return recipes.override_evidence({}, 0, 0, 1, "light, focus, head, tail", predicted, target)
    assert check("blue_sky, {red}", "blue sky, {red}") == {"reason":"下划线与空格"}
    assert not check("blue_sky, {red}", "blue sky, red")
    assert not check("blue_sky, red", "red, blue sky")
    assert not check("blue_sky", "Blue sky")
    monkeypatch.setattr(recipes.review, "action_tags", lambda *args, **kw: (None, ()))
    assert not check("head, tail", "head, focus, tail")
    monkeypatch.setattr(recipes.review, "action_tags",
                        lambda *args, **kw: ("action", ("head", "focus", "tail")))
    proof = check("head, tail", "head, focus, tail")
    assert proof["action"] == "action" and proof["word"] == "focus"
    assert not check("head, tail", "focus, head, tail")
    assert not check("head, tail", "head, focus, focus, tail")
    assert not check("head, tail", "head, light, tail")


def test_style_boundaries_both_sides_and_all_three_lines(tmp_path):
    artist = tmp_path / "style"
    artist.mkdir()
    (artist/"tags.txt").write_text("head, style_end\nmiddle\ntail\n=\nuc, avoid\n", "utf-8")
    edges = recipes.style_edges("style", tmp_path)
    assert edges["left","style end"] == 1 and edges["right","middle"] == 2
    assert edges["right","tail"] == 3 and ("left","avoid") not in edges
    assert not recipes.style_edges("../style",tmp_path)
    pairs = [(f"head, style_end, {name}, tail", f"head, style_end, soft, {name}, bright, tail")
             for name in ("sky","cloud")]
    rule, used = recipes.style_rule(pairs, {}, edges)
    assert [(a["segment"],a["edge"]) for a in used] == [(1,"后"),(3,"前")]
    assert recipes.TOKEN(recipes.v2.apply_tag_diff("head, style_end, star, tail",rule)) == [
        "head","style_end","soft","star","bright","tail"]
    assert not recipes.style_rule(pairs + [("tail, tail", "bright, tail, tail")], {}, edges)
    assert not recipes.style_rule(pairs + [("star, tail", "star, tail, bright")], {}, edges)


def test_style_spelling_and_different_insertion_orders():
    pairs = [(f"{name}_sky, year_2023, tail", f"{name} sky, year_2023, soft, bright, tail")
             for name in ("blue","gray")]
    edges = {("right","tail"):3}
    rule, _ = recipes.style_rule(pairs, {}, edges)
    for a,b in pairs:
        assert recipes.TOKEN(recipes.v2.apply_tag_diff(a,rule)) == recipes.TOKEN(b)
    different = [("sun, cloud","sun, bright, soft, cloud")]
    assert not recipes.style_rule(pairs + different, {}, edges)
    notes = report.insertion_notes(pairs + different, 1)
    assert len(notes) == 2 and "顺序不同" in notes[1]


def test_duplicate_evidence_preserves_weight_order_and_action_context(monkeypatch):
    def check(base, predicted, target, action=()):
        monkeypatch.setattr(recipes.review, "action_tags", lambda *args, **kw: ("node",action))
        return recipes.override_evidence({}, 0, 0, 1, base, predicted, target)
    block = "{sky}, sun, cloud, {sky}, sun"
    assert check(block, block, "{sky}, sun, cloud")["reason"] == "底图重复词去重"
    assert not check("sun, cloud", "sun, cloud, sun", "sun, cloud")
    assert not check(block, block, "{sky}, sun, cloud, sky")
    assert check("sky", "sky, {{Sky}}", "{{Sky}}", ("sky",))["retained"] == "{{Sky}}"
    assert check("sky", "sky, Sky", "Sky", ("sky",))["reason"] == "大小写去重"
    assert not check("sky", "sky, {{Sky}}", "{{Sky}}")
    assert not check("sky", "sky, {{Sky}", "{{Sky}", ("sky",))
    assert not check("sky", "sky, {{Sky}}", "Sky", ("sky",))
    base = "a, sky, b, c"
    target = "a, sky, b, sky, c"
    assert check(base,base,target,("a","sky","b","sky","c"))["reason"] == "动作节点重复词"
    assert not check(base,base,target,("a","sky","z","sky","c"))


def test_historical_overrides_are_cell_scoped_and_revalidated(tmp_path, monkeypatch):
    def meta(prompt, scale=5):
        return dict(parameters=image(tmp_path, prompt, scale=scale)[1],
                    png_text={"Source":"NovelAI Diffusion V4.5"})
    raw = [
        [meta("bright, sky"), meta("sky")],
        [meta("bright, blue_sky"), meta("blue sky")],
        [meta("bright, blue_sky"), meta("blue sky", scale=7)],
        [meta("bright, blue_sky"), meta("green sky")],
    ]
    monkeypatch.setattr(recipes.pack, "read_pack", lambda _: iter(raw))
    store = recipes.v2.CompareV2Store(tmp_path)
    plan = [dict(recipes.studio.BASE, id="0"),
            dict(id="2", role="variant", promptDiff={"removed":["bright"]})]
    e = dict(slots=[0,2], samples=[dict(prefix=f"file:///row{i}") for i in range(len(raw))])
    result = recipes.evaluate(tmp_path, None, e["slots"], 0, plan, store, len(raw), history=e)
    cell, = result["historyOverrides"]
    assert cell["batch"] == 1 and cell["slot"] == 2 and cell["seed"] == 45
    assert cell["targetImage"] == "file:///row1_2.png"
    assert cell["cellOverride"] == {"prompt":"blue sky"}
    assert result["failed"] == [2,3] and result["plan"] == plan
    assert "scale" in next(iter(result["counts"][1]))
    new = [image(tmp_path,"bright, new_sky"), image(tmp_path,"new_sky")]
    assert not recipes.validate(store,new,plan,0)


def test_planner_rejects_duplicate_column_and_checks_parameter_precision(tmp_path):
    store = recipes.v2.CompareV2Store(tmp_path)
    a = image(tmp_path,"old")
    b = image(tmp_path,"new")
    plan,_ = recipes.propose([[a,b,b]], [0,1,2], 0, tmp_path)
    assert recipes.validate(store,[a,b,b],plan,0) == {2:"与其他列重复"}
    legacy = image(tmp_path,"test", model=recipes.LEGACY, skip_cfg_above_sigma=59.047226)
    assert legacy[0]["model"] == "nai-diffusion-3"
    assert recipes.validate(store,[legacy],[recipes.studio.BASE],0) == {}


def test_full_precision_reaches_generated_request_and_planner(tmp_path):
    store = recipes.v2.CompareV2Store(tmp_path)
    def original(sigma, scale=5.000001, rescale=0.1234567):
        return image(tmp_path, "same", scale=scale, cfg_rescale=rescale, skip_cfg_above_sigma=sigma)
    row = [original(88.87784456804029), original(88.87784456804028),
           original(88.87784456804029, scale=5.000002),
           original(88.87784456804029, rescale=0.1234568), original(None)]
    plan, _ = recipes.propose([row], list(range(len(row))), 0, tmp_path)
    assert recipes.validate(store, row, plan, 0) == {}
    for target in row[1:]:
        _, meta = recipes.v2._folder_variant_key(row[0][0], target[0])
        assert meta["paramOverrides"]
        variant = dict(id="folder", role="variant", paramOverrides=meta["paramOverrides"])
        assert recipes.validate(store, [row[0],target], [recipes.studio.BASE,variant], 0) == {}


def test_empty_wal_does_not_invalidate_cached_results(tmp_path):
    (tmp_path/"task_samples.sqlite3").write_bytes(b"database")
    stamp = recipes.pack.snapshot(tmp_path)
    wal = tmp_path/"task_samples.sqlite3-wal"
    wal.touch()
    assert recipes.pack.snapshot(tmp_path) == stamp
    wal.write_bytes(b"updates")
    assert recipes.pack.snapshot(tmp_path) != stamp


def test_vibe_positions_and_binary_hydration(tmp_path):
    def reference(item):
        return base64.b64encode(item).decode("ascii")
    a,b,c = map(reference,[b"first",b"second",b"third"])
    def with_refs(refs):
        return image(tmp_path,"base",reference_image_multiple=refs,reference_strength_multiple=[.1,.2])
    row = [with_refs([a,b]), with_refs([a,c])]
    plan, _ = recipes.propose([row],[0,1],0,tmp_path)
    assert not recipes.validate(recipes.v2.CompareV2Store(tmp_path),row,plan,0)
    paths = plan[1]["vibeOverride"]["paths"]
    assert [Path(p).read_bytes() for p in paths] == [b"first",b"third"]
    labels = report.vibe_labels([a,b],[a,c],([.1,.2],[.1,.2]))
    assert len(labels)==1 and labels[0][0]=="替换 Vibe 2"
