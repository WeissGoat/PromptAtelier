import { ChevronDown, FolderOpen, Library, ListOrdered, RotateCcw, Shuffle, SlidersHorizontal, X } from "lucide-react";
import { useState } from "react";

import type { NodePoolListAllResponse } from "../api/types";
import { SEQUENTIAL_ROLE_ORDER } from "../generation/sequentialPlan";
import type { OpenHistoryForNode } from "../history/historyFilter";
import { sourceLabel, sourceNames } from "../nodes/catalog";
import { isSequentialSlot } from "../randomNodes/resolve";
import { createEmptyClassifyFilter } from "../randomNodes/spec";
import { useCustomWorkspace } from "../workspace/CustomWorkspaceProvider";
import type { NodePoolSpec, NodeVariantSlot } from "../workspace/types";
import { ClassifyFilterEditor } from "./ClassifyFilterEditor";
import { WorkspaceGroupCover } from "./NodeGroupCover";
import { GroupMembers } from "./GroupMembers";
import { NodeBrowser } from "./NodeBrowser";

const roleLabels: Record<NodeVariantSlot["role"], string> = {
  artist: "画风 Artist",
  character: "角色 Character",
  action: "动作 Action",
  clothing: "服装 Clothing",
};

function PatternField({ title, value, onChange }: { title: string; value: string[]; onChange: (values: string[]) => void }) {
  // 保留正在输入的分隔符，在离开输入框或按回车时再提交。
  const [text, setText] = useState(value.join(", "));
  return (
    <label className="field compact">
      <span>{title}</span>
      <input onBlur={() => {
        const next = text.split(/[,，\n]/).map((part) => part.trim()).filter(Boolean);
        if (next.join(", ") !== value.join(", ")) onChange(next);
        setText(next.join(", "));
      }} onChange={(event) => setText(event.target.value)}
        onKeyDown={(event) => { if (event.key === "Enter" && !event.nativeEvent.isComposing) event.currentTarget.blur(); }}
        placeholder="用逗号分隔，可用 *" value={text} />
    </label>
  );
}

export function RandomNodeEditor({ slot, onOpenHistory }: { slot: NodeVariantSlot; onOpenHistory?: OpenHistoryForNode }) {
  const workspace = useCustomWorkspace();
  const spec = slot.randomSpec;
  const [browserOpen, setBrowserOpen] = useState(false);
  const [scan, setScan] = useState<NodePoolListAllResponse | null>(null);
  if (!spec) return null;
  const { source } = spec;
  const isFolder = source.type === "folder";
  const sourceKey = JSON.stringify([source.type, source.value]);
  const filterCount = (isFolder ? source.include_names.length + source.exclude_names.length : 0)
    + Object.values(spec.filters.classify).flat().length;

  function update(next: NodePoolSpec) {
    workspace.updateRandomSpec(slot.slotId, next);
  }

  const isSequential = spec.drawMode === "sequential";
  const cursor = slot.poolCursor ?? 0;
  // 普通出图里同时按顺序的其他位置（只看 Primary）：多个位置一起按顺序时两两交叉。
  const groups = workspace.state.groups;
  const primarySlots: Record<string, NodeVariantSlot | null | undefined> = {
    artist: groups.artist.primary,
    character: groups.character.primary,
    clothing: groups.character.primary.clothingSlots?.[0],
    action: groups.action.primary,
  };
  const sequentialRoles = SEQUENTIAL_ROLE_ORDER.filter((role) => role === slot.role
    ? isSequential && slot.mode === "primary"
    : isSequentialSlot(primarySlots[role]));
  const crossHint = isSequential && slot.mode === "primary" && sequentialRoles.length > 1
    ? `和 ${sequentialRoles.filter((role) => role !== slot.role).map((role) => roleLabels[role as NodeVariantSlot["role"]]).join("、")} 一起按顺序：两两交叉跑，${roleLabels[sequentialRoles[sequentialRoles.length - 1] as NodeVariantSlot["role"]]} 变化最快。`
    : "";
  const selectedRefs = spec.selection && new Set(spec.selection.refs);
  const selectedTotal = selectedRefs ? scan?.items.filter((node) => selectedRefs.has(node.ref)).length ?? 0 : scan?.total ?? 0;

  return (
    <section className="random-node-editor">
      <div className="panel-title node-editor-title">
        <div className="node-editor-heading">
          <nav aria-label="编辑位置" className="editor-breadcrumb">
            <span>{roleLabels[slot.role]}</span>
            <span>·</span>
            <span>{slot.mode === "compare" ? "Compare" : "Primary"}</span>
          </nav>
          <h2>节点组</h2>
          <small className="muted">
            {isSequential ? "按顺序一个一个跑，每次出图后前进一位" : "每轮随机抽一个，Compare 同一组内共享"}
            {spec.selection ? " · 只在勾选的成员里抽" : ""}
          </small>
        </div>
        <button aria-label="关闭节点组编辑器" className="icon-button btn-ghost" onClick={workspace.closeEditor} title="关闭" type="button"><X size={17} /></button>
      </div>

      <div className="node-group-mode">
        <div aria-label="抽取方式" className="segmented-control node-group-mode-toggle" role="group">
          <button aria-pressed={!isSequential} className={!isSequential ? "active" : ""} onClick={() => update({ ...spec, drawMode: "random" })} type="button">
            <Shuffle size={14} /> 随机抽取
          </button>
          <button aria-pressed={isSequential} className={isSequential ? "active" : ""} onClick={() => update({ ...spec, drawMode: "sequential" })} type="button">
            <ListOrdered size={14} /> 按顺序
          </button>
        </div>
        {isSequential && scan ? (
          <span className="node-group-cursor">
            {cursor >= selectedTotal ? "已跑完" : <>下一个：<strong>#{cursor + 1}</strong> / {selectedTotal}</>}
            <button aria-label="重置顺序位置" className="icon-button btn-ghost" onClick={() => workspace.resetPoolCursor(slot.slotId)} title="回到第一个" type="button"><RotateCcw size={13} /></button>
          </span>
        ) : null}
      </div>

      {crossHint ? <div className="editor-hint">{crossHint}</div> : null}
      {isSequential && slot.mode === "compare" ? <div className="editor-hint">Compare 里的节点组按随机抽取；按顺序只用于普通出图（Generate Next / Run All）。</div> : null}

      <section aria-label="来源与过滤" className="group-source">
        <div className="group-source-heading">
          {source.value ? <WorkspaceGroupCover role={slot.role} editable items={scan?.items} source={source} /> : null}
          <button aria-label="选择节点组来源" className="group-source-trigger" onClick={() => setBrowserOpen(true)} type="button">
            {source.value ? null : isFolder ? <FolderOpen size={20} /> : <Library size={20} />}
            <span>
              <small>{sourceNames[source.type]}{isFolder && source.recursive ? " · 含子目录" : ""}</small>
              <strong title={source.value}>{sourceLabel(source) || "选择来源"}</strong>
            </span>
            <span className="group-source-swap">换组 <ChevronDown size={14} /></span>
          </button>
        </div>
        {isFolder || slot.role === "action" ? (
          <details key={sourceKey}>
            <summary>
              <SlidersHorizontal size={14} /> 来源与过滤 {filterCount ? <span className="chip accent">{filterCount} 项</span> : null}
              <ChevronDown className="chevron" size={14} />
            </summary>
            <div className="group-source-body">
              {isFolder ? (
                <div className="random-folder-options">
                  <label className="toggle-row"><input checked={source.recursive} onChange={(event) => update({ ...spec, source: { ...source, recursive: event.target.checked } })} type="checkbox" />递归扫描子文件夹</label>
                  <PatternField key={JSON.stringify(source.include_names)} title="名称包含" value={source.include_names} onChange={(include_names) => update({ ...spec, source: { ...source, include_names } })} />
                  <PatternField key={"exclude-" + JSON.stringify(source.exclude_names)} title="名称排除" value={source.exclude_names} onChange={(exclude_names) => update({ ...spec, source: { ...source, exclude_names } })} />
                </div>
              ) : null}
              {slot.role === "action" ? (
                <section className="random-classify-filters">
                  <h3>动作分类</h3>
                  <small>同字段匹配任意一项，不同字段同时满足。</small>
                  <ClassifyFilterEditor facets={scan?.facets ?? {}}
                    onChange={(classify) => update({ ...spec, filters: { classify } })} value={spec.filters.classify} />
                </section>
              ) : null}
              {filterCount ? <button className="btn-sm" onClick={() => update({
                ...spec, source: { ...source, include_names: [], exclude_names: [] }, filters: { classify: createEmptyClassifyFilter() },
              })} type="button">清空过滤条件</button> : null}
            </div>
          </details>
        ) : null}
      </section>
      {browserOpen ? (
        <NodeBrowser current={source} mode="group" onChoose={(next) => {
          workspace.createRandom(slot.slotId, next);
          setBrowserOpen(false);
        }} onClose={() => setBrowserOpen(false)} onOpenHistory={onOpenHistory} role={slot.role} />
      ) : null}

      {scan && scan.stats.raw_total !== scan.stats.total ? (
        <div className="random-scan-stats">
          <span>原始 {scan.stats.raw_total}</span>
          <span>可用 {scan.stats.total}</span>
          {scan.stats.missing_classify ? <span>未标注 {scan.stats.missing_classify}</span> : null}
          {scan.stats.classify_mismatch ? <span>不匹配 {scan.stats.classify_mismatch}</span> : null}
          {scan.stats.invalid_classify + scan.stats.invalid_node ? <span>无效 {scan.stats.invalid_classify + scan.stats.invalid_node}</span> : null}
        </div>
      ) : null}
      {source.value.trim() ? (
        <GroupMembers key={sourceKey} onLoad={setScan} onOpenHistory={onOpenHistory} slot={slot} variant="grid" />
      ) : <div className="empty-workspace">选择来源后即可查看成员。</div>}
      {scan?.warnings?.length ? <details className="random-scan-warnings"><summary>扫描警告 {scan.warnings.length}</summary><pre>{scan.warnings.join("\n")}</pre></details> : null}
    </section>
  );
}
