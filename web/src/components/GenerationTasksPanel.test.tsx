import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { GenerationTasksPanel } from "./GenerationTasksPanel";

function response(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
}

function runningJob(status = "running") {
  return {
    id: "bg-7",
    name: "generate-batch",
    status,
    created_at: 1_780_000_000,
    events: [
      { type: "comfyui_queued", item_index: 0, at: 1 },
      { type: "comfyui_starting", item_index: 1, at: Date.now() / 1000 - 12 },
    ],
    result: {
      label: "Random · 3 张",
      kind: "random",
      output_dir: "outputs/compares/random_x",
      total: 3,
      counts: { queued: 1, running: 1, succeeded: 0, failed: 1, cancelled: 0 },
      items: [
        { index: 0, label: "pose-a", status: "failed", images: [], error: "backend exploded" },
        { index: 1, label: "pose-b", seed: 9, status: "running", images: [], error: null },
        { index: 2, label: "pose-c", status: "queued", images: [], error: null },
      ],
    },
  };
}

function interruptedJob(status = "interrupted") {
  return {
    id: "bg-8",
    name: "generate-batch",
    status,
    created_at: 1_780_000_000,
    updated_at: 1_780_000_090,
    events: [],
    result: {
      label: "Sequential · 2 个动作",
      kind: "sequential",
      output_dir: "outputs/compares/sequential_x",
      total: 2,
      counts: { queued: 1, running: 0, succeeded: 1, failed: 0, cancelled: 0 },
      items: [
        { index: 0, label: "#1 standing", seed: 5, status: "succeeded", images: [{ path: "outputs/a.png", meta: { elapsed_seconds: 7.3 } }], error: null },
        { index: 1, label: "#2 sitting", seed: 6, status: "queued", images: [], error: null },
      ],
    },
  };
}

describe("GenerationTasksPanel", () => {
  beforeEach(() => localStorage.clear());
  afterEach(() => {
    cleanup();
    vi.restoreAllMocks();
  });

  it("keeps the contract scope when changing and resetting filters", async () => {
    const ids: (string | null)[] = [];
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const params = new URL(String(input)).searchParams;
      ids.push(params.get("contract_id"));
      return response({
        contract_id: "契约+a", jobs: [], counts: { all: 0, failed: 0, resumable: 0, active: 0 },
      });
    });
    render(<GenerationTasksPanel contractId="契约+a" onOpenImage={() => undefined} />);
    expect(await screen.findByText("当前契约还没有出图任务。")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: /有失败/ }));
    await screen.findByText(/没有符合条件/);
    fireEvent.click(screen.getByText("重置筛选"));
    await screen.findByText("当前契约还没有出图任务。");
    expect(ids).toEqual(["契约+a", "契约+a", "契约+a"]);
  });

  it("does not display unscoped tasks returned by an older backend", async () => {
    vi.spyOn(globalThis, "fetch").mockResolvedValue(response({ jobs: [runningJob()] }));
    render(<GenerationTasksPanel contractId="a" onOpenImage={() => undefined} />);
    expect(await screen.findByText(/重启 Web 后端/)).toBeTruthy();
    expect(screen.queryByText("Random · 3 张")).toBeNull();
  });

  it("ignores a late response after switching contracts", async () => {
    let resolveOld!: (value: Response) => void;
    const first = new Promise<Response>((resolve) => { resolveOld = resolve; });
    const counts = { all: 1, failed: 0, resumable: 1, active: 0 };
    vi.spyOn(globalThis, "fetch").mockImplementationOnce(() => first).mockResolvedValueOnce(
      response({ contract_id: "b", jobs: [interruptedJob()], counts }),
    );
    const { rerender } = render(<GenerationTasksPanel key="a" contractId="a" onOpenImage={() => undefined} />);
    rerender(<GenerationTasksPanel key="b" contractId="b" onOpenImage={() => undefined} />);
    expect(await screen.findByText("Sequential · 2 个动作")).toBeTruthy();
    await act(async () => { resolveOld(response({ contract_id: "a", jobs: [runningJob()], counts })); });
    expect(screen.queryByText("Random · 3 张")).toBeNull();
    expect(screen.getByText("Sequential · 2 个动作")).toBeTruthy();
  });

  it("searches all saved failures and follows a resumed task even when it leaves the filter", async () => {
    const queries: URLSearchParams[] = [];
    let resumed = false;
    const job = interruptedJob("succeeded");
    const partial = {
      ...job, id: "old-123", result: {
        ...job.result, label: "雨后街景", counts: { ...job.result.counts, queued: 0, failed: 1 },
        items: [job.result.items[0], { ...job.result.items[1], status: "failed", labels: { frame: "f58" }, error: "HTTP 429" }],
      },
    };
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const url = new URL(String(input));
      if (url.pathname.endsWith("/generate/batch/old-123/resume")) {
        resumed = true;
        return response({ ...partial, status: "queued" });
      }
      const params = url.searchParams;
      queries.push(params);
      const found = params.get("batch_filter") === "failed" && params.has("oldest") && params.get("q") === "f58";
      const jobs = resumed
        ? params.get("q") === "old-123" ? [{ ...partial, status: "queued" }] : []
        : found ? [partial, { ...partial, id: "missing", can_resume: false }] : [job];
      return response({ jobs, counts: { all: 194, failed: 40, resumable: 43, active: 0 } });
    });
    render(<GenerationTasksPanel onOpenImage={() => undefined} pollIntervalMs={60_000} />);
    fireEvent.click(await screen.findByRole("button", { name: /有失败 40/ }));
    fireEvent.click((await screen.findAllByRole("button", { name: "下一页" }))[0]);
    await waitFor(() => expect(queries[queries.length - 1]?.get("offset")).toBe("8"));
    fireEvent.change(screen.getByLabelText("任务排序"), { target: { value: "oldest" } });
    fireEvent.change(screen.getByLabelText("搜索出图任务"), { target: { value: "f58" } });
    expect(await screen.findAllByText("f58 · HTTP 429")).toHaveLength(2);
    expect(queries[queries.length - 1]?.get("offset")).toBe("0");
    expect(screen.getByText(/缺少原始请求/)).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "继续剩余 1 项" }));
    expect(await screen.findByText(/没有符合条件/)).toBeTruthy();
    fireEvent.click(screen.getByText("查看进度"));
    expect(await screen.findByText("排队中", { selector: ".status-pill" })).toBeTruthy();
  });

  it("returns to the most recently updated page after resuming an old task", async () => {
    let resumed = false;
    const old = interruptedJob();
    const recent = runningJob();
    const counts = { all: 9, failed: 0, resumable: 1, active: 1 };
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const url = new URL(String(input));
      if (url.pathname.endsWith("/bg-8/resume")) {
        resumed = true;
        return response({ ...old, status: "queued" });
      }
      const params = url.searchParams;
      if (params.get("offset") === "8") return response({ jobs: [old], counts });
      const updated = resumed && params.get("sort_by") === "updated_at";
      return response({ jobs: updated ? [{ ...old, status: "queued", updated_at: Date.now() / 1000 }] : [recent], counts });
    });
    render(<GenerationTasksPanel onOpenImage={() => undefined} pollIntervalMs={60_000} />);
    fireEvent.click(await screen.findByRole("button", { name: "下一页" }));
    fireEvent.click(await screen.findByRole("button", { name: "继续剩余 1 项" }));
    expect(await screen.findByText("排队中", { selector: ".status-pill" })).toBeTruthy();
    expect(screen.getByText("1 / 2", { selector: ".task-pagination span" })).toBeTruthy();
    expect(screen.getByText(/^更新 /, { selector: ".task-card-time" })).toBeTruthy();
    fireEvent.change(screen.getByLabelText("任务排序"), { target: { value: "newest" } });
    expect(await screen.findByText("Random · 3 张")).toBeTruthy();
    expect(screen.getByText(/^提交 /, { selector: ".task-card-time" })).toBeTruthy();
  });

  it("includes the entire last day in local time and clears date filters", async () => {
    const queries: URLSearchParams[] = [];
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      queries.push(new URL(String(input)).searchParams);
      return response({ jobs: [], counts: { all: 0, failed: 0, resumable: 0, active: 0 } });
    });
    render(<GenerationTasksPanel onOpenImage={() => undefined} />);
    fireEvent.click(await screen.findByText("日期"));
    fireEvent.change(screen.getByLabelText("开始日期"), { target: { value: "2026-08-01" } });
    fireEvent.change(screen.getByLabelText("结束日期"), { target: { value: "2026-08-03" } });
    await waitFor(() => expect(queries[queries.length - 1]?.get("before")).toBe(String(new Date(2026, 7, 4).getTime() / 1000)));
    expect(queries[queries.length - 1]?.get("since")).toBe(String(new Date(2026, 7, 1).getTime() / 1000));
    fireEvent.click(screen.getByText("重置筛选"));
    await waitFor(() => expect(queries[queries.length - 1]?.has("since")).toBe(false));
    expect(queries[queries.length - 1]?.has("before")).toBe(false);
  });

  it("shows the running item's phase, failures as tiles, and stops a run", async () => {
    let cancelled = false;
    const fetchMock = vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const url = String(input);
      if (url.includes("/jobs/bg-7/cancel")) {
        cancelled = true;
        return response(runningJob("cancelling"));
      }
      if (url.includes("/jobs?name=generate-batch")) return response({ jobs: [runningJob(cancelled ? "cancelling" : "running")] });
      throw new Error(`Unexpected request: ${url}`);
    });
    render(<GenerationTasksPanel onOpenImage={() => undefined} pollIntervalMs={60_000} />);

    expect(await screen.findByText("Random · 3 张")).toBeTruthy();
    expect(screen.getByText(/正在启动 ComfyUI · 已 1[0-9] 秒/)).toBeTruthy();
    expect(screen.getByText("backend exploded")).toBeTruthy();
    expect(screen.getByText("排队中", { selector: "small" })).toBeTruthy();
    expect(screen.getByText("成功 0 / 3 · 失败 1 · 正在跑第 2 项")).toBeTruthy();

    fireEvent.click(screen.getByRole("button", { name: /停止/ }));
    await waitFor(() => expect(fetchMock.mock.calls.some(([input]) => String(input).includes("/jobs/bg-7/cancel"))).toBe(true));
    expect(await screen.findByText("正在停止")).toBeTruthy();
  });

  it("offers to resume an interrupted job and opens its images", async () => {
    let resumed = false;
    const fetchMock = vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const url = String(input);
      if (url.includes("/generate/batch/bg-8/resume")) {
        resumed = true;
        return response(interruptedJob("queued"));
      }
      if (url.includes("/jobs?name=generate-batch")) return response({ jobs: [interruptedJob(resumed ? "queued" : "interrupted")] });
      throw new Error(`Unexpected request: ${url}`);
    });
    const onOpenImage = vi.fn();
    render(<GenerationTasksPanel onOpenImage={onOpenImage} pollIntervalMs={60_000} />);

    expect(await screen.findByText("已中断")).toBeTruthy();
    expect(screen.getByText(/Web 后端重启时这个任务还没跑完/)).toBeTruthy();
    const image = screen.getByRole("img", { name: "#1 standing" }) as HTMLImageElement;
    expect(image.src).toContain("/results/thumb?path=outputs%2Fa.png&size=320");
    expect(screen.getByText("7.3 秒")).toBeTruthy();

    fireEvent.click(screen.getByRole("button", { name: "打开 #1 standing 大图" }));
    expect(onOpenImage).toHaveBeenCalledWith({ index: 0, items: [expect.objectContaining({ path: "outputs/a.png", label: "#1 standing" })] });

    fireEvent.click(screen.getByRole("button", { name: /继续剩余 1 项/ }));
    await waitFor(() => expect(fetchMock.mock.calls.some(([input]) => String(input).includes("/generate/batch/bg-8/resume"))).toBe(true));
    expect(await screen.findByText("排队中", { selector: ".status-pill" })).toBeTruthy();
  });

  it("remembers the thumbnail size and shows an empty state", async () => {
    vi.spyOn(globalThis, "fetch").mockResolvedValue(response({ jobs: [] }));
    render(<GenerationTasksPanel onOpenImage={() => undefined} />);

    expect(await screen.findByText(/还没有出图任务/)).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "大" }));
    expect(localStorage.getItem("promptatelier.task-tile-size/v1")).toBe("l");
    expect(screen.getByRole("button", { name: "大" }).getAttribute("aria-pressed")).toBe("true");
  });

  it("opens the correct frame when multiple items reuse the same image", async () => {
    const job = interruptedJob("succeeded");
    const shared = { path: "outputs/a.png", meta: {} };
    job.result.items = [
      { index: 0, label: "frame-one", seed: 5, status: "succeeded", images: [shared], error: null },
      { index: 1, label: "frame-two", seed: 5, status: "succeeded", images: [shared], error: null, cache_hit: true },
    ] as typeof job.result.items;
    job.result.counts = { queued: 0, running: 0, succeeded: 2, failed: 0, cancelled: 0 };
    vi.spyOn(globalThis, "fetch").mockResolvedValue(response({ jobs: [job] }));
    const onOpenImage = vi.fn();
    render(<GenerationTasksPanel onOpenImage={onOpenImage} />);
    expect(await screen.findByText("成功 2 / 2（含复用 1）")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "打开 frame-one 大图" }));
    expect(onOpenImage.mock.calls[0][0].index).toBe(0);
    fireEvent.click(screen.getByRole("button", { name: "打开 frame-two 大图" }));
    expect(onOpenImage.mock.calls[1][0].index).toBe(1);
  });

  it("shows incomplete status, actual success progress, and unexecuted count when a job stops with leftovers", async () => {
    const job = interruptedJob("succeeded");
    job.result.total = 4;
    job.result.counts = { queued: 0, running: 0, succeeded: 2, failed: 1, cancelled: 1 };
    job.result.items = [
      { index: 0, label: "f01", status: "succeeded", images: [{ path: "outputs/1.png", meta: {} }], error: null },
      { index: 1, label: "f02", status: "succeeded", images: [{ path: "outputs/2.png", meta: {} }], error: null, cache_hit: true },
      { index: 2, label: "f03", status: "failed", images: [], error: "HTTP 403" },
      { index: 3, label: "f04", status: "cancelled", images: [], error: null },
    ] as typeof job.result.items;
    vi.spyOn(globalThis, "fetch").mockResolvedValue(response({ jobs: [job] }));
    const { container } = render(<GenerationTasksPanel onOpenImage={() => undefined} pollIntervalMs={60_000} />);

    expect(await screen.findByText("未完成")).toBeTruthy();
    expect(screen.queryByText("已完成")).toBeNull();
    expect(screen.getByText("成功 2 / 4（含复用 1） · 失败 1 · 未执行 1")).toBeTruthy();
    expect(screen.getByText("未执行")).toBeTruthy();
    expect(screen.getByRole("button", { name: /继续剩余 2 项/ })).toBeTruthy();
    const bar = container.querySelector(".task-progress-bar span") as HTMLElement;
    expect(bar.style.width).toBe("50%");
  });
});
