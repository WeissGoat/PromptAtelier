# Tags Machine Core

`tags_machine_core` 是 Tags Machine 的新一代旁路核心。

旧 `tags_machine` 仓库继续保持稳定，只作为数据源和兼容性参考。这个项目负责新的架构：

- 节点读取
- 提示词生成
- 提示词和结果缓存
- 生图后端适配
- 后续前端 UI 面向的服务 API

当前闭环：

```text
完整主体提示词 + style_ref
-> PromptBundle
-> RenderRequest
-> NovelAI execution
-> GenerationResult
```

默认不 import 旧项目里的运行时代码。

当前确定接入和验收主线只按 NovelAI 推进。ComfyUI / SD WebUI / Forge 相关代码只作为预研和未来扩展保留，等后续规范明确后再进入正式接入范围。

真实生图统一通过 `execution.py`：CLI、JSON API 和未来 worker 先拿到 `RenderRequest`，再进入 execution 层。`execute_render_request()` 负责 `run-prompt`、`generate`、`api-generate` 和 `execute-render-request` 的后端分发；当前默认只允许 NovelAI，并委托 `execute_novelai_generation()` 创建 `NovelAIClient`、保存图片、收集 PNG 内嵌参数、记录最终 request body，最后返回 `GenerationResult`。ComfyUI / SD 的真实执行仍需要显式实验开关。

## 生图前的正负提示词去冲突

NovelAI、ComfyUI、SD 渲染器在构建 `RenderRequest` 时自动删除负面中与正面重复的完整标签。比较时忽略大小写、空格与下划线或连字符的差异，并剥离括号和数值权重。例如正面含 `{{blue hair}}` 时，负面 `1.2::blue_hair, blur::, hair` 变为 `1.2::blur::, hair`。正面、节点文件和缓存里的 `PromptBundle` 保持原样。

NovelAI 在合并画风和分配角色后执行过滤。全局负面对照所有正面标签，每个角色的负面只对照全局和该角色的正面。随机选择块 `||a|b||` 保持原样。直接执行已组装的请求（包括 Compare Studio、Style Lab 原图复现）和 `prompt_mode=legacy-final` 回放跳过此步骤。

## CLI

- `compose`：生成 `PromptBundle`
- `compose-nodes`：从结构化角色/动作/背景节点生成 `PromptBundle`
- `agent-task-nodes`：生成给外部 agent 读取的组合任务 JSON
- `compose-agent-nodes`：把外部 agent 结果落成 `PromptBundle`，支持缓存复用
- `render-plan`：生成 `RenderRequest`，不联网；当前验收主线为 NovelAI
- `render-plan-nodes`：从结构化节点生成 `RenderRequest`，不联网；当前验收主线为 NovelAI
- `run-prompt`：输入完整角色+动作 prompt，只叠加 NovelAI 画风；可 dry-run，也可直接生图
- `plan-batch` / `run-batch` / `resume-batch` / `inspect-batch`：按 Batch YAML 批量规划、真实跑图、断点续跑和查看结果；字段说明、使用方式和输出结构见 [批量跑图 README](docs/batch_generation_readme.md)
- `api-plan-batch` / `api-run-batch` / `api-resume-batch` / `api-inspect-batch`：给前端或 worker 使用的批量 JSON API 入口
- `api-compose` / `api-agent-task` / `api-compose-agent` / `api-resolve-agent` / `api-render-plan` / `api-compose-render-plan` / `api-resolve-compose-render-plan` / `api-backend-support` / `api-generate`：从 JSON 请求文件完成前端/worker 边界往返
- `generate`：调用 NovelAI 并保存图片
- `execute-render-request`：读取已有 `RenderRequest` 并执行；默认只执行 NovelAI，ComfyUI / SD 需要显式实验开关
- `backend-support`：输出后端支持矩阵；NovelAI 是默认执行后端，ComfyUI / SD 标记为预研执行后端
- `inspect-node`：读取节点文件或目录
- `validate-node-tree`：只读校验结构化节点目录，检查 v1 文件名、关键字段和禁止字段
- `inspect-style`：读取旧画风节点
- `tools.legacy_migration`：离线迁移 artist、character、action、background 的旧 `tags.txt`；运行时 core 不再提供任何迁移或写回命令
- `tools/check_duplicate_tag_files.py`：只读递归扫描 `tags.txt`，按归一化标签集合警告内容重复的文件
- `inspect-image-params`：读取 PNG 内嵌生图参数，可输出归一化结果
- `compare-render-params`：对比旧项目 PNG/request 和 core `RenderRequest` / `GenerationResult`
- `compare-image-result`：生成旧图与 core `GenerationResult` 的单 case 对比报告，覆盖图片 hash、尺寸、PNG 参数和人工视觉检查字段
- `create-acceptance-record`：生成旧项目对照验收记录
- `archive-acceptance-case`：把旧项目基准结果和 core 产物复制成可回放对比集
- `archive-novelai-acceptance-nodes`：从结构化节点生成 NovelAI core 产物并归档旧项目对比集
- `archive-novelai-acceptance-prompt`：从完整 prompt 生成 NovelAI core 产物并归档旧项目对比集
- `verify-acceptance-record`：重算验收记录并检查未批准差异
- `verify-acceptance-suite`：批量重算验收记录，并检查必需样例是否齐全
- `verify-core`：运行当前无联网核心门禁，覆盖 compileall、unittest、示例节点校验、fixture 验收和 `git diff --check`
- `config`：查看配置解析结果

默认输出会截断图片/base64 字段，避免调试输出过大。需要完整 JSON 时使用 `--full`。

扫描重复的 `tags.txt`：

```powershell
uv run python tools/check_duplicate_tag_files.py `
  F:\my_project\new\tags_machine\design\动作改2\new
```

该脚本只读扫描，不会修改节点。标签比较会忽略标签顺序、大小写、空格与下划线差异；括号权重和 `type`、`extension`、`gen_json` 等控制行会参与比较。发现重复时输出 `WARNING`，但仍返回退出码 `0`；读取错误返回 `1`，输入路径错误返回 `2`。

每个重复组会详细输出规范化标签、控制行、节点文件夹相对路径和对应的 `tags.txt` 路径。汇总中的 `duplicate_groups` 是重复内容组数量，`duplicate_files` 是所有重复组涉及的 `tags.txt` 文件总数。

NovelAI 默认使用：

- 环境变量：`NAI_ACCESS_TOKEN`
- 接口：`https://image.novelai.net/ai/generate-image`

#### NovelAI 中转线路

在 Web 侧栏打开 NovelAI 面板，选择「添加」或「批量导入」。保留「自动识别线路」时，`skr_` 匹配星绘补给站，`nai-` 匹配鼠鼠小店。手动指定的接口地址优先。密钥保存在输出目录下的 `.web/novelai_tokens.json`，请保护好该文件。线路配置只放公开信息。

新增兼容 NovelAI 标准接口的站点时，在 [configs/novelai_relays.yaml](configs/novelai_relays.yaml) 的 `relays` 下增加条目并重启后端。示例中的前缀和地址应换成站点实际值。

```yaml
  example:
    name: 示例中转
    base_url: https://relay.example.org
    token_prefix: demo_
```

- 前缀必须唯一，不能与其他线路前缀互相包含开头部分。接口根地址须唯一，程序会拼接 `/user/subscription` 和 `/ai/generate-image`。网页地址和教程地址分别放在可选的 `draw_url` 和 `help_url`。
- 默认使用标准订阅字段。特殊额度字段由 [novelai_relays](src/tags_machine_core/services/novelai_relays) 下的 `apply_usage(info, data)` 解析。新增解析器时在 `registry.py` 的 `USAGE_ADAPTERS` 注册函数，并在站点配置填入对应的 `usage_adapter`。解析器按实际请求地址匹配，只将需要展示的字段写入 `NovelAIUsageInfo`。
- 线路预设用于 Web 密钥管理。独立运行 CLI 生图时请显式配置 `novelai.base_url` 和对应的密钥。中转商返回的 RPM 和并发信息不参与调度。

预研后端默认本地地址（当前不作为 v1 验收范围）：

- ComfyUI：`http://127.0.0.1:8188`
- Stable Diffusion WebUI / Forge：`http://127.0.0.1:7860`

预研后端真实执行需要在 `execute-render-request` 中显式传 `--allow-experimental-backend`；默认执行路径只承诺 NovelAI。前端、worker 或批量脚本需要判断后端能力时，读取 `backend-support` 的 JSON 输出，不要硬编码散落的后端范围。

结构化节点示例：

```powershell
uv run python -m tags_machine_core compose-nodes `
  --character examples\nodes\characters\homura `
  --action examples\nodes\actions\foot_closeup
```

这个示例会读取角色和动作节点的 `meta.yaml`，并根据 action v1 的 `character_scope: foot_detail` 生成 `PromptBundle.meta.composition`。

Agent composer 示例：

```powershell
uv run python -m tags_machine_core agent-task-nodes `
  --character examples\nodes\characters\homura `
  --action examples\nodes\actions\foot_closeup `
  --agent-instruction "组合角色和动作，局部特写不要带入无关角色细节"

uv run python -m tags_machine_core compose-agent-nodes `
  --character examples\nodes\characters\homura `
  --action examples\nodes\actions\foot_closeup `
  --agent-result agent_result.json `
  --cache-dir cache\prompt
```

`agent-task-nodes` 不调用模型，只输出稳定任务 JSON。`character_scope` 默认来自 action 节点；`--character-scope` 只用于临时覆盖。`--agent-instruction` 是可选补充说明，会进入 task 供外部 agent 读取，但不进入 cache key，也不承载通用裁剪规则。外部 agent 返回 `positive`、`negative`、`character_scope` 和 section 裁剪结果后，`compose-agent-nodes` 会生成 `PromptBundle` 并写入缓存；同一输入后续可不传 `--agent-result`，直接从缓存复用。

等价的 JSON API 文件入口适合前端和 worker 使用。完整请求/响应契约见 [JSON API 契约](docs/json_api_contract_v1.md)，README 只保留常用命令：

```powershell
uv run python -m tags_machine_core api-agent-task examples\requests\agent_resolution_requires_agent.json `
  --output agent_task.json

uv run python -m tags_machine_core api-compose-agent examples\requests\agent_compose_with_result.json `
  --output prompt_bundle.json

uv run python -m tags_machine_core api-resolve-agent examples\requests\agent_resolution_requires_agent.json `
  --output agent_resolution.json
```

`api-agent-task`、`api-compose-agent` 和 `api-resolve-agent` 也不调用模型。`api-resolve-agent` 会返回 `ready` 或 `requires_agent` 状态，调用方再决定复用缓存、落库 agent result，或把任务交给外部 agent。

仓库里的 `examples/requests/agent_resolution_requires_agent.json`、`examples/requests/agent_compose_with_result.json`、`examples/requests/compose_render_plan_novelai.json`、`examples/requests/full_prompt_render_plan_novelai.json`、`examples/requests/agent_compose_render_plan_novelai.json`、`examples/requests/agent_compose_render_plan_requires_agent.json`、`examples/requests/generate_novelai_mock.json` 和 `examples/requests/backend_support.json` 是可直接运行的请求样例，并由测试保证能从仓库根目录解析节点相对路径。

NovelAI render plan 示例：

```powershell
uv run python -m tags_machine_core render-plan-nodes `
  --backend novelai `
  --character examples\nodes\characters\homura `
  --action examples\nodes\actions\foot_closeup `
  --style-node examples\nodes\styles\anime_comfy `
  --seed 123

uv run python -m tags_machine_core render-plan `
  --backend novelai `
  --prompt "akemi homura, foot focus" `
  --params-json "{\"sampler\":\"k_euler_ancestral\"}"
```

`render-plan` / `render-plan-nodes` 只生成 `RenderRequest`，用于 UI、队列、diff 和验收。已有 NovelAI `RenderRequest` 可以交给执行入口：

```powershell
uv run python -m tags_machine_core execute-render-request core_render_request.json `
  --config configs\local.example.yaml `
  --output-dir outputs
```

完整 prompt 入口示例：

```powershell
uv run python -m tags_machine_core run-prompt `
  --dry-run `
  --prompt "akemi homura, bare soles, foot focus" `
  --style-node examples\nodes\styles\anime_comfy `
  --seed 123 `
  --nt 3

uv run python -m tags_machine_core run-prompt `
  --prompt-file agent_prompt.txt `
  --style-ref 20260412_2 `
  --config configs\local.example.yaml `
  --output-dir outputs `
  --seed 123 `
  --nt 3
```

`run-prompt` 用于“agent 或人工已经给出完整角色+动作混合 prompt”的场景。它不会再按 `character_scope` 裁剪角色节点，只把输入落成 `PromptBundle`，再由 NovelAI adapter 叠加画风、quality、negative、V4 payload、reference/vibe 参数。`--nt` 表示生成张数，执行层会拆成多次 `n_samples=1` 的 NovelAI 请求，默认值保持旧接口习惯为 3。

JSON API 边界入口：

```powershell
uv run python -m tags_machine_core api-compose-render-plan examples\requests\compose_render_plan_novelai.json `
  --output api_response.json

uv run python -m tags_machine_core api-resolve-compose-render-plan examples\requests\agent_compose_render_plan_requires_agent.json `
  --output api_resolution.json

uv run python -m tags_machine_core api-backend-support examples\requests\backend_support.json `
  --output backend_support.json
```

`api-compose-render-plan` 会输出同一份 `PromptBundle` 和 `RenderRequest`，用于前端预览、worker 队列和验收对比集，不会联网生图。`api-resolve-compose-render-plan` 是状态入口，可返回 `ready` 或 `requires_agent`。`api-backend-support` 返回同一份后端支持矩阵，供前端和 worker 决定默认执行和实验后端入口。已有 `RenderRequest` 可以通过本地 JSON API 执行：

```powershell
uv run python -m tags_machine_core api-generate api_generate.json `
  --config configs\local.example.yaml `
  --output api_generate_response.json
```

`api-generate` 对应未来 `POST /generate` 的本地文件入口，输入 `RenderRequest` JSON，输出 `GenerationResult` JSON；v1 正式执行范围只包含 NovelAI。无需联网的 mock 请求样例见 `examples/requests/generate_novelai_mock.json`，响应形状 golden 见 `examples/responses/json_api_response_shapes.json`。

`generate` 是 NovelAI 的兼容快捷入口，会直接从 prompt 生成 `RenderRequest` 并保存图片；新流程优先使用 `run-prompt --dry-run` 预览完整 `PromptBundle + RenderRequest`，确认后再去掉 `--dry-run` 生图。`execute-render-request` 默认只执行 NovelAI；ComfyUI / SD WebUI / Forge 真实执行需要 `--allow-experimental-backend`，属于预研代码，不作为本阶段接入承诺。

旧 `tags.txt` 节点迁移示例。以下命令只在源码仓库中运行，属于 `tools` 离线维护工具，不是 `tags_machine_core` 运行时 CLI：

```powershell
uv run python -m tools.legacy_migration audit-legacy-tags `
  F:\my_project\new\tags_machine\design\动作改2 `
  --kind action `
  --output migration_audit_actions.yaml

uv run python -m tools.legacy_migration plan-legacy-tags-migration `
  F:\my_project\new\tags_machine\design\动作改2 `
  --kind action `
  --output-root migrated `
  --output migration_plan_actions.yaml

uv run python -m tools.legacy_migration apply-legacy-tags-migration `
  F:\my_project\new\tags_machine\design\动作改2 `
  --kind action `
  --output-root migrated `
  --output migration_apply_actions.yaml

uv run python -m tags_machine_core validate-node-tree `
  migrated\nodes `
  --output migrated_node_validation.yaml

uv run python -m tools.legacy_migration migrate-artist-tags `
  F:\my_project\new\tags_machine\design\画风\sample_style `
  --output migrated\nodes\styles\sample_style\node.yaml

uv run python -m tools.legacy_migration migrate-character-tags `
  F:\my_project\new\tags_machine\design\角色\danbooru_angel_beats_207\danbooru_715_tachibana_kanade_立華かなで `
  --variant school_uniform `
  --output migrated\nodes\characters\tachibana_kanade\meta.yaml

uv run python -m tools.legacy_migration migrate-action-tags `
  F:\my_project\new\tags_machine\design\动作改2\next\17_20240706_1720261297 `
  --character-scope foot_detail `
  --output migrated\nodes\actions\foot_closeup\meta.yaml

uv run python -m tools.legacy_migration migrate-background-tags `
  F:\my_project\new\tags_machine\design\背景\simple_room `
  --output migrated\nodes\backgrounds\simple_room\meta.yaml
```

每天同步动作 `new` 目录时，使用统一的 `sync-action-meta` 命令。默认是 preview，只生成报告，不写动作目录：

```powershell
uv run python -m tools.legacy_migration sync-action-meta `
  F:\my_project\new\tags_machine\design\动作改2\new `
  --report outputs\action-meta-sync\preview.json
```

确认后启用写入：

```powershell
$date = Get-Date -Format "yyyyMMdd"

uv run --frozen python -m tools.legacy_migration sync-action-meta `
  F:\my_project\new\tags_machine\design\动作改2\new `
  --write `
  --backup `
  --report "outputs\action-meta-sync\$date.json"
```

同步行为：

- 缺少 `meta.yaml` 且存在 `tags.txt`：生成基础 action 元数据，即使没有 Clothing 信号也会生成；不复制正负面提示词及其原文快照。
- 已有 `meta.yaml`：保留人工和 Agent 字段，只更新工具负责的 `clothing` 与旧 `type` 指令归档。
- 缺少 `meta.yaml` 和 `tags.txt`：记录为 error，不生成残缺节点。
- 写入使用同目录临时文件原子替换；如果源文件在处理期间发生变化，本节点报错并放弃覆盖。
- `--write` 默认使用根目录 `.action-meta-sync.lock` 防止定时任务重叠；只有明确处理遗留锁时才使用 `--no-lock`。
- 同一目录可以每天重复执行；没有变化的节点记录为 `unchanged`。

动作节点只要存在 `tags.txt`，正负面提示词就实时读取该文件，忽略 YAML 中的旧提示词；删除文本中的负面词也会立即清空动作负面词。负面支持 `uc`、`origin_uc`、`after_uc`、`negative_prompt`、`after_negative_prompt`，其他旧扩展指令不执行。没有 `tags.txt` 才回退到 YAML。`tags.compiled.txt` 不再隐式覆盖 `tags.txt`。Web 动作编辑、批量生图、契约素材与知识库重建采用同一来源规则；既有契约成品提示词和已生成的知识库仍需显式更新。

[动作知识库使用说明](docs/knowledge_base_readme.md)介绍双源索引与契约检索。用 `uv run tm-core kb import` 收录 `new/`、`legacy/` 中有 `classify.yaml` 的原始动作。用 `kb categories` 和 `kb collections` 找视图，`kb search --collection <组> --category <分类目录>` 查交集。默认按 `--fold-threshold 0.80` 折叠相似动作，变体仅附原始 ref、相似度和正向词差异。`--full` 展开当页。两种模式均返回完整正向词与分类，省略负向词。逐位置核对用 `kb related <ref> --neighbors 2 --full`。

`kb search` 的所有关键词必须同时命中，零命中时可以减少次要词再查。`kb show <ref1> <ref2>` 批量返回原始动作，按原始 ref 去重并保留首次出现顺序。普通单条和批量详情都省略负向词。

普通搜索先折叠，再优先展示每组前 2 个代表项。动作列表默认每页 `--max-chars 8000`，按 `next_offset` 翻页。多轮选材可在不同查询中复用 `--session <任务名>`，已返回的动作和变体会自动跳过。可重复传 `--exclude-ref <ref>`。详见[分页与会话](docs/knowledge_base_readme.md#同一条件翻页)。

`audit-legacy-tags` 用于迁移前预检，可以扫描单个 `tags.txt`、单个旧节点目录或一个旧节点根目录；它只读源目录，不会生成 `meta.yaml` / `node.yaml`。报告里的 `summary` 会统计 `ok`、`needs_review`、`errors` 和 issue code 数量；`items` 会列出每个旧节点的迁移风险，例如 character 的 `unclassified`、action 的默认 `character_scope`、疑似混入角色外观词、旧扩展字段是否只归档不执行。

`plan-legacy-tags-migration` 在预检基础上生成批量迁移计划，只写计划文件，不写节点 YAML。计划会把旧 `tags.txt` 映射到 `--output-root\nodes\{styles|characters|actions|backgrounds}\...\{node.yaml|meta.yaml}`，并标出 `ready`、`needs_review`、`target_exists`、`blocked`、`error` 状态；遇到目标文件已存在或目标路径冲突时不会覆盖，需要人工处理。

`apply-legacy-tags-migration` 会重新生成迁移计划，然后只写出 `ready` 项对应的结构化节点；`needs_review`、`target_exists`、`blocked`、`error` 都会跳过并写入结果报告。这个命令不覆盖目标文件，也不会写旧项目目录。

`validate-node-tree` 用于迁移后只读校验结构化节点目录。它会扫描 `node.yaml` / `meta.yaml`，检查 schema/kind 是否符合 v1、character/action/background 是否使用 `meta.yaml`、style 是否使用 `node.yaml`、必需 `tags` section 是否存在、action 是否声明 `character_scope`、style 是否包含 `renderers.novelai`，并报告 v1 不允许写入节点的规则字段。失败时 CLI 退出码为 2，适合放进批量迁移后的验收脚本。

这些迁移命令默认不修改旧项目目录；只有传入 `--output` 时才写出结构化 YAML。style 迁移会保留 NovelAI 画风扩展参数；character 迁移只提升角色事实 tags，旧替换规则保留在 `legacy.raw_sections`；action 迁移只提升动作 tags、动作负向词和 `character_scope`；background 迁移只提升场景 tags 和背景级负向词，不把 `gen_json` 等旧扩展转成后端参数。

旧项目对照验收示例：

```powershell
uv run python -m tags_machine_core inspect-image-params old.png --normalized
uv run python -m tags_machine_core compare-render-params old.png core_generation_result.json --show-normalized
uv run python -m tags_machine_core compare-image-result `
  --legacy-image old.png `
  --core-generation-result core_generation_result.json `
  --visual-result pending `
  --output acceptance\foot_detail_homura_001\comparison_report.yaml
uv run python -m tags_machine_core create-acceptance-record `
  --case-id foot_detail_homura_001 `
  --legacy-source old.png `
  --core-source core_render_request.json `
  --prompt-bundle core_prompt_bundle.json `
  --output acceptance\foot_detail_homura_001.yaml
uv run python -m tags_machine_core verify-acceptance-record acceptance\foot_detail_homura_001.yaml
uv run python -m tags_machine_core archive-acceptance-case `
  --case-id foot_detail_homura_001 `
  --output-dir acceptance `
  --legacy-source old.png `
  --core-source core_render_request.json `
  --prompt-bundle core_prompt_bundle.json `
  --required-case foot_detail
uv run python -m tags_machine_core archive-novelai-acceptance-nodes `
  --case-id foot_detail_homura_001 `
  --output-dir acceptance `
  --legacy-source old.png `
  --character examples\nodes\characters\homura `
  --action examples\nodes\actions\foot_closeup `
  --style-node examples\nodes\styles\anime_comfy `
  --seed 123 `
  --required-case foot_detail `
  --overwrite
uv run python -m tags_machine_core archive-novelai-acceptance-prompt `
  --case-id default_action_prompt_001 `
  --output-dir acceptance `
  --legacy-source old_request.json `
  --prompt-file agent_prompt.txt `
  --style-node examples\nodes\styles\anime_comfy `
  --seed 123 `
  --nt 3 `
  --required-case default_action `
  --overwrite
uv run python -m tags_machine_core verify-acceptance-suite acceptance --require-minimum-set
uv run python -m tags_machine_core verify-acceptance-suite examples\acceptance\suite.yaml --require-minimum-set
uv run python -m tags_machine_core verify-core
```

`compare-render-params` 会完整比较 NovelAI 请求关键字段，包括 `v4_prompt`、`v4_negative_prompt`、`reference_image_multiple`、`reference_strength_multiple`、`reference_information_extracted_multiple`、`director_reference_images` 等。图片/base64 字段会用长度和 sha256 摘要比较，避免把大段 base64 打进终端。

`compare-image-result` 面向真实出图对比集：它读取旧图 PNG 参数、core 图 PNG 参数和 core `GenerationResult.request_body`，输出旧图路径、core 图路径、图片 sha256、PNG 尺寸、参数 diff、`request_body` vs core PNG 参数 diff，以及待人工填写的视觉结论字段。`visual_result: pending` 不会让命令失败；自动返回码只看参数 diff 是否一致。

`create-acceptance-record` 会把旧图/旧请求、新 `RenderRequest`、归一化 diff、白名单差异、`PromptBundle.meta.composition` 和可选 `GenerationResult` 归档成 JSON/YAML；如果提供 `--prompt-bundle`，会记录 `prompt_bundle_contract_evidence`，检查完整 v1 `PromptBundle` 基础形状，包括 `schema`、`prompt.positive` / `prompt.negative`、`meta.composer_type`、`meta.composer_version` 和 `meta.composition` 列表字段，同时继续检查 `PromptBundle.meta` 没有重新引入 `shot` / `constraints`，并递归拦截 `backend`、`params`、`style_payload`、`v4_prompt`、`reference_image_multiple`、`workflow_json` 等后端专属字段；如果提供 `--generation-result`，会验证其中的 `schema`、`backend`、`images`、`cache_hit` 等 v1 基础形状，确认 `backend` 与 core `RenderRequest.backend` 一致，确认 `request_body` 与 core `RenderRequest` 归一化后一致，并检查 `GenerationResult.images` 指向的图片文件存在、大小和 sha256。`archive-acceptance-case` 会进一步把这些证据复制到独立样例目录；如果没有显式传 `--core-image`，也会从 `GenerationResult.images` 复制本地图到对比集的 `core/` 目录，并把 `generation_result.json` 里的 `images` / `png_info.images` 路径改写为对比集内相对路径，同时同步 `images[].filename`，方便后续不运行旧项目也能回放。`archive-novelai-acceptance-nodes` 会先从结构化节点生成 core 侧 `PromptBundle` 和 NovelAI `RenderRequest`，再复用同一套归档逻辑，适合批量补结构化节点旧项目基准样例。`archive-novelai-acceptance-prompt` 面向完整 prompt / agent prompt 样例，只叠加 NovelAI 画风后归档，用来验证它和旧 `run_action` 或旧 `run-prompt` 基准结果的 render plan 等价。`verify-acceptance-record` 会重新读取记录里的源文件并重算 diff，存在未批准差异、非法 `PromptBundle` 契约字段、非法 `GenerationResult` 契约字段或丢失的生成图片证据时返回非 0。`verify-acceptance-suite` 可以验证单个 record、record 目录或 manifest；`--require-minimum-set` 会要求 `default_action`、`foot_detail`、`hand_detail`、`complex_character`、`reference_style` 五类样例都存在，并输出 `case_checks` 检查局部镜头 composition 和 reference/vibe 数组是否真的覆盖到。

`examples/acceptance/` 提供仓库内置的静态 dry-run 最小对比集 fixture，覆盖上述五类 case，并包含 `PromptBundle`、NovelAI `RenderRequest`、`GenerationResult`、PNG 参数证据和 suite manifest。它用于测试验收格式、参数归一化、图片证据读取和 `--require-minimum-set` 语义检查是否稳定；它不是旧 `tags_machine` 的真实基准结果，不能通过 `--require-legacy-oracle` 或 `--require-legacy-evidence`。真实旧项目对照仍需要用 `archive-acceptance-case` / `archive-novelai-acceptance-*` 归档旧项目产物后补充；当 `--require-legacy-oracle` 或 `--require-legacy-evidence` 与 `--require-minimum-set` / `--required-case` 一起使用时，所需 case 也必须由 `legacy_oracle` 记录覆盖，fixture 不能凑数。严格旧项目证据失败时，`legacy_oracle_evidence_checks[].messages` 会展开具体的 `PromptBundle` 契约错误、后端字段路径和 `GenerationResult.request_body` diff 路径，便于批量旧项目基准结果归档后定位问题。

`verify-core` 是当前仓库内的无联网门禁快捷入口，适合每个开发切片提交前运行。它不会证明真实旧项目基准结果已归档；真实旧项目对照仍需要对 acceptance 目录单独运行 `verify-acceptance-suite --require-legacy-oracle --require-legacy-evidence`。

`--require-minimum-set` 不只是检查样例名字：

- `default_action`：检查 NovelAI 核心参数、默认 negative、V4/V4.5 payload 没有丢。
- `foot_detail` / `hand_detail`：检查 `PromptBundle.meta.composition` 的 scope、纳入 section、抑制 section 是否符合局部镜头规则，并确认最终 prompt 没有残留被抑制 section 的典型词。
- `complex_character`：检查默认角色组合没有误过滤 `hair`、`eyes`、`upper_clothes`。
- `reference_style`：检查 `reference_image_multiple`、`reference_strength_multiple`、`reference_information_extracted_multiple` 非空且长度一致，并检查 `director_reference_images` 非空。

`examples/nodes` 也有测试门禁：schema/kind 必须符合 v1；character/action/background 使用 `meta.yaml`，style 使用 `node.yaml`；节点必须包含对应的必需 `tags` section；action 必须显式声明 `character_scope`；v1 样例里不能重新引入 `shot`、`constraints`、`rules`、`include_scopes` / `exclude_scopes` 等字段。

详细文档：

- [整体设计与开发方案](docs/development_plan_v1.md)
- [JSON API 契约](docs/json_api_contract_v1.md)
- [Node YAML 规范](docs/node_yaml_spec_v1.md)
- [Character YAML 规范](docs/character_yaml_spec_v1.md)
- [Action YAML 规范](docs/action_yaml_spec_v1.md)
- [PromptPolicy 配置与使用](docs/prompt_policy_configuration.md)
- [Style YAML 规范](docs/style_yaml_spec_v1.md)
- [Background YAML 规范](docs/background_yaml_spec_v1.md)
