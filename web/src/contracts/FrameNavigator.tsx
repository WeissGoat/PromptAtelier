import { List, Search, X } from "lucide-react";
import { useEffect, useId, useLayoutEffect, useMemo, useRef, useState } from "react";
import type { KeyboardEvent, PointerEvent } from "react";

import { thumbUrl } from "../api/client";
import "../styles/frameNavigator.css";
import type { ContractFrame, ContractResults } from "./types";

type Props = {
  frames: ContractFrame[];
  view: "board" | "contract";
  results?: ContractResults | null;
  onJump(frameId: string): void;
};

function tickLimit() {
  return Math.max(5, Math.min(31, Math.floor(window.innerHeight / 30)));
}

export function FrameNavigator({ frames, view, results, onJump }: Props) {
  const panelId = useId();
  const [activeIndex, setActiveIndex] = useState(0);
  const [maxTicks, setMaxTicks] = useState(tickLimit);
  const [open, setOpen] = useState(false);
  const [query, setQuery] = useState("");
  const [previewId, setPreviewId] = useState("");
  const root = useRef<HTMLElement>(null);
  const trigger = useRef<HTMLButtonElement>(null);
  const ticks = useRef<HTMLSpanElement>(null);
  const list = useRef<HTMLDivElement>(null);
  const search = useRef<HTMLInputElement>(null);
  const closeTimer = useRef<number>();
  const pinned = useRef(false);
  const reveal = useRef<"center" | "nearest" | null>(null);
  const focusOnOpen = useRef(false);
  const focusOption = useRef(false);
  const active = frames[Math.min(activeIndex, frames.length - 1)];
  const ordered = useMemo(() => frames.map((frame, index) => ({ frame, order: index + 1 })), [frames]);
  const filtered = useMemo(() => {
    const keyword = query.trim().toLowerCase();
    if (!keyword) return ordered;
    return ordered.filter(({ frame, order }) =>
      `#${order} ${order} ${frame.id} ${frame.title} ${frame.stage ?? ""}`.toLowerCase().includes(keyword),
    );
  }, [ordered, query]);
  const previewIndex = Math.max(0, filtered.findIndex(({ frame }) => frame.id === previewId));
  const previewEntry = filtered[previewIndex];
  const preview = previewEntry?.frame;
  const images = (view === "board" && preview && results?.frames[preview.id]) || [];
  const image = images.find(item => item.current && item.picked) ?? images.find(item => item.current)
    ?? images.find(item => item.picked) ?? images[0];

  useLayoutEffect(() => {
    const rows = frames.map(frame => document.getElementById(`${view === "board" ? "board" : "frame"}-${frame.id}`));
    const panel = root.current?.parentElement;
    let pending = 0;
    function measure() {
      pending = 0;
      setMaxTicks(tickLimit());
      if (!rows.length || !rows[0]) return;
      const line = (parseFloat(getComputedStyle(rows[0]).scrollMarginTop) || 0) + 1;
      // Frame rows are ordered, so even long contracts need only a few layout reads per scroll.
      let low = 0, high = rows.length;
      while (low < high) {
        const middle = Math.floor((low + high) / 2);
        const row = rows[middle];
        if (row && row.getBoundingClientRect().bottom <= line) low = middle + 1;
        else high = middle;
      }
      setActiveIndex(Math.min(low, rows.length - 1));
    }
    function schedule() {
      if (!pending) pending = window.requestAnimationFrame(measure);
    }
    measure();
    window.addEventListener("scroll", schedule, { passive: true });
    window.addEventListener("resize", schedule);
    const observer = typeof ResizeObserver === "undefined" ? null : new ResizeObserver(schedule);
    if (panel) observer?.observe(panel);
    return () => {
      window.removeEventListener("scroll", schedule);
      window.removeEventListener("resize", schedule);
      observer?.disconnect();
      window.cancelAnimationFrame(pending);
    };
  }, [frames, view]);

  function cancelClose() {
    window.clearTimeout(closeTimer.current);
  }
  function close() {
    cancelClose();
    pinned.current = false;
    reveal.current = null;
    focusOption.current = false;
    focusOnOpen.current = false;
    setOpen(false);
    setQuery("");
  }
  useEffect(() => () => window.clearTimeout(closeTimer.current), []);
  useEffect(() => {
    if (!open) return;
    function outside(event: globalThis.PointerEvent) {
      if (event.target instanceof Node && !root.current?.contains(event.target)) close();
    }
    function escape(event: globalThis.KeyboardEvent) {
      if (event.key !== "Escape") return;
      close();
      if (root.current?.contains(document.activeElement)) trigger.current?.focus({ preventScroll: true });
    }
    document.addEventListener("pointerdown", outside);
    document.addEventListener("keydown", escape);
    return () => {
      document.removeEventListener("pointerdown", outside);
      document.removeEventListener("keydown", escape);
    };
  }, [open]);

  useLayoutEffect(() => {
    if (!open) return;
    if (focusOnOpen.current) {
      focusOnOpen.current = false;
      search.current?.focus({ preventScroll: true });
    }
    const viewport = list.current;
    const item = viewport?.children[previewIndex] as HTMLButtonElement | undefined;
    if (viewport && item && reveal.current) {
      const outer = viewport.getBoundingClientRect();
      const inner = item.getBoundingClientRect();
      if (reveal.current === "center") viewport.scrollTop += inner.top - outer.top - (outer.height - inner.height) / 2;
      else if (inner.top < outer.top) viewport.scrollTop += inner.top - outer.top;
      else if (inner.bottom > outer.bottom) viewport.scrollTop += inner.bottom - outer.bottom;
      if (focusOption.current) item.focus({ preventScroll: true });
    }
    reveal.current = null;
    focusOption.current = false;
  });

  function skim(event: PointerEvent<HTMLButtonElement>) {
    cancelClose();
    const box = ticks.current?.getBoundingClientRect();
    if (event.pointerType === "touch" || pinned.current || !box?.height) return;
    const fraction = Math.min(1, Math.max(0, (event.clientY - box.top) / box.height));
    const index = Math.round(fraction * (frames.length - 1));
    reveal.current = "center";
    setPreviewId(frames[index].id);
    setOpen(true);
  }
  function toggle(keyboard: boolean) {
    cancelClose();
    if (open && pinned.current) {
      close();
      return;
    }
    pinned.current = true;
    focusOnOpen.current = keyboard;
    if (!open) {
      reveal.current = "center";
      setPreviewId(active.id);
    } else if (keyboard) {
      search.current?.focus();
    }
    setOpen(true);
  }
  function jump(frame: ContractFrame) {
    close();
    trigger.current?.focus({ preventScroll: true });
    onJump(frame.id);
  }
  function handleKeys(event: KeyboardEvent<HTMLElement>) {
    if (!preview || event.nativeEvent.isComposing) return;
    const fromSearch = event.target === search.current;
    if (fromSearch && event.key === "Enter") {
      event.preventDefault();
      jump(preview);
      return;
    }
    let index = previewIndex;
    if (event.key === "ArrowDown") index = fromSearch ? index : Math.min(filtered.length - 1, index + 1);
    else if (event.key === "ArrowUp") index = Math.max(0, index - 1);
    else if (!fromSearch && event.key === "Home") index = 0;
    else if (!fromSearch && event.key === "End") index = filtered.length - 1;
    else return;
    event.preventDefault();
    const button = list.current?.children[index] as HTMLButtonElement | undefined;
    if (index === previewIndex) button?.focus({ preventScroll: true });
    reveal.current = "nearest";
    focusOption.current = true;
    setPreviewId(filtered[index].frame.id);
  }

  if (!active) return null;
  const activeOrder = Math.min(activeIndex, frames.length - 1) + 1;
  const count = Math.min(maxTicks, frames.length);
  const activeTick = Math.round((count - 1) * activeIndex / Math.max(1, frames.length - 1));
  return (
    <nav className="ct-frame-nav" aria-label="帧导航" ref={root}>
      <div className="ct-frame-nav-dock" onPointerEnter={cancelClose}
        onPointerLeave={() => {
          if (!pinned.current) closeTimer.current = window.setTimeout(close, 160);
        }}
        onBlur={event => {
          if (event.relatedTarget instanceof Node && !root.current?.contains(event.relatedTarget)) close();
        }}>
        <button aria-label="帧目录" aria-controls={panelId} aria-expanded={open} aria-haspopup="dialog"
          className="ct-frame-nav-trigger" ref={trigger} title={`帧目录 · 当前 #${activeOrder} ${active.id}`} type="button"
          onClick={event => toggle(event.detail === 0)} onPointerEnter={skim} onPointerMove={skim}>
          <span className="ct-frame-nav-ticks" ref={ticks} aria-hidden="true">
            {Array.from({ length: count }, (_, i) => <i key={i} className={i === activeTick ? "is-current" : undefined} />)}
          </span>
          <span className="ct-frame-nav-compact" aria-hidden="true"><List size={14} />#{activeOrder}<span>{active.id}</span></span>
        </button>
        {open && <section id={panelId} role="dialog" aria-label="选择帧" className="ct-frame-nav-panel"
          onFocus={() => { pinned.current = true; cancelClose(); }} onKeyDown={handleKeys}>
          <div className="ct-frame-nav-head">
            <Search size={14} aria-hidden="true" />
            <input aria-label="搜索帧" ref={search} type="search" placeholder="搜索序号、帧号、标题或阶段" value={query}
              onChange={event => {
                setQuery(event.target.value);
                setPreviewId("");
                if (list.current) list.current.scrollTop = 0;
              }} />
            <button aria-label="关闭帧目录" className="icon-button" type="button"
              onClick={() => { close(); trigger.current?.focus({ preventScroll: true }); }}><X size={14} /></button>
          </div>
          <div className="ct-frame-nav-list" ref={list}>
            {filtered.map(({ frame, order }) => (
              <button key={frame.id} className={`ct-frame-nav-option${preview?.id === frame.id ? " is-preview" : ""}`}
                aria-current={frame.id === active.id ? "location" : undefined} tabIndex={frame.id === preview?.id ? 0 : -1}
                onFocus={() => setPreviewId(frame.id)} onPointerMove={event => {
                  if (event.pointerType !== "touch") setPreviewId(frame.id);
                }} onClick={() => jump(frame)} type="button">
                <small className="ct-frame-nav-seq">#{order}</small>
                <code>{frame.id}</code><span>{frame.title}</span>
                {frame.stage && <span className="ct-frame-nav-stage" title={frame.stage}>{frame.stage}</span>}
              </button>
            ))}
            {!filtered.length && <p className="muted" role="status">没有匹配的帧</p>}
          </div>
          {preview && previewEntry && <div className="ct-frame-nav-preview">
            {image && <img alt={`${preview.id} 预览`} src={thumbUrl(image.path, 160)} />}
            <strong>#{previewEntry.order} · {preview.id} · {preview.title}{preview.stage && ` · ${preview.stage}`}</strong>
            {view === "contract" && preview.notes && <p>{preview.notes}</p>}
          </div>}
        </section>}
      </div>
    </nav>
  );
}
