import { Sparkles, X } from "lucide-react";
import { useEffect, useMemo, useState } from "react";

import type { ImageRecord } from "./api";
import { sourceImageUrl } from "./api";
import { analyzeCommonality, diffAgainst, rankComparisonImages, type Commonality, type ImageProfile, type TagDiff, type TagStat, type TagTiers } from "./commonality";
import { useTranslations } from "./translations";

const RECOMMEND = 3;
const FEW_PREVIEW = 24;
const LIST_LIMIT = 12;

type CommonalityPanelProps = {
  workspaceId: string;
  images: ImageRecord[];
  selectedId: string | null;
  translateOn: boolean;
  onSelect: (id: string) => void;
  comparison: {
    targetId: string | null;
    picking: boolean;
    onPick: () => void;
    onTarget: (id: string | null) => void;
  };
};

/** 与网格分别滚动的底部抽屉；关闭时结束分析，网格仍保留当前位置。 */
export function CommonalityPanel({ open, loading, count, onClose, ...props }: CommonalityPanelProps & {
  open: boolean; loading: boolean; count: number; onClose: () => void;
}) {
  if (!open) return null;
  return (
    <section className="sl-common" aria-label="共性分析" id="sl-common-drawer">
      <header className="sl-common-head">
        <Sparkles size={14} aria-hidden="true" /><strong>共性分析</strong>
        <span className="sl-muted">当前筛选的 {count} 张</span>
        <button aria-label="关闭共性分析" className="sl-icon-btn" onClick={onClose} type="button"><X size={16} /></button>
      </header>
      <div className="sl-common-scroll">
        {loading ? <p className="sl-muted" role="status">正在读取图片记录…</p> : <CommonalityAnalysis {...props} />}
      </div>
    </section>
  );
}

const PAGE_SIZE = 40;

function CommonalityAnalysis(props: CommonalityPanelProps) {
  const { images } = props;
  const local = useMemo(() => images.length <= 128 ? analyzeCommonality(images) : null, [images]);
  const [job, setJob] = useState<{ images: ImageRecord[]; result?: Commonality; failed?: boolean }>();
  const [attempt, setAttempt] = useState(0);
  useEffect(() => {
    if (local) return;
    let worker: Worker | undefined;
    try {
      worker = new Worker(new URL("./commonality.worker.ts", import.meta.url), { type: "module" });
      worker.onmessage = (event: MessageEvent<Commonality>) => {
        setJob({ images, result: event.data });
        worker?.terminate();
      };
      worker.onerror = () => { setJob({ images, failed: true }); worker?.terminate(); };
      worker.postMessage(images);
    } catch {
      setJob({ images, failed: true });
    }
    return () => worker?.terminate();
  }, [images, local, attempt]);
  const current = job?.images === images ? job : undefined;
  const result = local ?? current?.result;
  if (result) return <CommonalityResults {...props} result={result} />;
  if (current?.failed) return <p role="alert">共性分析失败。 <button type="button" onClick={() => {
    setJob(undefined); setAttempt((n) => n + 1);
  }}>重试</button></p>;
  return <p className="sl-muted" role="status">正在分析 {images.length} 张图片…</p>;
}

function CommonalityResults({ workspaceId, result, selectedId, translateOn, onSelect, comparison }: CommonalityPanelProps & { result: Commonality }) {
  const [page, setPage] = useState(0);
  useEffect(() => setPage(0), [result]);
  const tags = useMemo(
    () => [...result.prompt.all, ...result.prompt.most, ...result.prompt.few, ...result.character.all, ...result.character.most].map((stat) => stat.tag),
    [result],
  );
  const { lookup } = useTranslations(tags, translateOn);
  const usable = useMemo(() => result.profiles.map((profile) => profile.image), [result]);

  if (result.count < 2) {
    return <p className="sl-muted">至少要有两张带元数据的图才能比较；可以在左栏换个分组或清除筛选。</p>;
  }

  const pages = Math.ceil(result.profiles.length / PAGE_SIZE);
  const currentPage = Math.min(page, pages - 1);
  const recommended = result.profiles.slice(0, RECOMMEND);
  const focused = usable.find((image) => image.id === selectedId) ?? null;
  return (
    <div className="sl-common-body">
      <p className="sl-muted">{result.count} 张带元数据 · 共有 {result.prompt.all.length} 个 tag · 参数不一致 {result.params.filter((item) => !item.consistent).length} 项</p>
      {focused ? (
        <FocusDiff key={focused.id} comparison={comparison} image={focused} images={usable} lookup={lookup} onSelect={onSelect} workspaceId={workspaceId} />
      ) : (
        <p className="sl-hint">在上面选中一张图，这里会列出它和其他图的差异。</p>
      )}
      <div className="sl-common-block">
        <h3>推荐作为基准</h3>
        <p className="sl-muted">和其他图的提示词重合度最高、参数和多数一致的图，划分出的画风最有代表性。点图片选中它，再在右栏新建配方。</p>
        <div className="sl-common-recommend">
          {recommended.map((profile, index) => (
            <button
              className={`sl-common-pick ${profile.image.id === selectedId ? "on" : ""}`}
              key={profile.image.id}
              onClick={() => onSelect(profile.image.id)}
              type="button"
            >
              <img alt="" loading="lazy" src={sourceImageUrl(workspaceId, profile.image.id, 240)} />
              <span className="sl-common-pick-text">
                <strong>
                  {index === 0 ? "首选" : `备选 ${index}`} · 重合 {Math.round(profile.overlap * 100)}%
                </strong>
                <span className="sl-muted">{profileReason(profile)}</span>
              </span>
            </button>
          ))}
        </div>
      </div>

      <TierBlock lookup={lookup} title="提示词" tiers={result.prompt} total={result.count} />
      {result.character.all.length + result.character.most.length + result.character.few.length ? (
        <TierBlock lookup={lookup} title="角色提示词" tiers={result.character} total={result.count} />
      ) : null}

      <div className="sl-common-block">
        <h3>参数</h3>
        <table className="sl-common-params">
          <tbody>
            {result.params.map((param) => (
              <tr className={param.consistent ? "" : "diff"} key={param.key}>
                <th>{param.label}</th>
                <td>
                  {param.consistent ? (
                    <span className="sl-common-value" title={param.majority}>
                      {param.majority}
                    </span>
                  ) : (
                    param.values.map((item) => (
                      <span className="sl-common-value" key={item.value} title={item.value}>
                        {item.value}
                        <span className="sl-count">×{item.count}</span>
                      </span>
                    ))
                  )}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>

      <div className="sl-common-block">
        <h3>逐张差异</h3>
        <table className="sl-common-images">
          <thead>
            <tr>
              <th>图</th>
              <th>重合</th>
              <th>缺少多数图都有的</th>
              <th>只有这张有的</th>
              <th>参数和多数不同</th>
            </tr>
          </thead>
          <tbody>
            {result.profiles.slice(currentPage * PAGE_SIZE, (currentPage + 1) * PAGE_SIZE).map((profile) => (
              <tr
                className={profile.image.id === selectedId ? "on" : ""}
                key={profile.image.id}
                onClick={() => onSelect(profile.image.id)}
              >
                <td>
                  <img alt="" loading="lazy" src={sourceImageUrl(workspaceId, profile.image.id, 120)} />
                </td>
                <td className="num">{Math.round(profile.overlap * 100)}%</td>
                <td>
                  <TagList tags={profile.missing} tone="missing" />
                </td>
                <td>
                  <TagList tags={profile.unique} tone="unique" />
                </td>
                <td>
                  {profile.deviations.length ? (
                    profile.deviations.map((item) => (
                      <span className="sl-common-dev" key={item.label} title={`多数是 ${item.majority}`}>
                        {item.label} {item.value}
                      </span>
                    ))
                  ) : (
                    <span className="sl-muted">一致</span>
                  )}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
        {pages > 1 && <nav aria-label="逐张差异分页">
          <button disabled={currentPage === 0} onClick={() => setPage(currentPage - 1)} type="button">上一页</button>
          <span> {currentPage + 1} / {pages} </span>
          <button disabled={currentPage + 1 === pages} onClick={() => setPage(currentPage + 1)} type="button">下一页</button>
        </nav>}
      </div>
    </div>
  );
}

function profileReason(profile: ImageProfile): string {
  const parts = [];
  parts.push(profile.missing.length ? `缺 ${profile.missing.length} 个常见 tag` : "常见 tag 都有");
  parts.push(profile.deviations.length ? `${profile.deviations.length} 项参数和多数不同` : "参数和多数一致");
  return parts.join("，");
}

function TierBlock({
  title,
  tiers,
  total,
  lookup,
}: {
  title: string;
  tiers: TagTiers;
  total: number;
  lookup: (text: string) => string | undefined;
}) {
  const [showFew, setShowFew] = useState(false);
  const few = showFew ? tiers.few : tiers.few.slice(0, FEW_PREVIEW);
  return (
    <div className="sl-common-block">
      <h3>{title}</h3>
      <TierRow label="全部共有" lookup={lookup} stats={tiers.all} total={total} tone="all" />
      <TierRow label="多数有（≥ 一半）" lookup={lookup} stats={tiers.most} total={total} tone="most" />
      <TierRow label="少数有" lookup={lookup} stats={few} total={total} tone="few" />
      {tiers.few.length > FEW_PREVIEW ? (
        <button className="sl-link-btn" onClick={() => setShowFew(!showFew)} type="button">
          {showFew ? "收起" : `还有 ${tiers.few.length - FEW_PREVIEW} 个`}
        </button>
      ) : null}
    </div>
  );
}

function TierRow({
  label,
  stats,
  total,
  tone,
  lookup,
}: {
  label: string;
  stats: TagStat[];
  total: number;
  tone: "all" | "most" | "few";
  lookup: (text: string) => string | undefined;
}) {
  if (!stats.length) return null;
  return (
    <div className="sl-common-tier">
      <span className="sl-common-tier-label">
        {label} <span className="sl-count">{stats.length}</span>
      </span>
      <div className="sl-common-tags">
        {stats.map((stat) => {
          const weights = [...stat.weights.keys()];
          const mixed = weights.length > 1;
          const zh = lookup(stat.tag);
          return (
            <span
              className={`sl-common-tag tier-${tone} ${mixed ? "mixed" : ""}`}
              key={stat.tag}
              title={[
                `${stat.count}/${total} 张`,
                mixed ? `权重不一：${[...stat.weights.entries()].map(([weight, count]) => `${weight}×${count}`).join("，")}` : null,
              ]
                .filter(Boolean)
                .join("\n")}
            >
              {weights.length === 1 && weights[0] !== "1" ? <span className="sl-common-weight">{weights[0]}</span> : null}
              {stat.tag}
              {tone !== "all" ? <span className="sl-common-frac">{stat.count}/{total}</span> : null}
              {mixed ? <span className="sl-common-weight">权重不一</span> : null}
              {zh ? <span className="sl-chip-zh">{zh}</span> : null}
            </span>
          );
        })}
      </div>
    </div>
  );
}

function TagList({ tags, tone }: { tags: string[]; tone: "missing" | "unique" }) {
  if (!tags.length) return <span className="sl-muted">—</span>;
  return (
    <span className={`sl-common-list ${tone}`} title={tags.join(", ")}>
      {tags.slice(0, LIST_LIMIT).join(", ")}
      {tags.length > LIST_LIMIT ? ` 等 ${tags.length} 个` : ""}
    </span>
  );
}

/** 选中的图和其他图比：默认和"多数"比，也可以挑一张一对一比。 */
function FocusDiff({
  comparison,
  image,
  images,
  workspaceId,
  lookup,
  onSelect,
}: {
  comparison: CommonalityPanelProps["comparison"];
  image: ImageRecord;
  images: ImageRecord[];
  workspaceId: string;
  lookup: (text: string) => string | undefined;
  onSelect: (id: string) => void;
}) {
  const { targetId, onTarget, onPick, picking } = comparison;
  const others = useMemo(() => images.filter((item) => item.id !== image.id), [images, image.id]);
  const ranked = useMemo(() => rankComparisonImages(image, images), [image, images]);
  const match = ranked.find((candidate) => candidate.image.id === targetId);
  const against = match?.image ?? null;
  const diff = useMemo(() => diffAgainst(image, against ? [against] : others), [image, against, others]);
  const single = Boolean(against);
  const empty =
    !diff.params.length &&
    [diff.prompt, diff.character].every((item) => !item.added.length && !item.missing.length && !item.weights.length);

  return (
    <div className="sl-common-block sl-common-focus">
      <h3>选中的图和{single ? "另一张" : `其他 ${others.length} 张的多数`}比</h3>
      <div className="sl-compare-pick-tools">
        <button aria-pressed={picking} className="sl-ghost" onClick={onPick} type="button">
          {picking ? "取消选对比图" : "从上方选对比图"}
        </button>
        <span className="sl-muted" title={against?.rel_path}>
          {match ? `对比图 ${match.image.rel_path.split(/[\\/]/).pop()} · ${match.changes} 项差异` : "候选图按差异从少到多排列"}
        </span>
      </div>
      <div className="sl-common-targets">
        <span className="sl-common-target mine" title="选中的图">
          <img alt="选中的图" src={sourceImageUrl(workspaceId, image.id, 160)} />
        </span>
        <span className="sl-muted">对比</span>
        <button className={`sl-common-target-all ${single ? "" : "on"}`} onClick={() => onTarget(null)} type="button">
          多数
        </button>
        {ranked.map(({ image: other, changes }) => (
          <button
            aria-label={`和 ${other.rel_path} 比`}
            aria-pressed={other.id === targetId}
            className={`sl-common-target ${other.id === targetId ? "on" : ""}`}
            key={other.id}
            onClick={() => onTarget(other.id)}
            onDoubleClick={() => onSelect(other.id)}
            title={`${other.rel_path} · ${changes} 项差异
单击对比，双击改为选中它`}
            type="button"
          >
            <img alt="" loading="lazy" src={sourceImageUrl(workspaceId, other.id, 120)} />
          </button>
        ))}
      </div>
      {empty ? <p className="sl-muted">提示词和参数完全一致（不比尺寸）。</p> : null}
      <DiffRows diff={diff.prompt} lookup={lookup} single={single} title="提示词" />
      <DiffRows diff={diff.character} lookup={lookup} single={single} title="角色提示词" />
      {diff.params.length ? (
        <div className="sl-common-diff-row">
          <span className="sl-common-tier-label">参数</span>
          <div className="sl-common-tags">
            {diff.params.map((item) => (
              <span className="sl-common-dev" key={item.label} title={`${item.mine} → ${single ? "对比图" : "多数"} ${item.theirs}`}>
                {item.label} {item.mine} → {item.theirs}
              </span>
            ))}
          </div>
        </div>
      ) : null}
    </div>
  );
}

function DiffRows({
  title,
  diff,
  single,
  lookup,
}: {
  title: string;
  diff: TagDiff;
  single: boolean;
  lookup: (text: string) => string | undefined;
}) {
  const rows: Array<[string, string[], "added" | "missing"]> = [
    [single ? `${title} · 只有选中的有` : `${title} · 多出（其他图大多没有）`, diff.added, "added"],
    [single ? `${title} · 只有对比图有` : `${title} · 缺少（其他图大多有）`, diff.missing, "missing"],
  ];
  return (
    <>
      {rows.map(([label, tags, tone]) =>
        tags.length ? (
          <div className="sl-common-diff-row" key={tone}>
            <span className="sl-common-tier-label">
              {label} <span className="sl-count">{tags.length}</span>
            </span>
            <div className="sl-common-tags">
              {tags.map((tag) => (
                <span className={`sl-common-tag diff-${tone}`} key={tag}>
                  {tone === "added" ? "+ " : "− "}
                  {tag}
                  {lookup(tag) ? <span className="sl-chip-zh">{lookup(tag)}</span> : null}
                </span>
              ))}
            </div>
          </div>
        ) : null,
      )}
      {diff.weights.length ? (
        <div className="sl-common-diff-row">
          <span className="sl-common-tier-label">
            {title} · 权重不同 <span className="sl-count">{diff.weights.length}</span>
          </span>
          <div className="sl-common-tags">
            {diff.weights.map((item) => (
              <span className="sl-common-tag mixed" key={item.tag}>
                {item.tag}
                <span className="sl-common-weight">
                  {item.mine} → {item.theirs}
                </span>
              </span>
            ))}
          </div>
        </div>
      ) : null}
    </>
  );
}
