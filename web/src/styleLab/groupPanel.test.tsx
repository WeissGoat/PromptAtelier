import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import type { ImageRecord, PostInfo, RecipeSummary, StyleGroup } from "./api";
import { EMPTY_CUSTOM_GROUPS, newCustomGroup } from "./customGroups";
import { GroupPanel, groupImageIds, monthBuckets, postBuckets } from "./GroupPanel";

function image(id: string, post: PostInfo | null): ImageRecord {
  return {
    id,
    path: `F:/x/${id}.png`,
    rel_path: `origin/${id}.png`,
    size_bytes: 1,
    mtime_ns: 1,
    post,
    width: 832,
    height: 1216,
    has_metadata: true,
    source_label: null,
    model: "nai-diffusion-4-5-full",
    request_type: "PromptGenerateRequest",
    prompt: "1girl",
    negative_prompt: "",
    char_captions: [],
    seed: 1,
    steps: 28,
    scale: 5,
    cfg_rescale: 0,
    sampler: "k_euler_ancestral",
    noise_schedule: "karras",
    vibe: { count: 0, hashes: [], strengths: [], information_extracted: [] },
    flags: [],
  };
}

const post = (dir: string, date: string | null, title: string | null = null): PostInfo => ({
  dir_name: dir,
  date,
  post_id: dir,
  title,
});

const images = [
  image("a1", post("p1", "2026-08-30", "プロセカ")),
  image("a2", post("p1", "2026-08-30", "プロセカ")),
  image("b1", post("p2", "2026-09-01")),
  image("c1", post("p3", "2026-09-03", "プール")),
  image("d1", post("p4", null)),
];

afterEach(cleanup);

describe("sidebar marks", () => {
  const parent = { ...newCustomGroup("主组"), id: "cg_parent" };
  const child = { ...newCustomGroup("子组", parent.id), id: "cg_child" };
  const recipe: RecipeSummary = {
    id: "r1", name: "薄涂", version: 1, stage: "edit", locked: true, source_image_id: null, group_id: null,
    source_group: { kind: "custom", id: child.id }, updated_at: 0, test_summary: { plan_id: "p", status: "succeeded", roles: {} },
  };
  const props = {
    workspaceId: "w", analysis: null, analyzing: null, llmAvailable: true, mode: "custom" as const,
    postBuckets: postBuckets(images), monthBuckets: monthBuckets(images), selectedGroup: null,
    customGroups: { ...EMPTY_CUSTOM_GROUPS, groups: [parent, child] }, recipes: [recipe],
    onChangeMode: vi.fn(), onSelectGroup: vi.fn(), onSelectRepresentative: vi.fn(), onOpenRecipe: vi.fn(),
  };
  const button = (name: string) => screen.getByRole("button", { name });
  const pressed = (name: string) => button(name).getAttribute("aria-pressed");

  afterEach(() => {
    window.localStorage.clear();
    vi.restoreAllMocks();
  });

  it("toggles marks independently without selecting the group or opening the recipe", () => {
    const { rerender } = render(<GroupPanel {...props} />);
    fireEvent.click(button("收藏分组「子组」"));
    fireEvent.click(button("标记分组「子组」为已采用"));
    fireEvent.click(button("收藏配方「薄涂」"));
    expect(pressed("收藏分组「主组」")).toBe("false");
    expect(pressed("收藏分组「子组」")).toBe("true");
    expect(pressed("标记分组「子组」为已采用")).toBe("true");
    expect(pressed("标记配方「薄涂」为已采用")).toBe("false");
    expect(screen.getByText("已测试")).toBeTruthy();
    expect(props.onSelectGroup).not.toHaveBeenCalled();
    expect(props.onOpenRecipe).not.toHaveBeenCalled();
    fireEvent.click(button("收藏分组「子组」"));
    rerender(<GroupPanel {...props} workspaceId="other" />);
    expect(pressed("收藏配方「薄涂」")).toBe("false");
    expect(pressed("标记分组「子组」为已采用")).toBe("false");
    rerender(<GroupPanel {...props} selectedGroup={parent.id}
      customGroups={{ ...props.customGroups, groups: [parent, { ...child, name: "新组名" }] }}
      recipes={[{ ...recipe, version: 2, name: "新配方名" }]} />);
    expect(pressed("收藏分组「新组名」")).toBe("false");
    expect(pressed("标记分组「新组名」为已采用")).toBe("true");
    expect(pressed("收藏配方「新配方名」")).toBe("true");
    fireEvent.click(screen.getByText("新组名"));
    fireEvent.click(screen.getByText("新配方名"));
    expect(props.onSelectGroup).toHaveBeenCalledWith(child.id);
    expect(props.onOpenRecipe).toHaveBeenCalledWith(recipe.id);
  });

  it("follows automatic group members through renumbering and keeps post and month marks distinct", () => {
    const group: StyleGroup = { id: "g1", name: "水彩", image_ids: ["a1", "a2"], image_count: 2, post_count: 1,
      date_from: null, date_to: null, signature: [], signature_kind: "style", children: [] };
    const analysis = { groups: [group], categories: {}, classified: 0, total_tags: 0, job_id: null };
    const { rerender } = render(<GroupPanel {...props} mode="style" analysis={analysis} />);
    fireEvent.click(button("收藏分组「水彩」"));
    rerender(<GroupPanel {...props} mode="style" analysis={{ ...analysis, groups: [
      { ...group, name: "厚涂", image_ids: ["b1"] }, { ...group, id: "g2", image_ids: ["a2", "a1"] },
    ] }} />);
    expect(pressed("收藏分组「厚涂」")).toBe("false");
    expect(pressed("收藏分组「水彩」")).toBe("true");
    rerender(<GroupPanel {...props} mode="post" />);
    fireEvent.click(button("收藏分组「プロセカ」"));
    rerender(<GroupPanel {...props} mode="month" />);
    expect(pressed("收藏分组「2026 年 8 月」")).toBe("false");
    rerender(<GroupPanel {...props} mode="post" />);
    expect(pressed("收藏分组「プロセカ」")).toBe("true");
  });

  it("warns when storage is unavailable and still allows toggling", () => {
    vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => { throw new Error("quota"); });
    render(<GroupPanel {...props} />);
    fireEvent.click(button("收藏分组「主组」"));
    fireEvent.click(button("标记分组「主组」为已采用"));
    expect(screen.getByRole("alert").textContent).toContain("无法保存标记");
    expect(pressed("收藏分组「主组」")).toBe("true");
    expect(pressed("标记分组「主组」为已采用")).toBe("true");
  });
});

describe("post and month groups", () => {
  it("groups images by post in grid order and by month from early to late", () => {
    expect(postBuckets(images).map((bucket) => [bucket.name, bucket.sub, bucket.imageIds])).toEqual([
      ["プロセカ", "2026-08-30 · p1", ["a1", "a2"]],
      ["p2", "2026-09-01 · p2", ["b1"]],
      ["プール", "2026-09-03 · p3", ["c1"]],
      ["p4", "p4", ["d1"]],
    ]);
    expect(monthBuckets([images[4], ...images.slice(0, 4)]).map((bucket) => [bucket.name, bucket.posts, bucket.imageIds])).toEqual([
      ["2026 年 8 月", 1, ["a1", "a2"]],
      ["2026 年 9 月", 2, ["b1", "c1"]],
      ["没有日期", 1, ["d1"]],
    ]);
    // 拖进来的图片组没有投稿信息：不分投稿和月份。
    expect(postBuckets([image("x", null)])).toEqual([]);
    expect(monthBuckets([image("x", null)])).toEqual([]);
  });

  it("selects the images of a post or month bucket", () => {
    const months = monthBuckets(images);
    expect([...(groupImageIds(null, "month:2026-09", months) ?? [])]).toEqual(["b1", "c1"]);
    expect(groupImageIds(null, null, months)).toBeNull();
  });

  it("switches between style, post and month groups", () => {
    const onChangeMode = vi.fn();
    const onSelectGroup = vi.fn();
    const props = {
      analysis: null,
      llmAvailable: true,
      analyzing: null,
      postBuckets: postBuckets(images),
      monthBuckets: monthBuckets(images),
      selectedGroup: null,
      recipes: [],
      onChangeMode,
      onSelectGroup,
      onSelectRepresentative: vi.fn(),
      onOpenRecipe: vi.fn(),
    };
    const { rerender } = render(<GroupPanel {...props} mode="style" />);
    fireEvent.click(screen.getByRole("radio", { name: "月份" }));
    expect(onChangeMode).toHaveBeenCalledWith("month");

    rerender(<GroupPanel {...props} mode="month" />);
    fireEvent.click(screen.getByRole("button", { name: /2026 年 9 月/ }));
    expect(onSelectGroup).toHaveBeenCalledWith("month:2026-09");

    rerender(<GroupPanel {...props} mode="post" />);
    expect(screen.getByRole("button", { name: /プール/ })).toBeTruthy();

    // 散图也始终支持自定义分组和自动画风；隐藏投稿与月份。
    rerender(<GroupPanel {...props} mode="post" postBuckets={[]} monthBuckets={[]} />);
    expect(screen.getByRole("radio", { name: "自定义" })).toBeTruthy();
    expect(screen.getByRole("radio", { name: "自动画风" })).toBeTruthy();
    expect(screen.queryByRole("radio", { name: "月份" })).toBeNull();
    expect(screen.queryByRole("button", { name: /プール/ })).toBeNull();
  });
});
