import { LayoutGrid, X } from "lucide-react";
import { useCallback, useEffect, useId, useMemo, useRef, useState } from "react";

import { apiGet, errorMessage } from "../api/client";
import type { NodeListResponse, NodeSummary } from "../api/types";
import { useNodeCovers } from "../nodes/catalog";
import {
  filterNodePickerHistory,
  loadNodePickerHistory,
  mergeHistoryAndResults,
  recordNodePickerSelection,
} from "../nodes/pickerHistory";
import type { NodeRole } from "../nodes/types";
import { NodePreviewImage } from "./NodePreviewImage";

type NodePickerProps = {
  label: string;
  role: NodeRole | "clothing" | "background";
  value: string;
  displayValue?: string;
  placeholder: string;
  onSelect: (node: NodeSummary) => void;
  onBrowse?: () => void;
  onClear: () => void;
};

const PAGE_SIZE = 20;
const DEDUPE_ROLES = new Set(["character", "action", "background", "clothing"]);

export function NodePicker({ label, role, value, displayValue, placeholder, onSelect, onClear, onBrowse }: NodePickerProps) {
  const pickerId = useId().replace(/:/g, "");
  const resultsId = `${role}-node-results-${pickerId}`;
  const rootRef = useRef<HTMLDivElement>(null);
  const resultsRef = useRef<HTMLDivElement>(null);
  const sentinelRef = useRef<HTMLDivElement>(null);
  const requestId = useRef(0);
  const activeQueryRef = useRef("");
  const [nodes, setNodes] = useState<NodeSummary[]>([]);
  const [historyNodes, setHistoryNodes] = useState<NodeSummary[]>([]);
  const [open, setOpen] = useState(false);
  const [highlight, setHighlight] = useState(-1);
  const [loading, setLoading] = useState(false);
  const [loadingMore, setLoadingMore] = useState(false);
  const [hasMore, setHasMore] = useState(false);
  const [nextOffset, setNextOffset] = useState(0);
  const [error, setError] = useState("");
  const [loadMoreError, setLoadMoreError] = useState("");
  const [text, setText] = useState(displayValue ?? value);

  useEffect(() => setText(displayValue ?? value), [displayValue, value]);

  useEffect(() => {
    if (!open) return;
    setHistoryNodes(loadNodePickerHistory(role));
    setHighlight(-1);
    const query = text === value ? "" : text.trim();
    requestId.current += 1;
    activeQueryRef.current = query;
    setNodes([]);
    setHasMore(false);
    setNextOffset(0);
    setLoading(false);
    setLoadingMore(false);
    setError("");
    setLoadMoreError("");
    const timer = window.setTimeout(() => void loadFirstPage(query), 300);
    return () => window.clearTimeout(timer);
    // loadFirstPage only depends on role and requestId, which are stable for this component.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open, role, text, value]);

  useEffect(() => {
    if (!open) return;
    function handlePointerDown(event: PointerEvent) {
      if (!rootRef.current?.contains(event.target as Node)) closeResults();
    }
    function handleKeyDown(event: KeyboardEvent) {
      if (event.key === "Escape") closeResults();
    }
    document.addEventListener("pointerdown", handlePointerDown);
    document.addEventListener("keydown", handleKeyDown);
    return () => {
      document.removeEventListener("pointerdown", handlePointerDown);
      document.removeEventListener("keydown", handleKeyDown);
    };
  }, [open, displayValue, value]);

  function closeResults() {
    requestId.current += 1;
    setText(displayValue ?? value);
    setOpen(false);
    setLoading(false);
    setLoadingMore(false);
    setError("");
    setLoadMoreError("");
  }

  const searchParams = useCallback((query: string, offset: number) => {
    const search = new URLSearchParams({
      role,
      limit: String(PAGE_SIZE),
      offset: String(offset),
    });
    if (query) search.set("q", query);
    if (DEDUPE_ROLES.has(role)) search.set("dedupe", "true");
    return search;
  }, [role]);

  async function loadFirstPage(query: string) {
    const currentRequest = ++requestId.current;
    activeQueryRef.current = query;
    setLoading(true);
    setError("");
    setLoadMoreError("");
    try {
      const result = await apiGet<NodeListResponse>(`/nodes?${searchParams(query, 0).toString()}`);
      if (currentRequest !== requestId.current) return;
      setNodes(result.nodes);
      setHasMore(result.has_more);
      setNextOffset(result.offset + result.nodes.length);
    } catch (requestError) {
      if (currentRequest !== requestId.current) return;
      setNodes([]);
      setHasMore(false);
      setError(errorMessage(requestError));
    } finally {
      if (currentRequest === requestId.current) setLoading(false);
    }
  }

  const loadNextPage = useCallback(async (force = false) => {
    if (!open || loading || loadingMore || !hasMore || (loadMoreError && !force)) return;
    const currentRequest = ++requestId.current;
    const query = activeQueryRef.current;
    const offset = nextOffset;
    setLoadingMore(true);
    setLoadMoreError("");
    try {
      const result = await apiGet<NodeListResponse>(`/nodes?${searchParams(query, offset).toString()}`);
      if (currentRequest !== requestId.current) return;
      setNodes((current) => {
        const knownRefs = new Set(current.map((node) => node.ref));
        return [...current, ...result.nodes.filter((node) => !knownRefs.has(node.ref))];
      });
      setHasMore(result.has_more);
      setNextOffset(result.offset + result.nodes.length);
    } catch (requestError) {
      if (currentRequest !== requestId.current) return;
      setLoadMoreError(errorMessage(requestError));
    } finally {
      if (currentRequest === requestId.current) setLoadingMore(false);
    }
  }, [hasMore, loadMoreError, loading, loadingMore, nextOffset, open, searchParams]);

  useEffect(() => {
    const root = resultsRef.current;
    const sentinel = sentinelRef.current;
    if (!open || !root || !sentinel || loading || loadingMore || !hasMore || loadMoreError) return;
    const observer = new IntersectionObserver(
      (entries) => {
        if (entries.some((entry) => entry.isIntersecting)) void loadNextPage();
      },
      { root, rootMargin: "48px 0px" },
    );
    observer.observe(sentinel);
    return () => observer.disconnect();
  }, [hasMore, loadMoreError, loadNextPage, loading, loadingMore, open]);

  function selectNode(node: NodeSummary) {
    requestId.current += 1;
    setHistoryNodes(recordNodePickerSelection(role, node));
    setText(node.name);
    setOpen(false);
    setLoading(false);
    setLoadingMore(false);
    setError("");
    setLoadMoreError("");
    onSelect(node);
  }

  const currentQuery = text === value ? "" : text.trim();
  const matchingHistory = useMemo(
    () => filterNodePickerHistory(historyNodes, currentQuery),
    [historyNodes, currentQuery],
  );
  const recentRefs = useMemo(
    () => new Set(matchingHistory.map((node) => node.ref)),
    [matchingHistory],
  );
  const displayNodes = useMemo(
    () => mergeHistoryAndResults(matchingHistory, nodes),
    [matchingHistory, nodes],
  );
  const lookup = useNodeCovers(role === "background" ? undefined : role, 0, !!onBrowse && open && displayNodes.length > 0, displayNodes);

  useEffect(() => {
    if (highlight < 0) return;
    resultsRef.current?.querySelectorAll('[role="option"]')[highlight]?.scrollIntoView?.({ block: "nearest" });
  }, [highlight]);

  return (
    <div className="field node-picker" ref={rootRef}>
      <span>{label}</span>
      <div className={onBrowse ? "node-picker-row with-browser" : "node-picker-row"}>
        <input
          aria-activedescendant={open && highlight >= 0 ? `${resultsId}-${highlight}` : undefined}
          aria-controls={resultsId}
          aria-expanded={open}
          aria-label={label}
          autoComplete="off"
          onChange={(event) => {
            requestId.current += 1;
            setText(event.target.value);
            setOpen(true);
          }}
          onFocus={() => setOpen(true)}
          onClick={() => setOpen(true)}
          onKeyDown={(event) => {
            if (event.nativeEvent.isComposing) return;
            if (event.key === "Tab") closeResults();
            if (event.key === "ArrowDown" || event.key === "ArrowUp") {
              event.preventDefault();
              setOpen(true);
              if (displayNodes.length) setHighlight((index) => event.key === "ArrowDown"
                ? (index + 1) % displayNodes.length : (index <= 0 ? displayNodes.length : index) - 1);
            }
            if (event.key === "Enter" && open && displayNodes[highlight] && !loading && !error) {
              event.preventDefault();
              selectNode(displayNodes[highlight]);
            }
          }}
          placeholder={placeholder}
          role="combobox"
          value={text}
        />
        {onBrowse ? (
          <button aria-label={`浏览${label}节点`} className="node-picker-browse" onClick={() => { closeResults(); onBrowse(); }} title="按目录和封面挑选" type="button"><LayoutGrid size={15} />浏览</button>
        ) : null}
        <button
          aria-label={`Clear ${label} node`}
          className="icon-button"
          disabled={!value}
          onClick={() => {
            closeResults();
            setText("");
            onClear();
          }}
          title="清除选择"
          type="button"
        >
          <X size={16} />
        </button>
      </div>
      {open ? (
        <div aria-label={`${label}节点搜索结果`} className="node-picker-results" id={resultsId} ref={resultsRef} role="listbox">
          {loading ? <div className="node-picker-message">正在搜索...</div> : null}
          {!loading && error ? <div className="node-picker-message field-error">{error}</div> : null}
          {!loading && !error && displayNodes.length === 0 ? <div className="node-picker-message">没有匹配节点</div> : null}
          {!loading && !error ? displayNodes.map((node, index) => (
            <button
              aria-label={node.name}
              aria-selected={highlight === index}
              id={`${resultsId}-${index}`}
              key={node.ref}
              onClick={(event) => { if (event.detail === 0) selectNode(node); }}
              onMouseDown={(event) => {
                event.preventDefault();
                selectNode(node);
              }}
              role="option"
              tabIndex={-1}
              title={node.relative ?? node.name}
              type="button"
            >
              <NodePreviewImage className="node-picker-thumb" hasPreview={node.has_preview ?? false} historyPath={onBrowse ? lookup(node) : undefined}
                name={node.name} nodeRef={node.ref} size={160} zoomable={false} />
              <span className="node-picker-name">{node.name}</span>
              {recentRefs.has(node.ref) ? <small className="node-badge node-badge-recent">最近</small> : null}
              {node.backends?.includes("comfyui") ? <small className="node-badge">ComfyUI</small> : null}
            </button>
          )) : null}
          {!loading && !error && hasMore ? <div aria-hidden="true" className="node-picker-sentinel" ref={sentinelRef} /> : null}
          {loadingMore ? <div className="node-picker-message node-picker-more-message">正在加载更多...</div> : null}
          {!loading && !error && loadMoreError ? (
            <div className="node-picker-more-error">
              <span>{loadMoreError}</span>
              <button
                onMouseDown={(event) => {
                  event.preventDefault();
                  void loadNextPage(true);
                }}
                type="button"
              >
                重试
              </button>
            </div>
          ) : null}
        </div>
      ) : null}
    </div>
  );
}
