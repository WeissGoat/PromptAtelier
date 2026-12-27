/**
 * 结果故事板（设计文档 §9「生图结果」第 2 点）：一份契约的全部出图，每帧一行按帧顺序排，
 * 右侧按「画风 · 时间」分轮列出结果；可按画风筛选、只看当前提示词、只看已采用。
 */
import { ArrowLeft, Link2, Maximize2, Minimize2, Play, Star } from "lucide-react";
import { useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";

import { thumbUrl } from "../api/client";
import { NodePreviewImage } from "../components/NodePreviewImage";
import { TileSizeToggle } from "../components/TileSizeToggle";
import { tileSizes, type TileSize } from "../generation/tileSize";
import { FrameNavigator } from "./FrameNavigator";
import { FrameStage } from "./FrameStage";
import { DeriveButton, displayResults, OriginSummary } from "./ContractHistory";
import { frameHash } from "./storyboardLink";
import { frameMember } from "./analysis";
import type { ContractDetail, ContractFrame, ContractResultImage, ContractResults } from "./types";

export type BoardFilters = { artist: string; currentPromptOnly: boolean; pickedOnly: boolean };

export const DEFAULT_BOARD_FILTERS: BoardFilters = { artist: "", currentPromptOnly: true, pickedOnly: false };

/** 一轮：同一次提交（同一个结果目录）里同一个画风出的图。 */
export type ResultRound = { key: string; artist: string; run: string; startedAt: number; images: ContractResultImage[] };

const SIZE_LABELS: Record<string, string> = { portrait: "竖", landscape: "横", square: "方" };
const SUMMARY_CHARS = 220;

export function filterBoardImages(images: ContractResultImage[], filters: BoardFilters): ContractResultImage[] {
  return images.filter(
    (image) =>
      (!filters.artist || (image.artist ?? "") === filters.artist) &&
      (!filters.currentPromptOnly || image.current) &&
      (!filters.pickedOnly || image.picked),
  );
}

/** 按「结果目录 + 画风」分轮；轮按最新出图时间倒序，轮内保持原顺序。 */
export function groupRounds(images: ContractResultImage[]): ResultRound[] {
  const rounds = new Map<string, ResultRound>();
  for (const image of images) {
    const artist = image.artist ?? "";
    const key = `${image.source_contract_id ? image.source_contract_id + "|" : ""}${image.run}|${artist}`;
    const round = rounds.get(key) ?? { key, artist, run: image.run, startedAt: image.created_at, images: [] };
    round.startedAt = Math.min(round.startedAt, image.created_at);
    round.images.push(image);
    rounds.set(key, round);
  }
  const latest = (round: ResultRound) => Math.max(...round.images.map((image) => image.created_at));
  return [...rounds.values()].sort((a, b) => latest(b) - latest(a));
}

/** 契约结果里出现过的画风及张数，张数多的在前。 */
export function boardArtists(results: ContractResults | null): Array<{ name: string; count: number }> {
  const counts = new Map<string, number>();
  Object.values(results?.frames ?? {}).forEach((images) =>
    images.forEach((image) => counts.set(image.artist ?? "", (counts.get(image.artist ?? "") ?? 0) + 1)),
  );
  return [...counts.entries()].map(([name, count]) => ({ name, count })).sort((a, b) => b.count - a.count || a.name.localeCompare(b.name));
}

export function roundCount(images: ContractResultImage[]): number {
  return groupRounds(images.flatMap(image => [image, ...(image.otherRecords ?? [])])).length;
}

function formatTime(seconds: number): string {
  const date = new Date(seconds * 1000);
  const pad = (value: number) => String(value).padStart(2, "0");
  return `${date.getMonth() + 1}/${date.getDate()} ${pad(date.getHours())}:${pad(date.getMinutes())}`;
}

function summary(text: string): string {
  const flat = text.replace(/\s+/g, " ").trim();
  return flat.length > SUMMARY_CHARS ? `${flat.slice(0, SUMMARY_CHARS)}…` : flat;
}

type Props = {
  detail: ContractDetail;
  resultMessage?: string;
  results: ContractResults | null;
  filters: BoardFilters;
  tileSize: TileSize;
  /** 打开时滚到这一帧（从帧卡片的「查看全部」进来）。 */
  focusFrame: string | null;
  expandHistory?: boolean;
  onFiltersChange(filters: BoardFilters): void;
  onTileSizeChange(size: TileSize): void;
  onFocusHandled(): void;
  focusMode: boolean;
  onToggleFocus(): void;
  onBack(frame?: string): void;
  onGenerate(frameId: string): void;
  onDerive?(): void;
  onOpenImage(frame: ContractFrame, images: ContractResultImage[], index: number): void;
  onTogglePick(image: ContractResultImage): void;
};

export function ContractStoryboard(props: Props) {
  const { detail, tileSize, focusFrame, onFocusHandled } = props;
  const results = useMemo(() => displayResults(props.results), [props.results]);
  const [expanded, setExpanded] = useState(() => new Set(props.expandHistory && focusFrame ? [focusFrame] : []));
  const toolbarRef = useRef<HTMLDivElement>(null);
  const rowsRef = useRef<HTMLDivElement>(null);
  const filterAnchor = useRef<{ row: Element; offset: number } | null>(null);
  useLayoutEffect(() => {
    const toolbar = toolbarRef.current;
    if (!toolbar) return;
    const measure = () => toolbar.parentElement?.style.setProperty(
      "--ct-board-toolbar-height", `${toolbar.getBoundingClientRect().height}px`,
    );
    measure();
    if (typeof ResizeObserver === "undefined") return;
    const observer = new ResizeObserver(measure);
    observer.observe(toolbar);
    return () => observer.disconnect();
  }, []);
  const artists = useMemo(() => boardArtists(results), [results]);
  // 记住的画风这份契约里没有时按「全部画风」处理。
  const filters = artists.some((item) => item.name === props.filters.artist) ? props.filters : { ...props.filters, artist: "" };

  function update(patch: Partial<BoardFilters>) {
    setExpanded(new Set());
    const toolbar = toolbarRef.current;
    const rows = rowsRef.current;
    if (toolbar && rows) {
      const bounds = toolbar.getBoundingClientRect();
      const stickyTop = parseFloat(getComputedStyle(toolbar).top);
      if (bounds.top <= stickyTop + 1) {
        for (const row of rows.children) {
          const rowBounds = row.getBoundingClientRect();
          if (rowBounds.top >= window.innerHeight) break;
          if (rowBounds.bottom <= bounds.bottom) continue;
          filterAnchor.current = { row, offset: rowBounds.top - bounds.bottom };
          break;
        }
      }
    }
    props.onFiltersChange({ ...filters, ...patch });
  }

  useLayoutEffect(() => {
    const anchor = filterAnchor.current;
    filterAnchor.current = null;
    const toolbar = toolbarRef.current;
    if (!anchor || !toolbar || !anchor.row.isConnected) return;

    const bounds = anchor.row.getBoundingClientRect();
    // 筛选后原来的位置可能已经超出这一帧，此时把帧标题带回工具栏下方。
    if (-anchor.offset >= bounds.height) {
      anchor.row.scrollIntoView({ block: "start", behavior: "instant" });
      return;
    }
    const stickyBottom = parseFloat(getComputedStyle(toolbar).top) + toolbar.getBoundingClientRect().height;
    const delta = bounds.top - stickyBottom - anchor.offset;
    if (Math.abs(delta) >= 1) window.scrollBy({ top: delta, behavior: "instant" });
  }, [props.filters]);

  const all = Object.values(results?.frames ?? {}).flat();
  const framesWithImages = detail.frames.filter((frame) => (results?.frames[frame.id] ?? []).length).length;
  const pickedTotal = all.filter((image) => image.picked).length;

  const [marked, setMarked] = useState<string | null>(null);
  const [missing, setMissing] = useState<string | null>(null);
  useEffect(() => {
    if (!focusFrame || !results) return;
    const row = document.getElementById(`board-${focusFrame}`);
    setMissing(row ? null : focusFrame);
    setMarked(row ? focusFrame : null);
    row?.scrollIntoView?.({ block: "start" });
    onFocusHandled();
  }, [focusFrame, onFocusHandled, results]);

  function jumpToFrame(frame: string) {
    if (focusFrame) onFocusHandled();
    const hash = frameHash(detail.id, "board", frame);
    if (window.location.hash !== hash) window.history.pushState(null, "", hash);
    setMarked(frame);
    setMissing(null);
    document.getElementById(`board-${frame}`)?.scrollIntoView?.({ block: "start" });
  }

  const tile = tileSizes[tileSize];
  const tileHeight = Math.round(tile.column * 1.25);

  return (
    <section aria-label="结果故事板" className="panel ct-board">
      <FrameNavigator key={detail.id} frames={detail.frames} view="board" results={results} onJump={jumpToFrame} />
      <header className="ct-board-head">
        <div className="ct-head-title">
          <h2>结果故事板 · {detail.request.title || detail.id}</h2>
          <small className="muted">
            {detail.frames.length} 帧 · {results ? `${framesWithImages} 帧有图 · 共 ${all.length} 张${pickedTotal ? ` · 已采用 ${pickedTotal}` : ""}` : props.resultMessage}

          </small>
          <OriginSummary detail={detail} results={results} />
        </div>
        {props.onDerive && <DeriveButton detail={detail} onOpen={props.onDerive} />}
      </header>

      <div className="ct-toolbar ct-board-toolbar" ref={toolbarRef}>
        <button className="btn-sm" onClick={(event) => {
          const toolbarBottom = event.currentTarget.parentElement!.getBoundingClientRect().bottom;
          const visible = detail.frames.find((frame) => {
            const bounds = document.getElementById(`board-${frame.id}`)?.getBoundingClientRect();
            return bounds && bounds.bottom > toolbarBottom && bounds.top < window.innerHeight;
          });
          props.onBack(visible?.id);
        }} type="button"><ArrowLeft size={13} /> 返回契约</button>
        <select aria-label="跳转到帧" value="" onChange={(event) => jumpToFrame(event.target.value)}>
          <option value="" disabled>跳转到帧</option>
          {detail.frames.map((frame, index) => <option key={frame.id} value={frame.id}>#{index + 1} · {frame.id} · {frame.title}{frame.stage && ` · ${frame.stage}`}</option>)}
        </select>
        <label className="ct-check">
          画风
          <select aria-label="按画风筛选" onChange={(event) => update({ artist: event.target.value })} value={filters.artist}>
            <option value="">全部画风</option>
            {artists.map((item) => (
              <option key={item.name} value={item.name}>{item.name || "（未记录画风）"} · {item.count}</option>
            ))}
          </select>
        </label>
        <label className="ct-check">
          <input checked={filters.currentPromptOnly} onChange={(event) => update({ currentPromptOnly: event.target.checked })} type="checkbox" /> 只看当前提示词
        </label>
        <label className="ct-check">
          <input checked={filters.pickedOnly} onChange={(event) => update({ pickedOnly: event.target.checked })} type="checkbox" /> 只看已采用
        </label>
        <span className="ct-board-spacer" />
        <button className="btn-sm" aria-pressed={props.focusMode} onClick={props.onToggleFocus} type="button">
          {props.focusMode ? <Minimize2 size={14} /> : <Maximize2 size={14} />}
          {props.focusMode ? "展开两侧面板" : "专注看图"}
        </button>
        <TileSizeToggle onChange={props.onTileSizeChange} value={tileSize} />
      </div>

      {missing && <p role="status">契约中找不到帧 {missing}，可以从上方选择其他帧。</p>}
      <div className="ct-board-rows" ref={rowsRef}>
        {detail.frames.map((frame, index) => {
          const images = results?.frames[frame.id] ?? [];
          const source = results?.linked;
          const attempts = source?.attempts.filter(row => row.frame_id === frame.id && (!filters.artist || row.artist === filters.artist)) ?? [];
          const linkedCount = images.filter(image => image.source_contract_id).length;
          const matching = filterBoardImages(images, { ...filters, currentPromptOnly: false });
          const hidden = filters.currentPromptOnly ? matching.filter(image => !image.current).length : 0;
          const showOld = expanded.has(frame.id);
          const shown = filters.currentPromptOnly && !showOld ? matching.filter(image => image.current) : matching;
          const local = shown.filter(image => !image.source_contract_id);
          const historical = shown.filter(image => image.source_contract_id);
          const renderRounds = (items: ContractResultImage[]) => groupRounds(items).map((round) => (
            <div className="ct-round" key={round.key}>
              <div className="ct-round-head">
                {round.images[0].source_contract_id && <span title={round.run}>{round.images[0].source_contract_id} · </span>}
                <strong>{round.artist || "（未记录画风）"}</strong>
                <span className="muted"> · {formatTime(round.startedAt)} · {round.images.length} 张</span>
              </div>
              <div className="ct-round-tiles">
                {round.images.map((image) => (
                  <figure className={`ct-result${image.current ? "" : " is-old"}${image.picked ? " is-picked" : ""}`} key={image.path}>
                    <button
                      aria-label={`查看 ${frame.id} ${round.artist} seed ${image.seed ?? "?"}`}
                      className="ct-result-image ct-board-image"
                      onClick={() => props.onOpenImage(frame, shown, shown.indexOf(image))}
                      style={{ height: tileHeight, width: tile.column, maxWidth: "100%" }}
                      title={`${round.artist}${image.seed !== undefined && image.seed !== null ? ` · seed ${image.seed}` : ""}${image.current ? "" : " · 提示词已改"}`}
                      type="button"
                    >
                      <img alt="" loading="lazy" src={thumbUrl(image.path, tile.thumb)} />
                    </button>
                    <figcaption className="ct-board-caption">
                      {image.source_picked && <span className="ct-source-tag">来源已采用</span>}
                      {image.reused && <span>复用</span>}
                      {!!image.otherRecords?.length && <span>{image.otherRecords.length + 1} 次记录</span>}
                      <span className="mono">{image.seed ?? "—"}</span>
                      {image.current ? null : <span className="ct-old-tag">{image.prompt_hash ? "提示词已改" : "版本未知"}</span>}
                    </figcaption>
                    <button
                      aria-label={image.picked ? "取消采用" : image.source_contract_id ? "在本契约采用" : "采用"}
                      aria-pressed={image.picked}
                      className="ct-pick icon-button btn-sm"
                      onClick={() => props.onTogglePick(image)}
                      title={image.picked ? "取消采用" : "采用（每帧可采用多张）"}
                      type="button"
                    >
                      <Star size={12} />
                    </button>
                  </figure>
                ))}
              </div>
            </div>
          ));
          const member = frameMember(frame, detail.sources);
          const reference = frame.inspired_by.map((ref) => detail.sources.references[ref]).find(Boolean) ?? null;
          const preview = member ?? reference;
          const positive = frame.submit.positive ?? frame.prompts.positive ?? "";
          const picked = images.filter((image) => image.picked).length;
          const current = images.filter((image) => image.current).length;
          return (
            <article className={`ct-board-row${marked === frame.id ? " is-target" : ""}`} id={`board-${frame.id}`} key={frame.id}>
              <div className="ct-board-info">
                <div className="ct-board-info-head">
                  {preview ? (
                    <NodePreviewImage className="ct-frame-preview" name={preview.title} nodeRef={preview.path} size={160} />
                  ) : (
                    <span className="node-preview node-preview-empty ct-frame-preview" />
                  )}
                  <div>
                    <div className="ct-board-frame-title">
                      <span className="ct-frame-seq mono" title={`第 ${index + 1} / ${detail.frames.length} 帧`}>#{index + 1}</span>
                      <a className="ct-frame-link mono" href={frameHash(detail.id, "board", frame.id)} onClick={(event) => {
                        if (event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
                        event.preventDefault();
                        jumpToFrame(frame.id);
                      }} title="定位此帧，可右键复制链接">{frame.id} <Link2 size={12} /></a> <strong>{frame.title}</strong>
                      <FrameStage stage={frame.stage} />
                    </div>
                    <div className="ct-row">
                      {frame.size ? <span className="chip">{SIZE_LABELS[frame.size] ?? frame.size}</span> : null}
                      {frame.characters.map((id) => <span className={`chip ct-char origin-${id}`} key={id}>{id}</span>)}
                    </div>
                    <small className="muted">
                      {linkedCount ? `本契约 ${images.length - linkedCount} 张 · 关联 ${linkedCount} 张 · ` : null}
                      {images.length ? `${linkedCount ? "" : images.length + " 张 · "}${roundCount(images)} 轮 · 当前 ${current}${picked ? ` · 已采用 ${picked}` : ""}` : props.resultMessage ?? "还没有出图"}
                    </small>
                  </div>
                </div>
                <p className="ct-board-prompt" title={positive}>{summary(positive) || "（没有正向提示词）"}</p>
                <div className="ct-row">
                  <button className="btn-sm" onClick={() => props.onBack(frame.id)} type="button">查看此帧契约</button>
                  <button className={images.length > linkedCount ? "btn-sm" : "btn-sm primary"} onClick={() => props.onGenerate(frame.id)} type="button">
                    <Play size={13} /> 生成此帧
                  </button>
                </div>
              </div>

              <div className="ct-board-results">
                {!images.length ? (
                  <p className="muted">{props.resultMessage ?? "还没有出图。"}</p>
                ) : !shown.length && !hidden ? (
                  <p className="muted">没有符合筛选的图（共 {images.length} 张）。</p>
                ) : null}
                {renderRounds(local)}
                {source && historical.length > 0 && (
                  <details className="ct-linked" open>
                    <summary>来自 {source.source.title || source.source.contract_id} · {frame.id} · 关联 {historical.length} 张</summary>
                    {source.source_available !== false && <a href={frameHash(source.source.contract_id, "board", frame.id)}>查看来源帧</a>}
                    {renderRounds(historical)}
                  </details>
                )}
                {hidden > 0 && <button type="button" className="btn-sm ct-show-old" aria-expanded={showOld}
                  onClick={() => setExpanded(current => {
                    const next = new Set(current);
                    if (showOld) next.delete(frame.id);
                    else next.add(frame.id);
                    return next;
                  })}>{showOld ? "收起" : "展开"} {hidden} 张旧版图</button>}
                {attempts.length > 0 && <details className="ct-attempts">
                  <summary>来源生成记录 · {attempts.length} 项失败或取消</summary>
                  {attempts.map((event, i) => <div key={i} title={event.run}>
                    {event.at ? formatTime(event.at) : "时间未知"} · {event.source_contract_id} · {event.artist || "未记录画风"} · {event.status === "failed" ? "失败" : "已取消"} {event.error}
                  </div>)}
                </details>}
              </div>
            </article>
          );
        })}
      </div>
    </section>
  );
}
