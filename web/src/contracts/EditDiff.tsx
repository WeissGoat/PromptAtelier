import { diffLines } from "diff";
import { diffAgainstSource } from "./analysis";

export type EditChange = { label: string; before: string; after: string };

export function EditDiff({ label, before, after, prompt }: EditChange & { prompt?: boolean }) {
  if (before === after) return null;
  const tags = prompt ? diffAgainstSource(after, before) : [];
  const lines = <pre className="ct-edit-lines">{diffLines(before, after).map((part, i) =>
    <span key={i} className={part.added ? "diff-added" : part.removed ? "diff-removed" : ""}>
      {part.value.replace(/\n$/, "").split("\n").map((line, j) =>
        <span className="ct-edit-line" key={j}>{part.added ? "+ " : part.removed ? "− " : "  "}{line}</span>)}
    </span>)}</pre>;
  return <section className="ct-diff" aria-label={label}>
    <strong>{label}</strong>
    {tags.length > 0 && <ul className="ct-diff-list">{tags.map((tag) =>
      <li key={tag.key} className={`diff-${tag.type}`}>
        {"from" in tag && <del>{tag.from}</del>}{tag.type === "rewrite" && " → "}{"to" in tag && <ins>{tag.to}</ins>}
      </li>)}</ul>}
    {prompt ? <details open={!tags.length}><summary>逐行对照</summary>{lines}</details> : lines}
  </section>;
}
