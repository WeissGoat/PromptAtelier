import { Check, ImagePlus, Pencil, RotateCcw, X } from "lucide-react";
import { useEffect, useMemo, useRef, useState } from "react";

import type { NodePoolCandidate } from "../api/types";
import {
  loadGroupMembers, autoCover, coverKey, coverUrl, localCover, setPinnedCover, usePinnedCover, type GroupCover,
} from "../nodes/groupCovers";
import type { NodeRole } from "../nodes/types";
import { folderPath, roleNames, sourceLabel, sourceOf, useNodeCatalog, useNodeCovers, type Source } from "../nodes/catalog";
import { NodePoster } from "./NodePoster";
import { NodeDialog } from "./NodeDialog";

type CoverProps = { role: NodeRole; source: Source; automatic?: GroupCover };

export function NodeGroupCover({ role, source, automatic, size = 320 }: CoverProps & { size?: number }) {
  const id = coverKey(role, source);
  const pin = usePinnedCover(id);
  const [failed, setFailed] = useState<string[]>([]);
  const fallback: GroupCover | undefined = automatic?.fallbackHistory ? { kind: "history", value: automatic.fallbackHistory } : undefined;
  const cover = [pin, automatic, fallback].find((item) => item && !failed.includes(coverUrl(item, size)));
  const src = cover && coverUrl(cover, size);
  const label = sourceLabel(source);
  return (
    <span className="node-art node-group-cover">
      {src ? (
        <>
          <img alt={label + " " + roleNames[role] + "组封面"} decoding="async" loading={size ? "lazy" : "eager"} onError={() => setFailed((old) => [...old, src])} src={src} />
          {cover === pin ? <span className="node-art-history">自选</span>
            : cover?.kind === "history" ? <span className="node-art-history">历史</span> : null}
        </>
      ) : <NodePoster id={id} label={label} />}
    </span>
  );
}

export function EditGroupCover({ role, source, automatic, overlay = false }: CoverProps & { overlay?: boolean }) {
  const id = coverKey(role, source);
  const title = roleNames[role] + "组封面";
  const [open, setOpen] = useState(false);
  const pinned = usePinnedCover(id);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const input = useRef<HTMLInputElement>(null);

  async function update(file?: File) {
    setBusy(true);
    setError("");
    try {
      const art = file ? await localCover(file) : undefined;
      await setPinnedCover(id, art);
      setOpen(false);
    } catch {
      setError("保存失败，请检查图片格式或浏览器的本地存储权限。");
    } finally {
      setBusy(false);
    }
  }

  return (
    <>
      <button aria-label={`更换${title} ${sourceLabel(source)}`} className={overlay ? "group-cover-edit" : "group-cover-trigger"}
        onClick={() => { setError(""); setOpen(true); }} title={"更换" + title} type="button">
        {!overlay ? <NodeGroupCover role={role} automatic={automatic} source={source} /> : null}
        <Pencil size={13} />
      </button>
      {open ? (
        <NodeDialog className="group-cover-dialog" label={"更换" + title} onClose={() => setOpen(false)}>
          <header className="node-dialog-head">
            <h2>{title}</h2>
            <button aria-label="关闭封面设置" className="icon-button btn-ghost" onClick={() => setOpen(false)} type="button"><X size={18} /></button>
          </header>
          <div className="group-cover-options">
            <NodeGroupCover size={480} role={role} automatic={automatic} source={source} />
            <div>
              <h3>{sourceLabel(source)}</h3>
              <p>可以选一张本地图片，也可以在成员详情里把预览图或历史出图设为封面。</p>
              <input accept="image/jpeg,image/png,image/webp" aria-label="本地封面图片" hidden onChange={(event) => {
                const file = event.target.files?.[0];
                if (file) void update(file);
                event.target.value = "";
              }} ref={input} type="file" />
              <button className="btn-primary" disabled={busy} onClick={() => input.current?.click()} type="button"><ImagePlus size={16} /> 选择本地图片</button>
              {pinned ? <button className="btn-ghost" disabled={busy} onClick={() => void update()} type="button"><RotateCcw size={15} /> 恢复自动封面</button> : null}
              <small>仅保存在当前浏览器，不修改节点文件。</small>
              {error ? <p className="field-error" role="alert">{error}</p> : null}
            </div>
          </div>
        </NodeDialog>
      ) : null}
    </>
  );
}

export function PinGroupCover({ role, source, cover, index }: { role: NodeRole; source: Source; cover: GroupCover; index?: number }) {
  const id = coverKey(role, source);
  const pin = usePinnedCover(id);
  const selected = pin?.kind === cover.kind && pin.value === cover.value;
  const label = selected ? "恢复自动封面" : index === undefined ? "设为组封面" : `将历史图 ${index + 1} 设为组封面`;
  return (
    <button aria-label={label} aria-pressed={selected} className={index === undefined ? "group-cover-save btn-sm" : "group-history-pin"}
      onClick={() => void setPinnedCover(id, selected ? undefined : cover).catch(() => window.alert("无法保存封面，请检查浏览器存储权限。"))}
      title={label} type="button">
      {selected ? <Check size={15} /> : <ImagePlus size={15} />}
      {index === undefined ? selected ? "已设为组封面" : "设为组封面" : null}
    </button>
  );
}

// 选择器里已经有整组成员。恢复工作区时再从共享缓存取一次，避免把当前顺序位置误当成封面。
export function WorkspaceGroupCover({ role, source, items, editable = false }: {
  role: NodeRole; source: Source; items?: NodePoolCandidate[]; editable?: boolean;
}) {
  const enabled = items !== undefined;
  const { catalog } = useNodeCatalog(role, 0, enabled);
  const lookup = useNodeCovers(role, 0, enabled);
  const { type, value, recursive } = source;
  const [pool, setPool] = useState<{ key: string; members: NodePoolCandidate[] }>();
  const key = coverKey(role, source);
  useEffect(() => {
    if (type === "folder" || !enabled) return;
    let active = true;
    void loadGroupMembers(role, sourceOf(type, value)).then((members) => {
      if (active) setPool({ key, members });
    }).catch(() => { /* 读取失败时仍可用当前列表中的图片。 */ });
    return () => { active = false; };
  }, [role, type, value, enabled, key]);
  const automatic = useMemo(() => {
    const folder = type === "folder" ? catalog?.folders.get(folderPath(value)) : undefined;
    const members = folder ? (recursive ? folder.all : folder.direct) : pool?.key === key ? pool.members : items;
    return autoCover(members ?? [], lookup, catalog?.nodes);
  }, [type, value, recursive, catalog, pool, items, lookup, key]);
  return editable
    ? <EditGroupCover role={role} automatic={automatic} source={source} />
    : <NodeGroupCover role={role} automatic={automatic} source={source} />;
}
