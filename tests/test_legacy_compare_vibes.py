import json
import sqlite3
import zlib

from tools import legacy_compare_vibes as vibes


def test_lookup_preserves_order_and_checks_entire_reference_list(monkeypatch, tmp_path):
    items = ["second", "first", "second"]
    monkeypatch.setattr(vibes.jobs, "read_png_text_chunks_fast",
                        lambda path: {"Comment": json.dumps({vibes.MATERIAL: items})})
    assert vibes.materials(tmp_path, vibes.jobs.digest(items)) == [vibes.encoding_id(x) for x in items]
    assert vibes.materials(tmp_path, vibes.jobs.digest(sorted(items))) is None


def test_thumbnail_requires_matching_encoding_and_preferred_over_bare_duplicate(tmp_path):
    def save(name, encoding, thumb):
        info = {"encodings": {"model": {"key": {"encoding": encoding}}}, "thumbnail": thumb}
        (tmp_path / (name + ".naiv4vibe")).write_text(json.dumps(info), encoding="utf-8")

    key = vibes.encoding_id("correct")
    thumb = "data:image/jpeg;base64,YWJj"
    save("a", "correct", "")
    save("b", "correct", thumb)
    save(key[:6], "other", thumb)
    save("z", "correct", "https://example.org/image")
    assert vibes.artwork({key}, [tmp_path]) == {key: dict(name="b", thumb=thumb)}


def test_strength_only_experiment_uses_actual_materials_for_each_batch(tmp_path, monkeypatch):
    db = sqlite3.connect(tmp_path / "task_samples.sqlite3")
    db.execute("CREATE TABLE samples (path,version,error,payload)")
    samples = []
    for i, ref in enumerate(("one", "two")):
        key = vibes.jobs.digest([ref])
        path = tmp_path / f"sample_{i}.png"
        params = {"parameters": {"seed": i, vibes.MATERIAL: {"sha256": key}}}
        db.execute("INSERT INTO samples VALUES(?,?,NULL,?)",
                   (str(path), vibes.jobs.VERSION, zlib.compress(json.dumps(params).encode())))
        samples.append(dict(images=[path.as_uri(), path.as_uri()], seed=i, diff="0"))
    db.commit()
    db.close()
    group = dict(id="example", types=["Vibe"], samples=samples,
                 edits={"0": [[{}, {"reference_strength_multiple": [[.1], [.2]]}]]})
    monkeypatch.setattr(vibes.jobs, "read_png_text_chunks_fast", lambda path: {
        "Comment": json.dumps({vibes.MATERIAL: ["one" if path.stem == "sample_0" else "two"]})})
    result = vibes.build([group], tmp_path, roots=())
    assert result["groups"]["example"] == {
        "base": [[vibes.encoding_id("one")]] * 2,
        "other": {"1": [[vibes.encoding_id("two")]] * 2},
    }
    monkeypatch.setattr(vibes.jobs, "read_png_text_chunks_fast", lambda _: None)
    assert vibes.build([group], tmp_path, roots=()) == result
