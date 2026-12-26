import { Fragment } from "react";
import type { DiffBadge } from "../types";

function PromptWords({ words }: { words: string[] }) {
  return words.map((word, i) => (
    <Fragment key={i}>
      {i > 0 && " "}
      <span className="cv2-changed-word">{word}{i < words.length - 1 && ","}</span>
    </Fragment>
  ));
}

export function ActualDiffBadge({ badge }: { badge: DiffBadge }) {
  const { text, tone, position } = badge;
  const label = <span className={`cv2-badge ${tone}`} title={text}>{text}</span>;
  if (!position) return label;

  return (
    <span className="cv2-position-change">
      {label}
      <span className="cv2-changed-words">
        {position.previous && (
          <span className="cv2-previous-words"><PromptWords words={position.previous} /> → </span>
        )}
        <PromptWords words={position.block} />
      </span>
    </span>
  );
}
