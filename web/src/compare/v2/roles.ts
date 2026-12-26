import { normalizeTag, tokenizePrompt } from "../tagDiff";
import type { RoleBinding, RoleEdit, RoleSlot } from "./types";

export function plainRole(word: string) {
  return normalizeTag(word.replace(/[-+]?(?:\d*\.)?\d+::|::|[{}\[\]]/g, ""));
}

function identity(template: string, text: string) {
  const parts = template.split(/(<name>|<work>)/);
  const pattern = parts.map(s => s === "<name>" ? "(?<name>[^,]+)" :
    s === "<work>" ? "(?<work>[^,]+?)" : s.replace(/[.*+?^$()|[\]{}\\]/g, "\\$&")).join("");
  const values = new RegExp("^" + pattern + "$").exec(text)?.groups;
  return values && !Object.values(values).some(v => /::|[{}\[\]]/.test(v)) ? values : undefined;
}

export function describeRole({ source, target }: RoleEdit) {
  const slots = [source, target].map(s => [s.role, s.work]);
  const label = slots.map(s => s.filter(Boolean).join(", ").replace(/<name>/g, "角色").replace(/<work>/g, "作品")).join(" → ");
  return { key: "ROLE:" + JSON.stringify(slots), label };
}

function render(slot: RoleSlot, name: string, embedded: string, work: string) {
  return [slot.role.replace("<name>", () => name).replace("<work>", () => embedded),
    ...tokenizePrompt(slot.work.replace("<work>", () => work))];
}

// Mirror compare_roles.apply. Keep the actual source spelling and only bind
// the single character chosen for this row, even if other tags look similar.
export function applyRole(prompt: string, binding: RoleBinding | null | undefined, edit: RoleEdit) {
  const { source, target } = edit;
  if (!binding?.name) throw Error("未识别角色，请指定底图角色词");
  if (!binding.work && [source, target].some(s => s.work || s.role.includes("<work>"))) {
    throw Error("缺少作品词，请指定底图作品");
  }
  if (/[,，\n]/.test(binding.work)) throw Error("作品必须是单个提示词");
  // JS trim() strips U+FEFF, while Python str.strip() preserves it. A
  // historical tag may contain it even in the middle of the prompt.
  const tokens = prompt.split(/[,，\n]/)
    .map(t => t.replace(/^\p{White_Space}+|\p{White_Space}+$/gu, "")).filter(Boolean);
  const hits = tokens.flatMap((t, i) => plainRole(t) === plainRole(binding.name) ? [i] : []);
  if (binding.at != null && !hits.includes(binding.at)) throw Error("手动指定的角色位置已失效");
  if (binding.at == null && hits.length !== 1) throw Error("角色名称缺失或不唯一");
  const i = binding.at ?? hits[0];
  const values = identity(source.role, tokens[i]);
  if (!values) throw Error("角色权重起点不一致");
  const j = i + 1 + (source.work ? source.work.split(",").length : 0);
  const work = source.work ? identity(source.work, tokens.slice(i + 1, j).join(","))?.work : undefined;
  if (source.work && !work) throw Error("作品词起点不一致");
  if (work && values.work && plainRole(work) !== plainRole(values.work)) throw Error("角色名内外的作品不一致");
  const embedded = values.work ?? work ?? binding.work;
  if (plainRole(embedded) !== plainRole(binding.work)) throw Error("作品与来源节点不一致");
  if (!source.work && target.work && tokens.some(t => plainRole(t) === plainRole(binding.work))) {
    throw Error("底图已有作品词，请核对作品位置");
  }
  const updated = [...tokens.slice(0, i), ...render(target, values.name, embedded, work ?? embedded), ...tokens.slice(j)];
  const text = () => updated.length === tokens.length && updated.every((t, k) => t === tokens[k]) ? prompt : updated.join(", ");
  const rolePrompt = text();
  for (const [before, after] of edit.edit ?? []) {
    const matches = updated.flatMap((_, k) => before.every((word, n) => word === updated[k + n]) ? [k] : []);
    if (!before.length || matches.length !== 1) throw Error("提示词片段缺失或有多个匹配");
    updated.splice(matches[0], before.length, ...after);
  }
  return { rolePrompt, prompt: text() };
}
