import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { FrameNavigator } from "./FrameNavigator";
import type { ContractFrame, ContractResultImage } from "./types";

function makeFrame(id: string): ContractFrame {
  return {
    id, title: `场景 ${id}`, notes: `备注 ${id}`,
    source: null, is_custom: true, inspired_by: [], characters: [], size: null,
    meta: {}, prompts: {}, submit: {}, member_ref: null, member_index: null,
    prompt_hash: "", token_usage: null,
  };
}

const frames = Array.from({ length: 102 }, (_, i) => makeFrame(`f${String(i + 1).padStart(2, "0")}`));
frames.splice(26, 0, { ...makeFrame("f26f"), stage: "第二幕 · 重逢" });

function image(id: string): ContractResultImage {
  return { frame_id: id, path: `outputs/${id}.png`, run: "demo", created_at: 1, current: true, picked: false };
}

function renderDirectory(view: "board" | "contract") {
  const onJump = vi.fn();
  const results = { id: "demo", frames: Object.fromEntries(frames.map(({ id }) => [id, [image(id)]])), picks: {} };
  const { container } = render(<section>
    <FrameNavigator frames={frames} view={view} results={results} onJump={onJump} />
    {frames.map(({ id }) => <article id={`${view === "board" ? "board" : "frame"}-${id}`} key={id} />)}
  </section>);
  const trigger = screen.getByRole("button", { name: "帧目录" });
  return { trigger, onJump, container };
}

function openDirectory(view: "board" | "contract") {
  const directory = renderDirectory(view);
  fireEvent.click(directory.trigger);
  return { ...directory, search: screen.getByRole("searchbox", { name: "搜索帧" }) };
}

describe("FrameNavigator", () => {
  afterEach(cleanup);

  it("finds frames by their optional stage", () => {
    const { search, onJump } = openDirectory("contract");
    fireEvent.change(search, { target: { value: "重逢" } });
    fireEvent.click(screen.getByRole("button", { name: /f26f.*第二幕/ }));
    expect(onJump).toHaveBeenCalledWith("f26f");
  });

  it("keeps inserted frames in contract order and previews the pointed frame without jumping", () => {
    const { search, onJump, container } = openDirectory("board");
    const allRows = screen.getAllByRole("button").filter(button => button.textContent?.includes("场景 "));
    expect(allRows).toHaveLength(103);
    expect(allRows.slice(25, 28).map(row => row.textContent)).toEqual([
      expect.stringContaining("#26f26场景 f26"),
      expect.stringContaining("#27f26f场景 f26f"),
      expect.stringContaining("#28f27场景 f27"),
    ]);
    fireEvent.change(search, { target: { value: "#27" } });
    expect(screen.getByRole("button", { name: /#27.*f26f/ })).toBeTruthy();
    fireEvent.change(search, { target: { value: "场景 f26f" } });
    const match = screen.getByRole("button", { name: /f26f/ });
    fireEvent.pointerMove(match);
    expect(onJump).not.toHaveBeenCalled();
    const thumbnails = container.querySelectorAll(".ct-frame-nav-preview img");
    expect(thumbnails).toHaveLength(1);
    expect(thumbnails[0].getAttribute("src")).toContain("f26f");
    fireEvent.click(match);
    expect(onJump).toHaveBeenCalledTimes(1);
    expect(onJump).toHaveBeenCalledWith("f26f");
    expect(screen.queryByRole("searchbox", { name: "搜索帧" })).toBeNull();
  });

  it("samples a long rail and previews by pointer position without moving the document", () => {
    const { trigger, onJump, container } = renderDirectory("board");
    const ticks = container.querySelector(".ct-frame-nav-ticks")!;
    expect(ticks.childElementCount).toBeGreaterThan(1);
    expect(ticks.childElementCount).toBeLessThan(frames.length);
    vi.spyOn(ticks, "getBoundingClientRect").mockReturnValue(new DOMRect(0, 100, 20, 300));
    fireEvent(trigger, new MouseEvent("pointermove", { bubbles: true, clientY: 325 }));
    const nearbyId = frames[Math.round((frames.length - 1) * 0.75)].id;
    expect(screen.getByRole("img", { name: `${nearbyId} 预览` })).toBeTruthy();
    expect(onJump).not.toHaveBeenCalled();
    fireEvent.pointerDown(document.body);
    expect(screen.queryByRole("dialog", { name: "选择帧" })).toBeNull();
  });

  it("tracks manual scrolling independently of explicit jumps", async () => {
    const { container, trigger, onJump } = renderDirectory("contract");
    const frameHeight = 300;
    const visibleIndex = frames.findIndex(frame => frame.id === "f26f");
    container.querySelectorAll("article").forEach((row, index) => {
      vi.spyOn(row, "getBoundingClientRect").mockReturnValue(new DOMRect(0, (index - visibleIndex) * frameHeight - 10, 600, frameHeight));
    });
    fireEvent.scroll(window);
    await waitFor(() => expect(trigger.title).toContain("f26f"));
    fireEvent.click(trigger);
    expect(screen.getByRole("button", { current: "location" }).textContent).toContain("场景 f26f");
    expect(onJump).not.toHaveBeenCalled();
  });

  it("dismisses a preview with Escape and jumps to a searched frame with Enter", () => {
    const { search, trigger, onJump } = openDirectory("contract");
    fireEvent.change(search, { target: { value: "f26f" } });
    fireEvent.keyDown(search, { key: "Escape" });
    expect(screen.queryByRole("searchbox", { name: "搜索帧" })).toBeNull();
    expect(onJump).not.toHaveBeenCalled();

    fireEvent.click(trigger);
    const reopenedSearch = screen.getByRole("searchbox", { name: "搜索帧" });
    fireEvent.change(reopenedSearch, { target: { value: "f26f" } });
    expect(screen.getByText("备注 f26f")).toBeTruthy();
    fireEvent.keyDown(reopenedSearch, { key: "Enter" });
    expect(onJump).toHaveBeenCalledWith("f26f");
  });
});
