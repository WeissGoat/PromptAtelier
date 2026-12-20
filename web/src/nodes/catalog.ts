import { useEffect, useMemo, useState, useSyncExternalStore } from "react";

import { apiGet, errorMessage } from "../api/client";
import type { NodePoolCandidate } from "../api/types";
import { normalizeNodeRef } from "../history/historyFilter";
import type { NodePoolSpec } from "../workspace/types";
import type { NodeRole } from "./types";

export type Source = NodePoolSpec["source"];
type CatalogEntry = { relative: string; ref: string; has_preview: boolean };
type HistoryCover = { ref: string; name: string; path: string };
export type Folder = {
  value: string;
  name: string;
  children: Folder[];
  direct: NodePoolCandidate[];
  all: NodePoolCandidate[];
};

export const roleNames = { artist: "画风", character: "角色", action: "动作", clothing: "服装" };
export const sourceNames = { folder: "文件夹", collection: "集合", glob: "Glob" };
export const byName = new Intl.Collator("zh-CN", { numeric: true, sensitivity: "base" }).compare;

export function folderPath(value: string) {
  return value.trim().replace(/\\/g, "/").replace(/^\.\/|\/+$/g, "") || ".";
}

export function sourceLabel(source: Source) {
  return source.type === "folder" && folderPath(source.value) === "." ? "根目录" : source.value;
}

export function sourceOf(type: Source["type"], value: string, recursive = false): Source {
  return { type, value, recursive, include_names: [], exclude_names: [] };
}

export function buildCatalog(role: NodeRole, entries: CatalogEntry[]) {
  const folders = new Map<string, Folder>();
  const nodes = new Map<string, NodePoolCandidate>();
  const uniqueNames = new Map<string, string | null>();
  function getFolder(value: string): Folder {
    const found = folders.get(value);
    if (found) return found;
    const name = value === "." ? "根目录" : value.slice(value.lastIndexOf("/") + 1);
    const folder: Folder = { value, name, children: [], direct: [], all: [] };
    folders.set(value, folder);
    if (value !== ".") getFolder(value.substring(0, value.lastIndexOf("/")) || ".").children.push(folder);
    return folder;
  }
  const root = getFolder(".");
  const ordered = [...entries].sort((a, b) => byName(a.relative, b.relative));
  for (const entry of ordered) {
    const parts = folderPath(entry.relative).split("/");
    const name = parts.pop()!;
    const node = { ...entry, role, name };
    nodes.set(node.ref, node);
    const key = name.toLowerCase();
    uniqueNames.set(key, uniqueNames.has(key) ? null : normalizeNodeRef(node.ref));
    let folder = root;
    root.all.push(node);
    for (const part of parts) {
      folder = getFolder(folder === root ? part : folder.value + "/" + part);
      folder.all.push(node);
    }
    folder.direct.push(node);
  }
  for (const folder of folders.values()) folder.children.sort((a, b) => byName(a.name, b.name));
  // 目录本身也可能是个节点。此时文件夹扫描会同时计入它和目录里的子节点。
  for (const node of nodes.values()) {
    const folder = folders.get(node.relative!);
    if (folder && folder !== root) {
      folder.direct.unshift(node);
      folder.all.unshift(node);
    }
  }
  return { root, folders, nodes, uniqueNames };
}

export function coverLookup(items: HistoryCover[], uniqueNames?: Map<string, string | null>) {
  const byRef = new Map<string, string>();
  const legacy = new Map<string, string>();
  const byName = new Map<string, { ref: string; path: string } | null>();
  for (const item of items) {
    const ref = normalizeNodeRef(item.ref);
    const name = item.name.trim().toLowerCase();
    if (ref) byRef.set(ref, item.path);
    if (!ref.includes("/")) legacy.set(name, item.path);
    else byName.set(name, byName.has(name) ? null : { ref, path: item.path });
  }

  return (node: Pick<NodePoolCandidate, "name" | "ref" | "relative">) => {
    const ref = normalizeNodeRef(node.ref);
    const exact = byRef.get(ref);
    if (exact) return exact;
    const relative = normalizeNodeRef(node.relative);
    if (relative.includes("/") && byRef.has(relative)) return byRef.get(relative);
    const name = node.name.trim().toLowerCase();
    const previous = byName.get(name);
    if (previous) {
      // 迁移盘符或工作目录后，优先核对完整的相对路径。跨目录搬迁只认两边都唯一的名称。
      if (relative.includes("/") && previous.ref.endsWith("/" + relative)) return previous.path;
      if (uniqueNames?.get(name) === ref) return previous.path;
    }
    return uniqueNames?.get(name) === null ? undefined : legacy.get(name);
  };
}

export type CoverLookup = ReturnType<typeof coverLookup>;
type Catalog = ReturnType<typeof buildCatalog>;

// 同一角色的多个槽位共享正在读取的目录和封面。仅在内存保留，手动刷新会跳过缓存。
function resource<T>(fetchValue: (role: NodeRole, refresh: boolean) => Promise<T>) {
  const cache = new Map<NodeRole, { at: number; promise: Promise<T>; value?: T }>();
  const listeners = new Set<() => void>();
  function subscribe(notify: () => void) {
    listeners.add(notify);
    return () => { listeners.delete(notify); };
  }
  function read(role: NodeRole, refresh: boolean) {
    const cached = cache.get(role);
    if (!refresh && cached && Date.now() - cached.at < 60_000) return cached.promise;
    const entry: { at: number; promise: Promise<T>; value?: T } = { at: Date.now(), promise: fetchValue(role, refresh), value: cached?.value };
    cache.set(role, entry);
    entry.promise.then((value) => {
      if (cache.get(role) !== entry) return;
      entry.value = value;
      listeners.forEach((notify) => notify());
    }, () => {
      if (cache.get(role) !== entry) return;
      if (cached?.value) cache.set(role, cached);
      else cache.delete(role);
    });
    return entry.promise;
  }
  return { read, subscribe, peek: (role: NodeRole) => cache.get(role)?.value };
}

const catalogs = resource<Catalog>(async (role, refresh) => {
  const result = await apiGet<{ nodes: CatalogEntry[] }>(`/node-pools/catalog?role=${role}${refresh ? "&refresh=true" : ""}`);
  return buildCatalog(role, result.nodes);
});
const covers = resource<HistoryCover[]>(async (role) => {
  const result = await apiGet<{ items: HistoryCover[] }>(`/history/node-covers?role=${role}`);
  return result.items;
});

export const cachedCatalog = catalogs.peek;
const noCover: CoverLookup = () => undefined;

export function useNodeCovers(
  role: NodeRole | undefined,
  revision = 0,
  enabled = true,
  candidates?: Pick<NodePoolCandidate, "name" | "ref" | "relative" | "has_preview">[],
): CoverLookup {
  // 任一选择器刷新后，其它已展开的成员列表和槽位也同步使用新封面。
  const history = useSyncExternalStore(covers.subscribe, () => enabled && role ? covers.peek(role) : undefined);
  const uniqueNames = useSyncExternalStore(catalogs.subscribe, () => enabled && role ? catalogs.peek(role)?.uniqueNames : undefined);
  const lookup = useMemo(() => history ? coverLookup(history, uniqueNames) : noCover, [history, uniqueNames]);
  useEffect(() => {
    if (enabled && role) void covers.read(role, revision > 0).catch(() => {
      // 历史索引不可用时仍可看节点自己的预览。
    });
  }, [role, revision, enabled]);
  useEffect(() => {
    // 快速搜索和恢复单个节点时可能还没打开节点库。只有遇到同名但路径不符的记录才补查目录。
    if (!role || !history?.length || uniqueNames || !candidates?.length) return;
    const missing = new Set(candidates.filter((node) => !node.has_preview && !lookup(node)).map((node) => node.name.trim().toLowerCase()));
    if (missing.size && history.some((item) => missing.has(item.name.trim().toLowerCase()))) {
      void catalogs.read(role, false).catch(() => { /* 无法确认来源时保留占位。 */ });
    }
  }, [role, history, uniqueNames, candidates, lookup]);
  return lookup;
}

export function useNodeCatalog(role: NodeRole, revision: number, enabled = true) {
  const [catalog, setCatalog] = useState(() => catalogs.peek(role));
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(true);
  useEffect(() => {
    if (!enabled) return;
    let active = true;
    setBusy(true);
    setError("");
    void catalogs.read(role, revision > 0).then((value) => {
      if (active) setCatalog(value);
    }).catch((reason) => {
      if (active) setError(errorMessage(reason));
    }).finally(() => {
      if (active) setBusy(false);
    });
    return () => { active = false; };
  }, [role, revision, enabled]);
  return { catalog, error, busy };
}
