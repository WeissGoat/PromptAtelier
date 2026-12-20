from tools import legacy_compare_type_review as review


def audit_row(**changes):
    return dict({"slots":[0,1], "artists":["A"], "characters":["one"]}, **changes)


def hit(key, order=(0,1)):
    return dict(id=key, order=list(order))


def test_discard_needs_one_full_mapping_and_enough_clean_seeds():
    targets = {"a":dict(seeds=30), "b":dict(seeds=29)}
    a, b = hit("a"), hit("b")
    r = audit_row()
    assert review.decide(r,[a],[],targets)["state"] == "废弃"
    assert review.decide(r,[b],[],targets)["state"] == "旧实验样本少"
    assert review.decide(r,[a,b],[],targets)["state"] == "多个匹配"
    common = review.shared_match([[a,b],[a]])
    assert review.decide(r,[a,b],common,targets)["target"] == "a"
    assert review.shared_match([[a,b],[]]) == []
    assert review.shared_match([[a],[hit("a",(1,0))]]) == []
    for row in [audit_row(artists=[review.jobs.MISSING]), audit_row(slots=[1,2]),
                audit_row(characters=["one","two"])]:
        assert review.decide(row,[a],[],targets)["state"] == "待核对"


def test_no_group_wide_claim_for_mixed_matches_or_partial_fit():
    rows = [audit_row(),audit_row(),audit_row()]
    check = dict(hits=[[hit("a")],[hit("b")],[]],
                 fits=[dict(indices=[0,1],failed={},assisted={})])
    assert review.group_state(check,rows,[]) == "部分命中旧实验"
    check["hits"][2] = [hit("b")]
    assert review.group_state(check,rows,[]) == "分别命中不同旧实验"
    check["fits"][0]["indices"].append(2)
    assert review.group_state(check,rows,[]) == "可共用新配方"
    check["fits"][0]["assisted"] = {"0":["下划线与空格"]}
    assert review.group_state(check,rows,[]) == "需历史单元格修正"


def test_length_probe_is_diagnostic_and_requires_both_boundaries(monkeypatch):
    words = ["sound_effects","absurdres",review.ANCHOR,"tail"]
    monkeypatch.setattr(review.streams,"tokens",lambda _:224)
    assert not review.length_probe(words)["reproduced"]
    monkeypatch.setattr(review.streams,"tokens",lambda _:225)
    assert review.length_probe(words)["reproduced"]
    assert not review.length_probe(words+["blush"])["reproduced"]
    assert review.length_probe(words+["faceless_male"])["spellingOnly"]
    assert review.length_probe(words[2:]) is None
    assert review.length_probe(words+["8K"]) is None
    assert review.length_probe(words+[review.ANCHOR]) is None


def test_word_evidence_locates_variation_on_each_side():
    def sample(a,b):
        return dict(raw=[dict(parameters=dict(prompt=w,uc="")) for w in (a,b)])
    batch = [sample("head, blue","head, red"), sample("head","head")]
    varied = [(1,"正面","-","blue"),(1,"正面","+","red")]
    proof = review.word_evidence(batch,[0,1],varied)
    assert [(p["side"],p["before"],p["after"]) for p in proof] == [
        ("仅底图",[0,1],[0]), ("仅变体",[0],[0,1])]


def test_replay_requires_original_parameters_even_with_same_tag_difference(tmp_path):
    rec = review.rec
    def image(prompt, scale):
        p = dict(prompt=prompt,uc="bad",seed=42,steps=28,scale=scale,width=832,height=1216,sampler="k_euler")
        return rec.image(dict(parameters=p,png_text={"Source":rec.LEGACY}), tmp_path)
    store = rec.v2.CompareV2Store(root=tmp_path)
    r = audit_row()
    s = dict(model=rec.LEGACY, edits=[[{},{}]])
    row = [image("head, tail",5),image("head, tag, tail",5)]
    plan, _ = rec.propose([row],[0,1],0,tmp_path)
    target = dict(artist="A",model=rec.LEGACY,params=[{},{}],source=0,plan=plan)
    index = review.index_plans({"a":target})
    assert review.existing(store,r,s,row,index) == [hit("a")]
    assert not review.existing(store,r,s,[row[0],image("head, tag, tail",6)],index)
    assert not review.existing(store,r,s,[row[0],image("head, tail, tag",5)],index)
    assert not review.existing(store,audit_row(artists=["B"]),s,row,index)
