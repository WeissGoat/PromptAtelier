import { AlertTriangle, ClipboardCopy, Download, FileText, LayoutGrid, RefreshCw, X } from "lucide-react";
import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";

import { ApiClientError, errorMessage } from "../api/client";
import { GenerationTasksPanel } from "../components/GenerationTasksPanel";
import { ImageDetailDialog, type ImageDetailItem } from "../components/ImageDetailDialog";
import { ActionGroupDrawer } from "../contracts/ActionGroupDrawer";
import { contractsApi } from "../contracts/api";
import {
  ContractGeneratePanel,
  DEFAULT_GENERATE_SETTINGS,
  type GenerateSettings,
} from "../contracts/ContractGeneratePanel";
import { ContractRequestPanel, EMPTY_DRAFT, readContractDraft } from "../contracts/ContractRequestPanel";
import { ContractStoryboard, DEFAULT_BOARD_FILTERS, type BoardFilters } from "../contracts/ContractStoryboard";
import { DeriveButton, DeriveContractDialog, displayResults, OriginSummary } from "../contracts/ContractHistory";
import { ContractOpening } from "../contracts/ContractOpening";
import { FrameNavigator } from "../contracts/FrameNavigator";
import { frameHash, frameTarget } from "../contracts/storyboardLink";
import { ContractSaveButton } from "../contracts/ContractSaveButton";
import { EditDiff, type EditChange } from "../contracts/EditDiff";
import { FrameCard, type FrameView } from "../contracts/FrameCard";
import { RestoreImagePrompts } from "../contracts/RestoreImagePrompts";
import { ImageVersionDiff } from "../contracts/ImageVersionDiff";
import { readSelectedFrames, readStored, STORAGE_KEYS, writeSelectedFrames, writeStored } from "../contracts/persist";
import type { ContractDetail, ContractFrame, ContractResultImage, ContractResults, ContractSummary, FormatSummary } from "../contracts/types";
import { BACKGROUND_RUNS_CHANGED } from "../generation/backgroundRun";
import { loadTileSize, type TileSize } from "../generation/tileSize";
import type { TranslateProvider } from "../styleLab/api";
import { translationStore } from "../styleLab/translations";
import "../styles/contracts.css";

const POLL_MS = 5000;
const RESULTS_POLL_MS = 10000;
const ACTIVE_KEY = "promptatelier.agent-studio.active/v1";

function readActive(): string | null {
  try {
    return window.localStorage?.getItem(ACTIVE_KEY) ?? null;
  } catch {
    return null;
  }
}

type PromptModal = { kind: "tools" | "standalone"; text: string } | null;

type ViewPrefs = { view: FrameView; showDiff: boolean; translate: boolean; board: boolean; boardFilters: BoardFilters };
const DEFAULT_VIEW: ViewPrefs = { view: "marked", showDiff: true, translate: false, board: false, boardFilters: DEFAULT_BOARD_FILTERS };

/** 上次勾选的帧里还在契约中的那些；没记录时全选。 */
function restoreSelection(contractId: string, frameIds: string[]): Set<string> {
  const saved = readSelectedFrames(contractId);
  return new Set(saved ? frameIds.filter((id) => saved.includes(id)) : frameIds);
}

export function AgentStudio() {
  const studioRef = useRef<HTMLElement>(null);
  useLayoutEffect(() => {
    const studio = studioRef.current;
    const sidebar = studio?.closest(".app-shell")?.querySelector<HTMLElement>(".sidebar");
    if (!sidebar || !studio) return;
    const measure = () => {
      const top = getComputedStyle(sidebar).flexDirection === "row" ? sidebar.getBoundingClientRect().height : 0;
      studio.style.setProperty("--ct-shell-top", `${top}px`);
    };
    measure();
    if (typeof ResizeObserver === "undefined") return;
    const observer = new ResizeObserver(measure);
    observer.observe(sidebar);
    return () => observer.disconnect();
  }, []);
  const [target] = useState(frameTarget);
  const [focusMode, setFocusMode] = useState(target?.view === "board");
  const [formats, setFormats] = useState<FormatSummary[]>([]);
  const [contracts, setContracts] = useState<ContractSummary[]>([]);
  const [draft, setDraft] = useState(readContractDraft);
  const [activeId, setActiveId] = useState<string | null>(() => target?.contract ?? readActive());
  const [detail, setDetail] = useState<ContractDetail | null>(null);
  const [failedId, setFailedId] = useState<string | null>(null);
  const [rawResults, setResults] = useState<ContractResults | null>(null);
  const results = useMemo(() => displayResults(rawResults), [rawResults]);
  const [deriveSource, setDeriveSource] = useState<ContractDetail | null>(null);
  const [resultsFailed, setResultsFailed] = useState(false);
  const resultMessage = results?.id === detail?.id && results ? undefined
    : resultsFailed ? "图片结果读取失败，稍后自动重试" : "正在读取图片结果…";
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [finished, setFinished] = useState<ContractSummary | null>(null);
  const [fileChanged, setFileChanged] = useState(false);
  const [creating, setCreating] = useState(false);
  const [saving, setSaving] = useState(false);
  const [requirementsEdit, setRequirementsEdit] = useState<{ id: string; hash: string; original: string; text: string } | null>(null);
  const [savingRequirements, setSavingRequirements] = useState(false);
  const [promptModal, setPromptModal] = useState<PromptModal>(null);
  const [importBase, setImportBase] = useState<{ id: string; hash: string } | null>(null);
  const [preview, setPreview] = useState<{ text: string; hash: string; changes: EditChange[] } | null>(null);
  const [importError, setImportError] = useState("");
  const [importSaving, setImportSaving] = useState(false);
  const [importText, setImportText] = useState("");
  const [drawerOpen, setDrawerOpen] = useState(false);
  const [initialView] = useState(() => readStored(STORAGE_KEYS.view, DEFAULT_VIEW));
  const [view, setView] = useState<FrameView>(initialView.view);
  const [showDiff, setShowDiff] = useState(initialView.showDiff);
  const [translate, setTranslate] = useState(initialView.translate);
  const [board, setBoard] = useState(target ? target.view === "board" : initialView.board);
  const [boardFilters, setBoardFilters] = useState<BoardFilters>({ ...DEFAULT_BOARD_FILTERS, ...(target?.view === "board" ? {} : initialView.boardFilters) });
  const [contractFocus, setContractFocus] = useState<string | null>(target?.view === "contract" ? target.frame : null);
  const [boardFocus, setBoardFocus] = useState<string | null>(target?.view === "board" ? target.frame : null);
  const [expandHistory, setExpandHistory] = useState(false);
  const [tileSize, setTileSize] = useState<TileSize>(loadTileSize);
  const [provider, setProvider] = useState<TranslateProvider>(translationStore.provider);
  const [selected, setSelected] = useState<Set<string>>(new Set());
  const [settings, setSettings] = useState<GenerateSettings>(() => readStored(STORAGE_KEYS.settings, DEFAULT_GENERATE_SETTINGS));
  const [pendingFrame, setPendingFrame] = useState<string | null>(null);
  const [openImages, setOpenImages] = useState<{
    items: ImageDetailItem[]; index: number;
    contractId?: string; results?: ContractResultImage[]; frameHistory?: ContractResultImage[]; restoring?: boolean;
  } | null>(null);
  const sinceRef = useRef(0);
  const resultsRequest = useRef(0);
  const detailRequest = useRef(0);
  const loadingResults = useRef<string | null>(null);
  const statusRef = useRef<Map<string, string>>(new Map());
  const restoredRef = useRef<string | null>(null);
  const detailRef = useRef<ContractDetail | null>(null);
  detailRef.current = detail;
  const activeIdRef = useRef(activeId);
  activeIdRef.current = activeId;

  const rememberStatuses = useCallback((items: ContractSummary[]) => {
    items.forEach((item) => statusRef.current.set(item.id, item.status));
  }, []);

  const loadList = useCallback(async () => {
    const data = await contractsApi.list();
    setContracts(data.contracts);
    rememberStatuses(data.contracts);
    sinceRef.current = data.now;
  }, [rememberStatuses]);

  const loadDetail = useCallback(async (id: string) => {
    const request = ++detailRequest.current;
    setFailedId(null);
    try {
      const data = await contractsApi.get(id);
      if (activeIdRef.current !== id || detailRequest.current !== request) return null;
      setDetail(data);
      setFileChanged(false);
      setError("");
      return data;
    } catch (err) {
      if (activeIdRef.current !== id || detailRequest.current !== request) return null;
      setError(errorMessage(err));
      setFailedId(id);
      setDetail(null);
      return null;
    }
  }, []);

  const loadResults = useCallback(async (id: string) => {
    const request = ++resultsRequest.current;
    loadingResults.current = id;
    try {
      const data = await contractsApi.results(id);
      if (activeIdRef.current === id && resultsRequest.current === request) {
        // 没有出图或选图变化时，避免轮询触发整份契约的重新渲染。
        setResults(current => current?.id === id && JSON.stringify(current) === JSON.stringify(data) ? current : data);
        setResultsFailed(false);
      }
    } catch {
      if (activeIdRef.current === id && resultsRequest.current === request) setResultsFailed(true);
    } finally {
      if (resultsRequest.current === request) loadingResults.current = null;
    }
  }, []);

  useEffect(() => {
    let cancelled = false;
    queueMicrotask(() => {
      if (cancelled) return;
      contractsApi.formats().then(setFormats).catch((err) => setError(errorMessage(err)));
      loadList().catch((err) => setError(errorMessage(err)));
    });
    return () => { cancelled = true; };
  }, [loadList]);

  useEffect(() => {
    try {
      if (activeId) window.localStorage?.setItem(ACTIVE_KEY, activeId);
    } catch {
      // 记不住也不影响使用。
    }
    setSelected(new Set());
    setResults(null);
    setResultsFailed(false);
    setDetail(current => current?.id === activeId ? current : null);
    setFailedId(null);
    if (!activeId) return;
    restoredRef.current = null;
    // StrictMode 会先挂载再清理。等本次挂载确定有效，再发出较重的详情和图片请求。
    let cancelled = false;
    queueMicrotask(() => {
      if (cancelled) return;
      void loadDetail(activeId).then((data) => {
        if (cancelled || !data?.frames) return;
        setSelected(restoreSelection(activeId, data.frames.map((frame) => frame.id)));
        restoredRef.current = activeId;
      });
      void loadResults(activeId);
    });
    return () => { cancelled = true; };
  }, [activeId, loadDetail, loadResults]);

  useEffect(() => {
    function followLink() {
      const link = frameTarget();
      if (link) {
        setActiveId(link.contract);
        setBoard(link.view === "board");
        setContractFocus(link.view === "contract" ? link.frame : null);
        setBoardFocus(link.view === "board" ? link.frame : null);
        if (link.view === "board") {
          setFocusMode(true);
          setBoardFilters(DEFAULT_BOARD_FILTERS);
        }
      } else if (window.location.hash === "#/agent") {
        setBoard(false);
        setBoardFocus(null);
      }
    }
    window.addEventListener("hashchange", followLink);
    return () => window.removeEventListener("hashchange", followLink);
  }, []);

  useLayoutEffect(() => {
    if (board || !contractFocus || detail?.id !== activeId) return;
    const card = document.getElementById(`frame-${contractFocus}`);
    if (!card) return;
    const align = () => {
      const margin = parseFloat(getComputedStyle(card).scrollMarginTop) || 0;
      if (Math.abs(card.getBoundingClientRect().top - margin) > 1) {
        card.scrollIntoView?.({ block: "start", behavior: "instant" });
      }
    };
    align();
    if (!window.matchMedia?.("(prefers-reduced-motion: reduce)").matches) {
      card.animate?.([{ boxShadow: "inset 3px 0 var(--accent)" }, { boxShadow: "inset 3px 0 transparent" }], 1200);
    }
    // 上方帧的标记、差异和缩略图分批就绪，等布局稳定时保持定位。用户一操作就交还滚动控制。
    if (typeof ResizeObserver === "undefined") { setContractFocus(null); return; }
    const observer = new ResizeObserver(align);
    observer.observe(card.parentElement!);
    const events = ["wheel", "pointerdown", "touchstart", "keydown"];
    const release = () => { observer.disconnect(); setContractFocus(null); };
    for (const name of events) window.addEventListener(name, release, { passive: true, capture: true });
    return () => {
      observer.disconnect();
      for (const name of events) window.removeEventListener(name, release, true);
    };
  }, [activeId, board, contractFocus, detail]);

  function openBoard(frame = "", history = false) {
    if (!detail) return;
    setExpandHistory(history);
    window.location.hash = frameHash(detail.id, "board", frame);
    setBoard(true);
    setBoardFocus(frame || null);
  }

  function showContractFrame(frame = "") {
    if (!detail) return;
    const hash = frameHash(detail.id, "contract", frame);
    if (window.location.hash !== hash) window.history.pushState(null, "", hash);
    setContractFocus(frame || null);
    setBoard(false);
  }

  function openContract(id: string) {
    if (frameTarget()) window.history.pushState(null, "", frameHash(id, "contract"));
    setActiveId(id);
  }

  useEffect(() => writeStored(STORAGE_KEYS.draft, draft), [draft]);
  useEffect(() => writeStored(STORAGE_KEYS.settings, settings), [settings]);
  useEffect(
    () => writeStored(STORAGE_KEYS.view, { view, showDiff, translate, board, boardFilters }),
    [view, showDiff, translate, board, boardFilters],
  );
  // 切换契约时勾选会先清空再恢复；恢复完之前不写，免得把记录覆盖成空。
  useEffect(() => {
    if (activeId && restoredRef.current === activeId) writeSelectedFrames(activeId, [...selected]);
  }, [activeId, selected]);

  // §5.5：每 5 秒问一次哪些契约变了；pending → done 时提示，正在看的契约被改时提示重新载入。
  useEffect(() => {
    const timer = window.setInterval(async () => {
      if (document.hidden) return;
      try {
        const data = await contractsApi.index(sinceRef.current);
        sinceRef.current = data.now;
        if (!data.changed.length && data.ids.length === statusRef.current.size) return;
        const current = detailRef.current;
        for (const item of data.changed) {
          const before = statusRef.current.get(item.id);
          if (current && item.id === current.id && item.mtime > current.file.mtime + 1e-6) {
            if (current.request.status === "pending") void loadDetail(item.id);
            else setFileChanged(true);
          } else if (before === "pending" && item.status === "done") {
            setFinished(item);
          }
        }
        await loadList();
      } catch {
        // 后端暂时不可用时下一轮再试。
      }
    }, POLL_MS);
    return () => window.clearInterval(timer);
  }, [loadDetail, loadList]);

  useEffect(() => {
    if (!activeId) return;
    const refresh = () => void loadResults(activeId);
    const timer = window.setInterval(() => {
      if (!document.hidden && loadingResults.current !== activeId) refresh();
    }, RESULTS_POLL_MS);
    window.addEventListener(BACKGROUND_RUNS_CHANGED, refresh);
    return () => {
      window.clearInterval(timer);
      window.removeEventListener(BACKGROUND_RUNS_CHANGED, refresh);
    };
  }, [activeId, loadResults]);

  async function createContract() {
    if (!draft.characters.length) return;
    setCreating(true);
    setError("");
    try {
      const created = await contractsApi.create({
        ...(draft.actionGroups.length > 1
          ? { action_groups: draft.actionGroups.map(group => group.ref) }
          : { action_group: draft.actionGroups[0]?.ref ?? null }),
        characters: draft.characters.map((item) => item.ref),
        clothing: draft.clothing?.ref ?? null,
        background: draft.background?.ref ?? null,
        requirements: draft.requirements,
        target_format: draft.targetFormat,
        options: { keep_order: draft.keepOrder, allow_new_frames: draft.allowNewFrames, max_new_frames: draft.maxNewFrames },
      });
      // Keep any edits made while the request was in flight.
      setDraft(current => current === draft ? EMPTY_DRAFT : current);
      await loadList();
      if (frameTarget()) window.history.pushState(null, "", frameHash(created.id, "contract"));
      setActiveId(created.id);
      setDetail(created);
      await showPrompt(created.id, "tools");
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setCreating(false);
    }
  }

  async function showPrompt(id: string, kind: "tools" | "standalone") {
    try {
      setPromptModal({ kind, text: await contractsApi.prompt(id, kind) });
    } catch (err) {
      setError(errorMessage(err));
    }
  }

  async function refreshList(pull: boolean) {
    try {
      const data = await contractsApi.refresh(pull);
      setContracts(data.contracts);
      rememberStatuses(data.contracts);
      const report = data.pull as { ok?: boolean; error?: string; skipped?: string } | null;
      if (pull) setNotice(report?.ok === false ? `动作库拉取失败：${report.error ?? ""}` : "已拉取动作库并重新扫描");
      if (activeId) await loadDetail(activeId);
    } catch (err) {
      setError(errorMessage(err));
    }
  }

  function openImport() {
    if (!detail) { setError("请先打开要导入的契约。"); return; }
    setImportBase({ id: detail.id, hash: detail.file.hash });
    setPreview(null);
    setImportError("");
  }

  useEffect(() => {
    if (!importBase || !importText.trim()) return;
    let active = true;
    const timer = window.setTimeout(async () => {
      try {
        const data = await contractsApi.previewImport(importBase.id, importText, importBase.hash);
        if (active) setPreview({ text: importText, hash: importBase.hash, changes: data.changes });
      } catch (err) {
        if (active) {
          setImportError(errorMessage(err));
          if (err instanceof ApiClientError && err.status === 409) void loadDetail(importBase.id);
        }
      }
    }, 300);
    return () => { active = false; window.clearTimeout(timer); };
  }, [importBase, importText, loadDetail]);

  async function submitImport() {
    if (!importBase || !preview || preview.text !== importText || preview.hash !== importBase.hash || importSaving) return;
    setImportSaving(true);
    try {
      const data = await contractsApi.importFrames(importBase.id, importText, importBase.hash);
      setDetail(data);
      void loadResults(importBase.id);
      setSelected(new Set(data.frames.map((frame) => frame.id)));
      setImportBase(null);
      setImportText("");
      setNotice(`已导入 ${data.frames.length} 帧并写回契约文件`);
      await loadList();
    } catch (err) {
      setImportError(errorMessage(err));
      if (err instanceof ApiClientError && err.status === 409) void loadDetail(importBase.id);
    } finally {
      setImportSaving(false);
    }
  }

  async function saveRequirements() {
    if (!requirementsEdit || requirementsEdit.id !== activeId || savingRequirements) return;
    const { id, hash, text } = requirementsEdit;
    setSavingRequirements(true);
    setError("");
    try {
      const data = await contractsApi.saveRequirements(id, text, hash);
      if (activeIdRef.current === id) {
        setDetail(data);
        setFileChanged(false);
        setNotice("已保存定制要求，请检查计划和帧是否需要同步更新。");
      }
      setRequirementsEdit((current) => current?.id === id ? null : current);
    } catch (err) {
      if (err instanceof ApiClientError && err.status === 409) await loadDetail(id);
      if (activeIdRef.current === id) setError(errorMessage(err));
    } finally {
      setSavingRequirements(false);
    }
  }

  async function saveFrame(frameId: string, prompts: Record<string, string>, hash: string, ...options: [newShot?: boolean, stage?: string]): Promise<boolean> {
    if (!detail) return false;
    setSaving(true);
    try {
      const updated = await contractsApi.saveFrame(detail.id, frameId, prompts, hash, ...options);
      if (activeIdRef.current !== detail.id) return false;
      setDetail(updated);
      setFileChanged(false);
      await loadResults(detail.id);
      return activeIdRef.current === detail.id;
    } catch (err) {
      if (err instanceof ApiClientError && err.status === 409) await loadDetail(detail.id);
      setError(errorMessage(err));
      return false;
    } finally {
      setSaving(false);
    }
  }

  async function togglePick(image: ContractResultImage) {
    if (!detail) return;
    try {
      await contractsApi.updatePicks(detail.id, image.frame_id, image.picked ? { remove: [image.path] } : { add: [image.path] });
      await loadResults(detail.id);
    } catch (err) {
      setError(errorMessage(err));
    }
  }

  function openFrameImages(frame: ContractFrame, images: ContractResultImage[], index: number) {
    const order = detail ? detail.frames.findIndex((item) => item.id === frame.id) + 1 : 0;
    const framePrefix = order > 0 ? `#${order} ${frame.id}` : frame.id;
    setOpenImages({
      contractId: detail?.id,
      results: images,
      frameHistory: (results?.id === detail?.id ? results?.frames[frame.id] ?? images : images)
        .flatMap(image => [image, ...(image.otherRecords ?? [])]),
      items: images.map((image) => ({
        path: image.path,
        label: `${framePrefix} · ${image.artist ?? ""}${image.seed !== undefined && image.seed !== null ? ` · seed ${image.seed}` : ""}${image.source_contract_id ? " · 来自 " + image.source_contract_id : ""}`,
        badge: image.current ? (image.picked ? "已采用" : undefined) : "提示词已改",
      })),
      index,
    });
  }

  const handleBoardFocus = useCallback(() => { setBoardFocus(null); setExpandHistory(false); }, []);

  function locateFrame(frameId: string) {
    setContractFocus(frameId);
  }

  const issuesByFrame = useMemo(() => {
    const map = new Map<string, NonNullable<ContractDetail["issues"]>>();
    detail?.issues?.forEach((issue) => {
      const key = issue.frame_id ?? "";
      map.set(key, [...(map.get(key) ?? []), issue]);
    });
    return map;
  }, [detail]);

  const coverage = detail?.coverage;
  const contractIssues = issuesByFrame.get("") ?? [];

  const showBoard = board && detail?.id === activeId && detail !== null && !detail.parse_error;
  const imageResults = detail?.id === activeId && openImages?.contractId === activeId ? openImages?.results : undefined;
  const restoreImage = openImages?.restoring ? imageResults?.[openImages.index] : undefined;
  const restoreFrame = restoreImage && detail?.frames?.find(frame => frame.id === restoreImage.frame_id);

  return (
    <main ref={studioRef} className={showBoard ? `studio-grid agent-studio is-board${focusMode ? " is-focused" : ""}` : "studio-grid agent-studio"}>
      {showBoard && detail ? (
        <ContractStoryboard
          key={detail.id}
          detail={detail}
          onDerive={() => setDeriveSource(detail)}
          filters={boardFilters}
          focusFrame={boardFocus}
          expandHistory={expandHistory}
          focusMode={focusMode}
          onToggleFocus={() => setFocusMode(!focusMode)}
          onBack={showContractFrame}
          onFiltersChange={setBoardFilters}
          onFocusHandled={handleBoardFocus}
          onGenerate={(id) => { setFocusMode(false); setPendingFrame(id); }}
          onOpenImage={openFrameImages}
          onTileSizeChange={setTileSize}
          onTogglePick={(image) => void togglePick(image)}
          resultMessage={resultMessage}
          results={rawResults?.id === detail.id ? rawResults : null}
          tileSize={tileSize}
        />
      ) : (
      <>
      <ContractRequestPanel
        activeId={activeId}
        source={detail && detail.id === activeId && !detail.parse_error ? detail : null}
        contracts={contracts}
        creating={creating}
        draft={draft}
        formats={formats}
        onChange={setDraft}
        onCreate={() => void createContract()}
        onImportNew={openImport}
        onOpen={openContract}
        onRefresh={(pull) => void refreshList(pull)}
      />

      <section aria-label="契约查看" className="panel ct-middle">
        {detail && !detail.parse_error && detail.frames.length > 0 && (
          <FrameNavigator key={detail.id} frames={detail.frames} view="contract" onJump={showContractFrame} />
        )}
        {finished ? (
          <div className="ct-banner ct-banner-ok">
            Agent 已完成：{finished.title || finished.id}
            <button className="btn-sm" onClick={() => { openContract(finished.id); setFinished(null); }} type="button">打开</button>
            <button aria-label="关闭提示" className="icon-button btn-ghost btn-sm" onClick={() => setFinished(null)} type="button"><X size={13} /></button>
          </div>
        ) : null}
        {notice ? (
          <div className="ct-banner">
            {notice}
            <button aria-label="关闭提示" className="icon-button btn-ghost btn-sm" onClick={() => setNotice("")} type="button"><X size={13} /></button>
          </div>
        ) : null}
        {error ? (
          <div className="ct-banner ct-banner-error">
            {error}
            <button aria-label="关闭错误" className="icon-button btn-ghost btn-sm" onClick={() => setError("")} type="button"><X size={13} /></button>
          </div>
        ) : null}

        {activeId && activeId !== detail?.id ? (
          failedId === activeId
            ? <button type="button" onClick={() => void loadDetail(activeId)}>重新读取契约</button>
            : <ContractOpening key={activeId} id={activeId} summary={contracts.find(item => item.id === activeId)}
                frame={board ? boardFocus : contractFocus} />
        ) : !detail ? (
          <div className="ct-empty">
            <FileText size={28} />
            <p>在左侧选角色（动作组可选，留空为自由 / 跨组编排）、写定制要求后「新建并生成要求」，把要求 prompt 复制给外部 agent；或打开一份历史契约。</p>
          </div>
        ) : detail.parse_error ? (
          <div className="ct-empty">
            <AlertTriangle size={24} />
            <p>契约文件无法解析：{detail.parse_error}</p>
            <pre className="ct-raw">{detail.text}</pre>
          </div>
        ) : (
          <>
            <header className="ct-head">
              <div className="ct-head-title">
                <h2>{detail.request.title || detail.request.nodes.action_groups?.map(group => group.ref).join(" → ") || detail.request.nodes.action_group?.ref || detail.id}</h2>
                <div className="ct-row">
                  <span className={`ct-pill ct-status-${detail.request.status}`}>{detail.request.status === "done" ? "已完成" : "等待 Agent"}</span>
                  <span className="chip">{detail.profile.label || detail.profile.id}</span>
                  {coverage ? (
                    <button
                      className="ct-coverage"
                      onClick={() => setDrawerOpen(true)}
                      title="动作组成员数 · 跨组借用 · 新增帧 · 未使用成员；点击打开动作组参考"
                      type="button"
                    >
                      动作组 {coverage.total}
                      {coverage.external_frames?.length ? <b className="ct-plus">跨组 {coverage.external_frames.length}</b> : null}
                      {coverage.custom_frames.length ? <b className="ct-plus">+{coverage.custom_frames.length}</b> : null}
                      {coverage.missing.length ? <b className="ct-minus">−{coverage.missing.length}</b> : null}
                    </button>
                  ) : Object.keys(detail.sources.references).length ? (
                    <button
                      className="ct-coverage"
                      onClick={() => setDrawerOpen(true)}
                      title="无主动作组；点击查看本契约引用的动作节点"
                      type="button"
                    >
                      引用动作 {Object.keys(detail.sources.references).length}
                    </button>
                  ) : null}
                  <span className={detail.issue_counts.error ? "ct-pill ct-pill-err" : "ct-pill ct-pill-ok"}>
                    {detail.issue_counts.error} 错误 · {detail.issue_counts.warn} 警告
                  </span>
                </div>
                <small className="mono ct-wrap" title={detail.file.path}>{detail.id}</small>
                <OriginSummary detail={detail} results={results?.id === detail.id ? results : null} />
              </div>
              <div className="ct-row ct-head-actions">
                <button className="btn-sm" onClick={() => openBoard()} title="每帧一行，看整组的全部出图结果" type="button"><LayoutGrid size={13} /> 结果故事板</button>
                <DeriveButton detail={detail} onOpen={() => setDeriveSource(detail)} />
                <button className="btn-sm" onClick={() => void showPrompt(detail.id, "tools")} type="button"><ClipboardCopy size={13} /> 工具版 prompt</button>
                <button className="btn-sm" onClick={() => void showPrompt(detail.id, "standalone")} type="button"><ClipboardCopy size={13} /> 自包含版 prompt</button>
                <button className="btn-sm" onClick={openImport} type="button"><Download size={13} /> 导入</button>
                <button
                  className="btn-sm"
                  onClick={(event) => void (event.shiftKey ? refreshList(true) : loadDetail(detail.id))}
                  title="重新载入；按住 Shift 先 git pull 动作库"
                  type="button"
                >
                  <RefreshCw size={13} /> 刷新
                </button>
              </div>
            </header>

            {fileChanged ? (
              <div className="ct-banner ct-banner-warn">
                文件已被外部修改
                <button className="btn-sm" onClick={() => void loadDetail(detail.id)} type="button">重新载入</button>
              </div>
            ) : null}
            {detail.stale.length ? (
              <div className="ct-banner ct-banner-warn">
                来源已更新：{detail.stale.map((item) => item.ref).join("、")}。标记和 diff 用的是节点的当前内容。
              </div>
            ) : null}
            <section className="ct-requirements-editor" aria-label="定制要求">
              {requirementsEdit?.id === detail.id ? (
                <>
                  <textarea aria-label="当前契约的定制要求" className="ct-requirements-input" disabled={savingRequirements} rows={4}
                    value={requirementsEdit.text}
                    onChange={(event) => setRequirementsEdit({ ...requirementsEdit, text: event.target.value })} />
                  <EditDiff label="本次修改 · 定制要求" before={requirementsEdit.original} after={requirementsEdit.text} />
                  {detail.file.hash !== requirementsEdit.hash && <button onClick={() => setRequirementsEdit({
                    ...requirementsEdit, hash: detail.file.hash, original: detail.request.requirements,
                  })} type="button">保留草稿，与磁盘最新版对照</button>}
                  <div className="ct-row">
                    <ContractSaveButton className="primary" title="确认保存定制要求"
                      changes={[{ label: "定制要求", before: requirementsEdit.original, after: requirementsEdit.text }]}
                      disabled={savingRequirements || saving || detail.file.hash !== requirementsEdit.hash} onSave={saveRequirements}>保存定制要求</ContractSaveButton>
                    <button disabled={savingRequirements} onClick={() => setRequirementsEdit(null)} type="button">取消</button>
                  </div>
                </>
              ) : (
                <>
                  {detail.request.requirements ? <blockquote className="ct-requirements">{detail.request.requirements}</blockquote> : null}
                  <button disabled={savingRequirements} onClick={() => setRequirementsEdit({ id: detail.id, hash: detail.file.hash, original: detail.request.requirements, text: detail.request.requirements })} type="button">
                    {detail.request.requirements ? "编辑定制要求" : "添加定制要求"}
                  </button>
                </>
              )}
            </section>
            {detail.preamble ? (
              <details className="ct-plan">
                <summary>计划区</summary>
                <pre className="ct-raw">{detail.preamble}</pre>
              </details>
            ) : null}
            {contractIssues.length ? (
              <ul className="ct-issues">
                {contractIssues.map((issue, index) => (
                  <li className={`ct-issue ct-issue-${issue.severity}`} key={index}><b>{issue.validator}</b> {issue.message}</li>
                ))}
              </ul>
            ) : null}

            <div className="ct-toolbar">
              <div className="ct-seg" role="group" aria-label="视图">
                {(["marked", "raw", "source"] as const).map((key) => (
                  <button aria-pressed={view === key} className={view === key ? "on" : ""} key={key} onClick={() => setView(key)} type="button">
                    {{ marked: "标记", raw: "原文", source: "来源原文" }[key]}
                  </button>
                ))}
              </div>
              <label className="ct-check"><input checked={showDiff} onChange={(event) => setShowDiff(event.target.checked)} type="checkbox" /> 显示 Diff</label>
              <label className="ct-check">
                翻译
                <select
                  aria-label="翻译来源"
                  onChange={(event) => {
                    const next = event.target.value as TranslateProvider;
                    translationStore.setProvider(next);
                    setProvider(next);
                  }}
                  value={provider}
                >
                  <option value="google">谷歌翻译</option>
                  <option value="llm">AI 翻译</option>
                </select>
              </label>
              <label className="ct-check"><input checked={translate} onChange={(event) => setTranslate(event.target.checked)} type="checkbox" /> 译文</label>
              <span className="ct-legend">
                <i className="origin-character origin-c1" />角色 <i className="origin-action" />动作 <i className="origin-clothing" />服装
                <i className="origin-background" />背景 <i className="origin-reference" />参考 <i className="origin-added" />新增
              </span>
            </div>

            {!detail.frames.length ? (
              <div className="ct-empty">
                <p>还没有帧。把要求 prompt 复制给外部 agent：有仓库的 agent 会直接写契约文件（这里每 5 秒检查一次）；纯对话的 agent 输出后点「导入」粘贴。</p>
              </div>
            ) : (
              <div className="ct-frames">
                {detail.frames.map((frame, index) => (
                  <FrameCard
                    frame={frame}
                    focused={frame.id === contractFocus}
                    order={index + 1}
                    totalFrames={detail.frames.length}
                    issues={issuesByFrame.get(frame.id) ?? []}
                    key={frame.id}
                    onGenerate={() => setPendingFrame(frame.id)}
                    onOpenImage={(images, index) => openFrameImages(frame, images, index)}
                    fileHash={detail.file.hash}
                    onSave={(...args) => saveFrame(frame.id, ...args)}
                    onTogglePick={(image) => void togglePick(image)}
                    onViewAll={() => openBoard(frame.id)}
                    onViewHistory={() => openBoard(frame.id, true)}
                    onToggleSelect={() => setSelected((current) => {
                      const next = new Set(current);
                      if (next.has(frame.id)) next.delete(frame.id);
                      else next.add(frame.id);
                      return next;
                    })}
                    resultMessage={resultMessage}
                    results={results?.id === detail.id ? results.frames[frame.id] ?? [] : []}
                    saving={saving}
                    selected={selected.has(frame.id)}
                    showDiff={showDiff}
                    sources={detail.sources}
                    translate={translate}
                    view={view}
                  />
                ))}
              </div>
            )}
          </>
        )}
      </section>
      </>
      )}

      <div className="ct-right-column">
        <ContractGeneratePanel
          detail={detail && !detail.parse_error ? detail : null}
          onChange={setSettings}
          onPendingHandled={() => setPendingFrame(null)}
          onSelectAll={(all) => setSelected(all && detail ? new Set(detail.frames.map((frame) => frame.id)) : new Set())}
          onSubmitted={setNotice}
          pendingFrame={pendingFrame}
          selected={selected}
          settings={settings}
        />
        {activeId ? (
          <GenerationTasksPanel key={activeId} contractId={activeId} onOpenImage={setOpenImages} />
        ) : (
          <div className="task-empty">选择契约后，这里会显示它的出图任务。</div>
        )}
      </div>

      {drawerOpen && detail && !detail.parse_error ? (
        <ActionGroupDrawer detail={detail} onClose={() => setDrawerOpen(false)} onLocate={locateFrame} />
      ) : null}

      {promptModal ? (
        <div aria-label="要求 prompt" aria-modal="true" className="ct-modal" role="dialog">
          <div className="ct-modal-card">
            <header className="panel-title">
              <h2>{promptModal.kind === "tools" ? "工具版要求 prompt" : "自包含版要求 prompt"}</h2>
              <button aria-label="关闭" className="icon-button" onClick={() => setPromptModal(null)} type="button"><X size={16} /></button>
            </header>
            <p className="muted">
              {promptModal.kind === "tools"
                ? "给能访问 PromptAtelier 仓库和动作库的 agent：它直接编辑契约文件，写完把 status 改成 done，这里会自动刷新。"
                : "给纯对话的 agent：素材已内嵌。它输出帧内容后，点「导入」粘贴回来。"}
            </p>
            <div className="ct-row">
              <button className={promptModal.kind === "tools" ? "btn-sm primary" : "btn-sm"} onClick={() => detail && void showPrompt(detail.id, "tools")} type="button">工具版</button>
              <button className={promptModal.kind === "standalone" ? "btn-sm primary" : "btn-sm"} onClick={() => detail && void showPrompt(detail.id, "standalone")} type="button">自包含版</button>
              <button
                className="btn-sm"
                onClick={() => {
                  void navigator.clipboard?.writeText(promptModal.text);
                  setNotice("已复制要求 prompt");
                }}
                type="button"
              >
                <ClipboardCopy size={13} /> 复制
              </button>
            </div>
            <textarea className="ct-modal-text" readOnly value={promptModal.text} />
          </div>
        </div>
      ) : null}

      {deriveSource && <DeriveContractDialog source={deriveSource} results={results?.id === deriveSource.id ? results : null}
        onClose={() => setDeriveSource(null)}
        onCreated={id => {
          setDeriveSource(null);
          setActiveId(id);
          window.location.hash = frameHash(id, board ? "board" : "contract");
          void loadList().catch(err => setError(errorMessage(err)));
        }} />}

      {importBase ? (
        <div aria-label="导入帧内容" aria-modal="true" className="ct-modal" role="dialog">
          <div className="ct-modal-card">
            <header className="panel-title">
              <h2>导入帧内容</h2>
              <button aria-label="关闭" className="icon-button" onClick={() => setImportBase(null)} type="button"><X size={16} /></button>
            </header>
            <p className="muted">粘贴外部 agent 输出的契约正文（计划区 + 帧，也兼容仅帧内容；包在 Markdown 代码块里也可以）。携带计划时一并替换，仅帧内容会保留已有计划。复核报告和裁决请单独保存，不要粘贴在正文中。导入会校验并标记 done，不代表已完成子 Agent 复核。</p>
            <textarea disabled={importSaving} className="ct-modal-text" onChange={(event) => { setImportText(event.target.value); setPreview(null); setImportError(""); }} placeholder="## f01 标题&#10;source: …" value={importText} />
            {importError && <p role="alert">{importError}</p>}
            {detail && detail.file.hash !== importBase.hash && <button type="button" onClick={openImport}>保留草稿，与磁盘最新版对照</button>}
            {preview?.text === importText && preview.hash === importBase.hash && <div className="ct-import-changes">
              {preview.changes.length === 0 && "内容一致"}
              {preview.changes.map(change => <details key={change.label}><summary>
                {change.before ? change.after ? "修改" : "移除" : "新增"} · {change.label}
              </summary><EditDiff {...change} /></details>)}
            </div>}
            <div className="ct-row">
              <ContractSaveButton className="primary" title="确认导入契约" changes={preview?.changes ?? []}
                disabled={importSaving || preview?.text !== importText || preview?.hash !== detail?.file.hash || !!importError} onSave={submitImport}>导入并校验</ContractSaveButton>
              <button onClick={() => setImportBase(null)} type="button">取消</button>
            </div>
          </div>
        </div>
      ) : null}

      {openImages && restoreImage && restoreFrame && detail ? <RestoreImagePrompts
        contractId={detail.id} frame={restoreFrame} sources={detail.sources} profile={detail.profile} fileHash={detail.file.hash}
        image={restoreImage} saveError={error}
        onBack={() => setOpenImages({ ...openImages, restoring: false })}
        onSave={async (prompts, hash) => {
          setError("");
          if (!await saveFrame(restoreFrame.id, prompts, hash)) return;
          setOpenImages(null);
          setNotice(`已回退 ${restoreFrame.id} 的提示词`);
        }}
      /> : openImages ? <ImageDetailDialog initialIndex={openImages.index} items={openImages.items} onClose={() => setOpenImages(null)}
        renderImageDetails={index => {
          const image = imageResults?.[index];
          const frame = image && detail?.frames.find(f => f.id === image.frame_id);
          if (!image || !frame || !detail || !openImages.frameHistory) return null;
          return <>
            {!!image.otherRecords?.length && <details className="ct-attempts">
              <summary>此图的 {image.otherRecords.length + 1} 条生成记录</summary>
              {[image, ...image.otherRecords].map((record, i) => <div key={record.record_id ?? i}>
                {new Date(record.created_at * 1000).toLocaleString()} · {record.source_contract_id || "本契约"} · {record.run} · {record.artist}
                {record.reused && " · 复用"}{record.source_picked && " · 来源已采用"}
              </div>)}
            </details>}
            <ImageVersionDiff key={JSON.stringify([detail.id, image.run, image.path, image.prompt_hash])}
              detail={detail} frame={frame} image={image} history={openImages.frameHistory} />
          </>;
        }}
        renderImageAction={index => {
          const image = imageResults?.[index];
          if (!image || image.current) return null;
          const locked = detail?.frames.find(frame => frame.id === image.frame_id)?.locked;
          return <button type="button" className="btn-sm" disabled={!image.prompt_hash || locked}
            title={locked ? "此帧已锁定" : image.prompt_hash ? "预览此图与当前帧的提示词差异" : "此图缺少提示词版本记录"}
            onClick={() => { setError(""); setOpenImages({ ...openImages, index, restoring: true }); }}>
            {image.source_contract_id ? "把提示词用于本帧" : "回退到此图提示词"}
          </button>;
        }}
      /> : null}
    </main>
  );
}
