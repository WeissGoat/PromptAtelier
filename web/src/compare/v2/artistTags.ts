import { normalizeTag, tokenizePrompt } from "../tagDiff";
import type { VariantSpec } from "./types";

export function parseArtistTags(text: string) {
  const lines = text.replace(/^\uFEFF/, "").split(/\r?\n/);
  const boundary = lines.findIndex((line) =>
    /^\s*(?:=|(?:type|uc|origin_uc|after_uc|negative_prompt|after_negative_prompt|origin_clear|gen_json|gen_param)\s*[,，])/i.test(line),
  );
  const rest = boundary < 0 ? [] : lines.splice(boundary);
  const prompt = lines.join("\n").trim();
  const body = lines.filter((line) => !/^\s*#/.test(line)).join("\n");
  const counts = new Map<string, number>();
  for (const tag of tokenizePrompt(body).map(normalizeTag)) {
    counts.set(tag, (counts.get(tag) ?? 0) + 1);
  }
  return { prompt, rest, counts };
}

export function matchArtistVariant(counts: Map<string, number>, diff: VariantSpec["promptDiff"]) {
  const replacements = (diff?.replaced ?? []).filter(({ from, to }) => from.trim() && to.trim());
  const added = [...(diff?.added ?? []), ...replacements.map(({ to }) => to)];
  const removed = [...(diff?.removed ?? []), ...replacements.map(({ from }) => from)];
  const remaining = new Map(counts);
  const changes = [
    ...added.filter((tag) => tag.trim()).map((tag) => {
      const key = normalizeTag(tag);
      const count = remaining.get(key) ?? 0;
      remaining.set(key, count - 1);
      return { tag, added: true, ok: count > 0 };
    }),
    ...removed.filter((tag) => tag.trim()).map((tag) => ({
      tag, added: false, ok: !counts.has(normalizeTag(tag)),
    })),
  ];
  const matched = counts.size > 0 && changes.length > 0 && changes.every((change) => change.ok);
  return { changes, matched };
}
