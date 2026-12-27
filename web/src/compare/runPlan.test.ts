import { describe, expect, it, vi } from "vitest";

import { createDefaultPromptBehaviorGroup } from "../workspace/promptBehavior";
import type { CompareCombination } from "./matrix";
import { buildCompareRunPlan, compareRunCount } from "./runPlan";

const matrix = [
  { combinationId: "a", artist: null, character: null, action: null, promptBehavior: createDefaultPromptBehaviorGroup().primary },
  { combinationId: "b", artist: null, character: null, action: null, promptBehavior: createDefaultPromptBehaviorGroup().primary },
] satisfies CompareCombination[];

describe("buildCompareRunPlan", () => {
  it("increments without truncating at 32 bits or rounding uint64 values", () => {
    for (const [seed, expected] of [
      ["4294967295", [4294967295, 4294967297]],
      ["6193685524", [6193685524, 6193685526]],
      ["18446744073709551612", ["18446744073709551612", "18446744073709551614"]],
    ] as const) {
      const plan = buildCompareRunPlan(matrix, { n: 2, nt: 2, seed, randomSeed: vi.fn() });
      expect(plan.groups.map(group => group.seed)).toEqual(expected);
    }
    expect(() => buildCompareRunPlan(matrix, {
      n: 1, nt: 2, seed: "18446744073709551615", randomSeed: vi.fn(),
    })).toThrow("调整起始种子");
  });

  it("expands complete matrix groups in group-first order with explicit seeds", () => {
    const plan = buildCompareRunPlan(matrix, { n: 3, seed: "42", randomSeed: vi.fn() });

    expect(plan.groups.map((group) => group.seed)).toEqual([42, 43, 44]);
    expect(plan.items.map((item) => item.runId)).toEqual([
      "group-001::a",
      "group-001::b",
      "group-002::a",
      "group-002::b",
      "group-003::a",
      "group-003::b",
    ]);
  });

  it("creates a distinct random seed for every group", () => {
    const randomSeed = vi.fn()
      .mockReturnValueOnce(100)
      .mockReturnValueOnce(100)
      .mockReturnValueOnce(200);
    const plan = buildCompareRunPlan(matrix, { n: 3, seed: "-1", randomSeed });

    expect(plan.groups.map((group) => group.seed)).toEqual([100, 101, 200]);
    expect(randomSeed).toHaveBeenCalledTimes(3);
  });

  it.each([0, -1, 1.5, Number.NaN])("rejects invalid n %s", (n) => {
    expect(() => buildCompareRunPlan(matrix, { n, seed: "-1", randomSeed: () => 1 }))
      .toThrow("Compare N 必须是大于等于 1 的整数");
  });

  it("spaces explicit seeds by nt to prevent sample seed collisions across groups", () => {
    const plan = buildCompareRunPlan(matrix, { n: 3, nt: 2, seed: "42", randomSeed: vi.fn() });

    expect(plan.groups.map((group) => group.seed)).toEqual([42, 44, 46]);
  });

  it("calculates the total number of run items", () => {
    expect(compareRunCount(12, 4)).toBe(48);
    expect(compareRunCount(12, 4, 2)).toBe(96);
    expect(compareRunCount(12, 0)).toBe(0);
    expect(compareRunCount(12, 4, 0)).toBe(0);
  });
});
