import { computeTagDiff } from "../tagDiff";
import { resolveCellEffective } from "./diffEngine";
import { orderChange, positionWords } from "./positions";
import type { ActualCellDiff, CellResult, ComparePairSide, EffectiveResolvedCell, SourceCase, VariantSpec } from "./types";

// Claim a move only if removing the named block on both sides leaves exactly the same ordered text.
export function pairPositionDiff(left: ComparePairSide, right: ComparePairSide): ActualCellDiff | undefined {
  const a = left.actualDiff?.positions, b = right.actualDiff?.positions;
  if (a?.length !== 1 || b?.length !== 1 || left.actualDiff?.positionIssue || right.actualDiff?.positionIssue) return;
  const x = a[0], y = b[0], channel = x.channel;
  const equal = (u: string[], v: string[]) => u.length === v.length && u.every((w,i) => w === v[i]);
  if (x.op === "order" || y.op === "order" || y.channel !== channel || x.at === y.at || !equal(x.block, y.block)) return;
  const first = positionWords(left[channel] ?? ""), second = positionWords(right[channel] ?? "");
  if (!equal(first.splice(x.at, x.block.length), x.block)
    || !equal(second.splice(y.at, y.block.length), y.block) || !equal(first, second)) return;
  const other = channel === "prompt" ? "negative" : "prompt";
  const delta = computeTagDiff(left[other] ?? "", right[other] ?? "");
  const paramChanges: ActualCellDiff["paramChanges"] = [];
  for (const k of Object.keys(right.params ?? {}) as (keyof EffectiveResolvedCell["effectiveParams"])[]) {
    const from = left.params?.[k], to = right.params?.[k];
    if (from === to) continue;
    const label = [...(left.actualDiff?.paramChanges ?? []), ...(right.actualDiff?.paramChanges ?? [])].find(p => p.key === k)?.label;
    paramChanges.push({ key: k, label: label ?? k, from: typeof from === "boolean" ? String(from) : from,
      to: typeof to === "boolean" ? String(to) : to });
  }
  const vibeChanged = JSON.stringify(left.vibe) !== JSON.stringify(right.vibe);
  return {
    positions: [{ ...y, op: "move", start: x.at, origin: x.target },
      ...orderChange(left[other] ?? "", right[other] ?? "", other)],
    promptAdded: other === "prompt" ? delta.added : [], promptRemoved: other === "prompt" ? delta.removed : [],
    negativeAdded: other === "negative" ? delta.added : [], negativeRemoved: other === "negative" ? delta.removed : [],
    paramChanges, vibeChange: vibeChanged ? { mode: "pair", fromSummary: left.vibe?.label ?? "",
      toSummary: right.vibe?.label ?? "", label: "Vibe 变化" } : null,
  };
}

export function positionPeers(sc: SourceCase, variants: VariantSpec[], row: Record<string, CellResult>,
  variantId: string, right?: EffectiveResolvedCell) {
  if (!right?.actualDiff.positions?.length) return [];
  const target = { path: "", label: "", prompt: right.effectivePrompt, negative: right.effectiveNegative, actualDiff: right.actualDiff };
  return variants.flatMap(v => {
    const cell = row[v.id];
    if (v.id === variantId || v.role === "baseline" || !cell?.resultImage?.path) return [];
    const r = resolveCellEffective(sc, v, cell.cellOverride);
    const side = { variantId: v.id, label: v.name, path: cell.resultImage.path, prompt: r.effectivePrompt,
      negative: r.effectiveNegative, actualDiff: r.actualDiff, params: r.effectiveParams, vibe: r.effectiveVibe };
    return pairPositionDiff(side, target) ? [side] : [];
  });
}
