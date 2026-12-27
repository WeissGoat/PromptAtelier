import { AlertTriangle, ChevronDown, ChevronLeft, ChevronRight, CircleStop, FolderOpen, Loader2, Play, RefreshCw, X } from "lucide-react";
import { useEffect, useMemo, useRef, useState } from "react";

import { apiGet, apiPost, errorMessage, thumbUrl } from "../api/client";
import { describeJobProgress } from "../comfyui/jobProgress";
import { formatDuration, formatImageTiming } from "../generation/timing";
import {
  BACKGROUND_RUNS_CHANGED,
  itemProgressJob,
  resumeBackgroundBatch,
  type BackgroundBatchItem,
  type BackgroundBatchJob,
} from "../generation/backgroundRun";
import { loadTileSize, tileGridStyle, tileSizes, type TileSize } from "../generation/tileSize";
import type { ImageDetailItem } from "./ImageDetailDialog";
import { TaskFilters, defaultFilters, taskQuery, type TaskPage } from "./TaskFilters";
import { TileSizeToggle } from "./TileSizeToggle";

const activeStatuses = new Set(["queued", "running", "cancelling"]);
const statusLabels: Record<string, string> = {
  queued: "排队中",
  running: "运行中",
  cancelling: "正在停止",
  succeeded: "已完成",
  incomplete: "未完成",
  failed: "失败",
  cancelled: "已停止",
  interrupted: "已中断",
};
const kindLabels: Record<string, string> = {
  primary: "Primary",
  random: "Random",
  sequential: "Sequential",
  compare: "Compare",
};
const labelKeys = ["artist", "character", "clothing", "action", "behavior"] as const;
// 排队项只画这么多个占位格，剩下的折成一行文字，几千项的任务也不会撑爆页面。
const QUEUED_PLACEHOLDERS = 4;
const PAGE_SIZE = 8;

export type OpenImages = (selection: { items: ImageDetailItem[]; index: number }) => void;

type Props = {
  contractId?: string;
  onOpenImage: OpenImages;
  pollIntervalMs?: number;
};

function formatClock(seconds: number | undefined): string {
  if (!seconds) return "";
  const date = new Date(seconds * 1000);
  const today = new Date();
  const time = date.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
  return date.toDateString() === today.toDateString() ? time : `${date.toLocaleDateString("zh-CN")} ${time}`;
}

/** Compare 任务里各项之间真正不同的维度；图下只显示这些，相同的维度放到任务标题里不重复。 */
function varyingLabelKeys(items: BackgroundBatchItem[]): string[] {
  return labelKeys.filter((key) => new Set(items.map((item) => item.labels?.[key] ?? "")).size > 1);
}

function itemCaption(item: BackgroundBatchItem, varying: string[]): string {
  if (item.labels && varying.length) return varying.map((key) => item.labels?.[key]).filter(Boolean).join(" · ");
  return item.label ?? `#${item.index + 1}`;
}

function imageSeed(item: BackgroundBatchItem, meta: Record<string, unknown> | undefined): string | null {
  const seed = meta?.seed ?? item.seed;
  return typeof seed === "number" || typeof seed === "string" ? String(seed) : null;
}

function unfinishedCount(job: BackgroundBatchJob): number {
  return (job.result?.items ?? []).filter((item) => item.status !== "succeeded").length;
}

type TileProps = {
  job: BackgroundBatchJob;
  item: BackgroundBatchItem;
  caption: string;
  thumbSize: number;
  imageIndexes: Map<string, number>;
  onOpen(index: number): void;
};

function ItemTiles({ job, item, caption, thumbSize, imageIndexes, onOpen }: TileProps) {
  if (item.status === "succeeded" && item.images.length) {
    return (
      <>
        {item.images.map((image, index) => {
          const seed = imageSeed(item, image.meta);
          const timing = formatImageTiming(image.meta);
          const name = item.images.length > 1 ? `${caption} (${index + 1})` : caption;
          return (
            <figure className="task-tile" key={`${image.path}-${index}`}>
              <button
                aria-label={`打开 ${name} 大图`}
                className="task-tile-image"
                onClick={() => onOpen(imageIndexes.get(`${item.index}:${index}`) ?? 0)}
                type="button"
              >
                <img alt={name} decoding="async" loading="lazy" src={thumbUrl(image.path, thumbSize)} />
              </button>
              <figcaption title={item.label ?? caption}>
                <span className="task-tile-label">{name}</span>
                <span className="task-tile-meta">
                  {item.cache_hit ? <span>复用</span> : null}
                  {seed ? <span>Seed {seed}</span> : null}
                  {timing ? <span>{timing}</span> : null}
                </span>
              </figcaption>
            </figure>
          );
        })}
      </>
    );
  }
  const progress = item.status === "running"
    ? describeJobProgress(itemProgressJob(job, item), Date.now() / 1000) ?? "出图中"
    : null;
  const text = {
    running: progress,
    queued: "排队中",
    failed: item.error || "失败",
    cancelled: "未执行",
    succeeded: "没有返回图片",
  }[item.status];
  return (
    <figure className={`task-tile task-tile-placeholder ${item.status}`} title={item.error ?? item.label ?? ""}>
      <div className="task-tile-image">
        {item.status === "running" ? <Loader2 className="spin" size={22} /> : null}
        {item.status === "failed" ? <AlertTriangle size={20} /> : null}
        <small>{text}</small>
      </div>
      <figcaption>
        <span className="task-tile-label">{caption}</span>
        {item.seed !== undefined ? <span className="task-tile-meta"><span>Seed {item.seed}</span></span> : null}
      </figcaption>
    </figure>
  );
}

function TaskCard({ job, open, pending, byUpdate, tileSize, onToggle, onCancel, onResume, onOpenImage }: {
  job: BackgroundBatchJob;
  open: boolean;
  pending: boolean;
  byUpdate: boolean;
  tileSize: TileSize;
  onToggle(): void;
  onCancel(id: string): void;
  onResume(id: string): void;
  onOpenImage: OpenImages;
}) {
  const [folderError, setFolderError] = useState("");
  const result = job.result;
  const items = useMemo(() => result?.items ?? [], [result]);
  const counts = result?.counts;
  const total = result?.total ?? items.length;
  const active = activeStatuses.has(job.status);
  const varying = useMemo(() => varyingLabelKeys(items), [items]);
  const shared = useMemo(() => {
    const first = items[0]?.labels;
    if (!first || !varying.length) return "";
    return labelKeys.filter((key) => !varying.includes(key) && first[key]).map((key) => first[key]).join(" · ");
  }, [items, varying]);
  const images = useMemo(() => items.flatMap((item) => item.status === "succeeded"
    ? item.images.map((image, index) => ({ item, image, index }))
    : []), [items]);
  const detailItems = useMemo<ImageDetailItem[]>(() => images.map(({ item, image, index }) => {
    const caption = itemCaption(item, varying);
    return {
      path: image.path,
      label: item.images.length > 1 ? `${caption} (${index + 1})` : caption,
      name: item.label ?? caption,
      badge: item.group !== undefined ? `Group ${item.group}` : undefined,
    };
  }), [images, varying]);
  const imageIndexes = useMemo(() => new Map(images.map(({ item, index: imageIndex }, index) => [`${item.index}:${imageIndex}`, index])), [images]);
  const leftover = unfinishedCount(job);
  const displayStatus = job.status === "succeeded" && leftover > 0 ? "incomplete" : job.status;
  const completed = active
    ? (counts?.succeeded ?? 0) + (counts?.failed ?? 0)
    : (counts?.succeeded ?? 0);
  const percent = total ? Math.round((completed / total) * 100) : 0;
  const reusedCount = useMemo(() => items.filter((item) => item.cache_hit).length, [items]);
  const canResume = !active && (job.can_resume ?? (leftover > 0));
  const failedItems = items.filter((item) => item.status === "failed");
  const failure = failedItems[0];
  const failureLabel = failedItems.slice(0, 3).map((item) => item.labels?.frame || item.label || `#${item.index + 1}`).join("、");
  const running = items.find((item) => item.status === "running");
  const created = formatClock(job.created_at);
  const updated = formatClock(job.updated_at);
  // 旧任务可能隔了几天才继续，只累计每项实际执行的时间。
  const duration = active ? 0 : items.reduce((sum, item) => sum + (
    item.started_at && item.finished_at ? Math.max(0, item.finished_at - item.started_at) : 0
  ), 0);
  const thumb = tileSizes[tileSize].thumb;
  const openAt = (index: number) => onOpenImage({ items: detailItems, index });

  async function openFolder() {
    const path = images[0]?.image.path;
    if (!path) return;
    setFolderError("");
    try {
      await apiPost("/results/open-image-folder", { path });
    } catch (requestError) {
      setFolderError(errorMessage(requestError));
    }
  }

  // Compare 按 Group（同一 seed）分行，其他任务按顺序平铺。
  const sections = useMemo(() => {
    const visible: BackgroundBatchItem[] = [];
    let queuedShown = 0;
    let hiddenQueued = 0;
    for (const item of items) {
      if (item.status === "queued") {
        if (queuedShown >= QUEUED_PLACEHOLDERS) {
          hiddenQueued += 1;
          continue;
        }
        queuedShown += 1;
      }
      visible.push(item);
    }
    const grouped = result?.kind === "compare" && items.some((item) => item.group !== undefined);
    if (!grouped) return { groups: [{ key: "all", title: "", items: visible }], hiddenQueued };
    const groups = new Map<number, BackgroundBatchItem[]>();
    for (const item of visible) {
      const key = item.group ?? 0;
      groups.set(key, [...(groups.get(key) ?? []), item]);
    }
    return {
      groups: [...groups.entries()].map(([group, groupItems]) => ({
        key: String(group),
        title: `Group ${group}${groupItems[0]?.seed !== undefined ? ` · Seed ${groupItems[0].seed}` : ""}`,
        items: groupItems,
      })),
      hiddenQueued,
    };
  }, [items, result?.kind]);

  return (
    <article className={`task-card status-${displayStatus}`}>
      <header className="task-card-header">
        <button aria-expanded={open} className="task-card-toggle" onClick={onToggle} type="button">
          {open ? <ChevronDown size={16} /> : <ChevronRight size={16} />}
          {result?.kind && kindLabels[result.kind] ? <span className="task-kind">{kindLabels[result.kind]}</span> : null}
          <strong title={result?.label}>{result?.label ?? job.id}</strong>
        </button>
        <span className={`status-pill task-status-${displayStatus}`}>{statusLabels[displayStatus] ?? displayStatus}</span>
        <small className="task-card-time" title={[`提交 ${created}`, updated && `更新 ${updated}`].filter(Boolean).join(" · ")}>
          {byUpdate && updated ? `更新 ${updated}` : created && `提交 ${created}`}
          {duration > 0 ? ` · 用时 ${formatDuration(duration)}` : ""}
        </small>
        <div className="task-card-actions">
          {active ? (
            <button disabled={pending || job.status === "cancelling"} onClick={() => onCancel(job.id)} title="跑完当前这张后停止，剩下的不再执行" type="button">
              <CircleStop size={15} /> 停止
            </button>
          ) : null}
          {canResume ? (
            <button className="task-resume" disabled={pending} onClick={() => onResume(job.id)} title="跳过已成功的项，图片写回原目录" type="button">
              <Play size={14} /> {leftover ? `继续剩余 ${leftover} 项` : "继续任务"}
            </button>
          ) : null}
          {images.length ? (
            <button aria-label="打开输出文件夹" onClick={() => void openFolder()} title={result?.output_dir ?? "打开输出文件夹"} type="button">
              <FolderOpen size={15} />
            </button>
          ) : null}
        </div>
      </header>
      {counts ? (
        <div className="task-progress" title={`${completed} / ${total}`}>
          <div className="task-progress-bar"><span style={{ width: `${percent}%` }} /></div>
          <small>
            成功 {counts.succeeded} / {total}
            {reusedCount ? `（含复用 ${reusedCount}）` : ""}
            {counts.failed ? ` · 失败 ${counts.failed}` : ""}
            {counts.cancelled ? ` · 未执行 ${counts.cancelled}` : ""}
            {running ? ` · 正在跑第 ${running.index + 1} 项` : ""}
          </small>
        </div>
      ) : null}
      {!open && failure ? (
        <div className="task-failure" title={failure.error || ""}>
          <AlertTriangle size={13} />
          <span>{failureLabel}{failedItems.length > 3 ? " 等" : ""} · {failure.error || "失败"}</span>
        </div>
      ) : null}
      {job.status === "interrupted" && canResume ? (
        <div className="task-notice">Web 后端重启时这个任务还没跑完；已出的图都在，点「继续剩余」接着跑。</div>
      ) : null}
      {!active && !canResume && (leftover > 0 || (!result && job.status !== "succeeded")) ? (
        <div className="task-notice">缺少原始请求，无法继续此任务。</div>
      ) : null}
      {job.status === "failed" && job.error && !failure ? <div className="field-error">{job.error}</div> : null}
      {folderError ? <div className="field-error">{folderError}</div> : null}
      {open ? (
        <div className="task-card-body">
          <small className="task-shared">任务 ID {job.id}{result?.output_dir ? ` · ${result.output_dir}` : ""}</small>
          {shared ? <small className="task-shared">共同：{shared}</small> : null}
          {sections.groups.map((section) => (
            <section className="task-group" key={section.key}>
              {section.title ? <div className="task-group-title">{section.title}</div> : null}
              <div className="task-tiles" style={tileGridStyle(tileSize)}>
                {section.items.map((item) => (
                  <ItemTiles
                    caption={itemCaption(item, varying)}
                    imageIndexes={imageIndexes}
                    item={item}
                    job={job}
                    key={item.index}
                    onOpen={openAt}
                    thumbSize={thumb}
                  />
                ))}
              </div>
            </section>
          ))}
          {sections.hiddenQueued ? <small className="field-hint">还有 {sections.hiddenQueued} 项排队中</small> : null}
        </div>
      ) : images.length ? (
        <div className="task-strip">
          {images.slice(0, 8).map(({ item, image }, index) => (
            <button aria-label={`打开 ${itemCaption(item, varying)} 大图`} key={`${image.path}-${index}`} onClick={() => openAt(index)} type="button">
              <img alt="" decoding="async" loading="lazy" src={thumbUrl(image.path, 160)} />
            </button>
          ))}
          {images.length > 8 ? <span>+{images.length - 8}</span> : null}
        </div>
      ) : null}
    </article>
  );
}

/**
 * 出图任务：所有出图都交给 Web 后端排队跑，这里只看任务。
 * 任务记录存在后端（输出根目录/.web/jobs），刷新网页、关掉网页、重启后端都还在。
 */
export function GenerationTasksPanel({ contractId, onOpenImage, pollIntervalMs = 1500 }: Props) {
  const [data, setData] = useState<(TaskPage & { url: string })>();
  const [error, setError] = useState("");
  const [actionError, setActionError] = useState("");
  const [pending, setPending] = useState<string>();
  const [resumed, setResumed] = useState<string>();
  const [filters, setFilters] = useState(defaultFilters);
  const [page, setPage] = useState(0);
  const [version, setVersion] = useState(0);
  const [tileSize, setTileSize] = useState<TileSize>(loadTileSize);
  const [toggled, setToggled] = useState<Record<string, boolean>>({});
  const panel = useRef<HTMLElement>(null);
  const inFlight = useRef<{ url: string; version: number; request: Promise<TaskPage> }>();
  const legacy = !!data && !data.counts;
  const filtered = filters.scope !== "all" || !!(filters.text.trim() || filters.start || filters.end) || filters.sort !== defaultFilters.sort;
  const url = legacy ? taskQuery(defaultFilters, 0, (page + 1) * PAGE_SIZE + 1) : taskQuery(filters, page, PAGE_SIZE, contractId);
  const searching = !legacy && data?.url !== url;
  const invalidDates = !!filters.end && filters.start > filters.end;
  const refresh = () => setVersion((current) => current + 1);

  useEffect(() => {
    window.addEventListener(BACKGROUND_RUNS_CHANGED, refresh);
    return () => window.removeEventListener(BACKGROUND_RUNS_CHANGED, refresh);
  }, []);

  useEffect(() => {
    if (invalidDates) return;
    let ignore = false;
    let timer: number;
    async function load() {
      // 重复挂载的同一轮查询共享请求。主动刷新或切换契约仍立即读取。
      const current = inFlight.current;
      const request = current && current.url === url && current.version === version
        ? current.request : apiGet<TaskPage>(url);
      inFlight.current = { url, version, request };
      try {
        const response = await request;
        if (ignore) return;
        if (contractId && response.contract_id !== contractId) {
          setData(undefined);
          setError("当前后端尚不支持按契约筛选，请重启 Web 后端后刷新任务。");
          return;
        }
        setError("");
        setData({ ...response, url });
        if (response.counts && !response.jobs.length && page > 0) {
          setPage(Math.max(0, Math.ceil(response.counts[filters.scope] / PAGE_SIZE) - 1));
          return;
        }
        if (response.has_active ?? response.jobs.some((job) => activeStatuses.has(job.status))) {
          timer = window.setTimeout(load, pollIntervalMs);
        }
      } catch (requestError) {
        if (!ignore) setError(errorMessage(requestError));
      } finally {
        if (inFlight.current?.request === request) inFlight.current = undefined;
      }
    }
    if (filters.text) timer = window.setTimeout(load, 220);
    else void load();
    return () => {
      ignore = true;
      window.clearTimeout(timer);
    };
  }, [url, page, filters.scope, filters.text, invalidDates, version, pollIntervalMs, contractId]);

  function changeFilters(next: typeof filters) {
    setPage(0);
    setFilters(next);
    setResumed(undefined);
    setActionError("");
  }

  function goToPage(next: number) {
    setPage(next);
    panel.current?.scrollIntoView?.({ block: "start" });
  }

  async function act(id: string, action: "resume" | "cancel") {
    setPending(id);
    setActionError("");
    setResumed(undefined);
    try {
      if (action === "resume") {
        await resumeBackgroundBatch(id);
        if (filters.scope === "all" && filters.sort === "updated" && !legacy) setPage(0);
        setResumed(id);
        panel.current?.scrollIntoView?.({ block: "start" });
      } else {
        await apiPost(`/jobs/${encodeURIComponent(id)}/cancel`, {});
        refresh();
      }
    } catch (requestError) {
      setActionError(errorMessage(requestError));
      refresh();
    } finally {
      setPending(undefined);
    }
  }

  const jobs = searching ? [] : data?.jobs ?? [];
  const shown = legacy ? jobs.slice(0, (page + 1) * PAGE_SIZE) : jobs;
  const pages = searching ? 0 : Math.ceil((data?.counts?.[filters.scope] ?? 0) / PAGE_SIZE);
  const pagination = pages > 1 && (
    <div className="task-pagination">
      <button className="btn-sm" disabled={!page} aria-label="上一页" type="button" onClick={() => goToPage(page - 1)}><ChevronLeft size={14} /></button>
      <span>{page + 1} / {pages}</span>
      <button className="btn-sm" disabled={page + 1 >= pages} aria-label="下一页" type="button" onClick={() => goToPage(page + 1)}><ChevronRight size={14} /></button>
    </div>
  );
  return (
    <section className="generation-tasks" aria-label={contractId ? "当前契约的出图任务" : "出图任务"} ref={panel}>
      <div className="section-title-row">
        <div>
          <h3 title={contractId}>{contractId ? "当前契约的出图任务" : "出图任务"}</h3>
          <small>继续时跳过已成功的项，图片写回原目录。</small>
        </div>
        <div className="button-row task-toolbar">
          <TileSizeToggle onChange={setTileSize} value={tileSize} />
          <button aria-label="刷新任务" onClick={refresh} title="刷新" type="button"><RefreshCw size={15} /></button>
        </div>
      </div>
      {legacy ? <small className="task-notice">当前后端仅支持最近 100 条，重启新版 Web 后端后可搜索旧任务。</small> : (
        <TaskFilters value={filters} counts={data?.counts} onChange={changeFilters} />
      )}
      {invalidDates && <div className="field-error">开始日期不能晚于结束日期。</div>}
      {error && <div className="alert error-alert">{error}</div>}
      {actionError && <div role="alert" className="alert error-alert">{actionError}</div>}
      {resumed && !legacy && (
        <div className="task-feedback" role="status">
          已提交继续 · {resumed}
          <button className="btn-sm" type="button" onClick={() => changeFilters({ ...defaultFilters, text: resumed })}>查看进度</button>
          <button className="btn-sm btn-ghost" aria-label="关闭提示" type="button" onClick={() => setResumed(undefined)}><X size={14} /></button>
        </div>
      )}
      {!legacy && (filtered || pages > 1) && (
        <div className="task-results">
          {data?.oldest_at && <span>最早记录 {new Date(data.oldest_at * 1000).toLocaleDateString("zh-CN")}</span>}
          {filtered && <button className="btn-sm btn-ghost" type="button" onClick={() => changeFilters(defaultFilters)}>重置筛选</button>}
          {pagination}
        </div>
      )}
      {searching && !error && !invalidDates && <small role="status">正在查找任务…</small>}
      {data && !searching && !shown.length && !error && !invalidDates && (
        <div className="task-empty">{filtered
          ? "没有符合条件的任务。可以放宽筛选，已清理的任务无法直接继续。"
          : contractId ? "当前契约还没有出图任务。" : "还没有出图任务。点上面的 Generate 或 Compare Generate 开始。"}</div>
      )}
      {!invalidDates && shown.map((job, index) => {
        const open = toggled[job.id] ?? (activeStatuses.has(job.status) || (index === 0 && ((!filtered && !page) || shown.length === 1)));
        return (
          <TaskCard
            job={job}
            key={job.id}
            byUpdate={!legacy && filters.sort === "updated"}
            pending={!!pending}
            onCancel={(id) => void act(id, "cancel")}
            onOpenImage={onOpenImage}
            onResume={(id) => void act(id, "resume")}
            onToggle={() => setToggled((current) => ({ ...current, [job.id]: !open }))}
            open={open}
            tileSize={tileSize}
          />
        );
      })}
      {shown.length > 1 && pagination}
      {legacy && jobs.length > shown.length && (
        <button className="inline-button task-more" onClick={() => setPage(page + 1)} type="button">显示更早的任务</button>
      )}
    </section>
  );
}
