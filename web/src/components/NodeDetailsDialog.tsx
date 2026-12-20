import { ArrowUpRight, ChevronLeft, ChevronRight, History, RefreshCw, X } from "lucide-react";
import { useEffect, useState, type ReactNode } from "react";

import { apiGet, errorMessage, thumbUrl } from "../api/client";
import type { HistoryImage, HistorySearchResponse, NodePoolCandidate } from "../api/types";
import type { OpenHistoryForNode } from "../history/historyFilter";
import { roleNames, type CoverLookup, type Source } from "../nodes/catalog";
import { PinGroupCover } from "./NodeGroupCover";
import type { NodeRole } from "../nodes/types";
import { ImageDetailDialog } from "./ImageDetailDialog";
import { NodeArtwork } from "./NodeArtwork";
import { NodeDialog } from "./NodeDialog";
import { ImageLightbox } from "./NodePreviewImage";

type Props = {
  role: NodeRole;
  groupSource?: Source;
  node: NodePoolCandidate;
  lookup: CoverLookup;
  position: number;
  count: number;
  onStep: (delta: number) => void;
  onClose: () => void;
  onOpenHistory?: OpenHistoryForNode;
  children?: ReactNode;
};

const PAGE = 24;

export function NodeDetailsDialog({ role, groupSource, node, lookup, position, count, onStep, onClose, onOpenHistory, children }: Props) {
  const [preview, setPreview] = useState("");
  const [imageIndex, setImageIndex] = useState<number | null>(null);
  const viewing = Boolean(preview) || imageIndex !== null;
  const { name, ref } = node;
  const [images, setImages] = useState<HistoryImage[]>([]);
  const [total, setTotal] = useState<number>();
  const [indexing, setIndexing] = useState(false);
  const [offset, setOffset] = useState(0);
  const [retry, setRetry] = useState(0);
  const [busy, setBusy] = useState(true);
  const [error, setError] = useState("");

  useEffect(() => {
    let active = true;
    const params = new URLSearchParams({
      nodes: JSON.stringify([{ role, ref, name }]), limit: String(PAGE), offset: String(offset),
    });
    setBusy(true);
    setError("");
    // 连按方向键浏览时，只查询停留的节点。
    const timer = window.setTimeout(() => {
      void apiGet<HistorySearchResponse>(`/history/search?${params}`).then((result) => {
        if (!active) return;
        setImages((previous) => offset ? [...previous, ...result.images] : result.images);
        setTotal(result.total);
        setIndexing(Boolean(result.indexing?.running));
      }).catch((reason) => {
        if (active) setError(errorMessage(reason));
      }).finally(() => {
        if (active) setBusy(false);
      });
    }, offset ? 0 : 100);
    return () => { active = false; window.clearTimeout(timer); };
  }, [role, ref, name, offset, retry]);

  useEffect(() => {
    if (viewing) return;
    function move(event: KeyboardEvent) {
      if (event.altKey || event.metaKey || event.ctrlKey) return;
      if (event.key === "ArrowLeft" && position > 0) onStep(-1);
      if (event.key === "ArrowRight" && position + 1 < count) onStep(1);
    }
    document.addEventListener("keydown", move);
    return () => document.removeEventListener("keydown", move);
  }, [count, position, onStep, viewing]);

  return (
    <NodeDialog childOpen={viewing} className="node-details" label={`节点详情 · ${name}`} onClose={onClose}>
      <header className="node-dialog-head">
        <h2>{roleNames[role]}节点详情</h2>
        <div className="node-detail-steps">
          <button aria-label="上一个节点" className="icon-button btn-ghost" disabled={position <= 0} onClick={() => onStep(-1)} title="上一个节点 (←)" type="button"><ChevronLeft size={18} /></button>
          <span>{position + 1} / {count}</span>
          <button aria-label="下一个节点" className="icon-button btn-ghost" disabled={position + 1 >= count} onClick={() => onStep(1)} title="下一个节点 (→)" type="button"><ChevronRight size={18} /></button>
        </div>
        <button aria-label="关闭节点详情" className="icon-button btn-ghost" onClick={onClose} type="button"><X size={19} /></button>
      </header>
      <div className="node-details-body">
        <aside>
          <NodeArtwork className="node-detail-cover" label={name} lookup={lookup} node={node} fallbackHistory={images[0]?.path} onZoom={setPreview} size={640} />
          <div className="node-details-copy">
            <h3>{name}</h3>
            <p title={ref}>{node.relative || ref}</p>
            <div className="node-details-actions">
              {groupSource && node.has_preview ? <PinGroupCover role={role} cover={{ kind: "preview", value: ref }} source={groupSource} /> : null}
              {children}
            </div>
          </div>
        </aside>
        <section aria-label="节点历史出图" className="node-detail-gallery">
          <header>
            <History size={16} />
            <h3>出图历史</h3>
            {total !== undefined ? <span>{total} 张</span> : null}
            {onOpenHistory ? (
              <button className="btn-ghost btn-sm" onClick={() => onOpenHistory({ role, ref, name })} type="button">全部历史 <ArrowUpRight size={14} /></button>
            ) : null}
          </header>
          {indexing ? <p className="muted">正在整理历史记录，部分图片稍后可见。</p> : null}
          <div className="node-detail-thumbs">
            {images.map((image, index) => (
              <div className="node-history-tile" key={image.path}>
                <button aria-label={`查看历史图 ${index + 1}`} onClick={() => setImageIndex(index)} title={image.run_name || image.filename} type="button">
                  <img alt={image.filename} decoding="async" loading="lazy" src={thumbUrl(image.path)} />
                </button>
                {groupSource ? <PinGroupCover role={role} cover={{ kind: "history", value: image.path }} index={index} source={groupSource} /> : null}
              </div>
            ))}
          </div>
          {busy ? <p className="node-browser-info" role="status">正在读取历史出图…</p>
            : error ? <div className="node-browser-info" role="alert">{error}<button onClick={() => setRetry((n) => n + 1)} type="button">重试</button></div>
            : !images.length ? <div className="node-browser-info"><History size={27} />暂时没有这个节点的历史出图</div>
            : images.length < (total ?? 0) ? <button className="node-more" onClick={() => setOffset(images.length)} type="button">加载更多 · 还剩 {(total ?? 0) - images.length} 张</button> : null}
          {indexing && !busy ? <button className="node-more" onClick={() => { setOffset(0); setRetry((n) => n + 1); }} type="button"><RefreshCw size={14} /> 刷新</button> : null}
        </section>
      </div>
      {preview ? <ImageLightbox onClose={() => setPreview("")} src={preview} title={name} /> : null}
      {imageIndex !== null ? (
        <ImageDetailDialog
          initialIndex={imageIndex}
          items={images.map((image) => ({ path: image.path, name: image.filename, badge: image.run_name }))}
          onClose={() => setImageIndex(null)}
        />
      ) : null}
    </NodeDialog>
  );
}
