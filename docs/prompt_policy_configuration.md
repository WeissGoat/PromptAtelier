# PromptPolicy 配置与使用

## 1. 定位

`PromptPolicyPipeline` 位于 Composer 之后、Renderer 之前，用于执行可配置的通用提示词规则：

```text
节点读取
  -> ScriptComposer / FullPrompt
  -> PromptPolicyProvider
  -> PromptPolicyPipeline
  -> Renderer
  -> RenderRequest
```

AgentComposer 默认绕过 PromptPolicyPipeline，不受本配置影响。

## 2. 默认行为

调用方不传 `prompt_policy` 时，`GenerationService` 自动使用内置 `default` 模板：

```python
service = GenerationService()
bundle = service.compose_resolved_nodes(resolved_nodes)
```

当前内置模板继承关系：

```text
off
  -> balanced
  -> legacy_compat
  -> default
```

默认启用：

- `tag_normalize`
- `character_extension`
- `character_section_filter`（默认屏蔽 character `copyright` section）
- `clothing_policy`
- `visibility_policy`
- `dedupe`
- `tag_conflict`
- `character_count`

`character_weight` 与其他默认 Policy 一起启用。

## 3. 内置模板

模板位于：

```text
src/tags_machine_core/policies/templates/
```

当前提供：

| 模板 | 用途 |
| --- | --- |
| `off` | 关闭整个 PolicyPipeline |
| `normalize_only` | 只做标准化和去重 |
| `balanced` | 通用规则集合 |
| `strict` | 当前继承 balanced，保留后续严格参数扩展位置 |
| `legacy_compat` | balanced 加角色扩展规则 |
| `default` | 系统默认模板 |

## 4. 项目级配置

应用配置可以声明项目模板目录和项目默认 Policy：

```yaml
prompt_policy_template_root: configs/prompt_policies

prompt_policy:
  require: default
```

`prompt_policy_template_root` 相对配置文件所在目录解析。

项目默认配置也可以覆盖内置模板：

```yaml
prompt_policy:
  require: default
  rules:
    visibility_policy:
      enabled: false
```

## 5. 自定义模板

例如创建：

```text
configs/prompt_policies/character_weight.yaml
```

内容：

```yaml
schema: tags-machine-core.prompt-policy-template/v1
name: character_weight
require: default

rules:
  character_weight:
    enabled: true
    options:
      style: numeric
      level: 2
      numeric_weight: 2.0
      existing_weight: replace
      missing_identity: ignore
    order:
      after:
        - dedupe
```

项目内示例位于：

```text
examples/prompt_policies/character_weight.yaml
```

## 6. Batch 使用

Batch 在 `defaults.prompt_policy` 中 require 模板：

```yaml
defaults:
  backend: novelai
  composer: script
  artist: 20260412
  model: nai-diffusion-4-5-full
  character_prompts: auto

  prompt_policy:
    require: ../prompt_policies/character_weight.yaml
```

相对路径以 Batch YAML 所在目录为基准。

如果配置了 `prompt_policy_template_root`，也可以使用模板名称：

```yaml
defaults:
  prompt_policy:
    require: character_weight
```

完整示例：

- `examples/batches/character_weight_mock.yaml`
- `examples/batches/character_weight_real.yaml`

ScriptComposer 的最小角色 section 也可以在 Batch 中覆盖：

```yaml
defaults:
  composer: script
  identity_minimal_sections:
    - character
    - copyright
    - role
```

优先级：

```text
Batch identity_minimal_sections
  > character meta.yaml identity_minimal
  > 内置默认 [character, role]
```

该字段只影响 ScriptComposer，不影响 AgentComposer，也不属于 NovelAI Renderer 参数。

运行 mock 参数验收：

```powershell
uv run python -m tags_machine_core run-batch `
  examples\batches\character_weight_mock.yaml `
  --fresh `
  --log-level info `
  --full
```

运行单图真实验收：

```powershell
uv run python -m tags_machine_core run-batch `
  examples\batches\character_weight_real.yaml `
  --fresh `
  --log-level info `
  --full
```

## 7. 局部覆盖

传入 Policy 配置时，不会整份替换默认模板，而是递归覆盖明确配置的字段：

```yaml
prompt_policy:
  rules:
    character_weight:
      enabled: true
      options:
        level: 3
```

最终结果：

- 其他默认规则保持不变；
- `character_weight` 被开启；
- 角色身份使用三层 braces。

关闭某条默认规则：

```yaml
prompt_policy:
  rules:
    visibility_policy:
      enabled: false
```

关闭整个 Pipeline：

```yaml
prompt_policy:
  enabled: false
```

完全不继承默认规则：

```yaml
prompt_policy:
  require: off
  enabled: true
  rules:
    character_weight:
      enabled: true
```

## 8. 调整执行顺序

不配置顺序时，使用代码 Registry 中的默认顺序。

使用 `before/after` 做局部调整：

```yaml
prompt_policy:
  rules:
    clothing_policy:
      order:
        after:
          - visibility_policy
```

规则：

- 未涉及的 Policy 保持代码默认顺序；
- 同一 phase 内支持重新排序；
- 不允许逆转固定 phase 顺序；
- 未知规则、循环依赖会在 Batch 规划或生成前报错。

固定 phase：

```text
normalize_input
compose_selection
post_compose_cleanup
bundle_finalize
```

## 9. CharacterWeightPolicy

默认效果：

```text
akemi_homura
  -> 2.0::akemi_homura::
```

角色身份来源：

1. character node 中 `prompt.positive[].role: character`；
2. `tags.character`；
3. `character_id`。

不会默认给以下特征提权：

```text
black_hair
purple_eyes
school_uniform
mahou_shoujo_madoka_magica
```

配置字段：

| 字段 | 默认值 | 含义 |
| --- | --- | --- |
| `style` | `numeric` | `braces` 或 `numeric` |
| `level` | `2` | braces 最终层数 |
| `numeric_weight` | `2.0` | numeric 权重值 |
| `existing_weight` | `replace` | `replace`、`keep`、`increase` |
| `missing_identity` | `ignore` | 找不到角色身份时忽略或报错 |
| `identities` | `[]` | 没有 character node 时显式指定身份 |

## 10. NovelAI Character Prompts

NovelAI v4 使用 `character_prompts: auto` 时，Renderer 会忽略权重进行匹配、保留权重进行输出。

输入：

```text
2.0::akemi_homura::, black_hair, standing
```

输出参数：

```yaml
v4_prompt:
  caption:
    base_caption: standing
    char_captions:
      - char_caption: girl, 2.0::akemi_homura::, black_hair
```

多角色示例：

```yaml
characterPrompts:
  - prompt: girl, 2.0::akemi_homura::, black_hair, purple_eyes
  - prompt: girl, 2.0::kaname_madoka::, pink_hair, pink_eyes
```

共享特征会先匹配给所有相关角色，所有角色匹配完成后再从 base prompt 删除。

## 11. Python 调用

使用默认 Policy：

```python
service = GenerationService()
bundle = service.compose_resolved_nodes(resolved_nodes)
```

局部覆盖：

```python
bundle = service.compose_resolved_nodes(
    resolved_nodes,
    prompt_policy={
        "rules": {
            "character_weight": {
                "enabled": True,
                "options": {
                    "level": 2,
                },
            }
        }
    },
)
```

使用指定模板：

```python
bundle = service.compose_resolved_nodes(
    resolved_nodes,
    prompt_policy={
        "require": "character_weight",
    },
)
```

自定义模板目录时，通过项目配置构造 Provider，再注入 `GenerationService`。

## 12. NovelAI Vibe Renderer Policy

`novelai_vibe` 是 Renderer 层规则，不修改 PromptBundle 的 prompt，也不改变当前 artist 的 model、采样器、步数、scale、negative 或尺寸。它只替换 NovelAI 的三个请求字段：

```text
reference_image_multiple
reference_strength_multiple
reference_information_extracted_multiple
```

Artist source：

```yaml
prompt_policy:
  require: examples/prompt_policies/novelai_vibe_artist.yaml
```

或者在 Batch 内直接配置：

```yaml
defaults:
  prompt_policy:
    require: ../prompt_policies/novelai_vibe_artist.yaml
```

Image source：

```yaml
prompt_policy:
  require: examples/prompt_policies/novelai_vibe_image.yaml
```

`type: artist` 只读取源 artist 的三类 vibe 参数，不会把源 artist 的 prompt、negative、model 或采样参数带入当前请求；`type: image` 读取本地图片并在请求中转换为 base64。图片 base64 不写入日志、Policy trace 或 PNG 摘要，摘要只保留来源、数量、大小和 SHA-256。

Renderer Policy 的 target 与 Prompt Policy 分开判断：

- ScriptComposer 节点链路使用 `script`；
- 完整 prompt 链路使用 `full_prompt`；
- AgentComposer 组合仍绕过 PromptPolicyPipeline，默认 `agent: false`，因此不会默认执行该 Renderer Policy。

对应示例：`examples/prompt_policies/novelai_vibe_artist.yaml`、`examples/prompt_policies/novelai_vibe_image.yaml`。

### Web Custom 中的 Vibe Artist

Web Custom 的 Prompt Behavior 提供一个默认关闭的 `NovelAI Vibe Artist` 开关。开启后，界面通过 Artist 节点搜索框选择一个独立的 artist 作为 NovelAI vibe 来源；它不会替换主 Artist，也不会把该 artist 的 prompt、negative、model 或采样参数拼进当前请求。

Web 保存的行为名称是 `novelai_vibe_artist`，选中的 ref 位于：

```json
{
  "policyRules": {
    "novelai_vibe_artist": {
      "state": "enabled",
      "options": { "artist_ref": "20260412" }
    }
  }
}
```

请求桥接层会把它转换成后端 renderer rule `novelai_vibe`，并生成 `source.type: artist`。关闭开关时，即使浏览器快照中仍保留已选 ref，也不会把该规则发送到后端；启用但没有选择 artist 时，Preview 和 Generate 会在前端提示并阻止提交。

## 13. 输出与排查

`PromptBundle.meta.extra.policy` 会记录：

```yaml
template: off -> balanced -> legacy_compat -> default -> character_weight
template_hash: sha256:...
default_rule_order: []
effective_rule_order: []
order_overrides: {}
```

`PromptBundle.meta.extra.policy_trace` 记录每次增删、替换和权重变化：

```yaml
rule: character_weight@v1
action: replace_weight
token: akemi_homura
from: akemi_homura
to: "2.0::akemi_homura::"
reason: "matched character identity: akemi_homura"
```

最终 effective 配置、规则版本和执行顺序进入 cache key。模板路径和模板 hash 只用于追踪，不单独制造缓存差异。

## 13. CharacterSectionFilterPolicy

`character_section_filter` 根据 character section 的来源删除角色贡献的提示词，默认屏蔽：

```yaml
blocked_sections:
  - copyright
```

即使 action 的 `selected_keys` 或 character 的 `identity_minimal` 选择了 `copyright`，最终 ScriptComposer 结果也不会保留该 section。规则会同步更新 `character_materials`，因此 NovelAI Character Prompts 不会再次加入被屏蔽内容。

Batch 局部替换屏蔽列表：

```yaml
prompt_policy:
  rules:
    character_section_filter:
      options:
        blocked_sections:
          - copyright
          - role
```

关闭规则：

```yaml
prompt_policy:
  rules:
    character_section_filter:
      enabled: false
```

`selected_keys` 继续记录 action 请求的原始 section；最终结果记录在 `used_sections`、`suppressed_sections` 和 `blocked_sections` 中。AgentComposer 不经过该规则。

## 14. 根据正向标签过滤负面词

`negative_suppression` 在内置模板中默认关闭。已有的正负同名消除独立生效。

本地配置加载[通用文字与分镜规则](../examples/prompt_policies/negative_suppression.yaml)，适用于所有画风。Web 使用 Inherit 即可。Script 和 Agent 契约生成均生效，完整提示词仍沿用原来的开关。画风文件保持原样。

| 正向示例 | 画风自带的 `no text` | 全局负面 `multiple views` |
| --- | --- | --- |
| `portrait` 或 `comic` | 保留 | 补上 |
| `speech bubble` 或 `sound effects` | 去掉 | 补上 |
| `2koma` 或 `split screen` | 保留 | 去掉 |
| `2panels, english text` | 去掉 | 去掉 |

- `remove_artist_positive` 过滤 NovelAI 画风前缀、后缀、画风角色块和自动质量词。触发条件只看正文和角色提示词。画风自带的 `no text` 不会触发 `unless_any`，手写的 `no text` 会保留。
- `remove` 过滤负面标签。`default_negative` 指定没有命中时补到全局负面的标签，必须包含在 `remove` 内。
- `artist_ref` 可选，填写后按画风目录名或完整引用匹配。省略时无需绑定画风。

下面的示例只处理画风正向的文字限制和已有的分镜负面词。

```yaml
prompt_policy:
  rules:
    negative_suppression:
      enabled: true
      options:
        rules:
          - id: text
            when_any: [speech_bubble, sound_effects, english_text]
            unless_any: [no_text, textless]
            remove_artist_positive: [no_text]
          - id: panels
            when_any: [2koma, 4koma, 2panels, split_screen]
            remove: [multiple_views]
```

- 每条规则需要唯一的 `id`、至少一种正向条件，以及至少一个非空的移除列表（`remove` 或 `remove_artist_positive`）。`when_any` 中命中任一项即可，`when_all` 需要全部命中。两者同时填写时都必须满足。`unless_any` 命中任一项就跳过该条规则的移除操作。
- 列表中每项填写一个完整的无权重标签。匹配忽略提示词中的权重、大小写、空格、连字符与下划线的差异。`blur` 不会匹配 `motion_blur`。未展开的 `||a|b||` 保留原样。
- NovelAI 的全局负面会参考全局和所有角色的正向标签。每个角色的负面只参考全局和该角色的正向标签。`legacy-final` 回放保留原文。ComfyUI 在权重转换和工作流绑定前过滤，SD 在写入参数前过滤。

**配置入口**

- Web 工作区的 Policy Rules 中，将 Negative Suppression 设为 Enabled，点击「添加过滤规则」。自定义列表会替换项目列表。删掉最后一条后沿用项目列表。Disabled 仅关闭条件过滤，Inherit 沿用项目设置。
- 在项目配置中合并上面的 `prompt_policy.rules`，或从 `configs/local.yaml` 使用 `prompt_policy.require: ../examples/prompt_policies/negative_suppression.yaml` 加载[示例模板](../examples/prompt_policies/negative_suppression.yaml)。
- Batch 可在 `defaults.prompt_policy` 中写同样的配置。模板相对路径以 Batch YAML 所在目录为准。默认模板只对 Script 生效。完整提示词需要设置 `prompt_policy.apply_to.full_prompt: true`，Agent 对应 `apply_to.agent`。
- Python 分开调用 compose 和 render 时，将策略传给 `build_render_request(..., prompt_policy=..., policy_target=...)`。过滤只影响渲染请求，原始 `PromptBundle` 不变。

实际移除的标签记录在 `RenderRequest.meta` 的 `novelai_render_policy_trace`、`comfyui_render_policy_trace` 或 `sd_render_policy_trace`。查看 `rule_id`、`token`、`scope` 和角色的 `character_index`（从 0 开始）。同名消除优先，多条规则命中同一标签时归因给第一条。
