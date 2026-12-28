# 动作知识库使用说明

在 PromptAtelier 仓库根目录执行 `uv run tm-core kb …`。命令默认返回 UTF-8 JSON，也可用 `--format yaml`。索引只读取动作素材，契约保存最终逐帧提示词，重建 KB 不会改写源节点或已有契约。

## 建库与检查

```powershell
uv run tm-core kb status
uv run tm-core kb import --log-level info
uv run tm-core kb audit
```

配置查找顺序为 `--config`、`TAGS_MACHINE_KB_CONFIG`、`configs/knowledge_base.yaml`、`TAGS_MACHINE_CONFIG`，最后依次尝试 `configs/local.yaml`、`configs/cloud.yaml` 和 `configs/local.example.yaml`。默认动作根为 `<design_root>/动作改2`，索引在 `cache/action_catalog`。

| 配置文件 | 文件内相对路径的基准 |
|---|---|
| 专用 KB 配置 | YAML 所在目录，适用于 `action_root` 和 `catalog_dir` |
| `configs/` 下的应用配置 | `configs` 的上一级项目目录，适用于 `legacy.design_root` 和 `runtime.cache_dir` |
| 其他位置的应用配置 | YAML 所在目录 |

绝对路径按原值使用。命令行和两个环境变量都可以指定同一份应用配置。在仓库外运行时，建议传配置文件的绝对路径。工作目录仅影响从哪里找到配置文件。

导入构建 SQLite + FTS5，成功后原子切换 `current.json`，保留当前及上一份构建。相同内容可复用。日常查询只读当前索引，`show --raw` 额外读取磁盘文件。显式使用 `--session` 时另存本地查阅记录。

使用自定义 KB 配置的旧项目可参照 [配置示例](../configs/knowledge_base.example.yaml) 将动作源调整为 `new` 和 `legacy`，设置 `originals_only: true` 后运行 `kb import`。仍显式指定独立实体动作组目录的旧配置保留原扫描规则。没有挂载 legacy、也没有旧库清单的独立旧项目，支持原来的实体 `st_*` 目录。

### 收录与引用

- 默认按两个源目录的直接子目录发现动作。有 `classify.yaml` 就收录，不要求已导出视图。缺分类的节点不进入动作表，`status.skipped_unclassified` 分源统计有提示词文件或元数据但缺分类的目录。补齐文件后重新导入即可。空正向保留以供审计，搜索默认过滤。旧配置仍可用 `--missing-classify` 查未分类记录。
- 正负词优先读取 `tags.txt`，没有文本时回退到 `meta.yaml`。旧库允许没有 `meta.yaml`。分类属性来自 `classify.yaml`。有文件但内容异常时查看 `kb audit`。
- 原始动作 ref 为 `new/<目录名>` 或 `legacy/<目录名>`。动作使用独立的原始 ref。`kb show` 可以从组内或分类路径反查原始 ref。
- `category_view_manifest.json` 提供新版 `pn_*` 分类和 `stn_*` 批次。旧版分类来自 `legacy_category_view_manifest.json`，`st_*`、`story*` 组成员来自 `legacy_manifest.json`。清单只建立关系，未挂接到视图的已分类节点仍能搜索。所需清单缺失时，可按现有联接的实际目标建立关系，视图中的实体副本不会增加原始动作。
- `categories` 是所属分类目录。`memberships` 逐次记录组名 `ref`、从 1 开始的 `position` 和组内总数 `total`，一个节点可以在同组或不同组中多次出现。
- `kb show`、`kb similar`、`kb related` 支持用视图路径查询原始节点。后续重建会继承同一动作库上版索引中仍可解析的历史路径，当前映射优先。删除索引后从零构建只能恢复当前关系。契约读取实际素材，旧路径失效时先用 `kb show <旧路径>` 找原始 ref，再核对契约。

`status` 的 `relation_version` 应为 1，`originals_only` 应为 true。关注 `stats.searchable_count`、`category_count`、`unmapped_members` 和 `path_alias_count`。新鲜度只比较根目录和清单修改时间，在原目录里直接改词或补分类后仍应主动导入。需更新分类目录或组关系时先同步视图清单，再导入 KB。

## 找动作

```powershell
uv run tm-core kb facets
uv run tm-core kb search --source new --cast solo --pose standing --text umbrella
uv run tm-core kb search "cross-section" --limit 5
uv run tm-core kb search --source legacy --cast solo --limit 5
uv run tm-core kb show "new/雨中撑伞校服回头"
uv run tm-core kb show "new/雨中撑伞校服回头" "new/20261005_4_01_狐面和服持扇夜立"
```

省略来源时查两个库。不同字段取交集，同字段重复指定或用逗号分隔取并集。`--cast` 兼容 `1girl`、`"1boy 2girls"`、`2boys2girls`、`ffm` 等别名。`search` 会在 `warnings` 中提示归一化结果或未知属性的可用值。可用 `--min-star 3`、`--clean-only`、`--character-scope` 缩小范围。

**搜索词必须全部命中。** 位置关键词与 `--text` 合并查询，英文按词匹配，中文按子串匹配。各词可以分布在名称、正向词和分类中。例如 `kb search rain --text window` 与 `kb search "rain window"` 等价。没有动作同时命中时返回 `total: 0` 和空列表。按任务保留核心动作或道具，逐次减少次要条件后重查。`total` 大于 0 但 `remaining` 为 0 时，先检查手动排除和会话已看数量。

### 查看动作详情

普通 `kb show` 返回正向全文、分类及关系，省略负向词和内部校验字段。显式传 `--raw` 可检查完整源文件和原始记录。

- 传 1 个参数返回单条对象。传 2 个或更多参数时，即使全部指向同一个动作，也返回 `action-show-batch/v1` 批量结构。
- `requested_count` 记录输入参数数量。先把组内路径、分类路径和历史路径解析成原始 ref，再按首次出现顺序去重。`returned_count` 记录实际返回的动作数。不同原始 ref 即使正向词相同也分别保留。
- 部分路径找不到时，`missing` 列出缺失的输入路径。全部找不到时命令返回退出码 2。`--raw` 沿用相同的批量规则。

```powershell
# 同一动作的组内路径和原始路径，批量返回 1 条，requested_count 为 2
uv run tm-core kb show "stn_20261005_4/01_狐面和服持扇夜立" "new/20261005_4_01_狐面和服持扇夜立"
```

### 排序与折叠

普通 `search` 先排除指定和已看过的原始 ref，在相关性排序的候选中折叠相似动作，再优先展示每组前 2 个代表项，最后分页。变体不占组内名额。同组第 3 条及以后的代表项排到后面，仍可翻到。优先级对整份结果计算一次。分组取动作所属的第一个动作组，没有动作组时按可识别的作品编号前缀分组，其余各自独立。`--max-per-group 0` 关闭这个排序偏好，`--full` 只关闭折叠。

`related --by` 沿用上述排序。指定单一动作组时按原始组序排列。`similar` 保留输入相似度排序，`related --neighbors` 和 `show-collection` 保留位置顺序。

## 两种动作列表

`search`、`similar`、`related`（包括相邻位置）和 `show-collection` 共用两种输出模式。每个独立展示的动作都有完整的 `positive`、`classification`、`character_scope`、`clothing_state`、`categories` 和 `memberships`。有星级或质量提醒时另附 `star_rating`、`hygiene_notes`。读取原始正向词时保留权重、顺序和质量词。两种模式都省略负向词、预览和内部哈希。

| 查询方式 | 返回内容 | 分页单位 |
|---|---|---|
| 默认 | 代表动作，近似候选附在对应的 `variants` 内 | 代表项 |
| `--full` | 按查询顺序逐条列出所有命中的变体，保留同词节点 | 原始结果 |

四种动作列表都支持下文的分页、字符预算和多轮排除。要完整展开所有位置，请在不带会话和排除条件的情况下用 `--all --full`。结果可能很长，建议先限定动作组、分类或关键词。

```powershell
uv run tm-core kb search --text "1721556351"
uv run tm-core kb search --text "1721556351" --fold-threshold 0.90
uv run tm-core kb search --text "1721556351" --full
uv run tm-core kb search --text "1721556351" --all --full
```

### 同一条件翻页

`--offset` 从 0 开始。默认每页最多 10 条，`show-collection` 最多 30 个位置。`--max-chars` 默认 8000，按实际输出的 JSON 或 YAML 字符数控制整页大小，包含元数据、变体和末尾换行。条数和字符预算先达到哪项就在哪项停止。`--full` 同样分页。`--all` 解除条数和默认字符限制，手动指定的 `--max-chars` 仍然生效。

```powershell
$page = uv run tm-core kb search --text "school uniform" --limit 10 --max-chars 8000 | ConvertFrom-Json
$page.results
if ($null -ne $page.next_offset) {
    uv run tm-core kb search --text "school uniform" --limit 10 --max-chars 8000 --offset $page.next_offset
}
```

翻页时保持查询条件、折叠设置和排序不变。直接传返回的 `next_offset`，不要累加 `limit`。例如前 8 条已经占满预算时，下一页从 8 开始。`next_offset` 为 `null` 表示当前查询结束。`truncated_by` 为 `limit` 或 `max_chars` 时说明触发了哪项限制。`output_chars` 是本次实际字符数。首条动作连同全部变体已超出预算时仍完整返回并标记 `over_budget: true`，正向词和 Diff 都不会被截断。

### 换条件继续选材

同一选材任务从第一次查询起复用一个 `--session` 名称，换关键词、筛选条件或列表命令时也能跳过已看过的动作。不同任务用不同名称。可以重复传 `--exclude-ref`，指定原始 ref、动作组成员路径或分类目录下的动作路径。手动排除只对当次查询生效。

```powershell
$session = "scene01-rain-r1"
uv run tm-core kb search --text umbrella --session $session
uv run tm-core kb search --text rain --session $session --exclude-ref "new/雨中撑伞校服回头"
uv run tm-core kb similar "new/雨中撑伞校服回头" --session $session --min-sim 0.35
```

- 会话只记成功输出的代表项和 `variants[].ref`，包括仅展示了 Diff 的变体。手动排除、分页跳过和字符预算外的动作都不计入。入选变体用 `kb show <变体ref>` 查看全文。
- 同一动作从不同路径进入时按原始 ref 排除。会话下一轮从剩余结果的开头取，`next_offset` 为 **0** 表示还可以继续，只有 `null` 才表示当前条件已看完。省略 `--offset` 直接重复命令即可。显式跳页后若只剩前面跳过的候选，`truncated_by` 为 `offset`，从 0 继续即可补看。换条件后仍可以继续用同一个会话。
- `show-collection` 的空位按 `member_ref` 记一次，同一原始动作已看过后，后续查询会跳过它的所有位置。核对完整顺序、重复位置或相邻帧时省略 `--session` 和 `--exclude-ref`。
- 会话文件默认位于 `cache/kb_search_sessions/<名称>.json`，跨命令保留，不写入索引或契约。名称可用中英文、数字、下划线、短横线和点，不能用路径。想重新查看全部候选时省略会话参数或换一个新名称。

### 如何读折叠差异

`--fold-threshold` 控制候选之间的相似度，默认 0.80，范围为 (0, 1]。先筛选和排序，再按去权重、统一大小写及下划线的正向标签集合计算 Jaccard 相似度。每个候选归入达到阈值的最相似代表项，同分时选排位靠前的代表。阈值越高，折叠越少。即使设为 1，标签集合完全相同的动作仍可能折叠。用 `--full` 完全关闭折叠。

例如，`legacy/20240721_1721556351_new` 下的一条变体为

```json
{
  "ref": "legacy/20240721_1721556351_new__st_rp_bound_new",
  "similarity": 0.8571,
  "diff": {
    "added": ["forest", "outdoor"],
    "removed": ["black background"]
  }
}
```

`diff` 的方向从代表项到变体，只比较正向词。权重改变会表现为移除旧词、加入新词，仅词序变化时标记 `order_changed`。空 `diff` 只表示正向词无可见变化，不能据此推断分类、组内位置或其他属性相同。选中变体时，用 `kb show <变体ref>` 查看该节点的正向全文、分类和关系。只有显式的 `kb show <ref> --raw` 会读取源文件，可能包含负向词和内部校验信息。

| 字段 | 含义 |
|---|---|
| `total`（整组用 `member_count`） | 查询命中数，包含本轮手动排除和会话排除的部分 |
| `excluded_manual`、`excluded_seen` | 分别为手动排除、会话排除的条数。重叠部分只计入手动排除 |
| `remaining` | 排除后、折叠前的候选数，等于 `representative_count` 加 `folded_total` |
| `representative_count`、`folded_total` | 全部剩余候选中的代表项数、变体数 |
| `returned_count`、`folded` | 本页实际独立展示的条数、附带变体数 |
| `session`、`session_seen_count`、`remaining_distinct` | 会话名、本次输出后累计看过的不同 ref 数、这次输出前剩余的不同 ref 数 |

`kb status` 的 `stats.searchable_count` 和 `kb facets` 的 `record_count` 都统计有正向词的原始动作数，与无条件 `kb search` 的 `total` 一致。`stats.canonical_count` 按建库时归一化的正负词组合去重，并包含保留供审计的空正向节点。搜索时先对完整命中集做排除、折叠和排序，再按 `--limit`、`--offset` 和字符预算取页。改变页大小不会改变 `total`。

## 按目录和动作组查询

```powershell
uv run tm-core kb categories --source new --cast solo --text sfw
uv run tm-core kb collections --kind stn --cast solo
uv run tm-core kb collections --kind story
$group = 'stn_20261005_4'
$category = 'pn_human_solo_sfw_upper_body_standing_misc_02'
uv run tm-core kb categories --collection $group
uv run tm-core kb search --collection $group
uv run tm-core kb search --category $category
uv run tm-core kb search --collection $group --category $category --pose standing
uv run tm-core kb show-collection $group --full --all
```

`categories` 返回分类目录和符合条件的有正向词的原始成员数。目录可能合并小分类，不能从目录名推断姿势。需要精确属性时另加 `--pose`、`--domain` 等。指定一个组时 `search` 按首次出现顺序列动作。分镜核对用 `show-collection --full`，按 `next_offset` 翻页。`items[]` 的 `action_ref` 为原始动作路径，`member_ref` 为组内目录路径，`order` 为原始序号。缺失位置保留 `has_action: false`，没有提示词。分类目录、组名、属性统计以及单个动作详情不涉及折叠。

## 反查关系、换构图和查重

```powershell
$ref = 'new/20261005_4_01_狐面和服持扇夜立'
uv run tm-core kb related $ref --by category
uv run tm-core kb related $ref --by collection --fold-threshold 0.90
uv run tm-core kb related $ref --collection stn_20261005_4 --neighbors 2 --full
uv run tm-core kb similar $ref --cross-collection --min-sim 0.35 --fold-threshold 0.85
uv run tm-core kb similar $ref --source new --full
uv run tm-core kb similar $ref --mode duplicate --full
uv run tm-core kb similar --tags "solo, standing, umbrella, rain" --mode duplicate --full
```

`related --by` 排除原节点，未归组或未归类时返回空列表。`--neighbors N` 先在原顺序中从每次出现的位置向前后各取 N 个位置，跳过空缺，不跨组补位，再对命中的结果折叠。逐位置比对时加 `--full`，用 `anchor_position`、`position`、带正负号的 `distance` 辨别顺序。

`similar` 的两个阈值作用不同。

- `--min-sim` 控制输入与候选的匹配下限，默认 0.40。查重用 `--mode duplicate`，下限默认 0.80。每个独立展示结果的 `similarity` 均相对输入。少量标签容易达不到下限，可先用 `search`。
- `--fold-threshold` 只控制命中结果如何分组，`variants[].similarity` 相对代表动作。用 `--full` 展开仍遵守输入相似度范围和来源条件。`--cross-collection` 排除与输入 ref 共享任一动作组的候选，只传标签时无法判断同组。

契约选材与来源登记见[编写规范](../src/tags_machine_core/compose_contracts/authoring_guide.md#动作知识库检索kb)。

