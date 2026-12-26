import { Search } from "lucide-react";
import { forwardRef, useImperativeHandle, useLayoutEffect, useMemo, useRef, useState } from "react";

import type { ImageFlag, ImageCard } from "./api";
import { sourceImageUrl } from "./api";
import { flagLabels, modelLabel, vibeKey, vibeLabel } from "./format";
import { sourceViewerItem, useImageViewer } from "./ImageViewer";

export type ImageFilters = {
  query: string;
  models: string[];
  vibes: string[];
  flags: ImageFlag[];
  hideSpecial: boolean;
};

export const emptyFilters: ImageFilters = { query: "", models: [], vibes: [], flags: [], hideSpecial: false };

const SPECIAL_FLAGS: ImageFlag[] = ["no_metadata", "inpaint", "img2img"];

export function filterImages<T extends ImageCard>(images: T[], filters: ImageFilters, prompts?: Record<string, string>): T[] {
  const query = filters.query.trim().toLowerCase();
  return images.filter((image) => {
    if (filters.models.length && !filters.models.includes(image.model ?? "")) {
      return false;
    }
    if (filters.vibes.length && !filters.vibes.includes(vibeKey(image))) {
      return false;
    }
    if (filters.flags.length && !filters.flags.some((flag) => image.flags.includes(flag))) {
      return false;
    }
    if (filters.hideSpecial && image.flags.some((flag) => SPECIAL_FLAGS.includes(flag))) {
      return false;
    }
    if (query) {
      const prompt = prompts?.[image.id] ?? ("prompt" in image ? image.prompt : "");
      const haystack = `${prompt}\n${image.rel_path}\n${image.post?.title ?? ""}`.toLowerCase();
      if (!haystack.includes(query)) {
        return false;
      }
    }
    return true;
  });
}

function countBy(images: ImageCard[], keyOf: (image: ImageCard) => string[]): Array<[string, number]> {
  const counts = new Map<string, number>();
  for (const image of images) {
    for (const key of keyOf(image)) {
      counts.set(key, (counts.get(key) ?? 0) + 1);
    }
  }
  return [...counts.entries()].sort((a, b) => b[1] - a[1]);
}

function toggle<T>(values: T[], value: T): T[] {
  return values.includes(value) ? values.filter((item) => item !== value) : [...values, value];
}

type FilterPanelProps = {
  id: string;
  expanded: boolean;
  images: ImageCard[];
  filters: ImageFilters;
  header?: React.ReactNode;
  onChange: (filters: ImageFilters) => void;
};

export function FilterPanel({ id, expanded, images, filters, header, onChange }: FilterPanelProps) {
  const models = useMemo(() => countBy(images, (image) => [image.model ?? ""]), [images]);
  const vibes = useMemo(() => countBy(images, (image) => [vibeKey(image)]), [images]);
  const flags = useMemo(() => countBy(images, (image) => image.flags), [images]);
  const posts = useMemo(() => new Set(images.map((image) => image.post?.dir_name ?? image.rel_path)).size, [images]);

  return (
    <aside aria-label="分组与筛选" className="sl-filters" data-expanded={expanded} id={id}>
      {header}
      <label className="sl-search">
        <Search size={14} aria-hidden="true" />
        <input
          aria-label="搜索提示词或文件名"
          onChange={(event) => onChange({ ...filters, query: event.target.value })}
          placeholder="搜索提示词 / 文件名"
          value={filters.query}
        />
      </label>
      <p className="sl-filter-summary">
        {images.length} 张 · {posts} 个投稿
      </p>

      <FilterGroup title="模型">
        {models.map(([model, count]) => (
          <FilterChip
            active={filters.models.includes(model)}
            count={count}
            key={model || "none"}
            label={modelLabel(model || null)}
            onClick={() => onChange({ ...filters, models: toggle(filters.models, model) })}
          />
        ))}
      </FilterGroup>

      <FilterGroup title="Vibe">
        {vibes.map(([key, count]) => (
          <FilterChip
            active={filters.vibes.includes(key)}
            count={count}
            key={key || "none"}
            label={vibeLabel(key)}
            onClick={() => onChange({ ...filters, vibes: toggle(filters.vibes, key) })}
          />
        ))}
      </FilterGroup>

      {flags.length ? (
        <FilterGroup title="标记">
          {flags.map(([flag, count]) => (
            <FilterChip
              active={filters.flags.includes(flag as ImageFlag)}
              count={count}
              key={flag}
              label={flagLabels[flag as ImageFlag] ?? flag}
              onClick={() => onChange({ ...filters, flags: toggle(filters.flags, flag as ImageFlag) })}
            />
          ))}
        </FilterGroup>
      ) : null}

      <label className="sl-check">
        <input
          checked={filters.hideSpecial}
          onChange={(event) => onChange({ ...filters, hideSpecial: event.target.checked })}
          type="checkbox"
        />
        隐藏重绘、图生图和无元数据
      </label>
      {filters.query || filters.models.length || filters.vibes.length || filters.flags.length || filters.hideSpecial ? (
        <button className="sl-link-btn" onClick={() => onChange(emptyFilters)} type="button">
          清除筛选
        </button>
      ) : null}
    </aside>
  );
}

function FilterGroup({ title, children }: { title: string; children: React.ReactNode }) {
  return (
    <section className="sl-filter-group">
      <h3>{title}</h3>
      <div className="sl-filter-chips">{children}</div>
    </section>
  );
}

function FilterChip({ label, count, active, onClick }: { label: string; count: number; active: boolean; onClick: () => void }) {
  return (
    <button aria-pressed={active} className={`sl-filter-chip ${active ? "on" : ""}`} onClick={onClick} type="button">
      <span>{label}</span>
      <span className="sl-count">{count}</span>
    </button>
  );
}

type ImageGridProps = {
  pickingComparison: boolean;
  comparisonId: string | null;
  workspaceId: string;
  images: ImageCard[];
  selectedId: string | null;
  onSelect: (id: string) => void;
};

const TILE_MIN_WIDTH = 140;
const GAP = 8;
const HEADER_HEIGHT = 38;
const OVERSCAN_ROWS = 2;

export type ImageGridHandle = { scrollToIndex: (index: number) => void };

export const ImageGrid = forwardRef<ImageGridHandle, ImageGridProps>(function ImageGrid({ workspaceId, images, selectedId, onSelect, pickingComparison, comparisonId }, ref) {
  const grid = useRef<HTMLDivElement>(null);
  const lastCompareClick = useRef<string | null>(null);
  const [viewport, setViewport] = useState({ width: 600, height: 800, top: 0 });
  useLayoutEffect(() => {
    const element = grid.current!;
    const scroller = element.parentElement!;
    function measure() {
      const width = element.clientWidth;
      const height = scroller.clientHeight;
      const top = scroller.scrollTop;
      setViewport((old) => old.width === width && old.height === height && old.top === top ? old : { width, height, top });
    }
    measure();
    const observer = typeof ResizeObserver !== "undefined" ? new ResizeObserver(measure) : null;
    observer?.observe(scroller);
    scroller.addEventListener("scroll", measure, { passive: true });
    return () => { observer?.disconnect(); scroller.removeEventListener("scroll", measure); };
  }, []);
  const columns = Math.max(1, Math.floor((viewport.width + GAP) / (TILE_MIN_WIDTH + GAP)));
  const tileWidth = (viewport.width - GAP * (columns - 1)) / columns;
  const stride = tileWidth * 4 / 3 + GAP;
  const viewer = useImageViewer();
  const sections = useMemo(() => {
    const result: Array<{ key: string; title: string; subtitle: string; images: ImageCard[] }> = [];
    for (const image of images) {
      const key = image.post?.dir_name ?? "__loose__";
      let section = result[result.length - 1];
      if (!section || section.key !== key) {
        section = {
          key,
          title: image.post?.title || image.post?.dir_name || "散图",
          subtitle: [image.post?.date, image.post?.post_id].filter(Boolean).join(" · "),
          images: [],
        };
        result.push(section);
      }
      section.images.push(image);
    }
    return result;
  }, [images]);

  const layout = useMemo(() => {
    let top = 0;
    let first = 0;
    return sections.map((section) => {
      const rows = Math.ceil(section.images.length / columns);
      const height = HEADER_HEIGHT + rows * stride - GAP;
      const group = { ...section, top, height, first };
      top += height;
      first += section.images.length;
      return group;
    });
  }, [sections, columns, stride]);
  const last = layout[layout.length - 1];
  const height = last ? last.top + last.height : 0;
  useImperativeHandle(ref, () => ({
    scrollToIndex(index) {
      const section = layout.find((item) => index >= item.first && index < item.first + item.images.length);
      const scroller = grid.current?.parentElement;
      if (!section || !scroller) return;
      const rowTop = section.top + Math.floor((index - section.first) / columns) * stride;
      const bottom = rowTop + HEADER_HEIGHT + stride - GAP;
      if (rowTop < scroller.scrollTop) scroller.scrollTop = rowTop;
      else if (bottom > scroller.scrollTop + scroller.clientHeight) scroller.scrollTop = bottom - scroller.clientHeight;
    },
  }), [layout, columns, stride]);

  const from = Math.max(0, viewport.top - stride * OVERSCAN_ROWS);
  const to = viewport.top + viewport.height + stride * OVERSCAN_ROWS;
  return (
    <div className="sl-grid-scroll" ref={grid} style={{ height: height || undefined }}>
      {!images.length && <div className="sl-empty">没有符合筛选条件的图片。</div>}
      {layout.filter((section) => section.top < to && section.top + section.height > from).map((section) => {
        const gridTop = section.top + HEADER_HEIGHT;
        const firstRow = Math.max(0, Math.floor((from - gridTop) / stride));
        const endRow = Math.max(0, Math.ceil((to - gridTop) / stride));
        const visible = section.images.slice(firstRow * columns, endRow * columns);
        return (
          <section className="sl-post" key={section.first} style={{ top: section.top, height: section.height }}>
            <header className="sl-post-head" style={{ height: HEADER_HEIGHT }}>
              <span className="sl-post-title">{section.title}</span>
              <span className="sl-post-sub">
                {section.subtitle}
                {section.subtitle ? " · " : ""}
                {section.images.length} 张
              </span>
            </header>
            <div className="sl-grid" style={{ top: HEADER_HEIGHT + firstRow * stride, gap: GAP, gridTemplateColumns: `repeat(${columns}, minmax(0, 1fr))` }}>
              {visible.map((image) => (
                <button
                  aria-label={image.rel_path}
                  aria-pressed={image.id === selectedId}
                  className={`sl-tile ${image.id === selectedId ? "selected" : ""}`}
                  data-image-id={image.id}
                  disabled={pickingComparison && (selectedId === image.id || !image.has_metadata)}
                  key={image.id}
                  onClick={(event) => {
                    if (event.detail > 1 && lastCompareClick.current === image.id) return;
                    lastCompareClick.current = pickingComparison ? image.id : null;
                    onSelect(image.id);
                  }}
                  onDoubleClick={() => {
                    if (lastCompareClick.current !== image.id) viewer.open(images.map((item) => sourceViewerItem(item)), images.indexOf(image));
                  }}
                  title={pickingComparison ? "设为对比图" : "双击查看大图"}
                  type="button"
                >
                  <img alt="" decoding="async" loading="lazy" src={sourceImageUrl(workspaceId, image.id, 320)} />
                  <span className="sl-tile-badges">
                    {comparisonId === image.id && <span className="sl-badge accent">对比图</span>}
                    <span className="sl-badge">{modelLabel(image.model)}</span>
                    {image.vibe.count ? <span className="sl-badge accent">vibe {image.vibe.count}</span> : null}
                    {image.flags
                      .filter((flag) => flag !== "add_original")
                      .map((flag) => (
                        <span className={`sl-badge ${flag === "no_metadata" ? "danger" : "warn"}`} key={flag}>
                          {flagLabels[flag]}
                        </span>
                      ))}
                  </span>
                </button>
              ))}
            </div>
          </section>
        );
      })}
    </div>
  );
});
