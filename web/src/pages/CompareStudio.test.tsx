import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { CompareStudio } from "./CompareStudio";

const mockIndex = {
  schema: "promptatelier.compare-index/v2",
  artists: [
    {
      id: "artist_1",
      name: "动画_电影感_nai4_改3",
      createdAt: "2026-11-28T00:00:00Z",
    },
  ],
  experiments: [
    {
      id: "exp_1",
      artistId: "artist_1",
      name: "去高光与 Vibe 测试",
      caseCount: 2,
      variantCount: 2,
      runnableCount: 3,
      succeededCount: 2,
      createdAt: "2026-11-28T00:00:00Z",
      updatedAt: "2026-11-28T00:00:00Z",
    },
  ],
  external_roots: [],
  legacy_migrated: false,
  legacy_available: true,
};

const mockExperiment = {
  schema: "promptatelier.compare-experiment/v2",
  id: "exp_1",
  artistId: "artist_1",
  name: "去高光与 Vibe 测试",
  brief: {
    goal: "测试去掉 shiny skin 是否能缓解油腻高光",
    hypothesis: "去除 shiny skin 后皮肤质感更干净",
    tags: ["去高光", "Agent"],
    updatedBy: "Agent",
  },
  cases: [
    {
      id: "case_1",
      name: "homura_01",
      artist: "动画_电影感_nai4_改3",
      template: {
        prompt: "1girl, shiny skin, bokeh",
        negative: "lowres",
        seed: 1001,
        width: 1024,
        height: 1024,
        steps: 28,
        scale: 6.0,
        cfg_rescale: 0.7,
        sampler: "k_euler_ancestral",
        model: "nai-diffusion-4-5-full",
        sourceImage: { filename: "homura_01.png", sourcePath: "output/homura_01.png" },
      },
    },
    {
      id: "case_2",
      name: "nanoha_02",
      artist: "动画_电影感_nai4_改3",
      template: {
        prompt: "1girl, solo",
        negative: "lowres",
        seed: 2002,
        width: 1024,
        height: 1024,
        steps: 28,
        scale: 6.0,
        cfg_rescale: 0.7,
        sampler: "k_euler_ancestral",
        model: "nai-diffusion-4-5-full",
        sourceImage: { filename: "nanoha_02.png", sourcePath: "output/nanoha_02.png" },
      },
    },
  ],
  variants: [
    {
      id: "var_base",
      name: "对照组 (基准)",
      role: "baseline",
      order: 0,
      visible: true,
    },
    {
      id: "var_clean",
      name: "去高光",
      role: "variant",
      order: 1,
      visible: true,
      promptDiff: { added: [], removed: ["shiny skin"] },
    },
  ],
  cells: {
    case_1: {
      var_base: {
        status: "succeeded",
        resultImage: { path: "output/r_base.png", seed: 1001 },
      },
      var_clean: {
        status: "succeeded",
        resultImage: { path: "output/r_clean.png", seed: 1001 },
      },
    },
    case_2: {
      var_base: { status: "idle" },
      var_clean: { status: "idle" },
    },
  },
  createdAt: "2026-11-28T00:00:00Z",
  updatedAt: "2026-11-28T00:00:00Z",
};

function setupFetchMock() {
  return vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
    const url = String(input);
    if (url.includes("/compare/v2/index")) {
      return new Response(JSON.stringify(mockIndex), { status: 200 });
    }
    if (url.includes("/compare/v2/experiments/exp_1")) {
      return new Response(JSON.stringify(mockExperiment), { status: 200 });
    }
    if (url.includes("/results/image-metadata")) {
      const path = new URL(url, "http://127.0.0.1").searchParams.get("path") || "unknown.png";
      return new Response(
        JSON.stringify({
          schema: "tags-machine-core.web.image-metadata/v1",
          path,
          filename: path.split("/").pop() || "unknown.png",
          size_bytes: 1024,
          modified_at: "2026-11-28T00:00:00Z",
          dimensions: { width: 1024, height: 1024 },
          png_text: {},
          parameters: { seed: 1001, scale: 6.0, steps: 28, sampler: "k_euler_ancestral", prompt: "1girl" },
          nodes: [],
          random_nodes: [],
        }),
        { status: 200 },
      );
    }
    if (url.includes("/results/image-parameter-diff")) {
      return new Response(
        JSON.stringify({ schema: "tags-machine-core.web.image-parameter-diff/v1", match: true, diff_count: 0, diffs: [] }),
        { status: 200 },
      );
    }
    return new Response(JSON.stringify({}), { status: 200 });
  });
}

describe("CompareStudio v2", () => {
  afterEach(() => {
    cleanup();
    vi.restoreAllMocks();
    window.location.hash = "";
  });

  it("renders artist sidebar, brief banner, sync button, and matrix with actual diff badges", async () => {
    setupFetchMock();
    render(<CompareStudio />);

    await waitFor(() => {
      expect(screen.getAllByText("去高光与 Vibe 测试").length).toBeGreaterThanOrEqual(1);
    });

    expect(screen.queryByText("发现旧版对比存档")).toBeNull();
    expect(screen.getByTestId("cv2-brief-banner")).toBeTruthy();
    expect(screen.getByText(/测试去掉 shiny skin 是否能缓解油腻高光/)).toBeTruthy();
    expect(screen.getByRole("button", { name: /同步/ })).toBeTruthy();
    expect(screen.getAllByText("动画_电影感_nai4_改3").length).toBeGreaterThanOrEqual(1);
    expect(screen.getByRole("button", { name: /导入目录新建实验/ })).toBeTruthy();
    expect(screen.getByRole("button", { name: /追加对比目录/ })).toBeTruthy();
    expect(screen.getByText("homura_01")).toBeTruthy();
    expect(screen.getByText("nanoha_02")).toBeTruthy();
    // case_2 does not contain shiny skin, so actual diff marks it as skipped
    expect(screen.getAllByText("无实际差异 (跳过)").length).toBeGreaterThanOrEqual(1);

    // Global dragover with Files must call preventDefault so browser never navigates to dropped file/folder
    const dragOverEvt = new Event("dragover", { bubbles: true, cancelable: true });
    Object.defineProperty(dragOverEvt, "dataTransfer", {
      value: { types: ["Files"], files: [], dropEffect: "none" },
    });
    window.dispatchEvent(dragOverEvt);
    expect(dragOverEvt.defaultPrevented).toBe(true);
  });

  it("switches across Matrix, Group by Diff, and Case Focus views and opens Recipe Drawer & Deep Compare", async () => {
    setupFetchMock();
    render(<CompareStudio />);

    await waitFor(() => {
      expect(screen.getByText("homura_01")).toBeTruthy();
    });

    // Open Recipe Drawer
    fireEvent.click(screen.getByRole("button", { name: /变体配方/ }));
    expect(screen.getByTestId("cv2-recipe-drawer")).toBeTruthy();

    // Open DeepCompareModalV2 from cell hover button
    const vsBtns = screen.getAllByRole("button", { name: /vs 对照组/ });
    fireEvent.click(vsBtns[0]);
    expect(screen.getByText("深度视觉对比")).toBeTruthy();
    expect(screen.getByRole("button", { name: /并排同步/ })).toBeTruthy();
    fireEvent.click(screen.getByTitle("关闭 (Esc)"));

    // Switch to Group by Diff
    fireEvent.click(screen.getByRole("button", { name: /按 Diff 分组/ }));
    expect(screen.getByText("当前画师全实验聚合")).toBeTruthy();
    expect(screen.getByText("联系表")).toBeTruthy();
    expect(screen.getByRole("button", { name: /连续对比本组/ })).toBeTruthy();
    expect(screen.getByRole("button", { name: /按住看基准/ })).toBeTruthy();

    // Switch to Case Focus
    fireEvent.click(screen.getByRole("button", { name: /单图精调/ }));
    expect(screen.getByRole("button", { name: /下一张底图/ })).toBeTruthy();
  });

  it("respects deep-link hash params and saves cell note from DeepCompareModalV2", async () => {
    window.location.hash = "#/compare?artist=artist_1&exp=exp_1&view=diff-group";
    const fetchSpy = setupFetchMock();
    render(<CompareStudio />);

    await waitFor(() => {
      expect(screen.getByText("当前画师全实验聚合")).toBeTruthy();
    });

    fireEvent.click(screen.getByRole("button", { name: /连续对比本组/ }));
    expect(screen.getByText("深度视觉对比")).toBeTruthy();

    const noteInput = screen.getByPlaceholderText(/给 Agent 留备注/);
    fireEvent.change(noteInput, { target: { value: "这张皮肤柔和很多" } });
    fireEvent.keyDown(noteInput, { key: "Enter" });

    await waitFor(() => {
      const patchCall = fetchSpy.mock.calls.find((call) => String(call[0]).includes("/cells/case_1/var_clean"));
      expect(patchCall).toBeTruthy();
      expect(String((patchCall?.[1] as RequestInit)?.body ?? "")).toContain("这张皮肤柔和很多");
    });
  });

  it("opens full row & 2D series navigation with rich labels when clicking Matrix source thumbnail", async () => {
    setupFetchMock();
    render(<CompareStudio />);

    await waitFor(() => {
      expect(screen.getByText("homura_01")).toBeTruthy();
    });

    // Click the source thumbnail in row 1 (homura_01)
    const srcImg = screen.getByRole("img", { name: "homura_01" });
    fireEvent.click(srcImg);

    const dialog = await screen.findByRole("dialog", { name: "图片详情" });
    // Shows descriptive label instead of generic 第 1 张, allows stepping right via 下一张图片/ArrowRight, and does not show redundant 下一列 button
    expect(dialog.textContent).toContain("homura_01 · 底图原图");
    expect(dialog.textContent).toContain("1 / 3");
    expect(dialog.textContent).not.toContain("第 1 张");
    expect(screen.queryByRole("button", { name: "下一列" })).toBeNull();

    // Step right to next column (对照组 (基准)) via keyboard ArrowRight
    fireEvent.keyDown(document, { key: "ArrowRight" });
    expect(dialog.textContent).toContain("homura_01 · 对照组 (基准)");
    expect(dialog.textContent).toContain("2 / 3");

    // Step down to next case row (nanoha_02) via 下一行 button
    fireEvent.click(screen.getByRole("button", { name: "下一行" }));
    expect(dialog.textContent).toContain("nanoha_02 · 底图原图");
    expect(dialog.textContent).toContain("2/2 行");
  });
});
