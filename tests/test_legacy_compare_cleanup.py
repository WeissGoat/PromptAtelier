from tools import legacy_compare_cleanup as check


def row(a,b,negative="no"):
    return [({"prompt":a,"negative":negative},),({"prompt":b,"negative":"fixed"},)]


def test_detects_additional_replacement_and_move():
    refs = [row("head, sky","head, {sky}")] * 2
    double = row("head, sky, sky","head, {sky}, {sky}")
    assert check.anomaly(double,refs,[])[0]=="额外改动"
    refs = [row("head, tail","head, sky, tail")] * 2
    moved = row("head, tail, sky","head, sky, tail")
    assert check.anomaly(moved,refs,[])[0]=="新增变移位"
    assert check.anomaly(refs[0],refs,[])[0]=="操作一致"
    assert check.anomaly(row("head","head, sky",negative="other"),refs,[])[0]=="固定负面模板"


def test_extra_quality_change_needs_two_references():
    base = row("head, best quality","head, tail, best quality")
    change = row("head, best quality","head, tail")
    assert not check.secondary(change,[base])
    assert check.secondary(change,[base,base])
    assert not check.secondary(row("head","head, tail, new"),[base,base])


def test_proposal_deduplicates_groups_and_batches():
    report = dict(minimum=30,short=[dict(id="a",state=check.DROP)],
                  folded=[dict(id=k,index=0,state=check.DROP) for k in ("a","b","b")])
    result = check.selection(report,{"a":{"count":3},"b":{"count":31}})
    assert result["batches"]==30 and result["excludeIndices"]=={"b":[0]}
    assert result["groups"]==1 and result["smallGroups"]==0
