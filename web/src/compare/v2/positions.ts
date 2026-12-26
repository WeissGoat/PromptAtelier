import { serialize, tokenize } from "../../styleLab/tokens";
import type {
  PositionAnchor, PositionChange, PositionChannel, PositionEdit, PositionPick, SourceCase,
} from "./types";

export const sectionNames: Record<string, string> = {
  "artist.1": "画风 1", "artist.2": "画风 2", "artist.3": "画风 3",
  "action.main": "动作正文", "background": "背景", "character.name": "角色名称",
  "character.traits": "角色特征", "character.outfit": "服装", prompt: "提示词", phrase: "指定短语",
};

export const positionWords = (text: string) => tokenize(text, true).tokens.map(t => t.text);
const section = (p: PositionAnchor) => p.section === "artist" ? "artist." + p.index : p.section;
const equal = (a: string[], b: string[]) => a.length === b.length && a.every((w, i) => b[i] === w);
const stable = (value: unknown) => JSON.stringify(value, (_, v) =>
  v && typeof v === "object" && !Array.isArray(v)
    ? Object.fromEntries(Object.keys(v).sort().map(k => [k, v[k]])) : v);

export function sameEdits(a: PositionEdit[], b: PositionEdit[]) {
  return stable(a) === stable(b);
}

export function positionKey(changes: PositionChange[]) {
  return "POS:" + stable(changes.map(c => [c.channel, c.op, c.block, c.from, c.to, c.previous]));
}

export function caption(p: PositionAnchor) {
  const label = p.section === "phrase" ? "" : sectionNames[section(p)];
  if (p.after?.length || p.before?.length) {
    return (label ? label + " · " : "") + (p.after?.length ? p.after.join(", ") + " 后" : p.before!.join(", ") + " 前");
  }
  if (p.section === "prompt") return p.edge === "before" ? "开头" : "末尾";
  return label + (p.edge === "before" ? "前" : "后");
}

export function positionLabel(c: PositionChange) {
  const prefix = c.channel === "negative" ? "负面 " : "";
  if (c.op === "order") return prefix + "词序变化";
  return prefix + (c.op === "move" ? "移动 " : "新增 ") + c.block.length + " 词 · " +
    (c.origin ? c.origin + " → " : "") + c.target;
}

function unique(hits: number[], what: string) {
  if (hits.length !== 1) throw new Error(what + (hits.length ? "存在多个匹配" : "未找到"));
  return hits[0];
}

function matches(seq: string[], block: string[], lo = 0, hi = seq.length) {
  const hits: number[] = [];
  for (let i = lo; i <= hi - block.length; i++) {
    if (block.every((w, j) => seq[i+j] === w)) hits.push(i);
  }
  return hits;
}

function locate(p: PositionAnchor, seq: string[], original: string[], layout: SourceCase["positionLayout"]) {
  const key = section(p);
  let lo = 0, hi = seq.length;
  if (!["prompt", "phrase"].includes(key)) {
    const span = layout?.[key] ?? layout?.[key + "." + p.edge];
    if (!span) throw new Error(sectionNames[key] + "边界不明确");
    [lo, hi] = span;
    if (lo < 0 || hi < lo || hi > original.length) throw new Error("底图已变化，请重新定位");
    if (!equal(seq, original)) {
      const window = original.slice(lo, hi);
      if (!window.length) throw new Error("编辑后边界不明确");
      lo = unique(matches(seq, window), "编辑后的节点片段");
      hi = lo + window.length;
    }
  }
  const phrase = [...(p.after ?? []), ...(p.before ?? [])];
  if (phrase.length) return unique(matches(seq, phrase, lo, hi), "参照词") + (p.after?.length ?? 0);
  if (key === "phrase" || !p.edge) throw new Error("请选择前后位置或参照词");
  return p.edge === "before" ? lo : hi;
}

// Keep the same token boundaries, all-or-nothing policy and edit order as compare_positions.py.
export function applyPositions(text: string, edits: PositionEdit[], base = text,
  layout?: SourceCase["positionLayout"], channel: PositionChannel = "prompt", pick?: PositionPick,
  moveLayouts?: SourceCase["positionMoveLayouts"]) {
  const original = positionWords(base);
  const doc = tokenize(text, true);
  const current = () => doc.tokens.map(t => t.text);
  const changes: PositionChange[] = [];
  for (const [index, edit] of edits.entries()) {
    const seq = current();
    const { op, block, from, to } = edit;
    if (!block.length || !equal(positionWords(block.join(", ")), block)) throw new Error("请按完整词或权重组选择");
    let start: number | undefined;
    let reduced: SourceCase["positionLayout"];
    let rest: string[] = [];
    if (op === "move") {
      let hits = matches(seq, block);
      if (hits.length === 1 && equal(seq, original)) {
        reduced = moveLayouts?.[hits[0] + ":" + block.length];
        rest = seq.slice(0, hits[0]).concat(seq.slice(hits[0] + block.length));
      }
      if (from) {
        const point = reduced ? locate(from, rest, rest, reduced) : locate(from, seq, original, layout);
        hits = hits.filter(i => point === i || (!reduced && point === i + block.length));
      }
      start = unique(hits, "待移动的词块");
    }
    const manual = pick?.index === index;
    if (manual && (pick.text !== text || stable(pick.edits) !== stable(edits))) throw new Error("本行定位已失效，请重新指定");
    let dest: number;
    if (manual) dest = pick.at;
    else if (reduced && start != null && !["prompt", "phrase"].includes(to.section)) {
      dest = locate(to, rest, rest, reduced);
      if (dest > start) dest += block.length;
    } else dest = locate(to, seq, original, layout);
    if (!Number.isInteger(dest) || dest < 0 || dest > seq.length) throw new Error("本行位置超出范围");
    let at = dest;
    if (start !== undefined) {
      if (at > start && at < start + block.length) throw new Error("目标位于待移动词块内部");
      doc.tokens.splice(start, block.length);
      if (at > start) at -= block.length;
    }
    doc.tokens.splice(at, 0, ...block.map(text => ({ text, sep: "" })));
    if (equal(current(), seq)) continue;
    changes.push({ op, block, channel, at, start, from, to: manual ? { manual: dest } : to,
      origin: op === "move" ? (from ? caption(from) : "原位置") : undefined,
      target: manual ? "本行指定" : caption(to) });
  }
  if (equal(current(), positionWords(text))) return { text, changes: [] };
  const result = serialize(doc);
  if (!equal(positionWords(result), current())) throw new Error("编辑会破坏原权重边界");
  return { text: result, changes };
}

export function orderChange(base: string, value: string, channel: PositionChannel): PositionChange[] {
  const a = positionWords(base), b = positionWords(value);
  if (equal(a, b) || !equal([...a].sort(), [...b].sort())) return [];
  let i = 0, j = a.length;
  while (a[i] === b[i]) i++;
  while (a[j-1] === b[j-1]) j--;
  return [{ channel, op: "order", block: b.slice(i,j), previous: a.slice(i,j), at: i, target: "词序变化" }];
}
