"""契约服务：把存储、来源节点、格式 profile、校验器和要求 prompt 组合成 CLI / Web 用的接口。"""

from __future__ import annotations

import hashlib
import json
import os
import re
import stat as stat_flags
import tempfile
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any

from tags_machine_core.services.generation_reuse import REUSE_MANIFEST
from tags_machine_core.verification.image_params import read_png_text_chunks

from . import links
from .history import ContractHistory
from .models import CONTRACT_SCHEMA, ContractIssue, ParsedContract, ParsedFrame
from .parser import (
    ContractParseError,
    extract_import_frames,
    parse_contract,
    replace_body,
    replace_frame_prompts,
    replace_header_value,
    replace_many_frame_prompts,
    replace_requirements,
    set_frames_locked,
    set_front_matter_fields,
    splice_frames,
    split_front_matter,
)
from .profiles import FormatProfile, load_format_profiles
from .prompts import render_standalone_prompt, render_tools_prompt
from .selection import select_frames, select_indexes
from .sources import ActionGroup, ActionMember, ContractSources
from .store import ContractConflictError, ContractFile, ContractStore, contract_summary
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
    """按帧头顺序提交有正向块的角色，未列出的依次按顶层节点、正向块出现顺序补齐。"""
    ids = dict.fromkeys(block.character for block in frame.blocks if block.character and block.kind == "positive")
    ordered = dict.fromkeys([*frame.characters, *character_order, *ids])
    convert = profile.prompt_for_submit if profile else (lambda text: text)
    result = []
    for cid in ordered:
        if cid not in ids:
            continue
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
        contract_id, text = self._new_contract(payload)
        self.store.write(contract_id, text, create=True)
        return self.detail(contract_id)

    def _new_contract(self, payload: dict[str, Any]) -> tuple[str, str]:
        refs = payload.get("action_groups")
        if refs is None:
            group_ref = str(payload.get("action_group") or "").strip()
            refs = [group_ref] if group_ref else []
        elif not isinstance(refs, list) or any(not isinstance(ref, str) or not ref.strip() for ref in refs):
            raise ValueError("action_groups 必须是动作组 ref 列表")
        groups = []
        seen = set()
        for ref in refs:
            group = self.sources.load_action_group(ref)
            if group.path in seen:
                continue
            if not group.members:
                raise ValueError(f"动作组 {group.name} 里没有动作节点（子目录里要有 meta.yaml / node.yaml / tags.txt）")
            seen.add(group.path)
            groups.append(group)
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
        suffix = slug or (groups[0].name if groups else "custom")
        contract_id = self.store.unique_id(f"{now:%Y%m%d-%H%M}_{suffix}")
        text = render_new_contract(
            contract_id=contract_id,
            created_at=now.isoformat(timespec="seconds"),
            target_format=target_format,
            characters=characters,
            action_groups=[{"ref": group.ref, "content_hash": group.content_hash()} for group in groups],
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
        return contract_id, text

    def clone(self, contract_id: str, overrides: dict[str, Any] | None = None, *, with_frames: bool = False,
              expected_hash: str | None = None) -> dict[str, Any]:
        """基于已有契约新建（§9「基于此契约新建」）：复制请求部分，来源 hash 重新计算；
        overrides 可替换 requirements、target_format、options 和各节点；with_frames 时连帧内容一起复制。"""
        file = self.store.read(contract_id)
        if expected_hash is not None and file.hash != expected_hash:
            raise ContractConflictError(contract_id, file.hash)
        contract = parse_contract(file.text)
        request = contract.request
        nodes = request.nodes
        payload: dict[str, Any] = {
            "action_groups": [entry.ref for entry in nodes.ordered_groups],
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
            elif key == "action_group":
                payload["action_groups"] = [value] if value else []
            else:
                payload[key] = value
        target, text = self._new_contract(payload)
        if payload.get("title"):
            text = replace_header_value(text, "title", str(payload["title"]).strip())
        if not with_frames:
            self.store.write(target, text, create=True)
            return self.detail(target)
        _, lines, body_start = split_front_matter(file.text)
        text = replace_body(text, "\n".join(lines[body_start:]))
        return self._save_derivation(file, target, text, [frame.id for frame in contract.frames])

    def link_history(self, target: str, source: str, frame_ids: list[str], *, expected_hash: str,
                     source_hash: str, dry_run: bool = False) -> dict[str, Any]:
        """为已存在的子契约补关联。只接受两边共有的原帧号。"""
        if target == source or not frame_ids:
            raise ValueError("请指定不同的来源契约和沿用的帧号")
        current, parent = self.store.read(target), self.store.read(source)
        for file, expected in ((current, expected_hash), (parent, source_hash)):
            if file.hash != expected:
                raise ContractConflictError(file.id, file.hash)
        if getattr(parse_contract(current.text).request, "derived_from", None):
            raise ValueError("目标契约已有派生来源")
        seen = {target}
        ancestor = parent
        while True:
            if ancestor.id in seen:
                raise ValueError("不能循环关联契约")
            seen.add(ancestor.id)
            origin = getattr(parse_contract(ancestor.text).request, "derived_from", None)
            if not origin:
                break
            if not isinstance(origin, dict) or not isinstance(origin.get("contract_id"), str):
                raise ValueError("契约来源格式错误")
            if not self.store.exists(origin["contract_id"]):
                break
            ancestor = self.store.read(origin["contract_id"])
        return self._save_derivation(parent, target, current.text, frame_ids,
                                     expected_hash=expected_hash, dry_run=dry_run)

    def _save_derivation(self, source: ContractFile, target: str, text: str, frame_ids: list[str],
                         *, expected_hash: str | None = None, dry_run: bool = False) -> dict[str, Any]:
        from .review import generation_attempts

        parent = parse_contract(source.text)
        child = parse_contract(text)
        if len(set(frame_ids)) != len(frame_ids):
            raise ValueError("关联帧号不能重复")
        for doc in (parent, child):
            ids = [f.id for f in doc.frames]
            if len(ids) != len(set(ids)) or not set(frame_ids).issubset(ids):
                raise ValueError("只能关联两份契约中都存在且唯一的同号帧")
        results = self.results(source.id)
        if results.get("linked", {}).get("error"):
            raise ValueError("来源契约的关联记录不可读，请先恢复来源清单")
        reset = links.reset_times(parent.request.model_dump())
        attempts = [row for row in generation_attempts(self.output_dir, source.id)
                    if row["at"] >= reset.get(row["frame_id"], 0)]
        manifest, summary = links.capture(source.id, source.hash, target, frame_ids, results, attempts)
        origin = {"contract_id": source.id, "file_hash": source.hash, "title": parent.request.title}
        latest = self.store.read(source.id)
        if latest.hash != source.hash:
            raise ContractConflictError(source.id, latest.hash)
        if dry_run:
            return {"id": target, "derived_from": origin, "linked_summary": summary, "dry_run": True}
        path = links.write(self.output_dir, manifest) if self.output_dir else None
        if path:
            origin["history_id"] = path.stem
        try:
            text = replace_header_value(text, "derived_from", origin)
            parse_contract(text)
            saved = self.store.write(target, text, create=expected_hash is None, expected_hash=expected_hash)
        except Exception:
            # 写入之后的历史记录失败时，不能误删已被新契约引用的清单。
            if path and (not self.store.exists(target) or path.stem not in self.store.read(target).text):
                path.unlink(missing_ok=True)
            raise
        return {**self._detail(saved), "derived_from": origin, "linked_summary": summary}

    # ---- 读取 ----

    def detail(self, contract_id: str) -> dict[str, Any]:
        return self._detail(self.store.read(contract_id))

    def preview(self, contract_id: str, frame_id: str | None = None) -> dict[str, Any]:
        """首屏正文只依赖契约文件。完整校验、节点读取和出图查询各自进行。"""
        contract = parse_contract(self.store.read(contract_id).text)
        start = next((i for i, frame in enumerate(contract.frames) if frame.id == frame_id), 0)
        return {
            "title": contract.request.title,
            "requirements": contract.request.requirements,
            "frame_count": len(contract.frames),
            "frames": [
                {"id": frame.id, "title": frame.title, "positive": frame.positive,
                 **({"stage": frame.stage} if frame.stage else {})}
                for frame in contract.frames[start:start + 2]
            ],
        }

    def _detail(self, file: ContractFile) -> dict[str, Any]:
        contract_id = file.id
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
                    ctx.token_usage,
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
        token_usage: dict[int, dict | None],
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
            "stage": frame.stage,
            "source": frame.source,
            "source_kind": source_kind,
            "is_custom": frame.is_custom,
            "inspired_by": frame.inspired_by,
            "characters": frame.characters,
            "size": frame.size,
            "locked": frame.locked,
            "meta": frame.meta,
            "notes": frame.notes,
            "prompts": prompts,
            "submit": submit,
            # 已按帧的提交顺序排列，并按 profile 处理换行。
            "character_prompts": character_prompts,
            "member_ref": member.ref if member else None,
            "member_index": group_member.index if group_member else None,
            "prompt_hash": _frame_hash(frame, character_order),
            "token_usage": token_usage[id(frame)] if id(frame) in token_usage else frame_token_usage(frame, profile),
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
        groups = []
        for entry in nodes.ordered_groups:
            try:
                group = self.sources.load_action_group(entry.ref)
                if not group.members:
                    raise ValueError(f"{entry.ref} 里没有动作节点")
                groups.append(group)
                if entry.content_hash and entry.content_hash != group.content_hash():
                    stale.append({"node": "action_group", "ref": entry.ref})
            except (FileNotFoundError, ValueError) as exc:
                issues.append(ContractIssue(validator="source_exists", severity="error", message=f"动作组读取失败：{exc}"))
        # Never shift the meaning of #N when an earlier group is missing.
        group = ActionGroup.combine(groups) if len(groups) == len(nodes.ordered_groups) else None
        if group:
            payload["action_group"] = group.summary()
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

        external = dict.fromkeys(frame.source for frame in contract.frames
                                 if frame.source and not frame.is_custom
                                 and (group is None or group.find_member(frame.source) is None))
        references = dict.fromkeys(ref for frame in contract.frames for ref in frame.inspired_by)
        members = self.sources.action_references(list(external | references))
        payload["references"] = {ref: member.summary() for ref, member in members.items() if member}
        return {
            "payload": payload,
            "group": group,
            "issues": issues,
            "stale": stale,
            "reference_members": {ref: members[ref] for ref in references},
            "external_members": {ref: members[ref] for ref in external},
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
        section: str | None = None,
        summary: bool = False,
        frames_only: bool = False,
    ) -> dict[str, Any]:
        """frames：只列这些帧（`f01-f30`、`f01,f05`）；summary：每帧只给标题、来源、角色和 token 数，不给提示词；frames_only：只返回帧列表。"""
        detail = self.detail(contract_id)
        if "parse_error" in detail:
            return detail
        selected = select_frames(detail["frames"], frames, section=section)
        if summary:
            items = [_frame_summary(frame) for frame in selected]
        else:
            items = [
                {key: frame[key] for key in ("id", "title", "stage", "source", "inspired_by", "characters", "size", "prompts", "notes")}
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
            "file_hash": detail["file"]["hash"],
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
    def _reset_shots(text: str, frame_ids: set[str]) -> str:
        if not frame_ids:
            return text
        reset = links.reset_times(split_front_matter(text)[0])
        reset.update(dict.fromkeys(sorted(frame_ids), time.time()))
        return replace_header_value(text, "frame_history_reset", reset)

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
        before = {f.id for f in contract.frames}
        after = {f.id for f in incoming.frames}
        return ContractService._reset_shots(text, before - after)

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

    def save_frame(
        self,
        contract_id: str,
        frame_id: str,
        prompts: dict[str, str],
        *,
        expected_hash: str | None,
        allow_locked: bool = False,
        new_shot: bool = False,
        stage: str | None = None,
    ) -> dict[str, Any]:
        def edit(text: str) -> str:
            updated = replace_frame_prompts(text, frame_id, prompts, allow_locked=allow_locked, stage=stage)
            return self._reset_shots(updated, {frame_id}) if new_shot else updated

        saved = self.store.update(contract_id, edit, expected_hash=expected_hash)
        return self._detail(saved)

    def edit_frames(
        self,
        contract_id: str,
        frame_id: str,
        raw: str,
        *,
        insert: bool,
        expected_hash: str | None = None,
        allow_locked: bool = False,
        new_shot: bool = False,
    ) -> dict[str, Any]:
        changed: list[str] = []

        def edit(text: str) -> str:
            updated, ids = splice_frames(text, frame_id, raw, insert=insert, allow_locked=allow_locked)
            changed.extend(ids)
            return self._reset_shots(updated, set(ids)) if new_shot else updated

        saved = self.store.update(contract_id, edit, expected_hash=expected_hash)
        detail = self._detail(saved)
        return {
            "id": contract_id,
            "file_hash": saved.hash,
            "inserted" if insert else "replaced": changed,
            "frames": [f for f in detail["frames"] if f["id"] in changed],
            "issues": [i for i in detail["issues"] if not i.get("frame_id") or i["frame_id"] in changed],
            "issue_counts": detail["issue_counts"],
        }

    def set_frame(
        self,
        contract_id: str,
        frame_id: str,
        prompts: dict[str, str],
        *,
        expected_hash: str | None = None,
        allow_locked: bool = False,
    ) -> dict[str, Any]:
        if not prompts:
            raise ValueError("至少需要提供一个要修改的代码块")
        for key, value in prompts.items():
            if not isinstance(key, str) or not key.strip():
                raise ValueError("代码块名称必须是非空字符串")
            if not isinstance(value, str):
                raise ValueError(f"代码块 {key} 的内容必须是字符串")
        detail = self.save_frame(
            contract_id, frame_id, prompts, expected_hash=expected_hash, allow_locked=allow_locked,
        )
        frame = next(item for item in detail["frames"] if item["id"] == frame_id)
        frame_issues = [issue for issue in detail["issues"] if issue.get("frame_id") == frame_id]
        return {
            "id": contract_id,
            "frame_id": frame_id,
            "updated_blocks": list(prompts),
            "file_hash": detail["file"]["hash"],
            "frame": {
                key: frame[key]
                for key in ("id", "title", "stage", "source", "inspired_by", "characters", "size", "locked", "prompts", "notes", "prompt_hash", "token_usage")
            },
            "frame_issues": frame_issues,
            "issue_counts": detail["issue_counts"],
        }

    def batch_set_frames(
        self,
        contract_id: str,
        updates: dict[str, dict[str, str]],
        *,
        expected_hash: str | None = None,
        allow_locked: bool = False,
    ) -> dict[str, Any]:
        if not isinstance(updates, dict) or not updates:
            raise ValueError("批量更新 JSON 必须是 {帧id: {代码块名: 文本}} 非空映射")
        saved = self.store.update(
            contract_id,
            lambda text: replace_many_frame_prompts(text, updates, allow_locked=allow_locked),
            expected_hash=expected_hash,
        )
        detail = self._detail(saved)
        target_ids = list(updates)
        target_set = set(target_ids)
        frames_out = [
            {
                key: frame[key]
                for key in ("id", "title", "stage", "source", "inspired_by", "characters", "size", "locked", "prompts", "notes", "prompt_hash", "token_usage")
            }
            for frame in detail["frames"]
            if frame["id"] in target_set
        ]
        frame_issues = [issue for issue in detail["issues"] if issue.get("frame_id") in target_set]
        return {
            "id": contract_id,
            "updated_frames": target_ids,
            "file_hash": detail["file"]["hash"],
            "frames": frames_out,
            "frame_issues": frame_issues,
            "issue_counts": detail["issue_counts"],
        }

    def set_frames_locked(
        self,
        contract_id: str,
        *,
        frames: str | None = None,
        section: str | None = None,
        locked: bool,
        expected_hash: str | None = None,
    ) -> dict[str, Any]:
        if not frames and not section:
            raise ValueError("请通过 --frames 或 --section 指定要锁定/解锁的帧")
        target_ids: list[str] = []

        def edit(text: str) -> str:
            parsed = parse_contract(text)
            selected = select_frames(
                [{"id": f.id} for f in parsed.frames], frames, section=section,
            )
            if not selected:
                raise ValueError("未匹配到任何帧")
            target_ids.clear()
            target_ids.extend(item["id"] for item in selected)
            return set_frames_locked(text, target_ids, locked)

        saved = self.store.update(contract_id, edit, expected_hash=expected_hash)
        return {
            "id": contract_id,
            "action": "locked" if locked else "unlocked",
            "frames": target_ids,
            "file_hash": saved.hash,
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

    def results(self, contract_id: str, detail: dict[str, Any] | None = None, *,
                _with_prompts: bool = False) -> dict[str, Any]:
        history = self.store.history or self._result_history
        recovered = None

        def matching_hashes(frame_id, digest, prompts, size):
            nonlocal recovered
            hashes = {digest}
            # 分角色提示词不走旧版提交词匹配，无需为它们读取历次修订。
            if history and prompts.keys() <= {"positive", "negative"}:
                if recovered is None:
                    recovered = history.restored_versions(contract_id)
                key = history.version_key(frame_id, prompts.get("positive", ""), prompts.get("negative", ""), size)
                hashes.update(recovered.get(key, ()))
            return hashes

        request = {}
        if detail is None:
            file = self.store.read(contract_id)
            try:
                contract = parse_contract(file.text)
            except (ContractParseError, ValueError):
                versions = {}
            else:
                request = contract.request.model_dump()
                order = list(contract.request.nodes.characters)
                versions = {f.id: matching_hashes(f.id, _frame_hash(f, order), f.prompts(), f.size)
                            for f in contract.frames}
        else:
            request = detail.get("request", {})
            versions = {f["id"]: matching_hashes(f["id"], f["prompt_hash"], f.get("prompts", {}), f.get("size"))
                        for f in detail.get("frames", [])}
        picks = self.picks(contract_id)
        # Agent 保存的 Windows 路径可能用 /，磁盘索引使用反斜杠。
        picked_paths = {fid: {Path(path) for path in paths} for fid, paths in picks.items()}
        frames: dict[str, list[dict[str, Any]]] = {}
        result = {"id": contract_id, "frames": frames, "picks": picks}
        linked_frames: dict[str, list[dict[str, Any]]] = {}
        owners = {contract_id}
        snapshots = {}
        reset = links.reset_times(request)
        origin = request.get("derived_from")
        if isinstance(origin, dict):
            linked = {"frames": linked_frames, "attempts": [], "source": origin}
            result["linked"] = linked
            try:
                data = links.read(self.output_dir, contract_id, origin)
                snapshots = {k: v for k, v in data["frames"].items() if k in versions and k not in reset}
                owners.update(record["owner"] for records in snapshots.values() for record in records.values())
                linked["attempts"] = [event for event in data["attempts"]
                                      if event["frame_id"] in versions and event["frame_id"] not in reset]
                linked["captured_at"] = data["captured_at"]
                linked["source_available"] = self.store.exists(origin["contract_id"])
            except (OSError, ValueError, TypeError, KeyError):
                linked["error"] = "此设备的关联记录缺失或不可读，本契约的结果不受影响。"
        for image in self._contract_images(owners):
            if not _with_prompts:
                image.pop("prompts", None)
            frame_id = image["frame_id"]
            owner = image.pop("owner")
            if owner != contract_id:
                entry = snapshots.get(frame_id, {}).get(image["record_id"])
                if not entry or entry["owner"] != owner:
                    continue
                image.update(source_contract_id=owner, source_picked=bool(entry.get("picked")))
            elif image["created_at"] < reset.get(frame_id, 0):
                continue
            image["current"] = image.get("prompt_hash") in versions.get(frame_id, ())
            image["picked"] = Path(image["path"]) in picked_paths.get(frame_id, ())
            target = frames if owner == contract_id else linked_frames
            target.setdefault(frame_id, []).append(image)
        for images in (*frames.values(), *linked_frames.values()):
            images.sort(key=lambda item: item["created_at"], reverse=True)
        if "linked" in result:
            counts = links.summary(linked_frames, frames)
            result["linked"].update(counts=counts, missing=max(0, sum(map(len, snapshots.values())) - counts["records"]))
        return result

    def prompt_record(self, contract_id: str, frame_id: str, run: str, path: str, digest: str, record_id: str = ""):
        results = self.results(contract_id, _with_prompts=True)
        if record_id:
            candidates = results.get("linked", {}).get("frames", {}).get(frame_id, [])
            image = next((item for item in candidates if item["record_id"] == record_id), None)
        else:
            image = next((item for item in results["frames"].get(frame_id, [])
                          if item["path"] == path and item["run"] == run and item.get("prompt_hash") == digest), None)
        if image is None:
            raise KeyError("找不到所选图片的帧版本，请刷新结果")
        return image

    def image_prompt_snapshot(self, contract_id: str, frame_id: str, run: str, path: str, digest: str):
        image = self.prompt_record(contract_id, frame_id, run, path, digest)
        return self.record_prompts(contract_id, image)

    def record_prompts(self, contract_id: str, image: dict):
        if image.get("prompts"):
            return image["prompts"]
        owner = image.get("source_contract_id", contract_id)
        if self.store.history:
            for text in self.store.history.revisions(owner):
                try:
                    contract = parse_contract(text)
                except ValueError:
                    continue
                frame = contract.frame(image["frame_id"])
                if frame and _frame_hash(frame, list(contract.request.nodes.characters)) == image.get("prompt_hash"):
                    return frame.prompts()
        return None

    def _result_roots(self) -> list[Path]:
        if self.output_dir is None:
            return []
        return [self.output_dir, self.output_dir / "compares"]

    def _contract_images(self, owners: set[str]) -> list[dict[str, Any]]:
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
            images = self._scan_images(owners, self._disk_index, updated)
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

    def _scan_images(self, owners: set[str], cached: dict, updated: dict) -> list[dict[str, Any]]:
        images: list[dict[str, Any]] = []
        output = self.output_dir.resolve()

        def add(owner, path, stat, image):
            image["path"] = str(path)
            image["owner"] = owner
            image["record_id"] = links.image_id(owner, image, path.relative_to(output).as_posix(), stat)
            images.append(image)

        def read_metadata(path, stat):
            key = str(path)
            row = updated.get(key) or cached.get(key)
            if (isinstance(row, list) and len(row) == 3 and row[0] == stat.st_mtime_ns
                    and row[1] == stat.st_size and isinstance(row[2], dict)):
                return row[2]
            return self._png_contract_info(path, stat)

        for root in self._result_roots():
            root = root.resolve()
            if not root.is_relative_to(output) or not root.is_dir():
                continue
            with os.scandir(root) as entries:
                runs = [Path(entry.path) for entry in entries if entry.name.startswith(RESULT_DIR_PREFIX)
                        and entry.is_dir(follow_symlinks=False) and not self._redirected(entry)]
            for run in runs:
                for path, stat in self._result_files(run):
                    if path.name.lower() == REUSE_MANIFEST.lower():
                        try:
                            reused = json.loads(path.read_text(encoding="utf-8"))
                            trace = reused.get("contract") or {}
                            if trace.get("id") not in owners or not trace.get("frame_id"):
                                continue
                            for image in reused.get("images") or []:
                                path = Path(image["path"]).resolve()
                                if path.is_relative_to(output) and path.is_file():
                                    original_stat = path.stat()
                                    original = read_metadata(path, original_stat) or {}
                                    add(trace["id"], path, original_stat, {
                                        "run": run.name,
                                        "frame_id": str(trace["frame_id"]), "prompt_hash": trace.get("prompt_hash"),
                                        "prompts": trace.get("prompts"),
                                        "artist": trace.get("artist"), "seed": original.get("seed"),
                                        "created_at": reused["created_at"], "reused": True,
                                    })
                        except (OSError, ValueError, KeyError, TypeError, AttributeError, RuntimeError):
                            continue
                        continue
                    info = read_metadata(path, stat)
                    if not info:
                        continue
                    updated[str(path)] = [stat.st_mtime_ns, stat.st_size, info]
                    if not isinstance(info.get("id"), str) or info["id"] not in owners or not info.get("frame_id"):
                        continue
                    add(info["id"], path, stat,
                        {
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
    def _redirected(entry: os.DirEntry) -> bool:
        # 扫描根已解析。排除目录联接和符号链接，避免逐张打开原图才能确认路径。
        return entry.is_symlink() or (os.name == "nt" and bool(
            entry.stat(follow_symlinks=False).st_file_attributes & stat_flags.FILE_ATTRIBUTE_REPARSE_POINT
        ))

    @staticmethod
    def _result_files(directory: Path):
        try:
            with os.scandir(directory) as entries:
                for entry in entries:
                    if ContractService._redirected(entry):
                        continue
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
        removed = {Path(item) for item in remove}
        current = [item for item in picks.get(frame_id, []) if Path(item) not in removed]
        seen = {Path(item) for item in current}
        for item in add:
            if Path(item) not in seen:
                current.append(item)
                seen.add(Path(item))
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
    action_groups: list[dict[str, str]],
    clothing: dict[str, str] | None,
    background: dict[str, str] | None,
    requirements: str,
    options: dict[str, Any],
) -> str:
    def entry(value: dict[str, str] | None) -> str:
        if not value:
            return "null"
        return "{ ref: %s, content_hash: %s }" % (_q(value["ref"]), _q(value.get("content_hash") or ""))

    if len(action_groups) > 1:
        group_lines = ["  action_groups:", *[f"    - {entry(group)}" for group in action_groups]]
    else:
        group_lines = [f"  action_group: {entry(action_groups[0] if action_groups else None)}"]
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
        *group_lines,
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
    item = {key: frame[key] for key in ("id", "title", "stage", "source", "member_index", "characters", "size") if frame.get(key) not in (None, "", [])}
    if frame.get("locked"):
        item["locked"] = True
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
    refs.update(nodes.get("action_groups") or [])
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
