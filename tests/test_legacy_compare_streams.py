from tools import legacy_compare_streams as trace


def test_bracket_pressure_can_come_from_a_different_tag():
    levels = trace.rounds("{{{{{{{sky}}}}}")
    assert levels == (2,1)
    assert trace.compress("{{{light}}}",levels) == "{light}}"
    assert trace.witness(("{{{{{{{sky}}}}}",),"{{sky}}}",levels)
    assert not trace.witness(("{{{{{{{sky}}}}}",),"{{cloud}}}",levels)
    assert not trace.witness(("{{sky}}",),"{sky}",(2,2))


def test_rule_adjustment_keeps_original_and_regex_anchors():
    op = dict(pattern="{{sky}}",replacement="{{{cloud}}}")
    original = [dict(promptDiff={"regexReplaces":[op]})]
    adjusted = trace.adjust(original,(1,1))
    assert adjusted[0]["promptDiff"]["regexReplaces"][0] == dict(pattern="{{sky}}",replacement="{{cloud}}")
    assert op["replacement"] == "{{{cloud}}}"


def test_legacy_length_thresholds_and_unambiguous_anchor(monkeypatch):
    variant = "head, blue_sky, cloud, {blue sky}, lens flare"
    monkeypatch.setattr(trace,"tokens",lambda text:224)
    assert trace.restore_prefix(variant,"head",["focus"]) is None
    monkeypatch.setattr(trace,"tokens",lambda text:225)
    assert trace.restore_prefix(variant,"head",["focus"])[0]=="head,focus,blue sky,cloud,lens flare"
    monkeypatch.setattr(trace,"tokens",lambda text:240)
    assert trace.TOKEN(trace.restore_prefix(variant,"head",["focus"])[0])==["head","focus","blue sky","cloud"]
    assert trace.restore_prefix(variant+", head","head",["focus"]) is None
