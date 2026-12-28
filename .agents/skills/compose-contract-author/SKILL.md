---
name: compose-contract-author
description: >-
  用于 PromptAtelier 的 Agent 拼接契约。主 Agent 与用户确认方案后写计划和逐帧提示词，或修改已有契约并安排复核。受派的提示词复核子 Agent 审查词块和前后帧风险。支持按用户指定画风测试或出讨论例图。
---

# 写 Agent 拼接契约

## 选择任务

- **受派负责一个阶段**。直接按下方「分阶段并行调整」执行，沿用主 Agent 已确认的全局方案。审词或审图子代理只交报告，改词、扩展和重出由该阶段负责人执行。
- **新写契约**。主 Agent 完整阅读[编写规范](../../../src/tags_machine_core/compose_contracts/authoring_guide.md)（写初稿阶段无需预读复核规范），用 `contract show` 读要求，用 `contract context --summary` 看全组，再按 `--members` 分段取素材。与用户确认方案后，交付计划区和逐帧提示词。有状态变化规划时，用 `contract pack-review <id> --kind prompt` 打包材料（已自动内嵌 `prompt_reviewer_guide.md`），再按[主 Agent 复核调度手册](../../../src/tags_machine_core/compose_contracts/review_guide.md#主-agent-派单方式)派发独立复核（单轮待审帧较多时，按段用 `--frames` 打包并**并行多开**多个审词子 Agent 分工，主 Agent 汇总交界），并将复核报告与裁决记录落盘到 `<出图目录>/.contract_review/<id>/reports/`。
- **修改已有提示词**。主 Agent 从当前版本、改动要求和相关帧开始，沿用已确认的方案；若改动了阶段镜头、构图或状态安排，**同一轮内同步更新契约顶部计划区**。**改词防越改越差（保西瓜、别抠芝麻）**：修词前先写清本帧**不可退让的 P0 核心构图与叙事功能**（景别、同屏 vs 分格、人物互动关系、核心动作与情绪张力）；严禁为了补次要道具（手套/铐环细节/吊坠）而偷换景别、强塞 `2panels` 把单幅同屏双飞/并排改成左右 1v1 分屏。新图与**历史最佳轮次**对照一旦出现构图退化，立即回退原骨架或重选 `kb` 参考，禁止在错骨架上继续叠补丁。按[提示词修订与重出流程](../../../src/tags_machine_core/compose_contracts/review_guide.md#提示词修订与重出流程)按改动影响选择完整复核、定向快审或工具放行（依据上轮审片报告做明确局部增删词且不改状态链时，走 `contract check` 0 error + 审阅 warn 的**工具放行**，免开审词子 Agent 空转；**该分级判定、改词、审词与修补闭环一律由对应阶段负责人自己执行，主控不得越权代改或截断闭环代派审词**）。重出后由图片复核子 Agent 看图，主 Agent 根据落盘在 `<出图目录>/.contract_review/<id>/reports/` 的文字报告修正仍有问题的帧，进入下一轮（同一帧同一缺陷连续 3 轮出图仍未改善时触发熔断，转告用户）。
- **受派复核提示词**。直接完整阅读主 Agent 提供的 `pack-review` 材料包（已内嵌全部审词规范与材料，无需再读本 Skill 或 `review_guide.md`）；若独立接单则读[提示词复核子 Agent 规范](../../../src/tags_machine_core/compose_contracts/prompt_reviewer_guide.md)。严格按固定 4 节骨架输出缺陷报告与高风险点核验轨迹，由主 Agent 裁决。

写或改正式提示词时，先按名称查找 V4.5 的 `nai45-prompt` 或 V5 / V5 Curated 的 `nai5-prompting`，读完入口及其要求的资料再写。查找顺序和完整适配见[写提示词前必读的 Skill](../../../src/tags_machine_core/compose_contracts/authoring_guide.md#写提示词前必读的-skill)。出图后看实际图片用 `compose-contract-review`。

## 分阶段并行调整

主控在派单前查本任务的分工和交付记录。使用稳定的任务 ID、分段、轮次与阶段标识，每段登记原负责人、帧范围、任务书与预期文件。相同任务已在跑就等原回报，已交付就核对结果，返工优先续聊原负责人。重启、压缩或收到重复通知后先恢复分工，禁止凭记忆重派或改成由临时代理接管。进程退出、文件交付、验收通过分开记录。对仍由他人处理的重叠帧暂停派单。

1. 主 Agent 编写全局计划和初稿，按原帧编号划分互不重叠的阶段，例如 `f11-f20`、`f21-f30`。**超过 30 帧的超长契约在正式全幕铺开前，须先做 4–6 帧垂直切片试拍**（覆盖双人互动、关键拘束道具、特效/UI、多人大场景、特写原型），走完「出图→盲审→用户拍板」锁死核心视觉词表与**非阻断豁免表**并写入计划区 `### 全局要求`。中途大改设定或扩帧时，须先更新契约头部计划区再派发阶段负责人。
2. 派单时必须交代完整负责人交接包：**① 本幕对应设计稿与原写词意图路径（如 `s*_design*.md` / `s*_write_task.md`，含原动作组物理递进节奏与情绪红线——严禁只扔报错/盲审报告不给设计稿让其盲改）；② 本契约设定卡（≤20 行）与全量用户红线（人设、表情禁区、极简负词口径、豁免表）；③ 阶段目标/起止状态/锁定与保护帧/可扩展范围及盲审报告路径；④ 已授权画风及扣除画风前缀占用后的单帧纯词块 exact T5 token 上限（当前画风占 152–160，理论安全值 `≤ 350` tokens，以 `--dry-run` 实际 `total ≤ 512` 为准）**。优先续跑原阶段负责人会话；若因上下文过重需新开干净会话，仍须完整回传上述 ①–④ 材料。流程 100% 沿用本 Skill 与 `compose-contract-review`，**严禁主控另写土规矩覆盖原流程或剥夺阶段负责人自主闭环权**。**阶段负责人拥有本幕端到端闭环权**：在同一轮及后续迭代中，「盲审分诊 → 改词 → 分级判定（完整复核 / 定向快审 / 依据上轮审片报告做明确局部增删词时走工具放行）→ 审词发现问题由负责人自己修补闭环 → 校验与出图（通过 `batch-set-frames` 原生文件锁落盘，或按主控约定交出已闭环终版 JSON）→ 两步盲审」全部由阶段负责人持续推进，直到全部过线或触发止损/熔断（同一帧同一缺陷连续 3 轮出图仍未改善：首出第 1 轮 → 改词重出第 2 轮 → 改词重出第 3 轮）；**主控严禁把「改词」和「审词/修补」切开，严禁主控调用子代理（`delegate_task`），严禁主控越权代改提示词、严禁绕开负责人直接代派审词或盲审子代理；主控只负责全局设计、派发任务、跨幕共享主契约的带锁合并（同步 `notes`/`size`）、队列排队协调、跨段衔接与总验收汇报**（未获用户明确拍板前，主控与负责人均严禁替用户 `PUT picks` 锁图）。 超长契约应维护单一状态板（各幕进度、锁定帧、待裁决清单与最新拍板口径），每完成设计定稿或每推进 3–4 幕可新开干净主控会话读状态板接力，防反复压缩失忆。派出后主 Agent 暂停修改已分配的帧。
3. 阶段负责人运行 `uv run tm-core contract show <id> --section f11-f20`。阶段包括 `f20a`、`f20b` 等末帧扩展。可只读相邻帧核对衔接。各阶段使用独立的草稿和任务结果文件名，避免重用同一临时文件。
4. 阶段负责人独占本段帧号区间，**默认**只通过下表的原生带锁局部编辑命令修改本段（多帧改词优先用 `contract batch-set-frames --json-file -` 走单事务文件锁，避免超长命令行参数与野脚本整文件覆写；若主控为防并发写冲突改为统一锁合并，则由负责人交出**已闭环终版 JSON** 后由主控原样合并，主控不得增删改一字提示词；用户拍板锁定的帧直接用 `contract lock` 写入 `locked: true` 原生保护）。新增帧沿用原编号加字母，例如在 `f20` 后加 `f20a`、`f20b`，继续追加时用 `--after f20b`。保留已有编号、全局要求、计划和状态。不得整份覆写 Markdown 或全量导入。每帧只有一个负责人，遇到编号冲突先重读该段。
5. 运行 `contract check <id>`，只处理本段问题，跨段问题交主 Agent。按授权预检并出图（后台同渲染后端已自动 FIFO 排队，多幕可直接提交无需人肉错峰），用 `contract job <id> --wait` 等待结果（切勿手写 `urllib` 轮询或超时重提）。单批出齐后直接传整批任务 JSON 给 `pack-review --images-file <job.json> --frames ...` 切片并发盲审，全程沿用同一个 `--section`（**CLI 强制要求原始帧范围格式如 `f11-f20`，禁加 `s3_`/`s7_` 等前缀**）。
6. 完成后回报修改及新增帧、任务 id、故事板链接、报告路径、交界状态和未解决项（待确认清单只列未解硬伤/止损边界/需用户拍板项）。主 Agent 统一核对跨段衔接、全局校验和覆盖情况，负责最终汇总和设置 `done`。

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
| `uv run tm-core contract insert-frame <id> --after f21 --file f21-extra.md` | 插入一个或多个完整扩展帧，如 `## f21a 标题`、`## f21b 标题`。文件只写帧，含来源和正向词，不带契约头或计划 |
| `uv run tm-core contract replace-frame <id> f21a --file f21a.md [--unlock] [--new-shot]` | 原位修改整帧保留历史。只有旧编号改作新镜头时才加 `--new-shot`，此帧和后续派生都从新镜头开始。两种命令均支持 `--file -` 从 stdin 读入，默认拒绝已锁定帧 |
| `uv run tm-core contract show <id> [--summary] [--frames f01-f30] [--frames-only] [--config <应用配置>]` | 请求部分（节点、定制要求、选项）、计划区（preamble）、目标格式摘要、已写的帧。`--summary` 每帧只给标题、来源、角色、锁定态、token 数；`--frames` 只看一段；`--frames-only` 省略公共头只列帧 |
| `uv run tm-core contract set-frame <id> <frame_id> [--positive …] [--negative …] [--block "positive c1=…"] [--json-file <文件\|->] [--unlock]` | 只替换目标帧的提示词代码块（不动契约其余内容），立即返回最新词块、token 与本帧校验问题；默认拒绝已锁定帧 |
| `uv run tm-core contract batch-set-frames <id> --json-file <文件\|-> [--expected-hash …] [--unlock]` | 单事务批量替换多帧提示词代码块（JSON `{帧id: {代码块名: 文本}}`），走文件锁一次写回，规避 Windows 命令行长度上限与野脚本覆写 |
| `uv run tm-core contract lock <id> --frames f35,f45` / `unlock <id> --frames f35` | 锁定/解锁用户已拍板帧（写入/移除 `locked: true`），锁定帧默认禁止改词与重出 |
| `uv run tm-core contract context <id> [--summary] [--members 1-20] [--member N]` | 素材：角色各分区的词、主动作组（若有）每个成员的正向/负面词、分类（phase/cast/pose…）、`character_scope`、`clothing_state`、服装、背景。**先 `--summary` 看全组结构，再 `--members` 分段取提示词**；整组一次取出可能有几十 KB，会被截断 |
| `uv run tm-core contract action-group <组ref> [--summary] [--members 1-20] [--member N]` | 跨组借用素材：按段查看任意 `st_*` / `stn_*` 动作组的摘要与成员词块（不限于当前契约绑定的主动作组） |
| `uv run tm-core contract check <id>` | 解析 + 校验，输出 issues（JSON）；有 error 时退出码 1 |
| `uv run tm-core contract pack-review <id> [--kind prompt] [--frames f05-f08] [--context-frames 1] [--prev-report <路径>]` | 一键打包给提示词复核子 Agent 的 Markdown 材料包（含衔接帧、要求、计划、词块与校验摘要），返回 `pack_path` 与 `suggested_report_path` |
| `uv run tm-core contract prompt <id> --kind tools` | 重新输出要求 prompt |
| `uv run tm-core contract create [--action-group <组>] [--slug <后缀>] --character <角色> [--character <角色2>] [--clothing <ref>] [--background <ref>] [--format <id>] [--requirements <文字> \| --requirements-file <文件>] [--no-keep-order] [--no-new-frames] [--max-new-frames N]` | 新建契约（等同 Web 新建），输出新 id；省略 `--action-group` 时为无主动作组的自由 / 跨组编排契约 |
| `uv run tm-core contract clone <id> [--action-group <组> \| --no-action-group] [--slug <后缀>] [--title <标题>] [--requirements …] [--with-frames]` | 派生请用 `--with-frames`，复制计划、帧和锁定状态，并自动关联当时已有的同号帧生成记录。返回 `derived_from` 和 `linked_summary`。只复制请求时省略 `--with-frames`。可传 `--expected-hash` 校验来源版本 |
| `uv run tm-core contract artists [--query <搜索词>]` | 列出正在运行的后台的可用画风与 ref，供用户指定 |
| `uv run tm-core contract generate <id> --artist <ref> [--frames f01,f05] [--nt 1] [--dry-run] [--wait] [--allow-locked]` | 按契约帧出图；草稿可用。`--dry-run` 预检不花额度且已自动剥离 vibe base64；去掉 `--dry-run` 提交后台任务（同渲染后端自动 FIFO 排队，默认保护锁定帧） |
| `uv run tm-core contract job <任务id> [--wait] [--timeout 1800]` | 查出图进度和结果；超时返回 `wait_timed_out/still_running`，切勿重提，也无需手写轮询脚本 |
| `uv run tm-core contract results <id> [--frames f01] [--all]` / `contract review <id> --sheets` | `results` 的每帧 `linked` 另列来源图、原始轮次及失败或取消项。可直接查图，无需重新生成。换号、新增帧不继承。默认复核和本地状态只统计本契约，详见 `compose-contract-review` Skill |
| `uv run tm-core kb facets` / `kb search ["词"] [--source new] [--cast …] [--pose …] [--text "词"] [--limit 10]` | 位置关键词与 `--text` 合并，所有词均须命中。零命中时保留核心动作或道具，逐步减少次要词再查。`--cast` 支持 `1girl`、`"1boy 2girls"`、`2boys2girls` 等别名。省略 `--source` 同搜 `new`、`legacy`。可用 `--clean-only` 过滤旧语法和画风残留。 |
| `uv run tm-core kb show <ref1> [<ref2> …]` | 核对正向全文、分类和组内位置，普通查询省略负向词。多个输入固定读 `results`，动作组和分类路径会按原始 ref 去重并保留首次出现顺序。检查 `missing`，登记实际入选的原始 ref。仅排查源文件时加 `--raw`。 |
| `uv run tm-core kb similar <ref> --cross-collection --min-sim 0.40 --fold-threshold 0.80` | **已有好参考想扩多种体位/构图变体、或连续重出崩构图换骨架时优先用**。`--min-sim` 控制输入与候选的匹配下限，结果少可降到 0.35。`--fold-threshold` 控制候选间折叠，调高可少折叠。查重用 `--mode duplicate --full`。 |
| `uv run tm-core kb categories` / `kb collections` / `kb search --collection <组> --category <分类目录>` | 按组或分类找动作，同时指定时取交集。要精确姿势请加 `--pose`，不能从目录名推断。 |
| `uv run tm-core kb related <ref> --by category` / `--by collection` / `--neighbors 2 --full` | **命中高星动作后顺藤摸瓜看同分类其他写法、同动作组或前后衔接帧**。跨组重复时用 `--collection <组>` 限定。`kb show-collection <组> --all --full` 逐位置核对原顺序和空缺。 |

**查看变体再选材**。`search`、`similar`、`related`、`show-collection` 默认按正向标签相似度 ≥ 0.80 折叠。代表项的 `positive` 是全文。`variants` 仅含 `ref`、相对代表项的 `similarity` 和正向词 `diff`（`added`、`removed`、`order_changed`）。空差异不保证分类相同。选中变体用 `kb show <变体ref>` 核对独立正向词和分类，登记变体自己的 ref。`--full` 逐条展开当前页，`--all --full` 取全部。两种模式都省略负向词。

**多轮选材**。普通搜索先折叠，再优先展示每组 2 个代表项。同一选材任务从第一轮起复用 `--session <契约ID-段落-轮次>`，换关键词或改用 `similar`、`related` 时也沿用。仅实际输出的动作和变体会被记住。可重复传 `--exclude-ref <ref>` 手动排除。换任务时换会话名。核对完整组序和相邻帧时去掉会话与排除条件。

**继续浏览**。四种列表默认 `--max-chars 8000`，整条保留正文和 Diff。普通翻页将返回的 `next_offset` 传给 `--offset`，不要按 `limit` 推算下一页。会话中 `next_offset` 为 0 时直接重复命令取新候选，为 `null` 时当前条件已看完。详见[分页和会话说明](../../../docs/knowledge_base_readme.md#同一条件翻页)。

`show`、`generate`、`results`、`review`、`pack-review` 支持 `--section f11-f20`。单独用 `--frames f11-f20` 仍会在 f20 处停止。三个局部写入命令可用 `--expected-hash` 校验普通 `show` 返回的整份契约 `file_hash`，其他段改动也会使它失效。

契约命令省略 `--config` 时先取 `TAGS_MACHINE_CONFIG`，再查 `configs/local.yaml`、`configs/cloud.yaml`。契约文件在 `<design_root>/动作改2/contracts/<id>.md`。`tm-core kb` 默认按 `TAGS_MACHINE_KB_CONFIG`、`configs/knowledge_base.yaml`、`TAGS_MACHINE_CONFIG`、默认应用配置查找。可显式传 `--config configs/local.yaml`。`configs/` 下应用配置的相对路径以项目根目录为准，专用 KB 配置以 YAML 所在目录为准。从仓库外执行时传配置文件绝对路径。未构建或素材库大更新后运行 `uv run tm-core kb import`。
在**自由或跨组编排**、**新增涉及新体位、道具、互动或构图的帧**、**审图后反复偏离，准备换构图**时先查 KB。局部修词无需全搜。`kb status` 可查索引状态。默认只收录 `new/`、`legacy/` 中存在 `classify.yaml` 的原始节点，动作组和分类由视图关联。用 `categories`、`memberships` 查看来源关系，按 `position` 找组内位置。跨组复用写 `source: new/...` 或 `source: legacy/...`，融合改造写 `source: custom` 并把原始 ref 列入 `inspired_by`。主组内同一动作多次出现时用 `contract context` 返回的 `#序号` 或成员路径。旧视图路径先用 `kb show` 换算，完整规则见[知识库说明](../../../docs/knowledge_base_readme.md)。
命令输出统一是 UTF-8 的 JSON（要求 prompt 是 Markdown）；在 PowerShell 里中文乱码时先设 `$OutputEncoding = [Console]::OutputEncoding = [Text.UTF8Encoding]::new()`。

`artists / generate / job` 使用正在运行的 PromptAtelier 后台，无需浏览器。自动读取 `runtime/dev_web.json`，也可用 `--server http://127.0.0.1:53211` 或 `$PROMPTATELIER_URL` 指定；使用**该后台**的配置和契约目录，不接受 `--config / --root`。其他本地契约命令仍按上面的配置规则。

## 测试与讨论例图

- 生图前先确认用户指定的画风；没有指定就先问，可用 `contract artists --query` 列候选供用户选，不要自行选择。用户在当前沟通里已指定则沿用。
- 用户要试图或沟通方案时，可以先在当前契约里写少量代表帧（保留 `pending`），`contract check` 检查后用 `--frames` 精确选择，不要把示例请求扩大为整份契约批量生图。
- 先 `contract generate <id> --artist <ref> --frames f01,f05 --dry-run` 看最终提示词、模型、尺寸、token，**首次预检时核对画风实际模型与契约 `target_format` 是否一致**（防止模型不匹配或 token 超限）；实际提交去掉 `--dry-run`，可加 `--wait`。异步提交返回任务 id，后续用 `contract job <任务id> --wait`。超限先精简，用户接受截断时才加 `--allow-over-limit`。
- 支持 `--size contract|random|portrait|landscape|square|custom`、`--width / --height`、`--nt`、`--seed`、`--negative`、`--character-prompts auto|off`、`--add-male-caption`、`--comfyui-target`、`--frame-interval`、`--frame-interval-jitter`。当 `--nt > 1` 且未指定 `--frame-interval` 时，帧与帧之间默认自动加入 1~2 秒自适应平滑等待（缓存命中与最后一帧不等待；传 `--frame-interval 0` 可关闭）。
- 默认跨契约复用相同有效参数的成功图片；随机 seed／随机尺寸也复用第一次结果。需要新的候选时用 `--force`；提示词、画风参数等变了自动重出。失败、图片丢失不会复用。
- NovelAI 契约生图可加 `--retry-every 15`，当前张请求失败后等 15 秒，用同一 seed 和画幅重发。加 `--max-attempts 5` 表示每张最多发送 5 次（含首次），省略上限会一直重试到成功或取消。省略 `--retry-every` 沿用后台默认退避。预检会回显策略；等待期间用 `contract job <任务id>` 查看重试事件，或向 `POST /api/jobs/<任务id>/cancel` 取消。帧间等待仍由 `--frame-interval` 控制。
- 主 Agent 将返回的图片路径交给图片复核子 Agent，按需用 `contract review <id> --sheets` 准备联系表。由子 Agent 看例图，主 Agent 依据审片报告向用户反馈并附图片路径。复核流程见 `compose-contract-review`。复核人用 `submit-review` 提交原文。负责人逐包用 `validate-review` 验证正式回执后再核对内容，裁决单独记录。文件存在、进程退出都不能作为验收依据。

## 出图交付

生图完成后，主 Agent 在给用户的回复里按帧列出可点击的故事板链接。从任务结果 `result.items` 中取每个成功帧的 `storyboard_url` 作为链接地址，链接文字带帧号（如「查看 f05」）。同帧多张候选共用一个链接；部分成功时列出成功帧的链接，并注明失败帧。

## 帧格式

````markdown
## f01 推门进教室
source: new/20260930_0101_01_推门进教室
characters: c1
size: portrait
stage: 序章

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
- `stage` 可选，填写阶段或幕号，供 Web 展示和搜索。单行自由文本，如 `03`、`序章` 或 `第二幕 · 重逢`。
- `source`：主动作组成员的 `ref`（也接受 `#2` 这种组内序号），或直接写跨组动作节点 `ref`（如 `new/...`、`st_其他组/...`，照常自由改词、不改源节点、不挤占 `max_new_frames`）；纯原创帧或多动作融合帧写 `custom`。参考过的动作写进 `inspired_by`（逗号分隔；主组/跨组/custom 帧均可附带辅助参考）。
- `characters`：本帧出现的角色 id。`size`：可选，`portrait` / `landscape` / `square`，只写方向（对应竖图 / 横图 / 方图；省略则为任意/`random`）。
- 代码块里可以随意换行、空行分组；提交生图时按格式 profile 把换行当分隔符。
- 帧备注规范：备注只描述本帧画面剧情定位与当前现况，**严禁写入改词历史、修 Bug 日志或提示词调试过程**；须另起行精简标注 5 项正交状态（各自单独列行、每行 10~25 字短语），并与 `positive` / `negative` 及 `size:` 严格对齐：
  - `【尺寸：竖图/横图/方图/任意，带原因】`（对应 `size:` 元数据：`portrait`/`landscape`/`square`/省略；写清选型原因，防惯性照抄同一画幅）
  - `【穿着状态：...】`（跨帧穿搭与脱卸进度）
  - `【背景：...】`（环境要素与近景留白边界）
  - `【姿态：...】`（站/坐/跪/躺/骑乘等基准体位与重心，可附裁切说明；不混写细碎手部动作，防止误留互斥体位词或反向压制 `upright`/`lying`）
  - `【女孩表情：...】`（眼神+口部+神态演进；背面/出画写不可见防强行露脸，多女主可写 `【表情：c1 ...；c2 ...】`）
- 男配角外观约束：若契约或用户未明确限定男方发色、发型、衣着等具体特征（如仅写 `faceless male` / `nude male`），正向与负向都保持精简，不额外强加发色、光头抑制或衣着修饰词以免污染画面主体。
- **状态分镜切换优于复杂过程描摹（详略得当）**：遇到脱衣、拆发带、褪手套、解手铐、转移绑床等复杂过渡时，**严禁拆成多帧强迫 AI 表演中间过程动作**（AI 极易画出畸形手、错位肢体与无意义废帧）。应直接用**两帧前后状态对比分镜**（上一帧旧状态 → 下一帧新状态）简洁直切，如「两人被锁链绑着被人拉走 → 下一帧直接被绑在床上双手向上、身体一览无遗」，把帧数与精力集中在核心性交体位与高潮情绪递进上。
- 负向严格后置（**初稿禁加负面**）：**首次写词时禁止预先添加任何 `negative`（含 `negative cN`）**，一律优先用正向提示词（主体、构图、景别、状态、光影）表达清楚。**只有出图真实暴露了漂移或污染问题后**，才针对该具体缺陷补入最小必要负词；且若问题源于旧正词，直接从正向删词，严禁靠堆负词硬压。严禁无实证预封 `1boy`、`detached penis`、`floating penis`、`dark wall` 等会误伤主体的词或整批搬运负词列表；严禁把角色强绑定的专属特征/配色词写进 `negative`。

## 多角色

目标格式支持分角色提示词（`contract show` 的 format 段）时，画面里有两个及以上角色的帧按下表编写，包括只有一个顶层角色、其余为临时配角的情况。

**按提交顺序写帧头**。例如顶层只有 `c1, c2`，要把临时配角 `c3` 插在两人之间，就写 `characters: c1, c3, c2`，为 `c3` 写非空的 `positive c3`，需要负面词时用 `negative c3`。只提交有正向块的角色，帧头未列出的先按顶层节点顺序补齐，其余按正向块出现顺序追加。

**合并与改序**。交接时保留每帧的 `characters`，合并时按帧头顺序排列正负块，勿用 `sorted()` 按角色编号重排。调整提交顺序要改帧头。`set-frame` 和 `batch-set-frames` 只改词块，不能通过移动词块覆盖帧头。生效的顺序变化会更新 `prompt_hash`。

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
- 单主角 + 无独立角色节点的男性配角（如 `1girl, 1boy` 的 `faceless male`）在 NAI V4.5 出图时，若涉及半脱丝袜、裙摆、特殊肢体接触等易串色/串位服饰，**同样推荐直接显式写 ```` ```positive c1 ````、```` ```positive c2 ```` 与 ```` ```negative c2 ````**（屏蔽男方误穿 `pantyhose, stockings, legwear, skirt, dress`）；把 `c2` 列入帧头并提供非空的 `positive c2` 即可通过角色列表检查，帧头只列 `c1` 时会提示漏列，出图时会自动走 `explicit` 分角色提示词模式，且注意勿在 `c2` 与 `positive` 重复写互相冲突的手臂动作（如同时写 `hugging from behind` 与 `grabbing breasts`）。若在 `pov, from above` 场景遇到四手碰撞或动作反转（如女方推拒被画成男方抓女臂），同样可用此 `c1`/`c2` 隔离：**将 `lying on back, spread legs` 与女方动作及 `target#grabbing`（与手臂权重块拆开）放入 `c1`**；**`c2` 仅写底缘伸手抓腰（`boy, faceless male, nude male, reaching in from bottom edge, male forearms, 1.3::male hands on waist, grabbing waist::, source#grabbing`，勿在 `c2` 内写 `male out of frame`）**；`negative c2` 严封 `2::standing, full body, male torso, male chest, male head, male face, male hips, male thighs, male legs, male butt::` 与女方特征，`negative c1` 仅封 `boy, male, male hands, male arms`（Shared Base 含 `penis in pussy` 时切勿在 `negative c1` 封 `penis`）。
- **局部特写构图防“单方腰斩”红线**：切勿在带完整 `1boy` 坐姿躯干的场景里写 `head out of frame, upper body out of frame` 只裁女方上身（极易画出男方上身在画、女方腰部以上凭空消失的畸形图）；特写须么保持女方上半身与睡颜在画，要么按 `nai45-prompt` 局部特写规范只留局部交合与女方延出顶框的小腹裙摆、不画男方完整躯干。
- 出图时：NovelAI V4+ 画风把 cN 块作为角色提示词提交；V3 画风、ComfyUI 画风或关掉 Character Prompts 时，cN 块并进主提示词。

## 校验器（contract check）

`frame_structure`（帧标题、source、positive 齐全，id 不重复）、`weight_syntax`、`bracket_balance`、`token_length`（和 NovelAI 官网同样的分词器和上限，超限是错误）、
`language`（不允许中文的格式里检出 CJK）、`forbidden_tags`、`duplicate_tags`、`tag_conflict`（如 barefoot 与 socks）、
`character_count`（人数 tag 与 characters、动作 cast）、`character_blocks`（角色块齐全、行内块与 cN 块混用、角色词写错块）、
`source_exists`、`coverage`（动作组里没被任何帧用到的成员）、
`identity_anchor`（帧的 characters 里有某角色，提示词里却没有这个角色的任何身份词）、
`frame_novelty`（和上一帧去掉全组共用词后只差一个词或完全相同；换了画幅或出场人物的不算）、`prompt_pitfalls`（仅 `warn`：负向写负权重、正负同词或词根对冲、Shared Base 被 `negative cN` 误封、`knees_up`/`headless_male` 等 NAI 高频词条与景别陷阱）。

`contract check` 结果里的 `tokens` 给出每帧正向的 token 数和上限（V4+ 是主提示词加各角色提示词的合计）。出图时画风前后缀和质量词还会再占几十个 token，接近上限的帧要精简。
