import { describe, expect, it } from "vitest";
import { formatActualDiffBadges, getCaseDuplicateMap, resolveCellEffective } from "./diffEngine";
import { pairPositionDiff, positionPeers } from "./pairPositions";
import { applyPositions, positionWords } from "./positions";
import type { PositionAnchor, PositionEdit, SourceCase, VariantSpec } from "./types";

const late: PositionAnchor = { section: "action.main", edge: "after" };
const early: PositionAnchor = { section: "artist", index: 2, after: ["sharp"], before: ["light"] };
const sample: SourceCase = {
  id: "case", name: "A", positionLayout: { "artist.2": [1, 3], "action.main": [3, 4] },
  template: { prompt: "name, sharp, light, wave, green", negative: "fog, blur", model: "nai-diffusion-3",
    seed: 100, steps: 28, sampler: "k_euler", scale: 5, width: 64, height: 64 },
};
function variant(id: string, to: PositionAnchor, op: PositionEdit["op"] = "insert", block = ["blue", "blue"]): VariantSpec {
  return { id, name: id, order: 1, visible: true, role: "variant", promptDiff: { added: [], removed: [], positionEdits: [{ to, op, block }] } };
}
const a = variant("late", late), b = variant("early", early);

describe("relative position recipes", () => {
  it("recognizes reversible moves between siblings only with identical remaining tokens", () => {
    const left = resolveCellEffective(sample, a);
    const right = resolveCellEffective(sample, b);
    const side = (r: typeof left) => ({ label: "", path: "", actualDiff: r.actualDiff, prompt: r.effectivePrompt });
    expect(left.actualDiffKey).not.toBe(right.actualDiffKey);
    expect(formatActualDiffBadges(right.actualDiff)).toEqual([{
      text: "新增 2 词 · 画风 2 · sharp 后", tone: "position", position: right.actualDiff.positions![0],
    }]);
    const diff = pairPositionDiff(side(left), side(right))!;
    expect(diff.promptAdded).toEqual([]);
    expect(diff.promptRemoved).toEqual([]);
    expect(diff.positions?.[0]).toMatchObject({ op: "move", start: 4, at: 2, origin: "动作正文后" });
    expect(pairPositionDiff(side(right), side(left))?.positions?.[0]).toMatchObject({ start: 2, at: 4, target: "动作正文后" });
    expect(pairPositionDiff(side(right), { ...side(left), prompt: left.effectivePrompt + ", cloudy" })).toBeUndefined();
    const peers = positionPeers(sample, [a,b], { late: { status: "succeeded", resultImage: { path: "a.png" } } }, b.id, right);
    expect(peers.map(p => p.variantId)).toEqual(["late"]);
  });

  it("handles pure order changes, negative moves and normalized group keys", () => {
    const move = variant("move", early, "move", ["wave"]);
    const initial = resolveCellEffective(sample, move);
    expect(initial.isNoOp).toBe(false);
    expect(initial.actualDiffKey).toBe('POS:[["prompt","move",["wave"],null,{"after":["sharp"],"before":["light"],"index":2,"section":"artist"},null]]');
    const another: SourceCase = { ...sample, template: { ...sample.template, prompt: "a, b, sharp, light, wave, sky" },
      positionLayout: { "artist.2": [2,4] } };
    expect(resolveCellEffective(another, move).actualDiffKey).toBe(initial.actualDiffKey);
    expect(resolveCellEffective(sample, { ...move, promptDiff: undefined,
      negativeDiff: variant("n", { section: "prompt", edge: "after" }, "move", ["fog"]).promptDiff }).effectiveNegative).toBe("blur, fog");
    expect(resolveCellEffective(sample, a, {prompt: "name, sharp, light, green, wave"}).actualDiff.positions?.[0].op).toBe("order");
  });

  it("skips ambiguous targets independently of duplicates and invalidates stale row overrides", () => {
    const pending = variant("pending", { section: "artist", index: 3, edge: "before" });
    const result = getCaseDuplicateMap(sample, [pending, a, { ...a, id: "same" }]);
    expect(result.get("pending")).toMatchObject({ isDuplicate: false, isRunnable: false });
    expect(result.get("late")?.isRunnable).toBe(true);
    expect(result.get("same")?.isDuplicate).toBe(true);
    const pick = { index: 0, at: 2, text: sample.template.prompt, edits: pending.promptDiff!.positionEdits! };
    const override = { positionPicks: { prompt: pick } };
    expect(resolveCellEffective(sample, pending, override).effectivePrompt).toBe("name, sharp, blue, blue, light, wave, green");
    expect(resolveCellEffective(sample, a, override).actualDiff.positionIssue).toContain("失效");
    expect(resolveCellEffective(sample, variant("p", late, "move", ["missing"])).actualDiff.positionIssue).toContain("未找到");
  });

  it("preserves protected groups and never splits a weighted or random block", () => {
    const text = "one, 1.3::night, sky::, ||sun, day||, {a, b}";
    expect(positionWords(text)).toHaveLength(4);
    const edit: PositionEdit = { op: "move", block: ["sky"], to: { section: "prompt", edge: "before" } };
    expect(() => applyPositions(text, [edit])).toThrow("未找到");
    expect(applyPositions(text, [{ ...edit, block: ["{a, b}"] }]).text).toBe("{a, b}, one, 1.3::night, sky::, ||sun, day||");
    expect(() => applyPositions("sky, sky", [edit])).toThrow("多个");
    expect(applyPositions("sky, day", [edit]).changes).toHaveLength(0);
  });
});
