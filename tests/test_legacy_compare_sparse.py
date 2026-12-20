from __future__ import annotations

import pytest

from tools import legacy_compare_sparse_report as report
from tools import legacy_compare_sparse_rules as rules
from tools import legacy_compare_sparse_context as context
from tools import legacy_compare_sparse_recheck as recheck

verify,match=report.verify,report.match
secondary=verify.secondary


def test_signatures_match_permuted_variants_and_exclude_unchanged_subjects():
    def sig(name,second="a,a",scale=1.000001,vibe="ref",negative="bad"):
        return match.signature(dict(p=[name,name+","+second,name+",b"],n=["",negative,""],
                                    params=[{},dict(scale=scale,vibe=vibe),{}]))
    reference=sig("one")
    another=sig("two")
    assert reference==another
    assert list(match.alignments((another[0],another[2],another[1]),reference))==[(0,2,1)]
    for changed in (sig("two","a"),sig("two","a,{a}"),sig("two",scale=1.000002),
                    sig("two",vibe="other"),sig("two",negative="worse")):
        assert not list(match.alignments(changed,reference))
    assert (1,"a",2) in match.changes(reference)


def test_move_requires_more_than_equal_word_counts():
    p=["a,b,c","a,c,b"]
    other=["a,b,c","b,a,c"]
    assert match.centered(p)==match.centered(other)
    assert match.edits(p,["",""])!=match.edits(other,["",""])
    assert match.movement(p,["",""])!=match.movement(other,["",""])


def test_same_moved_word_in_another_location_cannot_enter_main(tmp_path,monkeypatch):
    # Both operations move c. The operation summary has no absolute offsets,
    # so final replay must compare the actual token sequence too.
    p=["a,b,c","a,c,b"]
    other=["a,b,c","c,a,b"]
    assert match.edits(p,["",""])==match.edits(other,["",""])
    monkeypatch.setattr(match.rec.v2,"apply_tag_diff",lambda text,diff:p[1] if diff else text)
    main=dict(ready=True,seeds=30,source=0,plan=[dict(id="0"),dict(id="1",promptDiff="move")])
    source=dict(s=1,g="r1")
    controls=[("r2",dict(s=2)),("r3",dict(s=3))]
    actual=[(dict(prompt=t,negative=""),) for t in other]
    with pytest.raises(ValueError,match="override"):
        verify.verify_hit("r1",source,actual,hit("m"),controls,main,match.MOVE,tmp_path)


def test_action_reappearance_needs_exact_weight_and_two_neighbours():
    candidate=match.node_difference("shiny skin,x,y,z","x,y,z","x,{shiny skin},y,z")
    assert candidate and candidate[0]=="动作词重新出现"
    assert match.node_proof(candidate,("x","{shiny skin}","y"))["position"]==2
    assert not match.node_proof(candidate,("x","shiny skin","y"))
    assert not match.node_proof(candidate,("x","{shiny skin}","w"))
    assert not match.node_difference("x,y,z","x,y,z","x,{shiny skin},y,z")


def hit(k,seeds=30,request="same",anomaly=False):
    return dict(target=k,seeds=seeds,request=request,order=[0,1],
                evidence={"1":dict(reason="旧版去重")} if anomaly else {},proof=["r2","r3"])


def test_ambiguity_and_threshold_do_not_pick_an_arbitrary_main():
    pick=lambda *hits: match.decision(hits,match.NO_PROOF)
    assert pick()["state"]==match.HOLD
    assert pick(hit("m",29,anomaly=True))["state"]==match.HOLD
    assert pick(hit("m",30,anomaly=True))["state"]==match.DISCARD
    assert pick(hit("a"),hit("b",29))["state"]==match.HOLD
    assert pick(hit("a"),hit("b",request="different"))["state"]==match.HOLD
    shared=pick(hit("a"),hit("b"))
    assert shared["state"]==match.DISCARD and "target" not in shared
    direct=pick(hit("a"),hit("b",anomaly=True))
    assert direct["target"]=="a" and direct["state"]==match.MOVE
    assert verify.apply_policy(direct,{"a":dict(stage="stable",seeds=29)})["state"]==match.MOVE
    assert verify.apply_policy(direct,{"a":dict(stage="stable",seeds=30)})["state"]==match.DISCARD


def test_extra_tag_exceptions_require_distinct_ordered_controls_and_exact_context(monkeypatch):
    assert secondary.extra("a,b","a,b,c,a","a,b,c")["reason"]=="重复词少一份"
    assert not secondary.extra("a,b","a,b,c,c","a,b,c")
    assert not secondary.extra("a,b","a,b,c,a","a,c,b")
    monkeypatch.setattr(secondary.trial.streams,"tokens",lambda text:224)
    assert not secondary.extra("a,8k","a,8k,c","a,c")
    monkeypatch.setattr(secondary.trial.streams,"tokens",lambda text:225)
    assert secondary.extra("a,8k","a,8k,c","a,c")["word"]=="8k"
    seq=[(10,"r1",1),(12,"r2",2),(13,"r3",3)]
    assert secondary.bracket(seq,12,2)==["r1","r3"]
    assert not secondary.bracket(seq,12,1)
    def row(t,s,g=1):
        return dict(s=s,g=g,urls=[f"file:///task_{t}/image.png"])
    h=dict(hit("main",anomaly=True),between=True)
    assert verify.controls_valid(row(12,2),[row(10,1),row(13,3)],h)
    assert not verify.controls_valid(row(12,2),[row(10,1),row(13,3,2)],h)
    assert not verify.controls_valid(row(12,2),[row(10,1),row(11,3)],h)
    assert not verify.controls_valid(row(12,2),[row(10,2),row(13,3)],h)


def test_partial_retirement_keeps_other_members_and_secondary_flags():
    rows={"r4":dict(state=match.DISCARD,reason="旧版去重"),
          "r5":dict(state=match.HOLD,reason=match.NEAR,near=dict(distance=1,extra=[[1,"8k",-1]],missing=[]))}
    result=report.classify(list(rows),rows)
    assert (result["status"],result["family"],result["reason"])==(report.PARTIAL,report.NEAR,report.MASK)
    recipes={"s":dict(rows=[4,5],orders={"4":[1,0]},corrections={"4":{},"5":{}}),
             "m":dict(rows=[6],plan=[{},{}],orders={})}
    rows["r7"]=dict(hit("m"),state=match.MOVE,order=[1,0])
    recipes["s"]["rows"].append(7)
    report.revise(recipes,"r",rows,{i:dict(k="s") for i in rows})
    assert recipes["s"]==dict(rows=[5],orders={},corrections={"5":{}})
    assert recipes["m"]["rows"]==[6,7] and recipes["m"]["orders"]=={"7":[1,0]}


def test_reject_manual_override_in_a_retained_move():
    recipes={"s":dict(rows=[1]),"m":dict(rows=[],orders={},plan=[{},{}])}
    with pytest.raises(ValueError,match="direct"):
        report.revise(recipes,"r",{"r1":dict(hit("m",anomaly=True),state=match.MOVE)},{"r1":dict(k="s")})
    assert "</script><script>bad" not in report.render(dict(word="</script><script>bad"))


def test_duplicate_projection_requires_another_matching_edit_and_literal_word():
    control=["subject,blue","subject,blue,light"]
    assert rules.repeated(["base,blue,blue","base,blue,light"],control,0)=="blue"
    assert rules.repeated(["base","base,light"],["subject,blue,blue","subject,blue,light"],0)=="blue"
    assert not rules.repeated(["base,blue,blue","base,blue"],["base,blue","base,blue"],0)
    assert not rules.repeated(["base,blue,blue","base,light"],control,0)
    assert not rules.repeated(["base,{blue},blue","base,blue,light"],control,0)
    assert not rules.repeated(["base,blue,blue","base,blue,shadow"],control,0)


def test_recheck_requires_consensus_and_sufficient_normal_seeds():
    a=hit("a",request="A",anomaly=True)
    b=hit("b",request="B",anomaly=True)
    initial=dict(matches=["a","b"])
    common={(1,"sunlight",-1)}
    assert not recheck.classify([a,b],initial,set())
    assert not recheck.classify([a],initial,common)
    assert not recheck.classify([a,dict(b,seeds=29)],initial,common)
    decision=recheck.classify([a,b],initial,common)
    assert decision["state"]==match.DISCARD and "target" not in decision
    assert decision["common"]==sorted(common)
    assert rules.residuals(1,"blue,sunlight","blue")==common


def test_observations_exclude_previous_assistance_even_if_they_were_kept():
    assert context.eligible(dict(c=0,e=1))
    assert context.eligible(dict(c=2,e=1))
    for code in [1,3,4,5,6,7]:
        assert not context.eligible(dict(c=code,e=1))
    for field in ("note","rule","artistProof","order","corrections","assisted"):
        assert not context.eligible(dict(c=0,e=1,**{field:True}))


def test_direct_observations_can_be_on_one_side_but_not_for_bracketed_anomalies():
    sig=(("{}",(),()),("{}",(),()))
    rows=[["main","r1",sig,"edit",[[40,"r1",3,False],[42,"r2",4,False]]]]
    book=context.Book(dict(main=dict(artist="a",model="m")),rows)
    item=dict(g="r1",urls=["file:///task_43/img.png"],s=10)
    assert book.proof(item,"main",sig,"edit",local=True)==(["r2","r1"],False)
    assert not book.proof(item,"main",sig,"edit",bracket=True)
    assert not book.proof(dict(item,s=3),"main",sig,"edit")


def test_source_must_replay_a_historical_cleanup(monkeypatch):
    short="a,b,c"
    full="a,b,blush,c"
    actual=[short,full]
    predicted=[short,short]
    monkeypatch.setattr(match,"repair",lambda x,y:None)
    assert not rules.restore_source(short,predicted,actual)
    monkeypatch.setattr(match,"repair",lambda x,y:dict(reason="长度删词"))
    restored,info=rules.restore_source(short,predicted,actual)
    assert match.tokens(restored)==match.tokens(full) and info["word"]=="blush"
    assert not rules.restore_source(short,predicted,[short,"a,b,unrelated,c"])
    assert not rules.restore_source(short,predicted,[short,"b,a,blush,c"])


def test_round_status_distinguishes_moving_and_discarding_only_some_rows():
    rows={i:dict(state=s,reason="x") for i,s in enumerate([match.MOVE,match.DISCARD,match.HOLD])}
    assert report.classify([0,1],rows)["status"]==report.MIXED
    assert report.classify([0,2],rows)["status"]==report.PART_MOVE
    assert report.classify([1,2],rows)["status"]==report.PARTIAL
