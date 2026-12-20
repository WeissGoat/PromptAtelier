from contextlib import closing
from hashlib import sha256
import json
import zlib

import pytest

from tools import legacy_compare_archive as archive
from tools import legacy_compare_archive_styles as styles

review, fit, source = archive.review, archive.fit, archive.source


def test_remaining_scan_resumes_with_an_empty_image_and_separate_bucket(tmp_path,monkeypatch):
    (tmp_path/source.BUCKET).mkdir()
    names=["a.png","b.png"]
    for name in names:
        (tmp_path/name).write_bytes(b"png")
    data=dict(groups=[dict(examples=[])],rows=[[0,0,str(tmp_path),11,names]],token="scope")
    calls=[]
    def metadata(file):
        calls.append(file.name)
        if len(calls)==2:
            raise ValueError("incomplete")
        return {"parameters":{"seed":11,"prompt":file.name}}
    monkeypatch.setattr(source.jobs,"metadata",metadata)
    for _ in range(3):
        source.scan.scan(tmp_path,data,1,False,bucket=source.BUCKET)
    assert calls==names*2
    with closing(source.metadata(tmp_path,data)) as db:
        body,error=db.execute("select body,error from batches").fetchone()
        assert not error and len(json.loads(zlib.decompress(body)))==2
    assert not (tmp_path/"quality").exists()
    with pytest.raises(ValueError):
        source.metadata(tmp_path,dict(data,token="another"))


def test_active_respects_order_and_rejects_inactive_positive_branch():
    item=dict(source=0,plan=[{},dict(promptDiff={"removed":["x"]},negativeDiff={"added":["bad"]})])
    assert not fit.active(item,[1,0],[["same","bad"],["same",""]])
    assert fit.active(item,[1,0],[["changed","bad"],["same",""]])
    assert fit.active(dict(source=0,plan=[{},dict(negativeDiff={"added":["bad"]})]),
                      [1,0],[["same","bad"],["same",""]])


def test_broad_reverse_deletion_and_shared_prior_plans():
    observed={"x":dict(direct=["a"],all=["a","b"]),"y":dict(direct=["c"],all=["c"])}
    x=["x",[0,1]]
    y=["y",[0,1]]
    assert fit.observed_hits([x],observed,{"x":"unseen"},None)==([],[])
    assert fit.observed_hits([x],observed,{"x":"b"},None)==([x],[])
    assert fit.observed_hits([x,y],observed,{"x":"b","y":"c"},None)==([y],[y])
    assert fit.observed_hits([x,y],observed,{"x":"a","y":"c"},None)==([x,y],[x,y])


@pytest.mark.parametrize("seeds,expected",[(29,fit.AMBIGUOUS),(30,fit.SHARED)])
def test_multiple_prior_recipes_never_pick_an_arbitrary_owner(tmp_path,seeds,expected):
    (tmp_path/"type_discarded.json").write_text('{"rows":[]}',encoding="utf8")
    data=dict(groups=[dict(size=1)],rows=[[0,0,"dir",4,[]]])
    features={0:dict(hits=[["a",[0,1]],["b",[0,1]]],observed=["a","b"])}
    catalog={k:dict(stage="stable",seeds=n) for k,n in (("a",30),("b",seeds))}
    exps,decisions=fit.assign(tmp_path,data,features,catalog,[])
    assert not exps and decisions[0]==dict(state=expected,matches=["a","b"])


def test_never_count_assisted_or_reassigned_as_controls():
    rows=[[0,n,"dir",n,[]] for n in range(6)]
    exps={"a":dict(stage="new",ids=list(range(6)),orders={2:[1,0]},overrides={3:True},seeds=3)}
    decisions={n:dict(state=fit.KEEP,target="a") for n in range(6)}
    decisions[3]["state"]=fit.CORRECTED
    decisions[4]["note"]="common"
    decisions[5]["rule"]="direct"
    controls,subjects=review.cohort(rows,exps,decisions,2)
    assert controls=={"a":[0,1]} and not subjects
    assert [n for n,r in decisions.items() if archive.direct(r)]==[0,1,2]


def test_anomaly_requires_proof_and_enough_normal_seeds():
    rows=[[1,i,"dir",i,[]] for i in range(4)]
    old=dict(state=fit.KEEP,target="small")
    result=dict(target="a",proof=[0,1],check="ordered",evidence={"1":dict(reason="duplicate")})
    def decide(seeds):
        return review.decide(2,old,result,rows,{n:dict(profile="p") for n in range(4)},{},
                             {"a":{0,1}},{"a":seeds},"single")
    assert decide(29)["target"]=="small"
    assert decide(30)["state"]==review.splits.ANOMALY
    rows[0][0]=3
    with pytest.raises(ValueError):
        decide(30)
    rows[0][0]=1
    rows[1][3]=rows[2][3]
    with pytest.raises(ValueError):
        decide(30)


def test_portable_asset_and_exact_parameter_preservation(tmp_path):
    assets=tmp_path/"recipe_assets"
    assets.mkdir()
    raw=b"reference"
    file=tmp_path/(sha256(raw).hexdigest()+".bin")
    file.write_bytes(raw)
    v=dict(vibeOverride=dict(paths=[str(file)]),paramOverrides=dict(scale=4.1234567893))
    plan=archive.portable([v])
    assert v["vibeOverride"]["paths"]==[str(file)]
    assert plan==fit.save_plan([v],assets)
    assert plan[0]["paramOverrides"]["scale"]==4.1234567893
    assert archive.check_assets(tmp_path,[dict(plan=plan)])==[file.name]
    (assets/file.name).write_bytes(b"bad")
    with pytest.raises(ValueError):
        archive.check_assets(tmp_path,[dict(plan=plan)])


def test_archive_does_not_publish_incomplete_scope_or_render_raw_tags():
    with pytest.raises(ValueError,match="partial"):
        archive.assemble(None,dict(rows=[None]),{},None,None,{},None,0)
    assert "</script><script>bad" not in archive.render({"word":"</script><script>bad"})


def test_missing_style_needs_a_single_empty_field_and_agreement():
    raw=[dict(png_text=x) for x in ({},{"artist":"style"},{"artist_path":"style"})]
    index,updated=styles.infer(raw,"style")
    assert index==0 and updated[0]["png_text"]["artist"]=="style"
    assert not raw[0]["png_text"]
    assert not styles.infer(raw,"unrelated")
    assert not styles.infer([raw[0],*raw],"style")
    assert not styles.infer(raw+[dict(png_text={"artist":"another"})],"style")
    assert not styles.infer(updated,"style")


def test_cross_stage_threshold_needs_original_length_proof_and_unassisted_controls():
    rows=[dict(s=i,c=0,e=0) for i in range(3)]
    rows[2].update(c=1,proof=[0,1],checks={"1":226},rule="shape")
    snapshot=dict(rows=rows,states=[archive.quality_report.review.KEEP,archive.quality_report.review.SHORT],
                  experiments=[dict(id="q",seeds=22)])
    now=dict(id="q",quality=23,extra=9,seeds=29)
    assert not archive.threshold_review(snapshot,[now])
    now["seeds"]=30
    assert [x["n"] for x in archive.threshold_review(snapshot,[now])]==[2]
    assert rows[2]["c"]==1
    rows[0]["assisted"]=True
    assert not archive.threshold_review(snapshot,[now])
    del rows[0]["assisted"]
    rows[2]["checks"]["1"]=224
    assert not archive.threshold_review(snapshot,[now])


def test_style_recovery_requires_unique_exact_replay_and_two_other_seeds(tmp_path,monkeypatch):
    raw=[dict(png_text={}),dict(png_text={"artist":"style"})]
    monkeypatch.setattr(styles.rem,"raw",lambda _:raw)
    monkeypatch.setattr(styles.rem,"cache",None,raising=False)
    monkeypatch.setattr(styles.rem,"store",None,raising=False)
    monkeypatch.setattr(styles.rec,"image",lambda m,_:m)
    monkeypatch.setattr(styles.rem.match,"edits",lambda values:[])
    monkeypatch.setattr(styles.jobs,"inspect_row",lambda *args,**kw:dict(
        slots=[0,1],artists=["style"],characters=[],model="model",types=["参数"],edits=[[{},{}]]))
    monkeypatch.setattr(styles,"signature",lambda _:1)
    def replay(store,values,plan,src):
        assert values==raw
        return {} if plan=="pass" else {1:"different"}
    monkeypatch.setattr(styles.rec,"validate",replay)
    path=tmp_path/"result.json"
    def check(seeds,plans):
        controls={k:{s:i for i,s in enumerate(seeds)} for k in plans}
        entries=[(4,[0,4,"dir",42,["a","b"]])]
        styles.try_group((path,"style",[0,1],entries,{1:controls},{k:(0,p) for k,p in plans.items()}))
        return json.loads(path.read_bytes())
    assert not check([42,2],{"a":"pass"})
    assert not check([1,2],{"a":"miss"})
    assert not check([1,2],{"a":"pass","b":"pass"})
    assert check([42,1,2],{"a":"pass","b":"miss"})["4"]["proof"]==[1,2]
