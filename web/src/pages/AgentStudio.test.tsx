import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { StrictMode } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { ApiClientError } from "../api/client";
import { contractsApi } from "../contracts/api";
import { draftFromContract, EMPTY_DRAFT } from "../contracts/ContractRequestPanel";
import { STORAGE_KEYS } from "../contracts/persist";
import type { ContractDetail, ContractSources, FormatSummary } from "../contracts/types";
import { AgentStudio } from "./AgentStudio";

vi.mock("../components/GenerationTasksPanel", () => ({
  GenerationTasksPanel: ({ contractId }: { contractId: string }) => <div>任务范围 {contractId}</div>,
}));
vi.mock("../contracts/ContractGeneratePanel", async (importOriginal) => ({
  ...await importOriginal<typeof import("../contracts/ContractGeneratePanel")>(),
  ContractGeneratePanel: () => null,
}));

function contract(id = "a"): ContractDetail {
  return {
    id,
    file: { path: `contracts/${id}.md`, hash: id, mtime: 1 },
    summary: {
      id, title: `历史 ${id}`, status: "pending", frame_count: 0, mtime: 1,
      target_format: "nai-v4", nodes: { characters: { c1: "series/one" }, action_group: "st_1" },
    },
    request: {
      schema: "v1", id, title: `历史 ${id}`, status: "pending", created_at: "", author: "",
      target_format: "nai-v4", requirements: `要求 ${id}`,
      nodes: {
        characters: { c2: { ref: "series/two" }, c1: { ref: "series/one" } },
        action_group: { ref: "st_1" }, clothing: { ref: "uniform" }, background: { ref: "classroom" },
      },
      options: { keep_order: false, allow_new_frames: false, max_new_frames: 0 },
    },
    sources: {
      characters: {
        c1: { path: "F:/角色/series/one", name: "角色一" },
        c2: { path: "F:/角色/series/two", name: "角色二" },
      },
      action_group: { path: "F:/动作改2/st_1", name: "st_1" },
      clothing: { path: "F:/服装/uniform", name: "校服" },
      background: { path: "F:/背景/classroom", name: "教室" },
      references: {},
    } as unknown as ContractSources,
    preamble: "", frames: [], stale: [], coverage: null, issues: [],
    issue_counts: { error: 0, warn: 0, info: 0 },
    profile: { id: "nai-v4", label: "NAI V4" } as FormatSummary,
  };
}

function requestPanel() {
  return within(screen.getByRole("region", { name: "请求与历史" }));
}

function selectHistory(id: string) {
  fireEvent.click(requestPanel().getByRole("button", { name: new RegExp(`历史 ${id}`) }));
}

function reuseCurrent() {
  fireEvent.click(requestPanel().getByRole("button", { name: "套用当前" }));
}

function savedDraft() {
  return JSON.parse(localStorage.getItem(STORAGE_KEYS.draft)!);
}

describe("AgentStudio history request reuse", () => {
  beforeEach(() => {
    localStorage.clear();
    vi.spyOn(contractsApi, "formats").mockResolvedValue([
      { id: "nai-v4", label: "NAI V4" }, { id: "nai-v4.5", label: "NAI V4.5" },
    ] as FormatSummary[]);
    vi.spyOn(contractsApi, "list").mockResolvedValue({ contracts: [contract().summary], now: 1 });
    vi.spyOn(contractsApi, "get").mockResolvedValue(contract());
    vi.spyOn(contractsApi, "results").mockImplementation(async (id) => ({ id, frames: {}, picks: {} }));
  });

  afterEach(() => {
    cleanup();
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  it("opens the selected contract once, showing read-only Markdown while the full request is pending", async () => {
    localStorage.setItem("promptatelier.agent-studio.active/v1", "a");
    let finish!: (data: ContractDetail) => void;
    vi.mocked(contractsApi.get).mockImplementation(() => new Promise(resolve => { finish = resolve; }));
    const preview = vi.spyOn(contractsApi, "preview").mockResolvedValue({
      title: "先读正文", requirements: "已保存的要求", frame_count: 131,
      frames: [{ id: "f01", title: "开场", positive: "first prompt" }],
    });
    render(<StrictMode><AgentStudio /></StrictMode>);
    expect(screen.queryByText(/在左侧选角色/)).toBeNull();
    expect(await screen.findByText("first prompt")).toBeTruthy();
    expect(contractsApi.get).toHaveBeenCalledTimes(1);
    expect(contractsApi.results).toHaveBeenCalledTimes(1);
    expect(preview).toHaveBeenCalledTimes(1);
    expect(screen.queryByRole("button", { name: "编辑定制要求" })).toBeNull();
    await act(async () => finish(contract()));
    expect(screen.queryByText("first prompt")).toBeNull();
    expect(await screen.findByRole("button", { name: "编辑定制要求" })).toBeTruthy();
  });

  it("can edit only the stage without resubmitting prompt blocks", async () => {
    const detail = contract();
    detail.sources = { characters: {}, clothing: null, background: null, action_group: null, references: {} };
    detail.frames = [{
      id: "f01", title: "镜头", stage: "序章", is_custom: true, inspired_by: [], characters: [], size: null,
      meta: {}, notes: "", source: null, member_ref: null, member_index: null, token_usage: null,
      prompts: { positive: "sky" }, submit: { positive: "sky" }, prompt_hash: "new",
    }];
    vi.mocked(contractsApi.get).mockResolvedValue(detail);
    const save = vi.spyOn(contractsApi, "saveFrame").mockResolvedValue(detail);
    localStorage.setItem("promptatelier.agent-studio.active/v1", "a");
    render(<AgentStudio />);
    expect(await screen.findByText("序章")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "编辑" }));
    fireEvent.change(screen.getByLabelText(/阶段 \/ 幕号/), { target: { value: "第二幕 · 重逢" } });
    fireEvent.click(screen.getByRole("button", { name: "保存到契约" }));
    fireEvent.click(screen.getByRole("button", { name: "确认保存" }));
    await waitFor(() => expect(save).toHaveBeenCalledWith("a", "f01", {}, "a", false, "第二幕 · 重逢"));
  });

  it("keeps all jump targets but only mounts editors and images near the viewport", async () => {
    const visible = new Map<string, () => void>();
    vi.stubGlobal("IntersectionObserver", class {
      constructor(private callback: (items: { isIntersecting: boolean }[]) => void) {}
      observe(el: Element) { visible.set(el.id, () => this.callback([{ isIntersecting: true }])); }
      disconnect() {}
    });
    const detail = contract();
    detail.sources = { characters: {}, clothing: null, background: null, action_group: null, references: {} };
    detail.frames = Array.from({ length: 131 }, (_, i) => ({
      id: "f" + (i + 1), title: "镜头", is_custom: true, inspired_by: [], characters: [], size: null,
      meta: {}, notes: "", source: null, member_ref: null, member_index: null, token_usage: null,
      prompts: { positive: "sky" }, submit: { positive: "sky" }, prompt_hash: "new",
    }));
    vi.mocked(contractsApi.get).mockResolvedValue(detail);
    localStorage.setItem("promptatelier.agent-studio.active/v1", "a");
    render(<AgentStudio />);
    await waitFor(() => expect(visible.has("frame-f131")).toBe(true));
    expect(document.querySelectorAll(".ct-frames > .ct-frame")).toHaveLength(131);
    expect(document.querySelectorAll(".ct-frame-actions")).toHaveLength(2);
    const target = document.getElementById("frame-f131")!;
    act(() => visible.get("frame-f131")!());
    expect(document.getElementById("frame-f131")).toBe(target);
    expect(within(target).getByRole("button", { name: "编辑" })).toBeTruthy();
  });

  it("pins the latest favorites without opening them, remembers them and restores the original order", async () => {
    const contracts = ["a", "b", "c"].map((id) => contract(id).summary);
    vi.mocked(contractsApi.list).mockResolvedValue({ contracts, now: 1 });
    const order = () => requestPanel().getAllByText(/^历史 /, { selector: "strong" }).map((title) => title.textContent);
    const { unmount } = render(<AgentStudio />);
    await screen.findByText("历史 c", { selector: "strong" });
    fireEvent.change(screen.getByLabelText("定制要求"), { target: { value: "保留草稿" } });
    fireEvent.click(requestPanel().getByRole("button", { name: "收藏契约 b" }));
    fireEvent.click(requestPanel().getByRole("button", { name: "收藏契约 c" }));
    expect(order()).toEqual(["历史 c", "历史 b", "历史 a"]);
    expect(requestPanel().getByText("已收藏 2 份，始终置顶")).toBeTruthy();
    expect(contractsApi.get).not.toHaveBeenCalled();
    expect(savedDraft().requirements).toBe("保留草稿");
    unmount();
    render(<AgentStudio />);
    await screen.findByText("历史 c", { selector: "strong" });
    expect(order()).toEqual(["历史 c", "历史 b", "历史 a"]);
    fireEvent.click(requestPanel().getByRole("button", { name: "取消收藏契约 c", pressed: true }));
    expect(order()).toEqual(["历史 b", "历史 a", "历史 c"]);
    fireEvent.click(requestPanel().getByRole("button", { name: "取消收藏契约 b" }));
    expect(order()).toEqual(["历史 a", "历史 b", "历史 c"]);
  });

  it("keeps favorites above node matches without duplicating them", async () => {
    const favorite = { ...contract("b").summary, nodes: { characters: { c1: "unrelated" } } };
    vi.mocked(contractsApi.list).mockResolvedValue({ contracts: [contract().summary, favorite], now: 1 });
    localStorage.setItem(STORAGE_KEYS.favorites, JSON.stringify({ ids: ["b", "removed"] }));
    render(<AgentStudio />);
    await screen.findByText("历史 a", { selector: "strong" });
    selectHistory("a");
    await screen.findByText("要求 a", { selector: "blockquote" });
    reuseCurrent();
    expect(requestPanel().getByText("已收藏 1 份，始终置顶")).toBeTruthy();
    expect(requestPanel().getAllByText("历史 b", { selector: "strong" })).toHaveLength(1);
    fireEvent.click(requestPanel().getByRole("button", { name: "取消收藏契约 b" }));
    expect(requestPanel().queryByText("历史 b", { selector: "strong" })).toBeNull();
    fireEvent.click(requestPanel().getByLabelText("按所选节点"));
    expect(requestPanel().getByText("历史 b", { selector: "strong" })).toBeTruthy();
  });

  it("only mounts the task panel for the selected contract", async () => {
    vi.mocked(contractsApi.list).mockResolvedValue({ contracts: [contract("a").summary, contract("b").summary], now: 1 });
    vi.mocked(contractsApi.get).mockImplementation(async (id) => contract(id));
    render(<AgentStudio />);
    await screen.findByText("历史 a", { selector: "strong" });
    expect(screen.getByText(/选择契约后/)).toBeTruthy();
    selectHistory("a");
    expect(await screen.findByText("任务范围 a")).toBeTruthy();
    selectHistory("b");
    expect(await screen.findByText("任务范围 b")).toBeTruthy();
    expect(screen.queryByText("任务范围 a")).toBeNull();
  });

  it("derives the saved frames and their history without a separate selection or a generation request", async () => {
    const detail = contract();
    detail.sources = { characters: {}, clothing: null, background: null, action_group: null, references: {} };
    detail.frames = [{
      id: "f01", title: "第一帧", is_custom: true, inspired_by: [], characters: [], size: null,
      meta: {}, notes: "", source: null, member_ref: null, member_index: null, token_usage: null,
      prompts: { positive: "solo" }, submit: { positive: "solo" }, prompt_hash: "new",
    }];
    const child = contract("child");
    vi.mocked(contractsApi.get).mockImplementation(async id => id === "a" ? detail : child);
    vi.mocked(contractsApi.results).mockImplementation(async id => ({ id, picks: {}, frames: { f01: [{
      frame_id: "f01", path: "one.png", run: "run", current: true, created_at: 9, picked: true,
    }] } }));
    const clone = vi.spyOn(contractsApi, "clone").mockResolvedValue(child);
    const previous = window.location.hash;
    render(<AgentStudio />);
    await screen.findByText("历史 a", { selector: "strong" });
    selectHistory("a");
    fireEvent.click(await screen.findByRole("button", { name: "派生契约" }));
    const modal = within(screen.getByRole("dialog", { name: "派生契约" }));
    expect(modal.queryByRole("checkbox")).toBeNull();
    expect(modal.getByText(/自动关联 1 帧的 1 张历史图片/)).toBeTruthy();
    fireEvent.change(modal.getByLabelText("新契约标题"), { target: { value: "新分镜" } });
    fireEvent.click(modal.getByRole("button", { name: "创建派生契约" }));
    expect(clone).toHaveBeenCalledWith("a", { hash: "a", title: "新分镜", requirements: "要求 a" });
    expect(await screen.findByText("任务范围 child")).toBeTruthy();
    expect(window.location.hash).toContain("contract=child");
    window.history.replaceState(null, "", previous || "#/agent");
  });

  it("shows the full plan separately from the original requirements", async () => {
    const detail = contract();
    detail.preamble = "### 阶段安排\n1. 保持戒备\n2. 逐渐放松\n\n### 状态变化规划\n背景按镜头裁剪。";
    vi.mocked(contractsApi.get).mockResolvedValue(detail);
    render(<AgentStudio />);
    await screen.findByText("历史 a", { selector: "strong" });
    selectHistory("a");
    const summary = await screen.findByText("计划区", { selector: "summary" });
    expect(summary.closest("details")?.querySelector("pre")?.textContent).toBe(detail.preamble);
    expect(screen.getByText("要求 a", { selector: "blockquote" })).toBeTruthy();
  });

  it.each(["contract", "submitted", "matched_submission"] as const)("previews and restores a %s image only on confirmation", async source => {
    const detail = contract();
    detail.sources = { characters: {}, clothing: null, background: null, references: {}, action_group: null };
    detail.frames = [{
      id: "f01", title: "第一帧", is_custom: true, inspired_by: [], characters: [], size: null,
      meta: {}, notes: "", source: null, member_ref: null, member_index: null, token_usage: null,
      prompts: { positive: "solo,\nstanding,", negative: "standing, fog", "positive c2": "new character" },
      submit: { positive: "solo, standing" }, prompt_hash: "new",
    }];
    const images = ["new", "old"].map((hash, i) => ({
      frame_id: "f01", path: hash + ".png", run: hash, prompt_hash: hash, current: !i, created_at: 2-i, picked: false,
    }));
    vi.mocked(contractsApi.get).mockResolvedValue(detail);
    vi.mocked(contractsApi.results).mockResolvedValue({id: detail.id, frames: { f01: images }, picks: {}});
    const preview = vi.spyOn(contractsApi, "imagePrompts").mockImplementation(async (_id, image) => ({
      source, prompts: image.prompt_hash === "new" ? detail.frames[0].prompts
        : { positive: "solo, standing", negative: source === "contract" ? "fog" : "fog, panel extra" },
    }));
    const save = vi.spyOn(contractsApi, "saveFrame").mockResolvedValue(detail);
    render(<AgentStudio />);
    await screen.findByText("历史 a", { selector: "strong" });
    selectHistory("a");
    fireEvent.click(await screen.findByRole("button", { name: "查看 f01 第 1 张" }));
    const versionDiff = within(screen.getByRole("region", { name: "与上一版的提示词差异" }));
    expect(await versionDiff.findByText("new character")).toBeTruthy();
    expect(versionDiff.getByText("new character").closest("mark")?.title).toBe("加入的词");
    expect(screen.queryByRole("button", { name: "回退到此图提示词" })).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "下一张图片" }));
    expect(screen.getByText("这一帧没有更早的出图版本可对照。")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "回退到此图提示词" }));
    if (source === "contract") {
      expect(await screen.findByText("已找到出图时的契约提示词。")).toBeTruthy();
    } else {
      const edit = await screen.findByText("手动调整负面词");
      expect(edit.closest("details")?.open).toBe(false);
      fireEvent.click(edit);
      const field = await screen.findByRole("textbox", { name: /写回契约的负面词/ });
      expect((field as HTMLTextAreaElement).value).toBe("fog, panel extra");
      fireEvent.change(field, { target: { value: "fog" } });
    }
    const dialog = within(screen.getByRole("dialog", { name: "回退此帧提示词" }));
    expect(dialog.getByText("词和顺序相同，仅分隔或换行格式有变化。")).toBeTruthy();
    const negative = within(dialog.getByRole("region", { name: "主提示词 · 负面" }));
    expect(negative.getByText("standing").closest("mark")?.getAttribute("title")).toBe("移除的词");
    const fullText = negative.getByRole("button", { name: /查看全文对照/ });
    expect(fullText.getAttribute("aria-expanded")).toBe("false");
    fireEvent.click(fullText);
    expect(negative.getByText("standing").closest("pre")?.textContent).toContain("standing, fog");
    expect(negative.getByText("fog", { selector: "pre" }).textContent).toBe("fog");
    expect(preview).toHaveBeenCalledWith(detail.id, images[1]);
    expect(save).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "确认回退此帧" }));
    await waitFor(() => expect(save).toHaveBeenCalledWith(detail.id, "f01",
      { positive: "solo, standing", negative: "fog", "positive c2": "" }, detail.file.hash));
  });

  it("edits the current contract requirements separately from its plan", async () => {
    const detail = contract();
    detail.preamble = "已有计划";
    vi.mocked(contractsApi.get).mockResolvedValue(detail);
    const save = vi.spyOn(contractsApi, "saveRequirements").mockResolvedValue({
      ...detail, request: { ...detail.request, requirements: "修改后的要求" },
    });
    render(<AgentStudio />);
    await screen.findByText("历史 a", { selector: "strong" });
    selectHistory("a");
    fireEvent.click(await screen.findByRole("button", { name: "编辑定制要求" }));
    fireEvent.change(screen.getByRole("textbox", { name: "当前契约的定制要求" }),
      { target: { value: "修改后的要求" } });
    const preview = screen.getByRole("region", { name: "本次修改 · 定制要求" });
    expect(preview.textContent).toContain("− 要求 a");
    expect(preview.textContent).toContain("+ 修改后的要求");
    fireEvent.click(screen.getByRole("button", { name: "保存定制要求" }));
    const dialog = screen.getByRole("dialog", { name: "确认保存定制要求" });
    expect(dialog.querySelector(".source-diff-view")?.textContent).toContain("-要求 a");
    expect(dialog.querySelector(".source-diff-view")?.textContent).toContain("+修改后的要求");
    expect(save).not.toHaveBeenCalled();
    fireEvent.click(within(dialog).getByRole("button", { name: "取消" }));
    expect(save).not.toHaveBeenCalled();
    expect((screen.getByRole("textbox", { name: "当前契约的定制要求" }) as HTMLTextAreaElement).value).toBe("修改后的要求");
    fireEvent.click(screen.getByRole("button", { name: "保存定制要求" }));
    fireEvent.click(screen.getByRole("button", { name: "确认保存" }));
    expect(await screen.findByText("修改后的要求", { selector: "blockquote" })).toBeTruthy();
    expect(save).toHaveBeenCalledWith(detail.id, "修改后的要求", detail.file.hash);
    expect(screen.getByText("已有计划")).toBeTruthy();
  });

  it("keeps the draft on conflict and lets the user compare against the new disk version", async () => {
    const original = contract();
    const updated = { ...original, file: { ...original.file, hash: "new" },
      request: { ...original.request, requirements: "外部修改" } };
    vi.mocked(contractsApi.get).mockResolvedValueOnce(original).mockResolvedValue(updated);
    const save = vi.spyOn(contractsApi, "saveRequirements")
      .mockRejectedValueOnce(new ApiClientError("契约已变更", { status: 409 }))
      .mockResolvedValue(updated);
    render(<AgentStudio />);
    await screen.findByText("历史 a", { selector: "strong" });
    selectHistory("a");
    fireEvent.click(await screen.findByRole("button", { name: "编辑定制要求" }));
    const editor = screen.getByRole("textbox", { name: "当前契约的定制要求" }) as HTMLTextAreaElement;
    fireEvent.change(editor, { target: { value: "我的草稿" } });
    fireEvent.click(screen.getByRole("button", { name: "保存定制要求" }));
    fireEvent.click(screen.getByRole("button", { name: "确认保存" }));
    fireEvent.click(await screen.findByRole("button", { name: "保留草稿，与磁盘最新版对照" }));
    expect(editor.value).toBe("我的草稿");
    expect(screen.getByRole("region", { name: "本次修改 · 定制要求" }).textContent).toContain("− 外部修改");
    fireEvent.click(screen.getByRole("button", { name: "保存定制要求" }));
    fireEvent.click(screen.getByRole("button", { name: "确认保存" }));
    expect(save).toHaveBeenLastCalledWith(original.id, "我的草稿", "new");
  });

  it("copies the full request only on demand and clears the submitted draft after creation", async () => {
    const original = contract();
    vi.spyOn(contractsApi, "create").mockResolvedValue({ ...original, id: "new" });
    vi.spyOn(contractsApi, "prompt").mockResolvedValue("agent prompt");
    render(<AgentStudio />);
    await screen.findByText("历史 a", { selector: "strong" });
    selectHistory("a");

    await screen.findByText("要求 a", { selector: "blockquote" });
    expect(savedDraft()).toEqual(EMPTY_DRAFT);
    reuseCurrent();
    await waitFor(() => expect(savedDraft().requirements).toBe("要求 a"));
    const panel = requestPanel();
    expect(panel.getAllByText(/角色[一二]/).map((node) => node.textContent)).toEqual(["角色一", "角色二"]);
    expect((panel.getByLabelText("服装（可选）") as HTMLInputElement).value).toBe("校服");
    expect((panel.getByLabelText("背景（可选）") as HTMLInputElement).value).toBe("教室");
    expect((panel.getByLabelText("目标格式") as HTMLSelectElement).value).toBe("nai-v4");
    expect((panel.getByLabelText("保持顺序") as HTMLInputElement).checked).toBe(false);
    expect((panel.getByLabelText("允许新增帧") as HTMLInputElement).checked).toBe(false);
    expect((panel.getByLabelText("最多新增") as HTMLInputElement).value).toBe("0");

    fireEvent.change(panel.getByLabelText("定制要求"), { target: { value: "临时修改" } });
    fireEvent.click(screen.getByRole("button", { name: "刷新" }));
    await waitFor(() => expect(contractsApi.get).toHaveBeenCalledTimes(2));
    expect((panel.getByLabelText("定制要求") as HTMLTextAreaElement).value).toBe("临时修改");
    selectHistory("a");
    expect(savedDraft().requirements).toBe("临时修改");
    reuseCurrent();
    await waitFor(() => expect(savedDraft().requirements).toBe("要求 a"));

    fireEvent.change(panel.getByLabelText("定制要求"), { target: { value: "新要求" } });
    fireEvent.click(panel.getByRole("button", { name: "新建并生成要求" }));
    await waitFor(() => expect(contractsApi.create).toHaveBeenCalledWith({
      action_group: "F:/动作改2/st_1",
      characters: ["F:/角色/series/one", "F:/角色/series/two"],
      clothing: "F:/服装/uniform", background: "F:/背景/classroom",
      requirements: "新要求", target_format: "nai-v4",
      options: { keep_order: false, allow_new_frames: false, max_new_frames: 0 },
    }));
    await screen.findByRole("dialog", { name: "要求 prompt" });
    expect(savedDraft()).toEqual(EMPTY_DRAFT);
  });

  it("keeps a new draft typed while creation is still pending", async () => {
    localStorage.setItem(STORAGE_KEYS.draft, JSON.stringify(draftFromContract(contract())));
    let finish!: (created: ContractDetail) => void;
    vi.spyOn(contractsApi, "create").mockReturnValue(new Promise(resolve => { finish = resolve; }));
    vi.spyOn(contractsApi, "prompt").mockResolvedValue("agent prompt");
    vi.mocked(contractsApi.get).mockResolvedValue(contract("new"));
    render(<AgentStudio />);
    const panel = requestPanel();
    fireEvent.click(panel.getByRole("button", { name: "新建并生成要求" }));
    fireEvent.change(panel.getByLabelText("定制要求"), { target: { value: "下一份草稿" } });
    await act(async () => { finish(contract("new")); });
    await screen.findByRole("dialog", { name: "要求 prompt" });
    expect(savedDraft().requirements).toBe("下一份草稿");
  });

  it("keeps the draft on page load and history clicks, with undo for both copying and clearing", async () => {
    const previous = { ...draftFromContract(contract()), requirements: "未提交草稿" };
    localStorage.setItem(STORAGE_KEYS.draft, JSON.stringify(previous));
    localStorage.setItem("promptatelier.agent-studio.active/v1", "a");
    const historical = contract();
    historical.request.nodes.clothing = null;
    historical.request.nodes.background = null;
    historical.sources.clothing = null;
    historical.sources.background = null;
    vi.mocked(contractsApi.get).mockResolvedValue(historical);
    render(<AgentStudio />);

    await screen.findByRole("heading", { name: "历史 a" });
    await screen.findByText("历史 a", { selector: "strong" });
    expect(savedDraft().requirements).toBe("未提交草稿");
    selectHistory("a");
    expect(savedDraft()).toEqual(previous);
    reuseCurrent();
    await waitFor(() => expect(savedDraft().requirements).toBe("要求 a"));
    expect(savedDraft().clothing).toBeNull();
    expect(savedDraft().background).toBeNull();
    const panel = requestPanel();
    fireEvent.click(panel.getByRole("button", { name: "撤销" }));
    expect(savedDraft()).toEqual(previous);
    fireEvent.change(panel.getByLabelText("添加角色"), { target: { value: "未选中的搜索词" } });
    fireEvent.click(panel.getByRole("button", { name: "清空" }));
    expect(savedDraft()).toEqual(EMPTY_DRAFT);
    expect((panel.getByLabelText("添加角色") as HTMLInputElement).value).toBe("");
    expect((panel.getByLabelText("最多新增") as HTMLInputElement).value).toBe("2");
    expect(screen.getByRole("heading", { name: "历史 a" })).toBeTruthy();
    fireEvent.click(panel.getByRole("button", { name: "撤销" }));
    expect(savedDraft()).toEqual(previous);
  });

  it("keeps the last selected contract when detail requests finish out of order", async () => {
    let resolveFirst!: (value: ContractDetail) => void;
    const first = new Promise<ContractDetail>((resolve) => { resolveFirst = resolve; });
    vi.mocked(contractsApi.list).mockResolvedValue({ contracts: [contract("a").summary, contract("b").summary], now: 1 });
    vi.mocked(contractsApi.get).mockImplementation((id) => id === "a" ? first : Promise.resolve(contract("b")));
    render(<AgentStudio />);
    await screen.findByText("历史 b", { selector: "strong" });
    selectHistory("a");
    expect((requestPanel().getByRole("button", { name: "套用当前" }) as HTMLButtonElement).disabled).toBe(true);
    selectHistory("b");
    await screen.findByRole("heading", { name: "历史 b" });
    expect(savedDraft()).toEqual(EMPTY_DRAFT);
    await act(async () => { resolveFirst(contract("a")); });
    reuseCurrent();
    expect(savedDraft().requirements).toBe("要求 b");
    expect(screen.getByRole("heading", { name: "历史 b" })).toBeTruthy();
  });

  it("preserves the draft when a contract cannot be parsed and retains unresolved node references", async () => {
    vi.mocked(contractsApi.get).mockResolvedValue({ id: "a", parse_error: "YAML 格式错误", text: "broken" } as ContractDetail);
    localStorage.setItem(STORAGE_KEYS.draft, JSON.stringify({ ...EMPTY_DRAFT, requirements: "保留草稿" }));
    render(<AgentStudio />);
    await screen.findByText("历史 a", { selector: "strong" });
    selectHistory("a");
    await screen.findByText("契约文件无法解析：YAML 格式错误");
    expect((requestPanel().getByRole("button", { name: "套用当前" }) as HTMLButtonElement).disabled).toBe(true);
    expect(savedDraft().requirements).toBe("保留草稿");

    const missing = contract();
    missing.sources.characters = {};
    missing.sources.action_group = null;
    const recovered = draftFromContract(missing);
    expect(recovered.characters).toEqual([{ ref: "series/one", name: "one" }, { ref: "series/two", name: "two" }]);
    expect(recovered.actionGroups).toEqual([{ ref: "st_1", name: "st_1" }]);
  });

  it("migrates the single group draft, adds, reorders and submits groups without duplicates", async () => {
    const { actionGroups, ...legacy } = draftFromContract(contract());
    localStorage.setItem(STORAGE_KEYS.draft, JSON.stringify({ ...legacy, actionGroup: actionGroups[0] }));
    vi.spyOn(contractsApi, "actionGroups").mockResolvedValue(["st_1", "st_2", "st_3"].map(name => ({
      name, ref: name, path: "F:/动作改2/" + name, kind: "st", member_count: 2, first_member: null,
    })));
    const create = vi.spyOn(contractsApi, "create").mockResolvedValue(contract());
    vi.spyOn(contractsApi, "prompt").mockResolvedValue("tools prompt");
    render(<AgentStudio />);
    const panel = requestPanel();
    expect(savedDraft().actionGroups).toEqual(actionGroups);
    fireEvent.focus(panel.getByLabelText("搜索动作组"));
    fireEvent.click(await panel.findByRole("option", { name: /st_2/ }));
    expect(panel.queryByRole("option", { name: /st_1|st_2/ })).toBeNull();
    fireEvent.click(panel.getByRole("option", { name: /st_3/ }));
    fireEvent.click(panel.getByRole("button", { name: "移除动作组 st_2" }));
    fireEvent.click(panel.getByRole("button", { name: "上移动作组 st_3" }));
    expect(savedDraft().actionGroups.map((g: { name: string }) => g.name)).toEqual(["st_3", "st_1"]);
    fireEvent.click(panel.getByRole("button", { name: "新建并生成要求" }));
    expect(create).toHaveBeenCalledWith(expect.objectContaining({ action_groups: ["st_3", "F:/动作改2/st_1"] }));
    await screen.findByRole("dialog", { name: "要求 prompt" });
  });

  it("restores all selected groups from history and matches the second group in filters", async () => {
    const detail = contract();
    detail.request.nodes.action_group = null;
    detail.request.nodes.action_groups = [{ ref: "st_1" }, { ref: "st_2" }];
    detail.summary.nodes.action_group = null;
    detail.summary.nodes.action_groups = ["st_1", "st_2"];
    detail.sources.action_group = null;
    vi.mocked(contractsApi.list).mockResolvedValue({ contracts: [detail.summary], now: 1 });
    vi.mocked(contractsApi.get).mockResolvedValue(detail);
    localStorage.setItem(STORAGE_KEYS.draft, JSON.stringify({ ...EMPTY_DRAFT, actionGroups: [{ ref: "st_2", name: "st_2" }] }));
    render(<AgentStudio />);
    await screen.findByText("历史 a", { selector: "strong" });
    selectHistory("a");
    await screen.findByRole("heading", { name: "历史 a" });
    reuseCurrent();
    expect(savedDraft().actionGroups).toEqual([{ ref: "st_1", name: "st_1" }, { ref: "st_2", name: "st_2" }]);
  });

  it("allows creating a groupless contract and opening referenced action drawer", async () => {
    const groupless = contract("free");
    groupless.request.nodes.action_group = null;
    groupless.summary.nodes.action_group = null;
    groupless.sources = {
      characters: {
        c1: {
          ref: "series/one", path: "F:/角色/series/one", id: "one", name: "角色一",
          sections: { character: ["char_one"] }, negative: [], content_hash: "h",
        },
      },
      action_group: null,
      clothing: null,
      background: null,
      references: {
        "st_other/01_hug": {
          index: 0, name: "01_hug", title: "拥抱", ref: "st_other/01_hug", group_ref: null,
          path: "F:/动作改2/st_other/01_hug", positive: "1girl, hug", negative: "",
          source_file: "tags.txt", classify: {}, character_scope: null, clothing_state: null,
        },
      },
    };
    groupless.frames = [{
      id: "f01", title: "跨组拥抱", source: "st_other/01_hug", source_kind: "external",
      is_custom: false, inspired_by: [], characters: ["c1"], size: null, meta: {}, notes: "",
      prompts: { positive: "1girl, hug" }, submit: { positive: "1girl, hug" },
      member_ref: "st_other/01_hug", member_index: null, prompt_hash: "h1", token_usage: null,
    }];
    localStorage.setItem(
      STORAGE_KEYS.draft,
      JSON.stringify({ ...EMPTY_DRAFT, characters: [{ ref: "F:/角色/series/one", name: "角色一" }], actionGroup: null, requirements: "纯原创" }),
    );
    const createSpy = vi.spyOn(contractsApi, "create").mockResolvedValue(groupless);
    vi.mocked(contractsApi.get).mockResolvedValue(groupless);
    vi.spyOn(contractsApi, "prompt").mockResolvedValue("tools prompt");
    render(<AgentStudio />);
    const panel = requestPanel();
    const createBtn = await panel.findByRole("button", { name: "新建并生成要求" });
    expect((createBtn as HTMLButtonElement).disabled).toBe(false);
    fireEvent.click(createBtn);
    await waitFor(() => expect(createSpy).toHaveBeenCalledWith(expect.objectContaining({
      action_group: null,
      characters: ["F:/角色/series/one"],
      requirements: "纯原创",
    })));
    const refButton = await screen.findByRole("button", { name: "引用动作 1" });
    fireEvent.click(refButton);
    const drawer = await screen.findByRole("complementary", { name: "动作组参考" });
    expect(within(drawer).getByText("引用动作参考")).toBeTruthy();
    expect(within(drawer).getByText("拥抱")).toBeTruthy();
    expect(within(drawer).getByText("用于 f01")).toBeTruthy();
  });
});
