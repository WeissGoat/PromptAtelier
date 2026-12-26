---
name: style-lab
description: >-
  通过 PromptAtelier Web API 将指定图片或文件夹整理为工作区、自定义画风分组与配方；
  先准备，只有用户指定哪些现有组或配方要测试后，才按选定的测试项、素材分辨率和原图种子出图。
  在要求操作 style-lab、分析图库、批量建配方或测试指定画风配方时使用。
---

# Style Lab：准备与测试

在 PromptAtelier 仓库根目录执行，使用当前 Web 后台。**默认只做准备。** 用户指定测试对象后，Agent 用 `preview-plan` 自动组装与 Web「测试选定配方」相同规则的计划。用户说「只预览」时交付预览；用户说「测试」时继续启动并跟踪该计划。

## 入口与模式

```powershell
$sl = '.agents/skills/style-lab/scripts/client.py'
uv run python $sl api GET /workspaces
```

- 「整理/处理这些图片、建工作区、分析、分组、提取配方」→ **准备**。完成后给出组/配方清单并停止，不将建配方视为允许测试。
- 「测试工作区 w 的组 g1/g2 或配方 r1/r2」→ **测试**，只展开明确指定的对象。用户明确指定全部已准备配方时可以全选；仅有路径而没有选定已建对象，先完成准备并列清单。
- 用户在第二步已指定范围后，直接预览并执行该范围，无需逐张再确认。仅预览请求不开始计划。

后台按 `--server`、`PROMPTATELIER_URL`、`runtime/dev_web.json`、`http://127.0.0.1:53211` 定位；`--server` 在子命令前。连接正确后台，不另起不同配置的服务；远程路径必须能由后台读取。

首次准备读 [references/analysis-rules.md](references/analysis-rules.md) 和 [references/workflow-api.md](references/workflow-api.md)。旧单图 API、字段与编辑方式按需读 [references/api.md](references/api.md)。不要以旧文档的单图生图入口代替新的阶段边界。

## 第一步：工作区、自定义分组、配方

1. 校验指定路径，沿用用户分组方式；默认每文件夹一个工作区、散图合成图片组。先查 `/workspaces`，按路径/记录复用；图片组 POST 每次新建，恢复时不要重复提交。
2. `POST /workspaces` 后，分页读 `/workspaces/{w}/analysis-context?offset=0&limit=20`。结合原图完整元数据、现有自动分组和必要的图片检查分析。不要一次把大图库所有提示词塞入上下文；有 `next_offset` 就继续取。无 LLM 也能继续分析，tag 分类任务不是生图。
3. 按分析规则建立稳定家族及子组，记录名字、成员、代表图、证据强度与理由。自定义组与自动组独立；自动 `g1` 等 id 会漂移，不能作为自定义组身份。保留人工锁定的组与成员，重新分析时提出建议，不解除锁定或覆盖。
4. 从代表图 `POST /recipes` 带 `draft:true` 取完整配方草稿。把画师栈、风格、质量/媒介分入 prefix/suffix；若画风词原本写在原图 `char_captions` 中，划入 `character_style`（画风角色块，导出时写成 `::character: ...::` 追加到 `girl` 角色块），内容留在 subject/对应 captions。保留权重、负面、全部角色与位置、模型、参数、vibe 和 flags（包括 `not_quailty_prompts`）。画风区为空的初始草稿不能算完成提取。
5. 组装完整配方，设 `source_group:{kind:custom,id:cg_...}`、`stage:edit, locked:true`、`preparation:{status:ready}`。局部重绘或图生图仅缺底图、蒙版时仍可测试，沿用单图原参重生的提示，说明无法完全复现。缺其他参考图、元数据不全、划分未完成等改为 `needs_review` 并写明原因。宽高、种子、张数不写进画风 params。
6. 用 `/recipes/preview` 检查实际主提示词与全部 captions。不要按普通逗号拆权重组；按块移动并保留原 id/来源，重写块标 manual。不自行加质量词、男角色 caption 或换模型。
7. 保存请求到 `runtime/stylelab/agent/<任务名>/prepare.json`，包含稳定任务 id、当前 revision 的 custom_groups、完整 recipes 与分析总结，调用 `client.py prepare`。后端只校验、建组/配方，不出图；记录逐项结果。partial 时用相同请求恢复，只补未完成配方，不盲建新 id。
8. 交付每工作区的组/配方名称、id、代表图、分析理由、待处理项。告诉用户这些配方尚未测试，等其指定对象后进入第二步。**此处结束；不调用 regenerate、generate 或 test-plan start。**

源图只读，PNG/stealth 由现有读取器恢复到内存，不回写、复制图库或建 junction。本项目的分析规则已自包含，不修改 agent-hub 中的原 skill。

## 第二步：只测试指定的组或配方

1. 重新读取指定工作区与配方清单，明确名称对应 id；自定义父组展开其关联配方并按 id 去重。只选择本次指定对象，不扩展到其他组。needs_review/stale/source_missing 单列原因，先处理或跳过，不能默默换源图/随机化。
2. 按实际 ID 执行 `uv run python $sl preview-plan <工作区ID> --recipe <配方ID>`，或用 `--group <自定义组ID>`。两种选项可重复、混用。素材来源默认取当前素材架。用 `material-groups character` 或 `material-groups action` 查组 ID 和可用成员数。可加 `--character-group "人物组ID" --character-count 2 --action-group "动作组ID" --action-count 3 --limit 6`。每种来源独立选择，省略数量取全部，0 跳过该类。后台按组内路径自然顺序（素材架按卡片顺序）取成员并优先覆盖不同角色和动作。`--limit` 指每配方的组合数上限（默认 3，0–30）。要求全部人物和动作轮换一轮时用 `--one-round`。每组出多张用 `--per-combination N`（1–8，默认 1），同组从原图种子递增，并在同一条 Web 测试记录中显示。例如 3 人、7 动作、每组 3 张，用 `--one-round --per-combination 3`，预览应有 7 组、21 张素材图，默认另有两项基准。
   - 跳过原参重生用 `--skip-regenerate`，跳过配方原图测试用 `--skip-baseline`。只跑素材时同时带上两个选项。只跑基准项时用 `--limit 0`，可再跳过其中一项。
   - `--material-size` 只影响素材图。默认 `source` 沿用原图，`portrait` 竖图 832×1216，`landscape` 横图 1216×832，`square` 方图 1024×1024，`random` 逐张从三种标准尺寸中抽取。随机尺寸在预览时确定，按摘要的 `sizes` 顺序和种子对应。
3. 素材变体先从原配方确定摆放位置，再清空主体与所有角色框的正负内容词，只填当前组合。框坐标、画风前后缀、画风角色块、全局负面和生成参数保留。只选角色或只选动作时同样清空。用户明确指定其他素材或特殊摆放时，按其选择构造自定义快照，字段见 [测试 API](references/workflow-api.md#测试)。
4. 读取返回的计划 id、状态、预计张数、各项组合名称、模型、原图种子和生成尺寸。测试时直接传参数，三个计划命令默认只输出摘要。只预览时在此交付。在开始前报告每个配方和整个计划的预计 Anlas 点数，取摘要 `anlas_estimate` 的配方行和总计，并带上适用的估算说明。账号档位未知时报告返回的范围；切换出图账号后重新预览。用户要求测试时，简报范围、张数和点数后直接用 `start-plan` 启动刚预览的计划。仅执行勾选的项目，顺序为原参重生 → 配方原图内容 → 素材变体。遇到旧的 `awaiting_content` 计划，按指定范围重新运行 `preview-plan`。
5. 用 `wait-plan` 跟踪同一计划。原参成功出图后继续测试，drift/param_diff 作为对照结果报告。原参实际出图失败时依赖项跳过。配方图 `verdict=reference` 不能当作原参 match。
6. 按测试计划与每组结果记录核对实际张数、种子与文件。用户要求只传参数时仅核对摘要，画面审阅按用户要求进行。给出计划 id、组/配方 id、run、绝对图片路径和少量代表图。远程结果用工作区 file 接口取到本地后查看。

**测试快照不 PUT 回保存配方，无需临时改名、反复保存或恢复基准。** 测试计划会检测同版本下的主体修改，409 时读取变化并重建计划，不能强盖其他人编辑。

## 恢复与限制

```powershell
uv run python $sl prepare <workspace_id> --body-file runtime/stylelab/agent/task/prepare.json
uv run python $sl start-plan <workspace_id> <plan_id>
uv run python $sl wait-plan <workspace_id> <plan_id> --timeout 45
```

- wait_timed_out 只是等待结束，后台继续运行；继续查原计划，不重新提交。网络写请求超时先查 preparation/plan/run，已有 id 继续恢复。
- 重复开始同一成功/运行中计划不会重提；恢复只补未完成结果，有效同参结果复用。不要 force 整批重出或自动遍历模型/种子/消融。
- 新图片重扫后进未分组；组改名/重排不重建配方。修改分组不隐式重写已有配方，需要重新提取时明确更新或新建。
- 不自动导出 artist、覆盖旧 preset，或修改 agent-hub 原 skill。只有明确要求这些扩展时另行处理。
