import sys
import types

import pytest

from ai_knowledge_graph.core.profile import Profile, ProfileError, builtin_profiles, from_dict, load_profile


def test_default_profile_is_neutral():
    profile = load_profile("default")
    assert set(profile.entity_types) == {"Person", "Organization", "Project", "Decision", "Topic"}
    assert profile.entity_types["Person"].__doc__ == "A named person."
    assert profile.edge_type_map[("Person", "Organization")] == ["WORKS_AT"]
    assert profile.mask_amounts is False
    assert profile.group_label == "group"


def test_example_profile_fills_in_the_team_and_masks_amounts():
    profile = load_profile("examples/agency", team=["Ada", "Grace"])
    assert "The team: Ada, Grace." in profile.extraction_instructions
    assert profile.mask_amounts and profile.group_label == "client"
    assert "MANAGES_ACCOUNT" in profile.edge_type_map[("Person", "Client")]
    assert len(profile.measures) == 4
    assert "examples/agency" in builtin_profiles() and "default" in builtin_profiles()


def test_ageing():
    profile = load_profile("default")
    assert profile.ageing("NEXT_STEP") == "volatile"
    assert profile.ageing("HAS_STATUS") == "volatile"
    assert profile.ageing("LEARNED") == "durable"
    assert profile.ageing("PREFERS") == "durable"
    assert profile.ageing("WORKS_AT") == "normal"
    assert profile.ageing(None) == "normal"


def test_profile_from_a_file(tmp_path):
    path = tmp_path / "mine.yaml"
    path.write_text("name: mine\nentities:\n  Recipe: A dish.\nrelations:\n  USES:\n    between: [[Recipe, Entity]]\n"
                    "extraction_instructions: Keep recipes.\nageing:\n  durable: [uses]\n")
    profile = load_profile(str(path))
    assert profile.name == "mine" and profile.ageing("USES") == "durable"
    assert profile.edge_type_map == {("Recipe", "Entity"): ["USES"]}


def test_profile_from_code_keeps_private_profiles_out_of_the_repo(monkeypatch):
    module = types.ModuleType("private_profiles")
    module.MINE = Profile(name="private", extraction_instructions="x")
    module.as_dict = lambda: {"name": "from-dict", "entities": {"Thing": "A thing."}}
    monkeypatch.setitem(sys.modules, "private_profiles", module)
    assert load_profile("private_profiles:MINE").name == "private"
    assert load_profile("private_profiles:as_dict").name == "from-dict"


@pytest.mark.parametrize("data, message", [
    ({"entities": {"lower": "x"}}, "CamelCase"),
    ({"relations": {"lower_case": "x"}}, "UPPER_SNAKE"),
    ({"entities": {"A": "a"}, "relations": {"R": {"between": [["A", "Missing"]]}}}, "unknown entity"),
    ({"measures": [{"group": "g", "name": "n", "kind": "count", "better": "up"}]}, "reader"),
])
def test_bad_profiles_are_refused(data, message):
    with pytest.raises(ValueError, match=message):
        from_dict(data)


def test_unknown_builtin():
    with pytest.raises(ProfileError, match="Built in"):
        load_profile("nope")
