import { useEffect, useState } from "react";

import { ApiClientError, errorMessage } from "../api/client";
import { frameCharacterOrder, orderBlockKeys } from "./analysis";
import { contractsApi } from "./api";
import { blockLabel } from "./FrameCard";
import { RestorePromptDiff } from "./RestorePromptDiff";
import type { ContractDetail, ContractFrame, ContractResultImage } from "./types";

type Snapshot = Awaited<ReturnType<typeof contractsApi.imagePrompts>>;

export function previousVersion(image: ContractResultImage, history: ContractResultImage[]) {
  let previous: ContractResultImage | undefined;
  for (const candidate of history) {
    if (candidate.frame_id === image.frame_id && candidate.prompt_hash && candidate.prompt_hash !== image.prompt_hash
      && candidate.created_at < image.created_at && (!previous || candidate.created_at > previous.created_at)) {
      previous = candidate;
    }
  }
  return previous;
}

async function snapshotFor(id: string, image: ContractResultImage, frame: ContractFrame, label: string): Promise<Snapshot> {
  try {
    return await contractsApi.imagePrompts(id, image);
  } catch (err) {
    if (err instanceof ApiClientError && err.code === "contract_prompts_unavailable" && image.prompt_hash === frame.prompt_hash) {
      return { source: "contract", prompts: frame.prompts };
    }
    throw new Error(label + "提示词读取失败。" + errorMessage(err));
  }
}

export function ImageVersionDiff({ detail, frame, image, history }: {
  detail: ContractDetail; frame: ContractFrame; image: ContractResultImage; history: ContractResultImage[];
}) {
  const previous = previousVersion(image, history);
  const [pair, setPair] = useState<[Snapshot, Snapshot] | null>(null);
  const [error, setError] = useState("");
  const [attempt, setAttempt] = useState(0);
  useEffect(() => {
    if (!previous || !image.prompt_hash) return;
    let active = true;
    setPair(null);
    setError("");
    Promise.all([snapshotFor(detail.id, previous, frame, "上一版"), snapshotFor(detail.id, image, frame, "这张图的")])
      .then(data => { if (active) setPair(data); })
      .catch(err => { if (active) setError(errorMessage(err)); });
    return () => { active = false; };
  }, [detail.id, previous, image, frame, attempt]);

  const [before, after] = pair ?? [];
  const keys = orderBlockKeys([...new Set([...Object.keys(before?.prompts ?? {}), ...Object.keys(after?.prompts ?? {})])],
    frameCharacterOrder(frame, detail.sources)).filter(key => (before?.prompts[key] ?? "") !== (after?.prompts[key] ?? ""));
  return <section className="ct-image-version-diff" aria-label="与上一版的提示词差异">
    <h3>与上一版的提示词差异</h3>
    {!image.prompt_hash ? <p>这张图缺少提示词版本记录。</p> : !previous ? <p>这一帧没有更早的出图版本可对照。</p> : <>
      <small title={previous.run}>上一版出图于 {new Date(previous.created_at * 1000).toLocaleString()}</small>
      {error ? <p role="alert">{error} <button type="button" onClick={() => setAttempt(n => n + 1)}>重试</button></p>
        : !before || !after ? <p role="status">正在读取两个版本的提示词…</p> : <>
          {(before.source !== "contract" || after.source !== "contract") &&
            <p className="muted">使用了旧图生成任务的提交词，换行可能已合并，负面词可能包含面板追加项。</p>}
          {keys.length ? keys.map(key => <div className="ct-version-block" key={key}>
            <h4>{blockLabel(key, detail.sources)}</h4>
            <RestorePromptDiff before={before.prompts[key] ?? ""} after={after.prompts[key] ?? ""}
              profile={detail.profile} beforeLabel="上一版" afterLabel="这张图" />
          </div>) : <p>两个版本的词块内容一致。角色提交顺序或画幅变化也会产生新版本。</p>}
        </>}
    </>}
  </section>;
}
