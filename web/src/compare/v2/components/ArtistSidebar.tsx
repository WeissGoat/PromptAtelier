import {
  ChevronLeft,
  ChevronRight,
  Circle,
  CircleCheck,
  FolderInput,
  FolderPlus,
  Layers,
  Pencil,
  Plus,
  Search,
  Sparkles,
  Trash2,
} from "lucide-react";
import { useMemo, useState } from "react";

import type { CompareArtist, CompareExperimentSummary, CompareIndexV2 } from "../types";

const experimentTagLabels = { prompt: "提示词", params: "参数", vibe: "Vibe" };

type ArtistSidebarProps = {
  index: CompareIndexV2 | null;
  activeArtistId: string | null;
  activeExperimentId: string | null;
  isCollapsed: boolean;
  onToggleCollapse: () => void;
  onSelectArtist: (artistId: string) => void;
  onSelectExperiment: (expId: string) => void;
  onCreateArtist: (name: string) => Promise<void>;
  onRenameArtist: (artistId: string, name: string) => Promise<void>;
  onDeleteArtist: (artistId: string) => Promise<void>;
  onCreateExperiment: (artistId: string, name: string) => Promise<void>;
  onDeleteExperiment: (expId: string) => Promise<void>;
  onReviewExperiment: (expId: string, reviewed: boolean) => Promise<void>;
  onImportFolderNew: () => void;
};

export function ArtistSidebar({
  index,
  activeArtistId,
  activeExperimentId,
  isCollapsed,
  onToggleCollapse,
  onSelectArtist,
  onSelectExperiment,
  onCreateArtist,
  onRenameArtist,
  onDeleteArtist,
  onCreateExperiment,
  onDeleteExperiment,
  onReviewExperiment,
  onImportFolderNew,
}: ArtistSidebarProps) {
  const [search, setSearch] = useState("");
  const [creatingArtist, setCreatingArtist] = useState(false);
  const [newArtistName, setNewArtistName] = useState("");
  const [creatingExp, setCreatingExp] = useState(false);
  const [newExpName, setNewExpName] = useState("");
  const [editingArtistId, setEditingArtistId] = useState<string | null>(null);
  const [editingArtistName, setEditingArtistName] = useState("");
  const [savingReview, setSavingReview] = useState<string | null>(null);

  const artists = index?.artists ?? [];
  const experiments = index?.experiments ?? [];

  const filteredArtists = useMemo(() => {
    const q = search.trim().toLowerCase();
    if (!q) return artists;
    return artists.filter((a) => a.name.toLowerCase().includes(q));
  }, [artists, search]);

  const artistSummaries = useMemo(() => {
    const map = new Map<string, { expCount: number; caseCount: number }>();
    for (const exp of experiments) {
      const curr = map.get(exp.artistId) ?? { expCount: 0, caseCount: 0 };
      curr.expCount += 1;
      curr.caseCount += exp.caseCount;
      map.set(exp.artistId, curr);
    }
    return map;
  }, [experiments]);

  const reviewedIds = useMemo(() => new Set(index?.reviewedExperimentIds), [index?.reviewedExperimentIds]);
  const activeArtistExps: CompareExperimentSummary[] = useMemo(
    () =>
      experiments
        .filter((e) => e.artistId === activeArtistId)
        .sort((a, b) =>
          Number(reviewedIds.has(a.id)) - Number(reviewedIds.has(b.id)) || b.updatedAt.localeCompare(a.updatedAt),
        ),
    [activeArtistId, experiments, reviewedIds],
  );

  async function submitNewArtist() {
    const name = newArtistName.trim();
    if (!name) return;
    await onCreateArtist(name);
    setNewArtistName("");
    setCreatingArtist(false);
  }

  async function submitNewExperiment() {
    const name = newExpName.trim();
    if (!name || !activeArtistId) return;
    await onCreateExperiment(activeArtistId, name);
    setNewExpName("");
    setCreatingExp(false);
  }

  async function submitRenameArtist(artist: CompareArtist) {
    const name = editingArtistName.trim();
    if (name && name !== artist.name) {
      await onRenameArtist(artist.id, name);
    }
    setEditingArtistId(null);
  }

  if (isCollapsed) {
    return (
      <aside aria-label="画师与实验导航" className="cv2-sidebar collapsed" data-testid="cv2-sidebar">
        <button
          aria-label="展开画师导航"
          className="cv2-icon-btn"
          onClick={onToggleCollapse}
          title="展开画师导航"
          type="button"
        >
          <ChevronRight size={15} />
        </button>
        <div className="cv2-sidebar-collapsed-dots">
          {artists.map((artist) => (
            <button
              className={`cv2-collapsed-artist-pill ${artist.id === activeArtistId ? "active" : ""}`}
              key={artist.id}
              onClick={() => onSelectArtist(artist.id)}
              title={artist.name}
              type="button"
            >
              {artist.name.slice(0, 2)}
            </button>
          ))}
        </div>
      </aside>
    );
  }

  return (
    <aside aria-label="画师与实验导航" className="cv2-sidebar" data-testid="cv2-sidebar">
      <div className="cv2-sidebar-header">
        <div className="cv2-sidebar-title">
          <Layers size={15} />
          <span>画师空间</span>
          <span className="cv2-badge-muted">{artists.length}</span>
        </div>
        <div className="cv2-sidebar-header-actions">
          <button
            className="cv2-icon-btn"
            onClick={() => setCreatingArtist((prev) => !prev)}
            title="新建画师分组"
            type="button"
          >
            <Plus size={15} />
          </button>
          <button
            aria-label="折叠画师导航"
            className="cv2-icon-btn"
            onClick={onToggleCollapse}
            title="折叠画师导航"
            type="button"
          >
            <ChevronLeft size={15} />
          </button>
        </div>
      </div>

      <button
        className="cv2-btn secondary full"
        onClick={onImportFolderNew}
        title="扫描本地对比目录并新建对比实验"
        type="button"
      >
        <FolderInput size={13} /> 导入目录新建实验
      </button>

      {creatingArtist ? (
        <div className="cv2-inline-form">
          <input
            autoFocus
            className="cv2-input"
            onChange={(e) => setNewArtistName(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "Enter") void submitNewArtist();
              if (e.key === "Escape") setCreatingArtist(false);
            }}
            placeholder="输入画师名称..."
            value={newArtistName}
          />
          <button className="cv2-btn primary compact" onClick={() => void submitNewArtist()} type="button">
            创建
          </button>
        </div>
      ) : null}

      <div className="cv2-search-box">
        <Search size={13} />
        <input
          onChange={(e) => setSearch(e.target.value)}
          placeholder="筛选画师..."
          value={search}
        />
      </div>

      <div className="cv2-artist-list">
        {filteredArtists.length === 0 ? (
          <div className="cv2-sidebar-empty">暂无画师分组，可点击右上角 + 或直接拖图导入。</div>
        ) : (
          filteredArtists.map((artist) => {
            const isActive = artist.id === activeArtistId;
            const stats = artistSummaries.get(artist.id) ?? { expCount: 0, caseCount: 0 };
            return (
              <div
                className={`cv2-artist-item ${isActive ? "active" : ""}`}
                key={artist.id}
                onClick={() => onSelectArtist(artist.id)}
              >
                {editingArtistId === artist.id ? (
                  <input
                    autoFocus
                    className="cv2-input compact"
                    onBlur={() => void submitRenameArtist(artist)}
                    onChange={(e) => setEditingArtistName(e.target.value)}
                    onClick={(e) => e.stopPropagation()}
                    onKeyDown={(e) => {
                      if (e.key === "Enter") void submitRenameArtist(artist);
                      if (e.key === "Escape") setEditingArtistId(null);
                    }}
                    value={editingArtistName}
                  />
                ) : (
                  <div className="cv2-artist-row">
                    <div className="cv2-artist-meta">
                      <span className="cv2-artist-name" title={artist.name}>
                        {artist.name}
                      </span>
                      <span className="cv2-artist-counts">
                        {stats.expCount} 实验 · {stats.caseCount} 底图
                      </span>
                    </div>
                    <div className="cv2-artist-actions" onClick={(e) => e.stopPropagation()}>
                      <button
                        className="cv2-icon-btn xs"
                        onClick={() => {
                          setEditingArtistId(artist.id);
                          setEditingArtistName(artist.name);
                        }}
                        title="重命名画师"
                        type="button"
                      >
                        <Pencil size={12} />
                      </button>
                      <button
                        className="cv2-icon-btn xs danger"
                        onClick={() => {
                          if (window.confirm(`确定删除画师「${artist.name}」及其全部实验数据？`)) {
                            void onDeleteArtist(artist.id);
                          }
                        }}
                        title="删除画师"
                        type="button"
                      >
                        <Trash2 size={12} />
                      </button>
                    </div>
                  </div>
                )}
              </div>
            );
          })
        )}
      </div>

      {activeArtistId ? (
        <div className="cv2-exp-section">
          <div className="cv2-exp-header">
            <span>
              <Sparkles size={13} /> 实验列表 ({activeArtistExps.length})
            </span>
            <button
              className="cv2-icon-btn xs"
              onClick={() => setCreatingExp((prev) => !prev)}
              title="新建对比实验"
              type="button"
            >
              <FolderPlus size={13} />
            </button>
          </div>

          {creatingExp ? (
            <div className="cv2-inline-form">
              <input
                autoFocus
                className="cv2-input"
                onChange={(e) => setNewExpName(e.target.value)}
                onKeyDown={(e) => {
                  if (e.key === "Enter") void submitNewExperiment();
                  if (e.key === "Escape") setCreatingExp(false);
                }}
                placeholder="实验名称（如 CFG 扫描）"
                value={newExpName}
              />
              <button className="cv2-btn primary compact" onClick={() => void submitNewExperiment()} type="button">
                新建
              </button>
            </div>
          ) : null}

          <div className="cv2-exp-list">
            {activeArtistExps.map((exp) => {
              const active = exp.id === activeExperimentId;
              const reviewed = reviewedIds.has(exp.id);
              const reviewAction = reviewed ? "取消已审" : "标记为已审";
              return (
                <div
                  className={`cv2-exp-item ${active ? "active" : ""}`}
                  key={exp.id}
                  onClick={() => onSelectExperiment(exp.id)}
                >
                  <div className="cv2-exp-main">
                    <span className="cv2-exp-name" title={exp.name}>
                      {exp.name}
                    </span>
                    <div className="cv2-exp-meta">
                      {exp.experimentTags && (
                        <div className="cv2-exp-tags" aria-label="实验标签">
                          {exp.experimentTags.map((tag) => (
                            <span className={`cv2-badge ${tag}`} key={tag}>{experimentTagLabels[tag]}</span>
                          ))}
                          {!exp.experimentTags.length && (
                            <span className="cv2-badge muted">{exp.caseCount ? "无差异" : "待配置"}</span>
                          )}
                        </div>
                      )}
                      <button
                        type="button"
                        className="cv2-exp-review"
                        aria-pressed={reviewed}
                        aria-label={`${reviewAction} · ${exp.name}`}
                        title={reviewed ? "取消已审，移回未审列表" : "标记为已审，排到未审实验下方"}
                        disabled={savingReview !== null}
                        onClick={async (event) => {
                          event.stopPropagation();
                          setSavingReview(exp.id);
                          try {
                            await onReviewExperiment(exp.id, !reviewed);
                          } finally {
                            setSavingReview(null);
                          }
                        }}
                      >
                        {reviewed ? <CircleCheck size={13} /> : <Circle size={13} />}
                        {savingReview === exp.id ? "保存中" : reviewed ? "已审" : "未审"}
                      </button>
                    </div>
                    <span className="cv2-exp-sub">
                      {exp.caseCount}图 × {exp.variantCount}变体 · 已出 {exp.succeededCount}/{exp.runnableCount}
                    </span>
                  </div>
                  <button
                    className="cv2-icon-btn xs danger"
                    onClick={(e) => {
                      e.stopPropagation();
                      if (window.confirm(`确定删除实验「${exp.name}」？`)) {
                        void onDeleteExperiment(exp.id);
                      }
                    }}
                    title="删除实验"
                    type="button"
                  >
                    <Trash2 size={12} />
                  </button>
                </div>
              );
            })}
          </div>
        </div>
      ) : null}
    </aside>
  );
}
