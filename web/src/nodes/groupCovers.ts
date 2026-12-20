import { useSyncExternalStore } from "react";

import { imageUrl, nodePreviewUrl, thumbUrl } from "../api/client";
import type { NodePoolCandidate } from "../api/types";
import { listAllPoolNodes } from "../randomNodes/api";
import { createDefaultNodePoolSpec } from "../randomNodes/spec";
import type { NodeRole } from "./types";
import { folderPath, type CoverLookup, type Source } from "./catalog";

export type GroupCover = { kind: "preview" | "history" | "local"; value: string; fallbackHistory?: string };

// 封面属于来源。临时过滤、勾选、顺序位置和 Compare 槽位都不会改变封面。
export function coverKey(role: NodeRole, source: Pick<Source, "type" | "value">) {
  const key = source.type + ":" + (source.type === "folder" ? folderPath(source.value) : source.value);
  // 沿用最初的动作封面键和数据库，已有的自选图片无需重新设置。
  return role === "action" ? key : role + ":" + key;
}

export function coverUrl(cover: GroupCover, size = 320) {
  if (cover.kind === "preview") return nodePreviewUrl(cover.value, size);
  if (cover.kind === "history") return size ? thumbUrl(cover.value, size) : imageUrl(cover.value);
  return cover.value;
}

// 集合和 Glob 由后端展开。让选择器、左侧卡片和编辑区共用同一份原始成员列表。
const groups = new Map<string, { at: number; request: Promise<NodePoolCandidate[]> }>();

export function loadGroupMembers(role: NodeRole, source: Source, refresh = false) {
  const key = coverKey(role, source);
  const cached = groups.get(key);
  if (!refresh && cached && Date.now() - cached.at < 60_000) return cached.request;
  const request = listAllPoolNodes(role, { ...createDefaultNodePoolSpec(role), source }, refresh)
    .then(({ items }) => items);
  groups.set(key, { at: Date.now(), request });
  request.catch(() => { if (groups.get(key)?.request === request) groups.delete(key); });
  return request;
}

export function autoCover(items: NodePoolCandidate[], lookup: CoverLookup, catalog?: Map<string, NodePoolCandidate>): GroupCover | undefined {
  let preview: NodePoolCandidate | undefined;
  let history: string | undefined;
  for (const item of items) {
    const node = catalog?.get(item.ref) ?? item;
    if (!preview && node.has_preview) preview = node;
    history ??= lookup(node);
    if (preview && history) break;
  }
  if (preview) return { kind: "preview", value: preview.ref, fallbackHistory: lookup(preview) ?? history };
  if (history) return { kind: "history", value: history };
}

const listeners = new Set<() => void>();
let saved = new Map<string, GroupCover>();
let ready: Promise<IDBDatabase> | undefined;

function database() {
  if (ready) return ready;
  ready = new Promise<IDBDatabase>((resolve, reject) => {
    const open = indexedDB.open("promptatelier-action-artwork", 1);
    open.onupgradeneeded = () => open.result.createObjectStore("covers", { keyPath: "id" });
    open.onerror = () => reject(open.error);
    open.onsuccess = () => {
      const db = open.result;
      const request = db.transaction("covers").objectStore("covers").getAll();
      request.onerror = () => reject(request.error);
      request.onsuccess = () => {
        saved = new Map(request.result.map(({ id, cover }) => [id, cover]));
        resolve(db);
        listeners.forEach((notify) => notify());
      };
    };
  });
  return ready;
}

function subscribe(notify: () => void) {
  listeners.add(notify);
  void database().catch(() => { /* 无法持久化时仍然显示自动封面。 */ });
  return () => { listeners.delete(notify); };
}

export function usePinnedCover(id: string) {
  return useSyncExternalStore(subscribe, () => saved.get(id));
}

const skip = () => () => {};
export function useGroupPins(enabled: boolean) {
  return useSyncExternalStore(enabled ? subscribe : skip, () => enabled ? saved : undefined);
}

export async function setPinnedCover(id: string, cover?: GroupCover) {
  const db = await database();
  await new Promise<void>((resolve, reject) => {
    const transaction = db.transaction("covers", "readwrite");
    const store = transaction.objectStore("covers");
    if (cover) store.put({ id, cover });
    else store.delete(id);
    transaction.oncomplete = () => resolve();
    transaction.onabort = () => reject(transaction.error);
  });
  saved = new Map(saved);
  if (cover) saved.set(id, cover);
  else saved.delete(id);
  listeners.forEach((notify) => notify());
}

// 本地图片只在浏览器中保留缩小后的副本，不写节点目录，也不保存原始图片的元数据。
export async function localCover(file: File): Promise<GroupCover> {
  const image = await createImageBitmap(file);
  try {
    const canvas = document.createElement("canvas");
    const scale = Math.min(1, 1280 / Math.max(image.width, image.height));
    canvas.width = Math.max(1, Math.round(image.width * scale));
    canvas.height = Math.max(1, Math.round(image.height * scale));
    const context = canvas.getContext("2d");
    if (!context) throw new Error("无法读取图片");
    context.drawImage(image, 0, 0, canvas.width, canvas.height);
    return { kind: "local", value: canvas.toDataURL("image/webp", 0.92) };
  } finally {
    image.close();
  }
}
