import { ChevronDown, ChevronUp, Plus, RefreshCw, Star, X } from "lucide-react";
import { useEffect, useMemo, useRef, useState } from "react";

import { errorMessage } from "../api/client";
import type { NodeSummary } from "../api/types";
import { NodePicker } from "../components/NodePicker";
import { contractsApi } from "./api";
import { readFavoriteContracts, readStored, STORAGE_KEYS, writeStored } from "./persist";
import type { ActionGroupSummary, ContractDetail, ContractSummary, FormatSummary, NodeRefEntry } from "./types";

export type NodeChoice = { ref: string; name: string };

export type ContractDraft = {
  characters: NodeChoice[];
  actionGroups: NodeChoice[];
  clothing: NodeChoice | null;
  background: NodeChoice | null;
  requirements: string;
  targetFormat: string;
  keepOrder: boolean;
  allowNewFrames: boolean;
  maxNewFrames: number;
};

export const EMPTY_DRAFT: ContractDraft = {
  characters: [],
  actionGroups: [],
  clothing: null,
  background: null,
  requirements: "",
  targetFormat: "nai-v4.5",
  keepOrder: true,
  allowNewFrames: true,
  maxNewFrames: 2,
};

export function readContractDraft(): ContractDraft {
  const { actionGroup, ...draft } = readStored<ContractDraft & { actionGroup?: NodeChoice | null }>(
    STORAGE_KEYS.draft, EMPTY_DRAFT,
  );
  if (actionGroup && !draft.actionGroups.length) draft.actionGroups = [actionGroup];
  return draft;
}

export function draftFromContract(detail: ContractDetail): ContractDraft {
  const { request, sources } = detail;
  const choice = (entry: NodeRefEntry | null, source?: { path: string; name: string } | null): NodeChoice | null =>
    entry ? {
      ref: source?.path || entry.ref,
      name: source?.name || entry.ref.replace(/\\/g, "/").replace(/\/+$/, "").split("/").pop() || entry.ref,
    } : null;

  return {
    characters: Object.entries(request.nodes.characters)
      .sort(([a], [b]) => a.localeCompare(b, undefined, { numeric: true }))
      .map(([id, entry]) => choice(entry, sources.characters[id])!),
    actionGroups: request.nodes.action_groups?.length
      ? request.nodes.action_groups.map(entry => choice(entry, sources.action_group?.groups?.find(g => g.ref === entry.ref))!)
      : request.nodes.action_group ? [choice(request.nodes.action_group, sources.action_group)!] : [],
    clothing: choice(request.nodes.clothing, sources.clothing),
    background: choice(request.nodes.background, sources.background),
    requirements: request.requirements,
    targetFormat: request.target_format,
    keepOrder: request.options.keep_order,
    allowNewFrames: request.options.allow_new_frames,
    maxNewFrames: request.options.max_new_frames,
  };
}

type Props = {
  draft: ContractDraft;
  formats: FormatSummary[];
  contracts: ContractSummary[];
  activeId: string | null;
  source: ContractDetail | null;
  creating: boolean;
  onChange(draft: ContractDraft): void;
  onCreate(): void;
  onOpen(id: string): void;
  onImportNew(): void;
  onRefresh(pull: boolean): void;
};

/** 节点 ref 的末段，用来把 Web 的绝对路径和契约里的相对路径对上。 */
function tail(ref: string): string {
  return ref.replace(/\\/g, "/").replace(/\/+$/, "").split("/").slice(-2).join("/");
}

function groupRefs(nodes: ContractSummary["nodes"]): string[] {
  return nodes.action_groups?.length ? nodes.action_groups : nodes.action_group ? [nodes.action_group] : [];
}

function matchLevel(contract: ContractSummary, draft: ContractDraft): "full" | "partial" | null {
  const wanted: string[] = [];
  draft.actionGroups.forEach(group => wanted.push(tail(group.ref).split("/").pop()!));
  draft.characters.forEach((item) => wanted.push(tail(item.ref)));
  if (!wanted.length) return "partial";
  const refs = [
    ...groupRefs(contract.nodes),
    ...Object.values(contract.nodes.characters ?? {}),
  ].map((ref) => tail(ref));
  const hits = wanted.filter((item) => refs.some((ref) => ref === item || ref.endsWith(`/${item}`) || ref === item.split("/").pop()));
  if (hits.length === wanted.length) return "full";
  return hits.length ? "partial" : null;
}

function ActionGroupPicker({ value, onChange }: { value: NodeChoice[]; onChange(value: NodeChoice[]): void }) {
  const search = useRef<HTMLInputElement>(null);
  const [groups, setGroups] = useState<ActionGroupSummary[] | null>(null);
  const [query, setQuery] = useState("");
  const [open, setOpen] = useState(false);
  const [error, setError] = useState("");
  useEffect(() => {
    if (!open || groups) return;
    setError("");
    contractsApi.actionGroups().then(setGroups).catch((err) => setError(errorMessage(err)));
  }, [open, groups]);
  const visible = useMemo(() => {
    const needle = query.trim().toLowerCase();
    const selected = new Set(value.map(group => group.name));
    return (groups ?? []).filter(group => !selected.has(group.name) && group.name.toLowerCase().includes(needle)).slice(0, 80);
  }, [groups, query, value]);
  function move(index: number, offset: number) {
    const next = [...value];
    const [group] = next.splice(index, 1);
    next.splice(index + offset, 0, group);
    onChange(next);
  }
  return (
    <div className="field ct-group-picker"
      onBlur={event => { if (!event.currentTarget.contains(event.relatedTarget)) setOpen(false); }}
      onKeyDown={event => { if (event.key === "Escape") setOpen(false); }}>
      <span>动作组（可多选，按顺序拼接）</span>
      {value.map((group, index) => (
        <div className="ct-chosen ct-group-choice" key={group.ref}>
          <span className="mono ct-wrap">{index + 1}. {group.name}</span>
          {value.length > 1 && <>
            <button aria-label={`上移动作组 ${group.name}`} disabled={index === 0} className="icon-button btn-ghost btn-sm"
              onClick={() => move(index, -1)} type="button"><ChevronUp size={14} /></button>
            <button aria-label={`下移动作组 ${group.name}`} disabled={index === value.length - 1} className="icon-button btn-ghost btn-sm"
              onClick={() => move(index, 1)} type="button"><ChevronDown size={14} /></button>
          </>}
          <button aria-label={`移除动作组 ${group.name}`} className="icon-button btn-ghost btn-sm"
            onClick={() => onChange(value.filter(item => item.ref !== group.ref))} type="button"><X size={13} /></button>
        </div>
      ))}
      <input
        aria-label="搜索动作组" ref={search}
        onChange={event => { setQuery(event.target.value); setOpen(true); }}
        onFocus={() => setOpen(true)} onClick={() => setOpen(true)}
        placeholder={value.length ? "继续添加动作组" : "搜索 st_ / stn_，留空自由编排"}
        value={query}
      />
      {open ? (
        <div className="ct-dropdown" role="listbox">
          {error ? <p className="field-error">{error}</p> : null}
          {visible.map((group) => (
            <button
              key={group.ref}
              onClick={() => {
                search.current?.focus();
                onChange([...value, { ref: group.ref, name: group.name }]);
                setQuery("");
              }}
              role="option"
              type="button"
            >
              <span className="mono">{group.name}</span>
              <small>{group.member_count} 个</small>
            </button>
          ))}
          {!error && !visible.length ? <p className="muted">{groups ? "没有可添加的动作组" : "加载中…"}</p> : null}
          <button className="btn-ghost" onClick={() => setOpen(false)} type="button">收起</button>
        </div>
      ) : null}
    </div>
  );
}

const STATUS_LABEL: Record<string, string> = { pending: "等待 Agent", done: "已完成", invalid: "无法解析" };

export function ContractRequestPanel(props: Props) {
  const { draft, onChange, source } = props;
  const panel = useRef<HTMLElement>(null);
  const [pickerVersion, setPickerVersion] = useState(0);
  const [undo, setUndo] = useState<{ previous: ContractDraft; applied: ContractDraft } | null>(null);
  const [filterByNodes, setFilterByNodes] = useState(true);
  const [favorites, setFavorites] = useState(readFavoriteContracts);
  const ranks = useMemo(() => new Map(favorites.map((id, index) => [id, index])), [favorites]);

  function toggleFavorite(id: string) {
    const ids = ranks.has(id) ? favorites.filter((item) => item !== id) : [id, ...favorites];
    setFavorites(ids);
    writeStored(STORAGE_KEYS.favorites, { ids });
  }

  function replaceDraft(next: ContractDraft, restoring = false) {
    if (restoring) setUndo(null);
    else if (draft !== next) setUndo({ previous: draft, applied: next });
    // Reset pending picker searches too, even when both drafts have the same node count.
    setPickerVersion(version => version + 1);
    onChange(next);
    if (panel.current) panel.current.scrollTop = 0;
  }

  const update = (patch: Partial<ContractDraft>) => {
    setUndo(null);
    onChange({ ...draft, ...patch });
  };
  const history = props.contracts
    .map((contract) => ({
      contract,
      rank: ranks.get(contract.id),
      level: filterByNodes ? matchLevel(contract, draft) : "partial" as const,
    }))
    .filter(({ rank, level }) => rank !== undefined || level !== null)
    .sort((a, b) => (a.rank ?? favorites.length) - (b.rank ?? favorites.length));
  const favoriteCount = history.filter(({ rank }) => rank !== undefined).length;
  const canCreate = draft.characters.length > 0 && !props.creating;
  const hasGroup = draft.actionGroups.length > 0;

  return (
    <section aria-label="请求与历史" className="panel ct-left" ref={panel}>
      <div className="panel-title ct-draft-title">
        <h2>新建契约</h2>
        <div className="ct-row">
          <button className="btn-sm" disabled={!source || props.creating}
            onClick={() => source && replaceDraft(draftFromContract(source))}
            title={source ? `将「${source.request.title || source.id}」的请求复制到草稿` : "请先打开一份历史契约"}
            type="button">套用当前</button>
          <button className="btn-sm btn-ghost" disabled={props.creating}
            onClick={() => replaceDraft(EMPTY_DRAFT)} title="清空草稿并恢复默认选项" type="button">清空</button>
        </div>
      </div>
      {undo && draft === undo.applied ? (
        <div className="ct-draft-undo" role="status">
          {draft === EMPTY_DRAFT ? "草稿已清空" : "已套用契约请求"}
          <button className="btn-sm btn-ghost" disabled={props.creating}
            onClick={() => replaceDraft(undo.previous, true)} type="button">撤销</button>
        </div>
      ) : null}
      <div className="field">
        <span>角色（可多选，按顺序为 c1、c2…）</span>
        {draft.characters.map((item, index) => (
          <div className="ct-chosen" key={item.ref}>
            <span className={`chip ct-char origin-c${index + 1}`}>c{index + 1}</span>
            <span className="ct-wrap">{item.name}</span>
            <button
              aria-label={`移除角色 ${item.name}`}
              className="icon-button btn-ghost btn-sm"
              onClick={() => update({ characters: draft.characters.filter((other) => other.ref !== item.ref) })}
              type="button"
            >
              <X size={13} />
            </button>
          </div>
        ))}
        <NodePicker
          key={`${pickerVersion}-${draft.characters.length}`}
          label="添加角色"
          onClear={() => undefined}
          onSelect={(node: NodeSummary) => {
            if (!draft.characters.some((item) => item.ref === node.ref)) update({ characters: [...draft.characters, { ref: node.ref, name: node.name }] });
          }}
          placeholder="搜索角色"
          role="character"
          value=""
        />
      </div>
      <ActionGroupPicker key={`group-${pickerVersion}`} onChange={actionGroups => update({ actionGroups })} value={draft.actionGroups} />
      <NodePicker
        key={`clothing-${pickerVersion}`}
        displayValue={draft.clothing?.name}
        label="服装（可选）"
        onClear={() => update({ clothing: null })}
        onSelect={(node) => update({ clothing: { ref: node.ref, name: node.name } })}
        placeholder="搜索服装"
        role="clothing"
        value={draft.clothing?.ref ?? ""}
      />
      <NodePicker
        key={`background-${pickerVersion}`}
        displayValue={draft.background?.name}
        label="背景（可选）"
        onClear={() => update({ background: null })}
        onSelect={(node) => update({ background: { ref: node.ref, name: node.name } })}
        placeholder="搜索背景"
        role="background"
        value={draft.background?.ref ?? ""}
      />
      <label className="field">
        <span>定制要求</span>
        <textarea
          onChange={(event) => update({ requirements: event.target.value })}
          placeholder="例如：背景统一改为夜晚教室，保持服装连续；第 3 帧之后加一个窗边回头的过渡镜头。"
          rows={5}
          value={draft.requirements}
        />
      </label>
      <div className="ct-row ct-options">
        <label className="field">
          <span>目标格式</span>
          <select onChange={(event) => update({ targetFormat: event.target.value })} value={draft.targetFormat}>
            {props.formats.map((format) => <option key={format.id} value={format.id}>{format.label || format.id}</option>)}
          </select>
        </label>
        <label className="ct-check" title={hasGroup ? "" : "选择主动作组后生效"}>
          <input checked={draft.keepOrder} disabled={!hasGroup} onChange={(event) => update({ keepOrder: event.target.checked })} type="checkbox" /> 保持顺序
        </label>
        <label className="ct-check" title={hasGroup ? "" : "选择主动作组后生效"}>
          <input checked={draft.allowNewFrames} disabled={!hasGroup} onChange={(event) => update({ allowNewFrames: event.target.checked })} type="checkbox" /> 允许新增帧
        </label>
        <label className="field ct-narrow" title={hasGroup ? "" : "选择主动作组后生效"}>
          <span>最多新增</span>
          <input
            disabled={!hasGroup || !draft.allowNewFrames}
            min={0}
            onChange={(event) => update({ maxNewFrames: Math.max(0, Number(event.target.value) || 0) })}
            type="number"
            value={draft.maxNewFrames}
          />
        </label>
      </div>
      <div className="ct-row">
        <button className="primary" disabled={!canCreate} onClick={props.onCreate} title={canCreate ? "" : "至少选一个角色"} type="button">
          <Plus size={14} /> 新建并生成要求
        </button>
      </div>

      <div className="panel-title ct-history-title">
        <h2>历史契约</h2>
        <div className="ct-row">
          <label className="ct-check"><input checked={filterByNodes} onChange={(event) => setFilterByNodes(event.target.checked)} type="checkbox" /> 按所选节点</label>
          <button
            aria-label="刷新契约列表"
            className="icon-button btn-sm"
            onClick={(event) => props.onRefresh(event.shiftKey)}
            title="重新扫描契约目录；按住 Shift 先对动作库 git pull --ff-only"
            type="button"
          >
            <RefreshCw size={13} />
          </button>
        </div>
      </div>
      <p className="muted">点击查看契约，点「套用当前」将请求复制到草稿。</p>
      <div className="ct-favorite-hint" role="status">
        <Star size={13} fill={favoriteCount ? "currentColor" : "none"} aria-hidden="true" />
        {favoriteCount ? `已收藏 ${favoriteCount} 份，始终置顶` : "点击星标收藏并置顶"}
      </div>
      <ul className="ct-history">
        {history.map(({ contract, level, rank }) => (
          <li key={contract.id}>
            <button
              aria-current={contract.id === props.activeId ? "true" : undefined}
              className={contract.id === props.activeId ? "ct-history-open active" : "ct-history-open"}
              onClick={() => props.onOpen(contract.id)}
              type="button"
            >
              <span className="ct-history-title-line">
                <strong>{contract.title || groupRefs(contract.nodes).join(" → ") || contract.id}</strong>
                <span className={`ct-pill ct-status-${contract.status}`}>{STATUS_LABEL[contract.status] ?? contract.status}</span>
              </span>
              <small className="mono">{contract.id}</small>
              <small>
                {contract.target_format} · {contract.frame_count} 帧
                {filterByNodes && level === "full" ? " · 完全匹配" : filterByNodes && level === "partial" && (draft.characters.length || hasGroup) ? " · 部分匹配" : ""}
              </small>
            </button>
            <button
              aria-label={`${rank === undefined ? "收藏" : "取消收藏"}契约 ${contract.id}`}
              aria-pressed={rank !== undefined}
              className="ct-favorite"
              onClick={() => toggleFavorite(contract.id)}
              title={rank === undefined ? "收藏并置顶" : "取消收藏"}
              type="button"
            >
              <Star size={16} fill={rank === undefined ? "none" : "currentColor"} aria-hidden="true" />
            </button>
          </li>
        ))}
        {!history.length ? <li className="muted">没有契约</li> : null}
      </ul>
      <button className="btn-sm" disabled={!props.activeId} onClick={props.onImportNew} type="button">导入帧内容到当前契约</button>
    </section>
  );
}
