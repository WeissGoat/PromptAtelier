import { CheckSquare, EyeOff, History, Pencil, Play, RefreshCw, Search, Square, Undo2, X } from "lucide-react";
import { useEffect, useMemo, useRef, useState } from "react";

import { apiGet, errorMessage } from "../api/client";
import type { NodePoolCandidate, NodePoolListAllResponse, NodeReadResponse } from "../api/types";
import type { OpenHistoryForNode } from "../history/historyFilter";
import { cachedCatalog, useNodeCovers } from "../nodes/catalog";
import { listAllPoolNodes } from "../randomNodes/api";
import { withoutSelection } from "../randomNodes/resolve";
import { useCustomWorkspace } from "../workspace/CustomWorkspaceProvider";
import type { NodeVariantSlot } from "../workspace/types";
import { NodeArtwork } from "./NodeArtwork";
import { NodeDetailsDialog } from "./NodeDetailsDialog";
import { NodeGridMore } from "./NodeGridMore";

type MemberFilter = "all" | "selected" | "unselected" | "edited";

const PAGE = 120;

const filterLabels: Record<MemberFilter, string> = {
  all: "全部",
  selected: "已勾选",
  unselected: "未勾选",
  edited: "已修改",
};

function sameJson(left: unknown, right: unknown): boolean {
  return JSON.stringify(left) === JSON.stringify(right);
}

/** 成员是否有没保存的临时修改（只看运行时节点，表单值没生效前不算）。 */
export function memberEdited(slot: NodeVariantSlot, ref: string): boolean {
  const draft = slot.memberDrafts?.[ref];
  return Boolean(draft && !sameJson(draft.draftNode, draft.sourceNode));
}

/**
 * 节点组成员：整组展开成一个个节点，可以勾选只在部分成员里随机/按序，也可以逐个编辑。
 * 没有勾选记录（spec.selection 为空）表示整组参与；勾选记录为空数组表示一个都没选。
 */
export function GroupMembers({
  slot,
  variant = "list",
  onOpenHistory,
  onLoad,
}: {
  slot: NodeVariantSlot;
  variant?: "list" | "grid";
  onOpenHistory?: OpenHistoryForNode;
  onLoad?: (response: NodePoolListAllResponse | null) => void;
}) {
  const workspace = useCustomWorkspace();
  const spec = slot.randomSpec;
  const browseSpec = useMemo(() => (spec ? withoutSelection(spec) : null), [spec]);
  const browseSignature = JSON.stringify([spec?.source, spec?.filters]);
  const [members, setMembers] = useState<NodePoolCandidate[]>([]);
  const [loaded, setLoaded] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [query, setQuery] = useState("");
  const [filter, setFilter] = useState<MemberFilter>("all");
  const [visible, setVisible] = useState(PAGE);
  const [opening, setOpening] = useState("");
  const [detail, setDetail] = useState<{ group: NodePoolCandidate[]; index: number } | null>(null);
  const detailNode = detail?.group[detail.index];
  const lookup = useNodeCovers(slot.role, 0, loaded, members);
  const catalog = cachedCatalog(slot.role);
  const requestId = useRef(0);
  const editId = useRef(0);

  const selection = spec?.selection;
  const explicit = Boolean(selection);
  const selectedSet = useMemo(() => new Set(selection?.refs ?? []), [selection]);
  const isChecked = (ref: string) => !explicit || selectedSet.has(ref);
  const sequential = spec?.drawMode === "sequential";
  const cursor = slot.poolCursor ?? 0;

  async function load(refresh = false) {
    if (!browseSpec?.source.value.trim()) {
      setMembers([]);
      setLoaded(false);
      return;
    }
    const id = ++requestId.current;
    setBusy(true);
    setError("");
    try {
      const response = await listAllPoolNodes(slot.role, browseSpec, refresh);
      if (id !== requestId.current) return;
      setMembers(response.items);
      setLoaded(true);
      onLoad?.(response);
    } catch (requestError) {
      if (id !== requestId.current) return;
      setError(errorMessage(requestError));
      setMembers([]);
      setLoaded(false);
      onLoad?.(null);
    } finally {
      if (id === requestId.current) setBusy(false);
    }
  }

  useEffect(() => {
    setMembers([]);
    setLoaded(false);
    setBusy(true);
    setDetail(null);
    setOpening("");
    setError("");
    onLoad?.(null);
    const timer = window.setTimeout(() => void load(), 120);
    return () => {
      requestId.current++;
      editId.current++;
      window.clearTimeout(timer);
    };
    // browseSpec 用签名比较，勾选变化不需要重新读成员。
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [browseSignature, slot.role]);

  useEffect(() => setVisible(PAGE), [query, filter, browseSignature]);

  // 顺序模式下的次序：只在勾选的成员里数，和后端按勾选后的列表推进游标一致。
  const orderByRef = useMemo(() => {
    const order = new Map<string, number>();
    let index = 0;
    for (const member of members) {
      if (!explicit || selectedSet.has(member.ref)) {
        order.set(member.ref, index);
        index += 1;
      }
    }
    return order;
  }, [explicit, members, selectedSet]);
  const selectedCount = explicit ? orderByRef.size : members.length;

  const needle = query.trim().toLowerCase();
  const filtered = members.filter((member) => {
    if (needle && !`${member.name} ${member.relative ?? ""}`.toLowerCase().includes(needle)) return false;
    if (filter === "selected") return isChecked(member.ref);
    if (filter === "unselected") return !isChecked(member.ref);
    if (filter === "edited") return memberEdited(slot, member.ref);
    return true;
  });
  const shown = filtered.slice(0, visible);
  const editedCount = members.filter((member) => memberEdited(slot, member.ref)).length;

  function commitSelection(refs: Set<string>) {
    // 全部勾上就回到"整组"状态，之后组里新增的节点也会自动参与。
    const selected = members.filter((member) => refs.has(member.ref)).map((member) => member.ref);
    workspace.setGroupSelection(slot.slotId, selected.length === members.length ? null : selected);
  }

  function toggle(ref: string) {
    const current = new Set(explicit ? selectedSet : members.map((member) => member.ref));
    if (!current.delete(ref)) current.add(ref);
    commitSelection(current);
  }

  function setVisibleChecked(checked: boolean | "invert") {
    // 批量操作只作用于当前筛选/搜索出来的成员。
    const targets = new Set(filtered.map((member) => member.ref));
    const current = new Set(explicit ? selectedSet : members.map((member) => member.ref));
    for (const ref of targets) {
      if (checked === "invert" ? !current.has(ref) : checked) current.add(ref);
      else current.delete(ref);
    }
    commitSelection(current);
  }

  async function editMember(member: NodePoolCandidate) {
    const id = ++editId.current;
    setDetail(null);
    if (slot.memberDrafts?.[member.ref]) {
      workspace.openMemberEditor(slot.slotId, member.ref, member.name);
      return;
    }
    setOpening(member.ref);
    setError("");
    try {
      const response = await apiGet<NodeReadResponse>(`/nodes/read?${new URLSearchParams({ ref: member.ref, role: slot.role })}`);
      if (id !== editId.current) return;
      workspace.openMemberEditor(slot.slotId, member.ref, member.name, response);
    } catch (requestError) {
      if (id === editId.current) setError(errorMessage(requestError));
    } finally {
      if (id === editId.current) setOpening("");
    }
  }

  function exclude(member: NodePoolCandidate) {
    if (!spec || spec.source.exclude_names.includes(member.name)) return;
    const position = orderByRef.get(member.ref);
    workspace.updateRandomSpec(slot.slotId, {
      ...spec,
      source: { ...spec.source, exclude_names: [...spec.source.exclude_names, member.name] },
      ...(spec.selection ? { selection: { refs: spec.selection.refs.filter((ref) => ref !== member.ref) } } : {}),
    });
    // 排除已经跑过的成员后，后面的都前移一位；游标跟着退一位，下一个还是原来那个节点。
    if (sequential && position !== undefined && position < cursor) workspace.setPoolCursor(slot.slotId, cursor - 1);
  }

  if (!spec) return null;
  const editingRef = workspace.state.editor.slotId === slot.slotId ? workspace.state.editor.memberRef : null;
  const canExclude = spec.source.type === "folder";

  return (
    <section aria-label="节点组成员" className={`group-members group-members-${variant}`}>
      <div className="group-members-toolbar">
        <label className="search-input">
          <Search size={14} />
          <input aria-label="搜索节点组成员" onChange={(event) => setQuery(event.target.value)} placeholder="搜索成员" value={query} />
          {query ? <button aria-label="清空成员搜索" className="btn-ghost icon-button" onClick={() => setQuery("")} type="button"><X size={14} /></button> : null}
        </label>
        <button aria-label="重新读取成员" className="icon-button btn-ghost" disabled={busy} onClick={() => void load(true)} title="重新读取成员" type="button">
          <RefreshCw className={busy ? "spin" : ""} size={14} />
        </button>
      </div>
      <div className="group-members-bar">
        <div aria-label="成员筛选" className="filter-tabs" role="tablist">
          {(Object.keys(filterLabels) as MemberFilter[]).map((key) => (
            <button aria-selected={filter === key} className={filter === key ? "active" : ""} key={key} onClick={() => setFilter(key)} role="tab" type="button">
              {filterLabels[key]}
              {key === "edited" && editedCount ? <span className="count">{editedCount}</span> : null}
            </button>
          ))}
        </div>
        <span className={`selection-count${explicit && selectedCount === 0 ? " empty" : ""}`}>
          {loaded ? (explicit ? `已选 ${selectedCount} / ${members.length}` : `整组 ${members.length} 个`) : ""}
        </span>
      </div>
      <div className="group-members-actions">
        <button className="btn-sm btn-ghost" disabled={!filtered.length} onClick={() => setVisibleChecked(true)} type="button"><CheckSquare size={13} /> {needle || filter !== "all" ? `勾选筛出的 ${filtered.length} 个` : "全选"}</button>
        <button className="btn-sm btn-ghost" disabled={!filtered.length} onClick={() => setVisibleChecked(false)} type="button"><Square size={13} /> {needle || filter !== "all" ? "取消筛出的" : "全不选"}</button>
        <button className="btn-sm btn-ghost" disabled={!filtered.length} onClick={() => setVisibleChecked("invert")} type="button">{needle || filter !== "all" ? "反选筛出的" : "反选"}</button>
        {explicit ? <button className="btn-sm btn-ghost" onClick={() => workspace.setGroupSelection(slot.slotId, null)} title="清除勾选记录，整组都参与" type="button"><Undo2 size={13} /> 恢复整组</button> : null}
      </div>
      {explicit && selectedCount === 0 && loaded ? <div className="inline-warning">一个成员都没勾选，出图前至少勾选一个。</div> : null}
      {error ? <div className="alert error-alert" role="alert">{error}</div> : null}

      <div className="group-members-scroll">
        {shown.map((member, index) => {
          const checked = isChecked(member.ref);
          const order = orderByRef.get(member.ref);
          const isNext = sequential && order === cursor;
          const done = sequential && order !== undefined && order < cursor;
          const edited = memberEdited(slot, member.ref);
          const classes = ["group-member", checked ? "checked" : "unchecked", isNext ? "next" : "", done ? "done" : "", editingRef === member.ref ? "editing" : ""].filter(Boolean).join(" ");
          return (
            <article className={classes} key={member.ref} title={member.relative ?? member.name}>
              <label className="group-member-check">
                <input aria-label={`勾选 ${member.name}`} checked={checked} onChange={() => toggle(member.ref)} type="checkbox" />
              </label>
              <button aria-label={`查看成员详情 ${member.name}`} className="group-member-open" onClick={() => setDetail({ group: filtered, index })} title="查看详情与出图历史" type="button">
                <NodeArtwork className="group-member-thumb" label={member.name} lookup={lookup} node={catalog?.nodes.get(member.ref) ?? member} size={variant === "grid" ? 320 : 96} />
                {variant === "grid" ? <span className="group-member-peek"><History size={13} /> 详情</span> : null}
              </button>
              <button className="group-member-body" onClick={() => setDetail({ group: filtered, index })} type="button">
                <span className="group-member-name">
                  {member.name}
                  {edited ? <span aria-label="已修改" className="dirty-dot" title="有临时修改，抽到它时用修改后的节点" /> : null}
                </span>
                <span className="group-member-meta">
                  {sequential && order !== undefined ? <span className="order">#{order + 1}</span> : null}
                  {isNext ? <span className="chip accent">下一个</span> : null}
                  {member.relative && member.relative !== member.name ? <span className="path">{member.relative}</span> : null}
                </span>
              </button>
              <div className="group-member-actions">
                {sequential && checked && !isNext && order !== undefined ? (
                  <button aria-label={`从 ${member.name} 开始`} className="icon-button btn-ghost" onClick={() => workspace.setPoolCursor(slot.slotId, order)} title="从这里开始按顺序跑" type="button"><Play size={13} /></button>
                ) : null}
                {variant === "list" && onOpenHistory ? (
                  <button
                    aria-label={`查看成员 ${member.name} 出图历史`}
                    className="icon-button btn-ghost"
                    onClick={() => onOpenHistory({ role: slot.role, name: member.name, ref: member.ref })}
                    title="跳转到出图历史并筛选此节点"
                    type="button"
                  >
                    <History size={13} />
                  </button>
                ) : null}
                <button aria-label={`编辑成员 ${member.name}`} className="icon-button btn-ghost" disabled={opening === member.ref} onClick={() => void editMember(member)} title="编辑这个成员" type="button"><Pencil size={13} /></button>
                {canExclude ? (
                  <button aria-label={`排除 ${member.name}`} className="icon-button btn-ghost" onClick={() => exclude(member)} title="从节点组里排除（写进名称排除）" type="button"><EyeOff size={13} /></button>
                ) : null}
              </div>
            </article>
          );
        })}
        {busy && !members.length ? <div className="group-members-empty">正在读取成员…</div> : null}
        {!busy && loaded && !filtered.length ? <div className="group-members-empty">{members.length ? "没有符合条件的成员。" : "节点组里没有节点。"}</div> : null}
        {visible < filtered.length ? <NodeGridMore count={filtered.length - visible} onMore={() => setVisible((n) => n + PAGE)} /> : null}
      </div>
      {detail && detailNode ? (
        <NodeDetailsDialog groupSource={spec.source}
          count={detail.group.length} key={detailNode.ref} lookup={lookup}
          node={catalog?.nodes.get(detailNode.ref) ?? detailNode} onClose={() => setDetail(null)}
          onOpenHistory={onOpenHistory} onStep={(delta) => setDetail({ ...detail, index: detail.index + delta })}
          position={detail.index} role={slot.role}>
          <label className="toggle-row"><input checked={isChecked(detailNode.ref)} onChange={() => toggle(detailNode.ref)} type="checkbox" />参与抽取</label>
          <button className="btn-sm" onClick={() => void editMember(detailNode)} type="button"><Pencil size={13} /> 编辑成员</button>
        </NodeDetailsDialog>
      ) : null}
    </section>
  );
}
