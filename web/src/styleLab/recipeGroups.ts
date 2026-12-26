import type { CustomGroups, GroupRef, StyleGroup } from "./api";
import { customAsStyleGroup } from "./customGroups";
import { modelLabel } from "./format";

export type RecipeGroups = {
  group?: StyleGroup;
  parent?: StyleGroup;
  /** 热力图和划分建议的范围不改变配方的回归对照候选。 */
  regressionIds: string[] | null;
};

/** 配方指定子组时保留这一层，向上展开一层供热力图对照。 */
export function recipeGroups(
  sourceGroup: GroupRef | null | undefined,
  groupId: string | null | undefined,
  sourceId: string | undefined,
  groups: StyleGroup[],
  custom?: CustomGroups,
): RecipeGroups {
  const id = sourceGroup?.id ?? groupId;
  const linked = sourceGroup?.kind === "custom";
  const inferredId = !id && sourceId ? custom?.membership[sourceId] : undefined;
  const byImage = () => groups.find((item) => sourceId && item.image_ids.includes(sourceId));
  if (linked || inferredId) {
    const found = custom?.groups.find((item) => item.id === (linked ? id : inferredId));
    if (!custom || !found) return { regressionIds: [] };
    const parent = custom.groups.find((item) => item.id === found.parent_id);
    const group = customAsStyleGroup(found, custom);
    return {
      group,
      parent: parent && customAsStyleGroup(parent, custom),
      regressionIds: linked ? group.image_ids : byImage()?.image_ids ?? null,
    };
  }
  const family = (id && groups.find((item) => item.id === id || item.children.some((child) => child.id === id))) || byImage();
  const child = family?.children.find((item) => item.id === id);
  const regressionIds = child?.image_ids ?? family?.image_ids ?? null;
  if (!family || !child || child.image_ids.length === family.image_ids.length) {
    return { group: family, regressionIds };
  }
  return {
    group: {
      ...family, ...child, children: [],
      name: [family.name, child.variant, modelLabel(child.model)].filter(Boolean).join(" · "),
    },
    parent: family,
    regressionIds,
  };
}
