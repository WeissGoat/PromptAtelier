import pytest

from tools import legacy_compare_discard as discard


def sample_data():
    rows = [dict(seed=i, folder=f"job_{i}", prefix=f"file:///img{i}", diff=str(i)) for i in range(3)]
    rows[1].update(original="child",originalIndex=0)
    e = dict(id="kept", samples=rows, batches=3, slots=[0,2], legacy=[0,1,2],
             edits={"0":[], "1":[], "2":[]}, folded=1)
    overrides = [dict(batch=i, seed=i, sourceImage=f"file:///img{i}_0.png",
                      targetImage=f"file:///img{i}_2.png",slot=2) for i in (1,2)]
    g = dict(id="kept", count=3,passed=3,failed=[],source=0,historyOverrides=overrides)
    row = dict(id="kept",index=1,original="child",folder="job_1",seed=1,
               state=discard.cleanup.DROP,category="test",note="batch")
    return e,g,row


def test_trim_reindexes_overrides_keeps_original_links_untouched():
    e,g,row = sample_data()
    gallery,recipe = discard.trim(e,g,{1:row})
    assert [s["seed"] for s in gallery["samples"]]==[0,2]
    assert gallery["folded"]==0 and gallery["legacy"]==[0,None,1]
    assert set(gallery["edits"])=={"0","2"}
    assert recipe["count"]==recipe["passed"]==2
    assert recipe["sourceBatchIndices"]==[0,2]
    assert recipe["historyOverrides"]==[dict(g["historyOverrides"][1],batch=1)]
    assert len(e["samples"])==3 and g["historyOverrides"][1]["batch"]==2


def test_rejects_different_batch_at_same_index():
    e,g,row = sample_data()
    for key in ("seed","original","folder"):
        with pytest.raises(ValueError):
            discard.trim(e,g,{1:dict(row,**{key:"other"})})
    with pytest.raises(ValueError):
        discard.trim(e,g,{2:row})


def test_applied_snapshot_is_reproducible_and_rejects_drift():
    e,g,row = sample_data()
    data = [e,dict(e,id="gone")]
    snapshot = dict(groups=[g,dict(g,id="gone")],gallery=discard.rec.jobs.digest(data))
    short = [dict(id="gone",state=discard.cleanup.DROP,count=3,category="reason",note="details")]
    report = dict(gallery=snapshot["gallery"],short=short,folded=[row],minimum=1)
    report["selection"] = discard.cleanup.selection(report,{g["id"]:g for g in snapshot["groups"]})
    ledger = discard.approve(report,snapshot)
    result = discard.filter_snapshot(data,snapshot,ledger)
    assert result==discard.filter_snapshot(data,snapshot,ledger)
    assert len(result[1]["groups"])==1 and result[1]["gallery"]==discard.rec.jobs.digest(result[0])
    assert result[2]=={"gone":{"reason":"reason","note":"details"},"kept":{"batches":{"1":"test · batch"}}}
    data[0]["samples"][1]["seed"]=40
    with pytest.raises(ValueError):
        discard.filter_snapshot(data,snapshot,ledger)
