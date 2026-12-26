import {
  Check,
  ChevronDown,
  ChevronRight,
  Columns,
  Eye,
  Grid,
  Loader2,
  Star,
  X as XIcon,
} from "lucide-react";
import { useEffect, useMemo, useRef, useState } from "react";

import { thumbUrl } from "../../../api/client";
import type { ImageDetailItem, ImageDetailSeries } from "../../../components/ImageDetailDialog";
import { fetchArtistDiffGroups } from "../api";
import { ActualDiffBadge } from "./ActualDiffBadge";
import {
  formatActualDiffBadges,
  formatActualDiffLabel,
  formatSimilarityPercent,
  groupExperimentCellsByDiff,
  pickPrimarySimilarity,
  similarityTone,
} from "../diffEngine";
import type {
  CellRating,
  CompareExperiment,
  ComparePairItem,
  DiffGroup,
  DiffGroupDisplayMode,
  DiffGroupItem,
  DiffKind,
  OpenCompareDetailPayload,
} from "../types";

type DiffGroupViewProps = {
  artistId: string | null;
  experiment: CompareExperiment;
  onRateCell: (
    caseId: string,
    variantId: string,
    rating: CellRating | null,
    expIdOverride?: string,
  ) => void;
  onOpenDeepCompare: (items: ComparePairItem[], startIndex: number) => void;
  onOpenImageDetail: (payload: OpenCompareDetailPayload) => void;
};

export function DiffGroupView({
  artistId,
  experiment,
  onRateCell,
  onOpenDeepCompare,
  onOpenImageDetail,
}: DiffGroupViewProps) {
  const [scope, setScope] = useState<"experiment" | "artist">("experiment");
  const [groupBy, setGroupBy] = useState<"actual_diff" | "variant">("actual_diff");
  const [sortBy, setSortBy] = useState<"default" | "impact">("default");
  const [displayMode, setDisplayMode] = useState<DiffGroupDisplayMode>("grid");
  const [kindFilter, setKindFilter] = useState<"all" | DiffKind | "baseline">("all");
  const [thumbSize, setThumbSize] = useState(210);
  const [collapsedKeys, setCollapsedKeys] = useState<Set<string>>(new Set());
  const [groupLimit, setGroupLimit] = useState<Record<string, number>>({});
  const [artistGroups, setArtistGroups] = useState<DiffGroup[] | null>(null);
  const [loadingArtist, setLoadingArtist] = useState(false);
  const [peekBaselineKey, setPeekBaselineKey] = useState<string | null>(null);

  const remote = scope === "artist" || Boolean(experiment.page);
  const [offset, setOffset] = useState(0);
  const [total, setTotal] = useState(0);
  const [moreKey, setMoreKey] = useState<string | null>(null);
  const [error, setError] = useState("");
  const generation = useRef(0);
  const batchSize = 12;
  const options = useMemo(() => ({
    experimentId: scope === "artist" ? undefined : experiment.id,
    groupBy, kind: kindFilter, sort: sortBy, offset, limit: batchSize, itemLimit: 24,
  }), [scope, experiment.id, groupBy, kindFilter, sortBy, offset]);

  useEffect(() => {
    const token = ++generation.current;
    setArtistGroups(null);
    setMoreKey(null);
    setError("");
    setLoadingArtist(false);
    if (!remote || !artistId) return;
    setLoadingArtist(true);
    void fetchArtistDiffGroups(artistId, options)
      .then((res) => {
        if (token !== generation.current) return;
        const count = res.totalGroups ?? res.groups.length;
        setTotal(count);
        if (offset && offset >= count) setOffset(0);
        else setArtistGroups(res.groups);
      })
      .catch(err => { if (token === generation.current) setError(String(err)); })
      .finally(() => { if (token === generation.current) setLoadingArtist(false); });
    return () => { generation.current++; };
  }, [artistId, experiment.updatedAt, options, remote, offset]);

  async function loadMore(group: DiffGroup) {
    if (!remote) {
      setGroupLimit(prev => ({ ...prev, [group.key]: (prev[group.key] ?? 24) + 24 }));
      return;
    }
    if (!artistId || moreKey) return;
    const token = generation.current;
    setMoreKey(group.key);
    setError("");
    try {
      const res = await fetchArtistDiffGroups(artistId, {
        ...options, offset: 0, groupKey: group.key, itemOffset: group.items.length,
      });
      if (token !== generation.current) return;
      const next = res.groups.find(g => g.key === group.key);
      if (!next?.items.length) throw new Error("差异分组已变更，请刷新后重试");
      setArtistGroups(prev => prev?.map(g => g.key === group.key
        ? { ...next, items: [...g.items, ...next.items] } : g) ?? null);
    } catch (err) {
      if (token === generation.current) setError(String(err));
    } finally {
      if (token === generation.current) setMoreKey(null);
    }
  }

  const groups = useMemo(() => {
    if (remote) return artistGroups ?? [];
    const raw = groupExperimentCellsByDiff(experiment, groupBy);

    const filtered =
      kindFilter === "all"
        ? raw
        : kindFilter === "baseline"
        ? raw.filter((g) => g.isBaseline)
        : raw.filter((g) => g.diffKinds.includes(kindFilter));

    if (sortBy !== "impact") return filtered;
    return [...filtered].sort((a, b) => {
      if (a.isBaseline !== b.isBaseline) return a.isBaseline ? -1 : 1;
      const sa = a.avgSimVsBaseline ?? a.avgSimVsSource ?? 2;
      const sb = b.avgSimVsBaseline ?? b.avgSimVsSource ?? 2;
      if (sa !== sb) return sa - sb;
      return b.totalCount - a.totalCount;
    });
  }, [artistGroups, experiment, groupBy, kindFilter, remote, sortBy]);

  function openGroupDeepCompare(group: DiffGroup, startItemIndex = 0) {
    const pairs: ComparePairItem[] = [];
    let resolvedStart = 0;

    group.items.forEach((item, idx) => {
      const leftPath = group.isBaseline ? item.sourcePath : (item.baselinePath ?? item.sourcePath);
      if (!leftPath || !item.resultPath) return;
      if (idx === startItemIndex) resolvedStart = pairs.length;
      pairs.push({
        id: `${item.experimentId}::${item.caseId}::${item.variantId}`,
        experimentId: item.experimentId,
        caseId: item.caseId,
        caseName: `${item.caseName} (${item.experimentName})`,
        rightVariantId: item.variantId,
        left: {
          label: group.isBaseline ? "底图原图" : "对照组 / 基准",
          path: leftPath,
          prompt: item.sourcePrompt, negative: item.sourceNegative,
        },
        right: {
          label: item.variantName,
          path: item.resultPath,
          prompt: item.effectivePrompt,
          negative: item.effectiveNegative,
          params: item.effectiveParams,
          vibe: item.effectiveVibe,
          actualDiff: item.actualDiff,
        },
        rating: item.rating,
        note: item.note,
        similarity: item.similarity,
      });
    });

    if (pairs.length > 0) {
      onOpenDeepCompare(pairs, resolvedStart);
    }
  }

  function openGroupItemDetail(group: DiffGroup, clickedItem: DiffGroupItem, preferBaseline = false) {
    const seriesList: ImageDetailSeries[] = [];
    let clickedSeriesIdx = 0;

    for (const it of group.items) {
      if (!it.resultPath) continue;
      const basePath = group.isBaseline ? it.sourcePath : (it.baselinePath ?? it.sourcePath);
      const diffBadge = group.isBaseline ? "对照组 (基准)" : formatActualDiffLabel(it.actualDiff, false);
      const pairItems: ImageDetailItem[] = [];
      if (basePath && basePath !== it.resultPath) {
        pairItems.push({
          path: basePath,
          columnKey: "__ref__",
          label: group.isBaseline ? "底图原图" : "对照组 / 基准",
          name: `${it.caseName} · ${group.isBaseline ? "原图" : "基准"}`,
          badge: group.isBaseline ? "原图" : "基准",
          isControlGroup: true,
        });
      }
      pairItems.push({
        path: it.resultPath,
        columnKey: "__variant__",
        label: it.variantName,
        name: `${it.caseName} · ${it.variantName}`,
        badge: diffBadge,
        isControlGroup: group.isBaseline,
      });

      if (
        it.experimentId === clickedItem.experimentId &&
        it.caseId === clickedItem.caseId &&
        it.variantId === clickedItem.variantId
      ) {
        clickedSeriesIdx = seriesList.length;
      }
      seriesList.push({
        id: `${it.experimentId}::${it.caseId}::${it.variantId}`,
        title: it.caseName,
        items: pairItems,
      });
    }

    if (seriesList.length === 0) return;
    const chosen = seriesList[clickedSeriesIdx];
    const startIndex = preferBaseline || chosen.items.length === 1 ? 0 : chosen.items.length - 1;
    onOpenImageDetail({
      series: seriesList,
      seriesIndex: clickedSeriesIdx,
      index: startIndex,
    });
  }

  function handleRate(item: DiffGroupItem, rating: CellRating | null) {
    if (remote && artistGroups) {
      setArtistGroups((prev) =>
        prev
          ? prev.map((g) => ({
              ...g,
              ratings: g.items.includes(item) ? (["star", "pass", "fail"] as const).reduce(
                (counts, k) => ({ ...counts, [k]: counts[k] + Number(k === rating) - Number(k === item.rating) }),
                g.ratings,
              ) : g.ratings,
              items: g.items.map((it) =>
                it.experimentId === item.experimentId &&
                it.caseId === item.caseId &&
                it.variantId === item.variantId
                  ? { ...it, rating: rating ?? undefined }
                  : it,
              ),
            }))
          : prev,
      );
    }
    onRateCell(item.caseId, item.variantId, rating, item.experimentId);
  }

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 10, flex: 1, minHeight: 0 }}>
      <div className="cv2-view-bar">
        <div className="cv2-view-bar-group">
          <div className="cv2-segmented">
            <button
              className={scope === "experiment" ? "active" : ""}
              onClick={() => { setOffset(0); setScope("experiment"); }}
              type="button"
            >
              仅当前实验
            </button>
            <button
              className={scope === "artist" ? "active" : ""}
              onClick={() => { setOffset(0); setScope("artist"); }}
              type="button"
            >
              当前画师全实验聚合
            </button>
          </div>

          <div className="cv2-segmented">
            <button
              className={groupBy === "actual_diff" ? "active" : ""}
              onClick={() => { setOffset(0); setGroupBy("actual_diff"); }}
              type="button"
            >
              按实际应用 Diff 分组
            </button>
            <button
              className={groupBy === "variant" ? "active" : ""}
              onClick={() => { setOffset(0); setGroupBy("variant"); }}
              type="button"
            >
              按变体列分组
            </button>
          </div>

          <div className="cv2-segmented">
            <button
              className={sortBy === "default" ? "active" : ""}
              onClick={() => { setOffset(0); setSortBy("default"); }}
              type="button"
            >
              默认排序
            </button>
            <button
              className={sortBy === "impact" ? "active" : ""}
              onClick={() => { setOffset(0); setSortBy("impact"); }}
              title="按基准相似度从低到高排序，画面变化最大、影响最明显的改动排在最前"
              type="button"
            >
              按影响排序
            </button>
          </div>
        </div>

        <div className="cv2-view-bar-group">
          {(
            [
              ["all", "全部"],
              ["prompt", "Prompt"],
              ["cfg", "CFG"],
              ["vibe", "Vibe"],
              ["params", "其他参数"],
              ["baseline", "对照组"],
            ] as const
          ).map(([k, label]) => (
            <button
              className={`cv2-chip-btn ${kindFilter === k ? "active" : ""}`}
              key={k}
              onClick={() => { setOffset(0); setKindFilter(k); }}
              type="button"
            >
              {label}
            </button>
          ))}
        </div>

        <div className="cv2-view-bar-group">
          <div className="cv2-segmented">
            <button
              className={displayMode === "grid" ? "active" : ""}
              onClick={() => setDisplayMode("grid")}
              type="button"
            >
              <Grid size={12} /> 联系表
            </button>
            <button
              className={displayMode === "pair" ? "active" : ""}
              onClick={() => setDisplayMode("pair")}
              type="button"
            >
              <Columns size={12} /> 基准对照流
            </button>
          </div>
          <input
            max={340}
            min={140}
            onChange={(e) => setThumbSize(Number(e.target.value))}
            step={10}
            type="range"
            value={thumbSize}
          />
          <span className="cv2-hint">共 {remote ? total : groups.length} 组</span>
          {remote && total > batchSize && <>
            <button className="cv2-btn secondary compact" type="button" disabled={loadingArtist || !offset}
              onClick={() => setOffset(offset - batchSize)}>上一页</button>
            <span>{1 + offset / batchSize} / {Math.ceil(total / batchSize)}</span>
            <button className="cv2-btn secondary compact" type="button" disabled={loadingArtist || offset + batchSize >= total}
              onClick={() => setOffset(offset + batchSize)}>下一页</button>
          </>}
          <button
            className="cv2-btn secondary compact"
            onClick={() => {
              if (collapsedKeys.size >= groups.length && groups.length > 0) {
                setCollapsedKeys(new Set());
              } else {
                setCollapsedKeys(new Set(groups.map((g) => g.key)));
              }
            }}
            type="button"
          >
            {collapsedKeys.size >= groups.length && groups.length > 0 ? "全部展开" : "全部折叠"}
          </button>
        </div>
      </div>

      {error && <div role="alert">{error}</div>}
      {loadingArtist ? (
        <div className="cv2-view-bar">
          <Loader2 className="spinning" size={14} /> 正在加载差异分组…
        </div>
      ) : null}

      <div className="cv2-diff-groups-list">
        {groups.map((group) => {
          const isCollapsed = collapsedKeys.has(group.key);
          const isNoOpGroup = group.key === "__noop__";
          const badges = formatActualDiffBadges(group.actualDiff, {
            group: true,
            isBaseline: group.isBaseline,
            isNoOp: isNoOpGroup,
          });
          const limit = remote ? group.items.length : groupLimit[group.key] ?? 24;
          const visibleItems = group.items.slice(0, limit);
          const hasComparable = group.items.some((it) =>
            Boolean((group.isBaseline ? it.sourcePath : (it.baselinePath ?? it.sourcePath)) && it.resultPath),
          );

          return (
            <section className="cv2-diff-group-card" key={group.key}>
              <div
                className="cv2-diff-group-header"
                onClick={() =>
                  setCollapsedKeys((prev) => {
                    const next = new Set(prev);
                    if (next.has(group.key)) next.delete(group.key);
                    else next.add(group.key);
                    return next;
                  })
                }
              >
                <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap", minWidth: 0 }}>
                  {isCollapsed ? <ChevronRight size={15} /> : <ChevronDown size={15} />}
                  {groupBy === "variant" ? (
                    <strong style={{ fontSize: 12 }}>{group.label}</strong>
                  ) : null}
                  <div className="cv2-badges-wrap">
                    {badges.length > 0 ? (
                      badges.map((badge, i) => <ActualDiffBadge badge={badge} key={i} />)
                    ) : (
                      <span className="cv2-badge muted">{group.label}</span>
                    )}
                  </div>
                  <span className="cv2-hint">
                    已出图 {group.succeededCount}/{group.totalCount}
                    {group.isBaseline && group.avgSimVsSource != null
                      ? ` · 原图均值 ${(group.avgSimVsSource * 100).toFixed(1)}%`
                      : group.avgSimVsBaseline != null
                      ? ` · 基准均值 ${(group.avgSimVsBaseline * 100).toFixed(1)}%`
                      : group.avgSimVsSource != null
                      ? ` · 原图均值 ${(group.avgSimVsSource * 100).toFixed(1)}%`
                      : ""}{" "}
                    · ★{group.ratings.star} ✓{group.ratings.pass} ✗
                    {group.ratings.fail}
                  </span>
                </div>

                <div className="cv2-diff-group-header-actions" onClick={(e) => e.stopPropagation()}>
                  {hasComparable ? (
                    <button
                      className="cv2-btn primary-soft compact"
                      onClick={() => openGroupDeepCompare(group, 0)}
                      type="button"
                    >
                      <Columns size={12} /> {group.isBaseline ? "连续对比原图" : "连续对比本组"}
                    </button>
                  ) : null}
                </div>
              </div>

              {!isCollapsed ? (
                <div style={{ padding: 10 }}>
                  <div
                    className="cv2-diff-group-grid"
                    style={{
                      gridTemplateColumns: `repeat(auto-fill, minmax(${
                        displayMode === "pair" ? Math.max(280, thumbSize * 1.55) : thumbSize
                      }px, 1fr))`,
                      padding: 0,
                    }}
                  >
                    {visibleItems.map((item, idx) => {
                      const itemKey = `${item.experimentId}::${item.caseId}::${item.variantId}`;
                      const isPeeking = peekBaselineKey === itemKey;
                      const compareBasePath = group.isBaseline
                        ? item.sourcePath
                        : (item.baselinePath ?? item.sourcePath);
                      const displayedPath =
                        isPeeking && compareBasePath ? compareBasePath : item.resultPath;

                      return (
                        <div className="cv2-diff-item-card" key={itemKey}>
                          {displayMode === "pair" && compareBasePath && item.resultPath ? (
                            <div className="cv2-pair-imgs">
                              <div className="cv2-pair-pane">
                                <span className="cv2-pair-tag">{group.isBaseline ? "原图" : "基准"}</span>
                                <img
                                  alt={group.isBaseline ? "原图" : "基准"}
                                  loading="lazy"
                                  onClick={() => openGroupItemDetail(group, item, true)}
                                  src={thumbUrl(compareBasePath, 320)}
                                />
                              </div>
                              <div className="cv2-pair-pane">
                                <span className="cv2-pair-tag">{item.variantName}</span>
                                <img
                                  alt={item.variantName}
                                  loading="lazy"
                                  onClick={() => openGroupItemDetail(group, item, false)}
                                  src={thumbUrl(item.resultPath, 320)}
                                />
                              </div>
                            </div>
                          ) : (
                            <div className="cv2-cell-img-box" style={{ minHeight: Math.round(thumbSize * 0.85) }}>
                              {displayedPath ? (
                                <>
                                  <img
                                    alt={item.caseName}
                                    loading="lazy"
                                    onClick={() => openGroupItemDetail(group, item, false)}
                                    src={thumbUrl(displayedPath, Math.min(480, Math.max(240, thumbSize * 2)))}
                                  />
                                  {isPeeking ? (
                                    <span className="cv2-peek-badge">
                                      {group.isBaseline ? "原图预览" : "基准预览"}
                                    </span>
                                  ) : null}
                                </>
                              ) : (
                                <div className="cv2-cell-placeholder">
                                  <span>{item.isNoOp ? "无实际差异" : item.status}</span>
                                </div>
                              )}
                            </div>
                          )}

                          {item.actualDiff?.roleChange && (
                            <div className="cv2-badges-wrap cv2-role-words">
                              {formatActualDiffBadges(item.actualDiff).map((badge, i) => <ActualDiffBadge key={i} badge={badge} />)}
                            </div>
                          )}
                          {compareBasePath && item.resultPath ? (
                            <div className="cv2-card-quick-actions">
                              {displayMode === "grid" ? (
                                <button
                                  className={`cv2-quick-btn ${isPeeking ? "active" : ""}`}
                                  onMouseDown={() => setPeekBaselineKey(itemKey)}
                                  onMouseLeave={() => setPeekBaselineKey(null)}
                                  onMouseUp={() => setPeekBaselineKey(null)}
                                  onPointerCancel={() => setPeekBaselineKey(null)}
                                  onPointerDown={() => setPeekBaselineKey(itemKey)}
                                  onPointerLeave={() => setPeekBaselineKey(null)}
                                  onPointerUp={() => setPeekBaselineKey(null)}
                                  title="按住切换显示对照基准图，松开恢复"
                                  type="button"
                                >
                                  <Eye size={11} /> {group.isBaseline ? "按住看原图" : "按住看基准"}
                                </button>
                              ) : null}
                              <button
                                className="cv2-quick-btn"
                                onClick={() => openGroupDeepCompare(group, idx)}
                                type="button"
                              >
                                <Columns size={11} /> 深度对比
                              </button>
                            </div>
                          ) : null}

                          <div className="cv2-case-title-row">
                            <span className="cv2-case-name" title={`${item.caseName} · ${item.experimentName}`}>
                              {item.caseName}
                            </span>
                            <div style={{ display: "inline-flex", alignItems: "center", gap: 4 }}>
                              {(() => {
                                const primary = pickPrimarySimilarity(item.similarity, group.isBaseline);
                                const pct = formatSimilarityPercent(primary?.score);
                                if (!primary || !pct) return null;
                                return (
                                  <span
                                    className={`cv2-sim-pill ${similarityTone(primary.score.similarity)}`}
                                    title={`${primary.label}相似度 ${pct} · dHash 距离 ${primary.score.dhashDistance ?? "-"}`}
                                  >
                                    {pct}
                                  </span>
                                );
                              })()}
                              <div className="cv2-rating-group">
                              {(
                                [
                                  ["star", Star],
                                  ["pass", Check],
                                  ["fail", XIcon],
                                ] as const
                              ).map(([rKey, IconComp]) => (
                                <button
                                  className={`cv2-rate-btn ${item.rating === rKey ? `active ${rKey}` : ""}`}
                                  key={rKey}
                                  onClick={() => handleRate(item, item.rating === rKey ? null : rKey)}
                                  type="button"
                                >
                                  <IconComp size={10} />
                                </button>
                              ))}
                            </div>
                            </div>
                          </div>
                          {scope === "artist" ? (
                            <span className="cv2-hint" style={{ fontSize: 10 }}>
                              {item.experimentName} · {item.variantName}
                            </span>
                          ) : null}
                        </div>
                      );
                    })}
                  </div>

                  {group.totalCount > limit ? (
                    <div style={{ display: "flex", justifyContent: "center", marginTop: 10 }}>
                      <button
                        className="cv2-btn secondary compact"
                        disabled={Boolean(moreKey)}
                        onClick={() => void loadMore(group)}
                        type="button"
                      >
                        加载更多（剩余 {group.totalCount - limit} 张）
                      </button>
                    </div>
                  ) : null}
                </div>
              ) : null}
            </section>
          );
        })}
      </div>
    </div>
  );
}
