import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import type { Recipe } from "./api";
import type { HeatScope } from "./RecipeHeat";
import { SplitView } from "./SplitView";
import { tokenize } from "./tokens";

const PROMPT = "color trace, production art, 1girl, 这是一幅插画。少女站着, very aesthetic, masterpiece";

function recipe(): Recipe {
  return {
    schema: "tags-machine-core.style-lab.recipe/v1",
    id: "r1",
    name: "r",
    version: 1,
    created_at: 0,
    updated_at: 0,
    source_image_id: "img",
    group_id: null,
    stage: "split",
    locked: false,
    prefix: [],
    subject: tokenize(PROMPT).tokens.map((token, index) => ({ id: `s${index}`, text: token.text, sep: token.sep, origins: ["source"] })),
    suffix: [],
    dropped: [],
    character: { enabled: false, captions: [], add_male_caption: true },
    negative: [],
    model: null,
    params: {},
    use_source_vibe: false,
    flags: [],
    notes: "",
  };
}

/** 在显示原文的容器里按字符位置拖选（跨多个 span 也行）。 */
function dragSelect(start: number, end: number) {
  const root = screen.getByTestId("split-text");
  const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
  const range = document.createRange();
  let seen = 0;
  for (let node = walker.nextNode(); node; node = walker.nextNode()) {
    const length = node.textContent?.length ?? 0;
    if (start >= seen && start <= seen + length) range.setStart(node, start - seen);
    if (end >= seen && end <= seen + length) {
      range.setEnd(node, end - seen);
      break;
    }
    seen += length;
  }
  const selection = window.getSelection()!;
  selection.removeAllRanges();
  selection.addRange(range);
  fireEvent.mouseUp(root);
}

afterEach(cleanup);

describe("split view", () => {
  it("marks dragged text as prefix or suffix and keeps the rest as subject", () => {
    const onCommit = vi.fn();
    render(<SplitView analysisReady={false} categories={{}} frequency={new Map()} onCommit={onCommit} recipe={recipe()} sourcePrompt={PROMPT} translateOn={false} />);

    // 按字符拖选：选中的一段整体成块。
    const end = PROMPT.indexOf("。") + 1;
    dragSelect(0, end);
    expect(screen.getByText(/已选「color trace, production art, 1girl, 这是一幅插画。」/)).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: /标为前缀/ }));

    // 1girl 拖选出来按 2 清掉标记，回主体：前缀剩下前后两块。
    const girl = PROMPT.indexOf("1girl");
    dragSelect(girl, girl + 5);
    fireEvent.keyDown(window, { key: "2" });

    // 勾上按 tag 拆开：后缀每个 tag 一块。
    fireEvent.click(screen.getByRole("checkbox", { name: /按 tag 拆开/ }));
    const tail = PROMPT.indexOf("very");
    dragSelect(tail, PROMPT.length);
    fireEvent.keyDown(window, { key: "3" });

    expect(screen.getByText("前缀 2")).toBeTruthy();
    expect(screen.getByText("后缀 2")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: /锁定画风/ }));
    const committed = onCommit.mock.calls[0][0] as Recipe;
    expect(committed.prefix.map((token) => token.text)).toEqual(["color trace, production art", "这是一幅插画。"]);
    expect(committed.subject.map((token) => token.text)).toEqual(["1girl", "少女站着"]);
    expect(committed.suffix.map((token) => token.text)).toEqual(["very aesthetic", "masterpiece"]);
    expect(committed.locked).toBe(true);
  });

  it("shades tokens by how often the workspace uses them", () => {
    const heat: HeatScope[] = [{ id: "workspace", name: "工作区", frequency: new Map([["color trace", 1], ["masterpiece", 0.5]]), posts: 4 }];
    render(<SplitView analysisReady={false} categories={{}} frequency={new Map()} heat={heat} onCommit={vi.fn()} recipe={recipe()} sourcePrompt={PROMPT} translateOn={false} />);
    const piece = screen.getByText("color trace");
    expect(piece.style.getPropertyValue("--heat")).toBe("1.000");
    expect(piece.getAttribute("aria-description")).toContain("100%");
    expect(screen.getByText("masterpiece").style.getPropertyValue("--heat")).toBe("0.500");
    fireEvent.click(screen.getByRole("button", { name: /热力图/ }));
    expect(screen.getByTestId("split-text").className).not.toContain("heat");
  });

  it("turns the heatmap off when the workspace has a single post", () => {
    const heat: HeatScope[] = [{ id: "workspace", name: "工作区", frequency: new Map([["color trace", 1]]), posts: 1 }];
    render(<SplitView analysisReady={false} categories={{}} frequency={new Map()} heat={heat} onCommit={vi.fn()} recipe={recipe()} sourcePrompt={PROMPT} translateOn={false} />);
    expect(screen.getByRole("button", { name: /热力图/ })).toHaveProperty("disabled", true);
    expect(screen.getByTestId("split-text").className).not.toContain("heat");
    expect(screen.getByTestId("split-text").querySelector(".hot")).toBeNull();
  });

  it("compares group, parent and workspace in both prompts without disturbing the selection or marks", () => {
    const scope = (id: HeatScope["id"], posts: number): HeatScope => ({
      id, name: id, posts, frequency: new Map([["color trace", 2 / posts], ["smile", 1 / posts]]),
    });
    const heat = [scope("group", 2), scope("parent", 6), scope("workspace", 40)];
    const commit = vi.fn();
    render(<SplitView analysisReady categories={{}} frequency={heat[0].frequency} heat={heat} onCommit={commit}
      recipe={recipe()} sourcePrompt={PROMPT} sourceCaptions={[{ positive: "girl, smile", negative: "", centers: [] }]} translateOn={false} />);
    const main = () => within(screen.getByTestId("split-text")).getByText("color trace");
    const caption = () => screen.getByText("smile");
    expect(screen.getByRole("button", { name: "本组 2", pressed: true })).toBeTruthy();
    expect(main().style.getPropertyValue("--heat")).toBe("1.000");
    expect(caption().style.getPropertyValue("--heat")).toBe("0.500");
    fireEvent.mouseEnter(main());
    const tooltip = within(screen.getByRole("tooltip"));
    for (const [label, count, rate] of [["本组", "2/2", "100%"], ["父组", "2/6", "33.3%"], ["工作区", "2/40", "5%"]]) {
      const row = within(tooltip.getByText(label).parentElement!);
      expect(row.getByText(count)).toBeTruthy();
      expect(row.getByText(rate)).toBeTruthy();
    }
    fireEvent.mouseDown(main());
    expect(screen.queryByRole("tooltip")).toBeNull();
    dragSelect(0, "color trace".length);
    fireEvent.click(screen.getByRole("button", { name: "父组 6" }));
    expect(main().style.getPropertyValue("--heat")).toBe("0.333");
    expect(caption().style.getPropertyValue("--heat")).toBe("0.167");
    fireEvent.click(screen.getByRole("button", { name: /标为前缀/ }));
    fireEvent.click(screen.getByRole("button", { name: "工作区 40" }));
    expect(main().style.getPropertyValue("--heat")).toBe("0.050");
    expect(caption().style.getPropertyValue("--heat")).toBe("0.025");
    fireEvent.click(screen.getByRole("button", { name: "热力图" }));
    expect(screen.getByTestId("split-caption-0").querySelector(".hot")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "热力图" }));
    expect(screen.getByRole("button", { name: "工作区 40", pressed: true })).toBeTruthy();
    expect(screen.getByTestId("split-text").textContent).toBe(PROMPT);
    expect(commit).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "锁定画风" }));
    expect(commit.mock.calls[0][0].prefix[0].text).toBe("color trace");
  });

  it("skips undersized groups and follows the closest usable scope when data arrives", () => {
    const group: HeatScope = { id: "group", name: "子组", posts: 1, frequency: new Map([["color trace", 1]]) };
    const parent: HeatScope = { id: "parent", name: "家族", posts: 4, frequency: new Map([["color trace", 0.5]]) };
    const workspace: HeatScope = { id: "workspace", name: "工作区", posts: 8, frequency: new Map([["color trace", 0.25]]) };
    const props = { analysisReady: true, categories: {}, frequency: group.frequency, onCommit: vi.fn(), recipe: recipe(),
      sourcePrompt: PROMPT, translateOn: false };
    const view = render(<SplitView {...props} heat={[group, workspace]} />);
    expect(screen.getByRole("button", { name: "本组 1" })).toHaveProperty("disabled", true);
    expect(screen.getByRole("button", { name: "工作区 8", pressed: true })).toBeTruthy();
    view.rerender(<SplitView {...props} heat={[group, parent, workspace]} />);
    expect(screen.getByRole("button", { name: "父组 4", pressed: true })).toBeTruthy();
    expect(screen.getByRole("button", { name: "采用建议" }).textContent).toContain("父组");
    expect(screen.getByText("color trace").style.getPropertyValue("--heat")).toBe("0.500");
    fireEvent.click(screen.getByRole("button", { name: "工作区 8" }));
    view.rerender(<SplitView {...props} heat={[{ ...group, posts: 2 }, parent, workspace]} />);
    expect(screen.getByRole("button", { name: "工作区 8", pressed: true })).toBeTruthy();
    view.rerender(<SplitView {...props} recipe={{ ...props.recipe, id: "r2" }} heat={[{ ...group, posts: 2 }, parent, workspace]} />);
    expect(screen.getByRole("button", { name: "本组 2", pressed: true })).toBeTruthy();
  });

  it("applies the selected rates to both prompts and recomputes only when asked, even with colors hidden", () => {
    const heat: HeatScope[] = [
      { id: "group", name: "子组", posts: 2, frequency: new Map([["color trace", 1], ["cel shading", 1]]) },
      { id: "parent", name: "家族", posts: 6, frequency: new Map([["color trace", 0.5], ["cel shading", 1 / 3]]) },
      { id: "workspace", name: "工作区", posts: 40, frequency: new Map([["color trace", 0.1], ["cel shading", 0.05]]) },
    ];
    const onCommit = vi.fn();
    render(<SplitView analysisReady categories={{ "color trace": "style", "cel shading": "style" }}
      frequency={new Map()} heat={heat} onCommit={onCommit} recipe={recipe()} sourcePrompt={PROMPT}
      sourceCaptions={[{ positive: "girl, cel shading", negative: "", centers: [] }]} translateOn={false} />);
    const adopt = screen.getByRole("button", { name: "采用建议" });
    expect(adopt.textContent).toContain("本组");
    fireEvent.click(adopt);
    expect(screen.getByText("前缀 1")).toBeTruthy();
    expect(screen.getByText("画风角色块 1")).toBeTruthy();
    dragSelect(PROMPT.indexOf("masterpiece"), PROMPT.length);
    fireEvent.click(screen.getByRole("button", { name: /标为后缀/ }));
    fireEvent.click(screen.getByRole("button", { name: "父组 6" }));
    expect(screen.getByText("画风角色块 1")).toBeTruthy();
    fireEvent.click(adopt);
    expect(screen.getByText("前缀 1")).toBeTruthy();
    expect(screen.getByText("画风角色块 0")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "工作区 40" }));
    fireEvent.click(screen.getByRole("button", { name: "热力图" }));
    expect(adopt.textContent).toContain("工作区");
    fireEvent.click(adopt);
    expect(screen.getByText("前缀 0")).toBeTruthy();
    expect(screen.getByText("后缀 1")).toBeTruthy();
    expect(screen.getByText("画风角色块 0")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "本组 2" }));
    fireEvent.click(adopt);
    expect(screen.getByText("画风角色块 1")).toBeTruthy();
    expect(onCommit).not.toHaveBeenCalled();
  });

  it("selects a whole mark on click so it can be changed", () => {
    const onCommit = vi.fn();
    const base = recipe();
    const marked = { ...base, prefix: base.subject.slice(0, 1), subject: base.subject.slice(1) };
    render(<SplitView analysisReady={false} categories={{}} frequency={new Map()} onCommit={onCommit} recipe={marked} sourcePrompt={PROMPT} translateOn={false} />);
    expect(screen.getByText("前缀 1")).toBeTruthy();
    dragSelect(4, 4);
    expect(screen.getByText(/已选「color trace」/)).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: /标为后缀/ }));
    expect(screen.getByText("前缀 0")).toBeTruthy();
    expect(screen.getByText("后缀 1")).toBeTruthy();
  });

  it("splits char_captions into character_style and keeps non-style tags in captions", () => {
    const onCommit = vi.fn();
    const caption0 = "girl, akemi homura, artist:foo, cel shading, smile";
    const caption1 = "boy, faceless male, hugging";
    const base = {
      ...recipe(),
      character: {
        enabled: true,
        captions: [
          { tokens: [{ id: "c0", text: caption0, sep: "", origins: ["source"] }], negative: [] },
          { tokens: [{ id: "c1", text: caption1, sep: "", origins: ["source"] }], negative: [] },
        ],
        add_male_caption: false,
      },
    };
    render(
      <SplitView
        analysisReady
        categories={{
          "akemi homura": "character",
          "artist:foo": "artist",
          "cel shading": "style",
          smile: "expression",
        }}
        frequency={new Map([["cel shading", 0.9]])}
        onCommit={onCommit}
        recipe={base}
        sourceCaptions={[
          { positive: caption0, negative: "", centers: [] },
          { positive: caption1, negative: "", centers: [] },
        ]}
        sourcePrompt={PROMPT}
        translateOn={false}
      />,
    );

    // 在角色提示词 #1 上拖选画风部分并标为画风角色块（按 4）
    const capRoot = screen.getByTestId("split-caption-0");
    const walker = document.createTreeWalker(capRoot, NodeFilter.SHOW_TEXT);
    const range = document.createRange();
    const start = caption0.indexOf("artist:foo");
    const end = caption0.indexOf("cel shading") + "cel shading".length;
    let seen = 0;
    for (let node = walker.nextNode(); node; node = walker.nextNode()) {
      const length = node.textContent?.length ?? 0;
      if (start >= seen && start <= seen + length) range.setStart(node, start - seen);
      if (end >= seen && end <= seen + length) {
        range.setEnd(node, end - seen);
        break;
      }
      seen += length;
    }
    const selection = window.getSelection()!;
    selection.removeAllRanges();
    selection.addRange(range);
    fireEvent.mouseUp(capRoot);
    fireEvent.keyDown(window, { key: "4" });

    expect(screen.getByText("画风角色块 1")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: /锁定画风/ }));
    const committed = onCommit.mock.calls[0][0] as Recipe;
    expect((committed.character_style ?? []).map((t) => t.text)).toEqual(["artist:foo, cel shading"]);
    expect(committed.character.captions[0].tokens.map((t) => t.text)).toEqual(["girl, akemi homura", "smile"]);
    expect(committed.character.captions[1].tokens.map((t) => t.text)).toEqual(["boy, faceless male, hugging"]);
  });

  it("auto-suggest marks style tags inside girl char_captions as character_style", () => {
    const onCommit = vi.fn();
    const caption0 = "girl, akemi homura, artist:foo, cel shading, smile";
    const base = {
      ...recipe(),
      character: {
        enabled: true,
        captions: [{ tokens: [{ id: "c0", text: caption0, sep: "", origins: ["source"] }], negative: [] }],
        add_male_caption: false,
      },
    };
    render(
      <SplitView
        analysisReady
        categories={{
          "akemi homura": "character",
          "artist:foo": "artist",
          "cel shading": "style",
          smile: "expression",
        }}
        frequency={new Map([["cel shading", 0.9]])}
        onCommit={onCommit}
        recipe={base}
        sourceCaptions={[{ positive: caption0, negative: "", centers: [] }]}
        sourcePrompt={PROMPT}
        translateOn={false}
      />,
    );
    fireEvent.click(screen.getByRole("button", { name: /采用建议/ }));
    fireEvent.click(screen.getByRole("button", { name: /锁定画风/ }));
    const committed = onCommit.mock.calls[0][0] as Recipe;
    expect((committed.character_style ?? []).map((t) => t.text)).toEqual(["artist:foo, cel shading"]);
    expect(committed.character.captions[0].tokens.map((t) => t.text)).toEqual(["girl, akemi homura", "smile"]);
  });
});
