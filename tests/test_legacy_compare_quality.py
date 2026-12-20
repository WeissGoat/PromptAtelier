from contextlib import closing
from pathlib import Path
import json
import zlib

from tools import legacy_compare_quality as q
from tools import legacy_compare_quality_decisions as review
from tools import legacy_compare_quality_report as report


def test_resumed_scan_is_separate_and_rechecks_only_modified_files(tmp_path,monkeypatch):
    (tmp_path/"quality").mkdir()
    source = tmp_path/"source"
    source.mkdir()
    files = ["test_45_0.png","test_45_1.png"]
    for name in files:
        (source/name).write_bytes(b"image")
    rows = [[0,0,str(source),45,files]]
    data = dict(groups=[dict(examples=[])],rows=rows,token="scan")
    read = []
    def metadata(path):
        read.append(path.name)
        return {"parameters":dict(seed=45,prompt=path.name)}
    monkeypatch.setattr(q.jobs,"metadata",metadata)
    q.scan.scan(tmp_path,data,1,False)
    q.scan.scan(tmp_path,data,1,False)
    assert read==files
    (source/files[0]).write_bytes(b"image-has-changed")
    q.scan.scan(tmp_path,data,1,True)
    assert read==files+files
    assert not (tmp_path/"task_samples.sqlite3").exists()
    with closing(q.metadata(tmp_path,data)) as db:
        rows = db.execute("SELECT body FROM batches").fetchall()
        assert len(rows)==1
        assert json.loads(zlib.decompress(rows[0][0]))[1]["parameters"]["seed"]==45


def test_probe_requires_threshold_and_exact_history(monkeypatch):
    qwords = q.trial.QUALITY
    prompt = ", ".join(["base","absurdres",q.trial.ANCHOR,"tail"])
    monkeypatch.setattr(q.trial.streams,"tokens",lambda text:224)
    assert q.probe(prompt)["kind"]==q.UNCERTAIN
    monkeypatch.setattr(q.trial.streams,"tokens",lambda text:225)
    assert q.probe(prompt)["kind"]==q.LENGTH
    assert q.probe(prompt+",faceless_male")["kind"]==q.SPELLING
    assert q.probe(prompt+",8K")["kind"]==q.UNCERTAIN
    original = [{"parameters":dict(prompt=prompt)}]
    restored = q.restore(original,[0])[0]["parameters"]["prompt"]
    assert original[0]["parameters"]["prompt"]==prompt
    assert q.probe(restored)==dict(kind=q.NORMAL,paired=True)
    assert qwords[0] in restored
    assert review.replay_length(restored)==tuple(q.trial.rec.TOKEN(prompt))


def test_blush_can_only_explain_an_affected_positive_column():
    true = [(("head","end"),()),(("head","new","end"),())]
    test = [(("head","blush","end"),()),(("head","new","end"),())]
    assert not review.compatible(test,true,{1},False)
    assert not review.compatible(test,true,set(),True)
    assert review.compatible(test,true,{1},True)
    test[1] = (test[1][0],("different",))
    assert not review.compatible(test,true,{1},True)


def test_only_distinct_direct_normal_seeds_can_trigger_discard(monkeypatch):
    # An override and a repeated seed must not satisfy a three-seed threshold.
    monkeypatch.setattr(review,"MINIMUM",3)
    monkeypatch.setattr(q.scan,"read",lambda *a:dict(rows=[]))
    data = dict(groups=[dict(slots=[0,1],wanted=[1])],
                rows=[[0,i,"a",seed,["0","1"]] for i,seed in enumerate((12,12,13,14,15))])
    f = dict(shape="one",trimmed="one",profile="A",kept=[0,1],status=q.NORMAL,
             checks={"1":dict(paired=True)},hits=[],missing=[])
    features = {i:dict(f) for i in range(5)}
    features[4].update(status=q.LENGTH,missing=[1])
    e = dict(ids=[0,1,2,3],overrides={3:True},old=False,orders={})
    class Lookup:
        def execute(self,sql,args):
            self.n = args[0]
            return self
        def fetchone(self):
            meta = [dict(parameters=dict(prompt="absurdres, "+q.trial.ANCHOR))]*2
            if self.n!=4:
                meta = q.restore(meta,[1])
            return (zlib.compress(json.dumps(meta).encode()),)
        def close(self):
            pass
    monkeypatch.setattr(q,"metadata",lambda *a:Lookup())
    def result():
        return review.decide(Path("."),data,features,{"exp":e},{})[4]
    assert result()["state"]==review.SHORT
    e["overrides"]={}
    assert result()["state"]==review.LENGTH
    assert result()["proof"]==[0,2]
    features[4]["status"]=q.SPELLING
    assert result()["state"]==review.SPELLING


def test_images_keep_original_slot_gaps(tmp_path):
    prefix=report.source_urls(tmp_path,["prefix_42_0.png","prefix_42_3.png"],[0,3])
    assert prefix==(tmp_path/"prefix_42").as_uri()
    other=report.source_urls(tmp_path,["prefix_42_0.png","prefix_42_3.jpg"],[0,3])
    assert other[1].endswith("_3.jpg")


def test_length_replay_requires_the_full_block_and_checks_negative(monkeypatch):
    monkeypatch.setattr(q.trial.streams,"tokens",lambda text:225)
    base = "start, blush, "+q.trial.ANCHOR
    target = "start, absurdres, "+q.trial.ANCHOR
    block = ", ".join(["absurdres",*q.trial.QUALITY,q.trial.ANCHOR])
    variant = dict(promptDiff=dict(regexReplaces=[dict(pattern=q.trial.ANCHOR,replacement=block)]))
    exp = dict(source=0,plan=[{},variant])
    raw = [dict(prompt=base,uc="old"),dict(prompt=target,uc="old")]
    assert review.explains(raw,{1},exp,[0,1])
    assert not review.explains(raw,{0},exp,[0,1])
    raw[1]["uc"] = "new"
    assert not review.explains(raw,{1},exp,[0,1])
    raw[1]["uc"] = "old"
    variant["promptDiff"]["regexReplaces"][0]["replacement"] = block.replace("8K, ","")
    assert not review.explains(raw,{1},exp,[0,1])
