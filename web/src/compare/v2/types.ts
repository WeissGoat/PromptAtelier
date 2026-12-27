import type { ImageDetailItem, ImageDetailSeries } from "../../components/ImageDetailDialog";
import type { BaseTemplate } from "../types";

export type OpenCompareDetailPayload = {
  items?: ImageDetailItem[];
  index: number;
  series?: ImageDetailSeries[];
  seriesIndex?: number;
};

export type CellRating = "star" | "pass" | "fail";
export type DiffKind = "prompt" | "negative" | "cfg" | "params" | "vibe";
export type CompareViewMode = "matrix" | "diff-group" | "case-focus";
export type DiffGroupDisplayMode = "grid" | "pair";
export type DeepCompareVisualMode = "split" | "flicker" | "side-by-side";

export type SourceVibeSummary = {
  count: number;
  hashes: string[];
  strengths: number[];
  infoExtracted: number[];
  label?: string | null;
};

export type CompareTemplateV2 = BaseTemplate & {
  nodeRefs?: Record<string, { ref: string; hash?: string | null }[]>;
  cfg_rescale?: number | null;
  noise_schedule?: string | null;
  skip_cfg_above_sigma?: number | null;
  smea?: boolean | null;
  smea_dyn?: boolean | null;
  vibeSummary?: SourceVibeSummary;
};

export type CompareArtist = {
  id: string;
  name: string;
  nodeRef?: string | null;
  coverPath?: string | null;
  pinned?: boolean;
  createdAt: string;
};

export type CompareExperimentSummary = {
  id: string;
  artistId: string;
  name: string;
  description?: string;
  briefGoal?: string;
  experimentTags?: Array<"prompt" | "params" | "vibe">;
  caseCount: number;
  variantCount: number;
  runnableCount: number;
  succeededCount: number;
  activeJobId?: string | null;
  createdAt: string;
  updatedAt: string;
};

export type ExperimentBrief = {
  goal?: string;
  hypothesis?: string;
  planSummary?: string;
  conclusion?: string;
  tags?: string[];
  updatedBy?: string;
  updatedAt?: string;
};

export type CompareIndexV2 = {
  schema: string;
  artists: CompareArtist[];
  experiments: CompareExperimentSummary[];
  reviewedExperimentIds?: string[];
  external_roots: string[];
  legacy_migrated: boolean;
  legacy_backup_path?: string | null;
  legacy_available?: boolean;
};

export type PositionChannel = "prompt" | "negative";
export type PositionAnchor = {
  section: "artist" | "character.name" | "character.traits" | "character.outfit" | "action.main" | "background" | "prompt" | "phrase";
  index?: number;
  edge?: "before" | "after";
  after?: string[];
  before?: string[];
};
export type PositionEdit = {
  op: "insert" | "move";
  block: string[];
  from?: PositionAnchor;
  to: PositionAnchor;
};
export type PositionChange = {
  channel: PositionChannel;
  op: "insert" | "move" | "order";
  block: string[];
  start?: number;
  at: number;
  previous?: string[];
  origin?: string;
  target: string;
  from?: PositionAnchor;
  to?: PositionAnchor | { manual: number };
};
export type PositionPick = { index: number; text: string; edits: PositionEdit[]; at: number };

export type RoleBinding = { name: string; work: string; source: "manual" | "node"; at?: number };
export type RoleSlot = { role: string; work: string };
export type RoleEdit = { source: RoleSlot; target: RoleSlot; edit?: [string[], string[]][] };

export type SourceCase = {
  roleBinding?: RoleBinding | null;
  positionLayout?: Record<string, [number, number]>;
  positionMoveLayouts?: Record<string, Record<string, [number, number]>>;
  id: string;
  name: string;
  artist?: string | null;
  character?: string | null;
  action?: string | null;
  template: CompareTemplateV2;
};

export type NumericOverride = {
  mode: "set" | "delta";
  value: number;
};

export type ParamOverrides = {
  scale?: NumericOverride;
  cfg_rescale?: NumericOverride;
  steps?: number;
  sampler?: string;
  noise_schedule?: string;
  model?: string;
  seed?: number | null;
  seedOffset?: number;
  smea?: boolean;
  smea_dyn?: boolean;
  skip_cfg_above_sigma?: number | null;
};

export type VibeOverride =
  | { mode: "inherit" }
  | { mode: "off" }
  | {
      mode: "adjust_source";
      strengths?: number[];
      strengthScale?: number;
      strengthDelta?: number;
      infoExtracted?: number[];
    }
  | {
      mode: "artist_vibe";
      artistRef: string;
      strengths?: number[];
      strengthScale?: number;
      strengthDelta?: number;
      infoExtracted?: number[];
    }
  | {
      mode: "image_vibe";
      paths: string[];
      strengths?: number[];
      infoExtracted?: number[];
    };

export type ImportedVibeSignature = {
  count: number;
  hashes: string[];
  strengths: number[];
  infoExtracted: number[];
  label?: string | null;
};

export type RegexReplaceRule = {
  pattern: string;
  replacement: string;
  flags?: string;
};

export type VariantSpec = {
  roleEdit?: RoleEdit;
  id: string;
  name: string;
  role: "baseline" | "variant";
  order: number;
  visible: boolean;
  promptDiff?: {
    positionEdits?: PositionEdit[];
    added: string[];
    removed: string[];
    replaced?: Array<{ from: string; to: string }>;
    regexReplaces?: RegexReplaceRule[];
  };
  negativeDiff?: {
    positionEdits?: PositionEdit[];
    added: string[];
    removed: string[];
    replaced?: Array<{ from: string; to: string }>;
    regexReplaces?: RegexReplaceRule[];
  };
  paramOverrides?: ParamOverrides;
  vibeOverride?: VibeOverride;
  importedVibeSignature?: ImportedVibeSignature;
};

export type ParamChangeItem = {
  key: string;
  label: string;
  from: string | number | null | undefined;
  to: string | number | null | undefined;
};

export type ActualCellDiff = {
  roleChange?: { key: string; label: string; added: string[]; removed: string[] };
  positions?: PositionChange[];
  positionIssue?: string;
  promptAdded: string[];
  promptRemoved: string[];
  negativeAdded: string[];
  negativeRemoved: string[];
  paramChanges: ParamChangeItem[];
  vibeChange?: {
    mode: string;
    fromSummary: string;
    toSummary: string;
    label: string;
  } | null;
};

export type CellOverride = {
  positionPicks?: Partial<Record<PositionChannel, PositionPick>>;
  prompt?: string;
  negative?: string;
  seed?: number;
};

export type ImageSimilarityScore = {
  similarity: number | null;
  dhashDistance: number | null;
  error?: string;
};

export type CellSimilarity = {
  vsSource?: ImageSimilarityScore | null;
  vsBaseline?: ImageSimilarityScore | null;
};

export type CellResult = {
  status: "idle" | "queued" | "running" | "succeeded" | "failed";
  jobId?: string | null;
  resultImage?: {
    path: string;
    seed?: number | null;
    durationMs?: number;
  };
  error?: string;
  rating?: CellRating;
  note?: string;
  similarity?: CellSimilarity;
  cellOverride?: CellOverride;
  actualDiff?: ActualCellDiff;
  actualDiffKey?: string;
  diffKinds?: DiffKind[];
  isNoOp?: boolean;
};

export type ExperimentPageRequest = { offset: number; limit: number; query: string };
export type ExperimentPage = ExperimentPageRequest & {
  ids: string[];
  total: number;
  caseCount: number;
  pendingCount: number;
  columns?: Record<string, {
    succeeded: number; runnable: number; star: number; passCount: number; fail: number;
    avgSimBase: number | null; avgSimSrc: number | null;
  }>;
};

export type CompareExperiment = {
  storage?: "sqlite";
  layoutRevision?: string;
  page?: ExperimentPage;
  removedCaseIds?: string[];
  schema: string;
  id: string;
  artistId: string;
  name: string;
  description?: string;
  brief?: ExperimentBrief | null;
  cases: SourceCase[];
  variants: VariantSpec[];
  cells: Record<string, Record<string, CellResult>>;
  activeJobId?: string | null;
  createdAt: string;
  updatedAt: string;
};

export type EffectiveResolvedCell = {
  effectivePrompt: string;
  effectiveNegative: string;
  effectiveParams: {
    scale: number;
    cfg_rescale: number | null;
    steps: number;
    sampler: string;
    noise_schedule: string | null;
    model: string;
    seed: number;
    smea?: boolean | null;
    smea_dyn?: boolean | null;
    skip_cfg_above_sigma?: number | null;
  };
  effectiveVibe: {
    mode: string;
    count: number;
    hashes: string[];
    strengths: number[];
    infoExtracted: number[];
    label?: string | null;
    artistRef?: string;
    strengthScale?: number;
    strengthDelta?: number;
    paths?: string[];
  };
  actualDiff: ActualCellDiff;
  actualDiffKey: string;
  diffKinds: DiffKind[];
  isNoOp: boolean;
  effectiveSignature: string;
};

export type DiffBadge = {
  text: string;
  position?: PositionChange;
  tone: "added" | "removed" | "replaced" | "cfg" | "params" | "vibe" | "baseline" | "noop" | "position" | "pending";
};

export type DiffGroupItem = {
  sourcePrompt?: string;
  sourceNegative?: string;
  effectiveNegative?: string;
  experimentId: string;
  experimentName: string;
  caseId: string;
  caseName: string;
  variantId: string;
  variantName: string;
  sourcePath?: string | null;
  baselinePath?: string | null;
  resultPath?: string | null;
  status: CellResult["status"];
  rating?: CellRating;
  note?: string;
  similarity?: CellSimilarity;
  isNoOp: boolean;
  actualDiff: ActualCellDiff;
  actualDiffKey: string;
  diffKinds: DiffKind[];
  effectiveParams: EffectiveResolvedCell["effectiveParams"];
  effectiveVibe: EffectiveResolvedCell["effectiveVibe"];
  effectivePrompt: string;
};

export type DiffGroup = {
  key: string;
  label: string;
  isBaseline: boolean;
  diffKinds: DiffKind[];
  actualDiff: ActualCellDiff;
  totalCount: number;
  succeededCount: number;
  avgSimVsBaseline?: number | null;
  avgSimVsSource?: number | null;
  ratings: { star: number; pass: number; fail: number };
  items: DiffGroupItem[];
};

export type FolderScanResult = {
  path: string;
  mode: "single_folder" | "multi_folder";
  total_case_dirs: number;
  scanned_count: number;
  offset: number;
  limit: number;
  total_images_scanned: number;
  artists: Array<{ name: string; caseCount: number }>;
  variant_signatures: Array<{ key: string; name: string; count: number; isBaseline: boolean }>;
  sample_cases: Array<{
    name: string;
    path: string;
    artist: string;
    character?: string | null;
    imageCount: number;
    seed?: number | null;
    variants: string[];
  }>;
};

export type CompareBatchJobSnapshot = {
  schema?: string;
  experimentId: string;
  experimentName?: string;
  total: number;
  counts: {
    queued: number;
    running: number;
    succeeded: number;
    failed: number;
    cancelled: number;
  };
  aborted_reason?: string;
  items: Array<{
    index: number;
    caseId: string;
    caseName?: string;
    variantId: string;
    variantName?: string;
    status: string;
    error?: string | null;
    resultImage?: { path: string; seed?: number; durationMs?: number } | null;
  }>;
};

export type ComparePairSide = {
  negative?: string;
  label: string;
  path: string;
  prompt?: string;
  params?: EffectiveResolvedCell["effectiveParams"];
  vibe?: EffectiveResolvedCell["effectiveVibe"];
  actualDiff?: ActualCellDiff;
};

export type ComparePairItem = {
  positionPeers?: (ComparePairSide & { variantId: string })[];
  id: string;
  experimentId: string;
  caseId: string;
  caseName: string;
  leftVariantId?: string;
  rightVariantId?: string;
  left: ComparePairSide;
  right: ComparePairSide;
  rating?: CellRating;
  note?: string;
  similarity?: CellSimilarity;
};
