import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import * as groupCovers from "../nodes/groupCovers";
import { buildCatalog, coverLookup, sourceOf } from "../nodes/catalog";
import { CustomWorkspaceProvider, useCustomWorkspace } from "../workspace/CustomWorkspaceProvider";
import { NodeGroupCover } from "./NodeGroupCover";
import { NodeBrowser } from "./NodeBrowser";
import { NodeRoleGroup } from "./NodeRoleGroup";
import { NodeWorkspaceEditor } from "./NodeWorkspaceEditor";

const entries = ["plain", "library/a", "library/b", "library/sets/c", "series/part/d"].map((relative) => ({
  relative, ref: "/design/action/" + relative, has_preview: relative.endsWith("/b"),
}));
const covers = [{ name: "d", ref: entries[4].ref, path: "/runs/d.png" }];

function response(data: unknown) {
  return new Response(JSON.stringify(data), { status: 200, headers: { "Content-Type": "application/json" } });
}

function mockBackend() {
  return vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
    const url = new URL(String(input), "http://x");
    const body = init?.body ? JSON.parse(String(init.body)) : null;
    if (url.pathname.endsWith("/node-pools/catalog")) return response({ nodes: entries });
    if (url.pathname.endsWith("/history/node-covers")) return response({ items: covers });
    if (url.pathname.endsWith("/node-pools/collections")) return response({ items: [{ name: "best", item_count: 1 }] });
    if (url.pathname.endsWith("/history/search")) {
      const [filter] = JSON.parse(url.searchParams.get("nodes")!);
      const offset = Number(url.searchParams.get("offset"));
      return response({
        images: [{ path: "/runs/" + filter.name + offset + ".png", filename: filter.name + offset + ".png" }],
        total: 2, offset,
      });
    }
    if (url.pathname.endsWith("/node-pools/scan") || url.pathname.endsWith("/node-pools/list-all")) {
      const items = entries.slice(1, 3).map((entry) => ({ ...entry, name: entry.relative.slice(-1), role: body.role }));
      return response({ items, total: items.length, stats: { raw_total: 2, total: 2 }, facets: {}, warnings: [] });
    }
    throw new Error("Unexpected request " + url.pathname);
  });
}

const button = (name: string) => screen.getByRole("button", { name });
const findButton = (name: string) => screen.findByRole("button", { name });
const groupRoles = [
  { role: "action", label: "动作", key: "folder:library" },
  { role: "artist", label: "画风", key: "artist:folder:library" },
  { role: "character", label: "角色", key: "character:folder:library" },
  { role: "clothing", label: "服装", key: "clothing:folder:library" },
] as const;

function Workspace({ onOpenHistory }: { onOpenHistory: () => void }) {
  const workspace = useCustomWorkspace();
  const slot = workspace.state.groups.action.primary;
  return (
    <>
      <NodeRoleGroup role="action" />
      <NodeWorkspaceEditor onOpenHistory={onOpenHistory} />
      <output data-testid="spec">{JSON.stringify(slot.randomSpec)}</output>
      <output data-testid="cursor">{slot.poolCursor ?? 0}</output>
    </>
  );
}

describe("node cover browser", () => {
  beforeEach(() => { localStorage.clear(); });
  afterEach(() => { cleanup(); vi.restoreAllMocks(); });

  it("keeps folder membership and legacy covers distinct from other paths with the same name", () => {
    const { folders, root } = buildCatalog("action", entries);
    expect(root.direct.map((node) => node.name)).toEqual(["plain"]);
    expect(folders.get("library")?.direct.map((node) => node.name)).toEqual(["a", "b"]);
    expect(folders.get("library")?.all).toHaveLength(3);
    expect(folders.get("series")?.direct).toHaveLength(0);
    const lookup = coverLookup([...covers, { name: "old", ref: "", path: "old.png" }]);
    expect(lookup({ name: "d", ref: "/unrelated/d" })).toBeUndefined();
    expect(lookup({ name: "D", ref: "\\DESIGN\\action\\series\\part\\D" })).toBe(covers[0].path);
    expect(lookup({ name: "old", ref: "/design/old" })).toBe("old.png");
  });

  it("preserves saved action keys and separates roles, folders, and collections", () => {
    const folder = sourceOf("folder", "library");
    for (const { role, key } of groupRoles) {
      expect(groupCovers.coverKey(role, folder)).toBe(key);
      expect(groupCovers.coverKey(role, sourceOf("folder", "./library/", true))).toBe(key);
      expect(groupCovers.coverKey(role, sourceOf("collection", "library"))).not.toBe(key);
    }
  });

  it("prefers original artwork over history", () => {
    const { root } = buildCatalog("action", entries);
    const lookup = coverLookup([{ ref: entries[1].ref, name: "a", path: "previous.png" }]);
    expect(groupCovers.autoCover(root.all, lookup)).toEqual({ kind: "preview", value: entries[2].ref, fallbackHistory: "previous.png" });
    expect(groupCovers.autoCover(root.all.filter((node) => !node.has_preview), lookup))
      .toEqual({ kind: "history", value: "previous.png" });
  });

  it("uses history after a move and keeps ambiguous names in different folders separate", () => {
    const { root, uniqueNames } = buildCatalog("action", [...entries, { ...entries[2], relative: "else/b", ref: "/else/b" }]);
    const lookup = coverLookup([
      { ref: "/previous/a", name: "a", path: "different-folder.png" },
      { ref: "/old-machine/library/b", name: "b", path: "different-drive.png" },
      { ref: "/former/c", name: "c", path: "first.png" },
      { ref: "/archive/c", name: "c", path: "second.png" },
    ], uniqueNames);
    const cover = (relative: string) => lookup(root.all.find((node) => node.relative === relative)!);
    expect(cover("library/a")).toBe("different-folder.png");
    expect(cover("library/b")).toBe("different-drive.png");
    expect(cover("else/b")).toBeUndefined();
    expect(cover("library/sets/c")).toBeUndefined();
  });

  it("falls back to the group's history before showing artwork when the preview is unreadable", () => {
    const source = sourceOf("folder", "library");
    render(<NodeGroupCover role="action" source={source} automatic={{ kind: "preview", value: "/node", fallbackHistory: "/out/latest.png" }} />);
    const image = screen.getByRole("img", { name: "library 动作组封面" });
    expect(image.getAttribute("src")).toContain("/nodes/preview-image");
    fireEvent.error(image);
    expect(image.getAttribute("src")).toContain(encodeURIComponent("/out/latest.png"));
    expect(screen.getByText("历史")).toBeTruthy();
    fireEvent.error(image);
    expect(screen.getByRole("img", { name: "library 图形封面" })).toBeTruthy();
  });

  it.each(groupRoles)("shows directory thumbnails, fallback artwork and cover settings for $role", async ({ role, label }) => {
    mockBackend();
    const choose = vi.fn();
    render(<NodeBrowser mode="group" onChoose={choose} onClose={vi.fn()} role={role} />);
    const card = await findButton("使用节点组 library/sets");
    expect(within(button("浏览根目录")).getByRole("img", { name: "根目录 图形封面" })).toBeTruthy();
    expect(within(button("浏览目录 library")).getByRole("img", { name: "library " + label + "组封面" }).getAttribute("src"))
      .toContain(encodeURIComponent(entries[2].ref));
    expect(within(button("使用节点组 series")).getByRole("img").getAttribute("src")).toContain(encodeURIComponent(covers[0].path));
    expect(within(card).getByRole("img", { name: "library/sets 图形封面" })).toBeTruthy();
    fireEvent.click(button("更换" + label + "组封面 library/sets"));
    expect(screen.getByRole("dialog", { name: "更换" + label + "组封面" })).toBeTruthy();
    expect(button("选择本地图片")).toBeTruthy();
    fireEvent.click(button("关闭封面设置"));
    expect(choose).not.toHaveBeenCalled();
    fireEvent.click(button("预览组内成员 library/sets"));
    expect(within(button("查看成员详情 c")).getByRole("img", { name: "c 没有预览图" })).toBeTruthy();
  });

  it.each(groupRoles)("can pin $role previews and history images without selecting a different group", async ({ role, key }) => {
    mockBackend();
    const save = vi.spyOn(groupCovers, "setPinnedCover").mockResolvedValue();
    const choose = vi.fn();
    render(<NodeBrowser mode="group" onChoose={choose} onClose={vi.fn()} role={role} />);
    fireEvent.click(await findButton("预览组内成员 library"));
    fireEvent.click(button("查看成员详情 b"));
    fireEvent.click(button("设为组封面"));
    expect(save).toHaveBeenCalledWith(key, { kind: "preview", value: entries[2].ref });
    fireEvent.click(await findButton("将历史图 1 设为组封面"));
    expect(save).toHaveBeenCalledWith(key, { kind: "history", value: "/runs/b0.png" });
    expect(choose).not.toHaveBeenCalled();
  });

  it("browses folders without applying, restores search, and uses the entire nested group", async () => {
    mockBackend();
    const choose = vi.fn();
    render(<NodeBrowser mode="group" onChoose={choose} onClose={vi.fn()} role="action" />);
    const cover = await findButton("使用节点组 library");
    expect(within(cover).getByRole("img").getAttribute("src")).toContain(encodeURIComponent(entries[2].ref));
    expect(within(button("使用节点组 series")).getByRole("img").getAttribute("src")).toContain(encodeURIComponent(covers[0].path));
    const query = screen.getByLabelText("搜索节点库");
    fireEvent.change(query, { target: { value: "library" } });
    fireEvent.click(button("预览组内成员 library"));
    fireEvent.click(button("返回全部"));
    expect((query as HTMLInputElement).value).toBe("library");
    fireEvent.click(button("展开目录 library"));
    expect(button("浏览目录 library/sets")).toBeTruthy();
    fireEvent.click(button("浏览目录 library"));
    fireEvent.click(screen.getByLabelText("含子目录"));
    fireEvent.change(query, { target: { value: "sets" } });
    expect(button("查看成员详情 c")).toBeTruthy();
    expect(choose).not.toHaveBeenCalled();
    fireEvent.click(button("使用此组 · 3"));
    expect(choose).toHaveBeenCalledWith(sourceOf("folder", "library", true));
  });

  it("creates a group on cover click, shows inline member history, and resets only on source change", async () => {
    const fetchMock = mockBackend();
    const onOpenHistory = vi.fn();
    render(<CustomWorkspaceProvider><Workspace onOpenHistory={onOpenHistory} /></CustomWorkspaceProvider>);
    const spec = () => JSON.parse(screen.getByTestId("spec").textContent!);
    fireEvent.click(button("创建Action节点组"));
    fireEvent.click(await findButton("关闭节点选择"));
    expect(spec()).toBeNull();
    fireEvent.click(button("创建Action节点组"));
    fireEvent.click(await findButton("使用节点组 library"));
    expect(spec().source).toEqual(sourceOf("folder", "library"));
    fireEvent.click(await findButton("查看成员详情 a"));
    expect(await screen.findByAltText("a0.png")).toBeTruthy();
    fireEvent.click(button("加载更多 · 还剩 1 张"));
    expect(await screen.findByAltText("a1.png")).toBeTruthy();
    const search = fetchMock.mock.calls.find(([url]) => String(url).includes("/history/search"))!;
    expect(JSON.parse(new URL(String(search[0])).searchParams.get("nodes")!)).toEqual([{ role: "action", ref: entries[1].ref, name: "a" }]);
    fireEvent.click(button("下一个节点"));
    expect(await screen.findByAltText("b0.png")).toBeTruthy();
    expect(screen.queryByAltText("a1.png")).toBeNull();
    fireEvent.click(button("全部历史"));
    expect(onOpenHistory).toHaveBeenCalledWith({ role: "action", ref: entries[2].ref, name: "b" });
    fireEvent.click(button("关闭节点详情"));
    fireEvent.click(button("按顺序"));
    fireEvent.click(button("从 b 开始"));
    fireEvent.click(screen.getByLabelText("勾选 a"));
    const previous = spec();
    fireEvent.click(button("选择节点组来源"));
    fireEvent.click(await findButton("使用节点组 library"));
    expect(spec()).toEqual(previous);
    fireEvent.click(button("更换Action节点组"));
    fireEvent.click(await findButton("使用节点组 series"));
    expect(spec().source).toEqual(sourceOf("folder", "series", true));
    expect(spec().selection).toBeUndefined();
    expect(spec().drawMode).toBe("sequential");
    expect(screen.getByTestId("cursor").textContent).toBe("0");
  });

  it("only changes the filtered members and clears both member searches on switching groups", async () => {
    mockBackend();
    render(<CustomWorkspaceProvider><Workspace onOpenHistory={vi.fn()} /></CustomWorkspaceProvider>);
    fireEvent.click(button("创建Action节点组"));
    fireEvent.click(await findButton("使用节点组 library"));
    await findButton("查看成员详情 a");
    fireEvent.change(screen.getByLabelText("搜索节点组成员"), { target: { value: "library/a" } });
    fireEvent.click(button("反选筛出的"));
    expect(JSON.parse(screen.getByTestId("spec").textContent!).selection.refs).toEqual([entries[2].ref]);
    fireEvent.click(button("展开成员"));
    const searches = () => screen.getAllByLabelText<HTMLInputElement>("搜索节点组成员");
    fireEvent.change(searches()[0], { target: { value: "b" } });
    expect(searches().map((input) => input.value)).toEqual(["b", "library/a"]);
    fireEvent.click(button("更换Action节点组"));
    fireEvent.click(await findButton("使用节点组 series"));
    expect(searches().map((input) => input.value)).toEqual(["", ""]);
  });

  it("applies a collection or typed glob only after a deliberate choice", async () => {
    mockBackend();
    const choose = vi.fn();
    render(<NodeBrowser mode="group" onChoose={choose} onClose={vi.fn()} role="artist" />);
    fireEvent.click(button("集合"));
    fireEvent.click(await findButton("预览组内成员 best"));
    expect(button("查看成员详情 b")).toBeTruthy();
    fireEvent.click(button("使用此组 · 2"));
    expect(choose).toHaveBeenCalledWith(sourceOf("collection", "best"));
    fireEvent.click(button("手动输入"));
    fireEvent.change(screen.getByLabelText("随机节点来源"), { target: { value: "glob" } });
    fireEvent.change(screen.getByLabelText("随机节点来源值"), { target: { value: "sets/*" } });
    expect(choose).toHaveBeenCalledTimes(1);
    fireEvent.click(button("使用此组"));
    expect(choose).toHaveBeenLastCalledWith(sourceOf("glob", "sets/*"));
  });

  it("can pick a single node after previewing its history", async () => {
    mockBackend();
    const choose = vi.fn();
    render(<NodeBrowser mode="single" onChoose={choose} onClose={vi.fn()} role="clothing" />);
    fireEvent.click(await findButton("查看节点详情 b"));
    await waitFor(() => expect(screen.getByAltText("b0.png")).toBeTruthy());
    expect(choose).not.toHaveBeenCalled();
    fireEvent.click(button("使用此节点"));
    expect(choose).toHaveBeenCalledWith(expect.objectContaining({ role: "clothing", ref: entries[2].ref }));
  });
});
