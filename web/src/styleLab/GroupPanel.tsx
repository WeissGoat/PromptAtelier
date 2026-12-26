import { FlaskConical, GitCompareArrows, LoaderCircle } from "lucide-react";

import { sourceImageUrl, type Analysis, type CustomGroups, type ImageCard, type RecipeSummary } from "./api";
import { canTestRecipe, EMPTY_CUSTOM_GROUPS, preparationLabels, recipesInGroup, UNGROUPED } from "./customGroups";
import { modelLabel, vibeLabel } from "./format";
import { MarkableRow, styleGroupKey, useItemMarks } from "./ItemMarks";

/** 分组方式：画风（自动分析出的画风家族），或者按投稿、按月份（作者投稿文件夹才有）。 */
export type GroupMode = "custom" | "style" | "post" | "month";

/** 按投稿或月份分出的一组图；id 带上方式前缀（post: / month:），和画风分组的 id 区分开。 */
export type ImageBucket = { id: string; name: string; sub: string; imageIds: string[]; posts: number };

const GROUP_MODES: Array<[GroupMode, string]> = [
  ["custom", "自定义"],
  ["style", "自动画风"],
  ["post", "投稿"],
  ["month", "月份"],
];

type GroupPanelProps = {
  analysis: Analysis | null;
  llmAvailable: boolean;
  analyzing: { done: number; total: number } | null;
  mode: GroupMode;
  /** 投稿 / 月份分组；空数组表示不是投稿文件夹，不显示切换。 */
  postBuckets: ImageBucket[];
  monthBuckets: ImageBucket[];
  selectedGroup: string | null;
  recipes: RecipeSummary[];
  onChangeMode: (mode: GroupMode) => void;
  onSelectGroup: (id: string | null) => void;
  onSelectRepresentative: (imageId: string) => void;
  onOpenRecipe: (id: string) => void;
  /** 打开配方对比（两个以上配方时显示）。 */
  onCompareRecipes?: () => void;
  customGroups?: CustomGroups;
  onManageGroups?: () => void;
  onCopyAutoGroup?: () => void;
  onTestGroup?: (recipeIds: string[]) => void;
  workspaceId?: string;
};

function vibeText(vibe: string): string {
  if (vibe === "no_vibe") return "无 vibe";
  if (vibe === "missing") return "缺 vibe 图";
  return vibeLabel(vibe.replace(/^vibe_/, "").split("_").join("+"));
}

function dateRange(from: string | null, to: string | null): string {
  if (!from) return "";
  return from === to ? from : `${from} → ${to}`;
}

/** 左栏：分组（画风家族 → 稳定变体 / vibe / 模型，按投稿计数；或按投稿、按月份）和配方列表。 */
export function GroupPanel({
  analysis,
  llmAvailable,
  analyzing,
  mode,
  postBuckets,
  monthBuckets,
  selectedGroup,
  recipes,
  onChangeMode,
  onSelectGroup,
  onSelectRepresentative,
  onOpenRecipe,
  onCompareRecipes,
  customGroups = EMPTY_CUSTOM_GROUPS,
  onManageGroups,
  onCopyAutoGroup,
  onTestGroup,
  workspaceId,
}: GroupPanelProps) {
  const marks = useItemMarks(workspaceId);
  const groups = analysis?.groups ?? [];
  const hasPosts = postBuckets.length > 0;
  const shown: GroupMode = !hasPosts && (mode === "post" || mode === "month") ? "style" : mode;
  const buckets = shown === "post" ? postBuckets : monthBuckets;
  const selectedCustom = customGroups.groups.find((group) => group.id === selectedGroup);
  const representativeId = selectedCustom?.representative_image_id;
  const visibleRecipes = shown === "custom" && selectedGroup
    ? recipesInGroup(recipes, customGroups, selectedGroup) : recipes;
  const testableRecipes = visibleRecipes.filter(canTestRecipe);
  return (
    <section className="sl-groups">
      <div className="sl-groups-head">
        <h3>分组</h3>
        {analyzing ? (
          <span className="sl-muted" title="翻译和 tag 分类在后台进行，分组会逐步变准">
            <LoaderCircle className="sl-spin" size={12} /> 分析 {analyzing.done}/{analyzing.total}
          </span>
        ) : analysis ? (
          <span className="sl-muted" title="已分类的 tag / 全部 tag">
            {analysis.classified}/{analysis.total_tags} tag
          </span>
        ) : null}
      </div>
      {(
        <div className="sl-segmented small sl-group-modes" role="radiogroup" aria-label="分组方式">
          {GROUP_MODES.filter(([key]) => hasPosts || key === "custom" || key === "style").map(([key, label]) => (
            <button
              aria-checked={shown === key}
              className={shown === key ? "on" : ""}
              key={key}
              onClick={() => onChangeMode(key)}
              role="radio"
              type="button"
            >
              {label}
            </button>
          ))}
        </div>
      )}
      {marks?.failed && <p className="sl-hint warn" role="alert">浏览器无法保存标记，离开列表后更改会丢失。</p>}
      {shown === "style" && !llmAvailable ? <p className="sl-hint">没有配置 LLM，只能按规则识别画师（artist: 前缀）。</p> : null}
      <button className={`sl-group-row ${selectedGroup === null ? "on" : ""}`} onClick={() => onSelectGroup(null)} type="button">
        <span>全部图片</span>
      </button>
      {shown === "custom" ? <>
        <button className="sl-link-btn" onClick={onManageGroups} type="button">管理自定义分组</button>
        {!customGroups.groups.length ? <p className="sl-hint">尚未建立自定义分组。可手动建立，或让 Agent 分析并建立配方；准备阶段不会出图。</p> : null}
        {customGroups.groups.filter((group) => !group.parent_id).flatMap((parent) => [parent,
          ...customGroups.groups.filter((group) => group.parent_id === parent.id)]).map((group) => <MarkableRow
          className={`sl-group-row custom ${group.parent_id ? "child" : "main"} ${selectedGroup === group.id ? "on" : ""}`}
          key={group.id}
          marks={marks}
          itemKey={group.id}
          label={`分组「${group.name}」`}
          onClick={() => onSelectGroup(group.id)}
          title={[group.name, group.reason].filter(Boolean).join("\n")}>
          <span className="sl-group-custom-text">
            <span className="sl-group-custom-name">{group.name}{group.locked ? " 🔒" : ""}</span>
            <span className="sl-group-meta">{group.post_count} 投稿 / {group.image_count} 图</span>
            {group.date_from && group.date_from === group.date_to ? (
              <span className="sl-group-meta">投稿日期 {group.date_from}</span>
            ) : (
              <>
                {group.date_to && <span className="sl-group-meta">最新投稿 {group.date_to}</span>}
                {group.date_from && <span className="sl-group-meta">最初投稿 {group.date_from}</span>}
                {!group.date_from && !group.date_to && <span className="sl-group-meta">暂无投稿日期</span>}
              </>
            )}
          </span>
        </MarkableRow>)}
        <button className={`sl-group-row ${selectedGroup === UNGROUPED ? "on" : ""}`} onClick={() => onSelectGroup(UNGROUPED)} type="button">
          <span className="sl-group-name">未分组</span>
          <span className="sl-count">{customGroups.ungrouped_image_ids.length}</span>
        </button>
        {selectedCustom ? <div className="sl-custom-detail">
          <p>{selectedCustom.updated_by === "agent" ? "Agent 分析" : "人工整理"} · 证据{({ strong: "充分", limited: "有限", review: "待判断" } as const)[selectedCustom.evidence_strength]} · {selectedCustom.evidence_image_ids.length} 张证据图</p>
          {workspaceId && representativeId && (
            <button aria-label={`在图库中选中「${selectedCustom.name}」的代表图`} className="sl-representative"
              onClick={() => onSelectRepresentative(representativeId)} title="在图库中选中代表图" type="button">
              <img alt="代表图" src={sourceImageUrl(workspaceId, representativeId, 160)} />
            </button>
          )}
          <p>{selectedCustom.post_count} 投稿 · {(selectedCustom.post_share * 100).toFixed(1)}% · {selectedCustom.usable_count} 张可用源图</p>
          <p>{dateRange(selectedCustom.date_from, selectedCustom.date_to)}</p>
          {selectedCustom.reason ? <p>{selectedCustom.reason}</p> : null}
          {selectedCustom.notes ? <p>{selectedCustom.notes}</p> : null}
          <button disabled={!testableRecipes.length} onClick={() => onTestGroup?.(testableRecipes.map((recipe) => recipe.id))} type="button">测试此组配方</button>
        </div> : null}
      </> : null}
      {shown === "post" || shown === "month" ? (
        <div className="sl-bucket-list">
          {buckets.map((bucket) => (
            <MarkableRow
              className={`sl-group-row bucket ${selectedGroup === bucket.id ? "on" : ""}`}
              key={bucket.id}
              marks={marks}
              itemKey={bucket.id}
              label={`分组「${bucket.name}」`}
              onClick={() => onSelectGroup(bucket.id)}
              title={[bucket.name, bucket.sub].filter(Boolean).join("\n")}
            >
              <span className="sl-bucket-text">
                <span className="sl-group-name">{bucket.name}</span>
                {bucket.sub ? <span className="sl-group-dates">{bucket.sub}</span> : null}
              </span>
              <span className="sl-count" title={`${bucket.imageIds.length} 张`}>
                {bucket.imageIds.length}
              </span>
            </MarkableRow>
          ))}
        </div>
      ) : null}
      {(shown === "style" ? groups : []).map((group) => (
        <div className="sl-group" key={group.id}>
          <MarkableRow
            className={`sl-group-row main ${selectedGroup === group.id ? "on" : ""}`}
            marks={marks}
            itemKey={styleGroupKey(group)}
            label={`分组「${group.name}」`}
            onClick={() => onSelectGroup(group.id)}
            title={group.signature.map((item) => `${item.tag}（${item.posts}）`).join("\n")}
          >
            <span className="sl-group-name">{group.name}</span>
            <span className="sl-count">{group.post_count}</span>
          </MarkableRow>
          <span className="sl-group-dates">{dateRange(group.date_from, group.date_to)}</span>
          {group.children.length > 1 || group.children[0]?.variant ? (
            group.children.map((child) => {
              const name = [child.variant, vibeText(child.vibe), modelLabel(child.model)].filter(Boolean).join(" · ");
              return (
                <MarkableRow
                  className={`sl-group-row child ${selectedGroup === child.id ? "on" : ""}`}
                  key={child.id}
                  marks={marks}
                  itemKey={styleGroupKey(child)}
                  label={`分组「${group.name} · ${name}」`}
                  onClick={() => onSelectGroup(child.id)}
                  title={name}
                >
                  <span className="sl-group-name">{name}</span>
                  <span className="sl-count">{child.post_count}</span>
                </MarkableRow>
              );
            })
          ) : group.children[0] ? (
            <span className="sl-group-dates">
              {vibeText(group.children[0].vibe)} · {modelLabel(group.children[0].model)}
            </span>
          ) : null}
        </div>
      ))}
      {shown === "style" && selectedGroup && onCopyAutoGroup ? <button onClick={onCopyAutoGroup} type="button">将此自动组复制为自定义组</button> : null}

      <div className="sl-groups-head">
        <h3>配方</h3>
        <span className="sl-muted">{visibleRecipes.length}</span>
        {onCompareRecipes && recipes.length > 1 ? (
          <button className="sl-link-btn" onClick={onCompareRecipes} title="两个配方逐区对比 tag 和参数" type="button">
            <GitCompareArrows size={13} aria-hidden="true" />
            对比
          </button>
        ) : null}
      </div>
      {visibleRecipes.length === 0 ? <p className="sl-hint">选一张图，在右侧点“从这张图新建配方”。</p> : null}
      {visibleRecipes.map((recipe) => (
        <MarkableRow className="sl-recipe-link" key={recipe.id} marks={marks} itemKey={`recipe:${recipe.id}`}
          label={`配方「${recipe.name}」`} onClick={() => onOpenRecipe(recipe.id)} title={recipe.name}>
          <FlaskConical size={13} aria-hidden="true" />
          <span>{recipe.name}</span>
          <span className="sl-count" title={recipe.preparation?.reason || recipe.preparation?.warnings?.join(" ")}>{recipe.test_summary?.status === "succeeded" ? "已测试" : recipe.test_summary?.status === "running" || recipe.test_summary?.status === "queued" ? "测试中"
            : recipe.test_summary?.status === "partial" || recipe.test_summary?.status === "failed" ? "测试需检查"
            : recipe.test_summary?.status === "stale" ? "配方已改，需重测"
            : recipe.preparation ? preparationLabels[recipe.preparation.status] : recipe.stage === "split" ? "待划分" : `v${recipe.version}`}</span>
        </MarkableRow>
      ))}
    </section>
  );
}

/** 按投稿分组，顺序和图片网格一致；没有投稿信息（散图、拖进来的图片组）时返回空数组。 */
export function postBuckets(images: ImageCard[]): ImageBucket[] {
  if (!images.some((image) => image.post)) return [];
  const buckets = new Map<string, ImageBucket>();
  for (const image of images) {
    const key = image.post?.dir_name ?? "";
    let bucket = buckets.get(key);
    if (!bucket) {
      bucket = {
        id: `post:${key}`,
        name: image.post ? image.post.title || image.post.dir_name : "散图",
        sub: [image.post?.date, image.post?.post_id].filter(Boolean).join(" · "),
        imageIds: [],
        posts: 1,
      };
      buckets.set(key, bucket);
    }
    bucket.imageIds.push(image.id);
  }
  return [...buckets.values()];
}

/** 按投稿日期的月份分组，从早到晚；没有日期的放最后。 */
export function monthBuckets(images: ImageCard[]): ImageBucket[] {
  if (!images.some((image) => image.post)) return [];
  const buckets = new Map<string, ImageBucket & { dirs: Set<string> }>();
  for (const image of images) {
    const key = /^\d{4}-\d{2}/.test(image.post?.date ?? "") ? image.post!.date!.slice(0, 7) : "";
    let bucket = buckets.get(key);
    if (!bucket) {
      const [year, month] = key.split("-");
      bucket = { id: `month:${key}`, name: key ? `${year} 年 ${Number(month)} 月` : "没有日期", sub: "", imageIds: [], posts: 0, dirs: new Set() };
      buckets.set(key, bucket);
    }
    bucket.imageIds.push(image.id);
    bucket.dirs.add(image.post?.dir_name ?? image.rel_path);
  }
  return [...buckets.entries()]
    .sort(([a], [b]) => (a && b ? a.localeCompare(b) : a ? -1 : b ? 1 : 0))
    .map(([, { dirs, ...bucket }]) => ({ ...bucket, posts: dirs.size, sub: `${dirs.size} 个投稿` }));
}

/** 选中的分组（画风分组、子分组、投稿或月份）包含的图片 id；null 表示不按分组筛选。 */
export function groupImageIds(analysis: Analysis | null, groupId: string | null, buckets: ImageBucket[] = []): Set<string> | null {
  if (!groupId) return null;
  const bucket = buckets.find((item) => item.id === groupId);
  if (bucket) return new Set(bucket.imageIds);
  if (!analysis) return null;
  for (const group of analysis.groups) {
    if (group.id === groupId) return new Set(group.image_ids);
    const child = group.children.find((item) => item.id === groupId);
    if (child) return new Set(child.image_ids);
  }
  return null;
}

/** 一张图所在的最细分组 id（新建配方时记下来，用于同组词频）。 */
export function groupOfImage(analysis: Analysis | null, imageId: string): string | null {
  for (const group of analysis?.groups ?? []) {
    const child = group.children.find((item) => item.image_ids.includes(imageId));
    if (child) return child.id;
    if (group.image_ids.includes(imageId)) return group.id;
  }
  return null;
}
