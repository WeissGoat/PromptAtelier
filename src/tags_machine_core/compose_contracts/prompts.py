"""给外部 Agent 的「要求 prompt」（§6）：工具版（在仓库里直接改契约文件）和自包含版（纯对话）。"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from .profiles import FormatProfile


FRAME_FORMAT_GUIDE = """\
每帧一个二级标题小节，帧 id 用 f01、f02…，新增帧可用 f02b 这样插在中间：

## f01 帧标题（简短中文）
source: <动作节点 ref>             # 主组成员 ref / #序号，或跨组原始动作 ref（new/...、legacy/...）；纯自定义帧写 source: custom
inspired_by: <参考动作 ref>        # 可选，辅助参考动作 ref（主组/跨组/custom 帧均可写）；多个用逗号分隔
characters: c1                     # 按分角色提示词的提交顺序列出本帧角色
size: portrait                     # 可选：portrait / landscape / square
stage: 第二幕 · 重逢               # 可选，阶段或幕号，单行自由文本，仅供展示

```positive
完整正向提示词，可以随意换行分组
```

```negative
本帧额外的负面提示词（可选）
```

代码块之外的文字都算本帧备注。"""


def authoring_guide() -> str:
    """主 Agent 首次编写与写词规范（写初稿时按需读取）。"""
    return Path(__file__).with_name("authoring_guide.md").read_text(encoding="utf-8").strip()


def review_guide() -> str:
    """主 Agent 复核调度与验收规范（派单或验收时按需读取）。"""
    return Path(__file__).with_name("review_guide.md").read_text(encoding="utf-8").strip()


def prompt_reviewer_guide() -> str:
    """提示词复核子 Agent 专用规范（由 pack-review --kind prompt 自动嵌入材料包）。"""
    return Path(__file__).with_name("prompt_reviewer_guide.md").read_text(encoding="utf-8").strip()


def image_blind_guide() -> str:
    """图片复核子 Agent 阶段一盲看规范（由 pack-review --kind image 盲看模式自动嵌入）。"""
    return Path(__file__).with_name("image_blind_guide.md").read_text(encoding="utf-8").strip()


def image_reviewer_guide() -> str:
    """图片复核子 Agent 专用规范（由 pack-review --kind image 或 unlock-review 自动嵌入材料包）。"""
    return Path(__file__).with_name("image_reviewer_guide.md").read_text(encoding="utf-8").strip()


def writing_guide() -> str:
    """与 compose-contract-author Skill 共用一份编写与复核规范（供自包含模式全文嵌入）。"""
    return "\n\n".join(
        [
            authoring_guide(),
            review_guide(),
            prompt_reviewer_guide(),
            image_reviewer_guide(),
        ]
    )


def existing_plan(detail: dict[str, Any]) -> list[str]:
    preamble = str(detail.get("preamble") or "").strip()
    return ["## 已有计划区（修改时一并参考）", preamble, ""] if preamble else []


MULTI_CHARACTER_GUIDE = """\
本契约有多个角色（c1、c2…）。画面里有两个及以上角色的帧，用分角色代码块写：

- ```positive：画面共用的部分——人数 tag（2girls 等）、互动、构图镜头、背景环境。不写某一个角色专属的词。
- ```positive c1 / ```positive c2：这个角色自己的全部内容——性别词（girl / boy）、身份词（角色名、发色瞳色）、服装，以及动作里属于这个人的那部分（姿势、表情、谁对谁做什么）。
- ```negative c1 / ```negative c2：可选，只对这个角色生效的负面词。
- 帧头按提交顺序列出角色。例如 characters: c1, c3, c2 把临时配角 c3 放在第二位。每人写一个非空的 `positive cN`，`negative cN` 按同一 ID 配对。
- 合并时保留帧头顺序，勿按编号重排。帧头未列出的正向角色块先按顶层节点顺序补齐，其余按正向块出现顺序追加。
- 动作素材里的行内写法 `::character A: … ::`、`::character B: … ::`：把 A、B 里的词挪进对应的 cN 块，主提示词里删掉这一段，不要两种写法混用。
  默认 A→c1、B→c2…；定制要求说明了谁做什么时，按要求对应。块里原来的角色名、发色等换成该角色自己的身份词。
- 只有一个角色出现的帧（如单人特写），可以只写 ```positive，不用分块。

示例：

```positive
2girls, yuri, sitting on lap, night, classroom, window
```

```positive c1
girl, akemi_homura, black_hair, long_hair, purple_eyes, sitting behind, hands on another's waist, smile
```

```positive c2
girl, kaname_madoka, pink_hair, twintails, pink_eyes, sitting on lap, open mouth, blush
```"""


def multi_character_guide(detail: dict[str, Any], profile: FormatProfile | None) -> list[str]:
    """契约有多个角色、且格式支持分角色提示词时，给出「多角色」一节。"""
    characters = (detail.get("request") or {}).get("nodes", {}).get("characters") or {}
    if len(characters) < 2 or profile is None or not profile.multi_character.supported:
        return []
    return ["## 多角色", MULTI_CHARACTER_GUIDE, ""]


def _format_notes(profile: FormatProfile | None, target_format: str) -> str:
    if profile is None:
        return f"- 目标格式：{target_format}（没有找到对应的格式 profile）"
    weights = {
        "brace": "{tag} 加强 / [tag] 减弱",
        "numeric": "1.2::tag:: 数值权重（可包住多个 tag）",
        "paren": "(tag:1.2) / (tag)",
    }
    lines = [
        f"- 目标格式：{profile.label or profile.id}（{profile.id}）",
        f"- 分隔符：「{profile.separator}」；换行{'视为分隔符' if profile.newline == 'separator' else '原样保留'}",
        "- 权重写法：" + "；".join(weights[s] for s in profile.weight.syntaxes if s in weights)
        + (f"，优先 {weights.get(profile.weight.preferred, profile.weight.preferred)}" if profile.weight.preferred else ""),
        f"- 中文：{'可以' if profile.language.allow_cjk else '不要在提示词里写中文'}",
    ]
    if profile.length.max_tokens:
        scope = "主提示词加各角色提示词合计" if profile.length.shared_with_characters else "每帧正向"
        lines.append(
            f"- 长度：{scope}不超过 {profile.length.max_tokens} token（{profile.length.tokenizer} 分词，和官网计数一致）；"
            "画风和质量词出图时还会再加，最好留出余量。contract check 的 tokens 字段给出每帧的实际数"
        )
    if profile.multi_character.supported:
        lines.append(
            f"- 分角色提示词：支持，最多 {profile.multi_character.max} 个。主提示词只写画面共用的部分。"
            "帧头 characters 按提交顺序列出角色，含临时配角，每人一个 `positive cN`。"
        )
    else:
        lines.append("- 分角色提示词：不支持，所有角色写在同一个 positive 里")
    return "\n".join(lines)


def _request_lines(detail: dict[str, Any]) -> list[str]:
    request = detail["request"]
    nodes = request["nodes"]
    sources = detail["sources"]
    entries = nodes.get("action_groups") or ([nodes["action_group"]] if nodes.get("action_group") else [])
    has_group = bool(entries)
    group = sources.get("action_group") or {}
    lines = [
        f"- 动作组：{' → '.join(entry['ref'] for entry in entries)}（{group.get('member_count', 0)} 个成员）"
        if has_group
        else "- 动作组：（无主动作组；自由 / 跨组编排模式）"
    ]
    if len(entries) > 1:
        lines.append("- 多组成员按所选组顺序连续编号。source 使用完整组名/成员名或全局 #序号，新增帧上限按整份契约计算。")
    for key, entry in (nodes.get("characters") or {}).items():
        name = (sources.get("characters") or {}).get(key, {}).get("name") or ""
        lines.append(f"- 角色 {key}：{entry['ref']}" + (f"（{name}）" if name else ""))
    for role, label in (("clothing", "服装"), ("background", "背景")):
        if nodes.get(role):
            lines.append(f"- {label}：{nodes[role]['ref']}")
    options = request.get("options") or {}
    if has_group:
        lines.append(
            "- 选项：保持动作组顺序 {keep}；允许新增帧 {allow}（最多 {max} 帧）".format(
                keep="是" if options.get("keep_order", True) else "否",
                allow="是" if options.get("allow_new_frames", True) else "否",
                max=options.get("max_new_frames", 2),
            )
        )
    else:
        lines.append("- 选项：自由 / 跨组编排模式（无主动作组顺序与新增帧上限约束）")
    requirements = (request.get("requirements") or "").strip()
    empty_req = "无（按动作组原样逐帧拼接角色）" if has_group else "无"
    lines.append("- 定制要求：" + ("\n" + _quote(requirements) if requirements else empty_req))
    return lines


def _quote(text: str) -> str:
    return "\n".join(f"  > {line}" if line.strip() else "  >" for line in text.splitlines())


def render_tools_prompt(
    detail: dict[str, Any],
    profile: FormatProfile | None,
    *,
    contract_path: str,
    cli: str,
    config_arg: str,
    skill_path: str,
    project_root: str,
) -> str:
    request = detail["request"]
    contract_id = request["id"]
    return "\n".join(
        [
            "你是这份「Agent 拼接契约」的主 Agent：先读要求和素材，与用户讨论方案，经用户确认后再写正式计划与每帧完整提示词；会话中已有明确确认的方案直接沿用。",
            "",
            f"契约文件：{contract_path}",
            f"契约 id：{contract_id}",
            "",
            "## 请求",
            *_request_lines(detail),
            "",
            "## 步骤",
            f"命令都在 PromptAtelier 仓库目录（{project_root}）下执行。",
            f"1. 先读 Skill：{skill_path}；首次编写/写词前再读 `src/tags_machine_core/compose_contracts/authoring_guide.md`（写初稿阶段无需预读复核规范）。",
            f"2. `{cli} contract show {contract_id}{config_arg}` 看请求和已写的帧；`{cli} contract context {contract_id} --summary{config_arg}` 看角色/素材与主动作组结构，"
            f"再用 `--members 1-20` 分段取提示词（避免一次取全组被截断）。需要跨组借用其他 `st_*` / `stn_*` 动作组时用 `{cli} contract action-group <组ref> --summary{config_arg}` 与 `--members` 分段查阅。已写的帧多时用 `--summary` / `--frames f01-f30` 分段看。",
            f"3. 在对话中提出创作方案并等待用户确认（遇到自由/跨组编排、新增含新体位/道具/构图的 `custom` 帧，或大改骨架时，先用 `{cli} kb search` 查正向全文和分类。默认按候选间相似度折叠（`--fold-threshold 0.80`），`variants[].diff` 只比较正向词。用 `--full` 展开当页，两种模式都省略负向词。选中变体时使用其自身 ref。用 `{cli} kb categories` 和 `{cli} kb collections` 找目录和组，按需交叉指定 `--category` 和 `--collection`。用 `{cli} kb related <ref> --neighbors 2 --full` 看相邻动作，`{cli} kb show <变体ref>` 核对变体正向词和分类。跨组采用 `new/...` 或 `legacy/...` 原始 ref，主组重复位置写 `#序号` 或成员路径，纯原创或融合多动作写 `source: custom` 并在 `inspired_by` 列参考）。确认后写计划区，并按目标格式读完对应提示词 Skill（`nai45-prompt` / `nai5-prompting`）再逐帧拼词。",
            "   `kb search` 要求全部关键词命中。`total` 为 0 时保留核心动作，减少次要词后重查。"
            "普通 `kb show` 省略负向词。传多个 ref 时读取按原始 ref 去重的 `results`，同时检查 `missing`。",
            "   普通搜索先折叠，再优先展示每组 2 个代表。多轮选材从第一轮起复用 `--session <契约ID-段落-轮次>`，已展示的动作和变体会自动跳过。"
            "`--exclude-ref <ref>` 可重复指定。默认 `--max-chars 8000`，普通翻页把 `next_offset` 传给 `--offset`。会话中 0 表示继续，`null` 表示当前条件已看完。核对组序或相邻帧时省略会话和排除条件。",
            f"4. `{cli} contract check {contract_id}{config_arg}` 修到无 error 并逐条审阅 warn。有状态变化规划或进入修订时，再按需阅读 `src/tags_machine_core/compose_contracts/review_guide.md` 安排独立复核与裁决，复核报告落盘到 `<出图目录>/.contract_review/{contract_id}/reports/`，完成后将 `status: pending` 改为 `status: done`。",
            f"5. 试画或出图前先询问用户指定画风，用 `{cli} contract artists --query <搜索词>` 查 ref；先 `--dry-run` 预检再去掉 `--dry-run` 提交（`{cli} contract generate` / `contract job <任务id> --wait`）。出图后用 `{cli} contract review {contract_id} --sheets{config_arg}` 准备材料并按 `compose-contract-review` Skill 安排图片复核。",
            "",
            *existing_plan(detail),
            *multi_character_guide(detail, profile),
            "## 目标格式要点",
            _format_notes(profile, request["target_format"]),
            "",
        ]
    )


def render_standalone_prompt(detail: dict[str, Any], profile: FormatProfile | None) -> str:
    request = detail["request"]
    sources = detail["sources"]
    parts = [
        "你是这份「Agent 拼接契约」的主 Agent。先根据下面的素材和要求提出创作方案，与用户讨论并等待确认，再为连续画面写正式计划与每帧完整图像提示词（danbooru tag 风格）。会话中已有明确确认的方案直接沿用。",
        "方案确认并完成写作后，交付计划区和全部帧组成的契约正文，将它单独放在一个 Markdown 代码块中；导入时只复制该块内容。复核报告与主 Agent 裁决另行交付，不拼进契约正文。",
        "",
        "## 请求",
        *_request_lines(detail),
        "",
        "## 素材",
    ]
    for key, character in (sources.get("characters") or {}).items():
        parts.append(f"### 角色 {key}：{character.get('name') or character.get('ref')}")
        for section, tags in (character.get("sections") or {}).items():
            parts.append(f"- {section}: {', '.join(tags)}")
        if character.get("negative"):
            parts.append(f"- negative: {', '.join(character['negative'])}")
        parts.append("")
    group = sources.get("action_group")
    if group:
        parts.append(f"### 动作组 {group['name']}（按顺序）")
        for member in group.get("members") or []:
            parts.append(f"#### #{member['index']} {member['title']}")
            parts.append(f"- ref: {member['ref']}")
            classify = member.get("classify") or {}
            if classify:
                parts.append("- 分类: " + "；".join(f"{k}={_flat(v)}" for k, v in classify.items()))
            if member.get("character_scope"):
                parts.append(f"- 镜头范围 character_scope: {member['character_scope']}")
            if member.get("clothing_state"):
                parts.append(f"- 着装状态 clothing_state: {member['clothing_state']}")
            parts.append("- 正向:")
            parts.append("```")
            parts.append(member.get("positive") or "")
            parts.append("```")
            if member.get("negative"):
                parts.append(f"- 负面: {member['negative']}")
            parts.append("")
    for role, label in (("clothing", "服装"), ("background", "背景")):
        node = sources.get(role)
        if node:
            parts.append(f"### {label}：{node.get('name') or node.get('ref')}")
            for section, tags in (node.get("sections") or {}).items():
                parts.append(f"- {section}: {', '.join(tags)}")
            parts.append("")
    parts.extend(
        [
            "## 帧格式",
            FRAME_FORMAT_GUIDE,
            "",
            "source 写上面动作组成员的 ref，或跨组动作节点 ref（new/...、legacy/...）。纯原创帧写 source: custom（纯对话模式没有工具检索参考动作时，inspired_by 可省略）。",
            "",
            *existing_plan(detail),
            writing_guide(),
            "",
            *multi_character_guide(detail, profile),
            "## 目标格式要点",
            _format_notes(profile, request["target_format"]),
            "",
        ]
    )
    return "\n".join(parts)


def _flat(value: Any) -> str:
    if isinstance(value, list):
        return ",".join(str(item) for item in value) or "-"
    if isinstance(value, dict):
        return ";".join(f"{k}:{_flat(v)}" for k, v in value.items())
    return str(value)
