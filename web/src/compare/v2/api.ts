import { apiDelete, apiGet, apiPost, apiPut } from "../../api/client";
import type { JobRecord } from "../../api/types";
import type {
  CellOverride,
  CellRating,
  CellResult,
  CompareArtist,
  CompareExperiment,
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

export async function fetchCompareExperiment(expId: string): Promise<CompareExperiment> {
  return apiGet<CompareExperiment>(`/compare/v2/experiments/${encodeURIComponent(expId)}`);
}

export async function saveCompareExperiment(
  expId: string,
  experiment: CompareExperiment,
): Promise<CompareExperiment> {
  return apiPut<CompareExperiment>(`/compare/v2/experiments/${encodeURIComponent(expId)}`, experiment);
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
  options: { experimentId?: string | null; groupBy?: "actual_diff" | "variant" } = {},
): Promise<{
  artistId: string;
  experimentId: string | null;
  groupBy: string;
  groups: DiffGroup[];
}> {
  const params = new URLSearchParams();
  if (options.experimentId) params.set("experiment_id", options.experimentId);
  if (options.groupBy) params.set("group_by", options.groupBy);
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

export type InspectedImagePayload = {
  filename: string;
  source_path?: string | null;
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

export async function inspectImageFile(file: File): Promise<InspectedImagePayload> {
  const base64Data = await new Promise<string>((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(String(reader.result));
    reader.onerror = () => reject(new Error("读取本地文件失败"));
    reader.readAsDataURL(file);
  });
  return apiPost<InspectedImagePayload>("/image-meta/inspect", {
    image_base64: base64Data,
    filename: file.name,
  });
}
