import { Check, ChevronRight, FolderTree, Layers, Maximize2, X } from "lucide-react";
import { Fragment, useEffect, useMemo, useRef, useState, type ReactNode } from "react";

import { errorMessage } from "../api/client";
import type { NodePoolCandidate } from "../api/types";
import { sourceLabel, sourceOf, type CoverLookup, type Source } from "../nodes/catalog";
import { autoCover, type GroupCover } from "../nodes/groupCovers";
import type { NodeRole } from "../nodes/types";
import { NodeDialog } from "./NodeDialog";
import { NodeGroupCover, EditGroupCover } from "./NodeGroupCover";

export function readablePath(value: string) {
  return value.split(/(?<=[_/])/).map((part, index) => <Fragment key={index}>{part}<wbr /></Fragment>);
}

export function CoverCard({ role, source, automatic, active, pixels, onChoose, onBrowse, meta, disabled }: {
  role: NodeRole;
  source: Source;
  automatic?: GroupCover;
  active: boolean;
  pixels: number;
  onChoose: () => void;
  onBrowse?: () => void;
  meta: ReactNode;
  disabled?: boolean;
}) {
  const caption = sourceLabel(source);
  const [zoom, setZoom] = useState(false);
  return (
    <article className={`node-cover-card${active ? " active" : ""}`}>
      <button aria-label={`使用节点组 ${caption}`} aria-pressed={active} className="node-cover-use" disabled={disabled}
        onClick={onChoose} title={`使用此组 · ${caption}`} type="button">
        <NodeGroupCover role={role} source={source} automatic={automatic} size={pixels} />
        {active ? <span className="node-cover-current"><Check size={13} /> 当前</span> : null}
        <span className="node-cover-title">{readablePath(caption)}</span>
      </button>
      {onBrowse ? (
        <button aria-label={`预览组内成员 ${caption}`} className="node-cover-members" onClick={onBrowse}
          title={source.recursive ? "预览组内成员（含子目录）" : "预览组内成员"} type="button">
          {source.recursive ? <FolderTree size={14} /> : <Layers size={14} />}{meta}<ChevronRight size={13} />
        </button>
      ) : <span className="node-cover-members"><Layers size={14} />{meta}</span>}
      <button aria-label={`放大封面 ${caption}`} className="node-cover-zoom" onClick={() => setZoom(true)} title="查看完整封面" type="button">
        <Maximize2 size={16} />
      </button>
      <EditGroupCover role={role} automatic={automatic} source={source} overlay />
      {zoom ? (
        <NodeDialog className="node-cover-lightbox" label={`查看封面 ${caption}`} onClose={() => setZoom(false)}>
          <NodeGroupCover role={role} source={source} automatic={automatic} size={0} />
          <button aria-label="关闭封面大图" className="node-zoom-close" onClick={() => setZoom(false)} type="button"><X size={20} /></button>
          <footer>
            <strong>{caption}</strong>
            {onBrowse ? <button onClick={() => { setZoom(false); onBrowse(); }} type="button"><Layers size={15} />查看成员</button> : null}
            <button className="btn-primary" disabled={disabled} onClick={onChoose} type="button">使用此组</button>
          </footer>
        </NodeDialog>
      ) : null}
    </article>
  );
}

export function CollectionCard({ pixels, role, name, read, catalog, lookup, active, onChoose, onBrowse }: {
  pixels: number;
  role: NodeRole;
  name: string;
  read: (source: Source) => Promise<NodePoolCandidate[]>;
  catalog?: Map<string, NodePoolCandidate>;
  lookup: CoverLookup;
  active: boolean;
  onChoose: (source: Source) => void;
  onBrowse: (members: NodePoolCandidate[]) => void;
}) {
  const container = useRef<HTMLDivElement>(null);
  const [members, setMembers] = useState<NodePoolCandidate[]>();
  const [error, setError] = useState("");
  const source = useMemo(() => sourceOf("collection", name), [name]);
  useEffect(() => {
    let active = true;
    function load() {
      void read(source)
        .then((items) => { if (active) setMembers(items); })
        .catch((reason) => { if (active) setError(errorMessage(reason)); });
    }
    if (typeof IntersectionObserver === "undefined") {
      load();
      return () => { active = false; };
    }
    const observer = new IntersectionObserver(([entry]) => {
      if (entry.isIntersecting) { observer.disconnect(); load(); }
    });
    observer.observe(container.current!);
    return () => { active = false; observer.disconnect(); };
  }, [read, source]);
  const items = useMemo(() => members?.map((member) => catalog?.get(member.ref) ?? member) ?? [], [catalog, members]);
  return (
    <div ref={container} title={error || undefined}>
      <CoverCard pixels={pixels} role={role} source={source} automatic={autoCover(items, lookup)} active={active} disabled={Boolean(error) || members?.length === 0}
        meta={error ? "读取失败" : members?.length ?? "…"} onChoose={() => onChoose(source)}
        onBrowse={items.length ? () => onBrowse(items) : undefined} />
    </div>
  );
}
