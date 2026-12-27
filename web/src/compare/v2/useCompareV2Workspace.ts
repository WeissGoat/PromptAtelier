import { useCallback, useEffect, useMemo, useRef, useState } from "react";

import type { JobRecord } from "../../api/types";
import {
  cancelCompareJob,
  createCompareArtist,
  createCompareExperiment,
  deleteCompareArtist,
  deleteCompareExperiment,
  fetchCompareExperiment,
  fetchCompareIndex,
  fetchCompareJob,
  importCompareCasesByPaths,
  migrateLegacyCompareWorkspace,
  patchCompareCell,
  resumeCompareJob,
  runCompareExperiment,
  saveCompareExperiment,
  setCompareExperimentReviewed,
  updateCompareArtist,
  type InspectedImagePayload,
} from "./api";
import { createParameterSweepVariants, resolveCellEffective, type SweepKind } from "./diffEngine";
import type {
  CellOverride,
  CellRating,
  CompareArtist,
  CompareExperiment,
  ExperimentPageRequest,
  CompareIndexV2,
  CompareTemplateV2,
  CompareViewMode,
  SourceCase,
  VariantSpec,
} from "./types";

const UI_STATE_KEY = "promptatelier.compare-v2-ui/v1";
const pageKey = (id: string) => `promptatelier.compare-page/v1/${id}`;

function restoredPage(id: string): ExperimentPageRequest | undefined {
  try {
    const data = JSON.parse(sessionStorage.getItem(pageKey(id)) || "null");
    if (data && [20, 50, 100].includes(data.limit) && typeof data.query === "string" &&
        Number.isSafeInteger(data.offset) && data.offset >= 0) return data;
  } catch { /* Storage may be disabled. */ }
  return undefined;
}
const TERMINAL_JOB_STATUSES = new Set(["succeeded", "failed", "cancelled", "interrupted"]);

export function readCompareHashParams(): {
  artistId: string | null;
  expId: string | null;
  view: CompareViewMode | null;
} {
  if (typeof window === "undefined") return { artistId: null, expId: null, view: null };
  const hash = window.location.hash || "";
  const qIdx = hash.indexOf("?");
  if (qIdx < 0) return { artistId: null, expId: null, view: null };
  const params = new URLSearchParams(hash.slice(qIdx + 1));
  const artistId = params.get("artist") || null;
  const expId = params.get("exp") || null;
  const rawView = params.get("view");
  const view: CompareViewMode | null =
    rawView === "matrix" || rawView === "diff-group" || rawView === "case-focus" ? rawView : null;
  return { artistId, expId, view };
}

function makeId(prefix: string): string {
  return `${prefix}_${Date.now()}_${Math.random().toString(36).slice(2, 7)}`;
}

function loadSavedSelection(): { artistId: string | null; experimentId: string | null } {
  try {
    if (typeof window === "undefined" || !window.localStorage) {
      return { artistId: null, experimentId: null };
    }
    const raw = window.localStorage.getItem(UI_STATE_KEY);
    if (!raw) return { artistId: null, experimentId: null };
    const parsed = JSON.parse(raw) as { artistId?: string; experimentId?: string };
    return {
      artistId: parsed.artistId ?? null,
      experimentId: parsed.experimentId ?? null,
    };
  } catch {
    return { artistId: null, experimentId: null };
  }
}

function saveSelection(artistId: string | null, experimentId: string | null) {
  try {
    if (typeof window === "undefined" || !window.localStorage) return;
    window.localStorage.setItem(UI_STATE_KEY, JSON.stringify({ artistId, experimentId }));
  } catch {
    // ignore storage errors
  }
}

export function inspectedToSourceCase(inspected: InspectedImagePayload): SourceCase {
  const vibeSummary = inspected.vibe_summary
    ? {
        count: inspected.vibe_summary.count,
        hashes: inspected.vibe_summary.hashes,
        strengths: inspected.vibe_summary.strengths,
        infoExtracted: inspected.vibe_summary.info_extracted,
        label: inspected.vibe_summary.label ?? null,
      }
    : undefined;

  const template: CompareTemplateV2 = {
    nodeRefs: inspected.node_refs,
    prompt: inspected.prompt || "",
    negative: inspected.negative_prompt || "",
    seed: inspected.seed ?? Math.floor(Math.random() * 0x1_0000_0000),
    width: inspected.dimensions?.width ?? 1024,
    height: inspected.dimensions?.height ?? 1024,
    steps: inspected.steps ?? 28,
    scale: inspected.scale ?? 5.0,
    cfg_rescale: inspected.cfg_rescale ?? null,
    sampler: inspected.sampler || "k_euler",
    noise_schedule: inspected.noise_schedule ?? null,
    skip_cfg_above_sigma: inspected.skip_cfg_above_sigma ?? null,
    model: inspected.model || "nai-diffusion-4-5-full",
    vibeSummary,
    raw_parameters: inspected.raw_parameters,
    is_infilling: inspected.is_infilling,
    notice: inspected.notice,
    sourceImage: {
      filename: inspected.filename,
      sourcePath: inspected.source_path ?? undefined,
      sourceHash: inspected.source_hash ?? undefined,
    },
  };

  return {
    id: makeId("case"),
    name: inspected.filename.replace(/\.[^/.]+$/, "") || inspected.filename,
    artist: inspected.artist ?? null,
    character: inspected.character ?? null,
    action: inspected.action ?? null,
    template,
  };
}

function recomputeExperimentLocally(exp: CompareExperiment): CompareExperiment {
  const nextCells: CompareExperiment["cells"] = { ...exp.cells };
  for (const sourceCase of exp.cases) {
    const row = { ...(nextCells[sourceCase.id] ?? {}) };
    for (const variant of exp.variants) {
      const existing = row[variant.id] ?? { status: "idle" as const };
      const resolved = resolveCellEffective(sourceCase, variant, existing.cellOverride);
      row[variant.id] = {
        ...existing,
        actualDiff: resolved.actualDiff,
        actualDiffKey: resolved.actualDiffKey,
        diffKinds: resolved.diffKinds,
        isNoOp: resolved.isNoOp,
      };
    }
    nextCells[sourceCase.id] = row;
  }
  return { ...exp, cells: nextCells };
}

export function filterDuplicateSourceCases(
  existingCases: SourceCase[],
  incomingCases: SourceCase[],
): { added: SourceCase[]; skippedCount: number } {
  const existingHashes = new Set<string>();
  const existingPathsWithoutHash = new Set<string>();
  for (const sc of existingCases) {
    const h = sc.template.sourceImage?.sourceHash?.trim().toLowerCase();
    if (h) {
      existingHashes.add(h);
      continue;
    }
    const p = sc.template.sourceImage?.sourcePath?.trim().toLowerCase();
    if (p) {
      existingPathsWithoutHash.add(p);
    }
  }

  const added: SourceCase[] = [];
  let skippedCount = 0;
  for (const sc of incomingCases) {
    const h = sc.template.sourceImage?.sourceHash?.trim().toLowerCase();
    if (h) {
      if (existingHashes.has(h)) {
        skippedCount += 1;
        continue;
      }
      existingHashes.add(h);
      added.push(sc);
      continue;
    }
    const p = sc.template.sourceImage?.sourcePath?.trim().toLowerCase();
    if (p) {
      if (existingPathsWithoutHash.has(p)) {
        skippedCount += 1;
        continue;
      }
      existingPathsWithoutHash.add(p);
    }
    added.push(sc);
  }
  return { added, skippedCount };
}

export function useCompareV2Workspace() {
  const [index, setIndex] = useState<CompareIndexV2 | null>(null);
  const [activeArtistId, setActiveArtistId] = useState<string | null>(null);
  const [activeExperimentId, setActiveExperimentId] = useState<string | null>(null);
  const [experiment, setExperiment] = useState<CompareExperiment | null>(null);
  const [loadingIndex, setLoadingIndex] = useState(true);
  const [loadingExperiment, setLoadingExperiment] = useState(false);
  const [migrating, setMigrating] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [activeJob, setActiveJob] = useState<JobRecord | null>(null);

  const saveTimerRef = useRef<number | null>(null);
  const pendingSaveExpRef = useRef<CompareExperiment | null>(null);

  const [loadingPage, setLoadingPage] = useState(false);
  const pages = useRef(new Map<string, ExperimentPageRequest>());
  const rememberPage = useCallback(({ id, page }: CompareExperiment) => {
    if (!page) return;
    const { limit, offset, query } = page;
    const data = { limit, offset, query };
    pages.current.set(id, data);
    try { sessionStorage.setItem(pageKey(id), JSON.stringify(data)); } catch { /* in memory only */ }
  }, []);
  const requestId = useRef(0);
  const previousSave = useRef<{ input: CompareExperiment; result: CompareExperiment } | null>(null);
  const latestSaveId = useRef(0);
  const writing = useRef(false);
  const saving = useRef<Promise<boolean>>(Promise.resolve(true));
  const loadExperimentById = useCallback(async (expId: string | null, page?: ExperimentPageRequest) => {
    const token = ++requestId.current;
    setLoadingPage(Boolean(page));
    setLoadingExperiment(Boolean(expId && !page));
    if (!expId) {
      setExperiment(null);
      setActiveJob(null);
      return;
    }
    try {
      const loaded = await fetchCompareExperiment(expId, page ?? pages.current.get(expId) ?? restoredPage(expId));
      if (token !== requestId.current) return;
      rememberPage(loaded);
      if (!writing.current) saving.current = Promise.resolve(true);
      setExperiment(loaded);
      setError(null);
      if (loaded.activeJobId) {
        try {
          const job = await fetchCompareJob(loaded.activeJobId);
          if (token === requestId.current) setActiveJob(job);
        } catch {
          if (token === requestId.current) setActiveJob(null);
        }
      } else {
        setActiveJob(null);
      }
    } catch (err) {
      if (token === requestId.current) setError(err instanceof Error ? err.message : String(err));
    } finally {
      if (token === requestId.current) {
        setLoadingExperiment(false);
        setLoadingPage(false);
      }
    }
  }, [rememberPage]);

  const refreshIndex = useCallback(
    async (preferredArtistId?: string | null, preferredExpId?: string | null) => {
      setLoadingIndex(true);
      try {
        const idx = await fetchCompareIndex();
        setIndex(idx);
        setError(null);

        const saved = loadSavedSelection();
        const preferredExpSummary = preferredExpId
          ? idx.experiments.find((e) => e.id === preferredExpId) ?? null
          : null;
        const targetArtistId =
          preferredArtistId ??
          preferredExpSummary?.artistId ??
          (saved.artistId && idx.artists.some((a) => a.id === saved.artistId)
            ? saved.artistId
            : idx.artists[0]?.id ?? null);

        const artistExps = targetArtistId
          ? idx.experiments.filter((e) => e.artistId === targetArtistId)
          : [];
        const targetExpId =
          preferredExpSummary
            ? preferredExpSummary.id
            : saved.experimentId && artistExps.some((e) => e.id === saved.experimentId)
            ? saved.experimentId
            : artistExps[0]?.id ?? null;

        setActiveArtistId(targetArtistId);
        setActiveExperimentId(targetExpId);
        saveSelection(targetArtistId, targetExpId);
        await loadExperimentById(targetExpId);
        return idx;
      } catch (err) {
        setError(err instanceof Error ? err.message : String(err));
        return null;
      } finally {
        setLoadingIndex(false);
      }
    },
    [loadExperimentById],
  );

  useEffect(() => {
    const hashParams = readCompareHashParams();
    void refreshIndex(hashParams.artistId, hashParams.expId);
  }, [refreshIndex]);

  useEffect(() => {
    function onHashChange() {
      const hashParams = readCompareHashParams();
      if (hashParams.expId && hashParams.expId !== activeExperimentId) {
        void refreshIndex(hashParams.artistId, hashParams.expId);
      } else if (hashParams.artistId && hashParams.artistId !== activeArtistId) {
        void refreshIndex(hashParams.artistId, hashParams.expId);
      }
    }
    window.addEventListener("hashchange", onHashChange);
    return () => window.removeEventListener("hashchange", onHashChange);
  }, [activeArtistId, activeExperimentId, refreshIndex]);

  const syncNow = useCallback(async () => {
    await refreshIndex(activeArtistId, activeExperimentId);
  }, [activeArtistId, activeExperimentId, refreshIndex]);

  // Subtle background sync so Agent-created/updated experiments appear automatically
  useEffect(() => {
    const isRunning = Boolean(activeJob && !TERMINAL_JOB_STATUSES.has(activeJob.status));
    if (isRunning) return;
    const timer = window.setInterval(() => {
      if (typeof document !== "undefined" && document.visibilityState !== "visible") return;
      if (pendingSaveExpRef.current || writing.current || loadingPage) return;
      void fetchCompareIndex()
        .then(async (latestIdx) => {
          const curCount = index?.experiments.length ?? 0;
          const nextCount = latestIdx.experiments.length;
          const curExpMeta = index?.experiments.find((e) => e.id === activeExperimentId);
          const nextExpMeta = latestIdx.experiments.find((e) => e.id === activeExperimentId);
          const changed =
            curCount !== nextCount ||
            curExpMeta?.updatedAt !== nextExpMeta?.updatedAt ||
            curExpMeta?.activeJobId !== nextExpMeta?.activeJobId;
          if (!changed) {
            if (JSON.stringify(index?.reviewedExperimentIds ?? []) !== JSON.stringify(latestIdx.reviewedExperimentIds ?? [])) {
              setIndex(latestIdx);
            }
            return;
          }
          setIndex(latestIdx);
          if (activeExperimentId) {
            await loadExperimentById(activeExperimentId);
          }
        })
        .catch(() => {
          // silent background sync
        });
    }, 6000);
    return () => window.clearInterval(timer);
  }, [activeExperimentId, activeJob, index?.experiments, index?.reviewedExperimentIds, loadExperimentById, loadingPage]);

  // Poll activeJob until terminal
  useEffect(() => {
    if (loadingPage || !activeJob || TERMINAL_JOB_STATUSES.has(activeJob.status)) return;
    let active = true;
    const timer = window.setInterval(() => {
      void fetchCompareJob(activeJob.id)
        .then(async (updatedJob) => {
          if (!active) return;
          setActiveJob(updatedJob);
          if (activeExperimentId) {
            const token = requestId.current;
            const latestExp = await fetchCompareExperiment(activeExperimentId, pages.current.get(activeExperimentId));
            if (active && token === requestId.current && !pendingSaveExpRef.current && !writing.current) setExperiment(latestExp);
          }
          if (TERMINAL_JOB_STATUSES.has(updatedJob.status)) {
            const idx = await fetchCompareIndex();
            if (active) setIndex(idx);
          }
        })
        .catch(() => {
          // keep polling briefly
        });
    }, 850);
    return () => {
      active = false;
      window.clearInterval(timer);
    };
  }, [activeJob, activeExperimentId, loadingPage]);

  const flushExperimentSave = useCallback((expToSave: CompareExperiment) => {
    if (pendingSaveExpRef.current === expToSave) pendingSaveExpRef.current = null;
    const token = requestId.current;
    const serial = ++latestSaveId.current;
    writing.current = true;
    saving.current = saving.current.then(async () => {
      try {
        const last = previousSave.current;
        let payload = expToSave;
        // Edits made during the preceding request share its original page snapshot.
        if (expToSave.page && last?.result.page && last.input.id === expToSave.id &&
            last.input.layoutRevision === expToSave.layoutRevision && last.input.page?.ids === expToSave.page.ids) {
          const page = last.result.page;
          payload = { ...expToSave, page, layoutRevision: last.result.layoutRevision,
            removedCaseIds: expToSave.removedCaseIds?.filter(id => page.ids.includes(id)) };
        }
        const saved = await saveCompareExperiment(expToSave.id, payload);
        previousSave.current = saved.page ? { input: expToSave, result: saved } : null;
        if (token === requestId.current && serial === latestSaveId.current && !pendingSaveExpRef.current) {
          rememberPage(saved);
          setExperiment((curr) => curr?.id === saved.id ? saved : curr);
        }
        setIndex(await fetchCompareIndex());
        return true;
      } catch (err) {
        setError(err instanceof Error ? err.message : String(err));
        return false;
      } finally {
        if (serial === latestSaveId.current) writing.current = false;
      }
    });
    return saving.current;
  }, [rememberPage]);

  const changePage = useCallback(async (page: ExperimentPageRequest) => {
    if (!experiment) return;
    const token = requestId.current;
    if (pendingSaveExpRef.current) {
      if (saveTimerRef.current) window.clearTimeout(saveTimerRef.current);
      void flushExperimentSave(pendingSaveExpRef.current);
    }
    if (await saving.current && token === requestId.current) await loadExperimentById(experiment.id, page);
  }, [experiment, flushExperimentSave, loadExperimentById]);

  const mutateExperiment = useCallback(
    (updater: (prev: CompareExperiment) => CompareExperiment, immediate = false) => {
      setExperiment((prev) => {
        if (!prev) return prev;
        const next = recomputeExperimentLocally(updater(prev));
        pendingSaveExpRef.current = next;
        if (saveTimerRef.current) window.clearTimeout(saveTimerRef.current);
        saveTimerRef.current = window.setTimeout(() => {
          if (pendingSaveExpRef.current) void flushExperimentSave(pendingSaveExpRef.current);
        }, immediate ? 0 : 350);
        return next;
      });
    },
    [flushExperimentSave],
  );

  const selectArtist = useCallback(
    async (artistId: string) => {
      setActiveArtistId(artistId);
      const artistExps = (index?.experiments ?? []).filter((e) => e.artistId === artistId);
      const nextExpId = artistExps[0]?.id ?? null;
      setActiveExperimentId(nextExpId);
      saveSelection(artistId, nextExpId);
      await loadExperimentById(nextExpId);
    },
    [index?.experiments, loadExperimentById],
  );

  const selectExperiment = useCallback(
    async (expId: string) => {
      const summary = index?.experiments.find((e) => e.id === expId);
      const nextArtistId = summary?.artistId ?? activeArtistId;
      setActiveArtistId(nextArtistId);
      setActiveExperimentId(expId);
      saveSelection(nextArtistId, expId);
      await loadExperimentById(expId);
    },
    [activeArtistId, index?.experiments, loadExperimentById],
  );

  const addArtist = useCallback(
    async (name: string, nodeRef?: string | null) => {
      const created = await createCompareArtist({ name, nodeRef });
      const newExp = await createCompareExperiment({
        artistId: created.id,
        name: "默认对比实验",
      });
      await refreshIndex(created.id, newExp.id);
      return created;
    },
    [refreshIndex],
  );

  const renameArtist = useCallback(
    async (artistId: string, name: string) => {
      await updateCompareArtist(artistId, { name });
      const idx = await fetchCompareIndex();
      setIndex(idx);
    },
    [],
  );

  const removeArtist = useCallback(
    async (artistId: string) => {
      await deleteCompareArtist(artistId);
      await refreshIndex(null, null);
    },
    [refreshIndex],
  );

  const addExperiment = useCallback(
    async (artistId: string, name: string) => {
      const created = await createCompareExperiment({ artistId, name });
      await refreshIndex(artistId, created.id);
      return created;
    },
    [refreshIndex],
  );

  const renameExperiment = useCallback(
    (name: string) => {
      mutateExperiment((prev) => ({ ...prev, name }), true);
    },
    [mutateExperiment],
  );

  const markReviewed = useCallback(async (expId: string, reviewed: boolean) => {
    try {
      await setCompareExperimentReviewed(expId, reviewed);
      setIndex((prev) => {
        if (!prev) return prev;
        const ids = new Set(prev.reviewedExperimentIds);
        if (reviewed) ids.add(expId);
        else ids.delete(expId);
        return { ...prev, reviewedExperimentIds: [...ids].sort() };
      });
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    }
  }, []);

  const removeExperiment = useCallback(
    async (expId: string) => {
      await deleteCompareExperiment(expId);
      await refreshIndex(activeArtistId, null);
    },
    [activeArtistId, refreshIndex],
  );

  const migrateLegacy = useCallback(async () => {
    setMigrating(true);
    try {
      const res = await migrateLegacyCompareWorkspace();
      await refreshIndex(null, null);
      return res;
    } finally {
      setMigrating(false);
    }
  }, [refreshIndex]);

  const addInspectedCases = useCallback(
    async (
      inspectedList: InspectedImagePayload[],
      mode: "auto_artist" | "current_experiment" = "auto_artist",
    ) => {
      if (inspectedList.length === 0) return;
      const newCases = inspectedList.map(inspectedToSourceCase);

      if (mode === "current_experiment" && experiment) {
        const { added } = filterDuplicateSourceCases(experiment.cases, newCases);
        if (added.length === 0) return;
        mutateExperiment(
          (prev) => {
            const deduped = filterDuplicateSourceCases(prev.cases, added).added;
            if (deduped.length === 0) return prev;
            return {
              ...prev,
              cases: [...prev.cases, ...deduped],
            };
          },
          true,
        );
        return;
      }

      // Group by detected artist
      const grouped = new Map<string, SourceCase[]>();
      for (const sc of newCases) {
        const key = sc.artist?.trim() || "未分类";
        const arr = grouped.get(key) ?? [];
        arr.push(sc);
        grouped.set(key, arr);
      }

      let lastArtistId = activeArtistId;
      let lastExpId = activeExperimentId;
      const currentIdx = index ?? (await fetchCompareIndex());

      for (const [artistName, artistCases] of grouped.entries()) {
        let artist: CompareArtist | undefined = currentIdx.artists.find(
          (a) => a.name.trim().toLowerCase() === artistName.toLowerCase(),
        );
        if (!artist) {
          artist = await createCompareArtist({
            name: artistName,
            coverPath: artistCases[0]?.template.sourceImage?.sourcePath ?? null,
          });
        }
        lastArtistId = artist.id;

        if (experiment && experiment.artistId === artist.id) {
          const { added } = filterDuplicateSourceCases(experiment.cases, artistCases);
          if (added.length > 0) {
            const updated = recomputeExperimentLocally({
              ...experiment,
              cases: [...experiment.cases, ...added],
            });
            await saveCompareExperiment(updated.id, updated);
          }
          lastExpId = experiment.id;
        } else {
          const existingExp = currentIdx.experiments.find((e) => e.artistId === artist!.id);
          if (existingExp) {
            const loaded = await fetchCompareExperiment(existingExp.id);
            const { added } = filterDuplicateSourceCases(loaded.cases, artistCases);
            if (added.length > 0) {
              const updated = recomputeExperimentLocally({
                ...loaded,
                cases: [...loaded.cases, ...added],
              });
              await saveCompareExperiment(updated.id, updated);
            }
            lastExpId = loaded.id;
          } else {
            const { added } = filterDuplicateSourceCases([], artistCases);
            const createdExp = await createCompareExperiment({
              artistId: artist.id,
              name: `${artistName} 对比实验`,
            });
            const updated = recomputeExperimentLocally({
              ...createdExp,
              cases: added,
            });
            await saveCompareExperiment(updated.id, updated);
            lastExpId = updated.id;
          }
        }
      }

      await refreshIndex(lastArtistId, lastExpId);
    },
    [activeArtistId, activeExperimentId, experiment, index, mutateExperiment, refreshIndex],
  );

  const importCasesFromPaths = useCallback(
    async (options: {
      paths: string[];
      recursive?: boolean;
      dryRun?: boolean;
      artistFilter?: string;
      strictArtistMatch?: boolean;
    }) => {
      if (!experiment) return null;
      const res = await importCompareCasesByPaths(experiment.id, {
        paths: options.paths,
        recursive: options.recursive ?? true,
        dryRun: options.dryRun,
        artistFilter: options.artistFilter,
        strictArtistMatch: options.strictArtistMatch,
        dedupe: true,
        skipInvalid: true,
        limit: 0,
      });
      if (!options.dryRun) {
        await refreshIndex(activeArtistId, experiment.id);
      }
      return res;
    },
    [activeArtistId, experiment, refreshIndex],
  );

  const removeCase = useCallback(
    (caseId: string) => {
      mutateExperiment((prev) => {
        const nextCells = { ...prev.cells };
        delete nextCells[caseId];
        return {
          ...prev,
          cases: prev.cases.filter((c) => c.id !== caseId),
          ...(prev.page && { removedCaseIds: [...(prev.removedCaseIds ?? []), caseId] }),
          cells: nextCells,
        };
      }, true);
    },
    [mutateExperiment],
  );

  const addVariant = useCallback(
    (partial?: Partial<VariantSpec>): string => {
      const id = makeId("var");
      mutateExperiment((prev) => {
        const nextOrder = prev.variants.length;
        const spec: VariantSpec = {
          id,
          name: partial?.name || `变体 ${nextOrder}`,
          role: partial?.role ?? (nextOrder === 0 ? "baseline" : "variant"),
          order: nextOrder,
          visible: true,
          ...partial,
        };
        return {
          ...prev,
          variants: [...prev.variants, spec],
        };
      }, true);
      return id;
    },
    [mutateExperiment],
  );

  const addSweepVariants = useCallback(
    (kind: SweepKind, expression: string) => {
      mutateExperiment((prev) => {
        const generated = createParameterSweepVariants(kind, expression, prev.variants.length);
        if (generated.length === 0) return prev;
        return {
          ...prev,
          variants: [...prev.variants, ...generated],
        };
      }, true);
    },
    [mutateExperiment],
  );

  const bindRole = useCallback((caseId: string, roleBinding: SourceCase["roleBinding"]) => {
    mutateExperiment(prev => ({
      ...prev,
      cases: prev.cases.map(c => c.id === caseId ? { ...c, roleBinding } : c),
    }), true);
  }, [mutateExperiment]);

  const updateVariant = useCallback(
    (variantId: string, patch: Partial<VariantSpec>, immediate = false) => {
      mutateExperiment(
        (prev) => ({
          ...prev,
          variants: prev.variants.map((v) => (v.id === variantId ? { ...v, ...patch } : v)),
        }),
        immediate,
      );
    },
    [mutateExperiment],
  );

  const duplicateVariant = useCallback(
    (variantId: string) => {
      mutateExperiment((prev) => {
        const target = prev.variants.find((v) => v.id === variantId);
        if (!target) return prev;
        const clone: VariantSpec = {
          ...JSON.parse(JSON.stringify(target)),
          id: makeId("var"),
          name: `${target.name} (副本)`,
          role: "variant",
          order: prev.variants.length,
        };
        return {
          ...prev,
          variants: [...prev.variants, clone],
        };
      }, true);
    },
    [mutateExperiment],
  );

  const removeVariant = useCallback(
    (variantId: string) => {
      mutateExperiment((prev) => {
        if (prev.variants.length <= 1) return prev;
        const nextCells: CompareExperiment["cells"] = {};
        for (const [cid, row] of Object.entries(prev.cells)) {
          const copy = { ...row };
          delete copy[variantId];
          nextCells[cid] = copy;
        }
        const remaining = prev.variants
          .filter((v) => v.id !== variantId)
          .map((v, i) => ({ ...v, order: i }));
        return {
          ...prev,
          variants: remaining,
          cells: nextCells,
        };
      }, true);
    },
    [mutateExperiment],
  );

  const reorderVariants = useCallback(
    (sourceIdx: number, targetIdx: number) => {
      mutateExperiment((prev) => {
        if (
          sourceIdx < 0 ||
          sourceIdx >= prev.variants.length ||
          targetIdx < 0 ||
          targetIdx >= prev.variants.length ||
          sourceIdx === targetIdx
        ) {
          return prev;
        }
        const next = [...prev.variants];
        const [moved] = next.splice(sourceIdx, 1);
        next.splice(targetIdx, 0, moved);
        return {
          ...prev,
          variants: next.map((v, i) => ({ ...v, order: i })),
        };
      }, true);
    },
    [mutateExperiment],
  );

  const rateCell = useCallback(
    async (caseId: string, variantId: string, rating: CellRating | null, expIdOverride?: string) => {
      const targetExpId = expIdOverride ?? experiment?.id;
      if (!targetExpId) return;
      if (experiment && targetExpId === experiment.id) {
        setExperiment((prev) => {
          if (!prev || prev.id !== targetExpId || (prev.page && !prev.cells[caseId])) return prev;
          const row = { ...(prev.cells[caseId] ?? {}) };
          const cell = { ...(row[variantId] ?? { status: "idle" as const }) };
          let page = prev.page;
          const stats = page?.columns?.[variantId];
          if (stats && page) {
            const next = { ...stats };
            if (cell.rating) next[cell.rating === "pass" ? "passCount" : cell.rating]--;
            if (rating) next[rating === "pass" ? "passCount" : rating]++;
            page = { ...page, columns: { ...page.columns, [variantId]: next } };
          }
          if (rating === null) {
            delete cell.rating;
          } else {
            cell.rating = rating;
          }
          row[variantId] = cell;
          return { ...prev, page, cells: { ...prev.cells, [caseId]: row } };
        });
      }
      await patchCompareCell(targetExpId, caseId, variantId, { rating });
    },
    [experiment],
  );

  const noteCell = useCallback(
    async (caseId: string, variantId: string, note: string | null, expIdOverride?: string) => {
      const targetExpId = expIdOverride ?? experiment?.id;
      if (!targetExpId) return;
      const cleaned = note?.trim() || null;
      if (experiment && targetExpId === experiment.id) {
        setExperiment((prev) => {
          if (!prev || prev.id !== targetExpId || (prev.page && !prev.cells[caseId])) return prev;
          const row = { ...(prev.cells[caseId] ?? {}) };
          const cell = { ...(row[variantId] ?? { status: "idle" as const }) };
          if (cleaned === null) {
            delete cell.note;
          } else {
            cell.note = cleaned;
          }
          row[variantId] = cell;
          return { ...prev, cells: { ...prev.cells, [caseId]: row } };
        });
      }
      await patchCompareCell(targetExpId, caseId, variantId, { note: cleaned });
    },
    [experiment],
  );

  const updateCellOverride = useCallback(
    async (caseId: string, variantId: string, cellOverride: CellOverride | null) => {
      if (!experiment) return;
      await patchCompareCell(experiment.id, caseId, variantId, { cellOverride });
      const token = requestId.current;
      const latest = await fetchCompareExperiment(experiment.id, pages.current.get(experiment.id));
      if (requestId.current === token) setExperiment((curr) => curr?.id === latest.id ? latest : curr);
    },
    [experiment],
  );

  const runCells = useCallback(
    async (cellKeys?: Array<{ caseId: string; variantId: string }>, skipCompleted = true, variantIds?: string[]) => {
      if (!experiment) return null;
      if (pendingSaveExpRef.current) {
        if (saveTimerRef.current) window.clearTimeout(saveTimerRef.current);
        await flushExperimentSave(pendingSaveExpRef.current);
        pendingSaveExpRef.current = null;
      }
      if (!(await saving.current)) return null;
      const job = await runCompareExperiment(experiment.id, { cellKeys, skipCompleted, variantIds });
      setActiveJob(job);
      const token = requestId.current;
      const latest = await fetchCompareExperiment(experiment.id, pages.current.get(experiment.id));
      if (requestId.current === token) setExperiment((curr) => curr?.id === latest.id ? latest : curr);
      return job;
    },
    [experiment, flushExperimentSave],
  );

  const cancelActiveRun = useCallback(async () => {
    if (!activeJob) return;
    const updated = await cancelCompareJob(activeJob.id);
    setActiveJob(updated);
  }, [activeJob]);

  const resumeActiveRun = useCallback(async () => {
    if (!activeJob) return;
    const updated = await resumeCompareJob(activeJob.id);
    setActiveJob(updated);
  }, [activeJob]);

  const activeArtist = useMemo(
    () => index?.artists.find((a) => a.id === activeArtistId) ?? null,
    [activeArtistId, index?.artists],
  );

  const artistExperiments = useMemo(
    () => (index?.experiments ?? []).filter((e) => e.artistId === activeArtistId),
    [activeArtistId, index?.experiments],
  );

  return {
    index,
    activeArtist,
    activeArtistId,
    activeExperimentId,
    artistExperiments,
    experiment,
    loadingIndex,
    loadingExperiment,
    loadingPage,
    changePage,
    migrating,
    error,
    setError,
    activeJob,
    refreshIndex,
    selectArtist,
    selectExperiment,
    addArtist,
    renameArtist,
    removeArtist,
    addExperiment,
    renameExperiment,
    markReviewed,
    removeExperiment,
    migrateLegacy,
    addInspectedCases,
    importCasesFromPaths,
    removeCase,
    addVariant,
    addSweepVariants,
    updateVariant,
    bindRole,
    duplicateVariant,
    removeVariant,
    reorderVariants,
    rateCell,
    noteCell,
    syncNow,
    updateCellOverride,
    runCells,
    cancelActiveRun,
    resumeActiveRun,
  };
}
