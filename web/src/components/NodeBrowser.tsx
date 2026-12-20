import {
  ArrowLeft, Check, ChevronDown, ChevronRight, Eye, Folder, FolderOpen, Layers, Library,
  ListTree, LoaderCircle, RefreshCw, Search, SquareTerminal, X,
} from "lucide-react";
import { useEffect, useLayoutEffect, useMemo, useRef, useState, type ReactNode } from "react";

import { errorMessage } from "../api/client";
import type { NodePoolCandidate } from "../api/types";
import type { OpenHistoryForNode } from "../history/historyFilter";
import {
  byName, folderPath, roleNames, sourceLabel, sourceOf, useNodeCatalog, useNodeCovers,
  type Folder as CatalogFolder, type Source,
} from "../nodes/catalog";
import { loadGroupMembers, autoCover, coverKey, useGroupPins, type GroupCover } from "../nodes/groupCovers";
import { groupPrefix, prefixLabel, splitPrefixes } from "../nodes/groupPrefixes";
import type { NodeRole } from "../nodes/types";
import { listNodePoolCollections } from "../randomNodes/api";
import { FoldAll, NodeGroupGallery, useCoverSize, usePrefixFolds } from "./NodeGroupGallery";
import { CoverCard, CollectionCard, readablePath } from "./NodeGroupCard";
import { NodeGroupCover, EditGroupCover } from "./NodeGroupCover";
import { NodeArtwork } from "./NodeArtwork";
import { NodeDetailsDialog } from "./NodeDetailsDialog";
import { NodeDialog } from "./NodeDialog";
import { NodeGridMore } from "./NodeGridMore";

type Props = {
  role: NodeRole;
  onClose: () => void;
  onOpenHistory?: OpenHistoryForNode;
} & (
  | { mode: "group"; current?: Source; onChoose: (source: Source) => void }
  | { mode: "single"; current?: string | null; onChoose: (node: NodePoolCandidate) => void }
);

type Tab = "folder" | "collection" | "manual";
const tabs = [
  { key: "folder", name: "文件夹", icon: Folder },
  { key: "collection", name: "集合", icon: Library },
  { key: "manual", name: "手动输入", icon: SquareTerminal },
] as const;

function Directory({ role, folder, path, onBrowse, artwork }: {
  role: NodeRole;
  artwork?: Map<string, GroupCover | undefined>;
  folder: CatalogFolder;
  path: string;
  onBrowse: (folder: CatalogFolder) => void;
}) {
  const [expanded, setExpanded] = useState(false);
  const active = path === folder.value;
  const nested = folder.children.length > 0;
  return (
    <li>
      <div className={active ? "active" : ""}>
        {nested ? (
          <button aria-expanded={expanded} aria-label={`展开目录 ${folder.name}`} className="node-tree-toggle" onClick={() => setExpanded(!expanded)} type="button">
            {expanded ? <ChevronDown size={14} /> : <ChevronRight size={14} />}
          </button>
        ) : null}
        <button aria-current={active ? "location" : undefined} aria-label={`浏览目录 ${folder.value}`} onClick={() => { onBrowse(folder); setExpanded(true); }} title={folder.value} type="button">
          {artwork ? <NodeGroupCover size={160} role={role} source={sourceOf("folder", folder.value)} automatic={artwork.get(folder.value)} />
            : active ? <FolderOpen size={15} /> : <Folder size={15} />}
          <span className="node-tree-name">{readablePath(folder.name)}</span><small>{folder.all.length}</small>
        </button>
      </div>
      {nested && expanded ? (
        <ul>{folder.children.map((child) => <Directory role={role} artwork={artwork} folder={child} key={child.value} onBrowse={onBrowse} path={path} />)}</ul>
      ) : null}
    </li>
  );
}

function ManualSource({ current, onChoose }: { current?: Source; onChoose: (source: Source) => void }) {
  const [type, setType] = useState<"folder" | "glob">(current?.type === "glob" ? "glob" : "folder");
  const [value, setValue] = useState(current?.type === "collection" ? "" : current?.value || "");
  const [recursive, setRecursive] = useState(current?.recursive ?? false);
  return (
    <form className="node-manual" onSubmit={(event) => {
      event.preventDefault();
      if (value.trim()) onChoose(sourceOf(type, value.trim(), type === "folder" && recursive));
    }}>
      <h3>指定来源</h3>
      <label className="field">
        <span>类型</span>
        <select aria-label="随机节点来源" onChange={(event) => { setType(event.target.value as typeof type); setValue(""); }} value={type}>
          <option value="folder">文件夹</option>
          <option value="glob">Glob</option>
        </select>
      </label>
      <label className="field">
        <span>{type === "folder" ? "文件夹路径" : "Glob 匹配规则"}</span>
        <input aria-label="随机节点来源值" onChange={(event) => setValue(event.target.value)} placeholder={type === "folder" ? "例如 new 或 .（根目录）" : "例如 new/*portrait*"} value={value} />
        <small>相对于当前节点类型的根目录</small>
      </label>
      {type === "folder" ? <label className="toggle-row"><input checked={recursive} onChange={(event) => setRecursive(event.target.checked)} type="checkbox" />包含子目录</label> : null}
      <button className="btn-primary" disabled={!value.trim()} type="submit">使用此组</button>
    </form>
  );
}

type FolderEntry = {
  item: CatalogFolder;
  source: Source;
  count: number;
  automatic?: GroupCover;
  hasCover: boolean;
};

type GroupEntry = FolderEntry | { name: string };

function entryName(entry: GroupEntry) {
  return "item" in entry ? entry.item.value : entry.name;
}

function PrefixDirectory({ role, prefix, entries, active, onFilter, initialOpen, children }: {
  role: NodeRole;
  prefix: string;
  entries: GroupEntry[];
  active: boolean;
  onFilter: () => void;
  initialOpen: boolean;
  children: ReactNode;
}) {
  const [expanded, setExpanded] = useState(initialOpen);
  const label = prefixLabel(prefix);
  const count = entries.length;
  return (
    <li className="node-prefix">
      <div className={active ? "active" : ""}>
        <button aria-expanded={expanded} aria-label={`目录分组 ${label}`} className="node-tree-toggle" onClick={() => setExpanded(!expanded)} type="button">
          {expanded ? <ChevronDown size={15} /> : <ChevronRight size={15} />}
        </button>
        <button aria-label={`只看 ${label}`} aria-pressed={active} onClick={onFilter} title={`只看 ${label} · ${count} 组`} type="button">
          <span aria-hidden="true" className="node-prefix-art">
            {entries.slice(0, 2).map((row) => "item" in row ? (
              <NodeGroupCover size={160} role={role} automatic={row.automatic} source={row.source} key={row.source.value} />
            ) : null)}
          </span>
          <span className="node-tree-name">{label}</span><small>{count}</small>
        </button>
      </div>
      {expanded ? <ul>{children}</ul> : null}
    </li>
  );
}

const PAGE = 48;

export function NodeBrowser(props: Props) {
  const { role, onOpenHistory, onClose } = props;
  const current = props.mode === "group" ? props.current : undefined;
  const [tab, setTab] = useState<Tab>(current?.type === "glob" ? "manual" : current?.type ?? "folder");
  const cover = useCoverSize();
  const [groupByPrefix, setGroupByPrefix] = useState(true);
  const [filter, setFilter] = useState<string | null>(null);
  const folds = usePrefixFolds(role, tab === "collection" ? tab : "folder", current);
  const [revision, setRevision] = useState(0);
  const { catalog, busy, error } = useNodeCatalog(role, revision);
  const lookup = useNodeCovers(role, revision);
  const groupPins = useGroupPins(props.mode === "group");
  const [collections, setCollections] = useState<string[]>();
  const [collectionError, setCollectionError] = useState("");
  const [collectionMembers, setCollectionMembers] = useState<NodePoolCandidate[]>();
  const [path, setPath] = useState("");
  const [recursive, setRecursive] = useState(false);
  const [query, setQuery] = useState("");
  const [sort, setSort] = useState("cover");
  const [visible, setVisible] = useState(PAGE);
  const [detail, setDetail] = useState<number | null>(null);
  const [navOpen, setNavOpen] = useState(false);
  const grid = useRef<HTMLDivElement>(null);
  const previous = useRef<{ query: string; top: number; visible: number }>();
  const searchRef = useRef<HTMLInputElement>(null);
  const title = `选择${roleNames[role]}${props.mode === "group" ? "节点组" : "节点"}`;
  const activePath = current?.type === "folder" ? folderPath(current.value) : "";
  const folder = tab === "folder" ? catalog?.folders.get(path) : undefined;
  const showingGroups = props.mode === "group" && !folder && !collectionMembers;
  const all = collectionMembers ?? (folder ? recursive ? folder.all : folder.direct : catalog?.root.all);
  const words = useMemo(() => query.trim().toLowerCase().split(/\s+/).filter(Boolean), [query]);

  // 集合可嵌套其它来源，按实际展开的成员找封面。同一次浏览时预览和搜索共用读取结果。
  const readCollection = useMemo(() => {
    const cache = new Map<string, Promise<NodePoolCandidate[]>>();
    return (source: Source) => {
      let request = cache.get(source.value);
      if (!request) {
        request = loadGroupMembers(role, source, revision > 0);
        cache.set(source.value, request);
      }
      return request;
    };
  }, [role, revision]);

  useEffect(() => {
    if (tab !== "collection") return;
    let active = true;
    setCollectionError("");
    void listNodePoolCollections(role).then(({ items }) => {
      if (active) setCollections(items.map((item) => item.name));
    }).catch((reason) => {
      if (active) setCollectionError(errorMessage(reason));
    });
    return () => { active = false; };
  }, [tab, role, revision]);

  useLayoutEffect(() => {
    if (!path && previous.current) {
      if (grid.current) grid.current.scrollTop = previous.current.top;
      previous.current = undefined;
      return;
    }
    setVisible(PAGE);
    if (grid.current) grid.current.scrollTop = 0;
  }, [path, query, recursive, tab, sort, filter, groupByPrefix]);

  const directoryArt = useMemo(() => {
    if (props.mode !== "group" || !catalog) return;
    const art = new Map<string, GroupCover | undefined>();
    for (const item of catalog.folders.values()) {
      const nested = !item.direct.length || (item.value === activePath && current?.recursive);
      art.set(item.value, autoCover(nested ? item.all : item.direct, lookup));
    }
    return art;
  }, [catalog, lookup, props.mode, activePath, current?.recursive]);

  const activeCollection = current?.type === "collection" ? current.value : undefined;
  const entries = useMemo<GroupEntry[]>(() => {
    if (tab === "collection") {
      const items = collections?.map((name) => ({ name })) ?? [];
      // 当前集合也要在首屏可见，即使它排在该前缀的第二页以后。
      const index = items.findIndex(({ name }) => name === activeCollection);
      if (index > 0) items.unshift(...items.splice(index, 1));
      return items;
    }
    if (!catalog || !directoryArt) return [];
    return [...catalog.folders.values()].filter((item) =>
      item.all.length && (item !== catalog.root || item.direct.length || item.value === activePath))
      .map((item) => {
        const nested = !item.direct.length || (item.value === activePath && !!current?.recursive);
        const count = nested ? item.all.length : item.direct.length;
        const source = sourceOf("folder", item.value, nested);
        const automatic = directoryArt.get(item.value);
        const hasCover = !!automatic || !!groupPins?.has(coverKey(role, source));
        return { item, count, source, automatic, hasCover };
      }).sort((a, b) => {
        if (a.item.value === activePath || b.item.value === activePath) return a.item.value === activePath ? -1 : 1;
        if (sort === "count" && a.count !== b.count) return b.count - a.count;
        if (sort === "cover" && a.hasCover !== b.hasCover) return a.hasCover ? -1 : 1;
        return byName(a.item.value, b.item.value);
      });
  }, [catalog, collections, tab, sort, activePath, activeCollection, current?.recursive, role, directoryArt, groupPins]);

  const sections = useMemo(() => {
    const groups = splitPrefixes(entries, entryName);
    if (sort === "cover") {
      // 先展示当前组所在的前缀，再按组数排列。同一分区内沿用封面排序。
      const selected = current?.type === tab ? groupPrefix(activePath || current.value) : null;
      groups.sort((a, b) => {
        if (a.prefix === selected || b.prefix === selected) return a.prefix === selected ? -1 : 1;
        return b.rows.length - a.rows.length || byName(a.prefix, b.prefix);
      });
    }
    return groups;
  }, [entries, sort, tab, activePath, current]);
  const hasPrefixes = sections.some(({ prefix }) => prefix);
  const directorySections = useMemo(() => {
    if (tab !== "folder" || !hasPrefixes || !catalog) return [];
    const roots = new Map(splitPrefixes(catalog.root.children, (child) => child.name)
      .map(({ prefix, rows }) => [prefix, rows]));
    return sections.map(({ prefix, rows }) => ({ prefix, entries: rows, children: roots.get(prefix) ?? [] }))
      .filter((section) => section.children.length);
  }, [sections, hasPrefixes, catalog, tab]);
  const scoped = sections.find((section) => section.prefix === filter);
  const grouped = hasPrefixes && !words.length && !scoped && groupByPrefix;
  const matches = useMemo(() => {
    const rows = scoped?.rows ?? entries;
    if (!words.length || !showingGroups) return rows;
    return rows.filter((row) => {
      const name = ("item" in row ? sourceLabel(row.source) : row.name).toLowerCase();
      return words.every((word) => name.includes(word));
    });
  }, [scoped, entries, words, showingGroups]);
  const members = useMemo(() => {
    if (!all || showingGroups) return [];
    return words.length ? all.filter((node) => words.every((word) => (node.relative || node.name).toLowerCase().includes(word))) : all;
  }, [all, showingGroups, words]);
  const groupTab = tab === "folder" && showingGroups;
  const collectionTab = tab === "collection" && showingGroups;
  const count = showingGroups ? matches.length : members.length;
  const pending = tab === "collection" ? !collections : busy && !catalog;
  const failure = tab === "collection" ? collectionError : error;

  function browse(next?: Pick<CatalogFolder, "value" | "direct">, collection?: NodePoolCandidate[]) {
    if (!path && next) previous.current = { query, top: grid.current?.scrollTop ?? 0, visible };
    if (!next && previous.current) setVisible(previous.current.visible);
    setPath(next?.value ?? "");
    setCollectionMembers(collection);
    setRecursive(Boolean(!collection && next && (!next.direct.length || (next.value === activePath && current?.recursive))));
    setQuery(next ? "" : previous.current?.query ?? "");
    setNavOpen(false);
  }

  function filterByPrefix(prefix: string | null) {
    previous.current = undefined;
    setFilter(prefix);
    browse();
  }

  function renderDirectory(child: CatalogFolder) {
    return <Directory role={role} artwork={directoryArt} folder={child} key={child.value} onBrowse={browse} path={path} />;
  }

  function renderCard(entry: GroupEntry) {
    if (props.mode !== "group") return null;
    if ("name" in entry) {
      const { name } = entry;
      return (
        <CollectionCard pixels={cover.pixels} role={role} active={activeCollection === name}
          catalog={catalog?.nodes} key={name + revision} lookup={lookup} name={name}
          onBrowse={(items) => browse({ value: name, direct: items }, items)} onChoose={props.onChoose} read={readCollection} />
      );
    }
    const { item, source, count, automatic } = entry;
    return (
      <CoverCard pixels={cover.pixels} role={role} source={source} automatic={automatic} active={item.value === activePath} key={item.value}
        meta={count} onBrowse={() => browse(item)} onChoose={() => props.onChoose(source)} />
    );
  }

  const previewSource = sourceOf(collectionMembers ? "collection" : "folder", path, recursive);
  const groupSource = props.mode === "group" && path ? previewSource : undefined;

  function selectPreview() {
    if (props.mode === "group") props.onChoose(previewSource);
  }

  const currentNode = detail !== null ? members[detail] : undefined;
  return (
    <NodeDialog childOpen={!!currentNode} className="node-browser" label={title} onClose={onClose}>
      <header className="node-dialog-head">
        <h2>{props.mode === "group" ? <Layers size={21} /> : null}{title}</h2>
        {props.mode === "group" ? (
          <div aria-label="来源类型" className="node-browser-tabs" role="group">
            {tabs.map(({ key, name, icon: Icon }) => (
              <button aria-pressed={tab === key} key={key} onClick={() => { setTab(key); filterByPrefix(null); }} type="button"><Icon size={15} /> {name}</button>
            ))}
          </div>
        ) : null}
        <button aria-label="关闭节点选择" className="icon-button btn-ghost" onClick={onClose} type="button"><X size={19} /></button>
      </header>
      {tab === "manual" && props.mode === "group" ? (
        <ManualSource current={current} onChoose={props.onChoose} />
      ) : (
        <div className={`node-browser-body${tab === "collection" ? " no-tree" : ""}`}>
          {tab === "folder" ? (
            <nav aria-label="节点目录" className={`node-tree${navOpen ? " expanded" : ""}`}>
              <div className="node-tree-label">目录 <span>{catalog?.root.all.length ?? "…"} 个节点</span></div>
              <button aria-current={!folder && !scoped ? "location" : undefined} className="node-tree-all" onClick={() => filterByPrefix(null)} type="button">
                <Layers size={16} />{props.mode === "group" ? "全部分组" : "全部节点"}
              </button>
              {catalog ? (
                <>
                  <button aria-label="浏览根目录" aria-current={folder === catalog.root ? "location" : undefined} className="node-tree-all" onClick={() => browse(catalog.root)} type="button">
                    {directoryArt ? <NodeGroupCover size={160} role={role} source={sourceOf("folder", ".")} automatic={directoryArt.get(".")} /> : <Folder size={16} />}
                    根目录<small>{catalog.root.direct.length || catalog.root.all.length}</small>
                  </button>
                  {directorySections.length ? <div className="node-tree-label node-tree-caption">前缀分类<span>点名称筛选</span></div> : null}
                  <ul>
                    {directorySections.length ? directorySections.map(({ prefix, entries, children }) => (
                      <PrefixDirectory key={prefix} role={role} prefix={prefix} entries={entries} active={!folder && scoped?.prefix === prefix}
                        initialOpen={!!activePath && groupPrefix(activePath) === prefix}
                        onFilter={() => filterByPrefix(!folder && scoped?.prefix === prefix ? null : prefix)}>
                        {children.map(renderDirectory)}
                      </PrefixDirectory>
                    )) : catalog.root.children.map(renderDirectory)}
                  </ul>
                </>
              ) : null}
            </nav>
          ) : null}
          <section className="node-browser-content" data-cover-size={cover.size}>
            <div className="node-browser-tools">
              {tab === "folder" ? (
                <button aria-expanded={navOpen} className="node-tree-mobile" onClick={() => setNavOpen(!navOpen)} type="button"><Folder size={15} />目录</button>
              ) : null}
              <label className="search-input">
                <Search size={16} />
                <input aria-label="搜索节点库" autoFocus onChange={(event) => setQuery(event.target.value)}
                  placeholder={collectionTab ? "搜索集合" : groupTab ? "搜索文件夹名称或路径" : "搜索节点名称或路径"} ref={searchRef} value={query} />
                {query ? <button aria-label="清空搜索" className="icon-button btn-ghost" onClick={() => { setQuery(""); searchRef.current?.focus(); }} type="button"><X size={15} /></button> : null}
              </label>
              {groupTab ? <select aria-label="分组排序" onChange={(event) => setSort(event.target.value)} value={sort}>
                <option value="cover">有图优先</option>
                <option value="name">按名称</option>
                <option value="count">成员最多</option>
              </select> : null}
              {showingGroups ? cover.control : null}
              <button aria-label="刷新节点库" className="icon-button btn-ghost" disabled={tab === "folder" && busy} onClick={() => { if (collectionMembers) browse(); setRevision((n) => n + 1); }} title="刷新节点库" type="button">
                <RefreshCw className={tab === "folder" && busy ? "spin" : ""} size={16} />
              </button>
            </div>
            {folder || collectionMembers ? (
              <div className="node-folder-heading">
                <button aria-label="返回全部" className="icon-button btn-ghost" onClick={() => browse()} type="button"><ArrowLeft size={16} /></button>
                {groupSource ? <EditGroupCover role={role} source={groupSource} automatic={autoCover(all ?? [], lookup)} /> : null}
                <strong title={path}>{collectionMembers ? path : sourceLabel(sourceOf("folder", path))}</strong>
                {folder?.children.length ? (
                  <label className="toggle-row"><input checked={recursive} onChange={(event) => setRecursive(event.target.checked)} type="checkbox" />含子目录</label>
                ) : null}
                {props.mode === "group" ? (
                  <button className="btn-primary" disabled={!all?.length} onClick={selectPreview} title="使用整组成员，搜索仅影响预览" type="button">
                    使用此组 · {all?.length ?? 0}
                  </button>
                ) : null}
              </div>
            ) : null}
            <div className="node-browser-status">
              {showingGroups && scoped ? (
                <button className="node-scope btn-sm" aria-label="清除前缀筛选" onClick={() => setFilter(null)} type="button">
                  {prefixLabel(scoped.prefix)}<X size={13} />
                </button>
              ) : null}
              <strong>{count} {showingGroups ? "组" : "个节点"}</strong>
              <span>{showingGroups ? "点封面使用，点左上角的数量查看成员" : props.mode === "group" ? "点成员看详情，搜索只影响预览" : "点封面选中，点右上角的眼睛看详情"}</span>
              {showingGroups && hasPrefixes && !words.length && !scoped ? (
                <div className="node-grouping-tools">
                  <button aria-pressed={groupByPrefix} className="btn-sm btn-ghost" onClick={() => setGroupByPrefix(!groupByPrefix)}
                    title="按第一个下划线分组" type="button"><ListTree size={15} />按前缀</button>
                  {grouped ? <FoldAll sections={sections} folds={folds} /> : null}
                </div>
              ) : null}
            </div>
            <div className="node-browser-results" ref={grid}>
              {failure ? <div className="node-browser-info" role="alert">{failure}<button onClick={() => setRevision((n) => n + 1)} type="button">重试</button></div>
                : pending ? <div className="node-browser-info" role="status"><LoaderCircle className="spin" size={24} />正在读取{tab === "collection" ? "集合" : "目录"}…</div>
                : count === 0 ? <div className="node-browser-info"><FolderOpen size={28} />{query ? "没有匹配结果" : tab === "collection" ? "当前类型还没有配置集合" : "这里没有节点"}{query ? <button onClick={() => setQuery("")} type="button">清空搜索</button> : null}</div>
                : showingGroups ? (
                  <NodeGroupGallery sections={grouped ? sections : [{ prefix: "", rows: matches }]} grouped={grouped} folds={folds}
                    visible={visible} onMore={() => setVisible((n) => n + PAGE)} renderCard={renderCard} />
                ) : (
                  <div className="node-cover-grid">
                    {members.slice(0, visible).map((node, index) => {
                      const active = props.mode === "single" && node.ref === props.current;
                      return (
                        <article className={`node-cover-card${active ? " active" : ""}`} key={node.ref}>
                          <button aria-label={props.mode === "single" ? `选择节点 ${node.name}` : `查看成员详情 ${node.name}`} className="node-cover-use"
                            onClick={() => props.mode === "single" ? props.onChoose(node) : setDetail(index)} title={node.relative || node.name} type="button">
                            <NodeArtwork label={node.name} lookup={lookup} node={node} />
                            {active ? <span className="node-cover-current"><Check size={12} /> 当前</span> : null}
                            <span className="node-cover-title">{readablePath(node.name)}</span>
                          </button>
                          {props.mode === "single" ? <button aria-label={`查看节点详情 ${node.name}`} className="node-cover-peek" onClick={() => setDetail(index)} title="详情与出图历史" type="button"><Eye size={14} /></button> : null}
                        </article>
                      );
                    })}
                    {visible < count ? <NodeGridMore count={count - visible} onMore={() => setVisible((n) => n + PAGE)} /> : null}
                  </div>
                )}
            </div>
          </section>
        </div>
      )}
      {detail !== null && currentNode ? (
        <NodeDetailsDialog groupSource={groupSource} count={members.length} key={currentNode.ref} lookup={lookup} node={currentNode} onClose={() => setDetail(null)}
          onOpenHistory={onOpenHistory} onStep={(delta) => setDetail(detail + delta)} position={detail} role={role}>
          {props.mode === "single" ? <button className="btn-primary" onClick={() => props.onChoose(currentNode)} type="button">使用此节点</button>
            : <button className="btn-primary" onClick={selectPreview} type="button">使用此组 · {all?.length}</button>}
        </NodeDetailsDialog>
      ) : null}
    </NodeDialog>
  );
}
