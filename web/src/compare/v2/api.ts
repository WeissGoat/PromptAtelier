import { apiDelete, apiGet, apiPost, apiPut } from "../../api/client";
import type { JobRecord } from "../../api/types";
import type {
  ActualCellDiff,
  VariantSpec,
  CellOverride,
  CellRating,
  CellResult,
  CompareArtist,
  CompareExperiment,
  ExperimentPageRequest,
  CompareIndexV2,
  DiffGroup,
  FolderScanResult,
} from "./types";

export async function fetchCompareIndex(): Promise<CompareIndexV2> {
  return apiGet<CompareIndexV2>("/compare/v2/index");
}

export async function migrateLegacyCompareWorkspace(): Promise<{
  backup_path: string;
  artists_created: number;
  experiments_created: number;
  cases_migrated: number;
  images_preserved: number;
}> {
  return apiPost("/compare/v2/migrate-legacy", {});
}

export async function createCompareArtist(body: {
  name: string;
  nodeRef?: string | null;
  coverPath?: string | null;
}): Promise<CompareArtist> {
  return apiPost<CompareArtist>("/compare/v2/artists", body);
}

export async function updateCompareArtist(
  artistId: string,
  patch: Partial<Pick<CompareArtist, "name" | "nodeRef" | "coverPath" | "pinned">>,
): Promise<CompareArtist> {
  return apiPut<CompareArtist>(`/compare/v2/artists/${encodeURIComponent(artistId)}`, patch);
}

export async function deleteCompareArtist(artistId: string): Promise<void> {
  await apiDelete(`/compare/v2/artists/${encodeURIComponent(artistId)}`);
}

export async function createCompareExperiment(body: {
  artistId: string;
  name: string;
  description?: string;
}): Promise<CompareExperiment> {
  return apiPost<CompareExperiment>("/compare/v2/experiments", body);
}

export async function fetchCompareExperiment(expId: string, page?: ExperimentPageRequest): Promise<CompareExperiment> {
  const params = new URLSearchParams({ limit: String(page?.limit ?? 50), offset: String(page?.offset ?? 0) });
  if (page?.query) params.set("q", page.query);
  return apiGet<CompareExperiment>(`/compare/v2/experiments/${encodeURIComponent(expId)}?${params}`);
}

export async function saveCompareExperiment(
  expId: string,
  experiment: CompareExperiment,
): Promise<CompareExperiment> {
  return apiPut<CompareExperiment>(`/compare/v2/experiments/${encodeURIComponent(expId)}`, experiment);
}

export function setCompareExperimentReviewed(expId: string, reviewed: boolean) {
  return apiPut<{ id: string; reviewed: boolean }>(
    `/compare/v2/experiments/${encodeURIComponent(expId)}/review`, { reviewed },
  );
}

export async function deleteCompareExperiment(expId: string): Promise<void> {
  await apiDelete(`/compare/v2/experiments/${encodeURIComponent(expId)}`);
}

export async function patchCompareCell(
  expId: string,
  caseId: string,
  variantId: string,
  patch: {
    rating?: CellRating | null;
    note?: string | null;
    cellOverride?: CellOverride | null;
  },
): Promise<CellResult> {
  const response = await fetch(
    `${apiGetPathPrefix()}/compare/v2/experiments/${encodeURIComponent(expId)}/cells/${encodeURIComponent(caseId)}/${encodeURIComponent(variantId)}`,
    {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(patch),
    },
  );
  if (!response.ok) {
    const text = await response.text();
    throw new Error(text || `HTTP ${response.status}`);
  }
  return response.json() as Promise<CellResult>;
}

function apiGetPathPrefix(): string {
  return import.meta.env.VITE_API_ROOT ?? (import.meta.env.PROD ? "/api" : "http://127.0.0.1:53211/api");
}

export async function fetchArtistDiffGroups(
  artistId: string,
  options: { experimentId?: string | null; groupBy?: "actual_diff" | "variant";
    limit?: number; offset?: number; kind?: string; sort?: string; groupKey?: string;
    itemLimit?: number; itemOffset?: number } = {},
): Promise<{
  artistId: string;
  experimentId: string | null;
  groupBy: string;
  groups: DiffGroup[];
  totalGroups?: number;
}> {
  const params = new URLSearchParams();
  if (options.experimentId) params.set("experiment_id", options.experimentId);
  if (options.groupBy) params.set("group_by", options.groupBy);
  if (options.limit) params.set("limit", String(options.limit));
  if (options.offset) params.set("offset", String(options.offset));
  if (options.kind) params.set("kind", options.kind);
  if (options.sort) params.set("sort", options.sort);
  if (options.groupKey) params.set("group_key", options.groupKey);
  if (options.itemOffset) params.set("item_offset", String(options.itemOffset));
  if (options.itemLimit) params.set("item_limit", String(options.itemLimit));
  const query = params.toString();
  return apiGet(`/compare/v2/artists/${encodeURIComponent(artistId)}/diff-groups${query ? `?${query}` : ""}`);
}

export async function scanExternalCompareFolder(body: {
  path: string;
  limit?: number;
  offset?: number;
}): Promise<FolderScanResult> {
  return apiPost<FolderScanResult>("/compare/v2/import-folder/scan", body);
}

export async function commitExternalCompareFolder(body: {
  path: string;
  artistMode: "auto_split" | "single_artist";
  artistName?: string;
  experimentName?: string;
  limit?: number;
  offset?: number;
  includeArtists?: string[];
  targetExperimentId?: string;
}): Promise<{
  external_root: string;
  target_experiment_id?: string;
  appended_cases?: number;
  skipped_duplicates?: number;
  new_variants?: number;
  artists_created: CompareArtist[];
  experiments: Array<{ id: string; artistId: string; name: string }>;
}> {
  return apiPost("/compare/v2/import-folder/commit", body);
}

export async function runCompareExperiment(
  expId: string,
  body: {
    cellKeys?: Array<{ caseId: string; variantId: string }>;
    variantIds?: string[];
    skipCompleted?: boolean;
  } = {},
): Promise<JobRecord> {
  return apiPost<JobRecord>(`/compare/v2/experiments/${encodeURIComponent(expId)}/run`, body);
}

export async function fetchCompareJob(jobId: string): Promise<JobRecord> {
  return apiGet<JobRecord>(`/jobs/${encodeURIComponent(jobId)}`);
}

export async function cancelCompareJob(jobId: string): Promise<JobRecord> {
  return apiPost<JobRecord>(`/compare/v2/jobs/${encodeURIComponent(jobId)}/cancel`, {});
}

export async function resumeCompareJob(jobId: string): Promise<JobRecord> {
  return apiPost<JobRecord>(`/compare/v2/jobs/${encodeURIComponent(jobId)}/resume`, {});
}

export async function computeCompareSimilarity(
  expId: string,
  force = false,
): Promise<{
  experimentId: string;
  updatedCells: number;
  totalSucceededCells: number;
}> {
  return apiPost(`/compare/v2/experiments/${encodeURIComponent(expId)}/compute-similarity`, { force });
}

export type PositionPreview = {
  rolePreview?: boolean;
  existingCount?: number;
  counts: Record<"total" | "ready" | "pending" | "noop" | "duplicate" | "done", number>;
  issues: { id: string; name: string; reason: string }[];
  sample?: { id: string; status: string; roleBinding?: import("./types").RoleBinding | null; diff: ActualCellDiff; prompt: string; negative: string };
};

export function fetchPositionSpan(expId: string, caseId: string, section: string) {
  const query = new URLSearchParams({ case_id: caseId, section });
  return apiGet<{ span: [number, number] | null }>("/compare/v2/experiments/" + encodeURIComponent(expId) + "/positions/layout?" + query);
}

export function previewPositions(expId: string, variant: VariantSpec, caseId?: string) {
  return apiPost<PositionPreview>("/compare/v2/experiments/" + encodeURIComponent(expId) + "/positions/preview", { variant, caseId });
}

export type InspectedImagePayload = {
  node_refs?: import("./types").CompareTemplateV2["nodeRefs"];
  filename: string;
  source_path?: string | null;
  source_hash?: string | null;
  dimensions: { width: number; height: number };
  prompt: string;
  negative_prompt: string;
  seed: number | null;
  steps: number;
  scale: number;
  sampler: string | null;
  model: string | null;
  cfg_rescale?: number | null;
  noise_schedule?: string | null;
  skip_cfg_above_sigma?: number | null;
  artist?: string | null;
  character?: string | null;
  action?: string | null;
  vibe_summary?: {
    count: number;
    hashes: string[];
    strengths: number[];
    info_extracted: number[];
    label?: string | null;
  };
  raw_parameters?: Record<string, any>;
  is_infilling?: boolean;
  notice?: string;
};

export type ImportPathPreviewItem = {
  positionIssues?: string[];
  name: string;
  filename: string;
  path?: string | null;
  artist?: string | null;
  seed?: number | null;
  scale?: number | null;
  vibeCount?: number;
  sourceHash?: string | null;
  status: "ready" | "duplicate" | "artist_mismatch";
};

export type ImportCasesByPathsResult = {
  experimentId: string;
  source: string;
  dryRun?: boolean;
  totalScanned?: number;
  importedCount: number;
  skippedDuplicates: number;
  skippedArtistMismatch?: number;
  artists?: Array<{ name: string; count: number }>;
  errors?: Array<{ path: string; error: string }>;
  previewItems?: ImportPathPreviewItem[];
  hasMorePreview?: boolean;
  totalCases: number;
};

export async function importCompareCasesByPaths(
  expId: string,
  body: {
    paths: string[];
    recursive?: boolean;
    dedupe?: boolean;
    skipInvalid?: boolean;
    dryRun?: boolean;
    limit?: number;
    artistFilter?: string;
    strictArtistMatch?: boolean;
  },
): Promise<ImportCasesByPathsResult> {
  return apiPost<ImportCasesByPathsResult>(
    `/compare/v2/experiments/${encodeURIComponent(expId)}/cases/import`,
    { source: "paths", ...body },
  );
}

export async function inspectImageFile(file: File): Promise<InspectedImagePayload> {
  const form = new FormData();
  form.append("file", file, file.name);
  const response = await fetch(`${apiGetPathPrefix()}/image-meta/inspect`, {
    method: "POST",
    body: form,
  });
  if (!response.ok) {
    const text = await response.text();
    let msg = text || `HTTP ${response.status}`;
    try {
      const parsed = JSON.parse(text) as { error?: { message?: string }; detail?: string };
      msg = parsed.error?.message || parsed.detail || msg;
    } catch {
      // keep raw text fallback
    }
    throw new Error(msg);
  }
  return response.json() as Promise<InspectedImagePayload>;
}
