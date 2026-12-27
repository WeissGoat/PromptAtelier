import { useEffect, useState } from "react";
import { contractsApi } from "./api";
import { FrameStage } from "./FrameStage";
import type { ContractSummary } from "./types";

type Props = { id: string; summary?: ContractSummary; frame: string | null };

/** 在来源与校验完成前展示磁盘正文。编辑、生成等操作仍使用完整详情。 */
export function ContractOpening({ id, summary, frame }: Props) {
  const [preview, setPreview] = useState<Awaited<ReturnType<typeof contractsApi.preview>>>();
  useEffect(() => {
    let active = true;
    const timer = window.setTimeout(() => {
      contractsApi.preview(id, frame).then(data => {
        if (active) setPreview(data);
      }).catch(() => { /* 由完整详情请求报告错误。 */ });
    }, 100);
    return () => { active = false; window.clearTimeout(timer); };
  }, [id, frame]);
  const count = preview?.frame_count ?? summary?.frame_count;
  return <div className="ct-opening" aria-busy="true">
    <header className="ct-head">
      <div className="ct-head-title">
        <h2>{preview?.title || summary?.title || id}</h2>
        <small role="status" className="muted">
          {count != null && `${count} 帧 · `}{preview ? "正在读取来源并校验提示词…" : "正在读取契约…"}
        </small>
      </div>
    </header>
    {preview?.requirements && <blockquote className="ct-requirements">{preview.requirements}</blockquote>}
    {preview?.frames.map(item => <div className="ct-frame" key={item.id}>
      <strong>{item.id} · {item.title}</strong> <FrameStage stage={item.stage} />
      <pre className="ct-raw">{item.positive}</pre>
    </div>)}
  </div>;
}
