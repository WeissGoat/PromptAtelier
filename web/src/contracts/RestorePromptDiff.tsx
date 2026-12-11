import { diffArrays, diffWordsWithSpace } from "diff";
import { useState, type ReactNode } from "react";

import type { FormatSummary } from "./types";

type Term = { text: string; moved?: boolean };
type Hunk = { before: Term[]; after: Term[] };
type Side = keyof Hunk;
const PREVIEW_TERMS = 5;

function compareTerms(before: string, after: string, separator: string) {
  const terms = (text: string) => text.split(/\r?\n/).flatMap(line => line.split(separator))
    .map(term => term.trim()).filter(Boolean);
  const parts = diffArrays(terms(before), terms(after));
  const hunks: Hunk[] = [];
  const sequence: Record<Side, Array<{ text: string; change?: Term }>> = { before: [], after: [] };
  const removed = new Map<string, Term[]>();
  let shared = 0;
  let hunk: Hunk | undefined;
  for (const part of parts) {
    if (!part.added && !part.removed) {
      shared += part.value.length;
      for (const text of part.value) {
        sequence.before.push({ text });
        sequence.after.push({ text });
      }
      hunk = undefined;
      continue;
    }
    if (!hunk) {
      hunk = { before: [], after: [] };
      hunks.push(hunk);
    }
    const side = part.removed ? "before" : "after";
    for (const text of part.value) {
      const term = { text };
      hunk[side].push(term);
      sequence[side].push({ text, change: term });
      if (part.removed) {
        if (!removed.has(text)) removed.set(text, []);
        removed.get(text)!.push(term);
      }
    }
  }
  for (const group of hunks) {
    for (const term of group.after) {
      const original = removed.get(term.text)?.pop();
      if (original) original.moved = term.moved = true;
    }
  }
  return { hunks, sequence, shared };
}

function marked(text: string, side: Side, moved: boolean | undefined, key: number) {
  const sign = moved ? "↕" : side === "before" ? "−" : "+";
  return <mark className={`ct-restore-mark ${moved ? "is-moved" : `is-${side}`}`} key={key}
    title={moved ? "位置调整" : side === "before" ? "移除的词" : "加入的词"}>
    <span aria-hidden="true" className="ct-restore-sign">{sign}</span>{text}</mark>;
}

function markedOriginal(raw: string, sequence: ReturnType<typeof compareTerms>["sequence"][Side], side: Side) {
  let cursor = 0;
  const content: ReactNode[] = [];
  for (const [index, { text, change }] of sequence.entries()) {
    const start = raw.indexOf(text, cursor);
    content.push(raw.slice(cursor, start), change ? marked(text, side, change.moved, index) : text);
    cursor = start + text.length;
  }
  content.push(raw.slice(cursor));
  return content;
}

function ChangeRow({ group }: { group: Hunk }) {
  const [expanded, setExpanded] = useState(false);
  const hidden = group.before.slice(PREVIEW_TERMS).length + group.after.slice(PREVIEW_TERMS).length;
  return <div className="ct-restore-hunk">
    <div className="ct-restore-pair">{(["before", "after"] as const).map(side =>
      <div className="ct-restore-terms" key={side}>
        {(expanded ? group[side] : group[side].slice(0, PREVIEW_TERMS)).map((t, i) => marked(t.text, side, t.moved, i))}
        {!group[side].length && <span className="muted" aria-label="此处无词">—</span>}
      </div>)}</div>
    {hidden > 0 && <button className="ct-restore-expand" type="button" aria-expanded={expanded}
      onClick={() => setExpanded(!expanded)}>{expanded ? "收起此段" : `展开其余 ${hidden} 项变化`}</button>}
  </div>;
}

export function RestorePromptDiff({ before, after, profile, beforeLabel = "当前契约", afterLabel = "回退后" }: {
  before: string; after: string; profile: FormatSummary; beforeLabel?: string; afterLabel?: string;
}) {
  const [full, setFull] = useState(false);
  if (before === after) return <p className="muted">与当前契约一致</p>;
  const comparison = profile.newline === "keep" ? null : compareTerms(before, after, profile.separator || ",");
  const formatOnly = comparison?.hunks.length === 0;
  const showOriginal = full || !comparison;
  const words = !comparison ? diffWordsWithSpace(before, after) : [];
  return <>
    {formatOnly && <p className="muted">词和顺序相同，仅分隔或换行格式有变化。</p>}
    {comparison && <button className="ct-restore-switch" type="button" aria-expanded={full} onClick={() => setFull(!full)}>
      {full ? "只看变化" : "查看全文对照"}{!full && !formatOnly && comparison.shared > 0 && <small> · 已隐藏 {comparison.shared} 个相同词</small>}
    </button>}
    {(showOriginal || !formatOnly) && <div className="ct-restore-comparison">
      <div className="ct-restore-pair ct-restore-columns"><strong>{beforeLabel}</strong><strong>{afterLabel}</strong></div>
      {showOriginal ? <div className="ct-restore-pair ct-restore-original">{(["before", "after"] as const).map(side => {
        const raw = side === "before" ? before : after;
        return <pre key={side}>{!raw ? "（空）" : comparison ? markedOriginal(raw, comparison.sequence[side], side)
          : words.filter(part => side === "before" ? !part.added : !part.removed).map((part, i) =>
            part.added || part.removed ? marked(part.value, side, false, i) : part.value)}</pre>;
      })}</div> : comparison?.hunks.map((group, i) => <ChangeRow key={i} group={group} />)}
    </div>}
  </>;
}
