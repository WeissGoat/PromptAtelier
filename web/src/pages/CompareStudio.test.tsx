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
      experimentTags: ["prompt", "params", "vibe"],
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
        similarity: { vsSource: { similarity: 0.991, dhashDistance: 0 } },
      },
      var_clean: {
        status: "succeeded",
        resultImage: { path: "output/r_clean.png", seed: 1001 },
        similarity: {
          vsBaseline: { similarity: 0.924, dhashDistance: 3 },
          vsSource: { similarity: 0.918, dhashDistance: 4 },
        },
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

function setupFetchMock(experiment = mockExperiment) {
  return vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
    const url = String(input);
    if (url.includes("/compare/v2/index")) {
      return new Response(JSON.stringify(mockIndex), { status: 200 });
    }
    if (url.includes("/compare/v2/experiments/exp_1")) {
      return new Response(JSON.stringify(experiment), { status: 200 });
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
    localStorage.removeItem("promptatelier.compare-matrix/v1/exp_1");
    sessionStorage.removeItem("promptatelier.compare-page/v1/exp_1");
    window.location.hash = "";
  });

  it("shows the exact inserted words only in matrix rows where the position resolved", async () => {
    const block = ["blue", "1.2::night, sky::", "blue", "solo focus", "sunlight", "blur", "highres", "detailed eyes"];
    const variant = {
      ...mockExperiment.variants[1],
      promptDiff: {
        added: [], removed: [],
        positionEdits: [{ op: "insert", block, to: { section: "phrase", after: ["bokeh"] } }],
      },
    };
    setupFetchMock({ ...mockExperiment, variants: [mockExperiment.variants[0], variant] });
    const { container } = render(<CompareStudio />);

    await waitFor(() => expect(container.querySelectorAll(".cv2-matrix-table tbody .cv2-changed-words")).toHaveLength(1));
    const change = container.querySelector(".cv2-matrix-table tbody .cv2-position-change");
    expect(change?.querySelector(".cv2-badge")?.textContent).toBe("新增 8 词 · bokeh 后");
    expect(change?.querySelector(".cv2-changed-words")?.textContent).toBe(block.join(", "));
    expect(container.querySelector(".cv2-matrix-table tbody .cv2-badge.pending")?.textContent).toContain("参照词未找到");
  });

  it("shows the before and after words for a row reorder and lets other rows expand long tag diffs", async () => {
    const first = { ...mockExperiment.cells.case_1.var_clean, cellOverride: { prompt: "1girl, bokeh, shiny skin" } };
    const second = { ...mockExperiment.cells.case_2.var_clean, cellOverride: { prompt: "1girl, solo, blue, sun, tree, cloud" } };
    setupFetchMock({
      ...mockExperiment,
      cells: {
        case_1: { ...mockExperiment.cells.case_1, var_clean: first },
        case_2: { ...mockExperiment.cells.case_2, var_clean: second },
      },
    });
    const { container } = render(<CompareStudio />);

    await waitFor(() => expect(container.querySelector(".cv2-matrix-table tbody .cv2-changed-words")?.textContent)
      .toBe("shiny skin, bokeh → bokeh, shiny skin"));
    const more = container.querySelector<HTMLDetailsElement>(".cv2-more-diffs")!;
    fireEvent.click(more.querySelector("summary")!);
    expect(more.open).toBe(true);
    expect(more.textContent).toContain("+cloud");
  });

  it("renders artist sidebar, brief banner, sync button, and matrix with actual diff badges", async () => {
    setupFetchMock();
    render(<CompareStudio />);

    await waitFor(() => {
      expect(screen.getAllByText("去高光与 Vibe 测试").length).toBeGreaterThanOrEqual(1);
    });

    expect(screen.queryByText("发现旧版对比存档")).toBeNull();
    expect(Array.from(screen.getByLabelText("实验标签").children, (tag) => tag.textContent))
      .toEqual(["提示词", "参数", "Vibe"]);
    expect(screen.getByTestId("cv2-brief-banner")).toBeTruthy();
    expect(screen.getByText(/测试去掉 shiny skin 是否能缓解油腻高光/)).toBeTruthy();
    expect(screen.getByRole("button", { name: /同步/ })).toBeTruthy();
    expect(screen.queryByRole("button", { name: /计算相似度/ })).toBeNull();
    expect(screen.getAllByText(/92\.4%/).length).toBeGreaterThanOrEqual(1);
    expect(screen.getAllByText("动画_电影感_nai4_改3").length).toBeGreaterThanOrEqual(1);
    expect(screen.getByRole("button", { name: /导入目录新建实验/ })).toBeTruthy();
    expect(screen.getByRole("button", { name: /追加对比目录/ })).toBeTruthy();
    expect(screen.getByText("homura_01")).toBeTruthy();
    expect(screen.getByText("nanoha_02")).toBeTruthy();
    expect(screen.getByText("#1")).toBeTruthy();
    expect(screen.getByText("#2")).toBeTruthy();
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

  it("puts reviewed experiments last without selecting them and restores their order when unchecked", async () => {
    const experiments = [
      mockIndex.experiments[0],
      { ...mockIndex.experiments[0], name: "新实验", id: "new", updatedAt: "2026-12-02T00:00:00Z" },
      { ...mockIndex.experiments[0], name: "已看过", id: "old", updatedAt: "2026-12-01T00:00:00Z" },
    ];
    const fetchMock = setupFetchMock().mockImplementation(async (input, init) => {
      const url = String(input);
      if (url.includes("/compare/v2/index")) {
        return Response.json({ ...mockIndex, experiments, reviewedExperimentIds: ["old"] });
      }
      if (url.endsWith("/experiments/new/review")) return new Response(init?.body);
      return Response.json(new URL(url, "http://localhost").pathname.endsWith("/experiments/exp_1") ? mockExperiment : {});
    });
    const { container } = render(<CompareStudio />);
    const order = () => Array.from(container.querySelectorAll(".cv2-exp-name"), (item) => item.textContent);
    await screen.findByText("homura_01");
    expect(order()).toEqual(["新实验", mockExperiment.name, "已看过"]);
    fireEvent.click(screen.getByRole("button", { name: "标记为已审 · 新实验" }));
    await waitFor(() => expect(order()).toEqual([mockExperiment.name, "新实验", "已看过"]));
    expect(fetchMock).toHaveBeenCalledWith(expect.stringContaining("/experiments/new/review"),
      expect.objectContaining({ method: "PUT", body: JSON.stringify({ reviewed: true }) }));
    expect(container.querySelector(".cv2-exp-item.active .cv2-exp-name")?.textContent).toBe(mockExperiment.name);
    fireEvent.click(screen.getByRole("button", { name: "取消已审 · 新实验" }));
    await waitFor(() => expect(order()).toEqual(["新实验", mockExperiment.name, "已看过"]));
    expect(fetchMock).toHaveBeenCalledWith(expect.stringContaining("/experiments/new/review"),
      expect.objectContaining({ method: "PUT", body: JSON.stringify({ reviewed: false }) }));
  });

  it("requests server pages, keeps the global pending count and searches beyond the visible rows", async () => {
    const requests: URL[] = [];
    setupFetchMock().mockImplementation(async input => {
      const url = new URL(String(input), "http://localhost");
      if (url.pathname.endsWith("/compare/v2/index")) return Response.json(mockIndex);
      if (!url.pathname.endsWith("/experiments/exp_1")) return Response.json({});
      requests.push(url);
      const query = url.searchParams.get("q") ?? "";
      const offset = Number(url.searchParams.get("offset"));
      const cases = query === "no match" ? [] : [mockExperiment.cases[query || offset ? 1 : 0]];
      return Response.json({ ...mockExperiment, cases, storage: "sqlite",
        page: { offset, limit: 50, query, total: query ? cases.length : 51, caseCount: 51,
          pendingCount: 17, ids: cases.map(c => c.id) } });
    });
    render(<CompareStudio />);
    await screen.findByText("homura_01");
    expect(requests[0].searchParams.get("limit")).toBe("50");
    expect(screen.getByText(/运行未完成 \(17\)/)).toBeTruthy();
    expect(screen.queryByLabelText("矩阵浏览方式")).toBeNull();
    fireEvent.click(screen.getByText("下一页"));
    await screen.findByText("nanoha_02");
    expect(requests[requests.length - 1]?.searchParams.get("offset")).toBe("50");
    expect(screen.getByText("#51")).toBeTruthy();
    fireEvent.change(screen.getByLabelText("搜索全部底图"), { target: { value: "no match" } });
    await screen.findByText(/没有匹配的底图/);
    expect(requests[requests.length - 1]?.searchParams.get("offset")).toBe("0");
    fireEvent.change(screen.getByLabelText("搜索全部底图"), { target: { value: "" } });
    await screen.findByText("homura_01");
  });

  it("requests full experiment diff counts and continues one group without reloading the matrix", async () => {
    window.location.hash = "#/compare?artist=artist_1&exp=exp_1&view=diff-group";
    const requests: URL[] = [];
    setupFetchMock().mockImplementation(async input => {
      const url = new URL(String(input), "http://localhost");
      if (url.pathname.endsWith("/compare/v2/index")) return Response.json(mockIndex);
      if (url.pathname.endsWith("/diff-groups")) {
        requests.push(url);
        const index = Number(url.searchParams.get("item_offset"));
        const item = { caseId: "case_" + index, caseName: "row" + index, variantId: "var_base",
          experimentId: "exp_1", variantName: "基准", status: "idle" };
        return Response.json({ totalGroups: 13, groups: [{ key: "__baseline__", label: "基准",
          isBaseline: true, diffKinds: [], actualDiff: {}, totalCount: 2, succeededCount: 0,
          ratings: { star: 0, pass: 0, fail: 0 }, items: [item] }] });
      }
      return Response.json({ ...mockExperiment, page: { offset: 0, limit: 50, query: "",
        total: 54, caseCount: 54, pendingCount: 17, ids: ["case_1", "case_2"] } });
    });
    render(<CompareStudio />);
    await screen.findByText("共 13 组");
    expect(requests[0].searchParams.get("experiment_id")).toBe("exp_1");
    fireEvent.click(screen.getByText(/加载更多/));
    await waitFor(() => expect(requests[1]?.searchParams.get("item_offset")).toBe("1"));
    expect(requests[1].searchParams.get("group_key")).toBe("__baseline__");
    await waitFor(() => expect(screen.queryByText(/加载更多/)).toBeNull());
    fireEvent.click(screen.getByText("下一页"));
    await waitFor(() => expect(requests[2]?.searchParams.get("offset")).toBe("12"));
  });

  it("defaults to continuous scrolling and resets the vertical position when paging or searching", async () => {
    const cases = Array.from({ length: 45 }, (_, index) => ({
      ...mockExperiment.cases[0], id: `case_${index + 1}`, name: `sample_${index + 1}`,
    }));
    setupFetchMock({ ...mockExperiment, cases });
    const { container } = render(<CompareStudio />);
    const mode = await screen.findByRole<HTMLSelectElement>("combobox", { name: "矩阵浏览方式" });
    const scroll = container.querySelector<HTMLDivElement>(".cv2-matrix-scroll")!;
    expect(mode.value).toBe("continuous");
    expect(screen.queryByText("下一页")).toBeNull();
    expect(screen.getByText("#1")).toBeTruthy();
    expect(scroll.querySelectorAll("tbody tr").length).toBeLessThan(cases.length);
    scroll.scrollTop = 4000;
    fireEvent.click(screen.getByText("回到顶部"));
    expect(scroll.scrollTop).toBe(0);

    fireEvent.change(mode, { target: { value: "20" } });
    scroll.scrollTop = 4000;
    scroll.scrollLeft = 150;
    fireEvent.click(screen.getByText("下一页"));
    expect(scroll.scrollTop).toBe(0);
    expect(scroll.scrollLeft).toBe(150);
    expect(screen.getByText("#21")).toBeTruthy();
    expect(screen.queryByText("#1")).toBeNull();
    scroll.scrollTop = 300;
    fireEvent.click(screen.getByText("上一页"));
    expect(scroll.scrollTop).toBe(0);
    expect(screen.getByText("#1")).toBeTruthy();
    scroll.scrollTop = 300;
    fireEvent.change(screen.getByPlaceholderText(/搜索底图/), { target: { value: "sample_45" } });
    expect(scroll.scrollTop).toBe(0);
    expect(screen.getByText("#45")).toBeTruthy();
  });

  it("resumes the matrix page, filter, thumbnail size and both scroll axes after leaving the experiment", async () => {
    const cases = Array.from({ length: 45 }, (_, index) => ({
      ...mockExperiment.cases[0], id: `case_${index + 1}`, name: `sample_${index + 1}`,
    }));
    setupFetchMock({ ...mockExperiment, cases });
    const first = render(<CompareStudio />);
    fireEvent.change(await screen.findByLabelText("矩阵浏览方式"), { target: { value: "20" } });
    fireEvent.change(screen.getByPlaceholderText(/搜索底图/), { target: { value: "sample" } });
    fireEvent.change(screen.getByRole("slider", { name: /缩略图/ }), { target: { value: "320" } });
    fireEvent.click(screen.getByText("下一页"));
    const scroll = first.container.querySelector<HTMLDivElement>(".cv2-matrix-scroll")!;
    scroll.scrollTop = 478;
    scroll.scrollLeft = 250;
    first.unmount();

    const second = render(<CompareStudio />);
    expect(await screen.findByText("#21")).toBeTruthy();
    expect(screen.getByDisplayValue("sample")).toBeTruthy();
    expect(screen.getByText("320px")).toBeTruthy();
    const resumed = second.container.querySelector<HTMLDivElement>(".cv2-matrix-scroll")!;
    expect(resumed.scrollTop).toBe(478);
    expect(resumed.scrollLeft).toBe(250);
    fireEvent.click(screen.getByText("上一页"));
    expect(resumed.scrollTop).toBe(0);
    expect(screen.getByText("#1")).toBeTruthy();
  });

  it("keeps source, baseline and variant thumbnails at the same resolution as the matrix slider changes", async () => {
    setupFetchMock();
    render(<CompareStudio />);

    const source = await screen.findByAltText("homura_01");
    const baseline = screen.getByAltText("homura_01 - 对照组 (基准)");
    const variant = screen.getByAltText("homura_01 - 去高光");
    const sizes = () => [source, baseline, variant].map((img) =>
      Number(new URL(img.getAttribute("src")!, window.location.href).searchParams.get("size")),
    );
    expect(sizes()).toEqual([480, 480, 480]);

    fireEvent.change(screen.getByRole("slider", { name: /缩略图/ }), { target: { value: "480" } });
    expect(sizes()).toEqual([720, 720, 720]);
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

  it("opens PureGalleryView with original images by default, supports HD 1280 toggle and layered Esc close", async () => {
    setupFetchMock();
    render(<CompareStudio />);

    await waitFor(() => {
      expect(screen.getByText("homura_01")).toBeTruthy();
    });

    // Multiple entries (toolbar + matrix bar) can open 纯图大视图
    const galleryBtns = screen.getAllByRole("button", { name: /纯图大视图/ });
    expect(galleryBtns.length).toBeGreaterThanOrEqual(1);
    fireEvent.click(galleryBtns[0]);

    const gallery = await screen.findByTestId("cv2-pure-gallery");
    expect(gallery.textContent).toContain("第 1 / 2 组");

    // Uses original image URL by default
    const imgs = gallery.querySelectorAll("img");
    expect(imgs.length).toBeGreaterThanOrEqual(2);
    expect(imgs[0].getAttribute("src")).toContain("/results/image");

    // Toggle quality to 高清 1280 -> switches to /results/thumb?...&size=1280
    fireEvent.click(screen.getByRole("button", { name: "高清 1280" }));
    const hdImgs = gallery.querySelectorAll("img");
    expect(hdImgs[0].getAttribute("src")).toContain("/results/thumb");
    expect(hdImgs[0].getAttribute("src")).toContain("size=1280");

    // Toggle off 底图原图 column
    fireEvent.click(screen.getByRole("button", { name: "底图原图" }));
    expect(gallery.querySelectorAll('img[alt*="底图原图"]').length).toBe(0);

    // Click an image to open ImageDetailDialog; first Esc closes detail only, second Esc closes PureGalleryView
    const galleryVariantImgs = gallery.querySelectorAll("img");
    fireEvent.click(galleryVariantImgs[0]);
    const dialog = await screen.findByRole("dialog", { name: "图片详情" });
    expect(dialog).toBeTruthy();

    fireEvent.keyDown(document, { key: "Escape" });
    await waitFor(() => {
      expect(screen.queryByRole("dialog", { name: "图片详情" })).toBeNull();
    });
    expect(screen.getByTestId("cv2-pure-gallery")).toBeTruthy();

    fireEvent.keyDown(window, { key: "Escape" });
    await waitFor(() => {
      expect(screen.queryByTestId("cv2-pure-gallery")).toBeNull();
    });
  });

  it("opens PureGalleryView scrolled and highlighted to a specific row or cell from MatrixView", async () => {
    setupFetchMock();
    render(<CompareStudio />);

    await waitFor(() => {
      expect(screen.getByText("nanoha_02")).toBeTruthy();
    });

    // Click row 2 ("nanoha_02") 大视图 button
    fireEvent.click(screen.getByTitle("在纯图大视图中定位到第 2 组"));
    const galleryRowTarget = await screen.findByTestId("cv2-pure-gallery");
    expect(galleryRowTarget.textContent).toContain("第 2 / 2 组");
    const rowEl = galleryRowTarget.querySelector('[data-case-id="case_2"]');
    expect(rowEl?.className).toContain("highlighted");

    fireEvent.click(screen.getByRole("button", { name: /退出/ }));
    await waitFor(() => {
      expect(screen.queryByTestId("cv2-pure-gallery")).toBeNull();
    });

    // Click specific cell ("case_1", "var_clean") 大视图 button
    const cellJumpBtns = screen.getAllByTitle("在纯图大视图中定位到此图");
    fireEvent.click(cellJumpBtns[1]);
    const galleryCellTarget = await screen.findByTestId("cv2-pure-gallery");
    const highlightedCell = galleryCellTarget.querySelector(
      '[data-case-id="case_1"] [data-variant-id="var_clean"]',
    );
    expect(highlightedCell?.className).toContain("highlighted");
  });

  it("uploads files via FormData, skips failed reads cleanly, and supports filtering out mismatched artists", async () => {
    const fetchSpy = vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
      const url = String(input);
      if (url.includes("/compare/v2/index")) {
        return new Response(JSON.stringify(mockIndex), { status: 200 });
      }
      if (url.includes("/compare/v2/experiments/exp_1")) {
        return new Response(JSON.stringify(mockExperiment), { status: 200 });
      }
      if (url.includes("/image-meta/inspect")) {
        const body = init?.body;
        expect(body).toBeInstanceOf(FormData);
        const uploaded = (body as FormData).get("file") as File | null;
        const name = uploaded?.name || "unknown.png";
        if (name === "broken.png") {
          return new Response(JSON.stringify({ detail: "corrupted image" }), { status: 400 });
        }
        return new Response(
          JSON.stringify({
            filename: name,
            source_path: `output/${name}`,
            source_hash: `hash_${name}`,
            dimensions: { width: 1024, height: 1024 },
            prompt: "1girl, solo",
            negative_prompt: "lowres",
            seed: 4242,
            steps: 28,
            scale: 6.0,
            sampler: "k_euler_ancestral",
            model: "nai-diffusion-4-5-full",
            artist: name === "same_artist.png" ? "动画_电影感_nai4_改3" : "other_artist",
          }),
          { status: 200 },
        );
      }
      return new Response(JSON.stringify({}), { status: 200 });
    });

    render(<CompareStudio />);
    await waitFor(() => {
      expect(screen.getByText("homura_01")).toBeTruthy();
    });

    fireEvent.click(screen.getByRole("button", { name: /导入底图/ }));
    const dialog = await screen.findByRole("dialog");
    const fileInput = dialog.querySelector('input[type="file"]') as HTMLInputElement;
    expect(fileInput).toBeTruthy();

    const files = [
      new File(["a"], "same_artist.png", { type: "image/png" }),
      new File(["b"], "other_artist.png", { type: "image/png" }),
      new File(["c"], "broken.png", { type: "image/png" }),
    ];
    fireEvent.change(fileInput, { target: { files } });

    await waitFor(() => {
      expect(screen.getByText("非当前画风")).toBeTruthy();
      expect(screen.getByRole("button", { name: /重试/ })).toBeTruthy();
      expect(
        screen.getByRole("button", { name: /导入 2 张底图（跳过 1 张失败）/ }),
      ).toBeTruthy();
    });

    // Enable "跳过非当前画风"
    fireEvent.click(screen.getByLabelText(/跳过非当前画风/));
    expect(screen.getByText("非当前画风，将跳过")).toBeTruthy();
    expect(
      screen.getByRole("button", { name: /导入 1 张底图（跳过 1 张非当前画风、1 张失败）/ }),
    ).toBeTruthy();
    expect(fetchSpy).toHaveBeenCalled();
  });

  it("imports cases directly from pasted local folder/file paths with space splitting, preview, and artist filter", async () => {
    const requestBodies: Array<Record<string, unknown>> = [];
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
      const url = String(input);
      if (url.includes("/compare/v2/index")) {
        return new Response(JSON.stringify(mockIndex), { status: 200 });
      }
      if (url.includes("/compare/v2/experiments/exp_1/cases/import")) {
        const body = JSON.parse(String(init?.body ?? "{}")) as Record<string, unknown>;
        requestBodies.push(body);
        if (body.dryRun) {
          return new Response(
            JSON.stringify({
              experimentId: "exp_1",
              source: "paths",
              dryRun: true,
              totalScanned: 3,
              importedCount: 2,
              skippedDuplicates: 1,
              skippedArtistMismatch: 0,
              artists: [
                { name: "动画_电影感_nai4_改3", count: 2 },
                { name: "other_artist", count: 1 },
              ],
              errors: [],
              previewItems: [
                {
                  name: "dup",
                  filename: "dup.png",
                  path: "D:\\AI\\design\\dup.png",
                  artist: "动画_电影感_nai4_改3",
                  seed: 1001,
                  scale: 6.0,
                  vibeCount: 1,
                  status: "duplicate",
                },
                {
                  name: "single",
                  filename: "single.png",
                  path: "D:\\AI\\design\\single.png",
                  artist: "动画_电影感_nai4_改3",
                  seed: 1002,
                  scale: 6.0,
                  vibeCount: 0,
                  status: "ready",
                },
                {
                  name: "other",
                  filename: "other.png",
                  path: "D:\\AI\\design\\other.png",
                  artist: "other_artist",
                  seed: 1003,
                  scale: 5.5,
                  vibeCount: 0,
                  status: "ready",
                },
              ],
              hasMorePreview: false,
              totalCases: 2,
            }),
            { status: 200 },
          );
        }
        return new Response(
          JSON.stringify({
            experimentId: "exp_1",
            source: "paths",
            dryRun: false,
            importedCount: 1,
            skippedDuplicates: 1,
            skippedArtistMismatch: 1,
            errors: [],
            totalCases: 3,
          }),
          { status: 200 },
        );
      }
      if (url.includes("/compare/v2/experiments/exp_1")) {
        return new Response(JSON.stringify(mockExperiment), { status: 200 });
      }
      return new Response(JSON.stringify({}), { status: 200 });
    });

    render(<CompareStudio />);
    await waitFor(() => {
      expect(screen.getByText("homura_01")).toBeTruthy();
    });

    fireEvent.click(screen.getByRole("button", { name: /导入底图/ }));
    fireEvent.click(await screen.findByRole("button", { name: /粘贴本地路径/ }));

    const textarea = screen.getByLabelText("本地路径列表");
    fireEvent.change(textarea, {
      target: {
        value:
          "D:\\AI\\design\\dup.png D:\\AI\\design\\single.png D:\\AI\\design\\other.png",
      },
    });
    expect(screen.getByText(/已识别 3 条路径/)).toBeTruthy();

    fireEvent.click(screen.getByRole("button", { name: /扫描预览 \(3\)/ }));
    await waitFor(() => {
      expect(screen.getByText(/预览结果：共 3 张 · 将导入 2 张 · 重复跳过 1 张/)).toBeTruthy();
      expect(screen.getByText("非当前画风")).toBeTruthy();
      expect(screen.getByText("重复，将跳过")).toBeTruthy();
    });

    // Toggling 跳过非当前画风 dynamically updates preview counts & badges
    fireEvent.click(screen.getByLabelText(/跳过非当前画风/));
    expect(
      screen.getByText(/预览结果：共 3 张 · 将导入 1 张 · 重复跳过 1 张 · 非当前画风跳过 1 张/),
    ).toBeTruthy();
    expect(screen.getByText("非当前画风，将跳过")).toBeTruthy();

    fireEvent.click(screen.getByRole("button", { name: /确认导入 1 张底图/ }));
    await waitFor(() => {
      expect(screen.getByText(/导入完成：新增 1 张 · 跳过重复 1 张 · 跳过非当前画风 1 张/)).toBeTruthy();
    });

    expect(requestBodies).toHaveLength(2);
    expect(requestBodies[0].dryRun).toBe(true);
    expect(requestBodies[0].paths).toEqual([
      "D:\\AI\\design\\dup.png",
      "D:\\AI\\design\\single.png",
      "D:\\AI\\design\\other.png",
    ]);
    expect(requestBodies[1]).toEqual({
      source: "paths",
      paths: [
        "D:\\AI\\design\\dup.png",
        "D:\\AI\\design\\single.png",
        "D:\\AI\\design\\other.png",
      ],
      recursive: true,
      artistFilter: "动画_电影感_nai4_改3",
      strictArtistMatch: true,
      dedupe: true,
      skipInvalid: true,
      limit: 0,
    });
  });
});
