"""契约服务：把存储、来源节点、格式 profile、校验器和要求 prompt 组合成 CLI / Web 用的接口。"""

from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
import threading
from datetime import datetime
from pathlib import Path
from typing import Any

from tags_machine_core.verification.image_params import read_png_text_chunks
from tags_machine_core.services.generation_reuse import REUSE_MANIFEST

from .models import CONTRACT_SCHEMA, ContractIssue, ParsedContract, ParsedFrame
from .history import ContractHistory
from .parser import (
    ContractParseError,
    extract_import_frames,
    parse_contract,
    replace_body,
    replace_requirements,
    replace_frame_prompts,
    set_front_matter_fields,
    split_front_matter,
)
from .profiles import FormatProfile, load_format_profiles
from .prompts import render_standalone_prompt, render_tools_prompt
from .sources import ActionGroup, ActionMember, ContractSources
from .store import ContractConflictError, ContractStore, contract_summary
from .selection import select_frames, select_indexes
from .validators import (
    ValidationContext,
    character_identity_keys,
    character_tag_keys,
    coverage_report,
    frame_token_usage,
    load_conflict_rules,
    run_validators,
)


DEFAULT_FORMAT = "nai-v4.5"
RESULT_DIR_PREFIX = "contract_"
PICKS_DIR = ".contract_picks"
SKILL_PATH = ".agents/skills/compose-contract-author/SKILL.md"
PNG_INFO_KEY = "tags_machine_core"


def prompt_hash(
    positive: str,
    negative: str,
    characters: list[dict[str, str]] | None = None,
    size: str | None = None,
) -> str:
    """生成时该帧 positive + negative（+ 各角色提示词 + 非默认画幅）的 hash，用来判断图是否用当前版本的提示词出的。

    没有角色块且为默认竖图（portrait/空）时和只按 positive + negative 算的结果相同，已有的图不会被误标成「提示词已改」。
    """
    payload: list[Any] = [positive.strip(), negative.strip()]
    if characters:
        payload.append([[item["id"], item["positive"].strip(), item["negative"].strip()] for item in characters])
    norm_size = (size or "").strip()
    if norm_size and norm_size != "portrait":
        payload.append(["size", norm_size])
    text = json.dumps(payload, ensure_ascii=False)
    return "sha256:" + hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def frame_character_prompts(frame: ParsedFrame, character_order: list[str], profile: FormatProfile | None = None) -> list[dict[str, str]]:
    """本帧的分角色提示词，按契约角色顺序（c1、c2…）排列；只列有 ```positive cN 的角色。"""
    ids = [block.character for block in frame.blocks if block.character and block.kind == "positive"]
    ordered = [cid for cid in character_order if cid in ids] + [cid for cid in ids if cid not in character_order]
    convert = profile.prompt_for_submit if profile else (lambda text: text)
    result = []
    for cid in dict.fromkeys(ordered):
        positive = frame.block("positive", cid)
        negative = frame.block("negative", cid)
        result.append({
            "id": cid,
            "positive": convert(positive.text if positive else ""),
            "negative": convert(negative.text if negative else ""),
        })
    return result


def _frame_hash(frame: ParsedFrame, character_order: list[str]) -> str:
    return prompt_hash(frame.positive, frame.negative, frame_character_prompts(frame, character_order), size=frame.size)


class ContractService:
    def __init__(
        self,
        *,
        root: str | Path,
        design_root: str | Path,
        output_dir: str | Path | None = None,
        formats_dir: str | Path | None = None,
        cli: str = "uv run tm-core",
        config_path: str | Path | None = None,
        root_arg: str = "",
        project_root: str | Path | None = None,
    ):
        self.store = ContractStore(root)
        self.sources = ContractSources(design_root)
        self.design_root = Path(design_root)
        self.output_dir = Path(output_dir) if output_dir else None
        self.profiles = load_format_profiles(formats_dir)
        self.cli = cli
        self.config_arg = f" --config {config_path}" if config_path else ""
        self.root_arg = root_arg
        self.project_root = Path(project_root) if project_root else Path.cwd()
        self.conflict_rules = load_conflict_rules(design_root)
        self._png_cache: dict[tuple[str, int, int], dict | None] = {}
        self._png_lock = threading.Lock()
        self._scan_lock = threading.Lock()
        self._result_history = (ContractHistory(self.store, self.output_dir / ".web" / "contract_history.sqlite3")
                                if self.output_dir else None)
        self._disk_index: dict | None = None

    # ---- 列表 ----

    def formats(self) -> list[dict[str, Any]]:
        return [profile.summary() for profile in self.profiles.values()]

    def profile(self, format_id: str) -> FormatProfile | None:
        return self.profiles.get(format_id)

    def list(self, *, node: str | None = None, status: str | None = None, target_format: str | None = None) -> list[dict]:
        items = self.store.summaries()
        if status:
            items = [item for item in items if item.get("status") == status]
        if target_format:
            items = [item for item in items if item.get("target_format") == target_format]
        if node:
            needles = {node.strip()}
            for role in ("character", "action", "clothing", "background"):
                try:
                    needles.add(self.sources.relative_ref(role, Path(node.strip())))
                except (OSError, ValueError):
                    continue
            items = [item for item in items if needles & _node_refs(item)]
        return items

    def action_groups(self, query: str | None = None) -> list[dict[str, Any]]:
        return self.sources.list_action_groups(query)

    def action_group(self, ref: str) -> dict[str, Any]:
        return self.sources.load_action_group(ref).summary()

    def action_group_context(
        self,
        ref: str,
        *,
        member: int | None = None,
        members: str | None = None,
        summary: bool = False,
    ) -> dict[str, Any]:
        """跨组借用素材时按段读取任意动作组（st_* / stn_*），与 contract context 同样的摘要与分段接口。"""
        group = self.sources.load_action_group(ref).summary()
        return _shape_action_group(group, member=member, members=members, summary=summary)

    # ---- 创建 ----

    def create(self, payload: dict[str, Any]) -> dict[str, Any]:
        group_ref = str(payload.get("action_group") or "").strip()
        group: ActionGroup | None = None
        if group_ref:
            group = self.sources.load_action_group(group_ref)
            if not group.members:
                raise ValueError(f"动作组 {group.name} 里没有动作节点（子目录里要有 meta.yaml / node.yaml / tags.txt）")
        character_refs = [str(ref).strip() for ref in payload.get("characters") or [] if str(ref).strip()]
        if not character_refs:
            raise ValueError("新建契约至少需要一个角色")
        target_format = str(payload.get("target_format") or DEFAULT_FORMAT)
        if self.profiles and target_format not in self.profiles:
            raise ValueError(f"未知的目标格式：{target_format}")

        characters: dict[str, dict[str, str]] = {}
        for index, ref in enumerate(character_refs, start=1):
            summary = self.sources.node_summary("character", ref)
            characters[f"c{index}"] = {
                "ref": self.sources.relative_ref("character", self.sources.resolve("character", ref)),
                "content_hash": summary["content_hash"],
            }
        optional: dict[str, dict[str, str] | None] = {}
        for role in ("clothing", "background"):
            ref = str(payload.get(role) or "").strip()
            if ref:
                summary = self.sources.node_summary(role, ref)
                optional[role] = {
                    "ref": self.sources.relative_ref(role, self.sources.resolve(role, ref)),
                    "content_hash": summary["content_hash"],
                }
            else:
                optional[role] = None
        options = payload.get("options") or {}
        now = datetime.now().astimezone()
        slug = _sanitize_slug(payload.get("slug"))
        suffix = slug or (group.name if group is not None else "custom")
        contract_id = self.store.unique_id(f"{now:%Y%m%d-%H%M}_{suffix}")
        text = render_new_contract(
            contract_id=contract_id,
            created_at=now.isoformat(timespec="seconds"),
            target_format=target_format,
            characters=characters,
            action_group={"ref": group.ref, "content_hash": group.content_hash()} if group is not None else None,
            clothing=optional["clothing"],
            background=optional["background"],
            requirements=str(payload.get("requirements") or ""),
            options={
                "keep_order": bool(options.get("keep_order", True)),
                "allow_new_frames": bool(options.get("allow_new_frames", True)),
                "max_new_frames": int(options.get("max_new_frames", 2)),
            },
        )
        parse_contract(text)  # 自检：写出去的文件必须能读回来
        self.store.write(contract_id, text, create=True)
        return self.detail(contract_id)

    def clone(self, contract_id: str, overrides: dict[str, Any] | None = None, *, with_frames: bool = False) -> dict[str, Any]:
        """基于已有契约新建（§9「基于此契约新建」）：复制请求部分，来源 hash 重新计算；
        overrides 可替换 requirements、target_format、options 和各节点；with_frames 时连帧内容一起复制。"""
        file = self.store.read(contract_id)
        contract = parse_contract(file.text)
        request = contract.request
        nodes = request.nodes
        payload: dict[str, Any] = {
            "action_group": nodes.action_group.ref if nodes.action_group else "",
            "characters": [entry.ref for entry in nodes.characters.values()],
            "clothing": nodes.clothing.ref if nodes.clothing else "",
            "background": nodes.background.ref if nodes.background else "",
            "target_format": request.target_format,
            "requirements": request.requirements,
            "options": request.options.model_dump(),
        }
        for key, value in (overrides or {}).items():
            if value is None:
                continue
            if key == "options":
                payload["options"] = {**payload["options"], **value}
            else:
                payload[key] = value
        detail = self.create(payload)
        if with_frames:
            _, lines, body_start = split_front_matter(file.text)
            body = "\n".join(lines[body_start:]).strip()
            if body:
                new_file = self.store.read(detail["id"])
                self.store.write(detail["id"], replace_body(new_file.text, body), expected_hash=new_file.hash)
                detail = self.detail(detail["id"])
        return detail

    # ---- 读取 ----

    def detail(self, contract_id: str) -> dict[str, Any]:
        file = self.store.read(contract_id)
        file_info = {"path": str(file.path), "hash": file.hash, "mtime": file.mtime}
        try:
            contract = parse_contract(file.text)
        except (ContractParseError, ValueError) as exc:
            return {
                "schema": "tags-machine-core.web.compose-contract/v1",
                "id": contract_id,
                "file": file_info,
                "parse_error": str(exc),
                "text": file.text,
            }
        loaded = self._load_sources(contract)
        profile = self.profiles.get(contract.request.target_format)
        issues = list(loaded["issues"])
        if profile is None:
            issues.append(ContractIssue(validator="profile", severity="warn", message=f"没有格式 profile：{contract.request.target_format}，只做结构校验"))
            profile = FormatProfile(id=contract.request.target_format, validators=["frame_structure", "source_exists", "coverage"])
        ctx = ValidationContext(
            contract=contract,
            action_group=loaded["group"],
            character_ids=list(contract.request.nodes.characters),
            references=loaded["reference_members"],
            external_members=loaded["external_members"],
            conflict_rules=self.conflict_rules,
            character_tags=character_tag_keys(loaded["payload"]["characters"]),
            identity_tags=character_identity_keys(loaded["payload"]["characters"]),
        )
        issues.extend(run_validators(profile, ctx))
        group: ActionGroup | None = loaded["group"]
        coverage = None
        if group is not None:
            report = coverage_report(contract, group, loaded["external_members"])
            coverage = {
                "total": report["total"],
                "used": report["used"],
                "missing": report["missing"],
                "custom_frames": report["custom_frames"],
                "external_frames": report["external_frames"],
            }
        return {
            "schema": "tags-machine-core.web.compose-contract/v1",
            "id": contract_id,
            "file": file_info,
            "summary": contract_summary(contract_id, contract, file.mtime),
            "request": contract.request.model_dump(mode="json", by_alias=True),
            "preamble": contract.preamble,
            "frames": [
                self._frame_payload(
                    frame,
                    group,
                    loaded["external_members"],
                    profile,
                    list(contract.request.nodes.characters),
                )
                for frame in contract.frames
            ],
            "sources": loaded["payload"],
            "stale": loaded["stale"],
            "coverage": coverage,
            "issues": [issue.to_dict() for issue in issues],
            "issue_counts": _issue_counts(issues),
            "profile": profile.summary(),
        }

    def _frame_payload(
        self,
        frame: ParsedFrame,
        group: ActionGroup | None,
        external_members: dict[str, ActionMember | None],
        profile: FormatProfile,
        character_order: list[str],
    ) -> dict[str, Any]:
        group_member = group.find_member(frame.source) if group is not None and not frame.is_custom else None
        external_member = (
            external_members.get(frame.source)
            if group_member is None and frame.source and not frame.is_custom
            else None
        )
        member = group_member or external_member
        source_kind = (
            "custom"
            if frame.is_custom
            else ("group" if group_member is not None else ("external" if external_member is not None else "missing"))
        )
        prompts = frame.prompts()
        submit = {key: profile.prompt_for_submit(value) for key, value in prompts.items()}
        character_prompts = frame_character_prompts(frame, character_order, profile)
        return {
            "id": frame.id,
            "title": frame.title,
            "source": frame.source,
            "source_kind": source_kind,
            "is_custom": frame.is_custom,
            "inspired_by": frame.inspired_by,
            "characters": frame.characters,
            "size": frame.size,
            "meta": frame.meta,
            "notes": frame.notes,
            "prompts": prompts,
            "submit": submit,
            # 提交生图用的分角色提示词（已按 profile 处理换行），按 c1、c2… 排列。
            "character_prompts": character_prompts,
            "member_ref": member.ref if member else None,
            "member_index": group_member.index if group_member else None,
            "prompt_hash": _frame_hash(frame, character_order),
            "token_usage": frame_token_usage(frame, profile),
        }

    def _load_sources(self, contract: ParsedContract) -> dict[str, Any]:
        nodes = contract.request.nodes
        issues: list[ContractIssue] = []
        stale: list[dict[str, str]] = []
        payload: dict[str, Any] = {"characters": {}, "action_group": None, "clothing": None, "background": None, "references": {}}

        for key, entry in nodes.characters.items():
            try:
                summary = self.sources.node_summary("character", entry.ref)
            except (FileNotFoundError, ValueError) as exc:
                issues.append(ContractIssue(validator="source_exists", severity="error", message=f"角色 {key} 读取失败：{exc}"))
                continue
            payload["characters"][key] = summary
            if entry.content_hash and entry.content_hash != summary["content_hash"]:
                stale.append({"node": f"characters.{key}", "ref": entry.ref})
        group: ActionGroup | None = None
        if nodes.action_group:
            try:
                group = self.sources.load_action_group(nodes.action_group.ref)
                payload["action_group"] = group.summary()
                if nodes.action_group.content_hash and nodes.action_group.content_hash != group.content_hash():
                    stale.append({"node": "action_group", "ref": nodes.action_group.ref})
            except (FileNotFoundError, ValueError) as exc:
                issues.append(ContractIssue(validator="source_exists", severity="error", message=f"动作组读取失败：{exc}"))
        for role in ("clothing", "background"):
            entry = getattr(nodes, role)
            if not entry:
                continue
            try:
                summary = self.sources.node_summary(role, entry.ref)
            except (FileNotFoundError, ValueError) as exc:
                issues.append(ContractIssue(validator="source_exists", severity="error", message=f"{role} 读取失败：{exc}"))
                continue
            payload[role] = summary
            if entry.content_hash and entry.content_hash != summary["content_hash"]:
                stale.append({"node": role, "ref": entry.ref})

        external_members: dict[str, ActionMember | None] = {}
        reference_members: dict[str, ActionMember | None] = {}

        def _load_ref(ref: str) -> ActionMember | None:
            if ref in external_members:
                return external_members[ref]
            if ref in reference_members:
                return reference_members[ref]
            try:
                member = self.sources.load_action_node(ref)
            except (FileNotFoundError, ValueError):
                member = None
            if member is not None:
                payload["references"][ref] = member.summary()
            return member

        for frame in contract.frames:
            if frame.source and not frame.is_custom:
                if group is None or group.find_member(frame.source) is None:
                    if frame.source not in external_members:
                        external_members[frame.source] = _load_ref(frame.source)
            for ref in frame.inspired_by:
                if ref not in reference_members:
                    reference_members[ref] = _load_ref(ref)
        return {
            "payload": payload,
            "group": group,
            "issues": issues,
            "stale": stale,
            "reference_members": reference_members,
            "external_members": external_members,
        }

    def check(self, contract_id: str) -> dict[str, Any]:
        detail = self.detail(contract_id)
        if "parse_error" in detail:
            return {"id": contract_id, "ok": False, "issues": [{"validator": "frame_structure", "severity": "error", "message": detail["parse_error"]}]}
        return {
            "id": contract_id,
            "ok": detail["issue_counts"]["error"] == 0,
            "status": detail["request"]["status"],
            "frame_count": len(detail["frames"]),
            "issue_counts": detail["issue_counts"],
            "coverage": _compact_coverage(detail.get("coverage")),
            "stale": detail["stale"],
            "tokens": _compact_tokens(detail["frames"]),
            "issues": detail["issues"],
        }

    def show(
        self,
        contract_id: str,
        *,
        frames: str | None = None,
        summary: bool = False,
        frames_only: bool = False,
    ) -> dict[str, Any]:
        """frames：只列这些帧（`f01-f30`、`f01,f05`）；summary：每帧只给标题、来源、角色和 token 数，不给提示词；frames_only：只返回帧列表。"""
        detail = self.detail(contract_id)
        if "parse_error" in detail:
            return detail
        selected = select_frames(detail["frames"], frames)
        if summary:
            items = [_frame_summary(frame) for frame in selected]
        else:
            items = [
                {key: frame[key] for key in ("id", "title", "source", "inspired_by", "characters", "size", "prompts", "notes")}
                for frame in selected
            ]
        if frames_only:
            return {
                "id": contract_id,
                "frame_count": len(detail["frames"]),
                "frames": items,
            }
        return {
            "id": contract_id,
            "path": detail["file"]["path"],
            "request": detail["request"],
            "preamble": detail["preamble"],
            "format": detail["profile"],
            "frame_count": len(detail["frames"]),
            "frames": items,
            "issue_counts": detail["issue_counts"],
        }

    def context(
        self,
        contract_id: str,
        *,
        member: int | None = None,
        members: str | None = None,
        summary: bool = False,
    ) -> dict[str, Any]:
        """members：只取这些成员（`1-20`、`3,5,8-10`，从 1 开始）；summary：成员只给序号、标题、ref 和分类，不给提示词。"""
        detail = self.detail(contract_id)
        if "parse_error" in detail:
            raise ValueError(detail["parse_error"])
        sources = detail["sources"]
        group = sources.get("action_group")
        if group:
            group = _shape_action_group(group, member=member, members=members, summary=summary)
        return {
            "id": contract_id,
            "target_format": detail["request"]["target_format"],
            "requirements": detail["request"]["requirements"],
            "preamble": detail["preamble"],
            "options": detail["request"]["options"],
            "characters": sources["characters"],
            "action_group": group,
            "clothing": sources.get("clothing"),
            "background": sources.get("background"),
        }

    def prompt(self, contract_id: str, kind: str) -> dict[str, Any]:
        detail = self.detail(contract_id)
        if "parse_error" in detail:
            raise ValueError(detail["parse_error"])
        profile = self.profiles.get(detail["request"]["target_format"])
        if kind == "standalone":
            text = render_standalone_prompt(detail, profile)
        elif kind == "tools":
            text = render_tools_prompt(
                detail,
                profile,
                contract_path=detail["file"]["path"],
                cli=self.cli,
                config_arg=self.config_arg + self.root_arg,
                skill_path=str(self.project_root / SKILL_PATH),
                project_root=str(self.project_root),
            )
        else:
            raise ValueError("kind 只能是 tools 或 standalone")
        return {"id": contract_id, "kind": kind, "text": text}

    # ---- 写回 ----

    def import_frames(self, contract_id: str, raw: str, *, expected_hash: str | None = None) -> dict[str, Any]:
        file = self.store.read(contract_id)
        text = self._import_text(file.text, raw)
        self.store.write(contract_id, text, expected_hash=expected_hash or file.hash)
        return self.detail(contract_id)

    @staticmethod
    def _import_text(original: str, raw: str) -> str:
        body, extra = extract_import_frames(raw)
        incoming = parse_contract(f"---\nid: probe\n---\n\n{body}\n")
        contract = parse_contract(original)
        # 旧式仅帧导入更新帧正文，保留已有计划；携带计划时一并替换。
        if not incoming.preamble and contract.preamble:
            body = f"{contract.preamble}\n\n{body}"
        text = replace_body(original, body)
        fields: dict[str, str] = {"status": "done"}
        for key in ("title", "author"):
            if extra.get(key) and not getattr(contract.request, key):
                fields[key] = extra[key]
        text = set_front_matter_fields(text, fields)
        return text

    def preview_import(self, contract_id: str, raw: str, expected_hash: str):
        file = self.store.read(contract_id)
        if file.hash != expected_hash:
            raise ContractConflictError(contract_id, file.hash)
        updated = self._import_text(file.text, raw)

        def sections(text):
            frames = parse_contract(text).frames
            lines = text.splitlines(keepends=True)
            parts = {"契约信息与计划": "".join(lines[:frames[0].start_line]) if frames else text}
            parts.update((frame.id, "".join(lines[frame.start_line:frame.end_line])) for frame in frames)
            return parts

        before, after = sections(file.text), sections(updated)
        changes = [{"label": key, "before": before.get(key, ""), "after": after.get(key, "")}
                   for key in dict.fromkeys([*before, *after]) if before.get(key) != after.get(key)]
        if list(before) != list(after):
            changes.append({"label": "帧顺序", "before": " → ".join(list(before)[1:]),
                            "after": " → ".join(list(after)[1:])})
        return {"changes": changes}

    def save_requirements(self, contract_id: str, requirements: str, *, expected_hash: str) -> dict[str, Any]:
        file = self.store.read(contract_id)
        if file.hash != expected_hash:
            raise ContractConflictError(contract_id, file.hash)
        text = replace_requirements(file.text, requirements)
        parse_contract(text)
        self.store.write(contract_id, text, expected_hash=expected_hash)
        return self.detail(contract_id)

    def save_frame(self, contract_id: str, frame_id: str, prompts: dict[str, str], *, expected_hash: str) -> dict[str, Any]:
        file = self.store.read(contract_id)
        if file.hash != expected_hash:
            raise ContractConflictError(contract_id, file.hash)
        text = replace_frame_prompts(file.text, frame_id, prompts)
        self.store.write(contract_id, text, expected_hash=expected_hash)
        return self.detail(contract_id)

    def set_frame(
        self,
        contract_id: str,
        frame_id: str,
        prompts: dict[str, str],
        *,
        expected_hash: str | None = None,
    ) -> dict[str, Any]:
        if not prompts:
            raise ValueError("至少需要提供一个要修改的代码块")
        for key, value in prompts.items():
            if not isinstance(key, str) or not key.strip():
                raise ValueError("代码块名称必须是非空字符串")
            if not isinstance(value, str):
                raise ValueError(f"代码块 {key} 的内容必须是字符串")
        file = self.store.read(contract_id)
        if expected_hash and file.hash != expected_hash:
            raise ContractConflictError(contract_id, file.hash)
        text = replace_frame_prompts(file.text, frame_id, prompts)
        self.store.write(contract_id, text, expected_hash=expected_hash or file.hash)
        detail = self.detail(contract_id)
        frame = next(item for item in detail["frames"] if item["id"] == frame_id)
        frame_issues = [issue for issue in detail["issues"] if issue.get("frame_id") == frame_id]
        return {
            "id": contract_id,
            "frame_id": frame_id,
            "updated_blocks": list(prompts),
            "file_hash": detail["file"]["hash"],
            "frame": {
                key: frame[key]
                for key in ("id", "title", "source", "inspired_by", "characters", "size", "prompts", "notes", "prompt_hash", "token_usage")
            },
            "frame_issues": frame_issues,
            "issue_counts": detail["issue_counts"],
        }

    def set_fields(self, contract_id: str, fields: dict[str, str], *, expected_hash: str | None = None) -> dict[str, Any]:
        allowed = {"status", "title", "author"}
        unknown = set(fields) - allowed
        if unknown:
            raise ValueError(f"只能修改 {', '.join(sorted(allowed))}")
        if "status" in fields and fields["status"] not in {"pending", "done"}:
            raise ValueError("status 只能是 pending 或 done")
        file = self.store.read(contract_id)
        text = set_front_matter_fields(file.text, fields)
        self.store.write(contract_id, text, expected_hash=expected_hash or file.hash)
        return self.detail(contract_id)

    # ---- 出图结果与采用 ----

    def results(self, contract_id: str, detail: dict[str, Any] | None = None) -> dict[str, Any]:
        history = self.store.history or self._result_history
        recovered = history.restored_versions(contract_id) if history else {}
        def matching_hashes(frame_id, digest, prompts, size):
            hashes = {digest}
            if prompts.keys() <= {"positive", "negative"}:
                key = (frame_id, prompts.get("positive", ""), prompts.get("negative", ""), size or "portrait")
                hashes.update(recovered.get(key, ()))
            return hashes

        if detail is None:
            file = self.store.read(contract_id)
            try:
                contract = parse_contract(file.text)
            except (ContractParseError, ValueError):
                versions = {}
            else:
                order = list(contract.request.nodes.characters)
                versions = {f.id: matching_hashes(f.id, _frame_hash(f, order), f.prompts(), f.size)
                            for f in contract.frames}
        else:
            versions = {f["id"]: matching_hashes(f["id"], f["prompt_hash"], f.get("prompts", {}), f.get("size"))
                        for f in detail.get("frames", [])}
        picks = self.picks(contract_id)
        frames: dict[str, list[dict[str, Any]]] = {}
        for image in self._contract_images(contract_id):
            image.pop("prompts", None)
            frame_id = image["frame_id"]
            image["current"] = image.get("prompt_hash") in versions.get(frame_id, ())
            image["picked"] = image["path"] in picks.get(frame_id, [])
            frames.setdefault(frame_id, []).append(image)
        for images in frames.values():
            images.sort(key=lambda item: item["created_at"], reverse=True)
        return {"id": contract_id, "frames": frames, "picks": picks}

    def image_prompt_snapshot(self, contract_id: str, frame_id: str, run: str, path: str, digest: str):
        self.store.path_for(contract_id)
        image = next((item for item in self._contract_images(contract_id)
                      if item["frame_id"] == frame_id and item["path"] == path
                      and item["run"] == run and item.get("prompt_hash") == digest), None)
        if image is None:
            raise KeyError("找不到所选图片的帧版本，请刷新结果")
        if image.get("prompts"):
            return image["prompts"]
        if self.store.history:
            for text in self.store.history.revisions(contract_id):
                try:
                    contract = parse_contract(text)
                except ValueError:
                    continue
                frame = contract.frame(frame_id)
                if frame and _frame_hash(frame, list(contract.request.nodes.characters)) == digest:
                    return frame.prompts()
        return None

    def _result_roots(self) -> list[Path]:
        if self.output_dir is None:
            return []
        return [self.output_dir, self.output_dir / "compares"]

    def _contract_images(self, contract_id: str) -> list[dict[str, Any]]:
        if self.output_dir is None or not self.output_dir.is_dir():
            return []
        cache_path = self.output_dir / ".web" / "contract-images-v1.json"
        with self._scan_lock:
            if self._disk_index is None:
                try:
                    cached = json.loads(cache_path.read_text(encoding="utf-8"))
                    self._disk_index = cached if isinstance(cached, dict) else {}
                except (OSError, ValueError):
                    self._disk_index = {}
            updated: dict = {}
            images = self._scan_images(contract_id, self._disk_index, updated)
            if updated != self._disk_index:
                self._write_image_index(cache_path, updated)
                self._disk_index = updated
            return images

    @staticmethod
    def _write_image_index(path: Path, index: dict) -> None:
        temporary = None
        try:
            path.parent.mkdir(exist_ok=True)
            with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as stream:
                temporary = Path(stream.name)
                json.dump(index, stream, ensure_ascii=False, separators=(",", ":"))
            temporary.replace(path)
        except OSError:
            # Read-only output directories can still serve results.
            pass
        finally:
            if temporary:
                temporary.unlink(missing_ok=True)

    def _scan_images(self, contract_id: str, cached: dict, updated: dict) -> list[dict[str, Any]]:
        images: list[dict[str, Any]] = []
        for root in self._result_roots():
            if not root.is_dir():
                continue
            for run in root.iterdir():
                if not run.name.startswith(RESULT_DIR_PREFIX) or not run.is_dir():
                    continue
                for path, stat in self._result_files(run):
                    if path.name.lower() == REUSE_MANIFEST.lower():
                        try:
                            reused = json.loads(path.read_text(encoding="utf-8"))
                            trace = reused.get("contract") or {}
                            if trace.get("id") != contract_id or not trace.get("frame_id"):
                                continue
                            for image in reused.get("images") or []:
                                path = Path(image["path"])
                                if path.is_file():
                                    original = self._png_contract_info(path) or {}
                                    images.append({
                                        "path": str(path.resolve()), "run": run.name,
                                        "frame_id": str(trace["frame_id"]), "prompt_hash": trace.get("prompt_hash"),
                                        "prompts": trace.get("prompts"),
                                        "artist": trace.get("artist"), "seed": original.get("seed"),
                                        "created_at": reused["created_at"], "reused": True,
                                    })
                        except (OSError, ValueError, KeyError, TypeError, AttributeError):
                            continue
                        continue
                    key = str(path)
                    row = cached.get(key)
                    if (isinstance(row, list) and len(row) == 3 and row[0] == stat.st_mtime_ns
                            and row[1] == stat.st_size and isinstance(row[2], dict)):
                        info = row[2]
                    else:
                        info = self._png_contract_info(path, stat)
                        if not info:
                            continue
                        row = [stat.st_mtime_ns, stat.st_size, info]
                    updated[key] = row
                    if info.get("id") != contract_id or not info.get("frame_id"):
                        continue
                    images.append(
                        {
                            "path": str(path.resolve()),
                            "run": run.name,
                            "frame_id": str(info["frame_id"]),
                            "prompt_hash": info.get("prompt_hash"),
                            "prompts": info.get("prompts"),
                            "artist": info.get("artist"),
                            "seed": info.get("seed"),
                            "created_at": stat.st_mtime,
                        }
                    )
        return images

    @staticmethod
    def _result_files(directory: Path):
        try:
            with os.scandir(directory) as entries:
                for entry in entries:
                    if entry.is_dir(follow_symlinks=False):
                        yield from ContractService._result_files(Path(entry.path))
                    elif entry.name.lower().endswith(".png") or entry.name.lower() == REUSE_MANIFEST.lower():
                        try:
                            yield Path(entry.path), entry.stat()
                        except FileNotFoundError:
                            continue
        except FileNotFoundError:
            return

    def _png_contract_info(self, path: Path, stat: os.stat_result | None = None) -> dict | None:
        try:
            stat = stat or path.stat()
        except OSError:
            return None
        key = (str(path), stat.st_mtime_ns, stat.st_size)
        with self._png_lock:
            if key in self._png_cache:
                return self._png_cache[key]
        info: dict | None = None
        try:
            chunks = read_png_text_chunks(path)
            core = json.loads(chunks.get(PNG_INFO_KEY) or "{}")
            contract = core.get("contract") if isinstance(core, dict) else None
            if isinstance(contract, dict):
                info = dict(contract)
                seed = _png_seed(chunks)
                if seed is not None:
                    info.setdefault("seed", seed)
        except (OSError, ValueError):
            info = None
        with self._png_lock:
            self._png_cache[key] = info
        return info

    def _picks_path(self, contract_id: str) -> Path:
        if self.output_dir is None:
            raise ValueError("没有配置出图目录，无法记录采用")
        self.store.path_for(contract_id)  # 校验 id
        return self.output_dir / PICKS_DIR / f"{contract_id}.json"

    def picks(self, contract_id: str) -> dict[str, list[str]]:
        try:
            path = self._picks_path(contract_id)
        except ValueError:
            return {}
        if not path.is_file():
            return {}
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        if not isinstance(data, dict):
            return {}
        return {str(k): [str(p) for p in v] for k, v in data.items() if isinstance(v, list)}

    def update_picks(self, contract_id: str, frame_id: str, *, add: list[str] = (), remove: list[str] = ()) -> dict[str, list[str]]:
        self.store.read(contract_id)
        path = self._picks_path(contract_id)
        picks = self.picks(contract_id)
        current = [item for item in picks.get(frame_id, []) if item not in set(remove)]
        for item in add:
            if item not in current:
                current.append(item)
        if current:
            picks[frame_id] = current
        else:
            picks.pop(frame_id, None)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(picks, ensure_ascii=False, indent=2), encoding="utf-8")
        return picks


def render_new_contract(
    *,
    contract_id: str,
    created_at: str,
    target_format: str,
    characters: dict[str, dict[str, str]],
    action_group: dict[str, str] | None,
    clothing: dict[str, str] | None,
    background: dict[str, str] | None,
    requirements: str,
    options: dict[str, Any],
) -> str:
    def entry(value: dict[str, str] | None) -> str:
        if not value:
            return "null"
        return "{ ref: %s, content_hash: %s }" % (_q(value["ref"]), _q(value.get("content_hash") or ""))

    lines = [
        "---",
        f"schema: {CONTRACT_SCHEMA}",
        f"id: {contract_id}",
        'title: ""                          # Agent 选填：简短中文标题',
        "status: pending                    # Agent 写完并自检通过后改为 done",
        f"created_at: {_q(created_at)}",
        f"target_format: {target_format}",
        "nodes:",
        "  characters:",
        *[f"    {key}: {entry(value)}" for key, value in characters.items()],
        f"  action_group: {entry(action_group)}",
        f"  clothing: {entry(clothing)}",
        f"  background: {entry(background)}",
    ]
    text = requirements.replace("\r\n", "\n").strip()
    if not text:
        lines.append('requirements: ""')
    elif text[0].isspace():
        lines.append(f"requirements: {_q(text)}")
    else:
        lines.append("requirements: |")
        lines.extend(f"  {line}" if line.strip() else "" for line in text.split("\n"))
    lines.extend(
        [
            "options: { keep_order: %s, allow_new_frames: %s, max_new_frames: %d }"
            % (_b(options["keep_order"]), _b(options["allow_new_frames"]), options["max_new_frames"]),
            'author: ""                         # Agent 选填',
            "---",
            "",
            "<!-- 在下面按帧书写：每帧以「## f01 标题」开头，格式见 compose-contract-author Skill。 -->",
            "",
        ]
    )
    return "\n".join(lines)


def _q(value: str) -> str:
    return json.dumps(str(value), ensure_ascii=False)


def _b(value: bool) -> str:
    return "true" if value else "false"


def _compact_tokens(frames: list[dict[str, Any]]) -> dict[str, Any] | None:
    """每帧正向 token 用量，供 Agent 自检：{"limit", "exact", "frames": {"F01": 123, ...}}。"""
    usages = [(frame["id"], frame.get("token_usage")) for frame in frames]
    usages = [(frame_id, usage) for frame_id, usage in usages if usage]
    if not usages:
        return None
    first = usages[0][1]
    return {
        "tokenizer": first["tokenizer"],
        "limit": first["limit"],
        "shared_with_characters": first["shared"],
        "exact": all(usage["exact"] for _, usage in usages),
        "frames": {frame_id: usage["total"] for frame_id, usage in usages},
    }


def _issue_counts(issues: list[ContractIssue]) -> dict[str, int]:
    counts = {"error": 0, "warn": 0, "info": 0}
    for issue in issues:
        counts[issue.severity] += 1
    return counts


def _compact_coverage(coverage: dict | None) -> dict | None:
    if not coverage:
        return None
    result = {
        "total": coverage["total"],
        "used": len(coverage["used"]),
        "missing": [f"#{m['index']} {m['title']}" for m in coverage["missing"]],
        "custom_frames": coverage["custom_frames"],
    }
    if coverage.get("external_frames"):
        result["external_frames"] = coverage["external_frames"]
    return result


def _sanitize_slug(raw: object) -> str:
    text = str(raw or "").strip()
    if not text:
        return ""
    cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "_", text)
    cleaned = re.sub(r"\s+", "_", cleaned).strip("._")
    return cleaned


def _shape_action_group(
    group: dict[str, Any],
    *,
    member: int | None = None,
    members: str | None = None,
    summary: bool = False,
) -> dict[str, Any]:
    if member is not None or members:
        wanted = {member} if member is not None else select_indexes(members, group["member_count"])
        picked = [item for item in group["members"] if item["index"] in wanted]
        if not picked:
            raise ValueError(f"动作组没有第 {members or member} 个成员（共 {group['member_count']} 个）")
        group = {**group, "members": picked}
    shape = _member_summary if summary else _member_for_agent
    return {**group, "members": [shape(item) for item in group["members"]]}


def _frame_summary(frame: dict[str, Any]) -> dict[str, Any]:
    usage = frame.get("token_usage") or {}
    item = {key: frame[key] for key in ("id", "title", "source", "member_index", "characters", "size") if frame.get(key) not in (None, "", [])}
    if usage:
        item["tokens"] = usage.get("total")
    if frame.get("character_prompts"):
        item["character_blocks"] = [block["id"] for block in frame["character_prompts"]]
    return item


def _member_summary(member: dict[str, Any]) -> dict[str, Any]:
    return {
        key: member[key]
        for key in ("index", "title", "ref", "classify", "character_scope", "clothing_state")
        if member.get(key) not in (None, "", {}, [])
    }


def _member_for_agent(member: dict[str, Any]) -> dict[str, Any]:
    return {
        key: member[key]
        for key in ("index", "title", "ref", "positive", "negative", "source_file", "classify", "character_scope", "clothing_state")
        if member.get(key) not in (None, "", {}, [])
    }


def _node_refs(summary: dict) -> set[str]:
    nodes = summary.get("nodes") or {}
    refs = set((nodes.get("characters") or {}).values())
    for key in ("action_group", "clothing", "background"):
        if nodes.get(key):
            refs.add(nodes[key])
    return refs


def _png_seed(chunks: dict[str, str]) -> int | None:
    comment = chunks.get("Comment")
    if comment:
        try:
            seed = json.loads(comment).get("seed")
            return int(seed) if seed is not None else None
        except (ValueError, TypeError, AttributeError):
            return None
    return None
