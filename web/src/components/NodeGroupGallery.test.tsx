import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import type { NodePoolCandidate } from "../api/types";
import { sourceOf } from "../nodes/catalog";
import { groupPrefix } from "../nodes/groupPrefixes";
import { NodeBrowser } from "./NodeBrowser";
import { CollectionCard } from "./NodeGroupCard";

const nodes = ["st_blue_day/a", "st_blue_night/b", "st_blue_night/part_2/c", "stn_green/d", "pn_red/e", "plain/f"].map(
  (relative) => ({ relative, ref: "/action/" + relative, has_preview: relative.endsWith("/a") }),
);

const button = (name: string) => screen.getByRole("button", { name });
const findButton = (name: string) => screen.findByRole("button", { name });
const absent = (name: string) => expect(screen.queryByRole("button", { name })).toBeNull();

function open(current?: string) {
  const choose = vi.fn();
  const view = render(<NodeBrowser mode="group" current={current ? sourceOf("folder", current) : undefined}
    role="action" onChoose={choose} onClose={vi.fn()} />);
  return { ...view, choose };
}

describe("group gallery", () => {
  let collections: { name: string }[];
  beforeEach(() => {
    collections = [{ name: "st_collection_one" }];
    localStorage.clear();
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const path = new URL(String(input), "http://example.test").pathname;
      if (path.endsWith("/node-pools/catalog")) return Response.json({ nodes });
      if (path.endsWith("/history/node-covers")) {
        return Response.json({ items: [{ ref: nodes[3].ref, name: "d", path: "/history/d.png" }] });
      }
      if (path.endsWith("/node-pools/collections")) return Response.json({ items: collections });
      if (path.endsWith("/node-pools/list-all")) return Response.json({ items: [{ ...nodes[0], role: "action", name: "a" }] });
      throw new Error(path);
    });
  });
  afterEach(() => { cleanup(); vi.restoreAllMocks(); });

  it("uses just the first underscore of the top-level name", () => {
    expect(["st_a_b", "stn_a", "pn_a/part_1", "特殊_1_2", "_abc", "new/date_x", "plain"].map(groupPrefix))
      .toEqual(["st_", "stn_", "pn_", "特殊_", "", "", ""]);
  });

  it("folds exactly one prefix, searches through closed sections, and keeps nested source paths", async () => {
    const { choose } = open();
    const section = await findButton("前缀分组 st_");
    expect(section.textContent).toContain("3 组");
    fireEvent.click(section);
    absent("使用节点组 st_blue_day");
    expect(button("使用节点组 stn_green")).toBeTruthy();
    expect(button("使用节点组 plain")).toBeTruthy();
    const input = screen.getByLabelText("搜索节点库");
    fireEvent.change(input, { target: { value: "blue part" } });
    fireEvent.click(button("预览组内成员 st_blue_night/part_2"));
    expect(button("查看成员详情 c")).toBeTruthy();
    fireEvent.click(button("返回全部"));
    expect((input as HTMLInputElement).value).toBe("blue part");
    fireEvent.click(button("清空搜索"));
    expect(button("前缀分组 st_").getAttribute("aria-expanded")).toBe("false");
    fireEvent.click(button("目录分组 st_"));
    expect(button("浏览目录 st_blue_day")).toBeTruthy();
    absent("浏览目录 stn_green");
    fireEvent.click(button("只看 st_"));
    absent("使用节点组 stn_green");
    fireEvent.click(button("预览组内成员 st_blue_day"));
    fireEvent.click(button("返回全部"));
    expect(button("清除前缀筛选")).toBeTruthy();
    expect(choose).not.toHaveBeenCalled();
    fireEvent.click(button("使用节点组 st_blue_night/part_2"));
    expect(choose).toHaveBeenCalledWith(sourceOf("folder", "st_blue_night/part_2"));
  });

  it("remembers folds, shows the current source, and keeps collection folds independent", async () => {
    const { unmount } = open();
    fireEvent.click(await findButton("全部收起"));
    absent("使用节点组 pn_red");
    fireEvent.click(button("按前缀"));
    expect(button("使用节点组 pn_red")).toBeTruthy();
    fireEvent.click(button("按前缀"));
    unmount();
    const { choose } = open("stn_green");
    expect((await findButton("使用节点组 stn_green")).getAttribute("aria-pressed")).toBe("true");
    absent("使用节点组 pn_red");
    fireEvent.click(button("集合"));
    expect((await findButton("前缀分组 st_")).getAttribute("aria-expanded")).toBe("true");
    fireEvent.click(await findButton("使用节点组 st_collection_one"));
    expect(choose).toHaveBeenCalledWith(sourceOf("collection", "st_collection_one"));
    fireEvent.click(button("文件夹"));
    expect(button("前缀分组 st_").getAttribute("aria-expanded")).toBe("false");
    fireEvent.click(button("全部收起"));
    fireEvent.click(button("全部展开"));
    expect(button("使用节点组 pn_red")).toBeTruthy();
  });

  it("keeps the selected collection on the first page of long sections", async () => {
    collections = Array.from({ length: 23 }, (_, i) => ({ name: "st_more_" + i }));
    render(<NodeBrowser mode="group" current={sourceOf("collection", "st_more_22")} role="action"
      onChoose={vi.fn()} onClose={vi.fn()} />);
    const selected = await findButton("使用节点组 st_more_22");
    expect(selected.getAttribute("aria-pressed")).toBe("true");
    expect(document.querySelector(".node-cover-use")).toBe(selected);
  });

  it("only offers collection preview when its members are available", async () => {
    let finish!: (items: NodePoolCandidate[]) => void;
    const pending = new Promise<NodePoolCandidate[]>((resolve) => { finish = resolve; });
    const browse = vi.fn();
    const choose = vi.fn();
    render(<CollectionCard pixels={640} role="action" name="st_slow" active={false}
      lookup={() => undefined} read={() => pending} onChoose={choose} onBrowse={browse} />);
    absent("预览组内成员 st_slow");
    const member = { ...nodes[0], name: "a", role: "action" as const };
    finish([member]);
    fireEvent.click(await findButton("预览组内成员 st_slow"));
    expect(browse).toHaveBeenCalledWith([member]);
    expect(choose).not.toHaveBeenCalled();
  });

  it("uses larger thumbnails for cards, preserves the chosen size and opens full images without applying", async () => {
    const { choose, unmount } = open();
    const card = await findButton("使用节点组 st_blue_day");
    const image = within(card).getByRole("img");
    expect(image.getAttribute("src")).toContain("size=640");
    fireEvent.click(button("目录分组 st_"));
    expect(within(button("浏览目录 st_blue_day")).getByRole("img").getAttribute("src")).toContain("size=160");
    fireEvent.click(button("紧凑"));
    expect(image.getAttribute("src")).toContain("size=480");
    fireEvent.click(button("超大"));
    expect(image.getAttribute("src")).toContain("size=960");
    fireEvent.click(button("放大封面 st_blue_day"));
    const preview = screen.getByRole("dialog", { name: "查看封面 st_blue_day" });
    expect(within(preview).getByRole("img").getAttribute("src")).toContain("size=0");
    fireEvent.keyDown(preview, { key: "Escape" });
    expect(choose).not.toHaveBeenCalled();
    fireEvent.click(button("放大封面 stn_green"));
    const history = screen.getByRole("dialog", { name: "查看封面 stn_green" });
    expect(within(history).getByRole("img").getAttribute("src")).toContain("/results/image?path=");
    expect(choose).not.toHaveBeenCalled();
    fireEvent.click(within(history).getByRole("button", { name: "使用此组" }));
    expect(choose).toHaveBeenCalledWith(sourceOf("folder", "stn_green"));
    unmount();
    open();
    expect(button("超大").getAttribute("aria-pressed")).toBe("true");
  });
});
