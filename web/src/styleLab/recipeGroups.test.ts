import { cleanup, renderHook } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";

import type { CustomGroups, StyleGroup } from "./api";
import { EMPTY_CUSTOM_GROUPS, newCustomGroup } from "./customGroups";
import { recipeGroups } from "./recipeGroups";
import { useRecipeFrequencies } from "./usePostFrequency";

const images = ["a", "b", "c", "d", "e"].map((id) => ({
  id, post: null, rel_path: `${id}.png`, prompt: id === "a" || id === "b" ? "ink" : "other", char_captions: [],
}));
const custom: CustomGroups = {
  ...EMPTY_CUSTOM_GROUPS,
  groups: [
    { ...newCustomGroup("家族"), id: "family" },
    { ...newCustomGroup("子组", "family"), id: "child" },
    { ...newCustomGroup("另一组", "family"), id: "sibling" },
  ],
  membership: { a: "child", b: "child", c: "sibling", d: "family", missing: "child" },
};
const dates = { date_from: null, date_to: null };
const auto: StyleGroup = {
  ...dates, id: "g1", name: "自动分组", signature: [], signature_kind: "artist",
  image_ids: ["a", "b", "c"], image_count: 3, post_count: 3,
  children: [
    { ...dates, id: "v1", variant: "变体", vibe: "no_vibe", model: null, image_ids: ["a", "b"], image_count: 2, post_count: 2 },
    { ...dates, id: "v2", variant: "基础", vibe: "no_vibe", model: null, image_ids: ["c"], image_count: 1, post_count: 1 },
  ],
};

afterEach(cleanup);

describe("recipe heat scopes", () => {
  it("counts current members, includes siblings in the parent only, and follows membership changes", () => {
    const resolve = (doc: CustomGroups) => recipeGroups({ kind: "custom", id: "child" }, null, "a", [auto], doc);
    const { result, rerender } = renderHook((groups) => useRecipeFrequencies(images, groups, "split"), {
      initialProps: resolve(custom),
    });
    expect(result.current.heat.map((scope) => [scope.id, scope.posts, scope.frequency.get("ink")])).toEqual([
      ["group", 2, 1], ["parent", 4, 0.5], ["workspace", 5, 0.4],
    ]);
    expect(result.current.frequency).toBe(result.current.heat[0].frequency);
    rerender(resolve({ ...custom, membership: { ...custom.membership, c: "child" } }));
    expect(result.current.heat[0].posts).toBe(3);
    expect(result.current.heat[0].frequency.get("ink")).toBeCloseTo(2 / 3);
  });

  it("uses the specific auto variant as the default instead of its family", () => {
    const groups = recipeGroups(null, "v1", "a", [auto], custom);
    const { result } = renderHook(() => useRecipeFrequencies(images, groups, "split"));
    expect(groups.regressionIds).toEqual(["a", "b"]);
    expect(result.current.heat.map((scope) => scope.posts)).toEqual([2, 3, 5]);
    expect(result.current.frequency?.get("ink")).toBe(1);
    expect(result.current.heat[1].frequency.get("ink")).toBeCloseTo(2 / 3);
  });

  it("picks up a later custom assignment for an unbound image without retargeting regression", () => {
    const groups = recipeGroups(null, null, "a", [auto], custom);
    expect(groups.group?.id).toBe("child");
    const { result } = renderHook(() => useRecipeFrequencies(images, groups, "split"));
    expect(result.current.frequency).toBe(result.current.heat[0].frequency);
    expect(result.current.frequency?.get("ink")).toBe(1);
    expect(groups.regressionIds).toEqual(auto.image_ids);
  });

  it("keeps only workspace heat when a linked group disappears and does not reuse its statistics", () => {
    const groups = recipeGroups({ kind: "custom", id: "deleted" }, null, "a", [auto], custom);
    const { result } = renderHook(() => useRecipeFrequencies(images, groups, "split"));
    expect(result.current.heat.map((scope) => scope.id)).toEqual(["workspace"]);
    expect(result.current.frequency).toBe(result.current.heat[0].frequency);
    expect(groups.regressionIds).toEqual([]);
    expect(recipeGroups(null, null, "e", [], custom).group).toBeUndefined();
  });
});
