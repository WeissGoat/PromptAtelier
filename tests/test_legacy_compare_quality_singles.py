from collections import Counter

import pytest

from tools import legacy_compare_quality_singles as singles

review = singles.review
splits = singles.splits


def test_single_seed_scope_follows_retained_rows_only():
    rows = [[0,i,"folder",seed,[]] for i,seed in enumerate([10,11,12,13,14,14,15,16,17])]
    decisions = {i:dict(state=review.KEEP,target=key) for i,key in enumerate(
        ["main","main","main","small","one","one","main","main","main"])}
    decisions[2]["state"]=splits.ANOMALY
    decisions[6]["rule"]="splitDirect"
    decisions[7]["note"]="ambiguous"
    exps = dict(main=dict(ids=[0,1,7,8],overrides={8:True},orders={}),
                small=dict(ids=[2,3,6],overrides={},orders={}),one=dict(ids=[4,5],overrides={},orders={}))
    single,controls = singles.cohort(rows,exps,decisions)
    assert single=={"small":[3],"one":[4,5]}
    assert controls=={"main":[0,1]}


def test_single_seed_disposal_uses_frozen_evidence_and_retains_previous_review(monkeypatch):
    rows = [[0,n,"folder",n,[]] for n in range(34)]
    rows[29][3]=rows[28][3]
    decisions = {n:dict(state=review.KEEP,target="main" if n<30 else str(n)) for n in range(34)}
    decisions[32]["split"]=dict(original="32",reason=splits.CHANGED,length=False)
    exps = {"main":dict(seeds=30,ids=list(range(30)),overrides={},orders={})}
    features = {n:dict(status=singles.q.NORMAL,profile="profile") for n in range(34)}
    direct = dict(target="main",proof=[0,1],check="有序改动",evidence={})
    picked = {30:direct,31:dict(direct,evidence={"1":dict(reason="动作节点同词")}),
              32:dict(hold=splits.AMBIGUOUS,matches=["main","another"]),33:dict(hold=splits.DIFFERENT)}
    monkeypatch.setattr(singles,"scan",lambda *args:picked)
    def run():
        summary = dict(states=Counter({review.KEEP:34}),active=5,discarded=0)
        return singles.refine(None,dict(rows=rows),features,None,exps,decisions,summary)[-2:]
    result,summary = run()
    assert result[30]["target"]=="main" and result[30]["state"]==review.KEEP
    assert result[31]["target"]=="31" and result[31]["single"]["reason"]==singles.INSUFFICIENT
    assert result[31]["single"]["seeds"]==29  # a newly accepted row cannot trigger a discard
    assert result[32]["split"]==decisions[32]["split"] and "single" not in decisions[32]
    assert result[32]["single"]["matches"]==["main","another"]
    assert summary["active"]==4 and summary["discarded"]==0
    rows[29][3]=29
    result,summary = run()
    assert result[31]["state"]==splits.ANOMALY and result[31]["target"]=="main"
    assert summary["active"]==3 and summary["discarded"]==1
    assert summary["singleReview"]["remaining"]==2
    rows[31][0]=1
    with pytest.raises(ValueError,match="Invalid controls"):
        run()


def test_interrupted_review_resumes_only_missing_parts(tmp_path):
    class Engine:
        def __init__(self):
            self.calls=[]
        def inspect(self,n):
            self.calls.append(n)
            if self.calls==[1,2,3]:
                raise RuntimeError("interrupted")
            return dict(hits=[],hold=splits.DIFFERENT)
    engine=Engine()
    with pytest.raises(RuntimeError,match="interrupted"):
        splits.checkpoints(tmp_path,engine,[1,2,3,4],size=2)
    records=splits.checkpoints(tmp_path,engine,[1,2,3,4],size=2)
    assert set(records)=={1,2,3,4}
    assert engine.calls==[1,2,3,3,4]
