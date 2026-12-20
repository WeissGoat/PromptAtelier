from collections import Counter

from tools import legacy_compare_quality_splits as splits


def test_dedup_requires_both_length_checks_and_existing_copies(monkeypatch):
    monkeypatch.setattr(splits.trial.streams, "tokens", lambda text: 225 if text.count("sky")==2 else 224)
    base = "sky, cloud, sky"
    predicted = base + ", light"
    assert splits.dedup(predicted,"sky, cloud, light",base)["tokens"]==[225,224]
    assert not splits.dedup(predicted,"cloud, sky, light",base)
    assert not splits.dedup(predicted,"sky, cloud, light","sky, cloud")
    monkeypatch.setattr(splits.trial.streams, "tokens", lambda text: 225)
    assert not splits.dedup(predicted,"sky, cloud, light",base)
    monkeypatch.setattr(splits.trial.streams, "tokens", lambda text: 224)
    assert not splits.dedup(predicted,"sky, cloud, light",base)


def test_only_complete_intersection_resolves_multiple_hits():
    a,b = dict(target="a"),dict(target="b")
    records = {0:dict(hits=[a,b]),1:dict(hits=[a]),2:dict(hits=[b]),3:dict(hits=[],hold="unknown")}
    def select(*ids):
        return dict(splits.choose(records,ids))
    assert select(0,1)[0]==dict(target="a",common=True)
    assert select(0,1,3)[0]["hold"]==splits.AMBIGUOUS
    assert select(0,1,2)[0]["hold"]==splits.AMBIGUOUS
    assert splits.classify([1,2],select(1,2))=="分属多个实验"
    assert splits.classify([0,1,3],select(0,1,3))=="部分确认"
    assert splits.classify([0,1],select(0,1))=="整组同一归属"
    assert splits.classify([0,3],select(0,3))=="暂留"


def test_replay_requires_matching_edits_and_two_direct_seeds(tmp_path,monkeypatch):
    # A regex deleting all occurrences reconstructs the same target from a
    # double deletion. Those are different observed edits.
    monkeypatch.setattr(splits.review,"MINIMUM",2)
    group = dict(slots=[0,1],wanted=[1])
    data = dict(groups=[group,group],rows=[
        [g,n,str(tmp_path),seed,["a.png","b.png"]]
        for n,(g,seed) in enumerate(((0,10),(0,20),(0,30),(0,40),(0,50),(0,60),(1,70),(0,10)))])
    def pair(n):
        source = "head, sky, blue_cloud"
        if n==3:
            source = "head, sky, sky, blue_cloud"
        target = "head, blue cloud" if n in (4,6) else "head, blue_cloud"
        return [dict(png_text=dict(Source=splits.rec.LEGACY),parameters=dict(
            prompt=p,uc="negative",seed=data["rows"][n][3],width=832,height=1216,steps=28,
            sampler="k_euler",scale=6 if n==5 and j==1 else 5))
            for j,p in enumerate([source,target])]
    monkeypatch.setattr(splits.Inspector,"raw",lambda self,n:pair(n))
    variant = dict(id="1",role="variant",promptDiff=dict(regexReplaces=[dict(pattern="sky,",replacement="")]))
    e = dict(seeds=2,source=0,plan=[dict(id="0",role="baseline"),variant],ids=[0,1],overrides={},orders={})
    profile = "test"
    sig = splits.shape(profile,((("head","sky","blue cloud"),("head","blue cloud")), (("negative",),)*2))
    f = dict(profile=profile,shape=sig,block="block",checks={"1":dict(paired=True)},kept=[0,1],missing=[])
    features = {n:f for n in range(8)}
    decisions = {n:dict(state=splits.review.KEEP) for n in range(8)}
    def inspector():
        return splits.Inspector(tmp_path,data,features,{"main":e},decisions,None,
                                splits.rec.v2.CompareV2Store(root=tmp_path))
    check = inspector()
    assert check.inspect(2)["hits"][0]["proof"]==[0,1]
    assert check.inspect(3)["hold"]==splits.CHANGED
    assert check.inspect(4)["hits"][0]["evidence"][1]["reason"]=="下划线与空格"
    assert not check.inspect(5)["hits"]  # prompt matches but scale changed
    assert not check.inspect(6)["hits"]  # anomaly without same-worker control
    assert not check.inspect(7)["hits"]  # seed already used by a control
    e["overrides"]={1:True}
    assert not inspector().inspect(2)["hits"]


def test_refinement_preserves_unconfirmed_rows_and_retires_invalidated_proofs(monkeypatch):
    rev = splits.review
    data = dict(rows=[[0,i,"folder",i,[]] for i in range(6)])
    exps = dict(main=dict(seeds=30,overrides={}),small=dict(seeds=3,overrides={}))
    decisions = {i:dict(state=rev.KEEP,target="main" if i<2 else "small") for i in range(5)}
    decisions[5]=dict(state=rev.SHORT,target="small",proof=[2,4],rule="shape")
    features = {i:dict(status=splits.q.NORMAL,profile="p") for i in range(6)}
    features[5]["status"]=splits.q.LENGTH
    summary = dict(states=Counter(d["state"] for d in decisions.values()),discarded=0)
    hit = dict(target="main",proof=[0,1],check="有序改动",evidence={})
    picked = {2:hit,3:dict(hit,evidence={"1":dict(reason="动作节点同词")}),
              4:dict(hold=splits.CHANGED),5:dict(hold=splits.DIFFERENT)}
    monkeypatch.setattr(splits,"scan",lambda *args:({"small":[2,3,4]},{5:"small"},picked))
    *_, updated, totals = splits.refine(None,data,features,None,exps,decisions,summary)
    assert updated[2]["target"]=="main" and updated[2]["state"]==rev.KEEP
    assert updated[3]["state"]==splits.ANOMALY and totals["discarded"]==1
    assert updated[4]["target"]=="small" and updated[4]["state"]==rev.KEEP
    assert updated[5]["state"]==rev.UNRESOLVED and "proof" not in updated[5]
    assert updated[5]["split"]["priorProof"]==[2,4]
    assert decisions[5]["state"]==rev.SHORT and decisions[2]["target"]=="small"
