---
name: compose-contract-review
description: >-
  用于 PromptAtelier 契约出图后的复核、挑图与重出建议。主 Agent 准备审片材料并裁决，图片复核子 Agent 看联系表、原图和候选，核实实际画面与前后帧穿帮。
---

# 复核 Agent 拼接契约的出图结果

## 主 Agent 准备材料与裁决

**审后更换动作参考**。仅由修订负责人在盲审结束后查询。用 `uv run tm-core kb related <ref> --neighbors 2 --full` 逐位置检查衔接。换构图用 `kb similar <ref> --cross-collection --min-sim 0.40 --fold-threshold 0.80`。结果少可降低 `--min-sim` 到 0.35 或用 `kb related <ref> --by category`。用 `kb search --collection <组> --category <分类> --pose <姿势>` 验证交集。默认折叠，`--full` 展开当页。两者都提供独立展示动作的完整正向词和分类，省略负向词。`variants[].diff` 仅为相对代表项的正向增删或词序变化。若选变体，用 `kb show <变体ref>` 核对其完整正向词和分类。判断画面仍以实际图片为准，盲看阶段不提供检索结果。

审后检索要求 `kb search` 的全部关键词同时命中。若 `total` 为 0，保留核心动作，去掉次要环境或修饰词再查。若 `total` 大于 0 且 `remaining` 为 0，先检查排除条件和会话。用 `kb show <ref1> <ref2>` 核对多个候选，按原始 ref 去重，按首次出现顺序读取 `results`，查看 `missing`。普通单查和批查都省略负向词。

审后换构图时，普通搜索先折叠，再优先展示每组 2 个代表项。同一帧的本轮选材复用 `--session <契约ID-帧ID-轮次>` 跳过已展示的动作和变体。可重复传 `--exclude-ref <ref>` 排除不合适的动作。默认 `--max-chars 8000`。普通翻页把 `next_offset` 传给 `--offset`，会话中为 0 时重复查询，为 `null` 时当前条件已查完。逐位置核对时省略会话和排除条件。详见[KB 使用说明](../../../docs/knowledge_base_readme.md#换条件继续选材)。

打包复用和重审规则适用于审词和审图。使用稳定的 `--review-round <轮次>` 时，整批重试沿用原标识。重复请求会返回 `reused=true` 和原材料路径。先查原负责人和报告，`report_exists=true` 仅表示文件存在。复核人按包尾命令用 `submit-review` 提交完整原文。负责人执行 `uv run tm-core contract validate-review "<原始 pack_path>"`，确认 `verified` 后核对内容与授权。`needs_check` 须核查，草稿通过不算正式提交。已有审查在跑时等待回报，不重复派发。若旧图已有报告且词版已变化，先核实是否传入旧任务文件，优先使用新版出图。仅在明确要求独立重审或已确认原包损坏时加 `--force-new`，保留原始报告和盲看快照。

**多角色顺序核查**。主 Agent 在预检或解锁后的复核中，对照帧头与实际提交词。例如 `characters: c1, c3, c2` 要求临时配角 `c3` 第二个提交。只计有正向块的角色，漏列的按顶层节点顺序、再按正向块出现顺序补齐。NovelAI 显式分角色时，按 `--dry-run` 或对应 PNG 元数据中的正负 `char_captions` 逐项核对。提交顺序不保证画面站位，实际位置由盲审确认。有效顺序改变会更新 `prompt_hash`，不要用旧词版图片验证新顺序。

**分阶段协作**。阶段负责人在自己负责的范围内承担下述派单与裁决职责。每幕全程固定使用主 Agent 分配的同一个 `--section` 名称（如 `f11-f20`；**CLI 校验强制要求原始帧范围格式，禁止拼 `s3_`/`s7_` 等前缀，否则 exit 2**），禁止按子批临时改名制造碎片目录。打包前必须先核查已有 `reports/image_r*.md` 与 `packs/`，严禁漏看已落盘报告重复打包。`pack-review --images-file <整批job.json> --frames ...` 本身已支持从整批任务 JSON 中按 `--frames` 切片筛选目标帧，**严禁手写脚本拆分子集 JSON，也禁止边出图边按 1 帧 1 包零碎派单**——应等单批（通常 6–8 帧）出齐后再按 **3 帧/包（≤9 张图）** 一次性 **4–6 路并发**派发盲审子代理。相邻阶段作为只读衔接参考。一个包交给一位审图子代理完成两步复核，子代理只提交盲看记录和报告。工具将各包原文保存至 `suggested_report_path`，阶段负责人汇报路径和回执，主 Agent 统一汇总。若派单后修改了目标词版，须按新版重新打包。

1. 优先使用 `uv run tm-core contract pack-review <id> --kind image --sheets [--image <路径> | --images-file <文件>] [--frames …] [--ref-frames …] [--artist …] [--include-stale] [--prev-report <路径>] [--guidance-file <路径|->]` 生成审图材料包。遇到跨段呼应或镜像构图帧（如尾帧镜像开篇 `f01`）时，加上 `--ref-frames f01` 把参照帧代表图一并带入。`--kind image` **默认启用两步门控盲看模式**：`pack_path` 仅含阶段一盲看规范（`image_blind_guide.md`）、无剧透联系表与原图路径，彻底剥离提示词、备注、计划、帧标题、上轮报告与主 Agent 核查引导；子 Agent 写完盲看记录并调用 `uv run tm-core contract unlock-review <pack_path> --blind-file <盲看记录>` 锁定快照后，工具才会依据派单快照生成并返回含契约提示词、备注、计划、主 Agent 阶段二引导与 `image_reviewer_guide.md` 的阶段二上下文包 `context_pack_path`。主 Agent 可直接把新生成批次的 `--image` / `--images-file`（支持 `contract job --wait` 输出 JSON）传入，自动归帧并为衔接帧带 1 张代表图；未传时默认只打包当前词版（`--include-stale` 才包含旧词版），且分段 `--sheets` 写入独立 `packs/image_rN/<包名>_sheets/` 目录互不覆盖。必要时也可用 `contract show`、`contract results` 查看细节。
2. 按[主 Agent 派单方式](../../../src/tags_machine_core/compose_contracts/review_guide.md#主-agent-派单方式)把阶段一盲看材料包路径交给能看图的子 Agent（`pack-review` 默认自动附带前后各 1 帧衔接），**派单消息里严禁剧透提示词、帧标题、预期构图或改动摘要**（上轮报告与主 Agent 阶段二核查引导统一通过 `--prev-report` 与 `--guidance-file` 封装进门控，待阶段二解锁后呈现）。**控制单次看图负载**：单个图片复核子 Agent 单次最多审 **2–3 帧（≤9 张候选原图）**；总帧数或候选数超出时，必须按段分别 `pack-review --frames` 并**并行多开**多个独立看图子 Agent 分工，避免注意力稀释漏查。主 Agent 默认只读**已锁定盲看快照（`*_blind_locked.md`）+ 阶段二最终审片报告**，按[验收与退回标准](../../../src/tags_machine_core/compose_contracts/review_guide.md#主-agent-验收与退回标准)核对覆盖、核验轨迹、逐张候选覆盖、零评价原则及**单调不降级（严禁阶段二洗白阶段一已锁定的视觉硬伤）**，并在工具返回的 `report_dir` 保留原件，另存汇总和裁决记录（如 `image_r1.md`、`prompt_r1.md`）。出现选秀式汇报、彩虹屁/审美评价、越权放行、跳过两步盲看、**阶段二擅自撤销/降级阶段一盲看硬伤**、用“自然出画”替画面内部腰斩/躯干消失开脱或缺少核验轨迹时，直接退回重写；缺少看图子 Agent 就标明待视觉复核。**发给用户挑图前兜底**：主 Agent 处于包含提示词、备注与历史报告的污染上下文中，切忌用主 Agent 自己顺着局部 checklist 看图替代盲看复核；跨轮汇总每帧拟展示/首选的 1 张代表图准备交付前，若该图未在当前轮次经过两步盲看，应将其路径用 `pack-review --kind image --image ...` 打包交由零上下文子 Agent 做盲看排雷，确认无内部截断、悬空肢体或明显结构错乱后再交付。
3. 在修订任务中，主 Agent 依据报告修正有问题的提示词，**严格按「西瓜优先、禁抠芝麻」层级裁决：P0 核心构图与叙事功能（景别、同屏 vs 分格、人物互动关系、核心动作与情绪张力、解剖不崩） > P1 关键硬锁（角色身份/泪眼阶段/拘束阶段） > P2 次要道具细节（铐环样式、袖口、吊坠色偏、局部纹理）**。**严禁为修 P2 细节而牺牲 P0 构图**（如为补手套/防串位而压窄景别把双人互动变成单人特写、或把单幅同屏双飞/并排强改成 `2panels` 左右 1v1）；复核时必须同步对照**历史最佳轮次的构图与张力**——若新图道具更齐但互动构图、张力或同屏感明显变差，**直接判「构图退化」并回退骨架**，禁止只凭“无阻断/道具齐”机械放行。按[修订与重出流程](../../../src/tags_machine_core/compose_contracts/review_guide.md#提示词修订与重出流程)依改动影响选择完整复核、定向快审或工具放行（依据上轮审片报告做明确局部增删词直接走**工具放行**，不必每次开审词子代理；**分诊、分级判定、改词、审词与修补闭环一律由对应阶段负责人自己执行；主控禁止开子代理、禁止改词，主控只负责设计、派发任务与汇总验收**；多帧修改优先用 `contract batch-set-frames --json-file -`）。按授权重出后，再把新图和上轮问题（或报告路径）交给图片复核子 Agent。同一帧同一缺陷连续 3 轮出图仍未改善时触发熔断（按出图轮次计：首出第 1 轮 → 改词重出第 2 轮 → 改词重出第 3 轮；仅出 2 轮不算熔断；**按当次修订内连续未改善计数，不累计历史轮次，用户后续发起新调整时从第 1 轮出图重新计数**），停止盲目改词并向用户说明模型/画风边界与替代选项。**R2 策略分叉与非阻断豁免**：若 R1 暴露的是模型结构性先验冲突（如 4 人同框多处精细配件、牵手防跨人连铐、强发光特征压暗、局部特写同时要口水丝又强封头部等），先对照契约计划区「非阻断豁免表」确认是否无需重出；确需修正时，R2 必须**换构图/降复杂度/拆镜头**，禁止原地盲目拉高负向权重（如 `3::neck::` 等极易引爆结构硬伤）。**裁决范围边界**：若契约或用户未明确限定男方发色、发型（如是否光头）、衣着（含局部袖口）等配角外观特征，主 Agent 裁决与派单审片时不以男方发色/是否光头/袖口等配角服饰细节作为重出或驳回理由；局部近景/动作特写以**构图、机位、肢体连接自然及核心动作**为主，不对男方配角衣着（如局部袖口）或近景黑丝局部丢失菱格纹理等次要细节过度苛求。**待用户裁决队列原则**：汇总待确认清单时**只列存在未解硬伤、止损边界或需用户二选一的帧**，已经过线的帧不塞入待确认队列；**最终采用与止损选图一律由用户拍板，主控与负责人严禁越权替用户调用 `PUT /api/contracts/<id>/picks` 锁定止损帧或擅自跳过/合并帧**；用户拍板锁定的帧立即用 `contract lock <id> --frames ...` 锁定防误改。用户只要求审片时，交付报告和修订建议。最终采用由用户选择。
4. 本轮有新出图或重出时，主 Agent 在给用户的回复里按帧列出可点击的故事板链接。从任务结果 `result.items` 中取每个成功帧的 `storyboard_url` 作为链接地址，链接文字带帧号（如「查看 f05」）。同帧多张候选共用一个链接；部分成功时列出成功帧的链接，并注明失败帧。**指代候选图时统一使用「第 X 轮 + 种子号」**（如「第 1 轮 种子 788168942」），不要使用内部哈希文件名。

## 图片复核子 Agent 审片

收到看图派单时，遵循同一子 Agent **两步门控盲看流程**（无需再读本 Skill 或 `review_guide.md`）：
1. **阶段一（纯视觉盲看）**：先完整阅读主 Agent 提供的 `pack-review` 盲看材料包（内嵌 `image_blind_guide.md` 与无剧透联系表/原图路径；解锁前严禁查询契约正文或历史报告），逐帧逐张候选完成纯画面结构与构图审计并写入盲看记录。
2. **阶段二（解锁契约对照）**：执行材料包文末的 `contract unlock-review` 命令锁定盲看快照并获取 `context_pack_path`（内嵌 `image_reviewer_guide.md`、已锁定盲看底账与契约上下文）。在**单调不降级**（严禁撤销或洗白阶段一已锁定的视觉硬伤）的前提下，补充核验道具、衣着、表情、禁令与前后帧连续性，不做挑优推荐、不放彩虹屁、不写总结段，按固定 4 节骨架交付报告并给出至少 2~3 处高风险帧或交界点的原图核验轨迹。若非两步模式独立接单，则直接读[图片复核子 Agent 规范](../../../src/tags_machine_core/compose_contracts/image_reviewer_guide.md)。

排查可能原因时，可对照 `prompt_issues`（如 `identity_anchor`、`frame_novelty`）、`audit.warnings`（画幅、正负词冲突、分角色块是否生效）及 `audit.params`（模型、步数、CFG、采样器和尺寸）。图片提供画面证据，元数据帮助解释差异，任务记录用于辨认网络或额度等生成失败。

## 命令（在 PromptAtelier 仓库根目录执行）

| 命令 | 作用 |
|---|---|
| `uv run tm-core contract results <id> [--frames f01-f30] [--artist <画风>] [--current-only] [--all]` | 每帧状态和最新一轮的图（`--all` 列全部）、各轮次、失败原因 |
| `uv run tm-core contract review <id> --sheets [--frames …] [--artist …] [--current-only] [--per-frame 8] [--out <目录>]` | 结构化复核 + 联系表；输出里的 `sheets` 是图片路径，`todo` 是待办 |
| `uv run tm-core contract pack-review <id> --kind image --sheets [--image <路径> \| --images-file <文件>] [--frames …] [--context-frames 1] [--ref-frames …] [--artist …] [--include-stale] [--prev-report <路径>] [--guidance-file <路径\|->]` | 默认生成阶段一纯视觉盲看包（无剧透联系表 + 原图路径 + 门控解锁命令），`--ref-frames` 可附带跨段对照帧代表图，`--prev-report` 与 `--guidance-file` 封存至阶段二解锁后呈现（调试用单包才加 `--no-blind`） |
| `uv run tm-core contract unlock-review <pack_path> --blind-file <盲看记录路径\|->` | 子 Agent 提交阶段一盲看记录：校验候选覆盖与盲看初判标签、永久锁定快照（`*_blind_locked.md`）并生成阶段二契约上下文包 `context_pack_path` |
| `uv run tm-core contract show <id> --frames f10-f14 [--frames-only]` | 看某几帧的提示词，定位问题（`--frames-only` 省去公共头） |
| `uv run tm-core contract set-frame <id> <frame_id> [--positive …] [--negative …] [--block "positive c1=…"] [--json-file <文件\|->] [--unlock]` | 单帧局部改词：只替换指定一帧的提示词代码块，默认拒绝已锁定帧 |
| `uv run tm-core contract batch-set-frames <id> --json-file <文件\|-> [--unlock]` | 多帧单事务原子改词（JSON `{帧id: {代码块名: 文本}}`），避免超长命令行与野脚本覆写 |
| `uv run tm-core contract lock <id> --frames f35,f45` / `unlock <id> --frames f35` | 锁定/解锁用户已拍板帧（写入/移除 `locked: true`），防误改与误重出 |
| `uv run tm-core contract check <id>` | 改完契约后重新校验 |
| `uv run tm-core contract generate <id> --artist <用户指定的ref> --frames f10-f14 --dry-run` | 预检（已自动剥离 vibe base64）；实际出图去掉 --dry-run（后台同线路自动 FIFO 排队）。默认跳过相同参数，想要新候选加 --force |
| `uv run tm-core contract job <任务id> --wait [--timeout 1800]` | 等待已提交的任务；结果含图片路径，超时返回 `still_running: true`，切勿重提或手写轮询脚本 |

命令输出统一是 UTF-8 的 JSON；在 PowerShell 里中文乱码时先设 `$OutputEncoding = [Console]::OutputEncoding = [Text.UTF8Encoding]::new()`。

帧状态（`status`）：`ok` 有图；`missing` 缺图；`stale` 只有旧提示词出的图（提示词改过还没重出）；
`failed` 这一帧最近一次出图失败（`failure.error` 是原因，来自 Web 出图任务记录）；`pending` 排队或生成中。
`pending` 依据的是任务记录；后端中途关掉的话会一直显示 pending，以 Web 任务面板为准。

`review --sheets --section f11-f20` 默认写到 `<出图目录>/.contract_review/<id>/f11-f20/sheets/<批次>/`。省略阶段时，普通 `review --sheets` 仍会覆盖契约目录下的同名联系表。并行派单使用 `pack-review --section`，按返回的 `pack_path` 和 `suggested_report_path` 交接。指定 `--out 文件.md` 时须使用新文件名。
- `overview_NN.jpg`：每帧一张代表图（已采用 > 当前提示词 > 其他，新的在前），按帧顺序排，看整条故事线；
- `frames_NN.jpg`：每帧一行全部候选。左边色条：绿=有图、灰=只有旧图、红=缺图或失败、蓝=排队；金框=已采用；「旧」=用旧提示词出的图。

生图命令连接运行中的后台，默认读取 `runtime/dev_web.json`，可用 `--server` 或 `$PROMPTATELIER_URL` 指定。用户要求测试或重出时，主 Agent 使用用户指定的画风和帧范围。完整参数与后台配置见 `compose-contract-author`。查看特定画风或当前词版的图时，加 `--artist` 或 `--current-only`。
