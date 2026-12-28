from pathlib import Path

import pytest

from tags_machine_core.knowledge_base.config import (
    load_default_knowledge_base_config,
    load_knowledge_base_config,
)
from tests.knowledge_base_fixtures import write_config


def test_config_resolves_sources_without_implicit_folders(tmp_path: Path) -> None:
    action_root = tmp_path / "actions"
    for name in ("new", "st_rp", "pn_skip", "story_skip"):
        (action_root / name).mkdir(parents=True)
    config = load_knowledge_base_config(write_config(tmp_path, action_root))

    roots, issues = config.resolve_source_roots()

    assert [root.path.name for root in roots] == ["new", "st_rp"]
    assert issues == []


def test_config_rejects_path_and_pattern_together(tmp_path: Path) -> None:
    action_root = tmp_path / "actions"
    action_root.mkdir()
    config_path = write_config(tmp_path, action_root)
    text = config_path.read_text(encoding="utf-8")
    config_path.write_text(text.replace("path: new", "path: new\n  pattern: st_*"), encoding="utf-8")

    with pytest.raises(ValueError, match="exactly one"):
        load_knowledge_base_config(config_path)


@pytest.mark.parametrize("filename", ["local.yaml", "cloud.yaml"])
def test_app_paths_are_independent_of_entry_point_and_working_directory(
    tmp_path: Path, monkeypatch, filename: str,
) -> None:
    project = tmp_path / "project"
    action_root = project / "assets" / "动作改2"
    (action_root / "new").mkdir(parents=True)
    path = project / "configs" / filename
    path.parent.mkdir()
    path.write_text("legacy: {design_root: assets}\nruntime: {cache_dir: data/cache}\n", encoding="utf-8")
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)
    monkeypatch.delenv("TAGS_MACHINE_KB_CONFIG", raising=False)
    monkeypatch.delenv("TAGS_MACHINE_CONFIG", raising=False)
    expected = load_default_knowledge_base_config(cwd=project)
    assert expected.action_root == action_root
    assert expected.catalog_dir == project / "data/cache/action_catalog"
    assert expected == load_default_knowledge_base_config(path)
    assert expected == load_knowledge_base_config(Path("configs") / filename, cwd=project)
    for env in ("TAGS_MACHINE_KB_CONFIG", "TAGS_MACHINE_CONFIG"):
        monkeypatch.setenv(env, str(path))
        assert load_default_knowledge_base_config() == expected
        monkeypatch.setenv(env, f"configs/{filename}")
        assert load_default_knowledge_base_config(cwd=project) == expected
        monkeypatch.delenv(env)


def test_dedicated_kb_paths_remain_relative_to_yaml(tmp_path: Path, monkeypatch) -> None:
    configs = tmp_path / "project" / "configs"
    (configs / "actions/new").mkdir(parents=True)
    path = configs / "knowledge_base.yaml"
    path.write_text(
        "schema: tags-machine-core.knowledge-base/v1\naction_root: actions\n"
        "catalog_dir: index\nsources: [{id: new, path: new}]\n",
        encoding="utf-8",
    )
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("TAGS_MACHINE_KB_CONFIG", raising=False)
    expected = load_default_knowledge_base_config(cwd=configs.parent)
    assert expected.action_root == configs / "actions"
    assert expected.catalog_dir == configs / "index"
    assert load_default_knowledge_base_config(path) == expected
    monkeypatch.setenv("TAGS_MACHINE_KB_CONFIG", "project/configs/knowledge_base.yaml")
    assert load_default_knowledge_base_config() == expected
