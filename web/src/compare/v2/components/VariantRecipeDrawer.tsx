import {
  ArrowDown,
  ArrowUp,
  Copy,
  Eye,
  EyeOff,
  Plus,
  Sparkles,
  Trash2,
  X,
} from "lucide-react";
import { useEffect, useMemo, useState } from "react";

import { computeTagDiff, tokenizePrompt } from "../../tagDiff";
import { resolveCellEffective, formatVariantBadges, type SweepKind } from "../diffEngine";
import { RoleEditor, type BindRole } from "./RoleEditor";
import { PositionEditor, type PatchCell } from "./PositionEditor";
import type { CompareExperiment, NumericOverride, VariantSpec, VibeOverride } from "../types";

type VariantRecipeDrawerProps = {
  isOpen: boolean;
  sweepModalOpen: boolean;
  experiment: CompareExperiment;
  onClose: () => void;
  onPatchCell?: PatchCell;
  onBindRole?: BindRole;
  onCloseSweep: () => void;
  onAddVariant: (partial?: Partial<VariantSpec>) => string;
  onAddSweep: (kind: SweepKind, expression: string) => void;
  onUpdateVariant: (variantId: string, patch: Partial<VariantSpec>, immediate?: boolean) => void;
  onDuplicateVariant: (variantId: string) => void;
  onRemoveVariant: (variantId: string) => void;
  onReorderVariants: (sourceIdx: number, targetIdx: number) => void;
};

function parseTagList(raw: string): string[] {
  return tokenizePrompt(raw);
}

export function VariantRecipeDrawer({
  isOpen,
  sweepModalOpen,
  experiment,
  onClose,
  onCloseSweep,
  onAddVariant,
  onAddSweep,
  onPatchCell,
  onBindRole,
  onUpdateVariant,
  onDuplicateVariant,
  onRemoveVariant,
  onReorderVariants,
}: VariantRecipeDrawerProps) {
  const [selectedId, setSelectedId] = useState<string>(
    experiment.variants.find((v) => v.role !== "baseline")?.id ?? experiment.variants[0]?.id ?? "",
  );
  const [addedDraft, setAddedDraft] = useState("");
  const [removedDraft, setRemovedDraft] = useState("");
  const [negAddedDraft, setNegAddedDraft] = useState("");
  const [negRemovedDraft, setNegRemovedDraft] = useState("");
  const [strengthsDraft, setStrengthsDraft] = useState("");
  const [ieDraft, setIeDraft] = useState("");

  // Prompt direct-edit helper
  const [directEditOpen, setDirectEditOpen] = useState(false);
  const [directCaseId, setDirectCaseId] = useState<string>(experiment.cases[0]?.id ?? "");
  const [directPromptText, setDirectPromptText] = useState("");
  const [extractionError, setExtractionError] = useState("");

  // Parameter sweep modal state
  const [sweepKind, setSweepKind] = useState<SweepKind>("vibe_strength");
  const [sweepExpr, setSweepExpr] = useState("off, 0.1, 0.2, 0.3, 0.4");

  const selectedVariant = useMemo(
    () => experiment.variants.find((v) => v.id === selectedId) ?? experiment.variants[0] ?? null,
    [experiment.variants, selectedId],
  );

  useEffect(() => {
    if (!selectedVariant) return;
    setSelectedId(selectedVariant.id);
    setAddedDraft((selectedVariant.promptDiff?.added ?? []).join(", "));
    setRemovedDraft((selectedVariant.promptDiff?.removed ?? []).join(", "));
    setNegAddedDraft((selectedVariant.negativeDiff?.added ?? []).join(", "));
    setNegRemovedDraft((selectedVariant.negativeDiff?.removed ?? []).join(", "));
    if (selectedVariant.vibeOverride?.mode === "adjust_source") {
      setStrengthsDraft((selectedVariant.vibeOverride.strengths ?? []).join(", "));
      setIeDraft((selectedVariant.vibeOverride.infoExtracted ?? []).join(", "));
    } else {
      setStrengthsDraft("");
      setIeDraft("");
    }
    setDirectEditOpen(false);
  }, [experiment.id, selectedVariant?.id]);

  function commitTagLists(key: "promptDiff" | "negativeDiff", nextAdded: string, nextRemoved: string) {
    if (!selectedVariant) return;
    const original = selectedVariant[key];
    const added = parseTagList(nextAdded);
    const removed = parseTagList(nextRemoved);
    if (added.join(", ") === (original?.added ?? []).join(", ") &&
        removed.join(", ") === (original?.removed ?? []).join(", ")) return;
    const hasRules = added.length || removed.length || original?.replaced?.length || original?.regexReplaces?.length || original?.positionEdits?.length;
    onUpdateVariant(
      selectedVariant.id,
      { [key]: hasRules ? { ...original, added, removed } : undefined },
      true,
    );
  }

  function updateNumericParam(key: "scale" | "cfg_rescale", rawMode: string, rawVal: string) {
    if (!selectedVariant) return;
    const nextPo = { ...(selectedVariant.paramOverrides ?? {}) };
    if (rawMode === "inherit") {
      delete nextPo[key];
    } else {
      const num = Number(rawVal);
      if (Number.isFinite(num)) {
        nextPo[key] = { mode: rawMode as NumericOverride["mode"], value: num };
      }
    }
    onUpdateVariant(
      selectedVariant.id,
      { paramOverrides: Object.keys(nextPo).length > 0 ? nextPo : undefined },
      true,
    );
  }

  function commitVibe(mode: VibeOverride["mode"], sText: string, iText: string) {
    if (!selectedVariant) return;
    if (mode === "inherit") {
      onUpdateVariant(selectedVariant.id, { vibeOverride: { mode: "inherit" } }, true);
      return;
    }
    if (mode === "off") {
      onUpdateVariant(selectedVariant.id, { vibeOverride: { mode: "off" } }, true);
      return;
    }
    const strengths = sText
      .split(/[,，\s]+/)
      .map((x) => Number(x.trim()))
      .filter((x) => Number.isFinite(x));
    const infoExtracted = iText
      .split(/[,，\s]+/)
      .map((x) => Number(x.trim()))
      .filter((x) => Number.isFinite(x));
    onUpdateVariant(
      selectedVariant.id,
      {
        vibeOverride: {
          mode: "adjust_source",
          ...(strengths.length > 0 ? { strengths } : {}),
          ...(infoExtracted.length > 0 ? { infoExtracted } : {}),
        },
      },
      true,
    );
  }

  function openDirectPromptExtractor() {
    if (!selectedVariant) return;
    const targetCase = experiment.cases.find((c) => c.id === directCaseId) ?? experiment.cases[0];
    if (!targetCase) return;
    setDirectCaseId(targetCase.id);
    setDirectPromptText(resolveCellEffective(targetCase, selectedVariant).effectivePrompt);
    setExtractionError("");
    setDirectEditOpen(true);
  }

  function applyDirectPromptExtraction() {
    if (!selectedVariant) return;
    const targetCase = experiment.cases.find((c) => c.id === directCaseId) ?? experiment.cases[0];
    if (!targetCase) return;
    const base = resolveCellEffective(targetCase, { ...selectedVariant, promptDiff: undefined }).effectivePrompt;
    const target = tokenizePrompt(directPromptText).join(", ");
    const reproducesTarget = (recipe: VariantSpec["promptDiff"]) =>
      tokenizePrompt(resolveCellEffective(targetCase, { ...selectedVariant, promptDiff: recipe }).effectivePrompt).join(", ") === target;
    if (reproducesTarget(selectedVariant.promptDiff)) {
      setDirectEditOpen(false);
      return;
    }
    const { added, removed } = computeTagDiff(base, directPromptText);
    let recipe: VariantSpec["promptDiff"] = { added, removed };
    if (!reproducesTarget(recipe)) {
      const count = Math.min(added.length, removed.length);
      recipe = {
        added: added.slice(count), removed: removed.slice(count),
        replaced: removed.slice(0, count).map((from, index) => ({ from, to: added[index] })),
      };
      if (!reproducesTarget(recipe)) {
        setExtractionError("请用「提示词位置」选择连续词块和落点。已保留原配方。");
        return;
      }
    }
    setAddedDraft(recipe.added.join(", "));
    setRemovedDraft(recipe.removed.join(", "));
    onUpdateVariant(
      selectedVariant.id,
      {
        promptDiff: added.length || removed.length ? recipe : undefined,
      },
      true,
    );
    setDirectEditOpen(false);
  }

  return (
    <>
      {isOpen ? (
        <section className="cv2-recipe-drawer" data-testid="cv2-recipe-drawer">
          <div className="cv2-drawer-header">
            <div className="cv2-drawer-title">
              <strong>变体配方编辑器</strong>
              <span className="cv2-hint">角色与位置修改先预览整列，应用后重新计算每格 Diff</span>
            </div>
            <div className="cv2-drawer-header-actions">
              <button
                className="cv2-btn primary compact"
                onClick={() => {
                  const newId = onAddVariant();
                  setSelectedId(newId);
                }}
                type="button"
              >
                <Plus size={13} /> 新增变体列
              </button>
              <button className="cv2-icon-btn" onClick={onClose} title="收起配方抽屉" type="button">
                <X size={16} />
              </button>
            </div>
          </div>

          <div className="cv2-drawer-body">
            <div className="cv2-variant-list-pane">
              {experiment.variants.map((variant, idx) => {
                const badges = formatVariantBadges(variant);
                return (
                  <div
                    className={`cv2-variant-list-item ${variant.id === selectedVariant?.id ? "active" : ""}`}
                    key={variant.id}
                    onClick={() => setSelectedId(variant.id)}
                  >
                    <div className="cv2-variant-item-top">
                      <span className="cv2-variant-item-name">
                        {variant.role === "baseline" ? "基准 · " : ""}
                        {variant.name}
                      </span>
                      <div className="cv2-variant-item-btns" onClick={(e) => e.stopPropagation()}>
                        <button
                          className="cv2-icon-btn xs"
                          disabled={idx === 0}
                          onClick={() => onReorderVariants(idx, idx - 1)}
                          title="左移"
                          type="button"
                        >
                          <ArrowUp size={11} />
                        </button>
                        <button
                          className="cv2-icon-btn xs"
                          disabled={idx === experiment.variants.length - 1}
                          onClick={() => onReorderVariants(idx, idx + 1)}
                          title="右移"
                          type="button"
                        >
                          <ArrowDown size={11} />
                        </button>
                        <button
                          className="cv2-icon-btn xs"
                          onClick={() => onUpdateVariant(variant.id, { visible: !variant.visible }, true)}
                          title={variant.visible ? "隐藏列" : "显示列"}
                          type="button"
                        >
                          {variant.visible ? <Eye size={11} /> : <EyeOff size={11} />}
                        </button>
                        <button
                          className="cv2-icon-btn xs"
                          onClick={() => onDuplicateVariant(variant.id)}
                          title="复制列"
                          type="button"
                        >
                          <Copy size={11} />
                        </button>
                        {experiment.variants.length > 1 ? (
                          <button
                            className="cv2-icon-btn xs danger"
                            onClick={() => onRemoveVariant(variant.id)}
                            title="删除列"
                            type="button"
                          >
                            <Trash2 size={11} />
                          </button>
                        ) : null}
                      </div>
                    </div>
                    <div className="cv2-badges-wrap">
                      {badges.slice(0, 4).map((b, bIdx) => (
                        <span className={`cv2-badge ${b.tone}`} key={bIdx}>
                          {b.text}
                        </span>
                      ))}
                      {badges.length > 4 ? <span className="cv2-badge muted">+{badges.length - 4}</span> : null}
                    </div>
                  </div>
                );
              })}
            </div>

            {selectedVariant ? (
              <div className="cv2-variant-editor-pane">
                <div className="cv2-editor-row">
                  <label className="cv2-field">
                    <span>变体名称</span>
                    <input
                      className="cv2-input"
                      onChange={(e) => onUpdateVariant(selectedVariant.id, { name: e.target.value })}
                      value={selectedVariant.name}
                    />
                  </label>
                  <label className="cv2-field small">
                    <span>角色</span>
                    <select
                      className="cv2-input"
                      onChange={(e) =>
                        onUpdateVariant(
                          selectedVariant.id,
                          { role: e.target.value as VariantSpec["role"] },
                          true,
                        )
                      }
                      value={selectedVariant.role}
                    >
                      <option value="baseline">对照组 (Baseline)</option>
                      <option value="variant">实验变体 (Variant)</option>
                    </select>
                  </label>
                </div>

                {selectedVariant.role !== "baseline" && (
                  <RoleEditor key={"role-" + selectedVariant.id} experiment={experiment} variant={selectedVariant}
                    onBind={onBindRole} onUpdate={roleEdit => onUpdateVariant(selectedVariant.id, { roleEdit }, true)} />
                )}
                {selectedVariant.role !== "baseline" && (
                  <PositionEditor key={selectedVariant.id} experiment={experiment} variant={selectedVariant}
                    onUpdate={patch => onUpdateVariant(selectedVariant.id, patch, true)} onPatchCell={onPatchCell} />
                )}

                {/* Prompt Diff Section */}
                <div className="cv2-editor-block">
                  <div className="cv2-block-header">
                    <strong>正向提示词 Diff（逗号分隔 Tag）</strong>
                    {experiment.cases.length > 0 ? (
                      <button
                        className="cv2-link-btn"
                        onClick={openDirectPromptExtractor}
                        type="button"
                      >
                        从某张底图直接编辑提取 Diff
                      </button>
                    ) : null}
                  </div>

                  {directEditOpen ? (
                    <div className="cv2-direct-extract-box">
                      <div className="cv2-direct-extract-bar">
                        <span>参考底图：</span>
                        <select
                          className="cv2-input compact"
                          onChange={(e) => {
                            const cid = e.target.value;
                            setDirectCaseId(cid);
                            const c = experiment.cases.find((item) => item.id === cid);
                            if (c) {
                              setDirectPromptText(
                                resolveCellEffective(c, selectedVariant).effectivePrompt,
                              );
                            }
                          }}
                          value={directCaseId}
                        >
                          {experiment.cases.map((c) => (
                            <option key={c.id} value={c.id}>
                              {c.name}
                            </option>
                          ))}
                        </select>
                      </div>
                      <textarea
                        className="cv2-textarea"
                        onChange={(e) => { setDirectPromptText(e.target.value); setExtractionError(""); }}
                        rows={4}
                        value={directPromptText}
                      />
                      {extractionError && <small role="alert">{extractionError}</small>}
                      <div className="cv2-direct-actions">
                        <button
                          className="cv2-btn secondary compact"
                          onClick={() => setDirectEditOpen(false)}
                          type="button"
                        >
                          取消
                        </button>
                        <button
                          className="cv2-btn primary compact"
                          onClick={applyDirectPromptExtraction}
                          type="button"
                        >
                          自动计算并写入 Diff
                        </button>
                      </div>
                    </div>
                  ) : (
                    <div className="cv2-editor-grid-2">
                      <label className="cv2-field">
                        <span>+ 新增 Tag</span>
                        <input
                          className="cv2-input"
                          onBlur={() => commitTagLists("promptDiff", addedDraft, removedDraft)}
                          onChange={(e) => setAddedDraft(e.target.value)}
                          placeholder="例如：film grain, soft lighting"
                          value={addedDraft}
                        />
                      </label>
                      <label className="cv2-field">
                        <span>- 删除 Tag</span>
                        <input
                          className="cv2-input"
                          onBlur={() => commitTagLists("promptDiff", addedDraft, removedDraft)}
                          onChange={(e) => setRemovedDraft(e.target.value)}
                          placeholder="例如：shiny skin, bokeh"
                          value={removedDraft}
                        />
                      </label>
                    </div>
                  )}
                </div>

                {/* Negative Diff Section */}
                <div className="cv2-editor-block">
                  <div className="cv2-block-header">
                    <strong>负向提示词 Diff（可选）</strong>
                  </div>
                  <div className="cv2-editor-grid-2">
                    <label className="cv2-field">
                      <span>N+ 新增负向 Tag</span>
                      <input
                        className="cv2-input"
                        onBlur={() => commitTagLists("negativeDiff", negAddedDraft, negRemovedDraft)}
                        onChange={(e) => setNegAddedDraft(e.target.value)}
                        placeholder="可选"
                        value={negAddedDraft}
                      />
                    </label>
                    <label className="cv2-field">
                      <span>N- 删除负向 Tag</span>
                      <input
                        className="cv2-input"
                        onBlur={() => commitTagLists("negativeDiff", negAddedDraft, negRemovedDraft)}
                        onChange={(e) => setNegRemovedDraft(e.target.value)}
                        placeholder="可选"
                        value={negRemovedDraft}
                      />
                    </label>
                  </div>
                </div>

                {/* Generation Params Section */}
                <div className="cv2-editor-block">
                  <div className="cv2-block-header">
                    <strong>生成参数覆盖（未设置则继承每张底图原参数）</strong>
                  </div>
                  <div className="cv2-params-grid">
                    <label className="cv2-field">
                      <span>CFG Scale 模式</span>
                      <div className="cv2-combo">
                        <select
                          className="cv2-input"
                          onChange={(e) =>
                            updateNumericParam(
                              "scale",
                              e.target.value,
                              String(selectedVariant.paramOverrides?.scale?.value ?? 5.0),
                            )
                          }
                          value={selectedVariant.paramOverrides?.scale?.mode ?? "inherit"}
                        >
                          <option value="inherit">继承底图</option>
                          <option value="set">固定值</option>
                          <option value="delta">相对增减 (+/-)</option>
                        </select>
                        {selectedVariant.paramOverrides?.scale ? (
                          <input
                            className="cv2-input num"
                            onChange={(e) =>
                              updateNumericParam(
                                "scale",
                                selectedVariant.paramOverrides!.scale!.mode,
                                e.target.value,
                              )
                            }
                            step="0.5"
                            type="number"
                            value={selectedVariant.paramOverrides.scale.value}
                          />
                        ) : null}
                      </div>
                    </label>

                    <label className="cv2-field">
                      <span>CFG Rescale</span>
                      <div className="cv2-combo">
                        <select
                          className="cv2-input"
                          onChange={(e) =>
                            updateNumericParam(
                              "cfg_rescale",
                              e.target.value,
                              String(selectedVariant.paramOverrides?.cfg_rescale?.value ?? 0.5),
                            )
                          }
                          value={selectedVariant.paramOverrides?.cfg_rescale?.mode ?? "inherit"}
                        >
                          <option value="inherit">继承底图</option>
                          <option value="set">固定值</option>
                          <option value="delta">相对增减 (+/-)</option>
                        </select>
                        {selectedVariant.paramOverrides?.cfg_rescale ? (
                          <input
                            className="cv2-input num"
                            onChange={(e) =>
                              updateNumericParam(
                                "cfg_rescale",
                                selectedVariant.paramOverrides!.cfg_rescale!.mode,
                                e.target.value,
                              )
                            }
                            step="0.05"
                            type="number"
                            value={selectedVariant.paramOverrides.cfg_rescale.value}
                          />
                        ) : null}
                      </div>
                    </label>

                    <label className="cv2-field">
                      <span>采样器 (Sampler)</span>
                      <input
                        className="cv2-input"
                        onChange={(e) => {
                          const po = { ...(selectedVariant.paramOverrides ?? {}) };
                          if (e.target.value.trim()) po.sampler = e.target.value.trim();
                          else delete po.sampler;
                          onUpdateVariant(
                            selectedVariant.id,
                            { paramOverrides: Object.keys(po).length ? po : undefined },
                            true,
                          );
                        }}
                        placeholder="继承底图"
                        value={selectedVariant.paramOverrides?.sampler ?? ""}
                      />
                    </label>

                    <label className="cv2-field">
                      <span>Seed 覆盖</span>
                      <input
                        className="cv2-input"
                        onChange={(e) => {
                          const po = { ...(selectedVariant.paramOverrides ?? {}) };
                          const val = e.target.value.trim();
                          if (val === "") delete po.seed;
                          else if (Number.isFinite(Number(val))) po.seed = Number(val);
                          onUpdateVariant(
                            selectedVariant.id,
                            { paramOverrides: Object.keys(po).length ? po : undefined },
                            true,
                          );
                        }}
                        placeholder="继承底图"
                        type="number"
                        value={selectedVariant.paramOverrides?.seed ?? ""}
                      />
                    </label>
                  </div>
                </div>

                {/* Vibe Transfer Section */}
                <div className="cv2-editor-block">
                  <div className="cv2-block-header">
                    <strong>Vibe Transfer 策略</strong>
                  </div>
                  <div className="cv2-vibe-modes">
                    {(
                      [
                        ["inherit", "沿用底图 Vibe"],
                        ["off", "强制关闭 Vibe"],
                        ["adjust_source", "调节底图 Vibe 强度/提取度"],
                      ] as const
                    ).map(([mode, label]) => {
                      const activeMode = selectedVariant.vibeOverride?.mode ?? "inherit";
                      return (
                        <button
                          className={`cv2-chip-btn ${activeMode === mode ? "active" : ""}`}
                          key={mode}
                          onClick={() => commitVibe(mode, strengthsDraft, ieDraft)}
                          type="button"
                        >
                          {label}
                        </button>
                      );
                    })}
                  </div>

                  {selectedVariant.vibeOverride?.mode === "adjust_source" ? (
                    <div className="cv2-editor-grid-2" style={{ marginTop: 8 }}>
                      <label className="cv2-field">
                        <span>Vibe 强度 (strength，单值将广播到多张 Vibe)</span>
                        <input
                          className="cv2-input"
                          onBlur={() => commitVibe("adjust_source", strengthsDraft, ieDraft)}
                          onChange={(e) => setStrengthsDraft(e.target.value)}
                          placeholder="例如：0.25 或 0.15, 0.25"
                          value={strengthsDraft}
                        />
                      </label>
                      <label className="cv2-field">
                        <span>信息提取度 (information_extracted，可选)</span>
                        <input
                          className="cv2-input"
                          onBlur={() => commitVibe("adjust_source", strengthsDraft, ieDraft)}
                          onChange={(e) => setIeDraft(e.target.value)}
                          placeholder="例如：1.0 或 0.7"
                          value={ieDraft}
                        />
                      </label>
                    </div>
                  ) : null}
                </div>
              </div>
            ) : null}
          </div>
        </section>
      ) : null}

      {sweepModalOpen ? (
        <div className="cv2-modal-backdrop" onClick={onCloseSweep} role="dialog">
          <div className="cv2-modal small" onClick={(e) => e.stopPropagation()}>
            <div className="cv2-modal-header">
              <h3>
                <Sparkles size={16} /> 批量参数扫描生成器
              </h3>
              <button className="cv2-icon-btn" onClick={onCloseSweep} type="button">
                <X size={16} />
              </button>
            </div>
            <div className="cv2-modal-body">
              <label className="cv2-field">
                <span>扫描参数维度</span>
                <select
                  className="cv2-input"
                  onChange={(e) => {
                    const k = e.target.value as SweepKind;
                    setSweepKind(k);
                    if (k === "cfg") setSweepExpr("4.5, 5.0, 5.5, 6.0, 6.5");
                    else if (k === "cfg_rescale") setSweepExpr("0, 0.3, 0.5, 0.7");
                    else if (k === "vibe_strength") setSweepExpr("off, 0.1, 0.2, 0.3, 0.4");
                    else setSweepExpr("0.5, 0.7, 0.9, 1.0");
                  }}
                  value={sweepKind}
                >
                  <option value="vibe_strength">Vibe 强度梯度 (支持 off)</option>
                  <option value="vibe_ie">Vibe 信息提取度梯度</option>
                  <option value="cfg">CFG Scale 梯度</option>
                  <option value="cfg_rescale">CFG Rescale 梯度</option>
                </select>
              </label>
              <label className="cv2-field">
                <span>扫描值列表（逗号或空格分隔）</span>
                <input
                  className="cv2-input"
                  onChange={(e) => setSweepExpr(e.target.value)}
                  value={sweepExpr}
                />
              </label>
            </div>
            <div className="cv2-modal-footer">
              <button className="cv2-btn secondary" onClick={onCloseSweep} type="button">
                取消
              </button>
              <button
                className="cv2-btn primary"
                onClick={() => {
                  onAddSweep(sweepKind, sweepExpr);
                  onCloseSweep();
                }}
                type="button"
              >
                生成变体列
              </button>
            </div>
          </div>
        </div>
      ) : null}
    </>
  );
}
