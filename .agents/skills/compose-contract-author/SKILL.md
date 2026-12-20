---
name: compose-contract-author
description: >-
  用于 PromptAtelier 的 Agent 拼接契约。主 Agent 与用户确认方案后写计划和逐帧提示词，或修改已有契约并安排复核。受派的提示词复核子 Agent 审查词块和前后帧风险。支持按用户指定画风测试或出讨论例图。
---

# 写 Agent 拼接契约

## 选择任务

- **新写契约**。主 Agent 完整阅读[编写规范](../../../src/tags_machine_core/compose_contracts/authoring_guide.md)（写初稿阶段无需预读复核规范），用 `contract show` 读要求，用 `contract context --summary` 看全组，再按 `--members` 分段取素材。与用户确认方案后，交付计划区和逐帧提示词。有状态变化规划时，用 `contract pack-review <id> --kind prompt` 打包材料（已自动内嵌 `prompt_reviewer_guide.md`），再按[主 Agent 复核调度手册](../../../src/tags_machine_core/compose_contracts/review_guide.md#主-agent-派单方式)派发独立复核（单轮待审帧较多时，按段用 `--frames` 打包并**并行多开**多个审词子 Agent 分工，主 Agent 汇总交界），并将复核报告与裁决记录落盘到 `<出图目录>/.contract_review/<id>/reports/`。
- **修改已有提示词**。主 Agent 从当前版本、改动要求和相关帧开始，沿用已确认的方案。按[提示词修订与重出流程](../../../src/tags_machine_core/compose_contracts/review_guide.md#提示词修订与重出流程)按改动影响选择完整复核、定向快审或工具放行。重出后由图片复核子 Agent 看图，主 Agent 根据落盘在 `<出图目录>/.contract_review/<id>/reports/` 的文字报告修正仍有问题的帧，再交审词，进入下一轮（同帧同缺陷连续 2 轮未改善时触发止损，转告用户）。
- **受派复核提示词**。直接完整阅读主 Agent 提供的 `pack-review` 材料包（已内嵌全部审词规范与材料，无需再读本 Skill 或 `review_guide.md`）；若独立接单则读[提示词复核子 Agent 规范](../../../src/tags_machine_core/compose_contracts/prompt_reviewer_guide.md)。严格按固定 4 节骨架输出缺陷报告与高风险点核验轨迹，由主 Agent 裁决。

写或改正式提示词时，先按名称查找 V4.5 的 `nai45-prompt` 或 V5 / V5 Curated 的 `nai5-prompting`，读完入口及其要求的资料再写。查找顺序和完整适配见[写提示词前必读的 Skill](../../../src/tags_machine_core/compose_contracts/authoring_guide.md#写提示词前必读的-skill)。出图后看实际图片用 `compose-contract-review`。

### 外部提示词 Skill 覆盖边界

| 维度 | 听外部提示词 Skill | 听契约规范 |
|---|---|---|
| 词法与表达 | 权重语法、语言、角色动作表达、镜头与构图词 | — |
| 流程与格式 | — | 沿用契约头脑风暴与确认方案（不另起外部构思流程）；使用 Markdown 帧格式与 `positive cN` 角色块 |
| 画风 / 质量 / 参数 | — | 禁止在帧内写画师名、质量前后缀或生图参数，全部由画风 / renderer 处理 |
| 长度校验 | 参考其建议上限 | 以 `contract check` 真实分词器结果为准 |

## 命令（在 PromptAtelier 仓库根目录执行）

| 命令 | 作用 |
|---|---|
| `uv run tm-core contract show <id> [--summary] [--frames f01-f30] [--frames-only] [--config <应用配置>]` | 请求部分（节点、定制要求、选项）、计划区（preamble）、目标格式摘要、已写的帧。`--summary` 每帧只给标题、来源、角色、token 数；`--frames` 只看一段；`--frames-only` 省略公共头只列帧 |
| `uv run tm-core contract set-frame <id> <frame_id> [--positive …] [--negative …] [--block "positive c1=…"] [--json-file <文件\|->]` | 只替换目标帧的提示词代码块（不动契约其余内容），立即返回最新词块、token 与本帧校验问题 |
| `uv run tm-core contract context <id> [--summary] [--members 1-20] [--member N]` | 素材：角色各分区的词、主动作组（若有）每个成员的正向/负面词、分类（phase/cast/pose…）、`character_scope`、`clothing_state`、服装、背景。**先 `--summary` 看全组结构，再 `--members` 分段取提示词**；整组一次取出可能有几十 KB，会被截断 |
| `uv run tm-core contract action-group <组ref> [--summary] [--members 1-20] [--member N]` | 跨组借用素材：按段查看任意 `st_*` / `stn_*` 动作组的摘要与成员词块（不限于当前契约绑定的主动作组） |
| `uv run tm-core contract check <id>` | 解析 + 校验，输出 issues（JSON）；有 error 时退出码 1 |
| `uv run tm-core contract pack-review <id> [--kind prompt] [--frames f05-f08] [--context-frames 1] [--prev-report <路径>]` | 一键打包给提示词复核子 Agent 的 Markdown 材料包（含衔接帧、要求、计划、词块与校验摘要），返回 `pack_path` 与 `suggested_report_path` |
| `uv run tm-core contract prompt <id> --kind tools` | 重新输出要求 prompt |
| `uv run tm-core contract create [--action-group <组>] [--slug <后缀>] --character <角色> [--character <角色2>] [--clothing <ref>] [--background <ref>] [--format <id>] [--requirements <文字> \| --requirements-file <文件>] [--no-keep-order] [--no-new-frames] [--max-new-frames N]` | 新建契约（等同 Web 新建），输出新 id；省略 `--action-group` 时为无主动作组的自由 / 跨组编排契约 |
| `uv run tm-core contract clone <id> [--action-group <组> \| --no-action-group] [--slug <后缀>] [--requirements …] [--with-frames]` | 基于已有契约新建：复制请求部分，可替换定制要求和选项；`--with-frames` 连帧一起复制，在旧版上改 |
| `uv run tm-core contract artists [--query <搜索词>]` | 列出正在运行的后台的可用画风与 ref，供用户指定 |
| `uv run tm-core contract generate <id> --artist <ref> [--frames f01,f05] [--nt 1] [--dry-run] [--wait]` | 按契约帧出图；草稿可用。预检不花额度；去掉 --dry-run 后提交后台任务，结果带图片路径 |
| `uv run tm-core contract job <任务id> [--wait] [--timeout 600]` | 查出图进度和结果；等待超时任务仍继续，不要重提 |
| `uv run tm-core contract results <id>` / `contract review <id> --sheets` | 出图结果和复核，见 `compose-contract-review` Skill |
| `uv run tm-core kb facets` / `kb search [--cast …] [--domain …] [--pose …] [--character-scope …] [--text "词"] [--min-star 3] [--clean-only] [--limit 10] [--max-per-group 2]` / `kb show <ref>` | 检索动作知识库（SQLite + FTS5，免 `--config` 自动加载）：先用受控字段缩范围再配 `--text`，`search` 默认返回 10 条、同故事集最多 2 条防连拍刷屏、`new/` 与高星级优先、带 `hygiene_notes` 提示旧权重/画风残余与 `collections`；`show` 返回精简完整正负词（`--raw` 读源文件） |
| `uv run tm-core kb similar <ref> [--cross-collection] [--min-sim 0.45]` / `kb similar --tags "…"` | 基于规范化标签精确 Jaccard 找近似动作骨架（抽卡不稳换同题材替代构图，或入库前查重） |
| `uv run tm-core kb collections [--kind stn\|st] [--domain …] [--cast …] [--text "词"]` / `kb show-collection <组ref> [--limit 30] [--offset 0] [--all]` / `kb status` | 按主题发现 `stn_*` / `st_*` 动作组与分页成员（配合 `contract action-group` 取词）；`kb status` 查看索引新鲜度与健康统计 |

`--config` 默认取 `$TAGS_MACHINE_CONFIG`，再找 `configs/local.yaml`、`configs/cloud.yaml`。契约文件在 `<design_root>/动作改2/contracts/<id>.md`。`tm-core kb` 命令无需手动传 `--config`，自动按 `$TAGS_MACHINE_KB_CONFIG` → `configs/knowledge_base.yaml` → `configs/local.yaml` 推导并查询本地 SQLite 索引（未构建或素材库大更新后运行一次 `uv run tm-core kb import`）。
触发规则：在**无主动作组的自由/跨组编排**、**新增涉及新体位/道具/构图的 `custom` 帧**，或**审图后同帧构图/体位反复抽偏需大改骨架**时，先用 `kb search` / `kb collections` 检索现成稳定动作骨架（日常单帧局部小改词无需全搜）；直接复用骨架写 `source: <动作ref>`，融合改造写 `source: custom` + `inspired_by: <动作ref>`。
命令输出统一是 UTF-8 的 JSON（要求 prompt 是 Markdown）；在 PowerShell 里中文乱码时先设 `$OutputEncoding = [Console]::OutputEncoding = [Text.UTF8Encoding]::new()`。

`artists / generate / job` 使用正在运行的 PromptAtelier 后台，无需浏览器。自动读取 `runtime/dev_web.json`，也可用 `--server http://127.0.0.1:53211` 或 `$PROMPTATELIER_URL` 指定；使用**该后台**的配置和契约目录，不接受 `--config / --root`。其他本地契约命令仍按上面的配置规则。

## 测试与讨论例图

- 生图前先确认用户指定的画风；没有指定就先问，可用 `contract artists --query` 列候选供用户选，不要自行选择。用户在当前沟通里已指定则沿用。
- 用户要试图或沟通方案时，可以先在当前契约里写少量代表帧（保留 `pending`），`contract check` 检查后用 `--frames` 精确选择，不要把示例请求扩大为整份契约批量生图。
- 先 `contract generate <id> --artist <ref> --frames f01,f05 --dry-run` 看最终提示词、模型、尺寸、token，**首次预检时核对画风实际模型与契约 `target_format` 是否一致**（防止模型不匹配或 token 超限）；实际提交去掉 `--dry-run`，可加 `--wait`。异步提交返回任务 id，后续用 `contract job <任务id> --wait`。超限先精简，用户接受截断时才加 `--allow-over-limit`。
- 支持 `--size contract|random|portrait|landscape|square|custom`、`--width / --height`、`--nt`、`--seed`、`--negative`、`--character-prompts auto|off`、`--add-male-caption`、`--comfyui-target`、`--frame-interval`、`--frame-interval-jitter`。当 `--nt > 1` 且未指定 `--frame-interval` 时，帧与帧之间默认自动加入 1~2 秒自适应平滑等待（缓存命中与最后一帧不等待；传 `--frame-interval 0` 可关闭）。
- 默认跨契约复用相同有效参数的成功图片；随机 seed／随机尺寸也复用第一次结果。需要新的候选时用 `--force`；提示词、画风参数等变了自动重出。失败、图片丢失不会复用。
- NovelAI 契约生图可加 `--retry-every 15`，当前张请求失败后等 15 秒，用同一 seed 和画幅重发。加 `--max-attempts 5` 表示每张最多发送 5 次（含首次），省略上限会一直重试到成功或取消。省略 `--retry-every` 沿用后台默认退避。预检会回显策略；等待期间用 `contract job <任务id>` 查看重试事件，或向 `POST /api/jobs/<任务id>/cancel` 取消。帧间等待仍由 `--frame-interval` 控制。
- 主 Agent 将返回的图片路径交给图片复核子 Agent，按需用 `contract review <id> --sheets` 准备联系表。由子 Agent 看例图，主 Agent 依据审片报告向用户反馈并附图片路径。复核流程见 `compose-contract-review`。

## 出图交付

生图完成后，主 Agent 在给用户的回复里按帧列出可点击的故事板链接。从任务结果 `result.items` 中取每个成功帧的 `storyboard_url` 作为链接地址，链接文字带帧号（如「查看 f05」）。同帧多张候选共用一个链接；部分成功时列出成功帧的链接，并注明失败帧。

## 帧格式

````markdown
## f01 推门进教室
source: new/20260930_0101_01_推门进教室
characters: c1
size: portrait

```positive
akemi_homura, mahou_shoujo_madoka_magica,
black_hair, long_hair, purple_eyes,

1girl, solo, opening door, walking, looking at viewer, light smile,
night, classroom, window
```

```negative
red_glasses
```

这里的文字是本帧备注，例如为什么去掉了某些服装词。
````

- 帧 id：`f01`、`f02`…，插入的新帧用 `f02b`。id 用来回挂出图结果，写好后不要改。
- **计划区标题**：front matter 之后、`## f01` 之前的所有计划区标题必须用 `###`，严禁写 `## 计划区`（`parser.py` 会把所有 `##` 行当成帧定义）。
- `source`：主动作组成员的 `ref`（也接受 `#2` 这种组内序号），或直接写跨组动作节点 `ref`（如 `new/...`、`st_其他组/...`，照常自由改词、不改源节点、不挤占 `max_new_frames`）；纯原创帧或多动作融合帧写 `custom`。参考过的动作写进 `inspired_by`（逗号分隔；主组/跨组/custom 帧均可附带辅助参考）。
- `characters`：本帧出现的角色 id。`size`：可选，`portrait` / `landscape` / `square`，只写方向。
- 代码块里可以随意换行、空行分组；提交生图时按格式 profile 把换行当分隔符。
- 帧备注规范：备注只描述本帧画面剧情定位与当前现况，**严禁写入改词历史、修 Bug 日志或提示词调试过程**；须另起行精简标注 4 项正交状态（各自单独列行、每行 10~25 字短语），并与 `positive` / `negative` 严格对齐：
  - `【穿着状态：...】`（跨帧穿搭与脱卸进度）
  - `【背景：...】`（环境要素与近景留白边界）
  - `【姿态：...】`（站/坐/跪/躺/骑乘等基准体位与重心，可附裁切说明；不混写细碎手部动作，防止误留互斥体位词或反向压制 `upright`/`lying`）
  - `【女孩表情：...】`（眼神+口部+神态演进；背面/出画写不可见防强行露脸，多女主可写 `【表情：c1 ...；c2 ...】`）
- 男配角外观约束：若契约或用户未明确限定男方发色、发型、衣着等具体特征（如仅写 `faceless male` / `nude male`），正向与负向都保持精简，不额外强加发色、光头抑制或衣着修饰词以免污染画面主体。
- 负向按需精简：原本仅因正向提示词引入、删掉正向词后不会自然漂移出的要素（如从正词移除的场景地板词或非角色自带服饰），直接从正向删除即可，不要额外堆入 `negative` 强压，避免多余负向词干扰风格或引发意外抑制。

## 多角色

契约选了多个角色（c1、c2…）、目标格式支持分角色提示词（`contract show` 的 format 段）时，画面里有两个及以上角色的帧这样写：

| 代码块 | 写什么 |
|---|---|
| ```` ```positive ```` | 画面共用的部分：人数 tag（`2girls` 等）、互动、构图镜头、背景环境。不写某个角色专属的词 |
| ```` ```positive c1 ```` / ```` ```positive c2 ```` | 这个角色自己的全部内容：性别词（`girl` / `boy`）、身份词（角色名、发色瞳色）、服装，以及动作里属于这个人的部分（姿势、表情、谁对谁做什么） |
| ```` ```negative c1 ```` | 可选，只对这个角色生效的负面词 |

````markdown
## f01 坐在腿上
source: #1
characters: c1, c2

```positive
2girls, yuri, sitting on lap, night, classroom, window
```

```positive c1
girl, akemi_homura, black_hair, long_hair, purple_eyes, sitting behind, hands on another's waist, smile
```

```positive c2
girl, kaname_madoka, pink_hair, twintails, pink_eyes, sitting on lap, open mouth, blush
```
````

- `characters:` 列出的每个角色都要有自己的 ```` ```positive cN ````。
- 动作素材里的行内写法 `::character A: … ::` / `::character B: … ::`：把 A、B 里的词挪进对应的 cN 块，主提示词里删掉这一段，**不要两种写法混用**（混用时行内块会原样提交，`contract check` 报 error）。默认 A→c1、B→c2；定制要求说明了谁做什么时按要求对应。块里原来的角色名、发色等换成该角色自己的身份词。
- 只出现一个角色的帧（单人特写等）可以只写 ```` ```positive ````。
- 单主角 + 无独立角色节点的男性配角（如 `1girl, 1boy` 的 `faceless male`）在 NAI V4.5 出图时，若涉及半脱丝袜、裙摆、特殊肢体接触等易串色/串位服饰，**同样推荐直接显式写 ```` ```positive c1 ````、```` ```positive c2 ```` 与 ```` ```negative c2 ````**（屏蔽男方误穿 `pantyhose, stockings, legwear, skirt, dress`）；`contract check` 对未建档的 `c2` 仅报 `warn`，出图时会自动走 `explicit` 分角色提示词模式，且注意勿在 `c2` 与 `positive` 重复写互相冲突的手臂动作（如同时写 `hugging from behind` 与 `grabbing breasts`）。
- 出图时：NovelAI V4+ 画风把 cN 块作为角色提示词提交；V3 画风、ComfyUI 画风或关掉 Character Prompts 时，cN 块并进主提示词。

## 校验器（contract check）

`frame_structure`（帧标题、source、positive 齐全，id 不重复）、`weight_syntax`、`bracket_balance`、`token_length`（和 NovelAI 官网同样的分词器和上限，超限是错误）、
`language`（不允许中文的格式里检出 CJK）、`forbidden_tags`、`duplicate_tags`、`tag_conflict`（如 barefoot 与 socks）、
`character_count`（人数 tag 与 characters、动作 cast）、`character_blocks`（角色块齐全、行内块与 cN 块混用、角色词写错块）、
`source_exists`、`coverage`（动作组里没被任何帧用到的成员）、
`identity_anchor`（帧的 characters 里有某角色，提示词里却没有这个角色的任何身份词）、
`frame_novelty`（和上一帧去掉全组共用词后只差一个词或完全相同；换了画幅或出场人物的不算）。

`contract check` 结果里的 `tokens` 给出每帧正向的 token 数和上限（V4+ 是主提示词加各角色提示词的合计）。出图时画风前后缀和质量词还会再占几十个 token，接近上限的帧要精简。
