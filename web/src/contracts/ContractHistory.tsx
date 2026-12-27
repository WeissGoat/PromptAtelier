import { GitBranch, X } from "lucide-react";
import { useState } from "react";
import { errorMessage } from "../api/client";
import { contractsApi } from "./api";
import { frameHash } from "./storyboardLink";
import type { ContractDetail, ContractResultImage, ContractResults } from "./types";

/** 仅用于展示。本契约的图优先，同一路径的其余出图轮次保留在详情里。 */
export function displayResults(raw: ContractResults | null): ContractResults | null {
  if (!raw) return null;
  const linked = raw.linked?.frames ?? {};
  const frames: ContractResults["frames"] = {};
  for (const id of new Set([...Object.keys(raw.frames), ...Object.keys(linked)])) {
    const seen = new Map<string, ContractResultImage>();
    for (const image of [...(raw.frames[id] ?? []), ...(linked[id] ?? [])]) {
      const first = seen.get(image.path);
      if (first) (first.otherRecords ??= []).push(image);
      else seen.set(image.path, { ...image });
    }
    frames[id] = [...seen.values()];
  }
  return { ...raw, frames };
}

export function OriginSummary({ detail, results }: { detail: ContractDetail; results: ContractResults | null }) {
  const history = results?.linked;
  const origin = history?.source ?? detail.request.derived_from;
  if (!origin) return null;
  const name = origin.title || origin.contract_id;
  return <small className="ct-origin">
    派生自 {history?.source_available === false || history?.error
      ? name : <a href={frameHash(origin.contract_id, "board")}>{name}</a>}
    {history?.source_available === false && "（来源契约不可用）"}
    {history && !history.error && <> · 关联 {history.counts.frames} 帧 {history.counts.images} 张</>}
    {history?.error && <span role="alert"> · {history.error}</span>}
    {!!history?.missing && <span role="status"> · {history.missing} 条关联记录的原图缺失或已更换</span>}
  </small>;
}

export function DeriveButton({ detail, onOpen }: { detail: ContractDetail; onOpen(): void }) {
  return <button type="button" className="btn-sm" onClick={onOpen} disabled={!detail.frames.length}
    title={detail.frames.length ? "复制请求、计划和帧，自动关联历史图片" : "暂无帧，可用「套用当前」复制请求"}>
    <GitBranch size={13} /> 派生契约
  </button>;
}

export function DeriveContractDialog({ source, results, onClose, onCreated }: {
  source: ContractDetail; results: ContractResults | null; onClose(): void; onCreated(id: string): void;
}) {
  const name = source.request.title || source.id;
  const [title, setTitle] = useState(name + " · 派生");
  const [requirements, setRequirements] = useState(source.request.requirements);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const counts = source.frames.map(frame => results?.frames[frame.id]?.length ?? 0);

  async function create() {
    if (busy || !title.trim()) return;
    setBusy(true);
    setError("");
    try {
      const child = await contractsApi.clone(source.id, { hash: source.file.hash, title: title.trim(), requirements });
      onCreated(child.id);
    } catch (err) {
      setError(errorMessage(err));
      setBusy(false);
    }
  }

  return <div role="dialog" aria-modal="true" aria-label="派生契约" className="ct-modal"
    onKeyDown={event => { if (event.key === "Escape" && !busy) onClose(); }}>
    <form className="ct-modal-card ct-derive" onSubmit={event => { event.preventDefault(); void create(); }}>
      <header className="panel-title"><h2>派生契约</h2>
        <button type="button" className="icon-button" disabled={busy} onClick={onClose} aria-label="关闭"><X size={16} /></button>
      </header>
      <small className="muted">从 {name} 复制计划与 {source.frames.length} 帧</small>
      <label className="field">新契约标题
        <input autoFocus required disabled={busy} value={title} onChange={event => setTitle(event.target.value)} />
      </label>
      <label className="field">定制要求
        <textarea rows={6} disabled={busy} value={requirements} onChange={event => setRequirements(event.target.value)} />
      </label>
      <div className="ct-origin">
        {results ? <>将自动关联 {counts.filter(Boolean).length} 帧的 {counts.reduce((sum, n) => sum + n, 0)} 张历史图片</> : "将自动关联创建时已有的历史图片"}
        <br /><small>仅收录创建时已出图的部分。后续出图和采用记录各自独立。</small>
      </div>
      {(error || results?.linked?.error) && <span role="alert">{error || results?.linked?.error}</span>}
      <div className="ct-row">
        <button className="primary" type="submit" disabled={busy || !title.trim() || !!results?.linked?.error}>
          {busy ? "正在关联…" : "创建派生契约"}
        </button>
        <button type="button" disabled={busy} onClick={onClose}>取消</button>
      </div>
    </form>
  </div>;
}
