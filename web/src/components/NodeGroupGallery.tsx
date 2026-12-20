import { ChevronDown, ChevronRight, ChevronsDownUp, ChevronsUpDown, Grid2X2, Grid3X3, Square } from "lucide-react";
import { useState, type ReactNode } from "react";

import { groupPrefix, prefixLabel } from "../nodes/groupPrefixes";
import { folderPath, type Source } from "../nodes/catalog";
import type { NodeRole } from "../nodes/types";
import { NodeGridMore } from "./NodeGridMore";

const sizes = {
  compact: { name: "紧凑", icon: Grid3X3, pixels: 480 },
  large: { name: "大图", icon: Grid2X2, pixels: 640 },
  extra: { name: "超大", icon: Square, pixels: 960 },
} as const;
type Size = keyof typeof sizes;
const SIZE_KEY = "promptatelier.node-gallery-size/v1";

function loadSize(): Size {
  try {
    const value = localStorage.getItem(SIZE_KEY);
    if (value === "compact" || value === "extra") return value;
  } catch { /* 无存储权限时沿用默认尺寸。 */ }
  return "large";
}

export function useCoverSize() {
  const [size, setSize] = useState(loadSize);
  const control = (
    <div aria-label="封面大小" className="node-gallery-size" role="group">
      {(Object.keys(sizes) as Size[]).map((key) => {
        const { name, icon: Icon } = sizes[key];
        return (
          <button aria-pressed={size === key} key={key} title={name} type="button" onClick={() => {
            setSize(key);
            try { localStorage.setItem(SIZE_KEY, key); } catch { /* 仅本次生效。 */ }
          }}>
            <Icon size={15} />{name}
          </button>
        );
      })}
    </div>
  );
  return { size, pixels: sizes[size].pixels, control };
}

function readFolds(key: string, current?: string): string[] {
  try {
    const stored: unknown = JSON.parse(localStorage.getItem(key) ?? "[]");
    const selected = current ? groupPrefix(current) : null;
    if (Array.isArray(stored)) return stored.filter((value) => typeof value === "string" && value !== selected);
  } catch { /* 损坏的偏好不影响浏览。 */ }
  return [];
}

export function usePrefixFolds(role: NodeRole, tab: "folder" | "collection", current?: Source) {
  const key = (type: string) => `promptatelier.node-gallery-folds/v1/${role}/${type}`;
  const [folds, setFolds] = useState(() => ({
    folder: readFolds(key("folder"), current?.type === "folder" ? folderPath(current.value) : undefined),
    collection: readFolds(key("collection"), current?.type === "collection" ? current.value : undefined),
  }));
  const [limits, setLimits] = useState<Record<string, number>>({});
  const hidden = folds[tab];
  function change(next: string[]) {
    setFolds({ ...folds, [tab]: next });
    try { localStorage.setItem(key(tab), JSON.stringify(next)); } catch { /* 仅本次生效。 */ }
  }
  const toggle = (prefix: string) => change(hidden.includes(prefix) ? hidden.filter((p) => p !== prefix) : [...hidden, prefix]);
  function more(prefix: string, limit: number) {
    setLimits((previous) => ({ ...previous, [prefix]: limit }));
  }
  return { hidden, change, toggle, limits, more };
}

type Section<T> = { prefix: string; rows: T[] };

export function FoldAll({ sections, folds }: { sections: Section<unknown>[]; folds: ReturnType<typeof usePrefixFolds> }) {
  const expanded = sections.some(({ prefix }) => !folds.hidden.includes(prefix));
  return (
    <button className="btn-ghost btn-sm node-fold-all" onClick={() => folds.change(expanded ? sections.map(({ prefix }) => prefix) : [])} type="button">
      {expanded ? <ChevronsDownUp size={15} /> : <ChevronsUpDown size={15} />}
      {expanded ? "全部收起" : "全部展开"}
    </button>
  );
}

// 每段先加载几行，滚动接近末尾再追加。进入成员详情时保留各段的页数，返回时可还原位置。
const PAGE = 16;

export function NodeGroupGallery<T>({ sections, grouped, folds, visible, onMore, renderCard }: {
  sections: Section<T>[];
  grouped: boolean;
  folds: ReturnType<typeof usePrefixFolds>;
  visible: number;
  onMore: () => void;
  renderCard: (entry: T) => ReactNode;
}) {
  return (
    <>
      {sections.map(({ prefix, rows }) => {
        const expanded = !grouped || !folds.hidden.includes(prefix);
        const limit = grouped ? folds.limits[prefix] ?? PAGE : visible;
        return (
          <section className="node-gallery-section" key={prefix}>
            {grouped ? (
              <h3>
                <button aria-expanded={expanded} aria-label={`前缀分组 ${prefixLabel(prefix)}`}
                  className="node-section-fold" onClick={() => folds.toggle(prefix)} type="button">
                  {expanded ? <ChevronDown size={16} /> : <ChevronRight size={16} />}
                  <strong>{prefixLabel(prefix)}</strong><span>{rows.length} 组</span>
                </button>
              </h3>
            ) : null}
            {expanded ? (
              <div className="node-cover-grid node-folder-grid">
                {rows.slice(0, limit).map(renderCard)}
                {rows.length > limit ? (
                  <NodeGridMore count={rows.length - limit} onMore={grouped ? () => folds.more(prefix, limit + PAGE) : onMore} />
                ) : null}
              </div>
            ) : null}
          </section>
        );
      })}
    </>
  );
}
