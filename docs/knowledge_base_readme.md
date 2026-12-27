# 动作知识库使用说明

在 PromptAtelier 仓库根目录执行 `uv run tm-core kb …`。命令默认返回 UTF-8 JSON，也可用 `--format yaml`。索引只读取动作素材，契约保存最终逐帧提示词，重建 KB 不会改写源节点或已有契约。

## 建库与检查

```powershell
uv run tm-core kb status
uv run tm-core kb import --log-level info
uv run tm-core kb audit
```

配置按 `--config`、`TAGS_MACHINE_KB_CONFIG`、`configs/knowledge_base.yaml`、应用配置（通常是 `configs/local.yaml`）的顺序查找。默认动作根为 `<design_root>/动作改2`，索引在 `cache/action_catalog`。导入构建 SQLite + FTS5，成功后原子切换 `current.json`，保留当前及上一份构建。相同内容可复用。日常查询只读当前索引，`show --raw` 额外读取磁盘文件。

使用自定义 KB 配置的旧项目可参照 [配置示例](../configs/knowledge_base.example.yaml) 将动作源调整为 `new` 和 `legacy`，设置 `originals_only: true` 后运行 `kb import`。仍显式指定独立实体动作组目录的旧配置保留原扫描规则。没有挂载 legacy、也没有旧库清单的独立旧项目，支持原来的实体 `st_*` 目录。

### 收录与引用

- 默认按两个源目录的直接子目录发现动作。有 `classify.yaml` 就收录，不要求已导出视图。缺分类的节点不进入动作表，`status.skipped_unclassified` 分源统计有提示词文件或元数据但缺分类的目录。补齐文件后重新导入即可。空正向保留以供审计，搜索默认过滤。旧配置仍可用 `--missing-classify` 查未分类记录。
- 正负词优先读取 `tags.txt`，没有文本时回退到 `meta.yaml`。旧库允许没有 `meta.yaml`。分类属性来自 `classify.yaml`。有文件但内容异常时查看 `kb audit`。
- 原始动作 ref 为 `new/<目录名>` 或 `legacy/<目录名>`。内容相同的节点共用 `alias_group`，保留各自的原始 ref。路径别名 `path_aliases` 与内容别名 `aliases` 是两件事。
- `category_view_manifest.json` 提供新版 `pn_*` 分类和 `stn_*` 批次。旧版分类来自 `legacy_category_view_manifest.json`，`st_*`、`story*` 组成员来自 `legacy_manifest.json`。清单只建立关系，未挂接到视图的已分类节点仍能搜索。所需清单缺失时，可按现有联接的实际目标建立关系，视图中的实体副本不会增加原始动作。
- `categories` 是所属分类目录，`collections` 是动作组名列表，`memberships` 逐次记录组名、从 1 开始的 `position` 和 `total`。完整结果还带组内路径 `member_ref`。一个节点可以多次出现在同组或不同组。清单中缺失或未分类的成员保留原位并显示 `has_action: false`。
- `kb show`、`kb similar`、`kb related` 支持用视图路径查询原始节点。后续重建会继承同一动作库上版索引中仍可解析的历史路径，当前映射优先。删除索引后从零构建只能恢复当前关系。契约读取实际素材，旧路径失效时先用 `kb show <旧路径>` 找原始 ref，再核对契约。

`status` 的 `relation_version` 应为 1，`originals_only` 应为 true。关注 `stats.searchable_count`、`category_count`、`unmapped_members` 和 `path_alias_count`。新鲜度只比较根目录和清单修改时间，在原目录里直接改词或补分类后仍应主动导入。需更新分类目录或组关系时先同步视图清单，再导入 KB。

## 找动作

```powershell
uv run tm-core kb facets
uv run tm-core kb search --source new --cast solo --pose standing --text umbrella --compact
uv run tm-core kb search --source legacy --cast solo --limit 5 --compact
uv run tm-core kb show "new/雨中撑伞校服回头"
uv run tm-core kb show "new/雨中撑伞校服回头" --raw
```

省略来源时查两个库。不同字段取交集，同字段重复指定或用逗号分隔取并集。英文按词匹配，中文按子串匹配，空格分词后所有词都要命中。可用 `--min-star 3`、`--clean-only`、`--character-scope` 等缩小范围。命中后检查 `hygiene_notes` 中的旧语法和画风残留。

`search` 默认返回 10 条，用 `--limit`、`--offset` 分页或用 `--all` 取消数量限制。先在满足条件的节点内选同词代表，`--all-sources` 保留不同原始路径的同词节点。一般搜索默认优先取每组 2 条，候选不足再补回，`--max-per-group 0` 可关闭。脚本先用 `--compact` 读取精简字段，再对入选 ref 执行 `show`。

## 按目录和动作组查询

```powershell
uv run tm-core kb categories --source new --cast solo --text sfw
uv run tm-core kb collections --kind stn --cast solo
uv run tm-core kb collections --kind story
$group = 'stn_20261005_4'
$category = 'pn_human_solo_sfw_upper_body_standing_misc_02'
uv run tm-core kb categories --collection $group
uv run tm-core kb search --collection $group --compact
uv run tm-core kb search --category $category --compact
uv run tm-core kb search --collection $group --category $category --pose standing --compact
uv run tm-core kb show-collection $group --all
```

`categories` 返回分类目录及符合条件的有正向词的原始成员数，计数保留同词节点。目录可能合并小分类，不能从目录名推断姿势。需要精确属性时另加 `--pose`、`--domain` 等。指定一个组时 `search` 按首次出现顺序列动作，仍会折叠同词结果。完整浏览用 `show-collection`，保留所有位置，默认每页 30 条，`--offset` 从 0 开始。

## 反查关系、换构图和查重

```powershell
$ref = 'new/20261005_4_01_狐面和服持扇夜立'
uv run tm-core kb related $ref --by category --compact
uv run tm-core kb related $ref --by collection --compact
uv run tm-core kb related $ref --collection stn_20261005_4 --neighbors 2 --compact
uv run tm-core kb similar $ref --mode diverse --cross-collection --min-sim 0.35 --compact
uv run tm-core kb similar $ref --mode similar --source new
uv run tm-core kb similar $ref --mode duplicate
uv run tm-core kb similar --tags "solo, standing, umbrella, rain" --mode duplicate
```

`related --by` 排除原节点，未归组或未归类时返回空列表。`--neighbors N` 从每次出现的位置向前后各取 N 个位置，跳过空缺，不跨组补位。用 `anchor_position`、`position`、带正负号的 `distance` 辨别顺序。默认最多显示 10 条，多组命中时可加 `--collection` 和 `--limit`。

相似度按去权重、统一大小写和下划线后的正向标签集合计算 Jaccard。可用 `--source`、`--category`、`--collection` 限制候选。`--cross-collection` 排除与输入 ref 共享任一动作组的候选，只传标签时无法判断同组。

| 模式 | 用法 |
|---|---|
| `similar` | 默认模式。保留相似变体，最低相似度默认 0.40 |
| `diverse` | 依相似度排序，与任一已选结果相似度达到 `--dedup-threshold`（默认 0.80）就跳过并继续补位 |
| `duplicate` | 默认最低相似度 0.80，包含同词别名，排除输入节点自身 |

`total` 为候选数，`folded` 是挑选本次结果时因候选彼此过近而跳过的数量。少量标签容易低于门槛，先做关键词搜索。契约落盘规则见[编写规范](../src/tags_machine_core/compose_contracts/authoring_guide.md#动作知识库检索kb)。

