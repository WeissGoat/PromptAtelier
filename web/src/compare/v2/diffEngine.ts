import { computeTagDiff, normalizeTag, tokenizePrompt } from "../tagDiff";
import { applyRole, describeRole } from "./roles";
import { applyPositions, caption, orderChange, positionKey, positionLabel } from "./positions";
import type { PositionChannel, PositionChange, PositionEdit } from "./types";
import { normalizeNovelAIModel } from "../useCompareBatchRunner";
import type {
  ActualCellDiff,
  CellOverride,
  CellResult,
  CellSimilarity,
  CompareExperiment,
  DiffBadge,
  DiffGroup,
  DiffGroupItem,
  DiffKind,
  EffectiveResolvedCell,
  ImageSimilarityScore,
  NumericOverride,
  SourceCase,
  SourceVibeSummary,
  VariantSpec,
} from "./types";

function numericParam(value: unknown): number | null {
  if (value === null || value === undefined || typeof value === "boolean") return null;
  if (typeof value !== "number" && (typeof value !== "string" || !value.trim())) return null;
  const parsed = Number(value);
  return Number.isFinite(parsed) ? parsed : null;
}

function roundNum(value: unknown, digits = 4): number | null {
  const parsed = numericParam(value);
  if (parsed === null) return null;
  const factor = 10 ** digits;
  return Math.round(parsed * factor) / factor;
}

function formatNumList(values: number[]): string {
  return values.map((v) => String(roundNum(v, 4) ?? v)).join(", ");
}

function alignList(values: number[], count: number): number[] {
  if (values.length === 0 || count <= 0) return [...values];
  if (values.length === 1) return Array.from({ length: count }, () => values[0]);
  if (values.length >= count) return values.slice(0, count);
  const last = values[values.length - 1];
  return [...values, ...Array.from({ length: count - values.length }, () => last)];
}

function arraysEqual(a: number[], b: number[]): boolean {
  return a.length === b.length && a.every((v, idx) => roundNum(v, 4) === roundNum(b[idx], 4));
}

function stringArraysEqual(a: string[], b: string[]): boolean {
  return a.length === b.length && a.every((v, idx) => v === b[idx]);
}

function resolveNumericOverride(baseVal: number | null, spec?: NumericOverride | number | null): number | null {
  if (spec === null || spec === undefined) return baseVal;
  if (typeof spec === "number") return numericParam(spec) ?? baseVal;
  const val = numericParam(spec.value);
  if (val === null) return baseVal;
  if (spec.mode === "delta") {
    return (baseVal ?? 0) + val;
  }
  return val;
}

function applyRegexReplaces(
  text: string,
  rules?: Array<{ pattern: string; replacement: string; flags?: string }>,
): string {
  if (!rules || rules.length === 0) return text;
  let working = text;
  for (const rule of rules) {
    if (!rule.pattern) continue;
    try {
      const cleanFlags = (rule.flags ?? "").replace(/[^ims]/g, "");
      const re = new RegExp(rule.pattern, cleanFlags.includes("g") ? cleanFlags : `${cleanFlags}g`);
      working = working.replace(re, rule.replacement ?? "");
    } catch {
      // ignore malformed user regex on preview
    }
  }
  return working;
}

export function applyVariantTagDiff(
  basePrompt: string,
  diff?: {
    positionEdits?: PositionEdit[];
    added?: string[];
    removed?: string[];
    replaced?: Array<{ from: string; to: string }>;
    regexReplaces?: Array<{ pattern: string; replacement: string; flags?: string }>;
  } | null,
): string {
  if (!diff) return basePrompt;
  if (diff.positionEdits?.length) {
    const text = applyVariantTagDiff(basePrompt, { ...diff, positionEdits: [] });
    return applyPositions(text, diff.positionEdits, basePrompt).text;
  }
  const workingBase = applyRegexReplaces(basePrompt, diff.regexReplaces);
  const addedList = (diff.added ?? []).map((t) => t.trim()).filter(Boolean);
  const removedList = (diff.removed ?? []).map((t) => t.trim()).filter(Boolean);
  const replacedList = (diff.replaced ?? []).filter((r) => r.from.trim() && r.to.trim());
  if (addedList.length === 0 && removedList.length === 0 && replacedList.length === 0) {
    return workingBase;
  }

  const tokens = tokenizePrompt(workingBase);
  for (const rep of replacedList) {
    const srcNorm = normalizeTag(rep.from);
    const idx = tokens.findIndex((tok) => normalizeTag(tok) === srcNorm);
    if (idx >= 0) {
      tokens[idx] = rep.to.trim();
    }
  }

  const toRemoveCounts = new Map<string, number>();
  for (const tag of removedList) {
    const norm = normalizeTag(tag);
    toRemoveCounts.set(norm, (toRemoveCounts.get(norm) ?? 0) + 1);
  }

  const kept: string[] = [];
  for (const token of tokens) {
    const norm = normalizeTag(token);
    const remaining = toRemoveCounts.get(norm) ?? 0;
    if (remaining > 0) {
      toRemoveCounts.set(norm, remaining - 1);
    } else {
      kept.push(token);
    }
  }

  const keptCounts = new Map<string, number>();
  for (const token of kept) {
    const norm = normalizeTag(token);
    keptCounts.set(norm, (keptCounts.get(norm) ?? 0) + 1);
  }

  const desiredAddCounts = new Map<string, number>();
  for (const tag of addedList) {
    const norm = normalizeTag(tag);
    desiredAddCounts.set(norm, (desiredAddCounts.get(norm) ?? 0) + 1);
  }

  const addedSoFar = new Map<string, number>();
  for (const tag of addedList) {
    const norm = normalizeTag(tag);
    const inKept = keptCounts.get(norm) ?? 0;
    const soFar = addedSoFar.get(norm) ?? 0;
    const maxDesired = desiredAddCounts.get(norm) ?? 1;
    if (inKept + soFar < maxDesired) {
      kept.push(tag);
      addedSoFar.set(norm, soFar + 1);
    }
  }

  return kept.join(", ");
}

export function extractTemplateVibeSummary(template: SourceCase["template"]): SourceVibeSummary {
  const raw = template.raw_parameters ?? {};
  const vs = template.vibeSummary;
  const hashes = [...(vs?.hashes ?? [])];
  const rawStrengths = vs?.strengths ?? (Array.isArray(raw.reference_strength_multiple) ? raw.reference_strength_multiple : []);
  const strengths = rawStrengths.map((x) => roundNum(x, 4)).filter((x): x is number => x !== null);
  const rawIe =
    vs?.infoExtracted ??
    (Array.isArray(raw.reference_information_extracted_multiple)
      ? raw.reference_information_extracted_multiple
      : []);
  const infoExtracted = rawIe.map((x) => roundNum(x, 4)).filter((x): x is number => x !== null);
  const count = vs?.count ?? (hashes.length || strengths.length || 0);
  return {
    count,
    hashes,
    strengths,
    infoExtracted,
    label: vs?.label ?? null,
  };
}

function applyVibeScaleDelta(
  baseStrengths: number[],
  count: number,
  vo: { strengths?: number[]; strengthScale?: number; strengthDelta?: number },
): number[] {
  if (vo.strengths && vo.strengths.length > 0) {
    return alignList(vo.strengths, count);
  }
  if (vo.strengthScale !== undefined || vo.strengthDelta !== undefined) {
    const factor = vo.strengthScale ?? 1.0;
    const delta = vo.strengthDelta ?? 0.0;
    const baseAligned = baseStrengths.length > 0 ? alignList(baseStrengths, count) : Array.from({ length: count }, () => 0.6);
    return baseAligned.map((s) => roundNum(Math.min(1.0, Math.max(0.0, s * factor + delta)), 4) ?? s);
  }
  return [...baseStrengths];
}

export function resolveCellEffective(
  sourceCase: SourceCase,
  variant: VariantSpec,
  cellOverride?: CellOverride | null,
): EffectiveResolvedCell {
  const tpl = sourceCase.template;
  const raw = tpl.raw_parameters ?? {};
  const basePrompt = tpl.prompt || "";
  const baseNegative = tpl.negative || "";

  const changes: PositionChange[] = [];
  const issues: string[] = [];
  const unresolved = new Set<PositionChannel>();
  function resolveText(channel: PositionChannel, original: string, diff?: VariantSpec["promptDiff"]) {
    if (cellOverride?.[channel] != null) return cellOverride[channel];
    if (!diff?.positionEdits?.length) return applyVariantTagDiff(original, diff);
    const text = applyVariantTagDiff(original, { ...diff, positionEdits: [] });
    try {
      const result = applyPositions(text, diff.positionEdits, channel === "prompt" ? basePrompt : original,
        channel === "prompt" ? sourceCase.positionLayout : undefined, channel, cellOverride?.positionPicks?.[channel],
        channel === "prompt" ? sourceCase.positionMoveLayouts : undefined);
      if (result.text !== original) changes.push(...result.changes);
      return result.text;
    } catch (error) {
      unresolved.add(channel);
      issues.push((channel === "prompt" ? "正面" : "负面") + " · " + (error instanceof Error ? error.message : String(error)));
      return original;
    }
  }
  const roleEdit = variant.role === "baseline" ? undefined : variant.roleEdit;
  let startingPrompt = basePrompt;
  let rolePrompt = basePrompt;
  if (roleEdit) {
    try {
      ({ prompt: startingPrompt, rolePrompt } = applyRole(basePrompt, sourceCase.roleBinding, roleEdit));
    } catch (error) {
      if (cellOverride?.prompt == null) {
        unresolved.add("prompt");
        issues.push("跨角色 · " + (error instanceof Error ? error.message : String(error)));
      }
    }
  }
  const effectivePrompt = resolveText("prompt", startingPrompt, variant.promptDiff);
  const effectiveNegative = resolveText("negative", baseNegative, variant.negativeDiff);

  const pDiff = computeTagDiff(basePrompt, effectivePrompt);
  const nDiff = computeTagDiff(baseNegative, effectiveNegative);
  for (const [channel, original, value, delta] of [
    ["prompt", basePrompt, effectivePrompt, pDiff], ["negative", baseNegative, effectiveNegative, nDiff],
  ] as const) {
    if (original !== value && !delta.added.length && !delta.removed.length && !changes.some(c => c.channel === channel)) {
      changes.push(...orderChange(original, value, channel));
    }
  }

  const baseScale = numericParam(tpl.scale ?? raw.scale) ?? 5.0;
  const baseRescale = numericParam(tpl.cfg_rescale ?? raw.cfg_rescale);
  const baseSteps = tpl.steps ?? 28;
  const baseSampler = tpl.sampler || String(raw.sampler || "k_euler");
  const baseNoise = tpl.noise_schedule ?? (raw.noise_schedule ? String(raw.noise_schedule) : null);
  const baseModel = normalizeNovelAIModel(tpl.model);
  const baseSeed = tpl.seed ?? -1;
  const baseSmea = tpl.smea ?? (typeof raw.sm === "boolean" ? raw.sm : null);
  const baseSmeaDyn = tpl.smea_dyn ?? (typeof raw.sm_dyn === "boolean" ? raw.sm_dyn : null);
  const baseSkipCfg = numericParam(tpl.skip_cfg_above_sigma ?? raw.skip_cfg_above_sigma);

  const po = variant.paramOverrides ?? {};
  const effScale = resolveNumericOverride(baseScale, po.scale) ?? baseScale;
  const effRescale = resolveNumericOverride(baseRescale, po.cfg_rescale);
  const effSteps = po.steps !== undefined ? po.steps : baseSteps;
  const effSampler = po.sampler || baseSampler;
  const effNoise = po.noise_schedule !== undefined ? po.noise_schedule : baseNoise;
  const effModel = po.model ? normalizeNovelAIModel(po.model) : baseModel;
  const effSeed =
    cellOverride?.seed !== undefined
      ? cellOverride.seed
      : po.seed !== null && po.seed !== undefined
      ? po.seed
      : po.seedOffset && po.seedOffset !== 0 && baseSeed >= 0
      ? baseSeed + Math.trunc(po.seedOffset)
      : baseSeed;
  const effSmea = po.smea !== undefined ? po.smea : baseSmea;
  const effSmeaDyn = po.smea_dyn !== undefined ? po.smea_dyn : baseSmeaDyn;
  const effSkipCfg =
    po.skip_cfg_above_sigma === null
      ? null
      : resolveNumericOverride(baseSkipCfg, po.skip_cfg_above_sigma);

  const paramChanges: ActualCellDiff["paramChanges"] = [];
  if (effScale !== baseScale) {
    paramChanges.push({ key: "scale", label: "CFG", from: baseScale, to: effScale });
  }
  if (effRescale !== baseRescale) {
    paramChanges.push({ key: "cfg_rescale", label: "Rescale", from: baseRescale, to: effRescale });
  }
  if (effSteps !== baseSteps) {
    paramChanges.push({ key: "steps", label: "Steps", from: baseSteps, to: effSteps });
  }
  if (effSampler !== baseSampler) {
    paramChanges.push({ key: "sampler", label: "Sampler", from: baseSampler, to: effSampler });
  }
  if (effNoise !== baseNoise) {
    paramChanges.push({ key: "noise_schedule", label: "Schedule", from: baseNoise, to: effNoise });
  }
  if (effModel !== baseModel) {
    paramChanges.push({ key: "model", label: "Model", from: baseModel, to: effModel });
  }
  if (effSeed !== baseSeed) {
    paramChanges.push({ key: "seed", label: "Seed", from: baseSeed, to: effSeed });
  }
  if (effSmea !== baseSmea) {
    paramChanges.push({ key: "smea", label: "SMEA", from: baseSmea == null ? null : String(baseSmea), to: effSmea == null ? null : String(effSmea) });
  }
  if (effSmeaDyn !== baseSmeaDyn) {
    paramChanges.push({ key: "smea_dyn", label: "DYN", from: baseSmeaDyn == null ? null : String(baseSmeaDyn), to: effSmeaDyn == null ? null : String(effSmeaDyn) });
  }
  if (effSkipCfg !== baseSkipCfg) {
    paramChanges.push({ key: "skip_cfg_above_sigma", label: "SkipCFG", from: baseSkipCfg, to: effSkipCfg });
  }

  const baseVibe = extractTemplateVibeSummary(tpl);
  let effectiveVibe: EffectiveResolvedCell["effectiveVibe"];
  let vibeChange: ActualCellDiff["vibeChange"] = null;

  if (variant.importedVibeSignature) {
    const imp = variant.importedVibeSignature;
    effectiveVibe = {
      mode: "imported",
      count: imp.count,
      hashes: [...imp.hashes],
      strengths: [...imp.strengths],
      infoExtracted: [...imp.infoExtracted],
      label: imp.label ?? baseVibe.label,
    };
    if (
      imp.count !== baseVibe.count ||
      !stringArraysEqual(imp.hashes, baseVibe.hashes) ||
      !arraysEqual(imp.strengths, baseVibe.strengths) ||
      !arraysEqual(imp.infoExtracted, baseVibe.infoExtracted)
    ) {
      const fromDesc = baseVibe.count > 0 ? `${baseVibe.count}张 [${formatNumList(baseVibe.strengths)}]` : "无";
      const toBase = imp.count > 0 ? `${imp.count}张 [${formatNumList(imp.strengths)}]` : "Off";
      const toDesc =
        !stringArraysEqual(imp.hashes, baseVibe.hashes) && imp.hashes.length > 0
          ? `${toBase} (${imp.hashes.join("+")})`
          : toBase;
      vibeChange = {
        mode: "imported",
        fromSummary: fromDesc,
        toSummary: toDesc,
        label: `Vibe ${toDesc}`,
      };
    }
  } else {
    const vo = variant.vibeOverride ?? { mode: "inherit" };
    if (vo.mode === "off") {
      effectiveVibe = {
        mode: "off",
        count: 0,
        hashes: [],
        strengths: [],
        infoExtracted: [],
        label: null,
      };
      if (baseVibe.count > 0) {
        vibeChange = {
          mode: "off",
          fromSummary: `${baseVibe.count}张 [${formatNumList(baseVibe.strengths)}]`,
          toSummary: "Off",
          label: "Vibe: Off",
        };
      }
    } else if (vo.mode === "adjust_source") {
      if (baseVibe.count === 0) {
        effectiveVibe = {
          mode: "inherit",
          count: 0,
          hashes: [],
          strengths: [],
          infoExtracted: [],
          label: null,
        };
      } else {
        const effStrengths = applyVibeScaleDelta(baseVibe.strengths, baseVibe.count, vo);
        const effIe =
          vo.infoExtracted && vo.infoExtracted.length > 0
            ? alignList(vo.infoExtracted, baseVibe.count)
            : [...baseVibe.infoExtracted];
        effectiveVibe = {
          mode: "adjust_source",
          count: baseVibe.count,
          hashes: [...baseVibe.hashes],
          strengths: effStrengths,
          infoExtracted: effIe,
          label: baseVibe.label,
        };
        const strengthChanged = !arraysEqual(effStrengths, baseVibe.strengths);
        const ieChanged = !arraysEqual(effIe, baseVibe.infoExtracted);
        if (strengthChanged || ieChanged) {
          const parts: string[] = [];
          if (strengthChanged) {
            parts.push(`强度 ${formatNumList(baseVibe.strengths)}→${formatNumList(effStrengths)}`);
          }
          if (ieChanged) {
            const fromIe = baseVibe.infoExtracted.length > 0 ? formatNumList(baseVibe.infoExtracted) : "默认";
            parts.push(`提取 ${fromIe}→${formatNumList(effIe)}`);
          }
          vibeChange = {
            mode: "adjust_source",
            fromSummary: `[${formatNumList(baseVibe.strengths)}]`,
            toSummary: `[${formatNumList(effStrengths)}]`,
            label: `Vibe ${parts.join(" · ")}`,
          };
        }
      }
    } else if (vo.mode === "artist_vibe") {
      const effS = [...(vo.strengths ?? [])];
      const effIe = [...(vo.infoExtracted ?? [])];
      const effCount = Math.max(1, effS.length, effIe.length);
      let sTag = "";
      if (effS.length > 0) sTag = ` [${formatNumList(effS)}]`;
      else if (vo.strengthScale !== undefined) sTag = ` ×${vo.strengthScale}`;
      else if (vo.strengthDelta !== undefined) sTag = ` ${vo.strengthDelta >= 0 ? "+" : ""}${vo.strengthDelta}`;
      effectiveVibe = {
        mode: "artist_vibe",
        count: effCount,
        hashes: vo.artistRef ? [vo.artistRef] : [],
        strengths: effS,
        infoExtracted: effIe,
        label: vo.artistRef || null,
        artistRef: vo.artistRef,
        strengthScale: vo.strengthScale,
        strengthDelta: vo.strengthDelta,
      };
      vibeChange = {
        mode: "artist_vibe",
        fromSummary: baseVibe.count > 0 ? `[${formatNumList(baseVibe.strengths)}]` : "无",
        toSummary: `${vo.artistRef}${sTag}`,
        label: `Vibe 画师: ${vo.artistRef}${sTag}`,
      };
    } else if (vo.mode === "image_vibe") {
      const paths = vo.paths ?? [];
      const names = paths.map((p) => p.split(/[\\/]/).pop() || p);
      const cnt = Math.max(1, paths.length);
      const strengths = (vo.strengths ?? []).map(v => roundNum(v)).filter((v): v is number => v !== null);
      const infoExtracted = (vo.infoExtracted ?? []).map(v => roundNum(v)).filter((v): v is number => v !== null);
      const effS = alignList(strengths.length ? strengths : [0.6], cnt);
      const effIe = alignList(infoExtracted.length ? infoExtracted : [1.0], cnt);
      const desc = names.join("+") || "image";
      effectiveVibe = {
        mode: "image_vibe",
        count: cnt,
        hashes: names,
        strengths: effS,
        infoExtracted: effIe,
        label: desc,
        paths,
      };
      vibeChange = {
        mode: "image_vibe",
        fromSummary: baseVibe.count > 0 ? `[${formatNumList(baseVibe.strengths)}]` : "无",
        toSummary: `${desc} [${formatNumList(effS)}]`,
        label: `Vibe 图: ${desc} [${formatNumList(effS)}]`,
      };
    } else {
      effectiveVibe = {
        mode: "inherit",
        ...baseVibe,
      };
    }
  }

  const actualDiff: ActualCellDiff = {
    ...(changes.length ? { positions: changes } : {}),
    ...(issues.length ? { positionIssue: issues.join(" · ") } : {}),
    promptAdded: pDiff.added,
    promptRemoved: pDiff.removed,
    negativeAdded: nDiff.added,
    negativeRemoved: nDiff.removed,
    paramChanges,
    vibeChange,
  };

  const diffKinds: DiffKind[] = [];
  if (unresolved.has("prompt") || pDiff.added.length || pDiff.removed.length || changes.some(c => c.channel === "prompt")) diffKinds.push("prompt");
  if (unresolved.has("negative") || nDiff.added.length || nDiff.removed.length || changes.some(c => c.channel === "negative")) diffKinds.push("negative");
  if (paramChanges.some((pc) => pc.key === "scale" || pc.key === "cfg_rescale" || pc.key === "skip_cfg_above_sigma")) {
    diffKinds.push("cfg");
  }
  if (paramChanges.some((pc) => pc.key !== "scale" && pc.key !== "cfg_rescale" && pc.key !== "skip_cfg_above_sigma")) {
    diffKinds.push("params");
  }
  if (vibeChange) diffKinds.push("vibe");

  const keyParts: string[] = [];
  let groupDiff = pDiff;
  if (roleEdit && rolePrompt !== basePrompt && (pDiff.added.length || pDiff.removed.length)
    && (cellOverride?.prompt == null || tokenizePrompt(effectivePrompt).map(normalizeTag).join(",") === tokenizePrompt(startingPrompt).map(normalizeTag).join(","))) {
    groupDiff = computeTagDiff(rolePrompt, effectivePrompt);
    actualDiff.roleChange = { ...describeRole(roleEdit), added: groupDiff.added, removed: groupDiff.removed };
    keyParts.push(actualDiff.roleChange.key);
  }
  if (groupDiff.added.length > 0) {
    keyParts.push(`P+:${groupDiff.added.map(normalizeTag).sort().join("|")}`);
  }
  if (groupDiff.removed.length > 0) {
    keyParts.push(`P-:${groupDiff.removed.map(normalizeTag).sort().join("|")}`);
  }
  if (nDiff.added.length > 0) {
    keyParts.push(`N+:${nDiff.added.map(normalizeTag).sort().join("|")}`);
  }
  if (nDiff.removed.length > 0) {
    keyParts.push(`N-:${nDiff.removed.map(normalizeTag).sort().join("|")}`);
  }
  for (const pc of [...paramChanges].sort((a, b) => a.key.localeCompare(b.key))) {
    keyParts.push(`${pc.key}=${pc.to}`);
  }
  if (vibeChange) {
    if (effectiveVibe.mode === "off") {
      keyParts.push("vibe=off");
    } else if (effectiveVibe.mode === "imported") {
      keyParts.push(
        `vibe=imp:${effectiveVibe.hashes.join("+")}@${effectiveVibe.strengths.join(",")}#${effectiveVibe.infoExtracted.join(",")}`,
      );
    } else if (effectiveVibe.mode === "artist_vibe") {
      keyParts.push(
        `vibe=artist:${effectiveVibe.artistRef ?? ""}@${effectiveVibe.strengths.join(",")}*s${effectiveVibe.strengthScale ?? ""}+d${effectiveVibe.strengthDelta ?? ""}#${effectiveVibe.infoExtracted.join(",")}`,
      );
    } else if (effectiveVibe.mode === "image_vibe") {
      keyParts.push(
        `vibe=img:${effectiveVibe.hashes.join("+")}@${effectiveVibe.strengths.join(",")}#${effectiveVibe.infoExtracted.join(",")}`,
      );
    } else {
      keyParts.push(
        `vibe=adj:${effectiveVibe.strengths.join(",")}#${effectiveVibe.infoExtracted.join(",")}`,
      );
    }
  }

  if (changes.length) keyParts.push(positionKey(changes));
  const actualDiffKey = actualDiff.positionIssue ? "PENDING:" + actualDiff.positionIssue : keyParts.join(";") || "baseline";
  const isNoOp = variant.role !== "baseline" && actualDiffKey === "baseline";

  const normP = tokenizePrompt(effectivePrompt).join(", ");
  const normN = tokenizePrompt(effectiveNegative).join(", ");
  const vibeSig =
    effectiveVibe.mode === "off"
      ? "off"
      : effectiveVibe.mode === "artist_vibe"
      ? `artist_vibe:${effectiveVibe.artistRef ?? ""}@${effectiveVibe.strengths.join(",")}*s${effectiveVibe.strengthScale ?? ""}+d${effectiveVibe.strengthDelta ?? ""}#${effectiveVibe.infoExtracted.join(",")}`
      : effectiveVibe.mode === "image_vibe"
      ? `image_vibe:${(effectiveVibe.paths ?? effectiveVibe.hashes).join("+")}@${effectiveVibe.strengths.join(",")}#${effectiveVibe.infoExtracted.join(",")}`
      : `${effectiveVibe.mode}:${effectiveVibe.hashes.join("+")}@${effectiveVibe.strengths.join(",")}#${effectiveVibe.infoExtracted.join(",")}`;
  const effectiveSignature = [
    normP,
    normN,
    String(effSeed),
    String(effScale),
    String(effRescale),
    String(effSteps),
    effSampler,
    String(effNoise),
    effModel,
    String(effSmea),
    String(effSmeaDyn),
    String(effSkipCfg),
    vibeSig,
  ].join(":::");

  return {
    effectivePrompt,
    effectiveNegative,
    effectiveParams: {
      scale: effScale,
      cfg_rescale: effRescale,
      steps: effSteps,
      sampler: effSampler,
      noise_schedule: effNoise,
      model: effModel,
      seed: effSeed,
      ...(effSmea !== null ? { smea: effSmea } : {}),
      ...(effSmeaDyn !== null ? { smea_dyn: effSmeaDyn } : {}),
      ...(effSkipCfg !== null ? { skip_cfg_above_sigma: effSkipCfg } : {}),
    },
    effectiveVibe,
    actualDiff,
    actualDiffKey,
    diffKinds,
    isNoOp,
    effectiveSignature,
  };
}

export function formatVariantBadges(variant: VariantSpec): DiffBadge[] {
  if (variant.role === "baseline" && !variant.importedVibeSignature) {
    return [{ text: "对照组 (基准)", tone: "baseline" }];
  }
  const badges: DiffBadge[] = [];
  if (variant.roleEdit && variant.role !== "baseline") {
    const { source, target, edit } = variant.roleEdit;
    if (source.role !== target.role || source.work !== target.work) {
      badges.push({ text: describeRole(variant.roleEdit).label, tone: "replaced" });
    }
    for (const [before, after] of edit ?? []) {
      badges.push({ text: before.join(", ") + " → " + (after.join(", ") || "删除"), tone: "replaced" });
    }
  }
  for (const channel of ["prompt", "negative"] as const) {
    const diff = channel === "prompt" ? variant.promptDiff : variant.negativeDiff;
    for (const edit of diff?.positionEdits ?? []) {
      const text = positionLabel({ ...edit, at: 0, channel, origin: edit.from && caption(edit.from), target: caption(edit.to) });
      badges.push({ text, tone: "position" });
    }
  }
  for (const t of variant.promptDiff?.added ?? []) {
    badges.push({ text: `+${t}`, tone: "added" });
  }
  for (const t of variant.promptDiff?.removed ?? []) {
    badges.push({ text: `-${t}`, tone: "removed" });
  }
  for (const r of variant.promptDiff?.replaced ?? []) {
    badges.push({ text: `${r.from} → ${r.to}`, tone: "replaced" });
  }
  for (const t of variant.negativeDiff?.added ?? []) {
    badges.push({ text: `N+${t}`, tone: "added" });
  }
  for (const t of variant.negativeDiff?.removed ?? []) {
    badges.push({ text: `N-${t}`, tone: "removed" });
  }
  const po = variant.paramOverrides;
  if (po?.scale) {
    badges.push({
      text: po.scale.mode === "delta" ? `CFG ${po.scale.value >= 0 ? "+" : ""}${po.scale.value}` : `CFG ${po.scale.value}`,
      tone: "cfg",
    });
  }
  if (po?.cfg_rescale) {
    badges.push({
      text:
        po.cfg_rescale.mode === "delta"
          ? `Rescale ${po.cfg_rescale.value >= 0 ? "+" : ""}${po.cfg_rescale.value}`
          : `Rescale ${po.cfg_rescale.value}`,
      tone: "cfg",
    });
  }
  if (po?.steps !== undefined) badges.push({ text: `Steps ${po.steps}`, tone: "params" });
  if (po?.sampler) badges.push({ text: po.sampler, tone: "params" });
  if (po?.noise_schedule) badges.push({ text: po.noise_schedule, tone: "params" });
  if (po?.seed !== null && po?.seed !== undefined) badges.push({ text: `Seed ${po.seed}`, tone: "params" });
  if (po?.seedOffset !== undefined && po.seedOffset !== 0) {
    badges.push({ text: `Seed ${po.seedOffset > 0 ? "+" : ""}${po.seedOffset}`, tone: "params" });
  }
  if (po?.smea !== undefined) badges.push({ text: `SMEA ${po.smea ? "On" : "Off"}`, tone: "params" });
  if (po?.smea_dyn !== undefined) badges.push({ text: `DYN ${po.smea_dyn ? "On" : "Off"}`, tone: "params" });
  if (po?.skip_cfg_above_sigma !== undefined) {
    badges.push({
      text: po.skip_cfg_above_sigma === null ? "SkipCFG Off" : `SkipCFG ${po.skip_cfg_above_sigma}`,
      tone: "cfg",
    });
  }

  if (variant.importedVibeSignature) {
    const imp = variant.importedVibeSignature;
    badges.push({
      text: imp.count === 0 ? "Vibe: Off" : `Vibe×${imp.count} [${formatNumList(imp.strengths)}]`,
      tone: "vibe",
    });
  } else if (variant.vibeOverride?.mode === "off") {
    badges.push({ text: "Vibe: Off", tone: "vibe" });
  } else if (variant.vibeOverride?.mode === "adjust_source") {
    const parts: string[] = [];
    if (variant.vibeOverride.strengths?.length) {
      parts.push(`强度 ${formatNumList(variant.vibeOverride.strengths)}`);
    } else {
      if (variant.vibeOverride.strengthScale !== undefined) parts.push(`×${variant.vibeOverride.strengthScale}`);
      if (variant.vibeOverride.strengthDelta !== undefined) {
        parts.push(`${variant.vibeOverride.strengthDelta >= 0 ? "+" : ""}${variant.vibeOverride.strengthDelta}`);
      }
    }
    if (variant.vibeOverride.infoExtracted?.length) {
      parts.push(`提取 ${formatNumList(variant.vibeOverride.infoExtracted)}`);
    }
    badges.push({ text: parts.length ? `Vibe ${parts.join(" · ")}` : "Vibe 调节", tone: "vibe" });
  } else if (variant.vibeOverride?.mode === "artist_vibe") {
    badges.push({ text: `Vibe 画师: ${variant.vibeOverride.artistRef}`, tone: "vibe" });
  } else if (variant.vibeOverride?.mode === "image_vibe") {
    const names = variant.vibeOverride.paths.map((p) => p.split(/[\\/]/).pop() || p).join("+");
    badges.push({ text: `Vibe 图: ${names}`, tone: "vibe" });
  }

  if (badges.length === 0) {
    badges.push({ text: variant.role === "baseline" ? "对照组 (基准)" : "无变化", tone: "baseline" });
  }
  return badges;
}

function collapseTagBadges(tags: string[], prefix: string, tone: DiffBadge["tone"]): DiffBadge[] {
  const counts = new Map<string, number>();
  const order: string[] = [];
  for (const tag of tags) {
    if (!counts.has(tag)) order.push(tag);
    counts.set(tag, (counts.get(tag) ?? 0) + 1);
  }
  return order.map((tag) => {
    const count = counts.get(tag) ?? 1;
    return {
      text: count > 1 ? `${prefix}${tag} ×${count}` : `${prefix}${tag}`,
      tone,
    };
  });
}

export function formatActualDiffBadges(
  actualDiff: ActualCellDiff,
  options: { isBaseline?: boolean; isNoOp?: boolean; group?: boolean } = {},
): DiffBadge[] {
  if (options.isBaseline) return [{ text: "对照组", tone: "baseline" }];
  if (options.isNoOp) return [{ text: "无实际差异 (跳过)", tone: "noop" }];
  const badges: DiffBadge[] = [];
  if (actualDiff.positionIssue) return [{ text: "待确认 · " + actualDiff.positionIssue, tone: "pending" }];
  if (options.group && actualDiff.roleChange) {
    const { label, added, removed } = actualDiff.roleChange;
    badges.push({ text: label, tone: "replaced" });
    actualDiff = { ...actualDiff, promptAdded: added, promptRemoved: removed };
  }
  for (const c of actualDiff.positions ?? []) badges.push({ text: positionLabel(c), tone: "position", position: c });
  const extra = (channel: PositionChannel, tags: string[]) => {
    const remaining = [...tags];
    for (const c of actualDiff.positions ?? []) {
      if (c.channel !== channel || c.op !== "insert") continue;
      for (const word of tokenizePrompt(c.block.join(", "))) {
        const i = remaining.findIndex(t => normalizeTag(t) === normalizeTag(word));
        if (i >= 0) remaining.splice(i, 1);
      }
    }
    return remaining;
  };
  badges.push(...collapseTagBadges(extra("prompt", actualDiff.promptAdded), "+", "added"));
  badges.push(...collapseTagBadges(actualDiff.promptRemoved, "-", "removed"));
  badges.push(...collapseTagBadges(extra("negative", actualDiff.negativeAdded), "N+", "added"));
  badges.push(...collapseTagBadges(actualDiff.negativeRemoved, "N-", "removed"));
  for (const pc of actualDiff.paramChanges) {
    const cfg = ["scale", "cfg_rescale", "skip_cfg_above_sigma"].includes(pc.key);
    const from = cfg && typeof pc.from === "number" ? roundNum(pc.from) : pc.from;
    const to = cfg && typeof pc.to === "number" ? roundNum(pc.to) : pc.to;
    // Show extra digits if rounding would hide the change.
    const [left, right] = from === to ? [pc.from, pc.to] : [from, to];
    badges.push({
      text: `${pc.label}: ${left ?? "-"}→${right ?? "-"}`,
      tone: cfg ? "cfg" : "params",
    });
  }
  if (actualDiff.vibeChange) {
    badges.push({ text: actualDiff.vibeChange.label, tone: "vibe" });
  }
  return badges;
}

export function formatActualDiffLabel(actualDiff: ActualCellDiff, isBaseline = false, group = false): string {
  if (isBaseline) return "对照组 (基准)";
  const badges = formatActualDiffBadges(actualDiff, { group });
  return badges.length > 0 ? badges.map((b) => b.text).join(" · ") : "无实际变化";
}

export function getCaseDuplicateMap(
  sourceCase: SourceCase,
  variants: VariantSpec[],
  rowCells: Record<string, CellResult> = {},
): Map<string, { resolved: EffectiveResolvedCell; isDuplicate: boolean; isRunnable: boolean }> {
  const seen = new Set<string>();
  const result = new Map<string, { resolved: EffectiveResolvedCell; isDuplicate: boolean; isRunnable: boolean }>();
  for (const variant of variants) {
    const cell = rowCells[variant.id];
    const resolved = resolveCellEffective(sourceCase, variant, cell?.cellOverride);
    const pending = Boolean(resolved.actualDiff.positionIssue);
    const isDuplicate = !pending && seen.has(resolved.effectiveSignature);
    if (!pending) seen.add(resolved.effectiveSignature);
    const isRunnable = !pending && !resolved.isNoOp && !isDuplicate;
    result.set(variant.id, { resolved, isDuplicate, isRunnable });
  }
  return result;
}

export function formatSimilarityPercent(score?: ImageSimilarityScore | null): string | null {
  if (!score || typeof score.similarity !== "number" || !Number.isFinite(score.similarity)) {
    return null;
  }
  return `${(score.similarity * 100).toFixed(1)}%`;
}

export function pickPrimarySimilarity(
  sim?: CellSimilarity | null,
  isBaseline = false,
): { label: string; kind: "baseline" | "source"; score: ImageSimilarityScore } | null {
  if (!sim) return null;
  if (!isBaseline && sim.vsBaseline && typeof sim.vsBaseline.similarity === "number") {
    return { label: "基准", kind: "baseline", score: sim.vsBaseline };
  }
  if (sim.vsSource && typeof sim.vsSource.similarity === "number") {
    return { label: "原图", kind: "source", score: sim.vsSource };
  }
  if (sim.vsBaseline && typeof sim.vsBaseline.similarity === "number") {
    return { label: "基准", kind: "baseline", score: sim.vsBaseline };
  }
  return null;
}

export function similarityTone(value?: number | null): "high" | "mid" | "low" {
  if (typeof value !== "number") return "mid";
  if (value >= 0.96) return "high";
  if (value < 0.88) return "low";
  return "mid";
}

export function groupExperimentCellsByDiff(
  experiment: CompareExperiment,
  groupBy: "actual_diff" | "variant" = "actual_diff",
): DiffGroup[] {
  const groupsMap = new Map<string, DiffGroup>();
  const baselineVar =
    experiment.variants.find((v) => v.role === "baseline") ?? experiment.variants[0] ?? null;

  for (const sourceCase of experiment.cases) {
    const row = experiment.cells[sourceCase.id] ?? {};
    const baseCell = baselineVar ? row[baselineVar.id] : undefined;
    const baselinePath =
      baseCell?.resultImage?.path ?? sourceCase.template.sourceImage?.sourcePath ?? null;
    const sourcePath = sourceCase.template.sourceImage?.sourcePath ?? null;

    for (const variant of experiment.variants) {
      const cell = row[variant.id] ?? { status: "idle" as const };
      const resolved = resolveCellEffective(sourceCase, variant, cell.cellOverride);
      const isBaseline = variant.role === "baseline" && resolved.actualDiffKey === "baseline";

      const gKey =
        groupBy === "variant"
          ? `${experiment.id}::${variant.id}`
          : isBaseline
          ? "__baseline__"
          : resolved.isNoOp
          ? "__noop__"
          : resolved.actualDiffKey;
      const gLabel =
        groupBy === "variant"
          ? variant.name
          : resolved.isNoOp
          ? "无实际变化 (跳过)"
          : formatActualDiffLabel(resolved.actualDiff, isBaseline, true);

      let group = groupsMap.get(gKey);
      if (!group) {
        group = {
          key: gKey,
          label: gLabel,
          isBaseline,
          diffKinds: resolved.diffKinds,
          actualDiff: resolved.actualDiff,
          totalCount: 0,
          succeededCount: 0,
          ratings: { star: 0, pass: 0, fail: 0 },
          items: [],
        };
        groupsMap.set(gKey, group);
      }

      if (cell.rating === "star" || cell.rating === "pass" || cell.rating === "fail") {
        group.ratings[cell.rating] += 1;
      }
      group.totalCount += 1;
      const resultPath = cell.resultImage?.path ?? null;
      if (cell.status === "succeeded" && resultPath) {
        group.succeededCount += 1;
      }

      const item: DiffGroupItem = {
        experimentId: experiment.id,
        experimentName: experiment.name,
        caseId: sourceCase.id,
        caseName: sourceCase.name,
        variantId: variant.id,
        variantName: variant.name,
        sourcePath,
        baselinePath,
        resultPath,
        status: cell.status,
        rating: cell.rating,
        note: cell.note,
        similarity: cell.similarity,
        isNoOp: resolved.isNoOp,
        actualDiff: resolved.actualDiff,
        actualDiffKey: resolved.actualDiffKey,
        diffKinds: resolved.diffKinds,
        effectiveParams: resolved.effectiveParams,
        effectiveVibe: resolved.effectiveVibe,
        effectivePrompt: resolved.effectivePrompt,
        sourcePrompt: sourceCase.template.prompt, sourceNegative: sourceCase.template.negative,
        effectiveNegative: resolved.effectiveNegative,
      };
      group.items.push(item);
    }
  }

  const resultGroups = Array.from(groupsMap.values());
  for (const grp of resultGroups) {
    const baseVals = grp.items
      .map((it) => it.similarity?.vsBaseline?.similarity)
      .filter((v): v is number => typeof v === "number" && Number.isFinite(v));
    const srcVals = grp.items
      .map((it) => it.similarity?.vsSource?.similarity)
      .filter((v): v is number => typeof v === "number" && Number.isFinite(v));
    grp.avgSimVsBaseline =
      baseVals.length > 0 ? Math.round((baseVals.reduce((a, b) => a + b, 0) / baseVals.length) * 10000) / 10000 : null;
    grp.avgSimVsSource =
      srcVals.length > 0 ? Math.round((srcVals.reduce((a, b) => a + b, 0) / srcVals.length) * 10000) / 10000 : null;
  }

  return resultGroups.sort((a, b) => {
    if (a.isBaseline !== b.isBaseline) return a.isBaseline ? -1 : 1;
    if (b.totalCount !== a.totalCount) return b.totalCount - a.totalCount;
    return a.label.localeCompare(b.label);
  });
}

export type SweepKind = "cfg" | "cfg_rescale" | "vibe_strength" | "vibe_ie";

export function createParameterSweepVariants(
  kind: SweepKind,
  rawExpression: string,
  startOrder = 1,
): VariantSpec[] {
  const tokens = rawExpression
    .split(/[,，\n\s]+/)
    .map((t) => t.trim())
    .filter(Boolean);

  const specs: VariantSpec[] = [];
  tokens.forEach((tok, idx) => {
    const id = `var_${Date.now()}_${Math.random().toString(36).slice(2, 6)}_${idx}`;
    const lower = tok.toLowerCase();
    if (kind === "vibe_strength" && (lower === "off" || lower === "0" || lower === "none")) {
      specs.push({
        id,
        name: "Vibe: Off",
        role: "variant",
        order: startOrder + specs.length,
        visible: true,
        vibeOverride: { mode: "off" },
      });
      return;
    }
    const num = Number(tok);
    if (!Number.isFinite(num)) return;

    if (kind === "cfg") {
      specs.push({
        id,
        name: `CFG ${num}`,
        role: "variant",
        order: startOrder + specs.length,
        visible: true,
        paramOverrides: { scale: { mode: "set", value: num } },
      });
    } else if (kind === "cfg_rescale") {
      specs.push({
        id,
        name: `Rescale ${num}`,
        role: "variant",
        order: startOrder + specs.length,
        visible: true,
        paramOverrides: { cfg_rescale: { mode: "set", value: num } },
      });
    } else if (kind === "vibe_strength") {
      specs.push({
        id,
        name: `Vibe 强度 ${num}`,
        role: "variant",
        order: startOrder + specs.length,
        visible: true,
        vibeOverride: { mode: "adjust_source", strengths: [num] },
      });
    } else if (kind === "vibe_ie") {
      specs.push({
        id,
        name: `Vibe 提取 ${num}`,
        role: "variant",
        order: startOrder + specs.length,
        visible: true,
        vibeOverride: { mode: "adjust_source", infoExtracted: [num] },
      });
    }
  });
  return specs;
}
