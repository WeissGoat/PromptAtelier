import { apiDelete, apiGet, apiPost, apiPut, apiUrl, ApiClientError } from "../api/client";
import type { Seed } from "../generation/seed";

export type { Seed } from "../generation/seed";

export type PostInfo = {
  dir_name: string;
  date: string | null;
  post_id: string | null;
  title: string | null;
};

export type CharCaption = {
  positive: string;
  negative: string;
  centers: Array<{ x: number; y: number }>;
};

export type VibeInfo = {
  count: number;
  hashes: string[];
  strengths: number[];
  information_extracted: number[];
};

export type ImageFlag = "no_metadata" | "inpaint" | "img2img" | "add_original" | "vibe_missing" | "director_ref" | "model_unverified";

export type ImageRecord = {
  id: string;
  path: string;
  rel_path: string;
  size_bytes: number;
  mtime_ns: number;
  post: PostInfo | null;
  /** 文件的像素尺寸；放大过的图比生成时大。 */
  width: number | null;
  height: number | null;
  /** 元数据里生成时的尺寸，重生和配方出图用它。 */
  gen_width?: number | null;
  gen_height?: number | null;
  has_metadata: boolean;
  source_label: string | null;
  model: string | null;
  request_type: string | null;
  prompt: string;
  negative_prompt: string;
  char_captions: CharCaption[];
  seed: Seed | null;
  steps: number | null;
  scale: number | null;
  cfg_rescale: number | null;
  sampler: string | null;
  noise_schedule: string | null;
  vibe: VibeInfo;
  flags: ImageFlag[];
};

export type WorkspaceInfo = {
  id: string;
  name: string;
  kind: "folder" | "files";
  root: string;
  data_dir: string;
  scan_dirs: string[];
  files: string[];
  /** 从工作区移除的图片（原文件没动），旧工作区没有这一项。 */
  excluded?: string[];
  created_at: number;
  last_opened_at: number;
};

export type ScanStats = { total: number; reused: number; read: number; failed: number };

export type ImageCard = Pick<ImageRecord,
  "id" | "path" | "rel_path" | "post" | "model" | "flags" | "vibe" | "seed" | "steps" | "scale" | "sampler" | "has_metadata"
>;

export type WorkspacePayload = {
  workspace: WorkspaceInfo;
  scanned_at: number | null;
  scan?: ScanStats | null;
  analysis_job_id?: string | null;
} & ({ image_view: "cards"; images: ImageCard[] } | { image_view?: "full"; images: ImageRecord[] });

export type ImageDetail = {
  image: ImageRecord;
  raw_parameters: Record<string, unknown>;
  png_text_keys: string[];
};

export type SeedMode = "source" | "random" | "fixed";
export type SizeMode = "source" | "custom" | "random" | "loop";

export type RegenOverrides = Partial<{
  model: string;
  steps: number;
  scale: number;
  cfg_rescale: number;
  sampler: string;
  noise_schedule: string;
}>;

export type RegenSettings = {
  count: number;
  seed_mode: SeedMode;
  seed: Seed | null;
  size_mode: SizeMode;
  width: number | null;
  height: number | null;
  overrides: RegenOverrides;
};

export type ParamDiff = {
  path: string;
  key: string;
  kind: string;
  left: unknown;
  right: unknown;
  expected: boolean;
  note?: string;
};

export type CompareVerdict = "match" | "drift" | "param_diff" | "reference";

export type CompareResult = {
  verdict: CompareVerdict;
  similarity: number | null;
  dhash_distance: number | null;
  param_diff_count: number;
  param_diff_no_resolution_count: number;
  diffs: ParamDiff[];
  error?: string;
};

export type RunItemStatus = "queued" | "running" | "succeeded" | "failed" | "cancelled" | "interrupted";
export type RunStatus = RunItemStatus | "partial";

export type RunItem = {
  index: number;
  seed: Seed;
  status: RunItemStatus;
  image_path?: string;
  error?: string;
  error_detail?: string;
  compare?: CompareResult;
};

export type StyleLabRun = {
  id: string;
  kind: "regenerate" | "recipe";
  recipe?: { id: string; version: number; name: string };
  status: RunStatus;
  created_at: number;
  finished_at: number | null;
  job_id: string | null;
  source: { image_id: string; path: string; rel_path: string } | null;
  settings: RegenSettings;
  expected_diff_keys: string[];
  warnings: string[];
  items: RunItem[];
  error?: string;
};

export type LLMStatus = {
  available: boolean;
  base_url: string | null;
  models: Record<string, string | null>;
};

const base = "/style-lab";

export function listWorkspaces(): Promise<{ workspaces: WorkspaceInfo[] }> {
  return apiGet(`${base}/workspaces`);
}

export function openFolder(root: string): Promise<WorkspacePayload> {
  return apiPost(`${base}/workspaces?compact=true`, { root });
}

export function createImageGroup(files: string[], name?: string): Promise<WorkspacePayload> {
  return apiPost(`${base}/workspaces?compact=true`, { files, name });
}

export function getWorkspace(id: string): Promise<WorkspacePayload> {
  return apiGet(`${base}/workspaces/${encodeURIComponent(id)}?compact=true`);
}

export async function getWorkspaceRecords(id: string): Promise<ImageRecord[]> {
  const data = await apiGet<{ images: ImageRecord[] }>(`${base}/workspaces/${encodeURIComponent(id)}`);
  return data.images;
}

export function getWorkspacePrompts(id: string): Promise<Record<string, string>> {
  return apiGet(`${base}/workspaces/${encodeURIComponent(id)}/prompts`);
}

export async function getSelectedRecord(workspaceId: string, imageId: string): Promise<ImageRecord> {
  const url = `${base}/workspaces/${encodeURIComponent(workspaceId)}/images/${encodeURIComponent(imageId)}?raw=false`;
  return (await apiGet<{ image: ImageRecord }>(url)).image;
}

export function renameWorkspace(id: string, name: string): Promise<{ workspace: WorkspaceInfo }> {
  return apiPut(`${base}/workspaces/${encodeURIComponent(id)}/name`, { name });
}

/** 图片组的数据移到 runtime 的 trash/（trash 是移去的位置）；文件夹工作区只从列表去掉。 */
export function deleteWorkspace(id: string): Promise<{ removed: string; kind: WorkspaceInfo["kind"]; trash: string | null }> {
  return apiDelete(`${base}/workspaces/${encodeURIComponent(id)}`);
}

export function rescanWorkspace(id: string): Promise<WorkspacePayload> {
  return apiPost(`${base}/workspaces/${encodeURIComponent(id)}/scan?compact=true`, {});
}

/** 从工作区移除图片：拖进来的副本会删掉，文件夹里的原图只是不再显示。 */
export function removeImages(id: string, imageIds: string[]): Promise<WorkspacePayload & { removed: number }> {
  return apiPost(`${base}/workspaces/${encodeURIComponent(id)}/images/remove?compact=true`, { image_ids: imageIds });
}

export function restoreImages(id: string): Promise<WorkspacePayload> {
  return apiPost(`${base}/workspaces/${encodeURIComponent(id)}/images/restore?compact=true`, {});
}

export async function uploadImages(id: string, files: File[]): Promise<WorkspacePayload> {
  const form = new FormData();
  for (const file of files) {
    form.append("files", file, file.name);
  }
  const response = await fetch(apiUrl(`${base}/workspaces/${encodeURIComponent(id)}/upload?compact=true`), {
    method: "POST",
    body: form,
  });
  if (!response.ok) {
    const text = await response.text();
    let message = text || response.statusText;
    try {
      message = (JSON.parse(text) as { error?: { message?: string } }).error?.message ?? message;
    } catch {
      // 保留原始文本。
    }
    throw new ApiClientError(message, { status: response.status });
  }
  return response.json() as Promise<WorkspacePayload>;
}

export function getImageDetail(workspaceId: string, imageId: string): Promise<ImageDetail> {
  return apiGet(`${base}/workspaces/${encodeURIComponent(workspaceId)}/images/${encodeURIComponent(imageId)}`);
}

export function sourceImageUrl(workspaceId: string, imageId: string, size = 0): string {
  const params = new URLSearchParams({ image_id: imageId, size: String(size) });
  return apiUrl(`${base}/workspaces/${encodeURIComponent(workspaceId)}/file?${params}`);
}

export function runImageUrl(workspaceId: string, path: string, size = 0): string {
  const params = new URLSearchParams({ path, size: String(size) });
  return apiUrl(`${base}/workspaces/${encodeURIComponent(workspaceId)}/file?${params}`);
}

/** 原图按 image_id，出图结果按 path。 */
export type WorkspaceFileRef = { imageId: string } | { path: string };

export function workspaceFileUrl(workspaceId: string, file: WorkspaceFileRef, size = 0): string {
  return "imageId" in file ? sourceImageUrl(workspaceId, file.imageId, size) : runImageUrl(workspaceId, file.path, size);
}

export type WorkspaceFileInfo = { path: string; size_bytes: number; modified_at: number };

export function getFileInfo(workspaceId: string, file: WorkspaceFileRef): Promise<WorkspaceFileInfo> {
  const params = new URLSearchParams("imageId" in file ? { image_id: file.imageId } : { path: file.path });
  return apiGet(`${base}/workspaces/${encodeURIComponent(workspaceId)}/file-info?${params}`);
}

/** 在资源管理器里打开文件所在文件夹并选中它。 */
export function revealFile(workspaceId: string, file: WorkspaceFileRef): Promise<{ path: string }> {
  const body = "imageId" in file ? { image_id: file.imageId } : { path: file.path };
  return apiPost(`${base}/workspaces/${encodeURIComponent(workspaceId)}/reveal`, body);
}

export function startRegenerate(
  workspaceId: string,
  imageId: string,
  settings: RegenSettings,
  force = false,
): Promise<{ run: StyleLabRun }> {
  return apiPost(`${base}/workspaces/${encodeURIComponent(workspaceId)}/regenerate`, {
    image_id: imageId,
    settings,
    force,
  });
}

export function listRuns(workspaceId: string, imageId?: string): Promise<{ runs: StyleLabRun[] }> {
  const query = imageId ? `?${new URLSearchParams({ image_id: imageId })}` : "";
  return apiGet(`${base}/workspaces/${encodeURIComponent(workspaceId)}/runs${query}`);
}

export function getRun(workspaceId: string, runId: string): Promise<{ run: StyleLabRun }> {
  return apiGet(`${base}/workspaces/${encodeURIComponent(workspaceId)}/runs/${encodeURIComponent(runId)}`);
}

export function cancelJob(jobId: string): Promise<unknown> {
  return apiPost(`/jobs/${encodeURIComponent(jobId)}/cancel`, {});
}

export function getLLMStatus(): Promise<LLMStatus> {
  return apiGet(`${base}/llm/status`);
}

/** 翻译来源：谷歌翻译（免费、不用配置）或 AI 翻译（configs/local.yaml 的 llm 段，懂 danbooru tag）。 */
export type TranslateProvider = "google" | "llm";

export function translateTexts(
  texts: string[],
  provider: TranslateProvider,
): Promise<{ available: boolean; translations: Record<string, string> }> {
  return apiPost(`${base}/translate`, { texts, provider });
}

export const ACTIVE_RUN_STATUSES: ReadonlySet<RunStatus> = new Set(["queued", "running"]);

// ---- P2：分析、分组、配方、素材 ----

export type TagCategory =
  | "artist"
  | "style"
  | "quality"
  | "meta"
  | "count"
  | "character"
  | "appearance"
  | "clothing"
  | "action"
  | "expression"
  | "scene"
  | "camera"
  | "nsfw"
  | "other";

export type GroupChild = {
  id: string;
  variant: string;
  vibe: string;
  model: string | null;
  post_count: number;
  image_count: number;
  date_from: string | null;
  date_to: string | null;
  image_ids: string[];
};

export type StyleGroup = {
  id: string;
  name: string;
  signature: Array<{ tag: string; posts: number }>;
  signature_kind: "artist" | "style";
  post_count: number;
  image_count: number;
  date_from: string | null;
  date_to: string | null;
  image_ids: string[];
  children: GroupChild[];
};

export type Analysis = {
  categories: Record<string, TagCategory>;
  classified: number;
  total_tags: number;
  job_id: string | null;
  groups: StyleGroup[];
};

export type RecipeToken = { id: string; text: string; sep: string; origins: string[] };

/** 一条角色提示词（v4 char_caption）；center 是原图里的位置，use_coords 开着时才起作用。 */
export type RecipeCaption = { tokens: RecipeToken[]; negative: RecipeToken[]; center?: { x: number; y: number } | null };

export type MaterialRole = "character" | "action";
/** 素材架上的一块；excluded 是在卡片里筛掉不要的 tag。 */
export type RecipeMaterial = { role: MaterialRole; ref: string; name: string; excluded: string[] };

export type Recipe = {
  schema: string;
  id: string;
  name: string;
  version: number;
  created_at: number;
  updated_at: number;
  source_image_id: string | null;
  group_id: string | null;
  source_group?: GroupRef | null;
  preparation?: PreparationState | null;
  stage: "split" | "edit";
  locked: boolean;
  prefix: RecipeToken[];
  subject: RecipeToken[];
  suffix: RecipeToken[];
  character_style?: RecipeToken[];
  dropped: RecipeToken[];
  character: { enabled: boolean; captions: RecipeCaption[]; use_coords?: boolean; add_male_caption: boolean };
  /** 旧版本的配方和浏览器里的草稿备份没有这一项。 */
  materials?: RecipeMaterial[];
  negative: RecipeToken[];
  model: string | null;
  params: Record<string, unknown>;
  use_source_vibe: boolean;
  flags: string[];
  notes: string;
};

export type RecipeSummary = Pick<
  Recipe,
  "id" | "name" | "version" | "stage" | "locked" | "source_image_id" | "group_id" | "updated_at"
> & { source_group?: GroupRef | null; preparation?: PreparationState | null;
  test_summary?: { plan_id: string; status: string; roles: Record<string, string[]> } | null };

export type RecipePreview = {
  prompt: string;
  negative_prompt: string;
  char_captions: string[];
  negative_char_captions: string[];
  character_prompts: { mode: string; count?: number; male_caption_added?: boolean; status?: string } | null;
  model: string | null;
  size: { width: number; height: number } | null;
  params: Record<string, unknown>;
  vibe_count: number;
};

export type LibraryNodeSummary = { role: string; name: string; ref: string; relative?: string; has_preview?: boolean };
export type LibraryNode = {
  ref: string;
  role: "character" | "action";
  name: string;
  sections: Array<{ name: string; tags: string[] }>;
  has_preview: boolean;
};

const ws = (id: string) => `${base}/workspaces/${encodeURIComponent(id)}`;

export function getAnalysis(workspaceId: string): Promise<Analysis> {
  return apiGet(`${ws(workspaceId)}/analysis`);
}

export function listRecipes(workspaceId: string): Promise<{ recipes: RecipeSummary[] }> {
  return apiGet(`${ws(workspaceId)}/recipes`);
}

/** 从图片新建配方。draft 时只生成不保存（version 0），用 saveNewRecipe 保存。 */
export function createRecipe(
  workspaceId: string,
  imageId: string,
  options: { name?: string; groupId?: string | null; sourceGroup?: GroupRef | null; draft?: boolean } = {},
): Promise<{ recipe: Recipe }> {
  return apiPost(`${ws(workspaceId)}/recipes`, {
    image_id: imageId,
    name: options.name,
    group_id: options.groupId,
    source_group: options.sourceGroup,
    draft: options.draft,
  });
}

export function saveNewRecipe(workspaceId: string, recipe: Recipe): Promise<{ recipe: Recipe }> {
  return apiPost(`${ws(workspaceId)}/recipes`, { recipe });
}

export function getRecipe(
  workspaceId: string,
  recipeId: string,
): Promise<{ recipe: Recipe; history: Array<{ version: number; updated_at: number }> }> {
  return apiGet(`${ws(workspaceId)}/recipes/${encodeURIComponent(recipeId)}`);
}

export function saveRecipe(workspaceId: string, recipe: Recipe, baseVersion: number): Promise<{ recipe: Recipe }> {
  return apiPut(`${ws(workspaceId)}/recipes/${encodeURIComponent(recipe.id)}`, { recipe, base_version: baseVersion });
}

export function deleteRecipe(workspaceId: string, recipeId: string): Promise<unknown> {
  return apiDelete(`${ws(workspaceId)}/recipes/${encodeURIComponent(recipeId)}`);
}

export function previewRecipe(workspaceId: string, recipe: Recipe): Promise<{ preview: RecipePreview }> {
  return apiPost(`${ws(workspaceId)}/recipes/preview`, { recipe });
}

export function generateRecipe(
  workspaceId: string,
  recipeId: string,
  settings: RegenSettings,
  force = false,
): Promise<{ run: StyleLabRun }> {
  return apiPost(`${ws(workspaceId)}/recipes/${encodeURIComponent(recipeId)}/generate`, { settings, force });
}

export type FacetOption = { value: string; count: number };
export type MaterialNode = LibraryNodeSummary & {
  copies: number;
  copy_paths: string[];
  facets: Record<string, string[]>;
};
export type MaterialSearchResult = {
  nodes: MaterialNode[];
  total: number;
  has_more: boolean;
  facet_options: Record<string, FacetOption[]>;
};

/** 全局素材架：选过的素材块和各自的筛选、搜索的分类筛选，不跟配方走。 */
export type MaterialShelf = {
  materials: RecipeMaterial[];
  facets: Partial<Record<MaterialRole, Record<string, string>>>;
};

export function getShelf(): Promise<MaterialShelf> {
  return apiGet(`${base}/shelf`);
}

export function saveShelf(shelf: MaterialShelf): Promise<MaterialShelf> {
  return apiPut(`${base}/shelf`, shelf);
}

/** 去重后的素材搜索：内容相同的副本目录合并；动作可以按 classify.yaml 分面筛选。 */
export function searchMaterials(
  role: MaterialRole,
  query: string,
  facets: Record<string, string> = {},
  options: { offset?: number; limit?: number } = {},
): Promise<MaterialSearchResult> {
  const params = new URLSearchParams({ role, offset: String(options.offset ?? 0), limit: String(options.limit ?? 30) });
  if (query.trim()) params.set("q", query.trim());
  Object.entries(facets).forEach(([name, value]) => value && params.append("facet", `${name}:${value}`));
  return apiGet(`${base}/library/search?${params}`);
}

export function getLibraryNode(ref: string, role: "character" | "action"): Promise<LibraryNode> {
  return apiGet(`${base}/library/node?${new URLSearchParams({ ref, role })}`);
}

export function analyzeWorkspace(workspaceId: string): Promise<{ job_id: string | null }> {
  return apiPost(`${ws(workspaceId)}/analyze`, {});
}

// ---- 导出 artist 与测试 ----

export type ArtistExport = {
  folder: string;
  path: string;
  recipe_id: string;
  recipe_version: number;
  recipe_name: string;
  exported_at: number;
  files: string[];
  exists: boolean;
};

export type ExportDefaults = {
  author: string | null;
  artist_root: string;
  exports: ArtistExport[];
  candidates: string[];
};

export type ExportRequest = {
  name: string;
  author: string | null;
  compare_ref?: string | null;
  include_source?: boolean;
};

export type TokenDiff = { added: string[]; removed: string[]; same: boolean };

export type ArtistDiff = {
  prefix: TokenDiff;
  suffix: TokenDiff;
  negative: TokenDiff;
  style: TokenDiff;
  params: Array<{ key: string; before: unknown; after: unknown }>;
  flags: { before: string[]; after: string[] } | null;
};

export type ExportPreview = {
  folder: string;
  requested_folder: string;
  exists: boolean;
  artist_root: string;
  tags_txt: string;
  files: string[];
  vibe_count: number;
  roundtrip_ok: boolean;
  problems: string[];
  warnings: string[];
  candidates: string[];
  compare: { ref: string; diff?: ArtistDiff; error?: string } | null;
};

export type ArtistTestSettings = {
  kind: "regression" | "matrix";
  artist: string;
  image_ids: string[];
  characters: string[];
  actions: string[];
  seed_mode: SeedMode;
  seed: Seed | null;
  width: number | null;
  height: number | null;
  /** 没有时按旧规则：给了宽高是 custom，否则 source。 */
  size_mode?: SizeMode;
  /** 回归对照时配方里丢弃的词：keep 留在内容里（默认），strip 一起去掉。 */
  dropped?: "keep" | "strip";
  /** 泛化矩阵每一格换好角色和动作后的主体、角色提示词，顺序是角色 × 动作；旧记录没有。 */
  cells?: MatrixCell[];
  /** 角色、动作放在哪：subject 或 caption:N（N 从 0 起）。 */
  placement?: Partial<Record<MaterialRole, string>>;
};

export type MatrixCell = {
  character: string | null;
  action: string | null;
  subject: RecipeToken[];
  captions: Recipe["character"];
};

export type ArtistTestItem = RunItem & {
  label?: string;
  source?: { image_id: string; path: string; rel_path: string };
  subject?: string;
  removed?: string[];
  character?: string | null;
  action?: string | null;
};

export type ArtistTestRun = Omit<StyleLabRun, "kind" | "settings" | "items"> & {
  kind: "regression" | "matrix";
  settings: ArtistTestSettings;
  artist: { folder: string };
  items: ArtistTestItem[];
};

export type AnyRun = StyleLabRun | ArtistTestRun | ProbeRun;

export function isArtistTestRun(run: AnyRun): run is ArtistTestRun {
  return run.kind === "regression" || run.kind === "matrix";
}

function recipeUrl(workspaceId: string, recipeId: string): string {
  return `${ws(workspaceId)}/recipes/${encodeURIComponent(recipeId)}`;
}

export function listRecipeRuns(workspaceId: string, recipeId: string): Promise<{ runs: AnyRun[] }> {
  return apiGet(`${ws(workspaceId)}/runs?${new URLSearchParams({ recipe_id: recipeId })}`);
}

export function getExportDefaults(workspaceId: string, recipeId: string): Promise<ExportDefaults> {
  return apiGet(`${recipeUrl(workspaceId, recipeId)}/exports`);
}

export function previewExport(workspaceId: string, recipeId: string, request: ExportRequest): Promise<{ preview: ExportPreview }> {
  return apiPost(`${recipeUrl(workspaceId, recipeId)}/export/preview`, request);
}

export function exportArtist(
  workspaceId: string,
  recipeId: string,
  request: ExportRequest,
  expectedFolder: string,
): Promise<{ export: ArtistExport }> {
  return apiPost(`${recipeUrl(workspaceId, recipeId)}/export`, { ...request, expected_folder: expectedFolder });
}

export function startArtistTest(
  workspaceId: string,
  recipeId: string,
  settings: ArtistTestSettings,
  force = false,
): Promise<{ run: ArtistTestRun }> {
  return apiPost(`${recipeUrl(workspaceId, recipeId)}/artist-test`, { settings, force });
}

// ---- 替换角色、消融测试 ----

export type SwapCharacter = { ref: string; name: string; tags: string[] };
/** 一张变体图的改动：token_ids 整块去掉；remove 按 tag 去掉；add 加上配方里没有的 tag（默认加在后缀末尾）。 */
export type AblationUnit = { label: string; token_ids: string[]; remove?: string[]; add?: string[]; add_to?: "prefix" | "suffix" };

export type ProbeSettings = {
  kind: "swap" | "ablation";
  characters: SwapCharacter[];
  replace_clothing: boolean;
  /** auto：原角色在哪（主体或某条角色提示词）就换哪；caption 换进第 caption_index 条。 */
  target: "auto" | "subject" | "caption";
  caption_index: number | null;
  units: AblationUnit[];
  include_baseline: boolean;
  seed_mode: SeedMode;
  seed: Seed | null;
};

export type ProbeItem = RunItem & {
  label: string;
  role: "baseline" | "variant";
  character?: string;
  target?: string;
  removed?: string[];
  added?: string[];
  token_ids?: string[];
  /** 和同一次的基准图（完整配方、同一个种子）比。 */
  baseline_compare?: { similarity: number | null; dhash_distance: number | null; error?: string };
};

export type ProbeRun = Omit<StyleLabRun, "kind" | "settings" | "items"> & {
  kind: "swap" | "ablation";
  settings: ProbeSettings;
  items: ProbeItem[];
};

export function isProbeRun(run: AnyRun): run is ProbeRun {
  return run.kind === "swap" || run.kind === "ablation";
}

export function startProbe(workspaceId: string, recipeId: string, settings: ProbeSettings, force = false): Promise<{ run: ProbeRun }> {
  return apiPost(`${recipeUrl(workspaceId, recipeId)}/probe`, { settings, force });
}

export function getRecipeVersion(workspaceId: string, recipeId: string, version: number): Promise<{ recipe: Recipe }> {
  return apiGet(`${recipeUrl(workspaceId, recipeId)}/versions/${version}`);
}

// Persistent custom grouping and explicit two-phase workflow.
export type GroupRef = { kind: "custom" | "auto"; id: string };
export type PreparationState = {
  status: "needs_review" | "ready" | "stale" | "source_missing";
  reason?: string;
  warnings?: string[];
  analysis_id?: string;
};
export type CustomGroup = {
  id: string;
  parent_id: string | null;
  name: string;
  kind: "style" | "review" | "archive";
  notes: string;
  reason: string;
  evidence_strength: "strong" | "limited" | "review";
  evidence_image_ids: string[];
  representative_image_id: string | null;
  origin_auto_group_id: string | null;
  order: number;
  locked: boolean;
  updated_by: "user" | "agent";
  image_ids: string[];
  image_count: number;
  post_count: number;
  post_share: number;
  usable_count: number;
  date_from: string | null;
  date_to: string | null;
  missing_image_ids: string[];
};
export type CustomGroups = {
  revision: number;
  groups: CustomGroup[];
  membership: Record<string, string>;
  locked_image_ids: string[];
  ungrouped_image_ids: string[];
};
export function getCustomGroups(workspaceId: string): Promise<CustomGroups> {
  return apiGet(`${ws(workspaceId)}/custom-groups`);
}
export function saveCustomGroups(workspaceId: string, groups: CustomGroups): Promise<CustomGroups> {
  return apiPut(`${ws(workspaceId)}/custom-groups`, { ...groups, actor: "user" });
}
export type TestPlanItem = {
  id: string;
  warnings?: string[];
  seeds?: Seed[];
  sizes?: { width: number; height: number }[];
  recipe_id: string;
  label: string;
  kind: "regenerate" | "recipe";
  role?: "regenerate" | "baseline" | "variant";
  status: string;
  reused?: boolean;
  error?: string;
  run_id?: string;
  blocks_following?: boolean;
  preview: { prompt: string; negative_prompt: string; seed: Seed; size: { width: number; height: number }; model: string; char_captions?: { char_caption: string }[] };
  matching_variants?: string[];
  results?: RunItem[];
};
export type MaterialSelection = {
  character_group?: string; action_group?: string;
  character_count?: number; action_count?: number;
};
export type MaterialGroup = { id: string; count: number };
export function listMaterialGroups(role: MaterialRole): Promise<{ groups: MaterialGroup[] }> {
  return apiGet(`${base}/library/groups?role=${role}`);
}
export type MaterialSize = "source" | "random" | "portrait" | "landscape" | "square";
export type PlanOptions = {
  include_regenerate?: boolean;
  include_baseline?: boolean;
  material_size?: MaterialSize;
};
export function previewMaterialPlan(workspaceId: string, recipeIds: string[], limit: number | null, selection: MaterialSelection, imagesPerCombination = 1, options: PlanOptions = {}): Promise<TestPlan> {
  return apiPost(`${ws(workspaceId)}/test-plans/preview`, {
    recipe_ids: recipeIds, variant_limit: limit, selection, ...options,
    ...(imagesPerCombination > 1 ? { images_per_combination: imagesPerCombination } : {}),
  });
}
export type AnlasRange = { min_anlas: number; max_anlas: number };
export type PlanAnlasEstimate = AnlasRange & {
  tier: string | null;
  is_opus: boolean | null;
  recipes: (AnlasRange & { recipe_id: string; name: string })[];
  notes: string[];
};
export type TestPlan = PlanOptions & {
  anlas_estimate?: PlanAnlasEstimate;
  selection?: MaterialSelection | null;
  variant_limit?: number;
  images_per_combination?: number;
  one_round?: boolean;
  id: string;
  status: string;
  created_at: number;
  job_id: string | null;
  recipe_ids: string[];
  recipes: Record<string, { name: string; hash: string }>;
  shelf: MaterialShelf;
  include_materials?: boolean;
  items: TestPlanItem[];
  missing_variants: string[];
  estimated_count: number;
  reuse_count: number;
};
export type TestVariant = { recipe_id: string; label: string; recipe: Recipe };
export function createTestPlan(workspaceId: string, recipeIds: string[], includeMaterials: boolean, variants: TestVariant[], expectedMaterials?: RecipeMaterial[]): Promise<TestPlan> {
  return apiPost(`${ws(workspaceId)}/test-plans`, {
    recipe_ids: recipeIds, include_materials: includeMaterials, variants,
    expected_materials: expectedMaterials, merge_duplicate_variants: true,
  });
}
export function getTestPlan(workspaceId: string, id: string): Promise<TestPlan> {
  return apiGet(`${ws(workspaceId)}/test-plans/${encodeURIComponent(id)}`);
}
export function listTestPlans(workspaceId: string): Promise<{ plans: TestPlan[] }> {
  return apiGet(`${ws(workspaceId)}/test-plans`);
}
export function startTestPlan(workspaceId: string, id: string): Promise<TestPlan> {
  return apiPost(`${ws(workspaceId)}/test-plans/${encodeURIComponent(id)}/start`, {});
}
