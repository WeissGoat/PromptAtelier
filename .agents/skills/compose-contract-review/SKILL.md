---
name: compose-contract-review
description: >-
  用于 PromptAtelier 契约出图后的复核、挑图与重出建议。主 Agent 准备审片材料并裁决，图片复核子 Agent 看联系表、原图和候选，核实实际画面与前后帧穿帮。
---

# 复核 Agent 拼接契约的出图结果

## 主 Agent 准备材料与裁决

1. 优先使用 `uv run tm-core contract pack-review <id> --kind image --sheets [--image <路径> | --images-file <文件>] [--frames …] [--artist …] [--include-stale] [--prev-report <路径>]` 一步生成自包含审图材料包（已自动内嵌 `image_reviewer_guide.md` 全文、联系表路径、原图路径、要求、计划、词块与审计摘要）。主 Agent 可直接把新生成批次的 `--image` / `--images-file`（支持 `contract job --wait` 输出 JSON）传入，自动归帧并为衔接帧带 1 张代表图；未传时默认只打包当前词版（`--include-stale` 才包含旧词版），且分段 `--sheets` 写入独立 `packs/<包名>_sheets/` 目录互不覆盖。必要时也可用 `contract show`、`contract results` 查看细节。
2. 按[主 Agent 派单方式](../../../src/tags_machine_core/compose_contracts/review_guide.md#主-agent-派单方式)将材料包路径与联系表/原图交给能看图的子 Agent（`pack-review` 默认自动附带前后各 1 帧衔接）。**控制单次看图负载**：单个图片复核子 Agent 单次最多审 **2–3 帧（≤9 张候选原图）**；总帧数或候选数超出时，必须按段分别 `pack-review --frames` 并**并行多开**多个独立看图子 Agent 分工，避免注意力稀释漏查。主 Agent 默认只读审片报告，按[验收与退回标准](../../../src/tags_machine_core/compose_contracts/review_guide.md#主-agent-验收与退回标准)核对覆盖、核验轨迹、逐张候选覆盖与零评价原则，并将报告与裁决记录落盘到 `<出图目录>/.contract_review/<id>/reports/`（如 `image_r1.md`、`prompt_r1.md`）。出现选秀式汇报、彩虹屁/审美评价、越权放行或缺少核验轨迹时，直接退回重写；缺少看图子 Agent 就标明待视觉复核。**发给用户挑图前兜底**：主 Agent 在汇总本阶段候选向用户展示前，用 `vision_analyze` 快速抽看每帧拟展示/首选的 **1 张代表图**（每帧仅看 1 张），确认无明显结构/构图错乱再交付。
3. 在修订任务中，主 Agent 依据报告修正有问题的提示词，按[修订与重出流程](../../../src/tags_machine_core/compose_contracts/review_guide.md#提示词修订与重出流程)依改动影响选择完整复核、定向快审或工具放行。按授权重出后，再把新图和上轮问题（或报告路径）交给图片复核子 Agent。同帧同一缺陷连续 2 轮改词重出仍未改善时触发止损，停止盲目改词并向用户说明模型/画风边界与替代选项。**裁决范围边界**：若契约或用户未明确限定男方发色、发型（如是否光头）、衣着等配角外观特征，主 Agent 裁决与派单审片时不以男方发色/是否光头作为重出或驳回理由，聚焦女主体、动作、构图与明确禁令。用户只要求审片时，交付报告和修订建议。最终采用由用户选择。
4. 本轮有新出图或重出时，主 Agent 在给用户的回复里按帧列出可点击的故事板链接。从任务结果 `result.items` 中取每个成功帧的 `storyboard_url` 作为链接地址，链接文字带帧号（如「查看 f05」）。同帧多张候选共用一个链接；部分成功时列出成功帧的链接，并注明失败帧。

## 图片复核子 Agent 审片

收到看图派单时，直接完整阅读主 Agent 提供的 `pack-review` 材料包即可（已内嵌全部审图规范与材料，无需再读本 Skill 或 `review_guide.md`；若独立接单则读[图片复核子 Agent 规范](../../../src/tags_machine_core/compose_contracts/image_reviewer_guide.md)）。唯一目标是**逐帧、逐张候选挑出所有可见穿帮和瑕疵**，不做挑优推荐、不放彩虹屁、不写总结段，按固定 4 节骨架交付报告并给出至少 2~3 处高风险帧或交界点的原图核验轨迹。

排查可能原因时，可对照 `prompt_issues`（如 `identity_anchor`、`frame_novelty`）、`audit.warnings`（画幅、正负词冲突、分角色块是否生效）及 `audit.params`（模型、步数、CFG、采样器和尺寸）。图片提供画面证据，元数据帮助解释差异，任务记录用于辨认网络或额度等生成失败。

## 命令（在 PromptAtelier 仓库根目录执行）

| 命令 | 作用 |
|---|---|
| `uv run tm-core contract results <id> [--frames f01-f30] [--artist <画风>] [--current-only] [--all]` | 每帧状态和最新一轮的图（`--all` 列全部）、各轮次、失败原因 |
| `uv run tm-core contract review <id> --sheets [--frames …] [--artist …] [--current-only] [--per-frame 8] [--out <目录>]` | 结构化复核 + 联系表；输出里的 `sheets` 是图片路径，`todo` 是待办 |
| `uv run tm-core contract pack-review <id> --kind image --sheets [--image <路径> \| --images-file <文件>] [--frames …] [--context-frames 1] [--artist …] [--include-stale] [--prev-report <路径>]` | 一步打包联系表、候选原图路径、要求、计划、词块与审计摘要为 Markdown 材料包；支持显式传入图片路径自动归帧，未传时默认只包当前词版，返回 `pack_path`、`suggested_report_path` 与独立 `sheets` 路径 |
| `uv run tm-core contract show <id> --frames f10-f14 [--frames-only]` | 看某几帧的提示词，定位问题（`--frames-only` 省去公共头） |
| `uv run tm-core contract set-frame <id> <frame_id> [--positive …] [--negative …] [--block "positive c1=…"] [--json-file <文件\|->]` | 局部改词：只替换指定一帧的提示词代码块，返回最新词块、token 与本帧校验问题 |
| `uv run tm-core contract check <id>` | 改完契约后重新校验 |
| `uv run tm-core contract generate <id> --artist <用户指定的ref> --frames f10-f14 --dry-run` | 预检；实际出图去掉 --dry-run，可加 --wait。默认跳过相同参数，想要新候选加 --force |
| `uv run tm-core contract job <任务id> --wait` | 等待已提交的任务；结果含图片路径，超时不要重提 |

命令输出统一是 UTF-8 的 JSON；在 PowerShell 里中文乱码时先设 `$OutputEncoding = [Console]::OutputEncoding = [Text.UTF8Encoding]::new()`。

帧状态（`status`）：`ok` 有图；`missing` 缺图；`stale` 只有旧提示词出的图（提示词改过还没重出）；
`failed` 这一帧最近一次出图失败（`failure.error` 是原因，来自 Web 出图任务记录）；`pending` 排队或生成中。
`pending` 依据的是任务记录；后端中途关掉的话会一直显示 pending，以 Web 任务面板为准。

联系表默认写到 `<出图目录>/.contract_review/<id>/`，每次覆盖：
- `overview_NN.jpg`：每帧一张代表图（已采用 > 当前提示词 > 其他，新的在前），按帧顺序排，看整条故事线；
- `frames_NN.jpg`：每帧一行全部候选。左边色条：绿=有图、灰=只有旧图、红=缺图或失败、蓝=排队；金框=已采用；「旧」=用旧提示词出的图。

生图命令连接运行中的后台，默认读取 `runtime/dev_web.json`，可用 `--server` 或 `$PROMPTATELIER_URL` 指定。用户要求测试或重出时，主 Agent 使用用户指定的画风和帧范围。完整参数与后台配置见 `compose-contract-author`。查看特定画风或当前词版的图时，加 `--artist` 或 `--current-only`。
