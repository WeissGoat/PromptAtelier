from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

from tags_machine_core.cli import main
from tags_machine_core.knowledge_base import (
    ActionSearchFilters,
    CatalogStore,
    catalog_status,
    find_similar_actions,
    import_catalog,
    list_collections,
    load_default_knowledge_base_config,
    search_actions,
    show_action,
    show_collection,
)
from tags_machine_core.knowledge_base.config import load_knowledge_base_config
from tests.knowledge_base_fixtures import write_action


def _write_v2_config(tmp_path: Path, action_root: Path) -> Path:
    import yaml

    cfg = tmp_path / "kb.yaml"
    cfg.write_text(
        yaml.safe_dump(
            {
                "schema": "tags-machine-core.knowledge-base/v1",
                "action_root": str(action_root),
                "catalog_dir": str(tmp_path / "catalog"),
                "sources": [
                    {"id": "action_new", "path": "new", "kind": "action", "enabled": True},
                    {
                        "id": "legacy_st",
                        "pattern": "st_*",
                        "kind": "action",
                        "collection": True,
                        "enabled": True,
                    },
                    {"id": "new_stn", "pattern": "stn_*", "kind": "collection", "enabled": True},
                ],
            },
            allow_unicode=True,
            sort_keys=False,
        ),
        encoding="utf-8",
    )
    return cfg


def _make_dir_link(link_path: Path, target: Path) -> None:
    if os.name == "nt":
        subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(link_path), str(target)],
            check=True,
            capture_output=True,
        )
    else:
        os.symlink(target, link_path, target_is_directory=True)


def test_sqlite_fts5_word_boundary_cjk_tier_and_empty_filtering(tmp_path: Path) -> None:
    action_root = tmp_path / "actions"
    (action_root / "new").mkdir(parents=True)
    (action_root / "st_old").mkdir()
    write_action(
        action_root,
        "new/01_品茶静坐",
        domain="sfw",
        prompt=["1girl", "sitting", "drinking tea", "teacup", "table"],
    )
    write_action(
        action_root,
        "st_old/01_head_grab_tears",
        domain="mouth",
        prompt=["1girl", "tears", "tearing up", "crying"],
    )
    write_action(
        action_root,
        "st_old/02_legacy_drink",
        domain="sfw",
        prompt=["1girl", "sitting", "tea", "cup"],
    )
    # 空提示词节点应默认被 search 过滤
    empty_dir = action_root / "st_old" / "03_empty"
    empty_dir.mkdir()
    (empty_dir / "tags.txt").write_text("", encoding="utf-8")

    cfg = load_knowledge_base_config(_write_v2_config(tmp_path, action_root))
    res = import_catalog(cfg)
    assert res.record_count == 4
    db = CatalogStore.from_config(cfg).open_current()

    # 1. 英文词边界：搜 tea 不得命中 tears / tearing up，且同分时 new/ 排在 st_old 前面
    tea = search_actions(db, ActionSearchFilters(text="tea"))
    assert [r["ref"] for r in tea["results"]] == ["new/01_品茶静坐", "st_old/02_legacy_drink"]
    assert tea["results"][0]["positive"] == "1girl, sitting, drinking tea, teacup, table"

    # 2. 多词 AND
    multi = search_actions(db, ActionSearchFilters(text="sitting teacup"))
    assert [r["ref"] for r in multi["results"]] == ["new/01_品茶静坐"]

    # 3. 中文子串匹配
    cjk = search_actions(db, ActionSearchFilters(text="品茶"))
    assert [r["ref"] for r in cjk["results"]] == ["new/01_品茶静坐"]

    # 4. 默认过滤空节点，include_empty=True 时可见
    all_default = search_actions(db, ActionSearchFilters(limit=20))
    assert "st_old/03_empty" not in {r["ref"] for r in all_default["results"]}
    all_with_empty = search_actions(db, ActionSearchFilters(limit=20, include_empty=True))
    assert "st_old/03_empty" in {r["ref"] for r in all_with_empty["results"]}

    # 5. compact show 无需读盘且返回精简结构
    compact = show_action(db, "new/01_品茶静坐", compact=True)
    assert compact["ref"] == "new/01_品茶静坐"
    assert "drinking tea" in compact["positive"]
    assert "item" not in compact


def test_junction_new_and_stn_collection_without_action_duplication(tmp_path: Path) -> None:
    external_new = tmp_path / "external_gdrive_action"
    external_new.mkdir()
    write_action(external_new, "20260922_01_坐姿喝茶", domain="sfw", prompt=["1girl", "sitting", "tea"])
    write_action(external_new, "20260922_02_起身离席", domain="sfw", prompt=["1girl", "standing", "leaving"])
    # 仅含图片的未建档目录应被跳过
    only_img = external_new / "20260922_03_only_image"
    only_img.mkdir()
    (only_img / "preview.png").write_bytes(b"fake")

    action_root = tmp_path / "actions"
    action_root.mkdir()
    _make_dir_link(action_root / "new", external_new)

    stn = action_root / "stn_20260922"
    stn.mkdir()
    _make_dir_link(stn / "01_坐姿喝茶", external_new / "20260922_01_坐姿喝茶")
    _make_dir_link(stn / "02_起身离席", external_new / "20260922_02_起身离席")
    _make_dir_link(stn / "03_only_image", only_img)

    # pn_* 分类视图不应被扫描
    pn = action_root / "pn_human_solo_sfw"
    pn.mkdir()
    _make_dir_link(pn / "20260922_01_坐姿喝茶", external_new / "20260922_01_坐姿喝茶")

    cfg = load_knowledge_base_config(_write_v2_config(tmp_path, action_root))
    res = import_catalog(cfg)

    # 只收录 2 条真实 new/ 动作，绝不重复收录 stn_* / pn_* / 纯图目录
    assert res.record_count == 2
    assert res.collection_count == 1

    db = CatalogStore.from_config(cfg).open_current()
    # raw show 跨盘 Junction 不得抛越界异常
    raw = show_action(db, "new/20260922_01_坐姿喝茶", compact=False)
    assert "drinking" not in raw["tags_text"] and "tea" in raw["tags_text"]
    assert raw["collections"] == ["stn_20260922"]

    # search 结果自动反挂所属 stn_* collection
    found = search_actions(db, ActionSearchFilters(text="tea"))
    assert found["results"][0]["ref"] == "new/20260922_01_坐姿喝茶"
    assert found["results"][0]["memberships"] == [{"ref": "stn_20260922", "position": 1, "total": 3}]

    # collections & show-collection 正常工作
    cols = list_collections(db, kind="stn", text="喝茶")
    assert [c["ref"] for c in cols["results"]] == ["stn_20260922"]
    assert cols["results"][0]["member_count"] == 3
    assert cols["results"][0]["indexed_member_count"] == 2

    col_detail = show_collection(db, "stn_20260922")
    assert [i["action_ref"] for i in col_detail["items"]] == [
        "new/20260922_01_坐姿喝茶",
        "new/20260922_02_起身离席",
        None,
    ]
    assert col_detail["truncated"] is False

    paged = show_collection(db, "stn_20260922", limit=1, offset=1)
    assert paged["returned_count"] == 1
    assert paged["offset"] == 1
    assert paged["limit"] == 1
    assert paged["truncated"] is True
    assert [i["action_ref"] for i in paged["items"]] == ["new/20260922_02_起身离席"]


def test_default_config_derives_from_local_yaml_and_cli_collections(tmp_path: Path, monkeypatch, capsys) -> None:
    import yaml

    design_root = tmp_path / "design"
    action_root = design_root / "动作改2"
    (action_root / "new").mkdir(parents=True)
    (action_root / "st_tea").mkdir()
    write_action(action_root, "st_tea/01_sit", domain="sfw", prompt=["1girl", "sitting"])

    repo = tmp_path / "repo"
    (repo / "configs").mkdir(parents=True)
    (repo / "configs" / "local.yaml").write_text(
        yaml.safe_dump(
            {
                "legacy": {"design_root": str(design_root)},
                "runtime": {"cache_dir": "cache"},
            },
            allow_unicode=True,
        ),
        encoding="utf-8",
    )

    monkeypatch.chdir(repo)
    monkeypatch.delenv("TAGS_MACHINE_KB_CONFIG", raising=False)
    monkeypatch.delenv("TAGS_MACHINE_CONFIG", raising=False)

    derived = load_default_knowledge_base_config()
    assert derived.action_root == action_root
    assert derived.catalog_dir == repo / "cache" / "action_catalog"

    assert main(["kb", "import"]) == 0
    capsys.readouterr()
    assert main(["kb", "collections", "--kind", "st"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["results"][0]["ref"] == "st_tea"

    assert main(["kb", "show", "st_tea/01_sit"]) == 0
    shown = json.loads(capsys.readouterr().out)
    assert shown["positive"] == "1girl, sitting"
    assert "item" not in shown


def test_diversity_cap_star_ranking_and_complete_positive(tmp_path: Path) -> None:
    action_root = tmp_path / "actions"
    (action_root / "new").mkdir(parents=True)
    # 同一系列 4 帧（无 stn 也能按作品前缀打散）
    for i in range(1, 5):
        write_action(
            action_root,
            f"new/2026-09-28_150199242_seriesA_{i:02d}_scene",
            domain="body",
            prompt=["masterpiece", "best quality", "ultra detailed anime style", "year 2024", "1girl", "undressing", f"pose{i}"],
        )
    # 另一系列高星级与低星级
    write_action(action_root, "new/20260501_low_1star", domain="body", prompt=["1girl", "undressing", "low"])
    write_action(action_root, "new/20260501_high_5star", domain="body", prompt=["1girl", "undressing", "high"])
    write_action(action_root, "new/20260501_mid_4star", domain="body", prompt=["1girl", "undressing", "mid"])

    cfg = load_knowledge_base_config(_write_v2_config(tmp_path, action_root))
    import_catalog(cfg)
    db = CatalogStore.from_config(cfg).open_current()

    # 默认 max_per_group=2：5star > 4star > seriesA(仅2条) > 1star
    res = search_actions(db, ActionSearchFilters(domain="body", limit=5))
    refs = [r["ref"] for r in res["results"]]
    assert refs[0] == "new/20260501_high_5star"
    assert refs[1] == "new/20260501_mid_4star"
    assert sum(1 for r in refs if "seriesA" in r) == 2
    assert refs[-1] == "new/20260501_low_1star"

    # 正向全文保留质量词，残留信息单独提示。
    series_item = next(r for r in res["results"] if "seriesA" in r["ref"])
    assert series_item["positive"].startswith("masterpiece, best quality, ultra detailed anime style, year 2024")
    assert "style_noise" in series_item["hygiene_notes"]
    assert "positive_preview" not in series_item

    # max_per_group=0 时关闭打散
    unbounded = search_actions(db, ActionSearchFilters(domain="body", limit=6, max_per_group=0))
    assert sum(1 for r in unbounded["results"] if "seriesA" in r["ref"]) == 4


def test_similar_hygiene_filters_normalized_dedup_prune_and_status(tmp_path: Path) -> None:
    action_root = tmp_path / "actions"
    (action_root / "new").mkdir(parents=True)
    (action_root / "st_body_neco").mkdir()
    (action_root / "st_select_neco").mkdir()

    # 仅顺序/权重符号不同的重复应归入同一 alias_group，且原组 st_body_neco 优于 st_select_neco
    write_action(action_root, "st_body_neco/01_cat", domain="body", prompt=["1girl", "cat ears", "sitting", "tail"])
    write_action(action_root, "st_select_neco/01_cat", domain="body", prompt=["{tail}", "sitting", "1.2::cat_ears::", "1girl"])

    # 带旧语法和画风词的节点 + 高星级干净节点 + 缺少 classify.yaml 的 new 节点
    write_action(
        action_root,
        "st_body_neco/02_legacy_noisy",
        domain="body",
        prompt=["{{{1girl}}}", "year 2023", "masterpiece", "sitting", "cat ears", "blush"],
    )
    write_action(
        action_root,
        "new/20260501_cat_sit_5star",
        domain="body",
        prompt=["1girl", "cat ears", "sitting", "tail", "smile"],
    )
    unclassified = action_root / "new" / "20261201_no_classify"
    unclassified.mkdir(parents=True)
    (unclassified / "tags.txt").write_text("1girl, standing, sword", encoding="utf-8")

    cfg = load_knowledge_base_config(_write_v2_config(tmp_path, action_root))
    res1 = import_catalog(cfg)
    assert res1.record_count == 5
    # st_body_neco/01_cat 与 st_select_neco/01_cat 折叠为同一 alias_group -> 4 个独立组
    assert res1.alias_group_count == 4

    db = CatalogStore.from_config(cfg).open_current()
    # 0.80 includes both four-tag variants under the five-tag representative.
    default_hits = search_actions(db, ActionSearchFilters(text="cat ears"))
    first = default_hits["results"][0]
    assert first["ref"] == "new/20260501_cat_sit_5star"
    assert {v["ref"] for v in first["variants"]} == {"st_body_neco/01_cat", "st_select_neco/01_cat"}
    # At 1.0 only identical normalized positive sets collapse.
    cat_hits = search_actions(db, ActionSearchFilters(text="cat ears", fold_threshold=1.0))
    cat_refs = [r["ref"] for r in cat_hits["results"]]
    assert "st_body_neco/01_cat" in cat_refs
    assert "st_select_neco/01_cat" not in cat_refs

    # --min-star & --clean-only & --missing-classify
    star5 = search_actions(db, ActionSearchFilters(min_star=5))
    assert [r["ref"] for r in star5["results"]] == ["new/20260501_cat_sit_5star"]
    assert star5["results"][0]["star_rating"] == 5

    missing_cls = search_actions(db, ActionSearchFilters(has_classify=False))
    assert [r["ref"] for r in missing_cls["results"]] == ["new/20261201_no_classify"]
    assert "missing_classify" in missing_cls["results"][0]["hygiene_notes"]

    noisy_show = show_action(db, "st_body_neco/02_legacy_noisy", compact=True)
    assert set(noisy_show["hygiene_notes"]) >= {"legacy_syntax", "style_noise"}
    clean_hits = search_actions(db, ActionSearchFilters(text="cat ears", clean_only=True))
    assert "st_body_neco/02_legacy_noisy" not in [r["ref"] for r in clean_hits["results"]]

    # kb similar: by ref & by raw tags
    sim_by_ref = find_similar_actions(db, ref="new/20260501_cat_sit_5star", min_sim=0.50)
    assert sim_by_ref["results"][0]["ref"] == "st_body_neco/01_cat"
    assert sim_by_ref["results"][0]["similarity"] == 0.8
    assert sim_by_ref["results"][0]["positive"] == "1girl, cat ears, sitting, tail"
    assert sim_by_ref["results"][0]["variants"][0]["ref"] == "st_select_neco/01_cat"

    sim_by_tags = find_similar_actions(db, tags="1.3::1girl::, cat_ears, sitting, tail, smile", min_sim=0.95)
    assert [r["ref"] for r in sim_by_tags["results"]] == ["new/20260501_cat_sit_5star"]
    assert sim_by_tags["results"][0]["similarity"] == 1.0

    # 自动清理旧 build（只保留最近 2 份）
    (unclassified / "tags.txt").write_text("1girl, standing, sword, cape", encoding="utf-8")
    import_catalog(cfg)
    (unclassified / "tags.txt").write_text("1girl, standing, sword, cape, wind", encoding="utf-8")
    import_catalog(cfg)
    builds = [p for p in (cfg.catalog_dir / "builds").iterdir() if p.is_dir()]
    assert len(builds) == 2

    # kb status
    st = catalog_status(cfg)
    assert st["exists"] is True
    assert st["storage_format"] == "sqlite/v2"
    assert st["build_count"] == 2
    assert st["stats"]["new_missing_classify"] == 1
    assert st["stats"]["star_rated_count"] == 1
    assert st["stats"]["legacy_syntax_count"] == 1
    assert st["stats"]["style_noise_count"] == 1


