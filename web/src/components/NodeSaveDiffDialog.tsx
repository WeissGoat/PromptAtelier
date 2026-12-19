import { FileText, X } from "lucide-react";
import { useEffect, useState } from "react";

import type { NodeSavePreviewResponse } from "../api/types";

function lineKind(line: string): string {
  if (line.startsWith("+++ ") || line.startsWith("--- ")) return "file";
  if (line.startsWith("@@")) return "hunk";
  if (line.startsWith("+")) return "added";
  if (line.startsWith("-")) return "removed";
  return "context";
}

export function NodeSaveDiffDialog({
  preview,
  busy,
  error,
  onCancel,
  onConfirm,
}: {
  preview: NodeSavePreviewResponse;
  busy: boolean;
  error: string;
  onCancel(): void;
  onConfirm(): void;
}) {
  const count = preview.files.filter(file => file.changed).length;
  return <div className="node-save-backdrop" role="presentation">
    <section aria-label="保存节点源文件 Diff" aria-modal="true" className="node-save-dialog" role="dialog">
      <SaveDiffContent files={preview.files} busy={busy} error={error} title="确认写入原数据源"
        summary={[`${count} 个文件发生变化`, ...(preview.warnings ?? [])].join(" · ")} confirmLabel={`确认写入 ${count} 个文件`} fullTextLabel="保存后的完整源文件"
        disabled={!count} onCancel={onCancel} onConfirm={onConfirm} />
    </section>
  </div>;
}

type DiffFile = Pick<NodeSavePreviewResponse["files"][number], "path" | "relative" | "changed" | "diff" | "after_text">;

export function SaveDiffContent({ files, busy, error, title, summary, confirmLabel, fullTextLabel, disabled, onCancel, onConfirm }: {
  files: DiffFile[];
  busy: boolean;
  error?: string;
  title: string;
  summary: string;
  confirmLabel: string;
  fullTextLabel: string;
  disabled: boolean;
  onCancel(): void;
  onConfirm(): void;
}) {
  const [activePath, setActivePath] = useState(files[0]?.path ?? "");
  useEffect(() => setActivePath(files[0]?.path ?? ""), [files]);
  const file = files.find((item) => item.path === activePath) ?? files[0];
  return <>
        <header>
          <div><h2>{title}</h2><small>{summary}</small></div>
          <button aria-label="关闭保存 Diff" className="icon-button" disabled={busy} onClick={onCancel} type="button"><X size={18} /></button>
        </header>
        <div className="node-save-tabs" role="tablist">
          {files.map((item) => (
            <button aria-selected={item.path === file?.path} className={item.path === file?.path ? "active" : ""} key={item.path} onClick={() => setActivePath(item.path)} role="tab" type="button"><FileText size={14} /> {item.relative}{item.changed ? " *" : ""}</button>
          ))}
        </div>
        <div className="node-save-body">
          {file?.changed ? (
            <pre className="source-diff-view">{file.diff.split("\n").map((line, index) => <span className={lineKind(line)} key={`${index}-${line}`}>{line || " "}</span>)}</pre>
          ) : <div className="empty-workspace">这个文件没有变化。</div>}
          {file ? <details><summary>{fullTextLabel}</summary><pre className="json-preview">{file.after_text}</pre></details> : null}
          {error ? <div className="alert error-alert" role="alert">{error}</div> : null}
        </div>
        <footer>
          <button disabled={busy} onClick={onCancel} type="button">取消</button>
          <button disabled={busy || disabled} onClick={onConfirm} type="button">{confirmLabel}</button>
        </footer>
  </>;
}
