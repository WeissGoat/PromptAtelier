import { ImageOff, X } from "lucide-react";
import { useEffect, useState } from "react";

import { imageUrl, nodePreviewUrl, thumbUrl } from "../api/client";

type Props = {
  nodeRef: string;
  name: string;
  /** 列表接口已经告诉我们有没有图；不知道时（undefined）先试着加载，404 再显示占位。 */
  hasPreview?: boolean;
  historyPath?: string;
  onPreviewMissing?: (ref: string) => void;
  size?: number;
  className?: string;
  /** 点击看大图；关掉时只显示缩略图。 */
  zoomable?: boolean;
};

export function ImageLightbox({ src, title, onClose }: { src: string; title: string; onClose(): void }) {
  useEffect(() => {
    function onKey(event: KeyboardEvent) {
      if (event.key === "Escape") onClose();
    }
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose]);
  return (
    <div aria-label={`${title} 大图`} aria-modal="true" className="image-lightbox" onClick={onClose} role="dialog">
      <figure onClick={(event) => event.stopPropagation()}>
        <img alt={title} src={src} />
        <figcaption>
          <span>{title}</span>
          <button aria-label="关闭大图" className="icon-button" onClick={onClose} type="button"><X size={16} /></button>
        </figcaption>
      </figure>
    </div>
  );
}

/** 先看节点目录，有缺图或损坏的图片时尝试历史生成图。 */
export function NodePreviewImage({ nodeRef, name, hasPreview, historyPath, onPreviewMissing, size = 240, className = "", zoomable = true }: Props) {
  const [failed, setFailed] = useState<string[]>([]);
  const [open, setOpen] = useState(false);
  useEffect(() => { setFailed([]); setOpen(false); }, [nodeRef]);

  const preview = nodePreviewUrl(nodeRef, size);
  const local = hasPreview !== false && !failed.includes(preview);
  const src = local ? preview : historyPath ? thumbUrl(historyPath, size) : "";
  if (!src || failed.includes(src)) {
    return (
      <span aria-label={`${name} 没有预览图`} className={`node-preview node-preview-empty ${className}`} role="img" title="节点目录里没有图片">
        <ImageOff size={16} />
      </span>
    );
  }
  const image = (
    <>
      <img alt={name + (local ? " 预览图" : " 历史出图")} decoding="async" loading="lazy" onError={() => {
        setFailed((old) => [...old, src]);
        if (local) onPreviewMissing?.(nodeRef);
      }} src={src} />
      {!local ? <span className="node-art-history">历史</span> : null}
    </>
  );
  if (!zoomable) return <span className={`node-preview ${className}`}>{image}</span>;
  return (
    <>
      <button
        aria-label={`查看 ${name} 预览大图`}
        className={`node-preview ${className}`}
        onClick={(event) => {
          event.stopPropagation();
          setOpen(true);
        }}
        type="button"
      >
        {image}
      </button>
      {open ? <ImageLightbox onClose={() => setOpen(false)} src={local ? nodePreviewUrl(nodeRef, 0) : imageUrl(historyPath!)} title={name} /> : null}
    </>
  );
}
