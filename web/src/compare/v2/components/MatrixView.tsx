import { useVirtualizer } from "@tanstack/react-virtual";
import {
  ArrowUp,
  Check,
  Columns,
  Eye,
  Loader2,
  Maximize2,
  Play,
  Star,
  Trash2,
  X as XIcon,
} from "lucide-react";
import { useCallback, useLayoutEffect, useMemo, useRef, useState } from "react";

import { thumbUrl } from "../../../api/client";
import type { ImageDetailItem, ImageDetailSeries } from "../../../components/ImageDetailDialog";
import {
  formatActualDiffBadges,
  formatActualDiffLabel,
  formatSimilarityPercent,
  formatVariantBadges,
  getCaseDuplicateMap,
  pickPrimarySimilarity,
  similarityTone,
} from "../diffEngine";
import { positionPeers } from "../pairPositions";
import { ActualDiffBadge } from "./ActualDiffBadge";
import { readMatrixPosition, restoreMatrixPosition, saveMatrixPosition } from "../matrixPosition";
import type {
  CellRating,
  CellResult,
  CompareExperiment,
  ComparePairItem,
  OpenCompareDetailPayload,
  SourceCase,
  VariantSpec,
} from "../types";

type MatrixViewProps = {
  experiment: CompareExperiment;
  isRunning: boolean;
  onRunColumn?: (variantId: string) => void;
  onRunCells: (cellKeys: Array<{ caseId: string; variantId: string }>, skipCompleted?: boolean) => void;
  onRateCell: (caseId: string, variantId: string, rating: CellRating | null) => void;
  onRemoveCase: (caseId: string) => void;
  onToggleVariantVisible: (variantId: string, visible: boolean) => void;
  onOpenDeepCompare: (items: ComparePairItem[], startIndex: number) => void;
  onOpenImageDetail: (payload: OpenCompareDetailPayload) => void;
  onOpenPureGallery?: (target?: { caseId?: string; variantId?: string }) => void;
};

export function MatrixView({
  experiment,
  isRunning,
  onRunCells,
  onRunColumn,
  onRateCell,
  onRemoveCase,
  onToggleVariantVisible,
  onOpenDeepCompare,
  onOpenImageDetail,
  onOpenPureGallery,
}: MatrixViewProps) {
  const [saved] = useState(() => {
    const position = readMatrixPosition(experiment.id);
    if (!experiment.page || !position) return position;
    const samePage = experiment.page.ids.includes(position.caseId);
    return { ...position, browseMode: "continuous", searchQuery: "",
      offset: samePage ? position.offset : 0, index: samePage ? position.index : 0 };
  });
  const [thumbSize, setThumbSize] = useState(saved?.thumbSize ?? 200);
  const dpr = typeof window !== "undefined" ? Math.min(2, window.devicePixelRatio || 1) : 1;
  const thumbLongEdge = Math.min(960, Math.max(480, Math.round(thumbSize * dpr * 1.5)));
  const [stickyBaseline, setStickyBaseline] = useState(true);
  const scrollRef = useRef<HTMLDivElement>(null);
  const [browseMode, setBrowseMode] = useState(saved?.browseMode ?? "continuous");
  const [searchQuery, setSearchQuery] = useState(saved?.searchQuery ?? "");

  const visibleVariants = useMemo(
    () => experiment.variants.filter((v) => v.visible !== false),
    [experiment.variants],
  );
  const baselineVariant = useMemo(
    () => experiment.variants.find((v) => v.role === "baseline") ?? experiment.variants[0] ?? null,
    [experiment.variants],
  );

  const filteredCases = useMemo(() => {
    const q = searchQuery.trim().toLowerCase();
    if (!q) return experiment.cases;
    return experiment.cases.filter(
      (c) =>
        c.name.toLowerCase().includes(q) ||
        (c.character ?? "").toLowerCase().includes(q) ||
        String(c.template.seed).includes(q),
    );
  }, [experiment.cases, searchQuery]);

  const caseIndexMap = useMemo(
    () => new Map(experiment.cases.map((c, idx) => [c.id, idx])),
    [experiment.cases],
  );

  const virtual = browseMode === "continuous" && filteredCases.length > 20;
  const pageSize = Number(browseMode) || filteredCases.length || 1;
  const totalPages = Math.max(1, Math.ceil(filteredCases.length / pageSize));
  const [resumeIndex] = useState(() => {
    if (!saved || !filteredCases.length) return 0;
    const index = filteredCases.findIndex((item) => item.id === saved.caseId);
    return index >= 0 ? index : Math.min(saved.index, filteredCases.length - 1);
  });
  const [page, setPage] = useState(() => Math.floor(resumeIndex / pageSize));
  const safePage = Math.min(page, totalPages - 1);
  const getRowKey = useCallback((index: number) => filteredCases[index].id, [filteredCases]);
  const estimateSize = (index: number) => {
    const { width, height } = filteredCases[index].template;
    return Math.max(200, thumbSize) * (width && height ? height / width : 1) + 120;
  };
  // Mount the saved row immediately, then align it after actual heights are measured.
  const [initialOffset] = useState(() => {
    let top = 0;
    if (virtual) for (let i = 0; i < resumeIndex; i++) top += estimateSize(i);
    return top;
  });
  const restoring = useRef(true);
  const rows = useVirtualizer<HTMLDivElement, HTMLTableRowElement>({
    enabled: virtual,
    count: filteredCases.length,
    getScrollElement: () => scrollRef.current,
    getItemKey: getRowKey,
    estimateSize,
    initialOffset: restoring.current ? initialOffset : 0,
    initialRect: { width: 0, height: 800 },
    overscan: 5,
  });
  const virtualRows = rows.getVirtualItems();
  const first = virtualRows[0];
  const last = virtualRows[virtualRows.length - 1];
  const pageStart = safePage * pageSize;
  const displayedCases = virtual
    ? filteredCases.slice(first?.index ?? 0, last ? last.index + 1 : 20)
    : filteredCases.slice(pageStart, pageStart + pageSize);

  function scrollToTop() {
    if (scrollRef.current) scrollRef.current.scrollTop = 0;
  }

  function changePage(nextPage: number) {
    scrollToTop();
    setPage(nextPage);
  }

  const settings = useRef({ browseMode, thumbSize, searchQuery });
  useLayoutEffect(() => {
    settings.current = { browseMode, thumbSize, searchQuery };
  }, [browseMode, thumbSize, searchQuery]);

  const layout = useRef({ thumbSize, columns: visibleVariants.length });
  useLayoutEffect(() => {
    if (virtual && (layout.current.thumbSize !== thumbSize || layout.current.columns !== visibleVariants.length)) {
      rows.measure();
    }
    layout.current = { thumbSize, columns: visibleVariants.length };
  }, [rows, virtual, thumbSize, visibleVariants.length]);

  useLayoutEffect(() => {
    const scroll = scrollRef.current!;
    const persist = () => saveMatrixPosition(experiment.id, scroll, settings.current);
    window.addEventListener("pagehide", persist);
    return () => {
      window.removeEventListener("pagehide", persist);
      persist();
    };
  }, [experiment.id]);

  useLayoutEffect(() => {
    restoring.current = false;
    if (!saved) return;
    const scroll = scrollRef.current!;
    restoreMatrixPosition(scroll, resumeIndex, saved);
    let frame = requestAnimationFrame(() => {
      frame = requestAnimationFrame(() => restoreMatrixPosition(scroll, resumeIndex, saved));
    });
    return () => cancelAnimationFrame(frame);
  }, [saved, resumeIndex]);

  const caseDiffs = useMemo(
    () => new Map(experiment.cases.map((sc) => [
      sc.id, getCaseDuplicateMap(sc, experiment.variants, experiment.cells[sc.id]),
    ])),
    [experiment.cases, experiment.cells, experiment.variants],
  );

  const columnStats = useMemo(() => {
    const map = new Map<
      string,
      {
        succeeded: number;
        runnable: number;
        star: number;
        pass: number;
        fail: number;
        avgSimBase: number | null;
        avgSimSrc: number | null;
      }
    >();
    if (experiment.page?.columns) {
      for (const [vid, stats] of Object.entries(experiment.page.columns)) {
        map.set(vid, { ...stats, pass: stats.passCount });
      }
      return map;
    }
    const simBuckets = new Map<string, { base: number[]; src: number[] }>();
    for (const v of experiment.variants) {
      map.set(v.id, { succeeded: 0, runnable: 0, star: 0, pass: 0, fail: 0, avgSimBase: null, avgSimSrc: null });
      simBuckets.set(v.id, { base: [], src: [] });
    }
    for (const sc of experiment.cases) {
      const row = experiment.cells[sc.id] ?? {};
      const dupMap = caseDiffs.get(sc.id)!;
      for (const v of experiment.variants) {
        const entry = map.get(v.id)!;
        const info = dupMap.get(v.id);
        if (info?.isRunnable) entry.runnable += 1;
        const cell = row[v.id];
        if (cell?.status === "succeeded" && cell.resultImage?.path) entry.succeeded += 1;
        if (cell?.rating) entry[cell.rating] += 1;
        const bucket = simBuckets.get(v.id)!;
        if (typeof cell?.similarity?.vsBaseline?.similarity === "number") {
          bucket.base.push(cell.similarity.vsBaseline.similarity);
        }
        if (typeof cell?.similarity?.vsSource?.similarity === "number") {
          bucket.src.push(cell.similarity.vsSource.similarity);
        }
      }
    }
    for (const v of experiment.variants) {
      const entry = map.get(v.id)!;
      const bucket = simBuckets.get(v.id)!;
      entry.avgSimBase = bucket.base.length > 0 ? bucket.base.reduce((a, b) => a + b, 0) / bucket.base.length : null;
      entry.avgSimSrc = bucket.src.length > 0 ? bucket.src.reduce((a, b) => a + b, 0) / bucket.src.length : null;
    }
    return map;
  }, [caseDiffs, experiment.cases, experiment.cells, experiment.variants, experiment.page]);

  const rowDetailSeries = useMemo<ImageDetailSeries[]>(() => {
    return filteredCases
      .map((sc) => {
        const row = experiment.cells[sc.id] ?? {};
        const dupMap = caseDiffs.get(sc.id)!;
        const sp = sc.template.sourceImage?.sourcePath;
        const hasBaseResult = Boolean(baselineVariant && row[baselineVariant.id]?.resultImage?.path);
        const items: ImageDetailItem[] = [];
        if (sp) {
          items.push({
            path: sp,
            columnKey: "__source__",
            label: "底图原图",
            name: `${sc.name} · 底图原图`,
            badge: `原图 · #${sc.template.seed}`,
            isControlGroup: !hasBaseResult,
          });
        }
        for (const v of visibleVariants) {
          const p = row[v.id]?.resultImage?.path;
          if (!p) continue;
          const isBase = v.role === "baseline";
          const resolved = dupMap.get(v.id)?.resolved;
          items.push({
            path: p,
            columnKey: v.id,
            label: v.name,
            name: `${sc.name} · ${v.name}`,
            badge: isBase
              ? "对照组 (基准)"
              : resolved
              ? formatActualDiffLabel(resolved.actualDiff, false)
              : undefined,
            isControlGroup: isBase,
          });
        }
        return { id: sc.id, title: sc.name, items };
      })
      .filter((s) => s.items.length > 0);
  }, [baselineVariant, caseDiffs, experiment.cells, filteredCases, visibleVariants]);

  function openRowDetail(caseId: string, targetPath: string) {
    const sIdx = rowDetailSeries.findIndex((s) => s.id === caseId);
    if (sIdx < 0) return;
    const colIdx = rowDetailSeries[sIdx].items.findIndex((it) => it.path === targetPath);
    onOpenImageDetail({
      series: rowDetailSeries,
      seriesIndex: sIdx,
      index: Math.max(0, colIdx),
    });
  }

  function openCompareForCell(
    sourceCase: SourceCase,
    variant: VariantSpec,
    cell: CellResult,
    targetMode: "baseline" | "source",
  ) {
    if (!cell.resultImage?.path) return;
    const pairs: ComparePairItem[] = [];
    let targetIdx = 0;

    for (const sc of filteredCases) {
      const row = experiment.cells[sc.id] ?? {};
      const rCell = row[variant.id];
      if (!rCell?.resultImage?.path) continue;
      const baseCell = baselineVariant ? row[baselineVariant.id] : undefined;
      const leftPath =
        targetMode === "source"
          ? sc.template.sourceImage?.sourcePath
          : baseCell?.resultImage?.path ?? sc.template.sourceImage?.sourcePath;
      if (!leftPath) continue;

      const resolvedRight = caseDiffs.get(sc.id)?.get(variant.id)?.resolved;
      const resolvedLeft =
        targetMode === "baseline" && baselineVariant
          ? caseDiffs.get(sc.id)?.get(baselineVariant.id)?.resolved
          : undefined;

      if (sc.id === sourceCase.id) {
        targetIdx = pairs.length;
      }

      pairs.push({
        id: `${sc.id}::${variant.id}`,
        experimentId: experiment.id,
        caseId: sc.id,
        caseName: sc.name,
        positionPeers: positionPeers(sc, visibleVariants, row, variant.id, resolvedRight),
        leftVariantId: targetMode === "baseline" ? baselineVariant?.id : undefined,
        rightVariantId: variant.id,
        left: {
          label: targetMode === "source" ? "底图原图" : baselineVariant?.name || "对照组",
          path: leftPath,
          prompt: resolvedLeft?.effectivePrompt ?? sc.template.prompt,
          negative: resolvedLeft?.effectiveNegative ?? sc.template.negative,
          params: resolvedLeft?.effectiveParams,
          vibe: resolvedLeft?.effectiveVibe,
          actualDiff: resolvedLeft?.actualDiff,
        },
        right: {
          label: variant.name,
          path: rCell.resultImage.path,
          prompt: resolvedRight?.effectivePrompt,
          negative: resolvedRight?.effectiveNegative,
          params: resolvedRight?.effectiveParams,
          vibe: resolvedRight?.effectiveVibe,
          actualDiff: resolvedRight?.actualDiff,
        },
        rating: rCell.rating,
        note: rCell.note,
        similarity: rCell.similarity,
      });
    }

    if (pairs.length > 0) {
      onOpenDeepCompare(pairs, targetIdx);
    }
  }

  return (
    <div
      className="cv2-matrix-wrapper"
      style={{ display: "flex", flexDirection: "column", gap: 10, flex: 1, minHeight: 0 }}
    >
      <div className="cv2-view-bar">
        <div className="cv2-view-bar-group">
          {!experiment.page && <input
            className="cv2-input compact"
            onChange={(e) => {
              setSearchQuery(e.target.value);
              changePage(0);
            }}
            placeholder="搜索底图 / 角色 / Seed..."
            style={{ width: 180 }}
            value={searchQuery}
          />}
          <label style={{ display: "inline-flex", alignItems: "center", gap: 5 }}>
            <span>缩略图</span>
            <input
              max={480}
              min={130}
              onChange={(e) => setThumbSize(Number(e.target.value))}
              step={10}
              type="range"
              value={thumbSize}
            />
            <span>{thumbSize}px</span>
          </label>
          <label style={{ display: "inline-flex", alignItems: "center", gap: 4, cursor: "pointer" }}>
            <input
              checked={stickyBaseline}
              onChange={(e) => setStickyBaseline(e.target.checked)}
              type="checkbox"
            />
            <span>固定对照组列</span>
          </label>
          {onOpenPureGallery ? (
            <button
              className="cv2-btn secondary compact"
              onClick={() => onOpenPureGallery()}
              title="全屏纯图大视图：只看高清大图、向下无缝滚动 (快捷键 F)"
              type="button"
            >
              <Maximize2 size={13} /> 纯图大视图
            </button>
          ) : null}
        </div>

        <div className="cv2-view-bar-group">
          <span className="cv2-hint">列显示:</span>
          {experiment.variants.map((v) => (
            <label
              key={v.id}
              style={{ display: "inline-flex", alignItems: "center", gap: 3, fontSize: 11, cursor: "pointer" }}
            >
              <input
                checked={v.visible !== false}
                onChange={(e) => onToggleVariantVisible(v.id, e.target.checked)}
                type="checkbox"
              />
              <span>{v.name}</span>
            </label>
          ))}
        </div>

        <div className="cv2-view-bar-group">
          {!experiment.page && <select
            aria-label="矩阵浏览方式"
            className="cv2-input compact"
            onChange={(e) => {
              setBrowseMode(e.target.value);
              changePage(0);
            }}
            value={browseMode}
          >
            <option value="continuous">连续滚动</option>
            <option value={20}>每页 20 张</option>
            <option value={50}>每页 50 张</option>
            <option value={100}>每页 100 张</option>
            <option value={0}>全部 ({filteredCases.length})</option>
          </select>}
          {virtual && !experiment.page && (
            <>
              <span style={{ fontVariantNumeric: "tabular-nums", minWidth: "9ch", textAlign: "center" }}>
                {(rows.range?.startIndex ?? 0) + 1} / {filteredCases.length}
              </span>
              <button
                className="cv2-btn secondary compact"
                onClick={scrollToTop}
                type="button"
              >
                <ArrowUp size={13} /> 回到顶部
              </button>
            </>
          )}
          {totalPages > 1 ? (
            <div style={{ display: "inline-flex", alignItems: "center", gap: 4 }}>
              <button
                className="cv2-btn secondary compact"
                disabled={safePage === 0}
                onClick={() => changePage(safePage - 1)}
                type="button"
              >
                上一页
              </button>
              <span>
                {safePage + 1}/{totalPages}
              </span>
              <button
                className="cv2-btn secondary compact"
                disabled={safePage >= totalPages - 1}
                onClick={() => changePage(safePage + 1)}
                type="button"
              >
                下一页
              </button>
            </div>
          ) : null}
        </div>
      </div>

      <div className="cv2-matrix-scroll" ref={scrollRef}>
        <table className="cv2-matrix-table">
          <thead>
            <tr>
              <th className="cv2-sticky-col">
                <div className="cv2-col-header-top">
                  <span className="cv2-col-title">底图行 ({experiment.page?.total ?? filteredCases.length})</span>
                </div>
                <div className="cv2-hint">可直接拖入 PNG 到表格快速新增</div>
              </th>
              {visibleVariants.map((variant, vIdx) => {
                const badges = formatVariantBadges(variant);
                const stats = columnStats.get(variant.id);
                const isBaselineSticky =
                  stickyBaseline &&
                  (variant.id === baselineVariant?.id || (vIdx === 0 && variant.role === "baseline"));
                return (
                  <th
                    className={isBaselineSticky ? "cv2-sticky-baseline" : undefined}
                    key={variant.id}
                    style={{ width: thumbSize + 24, minWidth: thumbSize + 24 }}
                  >
                    <div className="cv2-col-header">
                      <div className="cv2-col-header-top">
                        <span className="cv2-col-title" title={variant.name}>
                          {variant.name}
                        </span>
                        <button
                          className="cv2-btn secondary compact"
                          disabled={isRunning}
                          onClick={() =>
                            experiment.page && onRunColumn ? onRunColumn(variant.id) : onRunCells(
                              experiment.cases.map((c) => ({ caseId: c.id, variantId: variant.id })),
                              true,
                            )
                          }
                          title="运行本列所有未完成底图"
                          type="button"
                        >
                          <Play size={11} /> 跑本列
                        </button>
                      </div>
                      <div className={variant.roleEdit ? "cv2-badges-wrap cv2-role-words" : "cv2-badges-wrap"}>
                        {badges.slice(0, 4).map((b, i) => (
                          <span className={`cv2-badge ${b.tone}`} key={i}>
                            {b.text}
                          </span>
                        ))}
                      </div>
                      {stats ? (
                        <div className="cv2-col-stats">
                          <span>
                            出图 {stats.succeeded}/{stats.runnable}
                            {variant.role !== "baseline" && stats.avgSimBase != null
                              ? ` · 基准 ${(stats.avgSimBase * 100).toFixed(1)}%`
                              : stats.avgSimSrc != null
                              ? ` · 原图 ${(stats.avgSimSrc * 100).toFixed(1)}%`
                              : ""}
                          </span>
                          <span>
                            ★{stats.star} ✓{stats.pass} ✗{stats.fail}
                          </span>
                        </div>
                      ) : null}
                    </div>
                  </th>
                );
              })}
            </tr>
          </thead>

          <tbody>
            {first && first.start > 0 && (
              <tr aria-hidden="true" style={{ height: first.start }} />
            )}
            {displayedCases.map((sourceCase, offset) => {
              const row = experiment.cells[sourceCase.id] ?? {};
              const dupMap = caseDiffs.get(sourceCase.id)!;
              const sourcePath = sourceCase.template.sourceImage?.sourcePath;
              const vibeCount = sourceCase.template.vibeSummary?.count ?? 0;
              const caseNum = (experiment.page?.offset ?? 0) + (caseIndexMap.get(sourceCase.id) ?? 0) + 1;

              return (
                <tr
                  key={sourceCase.id}
                  data-case-id={sourceCase.id}
                  data-index={virtualRows[offset]?.index ?? pageStart + offset}
                  ref={virtualRows[offset] ? rows.measureElement : undefined}
                >
                  <td className="cv2-sticky-col">
                    <div className="cv2-case-card">
                      {sourcePath ? (
                        <div
                          className="cv2-case-thumb-wrap"
                          onClick={() => openRowDetail(sourceCase.id, sourcePath)}
                          title="点击查看底图详情（支持 → 切换各变体、↑↓ 切换上下底图）"
                        >
                          <img
                            alt={sourceCase.name}
                            width={sourceCase.template.width}
                            height={sourceCase.template.height}
                            loading="lazy"
                            src={thumbUrl(sourcePath, thumbLongEdge)}
                          />
                        </div>
                      ) : null}
                      <div className="cv2-case-title-row">
                        <span className="cv2-case-index" title={`第 ${caseNum} 组`}>
                          #{caseNum}
                        </span>
                        <span className="cv2-case-name" title={sourceCase.name}>
                          {sourceCase.name}
                        </span>
                        <button
                          className="cv2-icon-btn xs danger"
                          onClick={() => onRemoveCase(sourceCase.id)}
                          title="移除此底图"
                          type="button"
                        >
                          <Trash2 size={11} />
                        </button>
                      </div>
                      <div className="cv2-case-meta">
                        <span className="cv2-meta-pill">#{sourceCase.template.seed}</span>
                        <span className="cv2-meta-pill">CFG {sourceCase.template.scale}</span>
                        {vibeCount > 0 ? (
                          <span className="cv2-meta-pill">
                            Vibe×{vibeCount} [{(sourceCase.template.vibeSummary?.strengths ?? []).join(",")}]
                          </span>
                        ) : null}
                      </div>
                      <div style={{ display: "flex", gap: 4 }}>
                        <button
                          className="cv2-btn secondary compact"
                          disabled={isRunning}
                          onClick={() =>
                            onRunCells(
                              visibleVariants.map((v) => ({ caseId: sourceCase.id, variantId: v.id })),
                              true,
                            )
                          }
                          style={{ flex: 1 }}
                          type="button"
                        >
                          <Play size={11} /> 跑本行未完成
                        </button>
                        {onOpenPureGallery ? (
                          <button
                            className="cv2-btn secondary compact"
                            onClick={() => onOpenPureGallery({ caseId: sourceCase.id })}
                            title={`在纯图大视图中定位到第 ${caseNum} 组`}
                            type="button"
                          >
                            <Maximize2 size={11} /> 大视图
                          </button>
                        ) : null}
                      </div>
                    </div>
                  </td>

                  {visibleVariants.map((variant, vIdx) => {
                    const cell: CellResult = row[variant.id] ?? { status: "idle" };
                    const info = dupMap.get(variant.id);
                    const resolved = info?.resolved;
                    const isBaseline = variant.role === "baseline";
                    const isNoOp = Boolean(resolved?.isNoOp);
                    const isDup = Boolean(info?.isDuplicate);
                    const isBaselineSticky =
                      stickyBaseline &&
                      (variant.id === baselineVariant?.id || (vIdx === 0 && variant.role === "baseline"));

                    const actualBadges = resolved
                      ? formatActualDiffBadges(resolved.actualDiff, {
                          isBaseline,
                          isNoOp: isNoOp || isDup,
                        })
                      : [];

                    const badgeLimit = Math.max(3, resolved?.actualDiff.positions?.length ?? 0);
                    return (
                      <td
                        className={isBaselineSticky ? "cv2-sticky-baseline" : undefined}
                        key={variant.id}
                        style={{ width: thumbSize + 24, minWidth: thumbSize + 24 }}
                      >
                        <div className="cv2-cell">
                          <div className="cv2-cell-img-box" style={{ minHeight: Math.round(thumbSize * 0.85) }}>
                            {cell.resultImage?.path ? (
                              <>
                                <img
                                  alt={`${sourceCase.name} - ${variant.name}`}
                                  width={sourceCase.template.width}
                                  height={sourceCase.template.height}
                                  loading="lazy"
                                  onClick={() => openRowDetail(sourceCase.id, cell.resultImage!.path)}
                                  src={thumbUrl(cell.resultImage.path, thumbLongEdge)}
                                />
                                <div className="cv2-cell-overlay">
                                  {!isBaseline ? (
                                    <button
                                      className="cv2-overlay-btn"
                                      onClick={() => openCompareForCell(sourceCase, variant, cell, "baseline")}
                                      type="button"
                                    >
                                      <Columns size={11} /> vs 对照组
                                    </button>
                                  ) : null}
                                  {sourcePath ? (
                                    <button
                                      className="cv2-overlay-btn"
                                      onClick={() => openCompareForCell(sourceCase, variant, cell, "source")}
                                      type="button"
                                    >
                                      <Columns size={11} /> vs 原图
                                    </button>
                                  ) : null}
                                  <button
                                    className="cv2-overlay-btn"
                                    onClick={() => openRowDetail(sourceCase.id, cell.resultImage!.path)}
                                    type="button"
                                  >
                                    <Eye size={11} /> 详情
                                  </button>
                                  {onOpenPureGallery ? (
                                    <button
                                      className="cv2-overlay-btn"
                                      onClick={() =>
                                        onOpenPureGallery({ caseId: sourceCase.id, variantId: variant.id })
                                      }
                                      title="在纯图大视图中定位到此图"
                                      type="button"
                                    >
                                      <Maximize2 size={11} /> 大视图
                                    </button>
                                  ) : null}
                                  <button
                                    className="cv2-overlay-btn"
                                    disabled={isRunning}
                                    onClick={() =>
                                      onRunCells([{ caseId: sourceCase.id, variantId: variant.id }], false)
                                    }
                                    type="button"
                                  >
                                    <Play size={11} /> 重跑
                                  </button>
                                </div>
                              </>
                            ) : (
                              <div className={`cv2-cell-placeholder ${cell.status === "failed" ? "failed" : ""}`}>
                                {cell.status === "running" || cell.status === "queued" ? (
                                  <>
                                    <Loader2 className="spinning" size={18} />
                                    <span>{cell.status === "running" ? "生成中..." : "排队中"}</span>
                                  </>
                                ) : resolved?.actualDiff.positionIssue ? (
                                  <span className="cv2-position-alert">待确认 · {resolved.actualDiff.positionIssue}</span>
                                ) : cell.status === "failed" ? (
                                  <>
                                    <span>失败: {cell.error?.slice(0, 60)}</span>
                                    <button
                                      className="cv2-btn secondary compact"
                                      disabled={isRunning}
                                      onClick={() =>
                                        onRunCells([{ caseId: sourceCase.id, variantId: variant.id }], false)
                                      }
                                      type="button"
                                    >
                                      重试
                                    </button>
                                  </>
                                ) : isNoOp ? (
                                  <span>无实际差异 (跳过)</span>
                                ) : isDup ? (
                                  <span>与前序变体重复 (跳过)</span>
                                ) : (
                                  <button
                                    className="cv2-btn secondary compact"
                                    disabled={isRunning}
                                    onClick={() =>
                                      onRunCells([{ caseId: sourceCase.id, variantId: variant.id }], false)
                                    }
                                    type="button"
                                  >
                                    <Play size={11} /> 生成
                                  </button>
                                )}
                              </div>
                            )}
                          </div>

                          <div className={resolved?.actualDiff.roleChange ? "cv2-badges-wrap cv2-role-words" : "cv2-badges-wrap"}>
                            {actualBadges.slice(0, badgeLimit).map((badge, i) => <ActualDiffBadge badge={badge} key={i} />)}
                            {actualBadges.length > badgeLimit ? (
                              <details className="cv2-more-diffs">
                                <summary className="cv2-badge muted">+{actualBadges.length - badgeLimit}</summary>
                                <div className="cv2-badges-wrap">
                                  {actualBadges.slice(badgeLimit).map((badge, i) => <ActualDiffBadge badge={badge} key={i} />)}
                                </div>
                              </details>
                            ) : null}
                          </div>

                          <div className="cv2-cell-footer">
                            <span className="cv2-hint" style={{ display: "inline-flex", alignItems: "center", gap: 4 }}>
                              {cell.resultImage?.durationMs
                                ? `${(cell.resultImage.durationMs / 1000).toFixed(1)}s`
                                : ""}
                              {(() => {
                                const primary = pickPrimarySimilarity(cell.similarity, isBaseline);
                                const pct = formatSimilarityPercent(primary?.score);
                                if (!primary || !pct) return null;
                                const vsBasePct = formatSimilarityPercent(cell.similarity?.vsBaseline);
                                const vsSrcPct = formatSimilarityPercent(cell.similarity?.vsSource);
                                const tooltipParts = [
                                  vsBasePct ? `vs 对照组: ${vsBasePct} (dHash ${cell.similarity?.vsBaseline?.dhashDistance ?? "-"})` : null,
                                  vsSrcPct ? `vs 原图: ${vsSrcPct} (dHash ${cell.similarity?.vsSource?.dhashDistance ?? "-"})` : null,
                                ].filter(Boolean);
                                return (
                                  <span
                                    className={`cv2-sim-pill ${similarityTone(primary.score.similarity)}`}
                                    title={tooltipParts.join(" · ")}
                                  >
                                    {primary.label} {pct}
                                  </span>
                                );
                              })()}
                            </span>
                            <div className="cv2-rating-group">
                              {(
                                [
                                  ["star", Star, "推荐"],
                                  ["pass", Check, "可用"],
                                  ["fail", XIcon, "翻车"],
                                ] as const
                              ).map(([rKey, IconComp, title]) => (
                                <button
                                  className={`cv2-rate-btn ${cell.rating === rKey ? `active ${rKey}` : ""}`}
                                  key={rKey}
                                  onClick={() =>
                                    onRateCell(
                                      sourceCase.id,
                                      variant.id,
                                      cell.rating === rKey ? null : rKey,
                                    )
                                  }
                                  title={title}
                                  type="button"
                                >
                                  <IconComp size={11} />
                                </button>
                              ))}
                            </div>
                          </div>
                        </div>
                      </td>
                    );
                  })}
                </tr>
              );
            })}
            {last && last.index < filteredCases.length - 1 && (
              <tr aria-hidden="true" style={{ height: rows.getTotalSize() - last.end }} />
            )}
          </tbody>
        </table>
      </div>
    </div>
  );
}
