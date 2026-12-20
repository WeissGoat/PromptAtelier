# 动作知识库使用说明

Action Knowledge Base 将 `design/动作改2` 的动作节点与动作组构建为单文件 SQLite + FTS5 Catalog，供契约 Agent、Batch 和图集编排高速查询。它不参与提示词拼接和生图，也不会修改源节点。

## 数据范围与防重复规则

配置示例见 `configs/knowledge_base.example.yaml`；日常无需单独传 `--config`，`tm-core kb` 会按 `$TAGS_MACHINE_KB_CONFIG` → `configs/knowledge_base.yaml` → `configs/local.yaml`（自动推导 `<design_root>/动作改2` 与 `cache/action_catalog`）加载：

- `new/`（`kind: action`）：新动作节点的唯一物理真源（跳过仅含图片、无 prompt/分类文件的目录）。
- `st_*/`（`kind: action`, `collection: true`）：旧动作组，既是独立动作节点也是动作组；与 `new/` 提示词完全重复时归入同一 `alias_group` 且默认以 `new/` 为规范代表。
- `stn_*/`（`kind: collection`）：从 `new/` 编排出的新版有序动作组（Junction 指向 `new/`）。**绝不重复录入 `actions` 表**，仅作为 `collections` 收录并按真实目标外键映射到 `new/<id>`。
- `pn_*`（分类视图）、`story_*`：默认不导入。

## 导入

```powershell
uv run tm-core kb import --log-level info
```

Catalog 默认写入 `cache/action_catalog/`：

```text
cache/action_catalog/
  current.json
  builds/
    sha256-<hash>/
      manifest.json
      catalog.sqlite
```

`catalog.sqlite`（`sqlite/v2`）内置 `actions`（含 `star_rating`、`tag_count`、`has_classify`、`has_legacy_syntax`、`has_style_noise`、`normalized_tags_json`）、`action_facets`、`actions_fts`（FTS5 全文索引）、`collections`、`collection_items` 与 `warnings` 表；发布新 build 后自动只保留最近 2 个历史 build 目录。`sync_action_windows.ps1` 末尾已自动衔接 `kb import`（可传 `-SkipKb` 跳过）。

## 查询

查看索引状态与新鲜度：

```powershell
uv run tm-core kb status
```

查看受控分类及计数：

```powershell
uv run tm-core kb facets
```

按结构化条件 + 关键词筛选（不同字段 AND，同字段逗号分隔 OR；`--text` 支持多词 AND、英文词边界匹配与中文子串匹配；支持 `--min-star 1..5`、`--clean-only`、`--missing-classify`；默认 `--limit 10`、`--max-per-group 2` 防连拍刷屏）：

```powershell
uv run tm-core kb search --cast 1boy1girl --domain mouth --min-star 3 --text "跪姿" --limit 10
```

查找近似动作骨架或入库前查重（基于去权去符号排序标签的精确 Jaccard）：

```powershell
uv run tm-core kb similar "new/20260504_传教士强制按压强奸_5star" --cross-collection --min-sim 0.45
uv run tm-core kb similar --tags "1girl, 1boy, missionary, bed, grab" --min-sim 0.70
```

查看单动作（默认直接读 SQLite 返回精简正负词、分类、所属动作组与别名；加 `--raw` 从磁盘读取原始 YAML 与 `tags.txt`）：

```powershell
uv run tm-core kb show "new/20260922_0028_01_俯身吐舌露乳牛仔短裤"
```

按主题/分类发现整组动作（`stn_*` / `st_*`）并查看有序成员：

```powershell
uv run tm-core kb collections --kind stn --domain sex --limit 20
uv run tm-core kb show-collection stn_20260922_0028 --limit 30 --offset 0
```

查看构建 warning 审计：

```powershell
uv run tm-core kb audit
```

## 单真源与历史分叉收口

- **正负提示词真源**：各动作节点目录下的 `tags.txt`（KB 导入与 Web 编辑均以 `tags.txt` 为准）。
- **分类真源**：各动作节点目录下的 `classify.yaml`。
- **节点元数据真源**：`meta.yaml`（存放 `character_scope`、`clothing.state` 与人工编写的有效 `description`；不再写入无意义的迁移模板 `description`）。
- **知识库唯一入口与产物位置**：仅以 `refactor` 下的 `uv run tm-core kb ...`（索引落盘于 `refactor/cache/action_catalog/`）为准；`design/动作改2/tools/knowledge_base`、`design/动作改2/kb/` 以及旧 `action-kb-search` / `action-kb-maintainer` Skill 均已标记 `DEPRECATED` 并重定向至此。

