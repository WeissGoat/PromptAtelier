from collections import Counter

from tools import legacy_compare_small as small


def test_project_only_fields_changed_in_retained_columns():
    columns = [{"cfg":6,"skip":None},{"cfg":6,"skip":19},{"cfg":8,"skip":None}]
    assert small.project(columns,[0,2]) == [{"cfg":6},{"cfg":8}]
    assert list(small.mappings([[1],[0,1],[0,2]])) == [[1,0,2]]
    assert not list(small.mappings([[1],[1]]))


def decide(a, b, proof=None, key="a"):
    peer = "b" if key=="a" else "a"
    item = dict(id=key, exact=[], assistedMatches=[], partial=[], positions={}, similar=[])
    if proof:
        item["assistedMatches"].append(dict(id=peer, proof=proof))
    else:
        item["exact"].append(dict(id=peer, order=[0,1]))
    small.classify(item, {k:dict(batches=1, slots=[0,1]) for k in ("a","b")},
                   {"a":Counter(a),"b":Counter(b)}, {k:dict(failed=[]) for k in ("a","b")})
    return item["state"]


def test_replay_cannot_hide_missing_added_word():
    edit = (1,"正面","+","sky")
    assert decide([edit],[edit,(1,"正面","+","stars")]) == small.FALSE
    assert decide([edit],[edit]) == small.KEEP
    assert decide([edit],[edit],key="b") == small.JOIN


def test_action_evidence_must_explain_the_specific_move():
    a,b = [(1,"正面","移","sky")],[(1,"正面","-","sky")]
    assert decide(a,b,[(0,1,"动作节点同词","sky")]) == small.JOIN
    assert decide(a,b,[(0,1,"动作节点同词","star")]) == small.FALSE


def test_position_evidence_is_scoped_to_worker_and_order():
    def row(*prompts):
        return [({"prompt":p},) for p in prompts]
    def sample(worker):
        return dict(folder=f"test_123_{worker}_100")
    e = dict(samples=[sample(1),sample(2),sample(1)])
    p = dict(samples=[sample(1)],slots=[0,1,2])
    larger = [row("a, b, c","a, x, y, b, c","a, b, c, x, y")]
    rows = [row("a, b, c","a, x, y, b, c"),row("a, b, c","a, b, c, x, y"),
            row("a, b, c","a, y, x, b, c")]
    assert small.position_matches(e,rows,p,larger)=={1:1}
