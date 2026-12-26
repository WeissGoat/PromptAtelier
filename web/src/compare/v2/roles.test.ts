import { describe, expect, it } from "vitest";
import { formatActualDiffBadges, formatVariantBadges, groupExperimentCellsByDiff, resolveCellEffective } from "./diffEngine";
import type { CompareExperiment, SourceCase, VariantSpec } from "./types";

const source = { role: "<name>", work: "<work>" };
const target = { role: "{{{<name>}}}", work: "" };
const variant: VariantSpec = {
  id: "v", order: 1, role: "variant", name: "v", visible: true, roleEdit: { source, target },
};
function row(name: string, work: string): SourceCase {
  return { id: name, name, roleBinding: { name, work, source: "node" },
    template: { prompt: [name, work, "light"].join(", "), negative: "", model: "nai-diffusion-3",
      seed: 1, steps: 28, sampler: "k_euler", scale: 5, width: 64, height: 64 } };
}

describe("cross-character recipes", () => {
  it("groups the operation, showing the real tags per row and preserving spelling overrides", () => {
    const a = row("first hero", "book"), b = row("second", "game");
    const exp: CompareExperiment = { id: "e", artistId: "a", name: "e", schema: "v2", createdAt: "", updatedAt: "",
      cases: [a, b], variants: [variant], cells: {} };
    const groups = groupExperimentCellsByDiff(exp);
    expect(groups).toHaveLength(1);
    expect(groups[0].label).toBe("角色, 作品 → {{{角色}}}");
    expect(formatVariantBadges(variant)[0].text).toBe(groups[0].label);
    const res = resolveCellEffective(a, variant, { prompt: "{{{first_hero}}},light" });
    expect(res.actualDiffKey).toBe(groups[0].key);
    expect(formatActualDiffBadges(res.actualDiff)[0].text).toContain("first_hero");
    expect(resolveCellEffective(a, { ...variant, promptDiff: { added: ["cloud"], removed: [] } }).actualDiffKey)
      .not.toBe(groups[0].key);
    expect(resolveCellEffective(a, variant, { prompt: "other, light" }).actualDiffKey).not.toBe(groups[0].key);
    expect(resolveCellEffective(a, { ...variant, roleEdit: { source, target: source } }).isNoOp).toBe(true);
  });

  it("preserves invisible source characters outside the bound tags", () => {
    const a = row("hero", "book");
    a.template.prompt += ", \uFEFFBREAK";
    expect(resolveCellEffective(a, variant).effectivePrompt).toBe("{{{hero}}}, light, \uFEFFBREAK");
  });

  it("keeps parentheses distinct from standalone work tags", () => {
    const a = row("hero (coat) (book)", "book");
    a.template.prompt = "2.0::hero_(coat)_(book)::, book::, light";
    const res = resolveCellEffective(a, { ...variant, roleEdit: {
      source: { role: "2.0::<name>_(<work>)::", work: "<work>::" },
      target: { role: "2.0::<name>_(0.1::<work>::)::", work: "" }, edit: [[["light"], ["sun"]]],
    } });
    expect(res.effectivePrompt).toBe("2.0::hero_(coat)_(0.1::book::)::, sun");
  });

  it("blocks missing or repeated characters and respects a manual occurrence", () => {
    const a = row("hero", "book");
    expect(resolveCellEffective({ ...a, roleBinding: null }, variant).actualDiff.positionIssue).toContain("未识别");
    a.template.prompt += ", hero";
    expect(resolveCellEffective(a, variant).actualDiff.positionIssue).toContain("不唯一");
    a.roleBinding = { ...a.roleBinding!, at: 0, source: "manual" };
    expect(resolveCellEffective(a, variant).effectivePrompt).toBe("{{{hero}}}, light, hero");
  });
});
