---
name: compose-contract-review
description: >-
  用于 PromptAtelier 契约出图后的复核、挑图与重出建议。主 Agent 准备审片材料并裁决，图片复核子 Agent 看联系表、原图和候选，核实实际画面与前后帧穿帮。
---

# 复核 Agent 拼接契约的出图结果

## 主 Agent 准备材料与裁决

**分阶段协作**。阶段负责人在自己负责的范围内承担下述派单与裁决职责。每幕全程固定使用主 Agent 分配的同一个 `--section` 名称（如 `f11-f20`），禁止按子批临时改名制造碎片目录。`pack-review --images-file <整批job.json> --frames ...` 本身已支持从整批任务 JSON 中按 `--frames` 切片筛选目标帧，**严禁手写脚本拆分子集 JSON，也禁止边出图边按 1 帧 1 包零碎派单**——应等单批（通常 6–8 帧）出齐后再按 **3 帧/包（≤9 张图）** 一次性 **4–6 路并发**派发盲审子代理。相邻阶段作为只读衔接参考。一个包交给一位审图子代理完成两步复核，子代理只提交盲看记录和报告。各包的报告按工具返回的 `suggested_report_path` 保存，阶段负责人汇报路径，主 Agent 统一汇总。若派单后修改了目标词版，须按新版重新打包。

1. 优先使用 `uv run tm-core contract pack-review <id> --kind image --sheets [--image <路径> | --images-file <文件>] [--frames …] [--ref-frames …] [--artist …] [--include-stale] [--prev-report <路径>] [--guidance-file <路径|->]` 生成审图材料包。遇到跨段呼应或镜像构图帧（如尾帧镜像开篇 `f01`）时，加上 `--ref-frames f01` 把参照帧代表图一并带入。`--kind image` **默认启用两步门控盲看模式**：`pack_path` 仅含阶段一盲看规范（`image_blind_guide.md`）、无剧透联系表与原图路径，彻底剥离提示词、备注、计划、帧标题、上轮报告与主 Agent 核查引导；子 Agent 写完盲看记录并调用 `uv run tm-core contract unlock-review <pack_path> --blind-file <盲看记录>` 锁定快照后，工具才会依据派单快照生成并返回含契约提示词、备注、计划、主 Agent 阶段二引导与 `image_reviewer_guide.md` 的阶段二上下文包 `context_pack_path`。主 Agent 可直接把新生成批次的 `--image` / `--images-file`（支持 `contract job --wait` 输出 JSON）传入，自动归帧并为衔接帧带 1 张代表图；未传时默认只打包当前词版（`--include-stale` 才包含旧词版），且分段 `--sheets` 写入独立 `packs/image_rN/<包名>_sheets/` 目录互不覆盖。必要时也可用 `contract show`、`contract results` 查看细节。
2. 按[主 Agent 派单方式](../../../src/tags_machine_core/compose_contracts/review_guide.md#主-agent-派单方式)把阶段一盲看材料包路径交给能看图的子 Agent（`pack-review` 默认自动附带前后各 1 帧衔接），**派单消息里严禁剧透提示词、帧标题、预期构图或改动摘要**（上轮报告与主 Agent 阶段二核查引导统一通过 `--prev-report` 与 `--guidance-file` 封装进门控，待阶段二解锁后呈现）。**控制单次看图负载**：单个图片复核子 Agent 单次最多审 **2–3 帧（≤9 张候选原图）**；总帧数或候选数超出时，必须按段分别 `pack-review --frames` 并**并行多开**多个独立看图子 Agent 分工，避免注意力稀释漏查。主 Agent 默认只读**已锁定盲看快照（`*_blind_locked.md`）+ 阶段二最终审片报告**，按[验收与退回标准](../../../src/tags_machine_core/compose_contracts/review_guide.md#主-agent-验收与退回标准)核对覆盖、核验轨迹、逐张候选覆盖、零评价原则及**单调不降级（严禁阶段二洗白阶段一已锁定的视觉硬伤）**，并将报告与裁决记录落盘到工具返回的 `report_dir`（如 `image_r1.md`、`prompt_r1.md`）。出现选秀式汇报、彩虹屁/审美评价、越权放行、跳过两步盲看、**阶段二擅自撤销/降级阶段一盲看硬伤**、用“自然出画”替画面内部腰斩/躯干消失开脱或缺少核验轨迹时，直接退回重写；缺少看图子 Agent 就标明待视觉复核。**发给用户挑图前兜底**：主 Agent 处于包含提示词、备注与历史报告的污染上下文中，切忌用主 Agent 自己顺着局部 checklist 看图替代盲看复核；跨轮汇总每帧拟展示/首选的 1 张代表图准备交付前，若该图未在当前轮次经过两步盲看，应将其路径用 `pack-review --kind image --image ...` 打包交由零上下文子 Agent 做盲看排雷，确认无内部截断、悬空肢体或明显结构错乱后再交付。
3. 在修订任务中，主 Agent 依据报告修正有问题的提示词，按[修订与重出流程](../../../src/tags_machine_core/compose_contracts/review_guide.md#提示词修订与重出流程)依改动影响选择完整复核、定向快审或工具放行（依据审片报告做明确局部增删词直接走**工具放行**，不必每次开审词子代理；多帧修改优先用 `contract batch-set-frames --json-file -`）。按授权重出后，再把新图和上轮问题（或报告路径）交给图片复核子 Agent。同帧同一缺陷连续 2 轮改词重出仍未改善时触发止损（**不含初版首出**，即初版 + 第 1 次改词重出 + 第 2 次改词重出，共 3 批出图；仅跑 2 批时不算已达止损；**按当次修订内连续未改善计数，不累计历史批次，用户后续发起新调整时重新计数**），停止盲目改词并向用户说明模型/画风边界与替代选项。**R2 策略分叉与非阻断豁免**：若 R1 暴露的是模型结构性先验冲突（如 4 人同框多处精细配件、牵手防跨人连铐、强发光特征压暗、局部特写同时要口水丝又强封头部等），先对照契约计划区「非阻断豁免表」确认是否无需重出；确需修正时，R2 必须**换构图/降复杂度/拆镜头**，禁止原地盲目拉高负向权重（如 `3::neck::` 等极易引爆结构硬伤）。**裁决范围边界**：若契约或用户未明确限定男方发色、发型（如是否光头）、衣着（含局部袖口）等配角外观特征，主 Agent 裁决与派单审片时不以男方发色/是否光头/袖口等配角服饰细节作为重出或驳回理由；局部近景/动作特写以**构图、机位、肢体连接自然及核心动作**为主，不对男方配角衣着（如局部袖口）或近景黑丝局部丢失菱格纹理等次要细节过度苛求。**待用户裁决队列原则**：汇总待确认清单时**只列存在未解硬伤、止损边界或需用户二选一的帧**，已经过线的帧不塞入待确认队列；用户拍板锁定的帧立即用 `contract lock <id> --frames ...` 锁定防误改。用户只要求审片时，交付报告和修订建议。最终采用由用户选择。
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
