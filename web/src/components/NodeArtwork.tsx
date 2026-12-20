import { useState } from "react";

import { imageUrl, nodePreviewUrl, thumbUrl } from "../api/client";
import type { NodePoolCandidate } from "../api/types";
import type { CoverLookup } from "../nodes/catalog";
import { NodePoster } from "./NodePoster";

// 目录有图时优先使用原始预览，历史图只用于补缺，并在卡片上明确标注。
export function NodeArtwork({ node, lookup, label, size = 320, className = "", onZoom, fallbackHistory }: {
  node: NodePoolCandidate;
  lookup: CoverLookup;
  fallbackHistory?: string;
  label: string;
  size?: number;
  className?: string;
  onZoom?: (src: string) => void;
}) {
  const [failed, setFailed] = useState<string[]>([]);
  const preview = node.has_preview !== false ? nodePreviewUrl(node.ref, size) : "";
  const history = lookup(node) ?? fallbackHistory;
  const local = preview && !failed.includes(preview);
  const src = local ? preview : history ? thumbUrl(history, size) : "";
  const hasImage = Boolean(src && !failed.includes(src));
  const contents = hasImage ? (
    <>
      <img alt={label + (local ? " 预览图" : " 历史出图")} decoding="async" loading="lazy" onError={() => setFailed((old) => [...old, src])} src={src} />
      {!local ? <span className="node-art-history">历史</span> : null}
    </>
  ) : (
    <NodePoster id={node.relative || node.ref} label={label} member />
  );
  const classes = `node-art ${className}`;
  if (onZoom && hasImage) {
    return <button aria-label={`查看 ${label} 预览大图`} className={classes} onClick={() => onZoom(local ? nodePreviewUrl(node.ref, 0) : imageUrl(history!))} type="button">{contents}</button>;
  }
  return <span className={classes}>{contents}</span>;
}
