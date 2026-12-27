import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { boardArtists, ContractStoryboard, DEFAULT_BOARD_FILTERS, filterBoardImages, groupRounds, roundCount } from "./ContractStoryboard";
import type { ContractDetail, ContractResultImage, ContractResults } from "./types";

function image(patch: Partial<ContractResultImage>): ContractResultImage {
  return {
    path: "outputs/x.png",
    run: "contract_1",
    frame_id: "f01",
    artist: "A",
    seed: 1,
    created_at: 100,
    current: true,
    picked: false,
    ...patch,
  };
}

const images = [
  image({ path: "a1.png", run: "contract_2", artist: "A", created_at: 300, seed: 11 }),
  image({ path: "b1.png", run: "contract_2", artist: "B", created_at: 290, seed: 12, picked: true }),
  image({ path: "a0.png", run: "contract_1", artist: "A", created_at: 100, seed: 13, current: false }),
  image({ path: "a2.png", run: "contract_2", artist: "A", created_at: 280, seed: 14 }),
];

describe("storyboard helpers", () => {
  it("groups by run and artist, newest round first", () => {
    const rounds = groupRounds(images);
    expect(rounds.map((round) => round.key)).toEqual(["contract_2|A", "contract_2|B", "contract_1|A"]);
    expect(rounds[0].images.map((item) => item.path)).toEqual(["a1.png", "a2.png"]);
    expect(rounds[0].startedAt).toBe(280);
    expect(roundCount(images)).toBe(3);
  });

  it("filters by artist, current prompt and picks", () => {
    expect(filterBoardImages(images, { ...DEFAULT_BOARD_FILTERS, artist: "A", currentPromptOnly: false }).map((item) => item.path)).toEqual(["a1.png", "a0.png", "a2.png"]);
    expect(filterBoardImages(images, DEFAULT_BOARD_FILTERS)).toHaveLength(3);
    expect(filterBoardImages(images, { ...DEFAULT_BOARD_FILTERS, pickedOnly: true }).map((item) => item.path)).toEqual(["b1.png"]);
  });

  it("lists artists by image count", () => {
    const results = { id: "c", frames: { f01: images, f02: [image({ path: "b2.png", frame_id: "f02", artist: "B" })] }, picks: {} } as ContractResults;
    expect(boardArtists(results)).toEqual([{ name: "A", count: 3 }, { name: "B", count: 2 }]);
  });
});

function frame(id: string, title: string) {
  return {
    id,
    title,
    source: null,
    member_index: null,
    is_custom: true,
    inspired_by: [],
    characters: [],
    size: null,
    prompts: { positive: `${title} prompt`, negative: "" },
    submit: { positive: `${title} prompt`, negative: "" },
  };
}

describe("ContractStoryboard", () => {
  afterEach(cleanup);
  const detail = {
    id: "c",
    request: { title: "测试契约" },
    frames: [frame("f01", "起手"), frame("f02", "收尾")],
    sources: { characters: {}, references: {}, action_group: null },
  } as unknown as ContractDetail;
  const results = { id: "c", frames: { f01: images }, picks: {} } as ContractResults;

  function renderBoard(overrides: Partial<Parameters<typeof ContractStoryboard>[0]> = {}) {
    const props = {
      detail,
      results,
      filters: DEFAULT_BOARD_FILTERS,
      tileSize: "s" as const,
      focusFrame: null,
      onFiltersChange: vi.fn(),
      onTileSizeChange: vi.fn(),
      onFocusHandled: vi.fn(),
      focusMode: false,
      onToggleFocus: vi.fn(),
      onBack: vi.fn(),
      onGenerate: vi.fn(),
      onOpenImage: vi.fn(),
      onTogglePick: vi.fn(),
      ...overrides,
    };
    render(<ContractStoryboard {...props} />);
    return props;
  }

  it("shows a stage badge only on labeled frames", () => {
    renderBoard({ detail: { ...detail, frames: [{ ...detail.frames[0], stage: "03" }, detail.frames[1]] } });
    expect(document.querySelector("#board-f01 .ct-frame-stage")?.textContent).toBe("03");
    expect(document.querySelector("#board-f02 .ct-frame-stage")).toBeNull();
  });

  it("keeps local images first and opens older source images within only this frame and artist", () => {
    const parent = image({ path: "old.png", seed: 46, source_contract_id: "parent", source_picked: true, current: false });
    const props = renderBoard({
      filters: { ...DEFAULT_BOARD_FILTERS, artist: "A" },
      results: {
        id: "c", frames: { f01: [images[0]] }, picks: {},
        linked: {
          source: { contract_id: "parent", title: "来源", file_hash: "sha" },
          frames: { f01: [parent, { ...parent, path: "other.png", artist: "B" },
            { ...images[0], source_contract_id: "parent", run: "original" }],
            f02: [{ ...parent, frame_id: "f02" }] },
          attempts: [{ frame_id: "f01", run: "r", source_contract_id: "parent", artist: "A", status: "failed", at: 1, error: "超时" }],
          counts: { frames: 2, images: 3, records: 4 }, missing: 1,
        },
      },
    });
    const first = within(document.getElementById("board-f01")!);
    expect(screen.getByText(/原图缺失/)).toBeTruthy();
    expect(first.getByText("2 次记录")).toBeTruthy();
    expect(first.getAllByRole("figure")).toHaveLength(1);
    fireEvent.click(first.getByRole("button", { name: "展开 1 张旧版图" }));
    expect(first.getAllByRole("figure")).toHaveLength(2);
    expect(first.getByText("来源已采用")).toBeTruthy();
    expect(first.getByText(/来源生成记录/)).toBeTruthy();
    expect(first.getByRole("link", { name: "查看来源帧" }).getAttribute("href")).toContain("contract=parent&view=board&frame=f01");
    expect(document.getElementById("board-f02")!.querySelector("figure")).toBeNull();
    fireEvent.click(first.getByRole("button", { name: "在本契约采用" }));
    expect(props.onTogglePick).toHaveBeenCalledWith(parent);
    fireEvent.click(first.getByRole("button", { name: /查看 f01 A seed 46/ }));
    expect(props.onOpenImage).toHaveBeenCalledWith(detail.frames[0], [
      expect.objectContaining({ path: images[0].path, otherRecords: [expect.objectContaining({ run: "original" })] }), parent,
    ], 1);
    expect(props.onFiltersChange).not.toHaveBeenCalled();
    expect(images[0].otherRecords).toBeUndefined();
  });

  it("expands the requested history from a frame card without changing the other frames", () => {
    const old = image({ source_contract_id: "parent", current: false });
    const props = renderBoard({
      focusFrame: "f01", expandHistory: true,
      results: { id: "c", frames: {}, picks: {}, linked: {
        frames: { f01: [old], f02: [{ ...old, frame_id: "f02" }] },
        source: { contract_id: "parent", file_hash: "v" },
        counts: { frames: 2, records: 2, images: 2 }, missing: 0, attempts: [],
      } },
    });
    expect(document.querySelectorAll("#board-f01 .ct-linked .is-old")).toHaveLength(1);
    expect(document.querySelectorAll("#board-f02 .ct-linked .is-old")).toHaveLength(0);
    expect(props.onFiltersChange).not.toHaveBeenCalled();
  });

  it("shows one row per frame with rounds, and generate for frames without images", () => {
    const props = renderBoard();
    const first = document.getElementById("board-f01")!;
    expect(within(first).getAllByText(/张$/).length).toBeGreaterThan(0);
    expect(first.querySelectorAll(".ct-round")).toHaveLength(2);
    expect(first.querySelectorAll(".ct-result.is-old")).toHaveLength(0);
    const currentOnly = screen.getByRole<HTMLInputElement>("checkbox", { name: "只看当前提示词" });
    expect(currentOnly.checked).toBe(true);
    fireEvent.click(currentOnly);
    expect(props.onFiltersChange).toHaveBeenCalledWith({ ...DEFAULT_BOARD_FILTERS, currentPromptOnly: false });
    const second = document.getElementById("board-f02")!;
    expect(within(second).getByText("还没有出图。")).toBeTruthy();
    fireEvent.click(within(second).getByRole("button", { name: /生成此帧/ }));
    expect(props.onGenerate).toHaveBeenCalledWith("f02");
  });

  it("links directly to a frame and marks it when selected", () => {
    renderBoard();
    expect(within(document.getElementById("board-f01")!).getByText("#1")).toBeTruthy();
    expect(within(document.getElementById("board-f02")!).getByText("#2")).toBeTruthy();
    const link = screen.getByRole("link", { name: "f02" });
    expect(link.getAttribute("href")).toBe("#/agent?contract=c&view=board&frame=f02");
    fireEvent.click(link);
    expect(window.location.hash).toBe(link.getAttribute("href"));
    expect(document.querySelector(".ct-board-row.is-target")?.id).toBe("board-f02");
    window.history.replaceState(null, "", "/");
  });

  it("opens the viewer over the filtered images of the frame", () => {
    const props = renderBoard({ filters: { ...DEFAULT_BOARD_FILTERS, artist: "A", currentPromptOnly: false } });
    fireEvent.click(screen.getByRole("button", { name: "查看 f01 A seed 14" }));
    const [openedFrame, opened, index] = vi.mocked(props.onOpenImage).mock.calls[0];
    expect(openedFrame.id).toBe("f01");
    expect(opened.map((item: ContractResultImage) => item.path)).toEqual(["a1.png", "a0.png", "a2.png"]);
    expect(index).toBe(2);
  });

  it("ignores a remembered artist that this contract does not have", () => {
    renderBoard({ filters: { ...DEFAULT_BOARD_FILTERS, artist: "Z" } });
    expect((screen.getByLabelText("按画风筛选") as HTMLSelectElement).value).toBe("");
    expect(document.getElementById("board-f01")!.querySelectorAll(".ct-result")).toHaveLength(3);
  });
});
