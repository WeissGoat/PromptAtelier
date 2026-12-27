import copy

import pytest

from tools.legacy_compare_grouping import replay_role_matrix, role_group_key, vibe_key


def column(name="<name>", title="", edits=None, params=None):
    return {"role": name, "work": title, "edit": edits or [], "params": params or {}}


def test_vibe_sort_keeps_each_strength_and_extraction_bound_to_its_asset():
    before = vibe_key(["b", "a"], [0.1, 0.2], [0.9, 0.8])
    assert before == vibe_key(["a", "b"], [0.2, 0.1], [0.8, 0.9])
    assert before != vibe_key(["a", "b"], [0.1, 0.2], [0.8, 0.9])
    assert before != vibe_key(["a", "b"], [0.2, 0.1], [0.9, 0.8])
    assert before != vibe_key(["a", "b"], [0.20000001, 0.1], [0.8, 0.9])
    assert len(vibe_key(["a", "a"], [0.1, 0.1])) == 2
    assert vibe_key([], []) == ()
    with pytest.raises(ValueError):
        vibe_key(["a", "b"], [0.2])
    with pytest.raises(ValueError):
        vibe_key(["a"], [float("nan")])


def test_one_matrix_replays_multiple_character_names_and_preserves_source_spelling():
    plan = [column(title="<work>"), column(), column("{{{<name>}}}"),
            column("{{{<name>}}}", "<work>")]
    for name, title in [("first_role", "work_a"), ("second role", "work b")]:
        original = f"{name}, {title}, background"
        weighted = "{{{" + name + "}}}"
        assert replay_role_matrix(original, name, title, plan) == [
            [name, title, "background"], [name, "background"],
            [weighted, "background"], [weighted, title, "background"],
        ]


def test_nested_work_preserves_other_parenthetical_parts_of_name():
    plan = [column("2.0::<name>_(<work>)::", "<work>::"),
            column("2.0::<name>_()::", "<work>::"),
            column("2.0::<name>_(0.1::<work>::)::")]
    assert replay_role_matrix(
        "art, 2.0::hero_(outfit)_(book_a)::, book_a::", "hero (outfit) (book a)", "book a", plan,
    )[1:] == [["art", "2.0::hero_(outfit)_()::", "book_a::"],
              ["art", "2.0::hero_(outfit)_(0.1::book_a::)::"]]


@pytest.mark.parametrize("prompt", ["other, work", "hero, hero, work", "hero, other", "2.0::hero::, work"])
def test_ambiguous_or_wrong_identity_is_not_replayed(prompt):
    with pytest.raises(ValueError):
        replay_role_matrix(prompt, "hero", "work", [column(title="<work>"), column()])


def test_group_key_keeps_model_artist_position_and_complete_column_payloads():
    plan = [column(), column("2.0::<name>::")]
    original = copy.deepcopy(plan)
    key = role_group_key("artist", "model", 2, plan)
    assert key != role_group_key("other", "model", 2, plan)
    assert key != role_group_key("artist", "other", 2, plan)
    assert key != role_group_key("artist", "model", 0, plan)
    for alternative in [column("1.5::<name>::"), column("2.0::<name>", "<work>::"),
                        column("2.0::<name>::", params={"scale": 5}),
                        column("2.0::<name>::", edits=[[["light"], []]])]:
        assert key != role_group_key("artist", "model", 2, [plan[0], alternative])
    assert key != role_group_key("artist", "model", 2, [*plan, column("3.0::<name>::")])
    assert plan == original
