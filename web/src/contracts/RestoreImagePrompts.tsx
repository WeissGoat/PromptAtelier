import { useEffect, useState } from "react";
import { RestorePromptDiff } from "./RestorePromptDiff";

import { errorMessage, thumbUrl } from "../api/client";
import { contractsApi } from "./api";
import { frameCharacterOrder, orderBlockKeys } from "./analysis";
import { blockLabel } from "./FrameCard";
import type { ContractFrame, ContractResultImage, ContractSources, FormatSummary } from "./types";

type Props = {
  contractId: string;
  frame: ContractFrame;
  fileHash: string;
  sources: ContractSources;
  profile: FormatSummary;
  image: ContractResultImage;
  onBack(): void;
  onSave(prompts: Record<string, string>, hash: string): Promise<void>;
  saveError: string;
};


export function RestoreImagePrompts({ contractId, frame, fileHash, sources, profile, image, onBack, onSave, saveError }: Props) {
  const [snapshot, setSnapshot] = useState<Awaited<ReturnType<typeof contractsApi.imagePrompts>> | null>(null);
  const [error, setError] = useState("");
  const [saving, setSaving] = useState(false);
  const [editedNegative, setEditedNegative] = useState<string | null>(null);
  useEffect(() => {
    let active = true;
    contractsApi.imagePrompts(contractId, image).then(data => {
      if (active) setSnapshot(data);
    }).catch(err => { if (active) setError(errorMessage(err)); });
    return () => { active = false; };
  }, [contractId, image]);

  // The frame save API patches named blocks. Empty values explicitly remove blocks added since this image.
  const prompts = { ...snapshot?.prompts };
  if (editedNegative !== null && snapshot?.source !== "contract") prompts.negative = editedNegative;
  const keys = new Set([...Object.keys(frame.prompts), ...Object.keys(prompts)]);
  const blocks = orderBlockKeys([...keys], frameCharacterOrder(frame, sources)).map(key => ({
    key, before: frame.prompts[key] ?? "", after: prompts[key] ?? "",
  }));
  const changes = blocks.filter(change => change.before !== change.after);
  const canEditNegative = snapshot?.source !== "contract" && !!snapshot?.prompts.negative;

  async function save() {
    setSaving(true);
    try {
      await onSave(Object.fromEntries(changes.map(change => [change.key, change.after])), fileHash);
    } finally {
      setSaving(false);
    }
  }

  return <div aria-label="回退此帧提示词" aria-modal="true" className="ct-modal" role="dialog">
    <div className="ct-modal-card">
      <header className="ct-row ct-restore-header">
        <img alt="所选旧图" width={64} height={64} style={{ objectFit: "contain" }} src={thumbUrl(image.path, 160)} />
        <div><h2>回退 {frame.id} 的提示词</h2><small title={image.run}>{image.artist || image.run}</small></div>
      </header>
      {image.source_contract_id && <small>来自 {image.source_contract_id} · 确认后只更新本契约这一帧的提示词。</small>}
      {frame.locked && <p role="alert">此帧已锁定。</p>}
      {error || saveError ? <p role="alert">{error || saveError}</p> : null}
      {!snapshot && !error && <p>正在查找图片对应的提示词…</p>}
      {snapshot && <>
        <p>{snapshot.source === "contract" ? "已找到出图时的契约提示词。"
          : snapshot.source === "submitted" ? "已从这张旧图的生成任务找回提交词，原文换行可能已合并。"
          : "已从同帧同版本的其他批次找回提交词，并核对了两张图的画风和最终提示词。原文换行可能已合并。"}</p>
        <div className="ct-import-changes ct-restore-changes">
          {!changes.length && <p>此图的词块内容与当前帧一致。回退词块会保留当前帧的角色顺序和画幅。</p>}
          {blocks.filter(block => block.before !== block.after || (block.key === "negative" && canEditNegative))
            .map(({ key, before, after }) => <section key={key} aria-label={blockLabel(key, sources)}>
              <h3>{blockLabel(key, sources)}</h3>
              <RestorePromptDiff before={before} after={after} profile={profile} />
              {key === "negative" && canEditNegative && <details>
                <summary>手动调整负面词</summary>
                <label className="field">
                  <span>写回契约的负面词</span>
                  <textarea rows={3} value={after} disabled={saving}
                    onChange={event => setEditedNegative(event.target.value)} />
                  <small>如果当时在生成面板追加过负面词，可以在这里删去。</small>
                </label>
              </details>}
            </section>)}
        </div>
      </>}
      <div className="ct-row">
        <button className="primary" type="button" disabled={!snapshot || !changes.length || saving || frame.locked} onClick={() => void save()}>确认回退此帧</button>
        <button type="button" disabled={saving} onClick={onBack}>返回图片</button>
      </div>
    </div>
  </div>;
}
