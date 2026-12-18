import { useEffect, useRef, useState } from "react";
import { apiPost, errorMessage, thumbUrl } from "../../../api/client";
import { historyPath, type HistoryController, type HistoryGroup } from "../useCustomHistory";
import type { VariantSpec } from "../types";

type Preview = {
  direction: "A" | "B"; token: string | null; newRows: number; failed: number;
  recipe: Pick<VariantSpec, "promptDiff" | "negativeDiff" | "paramOverrides"> & {
    vibe?: { mode: string; references?: number; strengths?: number[]; infoExtracted?: number[] };
  };
  rows: { id: string; run: string; seed: number; base: string; result: string; error?: string; existing: boolean }[];
};

export function HistoryImport({ history, onClose, onOpen }: {
  history: HistoryController; onClose: () => void; onOpen: (artist: string, experiment: string) => Promise<void>;
}) {
  const [group, setGroup] = useState<HistoryGroup | null>(null);
  const [preview, setPreview] = useState<Preview | null>(null);
  const [busy, setBusy] = useState<"validate" | "save" | null>(null);
  const [message, setMessage] = useState("");
  const [limit, setLimit] = useState(30);
  const [onlyFailures, setOnlyFailures] = useState(false);
  const version = useRef(0);
  const dialog = useRef<HTMLDialogElement>(null);
  useEffect(() => {
    const el = dialog.current;
    el?.showModal();
    return () => { version.current++; el?.close(); };
  }, []);

  async function validate(item: HistoryGroup) {
    const request = ++version.current;
    setGroup(item); setPreview(null); setBusy("validate"); setMessage(""); setLimit(30); setOnlyFailures(false);
    try {
      const result = await apiPost<Preview>(historyPath + "/" + item.key + "/preview", {});
      if (version.current === request) {
        setPreview(result);
        setOnlyFailures(result.failed > 0);
        if (result.failed > 0) void history.refresh();
      }
    } catch (err) {
      if (version.current === request) setMessage(errorMessage(err));
    } finally {
      if (version.current === request) setBusy(null);
    }
  }

  async function save() {
    if (!preview?.token || busy) return;
    setBusy("save"); setMessage("");
    try {
      const result = await apiPost<{ artistId: string; experimentId: string }>(historyPath + "/commit", { token: preview.token });
      await history.refresh();
      await onOpen(result.artistId, result.experimentId);
    } catch (err) {
      setMessage(errorMessage(err));
      setPreview({ ...preview, token: null });
    } finally { setBusy(null); }
  }

  const rows = preview?.rows.filter(row => !onlyFailures || row.error) ?? [];
  return (
    <dialog ref={dialog} className="cv2-history-dialog" aria-labelledby="cv2-history-title"
      onCancel={event => { event.preventDefault(); if (busy !== "save") onClose(); }}>
      <header className="cv2-modal-header"><h3 id="cv2-history-title">从 Custom 历史导入</h3>
        <button type="button" disabled={busy === "save"} onClick={onClose}>关闭</button></header>
      <div className="cv2-modal-body">
        {history.error && <div role="alert">{history.error}</div>}
        {message && <div role="alert">{message}</div>}
        {!group && <>
          <div aria-live="polite">{history.listing?.ready
            ? history.listing.groups.length + " 个差异组 · " + history.listing.pendingRuns + " 个批次待导入"
            : history.error ? "历史列表暂不可用" : "正在扫描历史批次…"}</div>
          {history.listing?.groups.map(item => <section key={item.key} className="cv2-history-group">
            <div><strong>{item.name}</strong><small>{item.artist} · {item.runs} 批 · {item.rows} 对 · {item.blocked ? "整组校验未通过" : item.newRows ? item.newRows + " 对待导入" : "已导入"}</small></div>
            {item.artistId && item.experimentId && <button onClick={() => void onOpen(item.artistId!, item.experimentId!)}>打开原实验</button>}
            <button onClick={() => void validate(item)}>预览校验</button>
          </section>)}
        </>}
        {group && <>
          <div><strong>{group.name}</strong><small>{group.artist} · {group.rows} 对</small></div>
          {busy === "validate" && <p role="status">正在逐行核对基准和变体的生成请求…</p>}
          {preview && <>
            <p role="status">基准 {preview.direction} → 对比 {preview.direction === "A" ? "B" : "A"} · {preview.rows.length - preview.failed} / {preview.rows.length} 对通过
              {preview.failed > 0 ? "，整组暂不可导入" : preview.newRows ? "，可导入 " + preview.newRows + " 对" : "，已全部导入"}</p>
            <div>
              {(["promptDiff", "negativeDiff"] as const).map(key => {
                const diff = preview.recipe[key];
                if (!diff) return null;
                const words = [...diff.removed.map(x => "− " + x), ...diff.added.map(x => "+ " + x),
                  ...(diff.replaced ?? []).map(x => x.from + " → " + x.to)];
                return <small key={key}>{key === "promptDiff" ? "正面" : "负面"} · {words.join(" / ")}</small>;
              })}
              {Object.entries(preview.recipe.paramOverrides ?? {}).map(([k, value]) =>
                <small key={k}>{k} → {typeof value === "object" && value !== null ? value.value : String(value)}</small>)}
              {preview.recipe.vibe && <small>Vibe · {preview.recipe.vibe.mode === "image_vibe"
                ? "提取 " + preview.recipe.vibe.references + " 份内嵌素材"
                : preview.recipe.vibe.mode === "off" ? "关闭" : "沿用基准素材"}
                {preview.recipe.vibe.strengths && " · 强度 " + preview.recipe.vibe.strengths.join(" / ")}
                {preview.recipe.vibe.infoExtracted && " · 提取度 " + preview.recipe.vibe.infoExtracted.join(" / ")}</small>}
            </div>
            {preview.failed > 0 && <label><input type="checkbox" checked={onlyFailures} onChange={e => { setOnlyFailures(e.target.checked); setLimit(30); }} /> 只看未通过的行</label>}
            {rows.slice(0, limit).map(row => <div key={row.id} className="cv2-history-row">
              <img loading="lazy" src={thumbUrl(row.base, 96)} alt="基准" />
              <img loading="lazy" src={thumbUrl(row.result, 96)} alt="对比" />
              <div><strong>{row.run}</strong><small>Seed {row.seed} · {row.error ?? (row.existing ? "已导入 · 校验通过" : "校验通过")}</small></div>
            </div>)}
            {rows.length > limit && <button onClick={() => setLimit(limit + 30)}>显示更多（剩余 {rows.length - limit} 对）</button>}
          </>}
        </>}
      </div>
      <footer className="cv2-modal-footer">
        {!group && <button onClick={() => void history.refresh()}>刷新列表</button>}
        {group && <>
          <button disabled={busy === "save"} onClick={() => { version.current++; setBusy(null); setMessage(""); setGroup(null); }}>返回列表</button>
          {group.artistId && group.experimentId && <button disabled={!!busy} onClick={() => void onOpen(group.artistId!, group.experimentId!)}>打开原实验</button>}
          {message && <button disabled={!!busy} onClick={() => void validate(group)}>重新校验</button>}
          <button className="btn-primary" disabled={!!busy || !preview?.token || !!preview.failed} onClick={() => void save()}>
            {busy === "save" ? "正在导入…" : group.experimentId ? "确认追加到原实验" : "确认导入"}
          </button>
        </>}
      </footer>
    </dialog>
  );
}
