import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { CustomGroups, ImageRecord, RecipeSummary, TestPlan } from "./api";

const api = vi.hoisted(() => ({
  saveCustomGroups: vi.fn(), previewMaterialPlan: vi.fn(), startTestPlan: vi.fn(), listTestPlans: vi.fn(),
  listMaterialGroups: vi.fn(), getShelf: vi.fn(), getRecipe: vi.fn(), getLibraryNode: vi.fn(),
}));
vi.mock("./api", async (original) => ({ ...await original<typeof import("./api")>(), ...api }));
import { CustomGroupsDialog } from "./CustomGroupsDialog";
import { TestPlansDialog } from "./TestPlansDialog";
import { EMPTY_CUSTOM_GROUPS, customImageIds, newCustomGroup, recipesInGroup } from "./customGroups";
import { GroupPanel } from "./GroupPanel";

const image: ImageRecord = {
  id: "image1", path: "F:/corpus/a.png", rel_path: "a.png", size_bytes: 1, mtime_ns: 1, post: null,
  width: 64, height: 96, has_metadata: true, source_label: "NovelAI", model: "nai-diffusion-4-5-full",
  request_type: "PromptGenerateRequest", prompt: "artist:foo, 1girl", negative_prompt: "", char_captions: [],
  seed: 42, steps: 28, scale: 5, cfg_rescale: 0, sampler: "k_euler_ancestral", noise_schedule: "karras",
  vibe: { count: 0, hashes: [], strengths: [], information_extracted: [] }, flags: [],
};
const recipes: RecipeSummary[] = ["r1", "r2"].map((id) => ({ id, name: `配方 ${id}`, version: 1,
  stage: "edit", locked: true, source_image_id: image.id, group_id: null, updated_at: 1,
  source_group: { kind: "custom", id: id === "r1" ? "cg_child" : "cg_other" }, preparation: { status: "ready" } }));
function plan(status = "draft"): TestPlan {
  return { id: "test1", status, created_at: 1, job_id: null, recipe_ids: ["r1"], recipes: { r1: { name: "配方 r1", hash: "hash" } },
    shelf: { materials: [], facets: {} }, missing_variants: status === "awaiting_content" ? ["r1"] : [], estimated_count: 2, reuse_count: 0,
    items: [{ id: "i1", recipe_id: "r1", label: "原参重生", kind: "regenerate", status: "pending", preview: { prompt: "1girl", negative_prompt: "", seed: 42, size: { width: 64, height: 96 }, model: "nai-diffusion-4-5-full" } }] };
}
beforeEach(() => {
  Object.values(api).forEach((fn) => fn.mockReset());
  api.listTestPlans.mockResolvedValue({ plans: [] });
  api.listMaterialGroups.mockResolvedValue({ groups: [] });
  api.getShelf.mockResolvedValue({ materials: [], facets: {} });
});
afterEach(cleanup);

describe("persistent custom groups", () => {
  it("allows selecting custom grouping even for loose images", () => {
    const mode = vi.fn();
    render(<GroupPanel analysis={null} analyzing={null} llmAvailable={false} mode="custom" postBuckets={[]} monthBuckets={[]}
      selectedGroup={null} recipes={[]} onChangeMode={mode} onSelectGroup={vi.fn()} onSelectRepresentative={vi.fn()} onOpenRecipe={vi.fn()} />);
    expect(screen.getByRole("radio", { name: "自定义" }).getAttribute("aria-checked")).toBe("true");
    expect(screen.getByText(/尚未建立自定义分组/)).toBeTruthy();
    expect(screen.queryByRole("radio", { name: "投稿" })).toBeNull();
  });

  it("creates a group, moves selected images and saves without starting a test", async () => {
    api.saveCustomGroups.mockImplementation((_ws, doc) => Promise.resolve({ ...doc, revision: 1 }));
    const onSaved = vi.fn();
    render(<CustomGroupsDialog workspaceId="w" document={EMPTY_CUSTOM_GROUPS} images={[image]} initialGroup={null} onSaved={onSaved} onClose={vi.fn()} />);
    fireEvent.change(screen.getByLabelText("新组名称"), { target: { value: "线条风格" } });
    fireEvent.click(screen.getByRole("button", { name: "新建组" }));
    const groupId = (screen.getByLabelText("目标组") as HTMLSelectElement).options[1].value;
    fireEvent.click(screen.getByLabelText("选择 a.png"));
    fireEvent.change(screen.getByLabelText("目标组"), { target: { value: groupId } });
    fireEvent.click(screen.getByRole("button", { name: "移动勾选的 1 张" }));
    fireEvent.click(screen.getByRole("button", { name: "保存自定义分组" }));
    await waitFor(() => expect(onSaved).toHaveBeenCalled());
    expect(api.saveCustomGroups.mock.calls[0][1].membership).toEqual({ image1: groupId });
    expect(api.previewMaterialPlan).not.toHaveBeenCalled();
    expect(api.startTestPlan).not.toHaveBeenCalled();
  });

  it("renames without changing identity and resolves parent membership independently of automatic groups", async () => {
    const parent = { ...newCustomGroup("主类"), id: "cg_parent" };
    const child = { ...newCustomGroup("子类", "cg_parent"), id: "cg_child" };
    const doc: CustomGroups = { ...EMPTY_CUSTOM_GROUPS, revision: 3, groups: [parent, child], membership: { image1: child.id } };
    expect(customImageIds(doc, parent.id)).toEqual([image.id]);
    expect(recipesInGroup(recipes, doc, parent.id).map((recipe) => recipe.id)).toEqual(["r1"]);
    api.saveCustomGroups.mockResolvedValue(doc);
    render(<CustomGroupsDialog workspaceId="w" document={doc} images={[image]} initialGroup={child.id} onSaved={vi.fn()} onClose={vi.fn()} />);
    fireEvent.change(screen.getByLabelText("组名"), { target: { value: "人工改名" } });
    fireEvent.click(screen.getByRole("button", { name: "保存自定义分组" }));
    await waitFor(() => expect(api.saveCustomGroups).toHaveBeenCalled());
    const saved = api.saveCustomGroups.mock.calls[0][1];
    expect(saved.groups.find((group: { id: string }) => group.id === child.id).name).toBe("人工改名");
    expect(saved.membership).toEqual(doc.membership);
    expect(saved.revision).toBe(3);
  });
});

describe("explicit test selection", () => {
  const defaults = { include_regenerate: true, include_baseline: true, material_size: "source" };

  it("preselects only testable group recipes, including sources with regeneration warnings", () => {
    const group = { ...newCustomGroup("软影"), id: "cg_child" };
    const onTestGroup = vi.fn();
    const blocked = { ...recipes[1], source_group: recipes[0].source_group,
      preparation: { status: "needs_review" as const, reason: "画风尚未完成划分并锁定" } };
    const props = {
      analysis: null, analyzing: null, llmAvailable: false, mode: "custom" as const,
      postBuckets: [], monthBuckets: [], selectedGroup: group.id,
      customGroups: { ...EMPTY_CUSTOM_GROUPS, groups: [group] },
      onChangeMode: vi.fn(), onSelectGroup: vi.fn(), onSelectRepresentative: vi.fn(), onOpenRecipe: vi.fn(), onTestGroup,
    };
    const { rerender } = render(<GroupPanel {...props} recipes={[
      { ...recipes[0], preparation: { status: "ready", warnings: ["缺少底图"] } }, blocked,
    ]} />);
    fireEvent.click(screen.getByRole("button", { name: "测试此组配方" }));
    expect(onTestGroup).toHaveBeenCalledWith(["r1"]);
    rerender(<GroupPanel {...props} recipes={[blocked]} />);
    expect((screen.getByRole("button", { name: "测试此组配方" }) as HTMLButtonElement).disabled).toBe(true);
  });

  it("warns about missing bases and never submits a disabled or missing initial recipe", async () => {
    const warning = "源图是局部重绘或图生图，元数据里没有底图，无法完全复现。";
    const draft = plan();
    draft.items[0].warnings = [warning];
    api.previewMaterialPlan.mockResolvedValue(draft);
    render(<TestPlansDialog workspaceId="w" initialIds={["r1", "r2", "deleted"]} onClose={vi.fn()} recipes={[
      { ...recipes[0], preparation: { status: "ready", warnings: [warning] } },
      { ...recipes[1], preparation: { status: "needs_review", reason: "待复核" } },
    ]} />);
    expect(screen.getByText(warning)).toBeTruthy();
    const ready = screen.getByRole("checkbox", { name: /配方 r1/ }) as HTMLInputElement;
    const blocked = screen.getByRole("checkbox", { name: /配方 r2/ }) as HTMLInputElement;
    expect(ready.checked && !ready.disabled).toBe(true);
    expect(blocked.disabled && !blocked.checked).toBe(true);
    const preview = screen.getByRole("button", { name: "预览测试计划" }) as HTMLButtonElement;
    fireEvent.click(ready);
    expect(preview.disabled).toBe(true);
    fireEvent.click(ready);
    fireEvent.click(screen.getByLabelText("配方原图测试"));
    fireEvent.click(screen.getByLabelText("素材测试"));
    fireEvent.click(preview);
    expect(api.previewMaterialPlan).toHaveBeenCalledWith("w", ["r1"], 0, {}, 1, { ...defaults, include_baseline: false });
    await screen.findByRole("button", { name: "开始测试生图" });
    expect(screen.getAllByText(warning)).toHaveLength(2);
    expect(api.startTestPlan).not.toHaveBeenCalled();
  });

  it("previews only materials and restores the saved size and stages from history", async () => {
    const options = { include_regenerate: false, include_baseline: false, material_size: "random" };
    const draft = { ...plan(), ...options, include_materials: true };
    draft.items[0].seeds = [42, 43];
    draft.items[0].sizes = [{ width: 832, height: 1216 }, { width: 1024, height: 1024 }];
    api.listTestPlans.mockResolvedValue({ plans: [draft] });
    api.previewMaterialPlan.mockResolvedValue(draft);
    render(<TestPlansDialog workspaceId="w" recipes={recipes} initialIds={["r1"]} onClose={vi.fn()} />);
    const preview = screen.getByRole("button", { name: "预览测试计划" }) as HTMLButtonElement;
    for (const label of ["原参重生", "配方原图测试", "素材测试"]) fireEvent.click(screen.getByLabelText(label));
    expect(preview.disabled).toBe(true);
    fireEvent.click(screen.getByLabelText("素材测试"));
    fireEvent.change(screen.getByLabelText("素材分辨率"), { target: { value: "random" } });
    fireEvent.click(preview);
    expect(api.previewMaterialPlan).toHaveBeenCalledWith("w", ["r1"], 3, {}, 1, options);
    expect(await screen.findByText(/种子 42 · 832×1216，种子 43 · 1024×1024/)).toBeTruthy();
    fireEvent.click(screen.getByLabelText("原参重生"));
    expect(screen.queryByRole("button", { name: "开始测试生图" })).toBeNull();
    fireEvent.change(screen.getByLabelText("素材分辨率"), { target: { value: "portrait" } });
    fireEvent.click(screen.getByRole("button", { name: /test1 · 待开始/ }));
    expect((screen.getByLabelText("原参重生") as HTMLInputElement).checked).toBe(false);
    expect((screen.getByLabelText("素材分辨率") as HTMLSelectElement).value).toBe("random");
  });

  it("does not create or start anything on open, then previews only selected recipes", async () => {
    api.previewMaterialPlan.mockResolvedValue({ ...plan(), anlas_estimate: {
      tier: null, is_opus: null, min_anlas: 0, max_anlas: 40,
      recipes: [{ recipe_id: "r1", name: "配方 r1", min_anlas: 0, max_anlas: 40 }],
      notes: ["账号档位未知"],
    } });
    api.startTestPlan.mockResolvedValue(plan("succeeded"));
    render(<TestPlansDialog workspaceId="w" recipes={recipes} initialIds={["r1"]} onClose={vi.fn()} />);
    expect(api.previewMaterialPlan).not.toHaveBeenCalled();
    expect(api.startTestPlan).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "预览测试计划" }));
    await waitFor(() => expect(api.previewMaterialPlan).toHaveBeenCalledWith("w", ["r1"], 3, {}, 1, defaults));
    expect(await screen.findByText("计划预计 0–40 点 Anlas")).toBeTruthy();
    expect(screen.getByText("配方 r1 · 0–40 点")).toBeTruthy();
    expect(api.getRecipe).not.toHaveBeenCalled();
    expect(api.startTestPlan).not.toHaveBeenCalled();
    fireEvent.click(await screen.findByRole("button", { name: "开始测试生图" }));
    await waitFor(() => expect(api.startTestPlan).toHaveBeenCalledWith("w", "test1"));
  });

  it("sends groups, member counts and the per-recipe image limit without loading prompts", async () => {
    api.listMaterialGroups.mockImplementation((role) => Promise.resolve({ groups: [{ id: role, count: 5 }] }));
    api.previewMaterialPlan.mockResolvedValue(plan());
    render(<TestPlansDialog workspaceId="w" recipes={recipes} initialIds={["r2"]} onClose={vi.fn()} />);
    await screen.findByText("character（5）");
    for (const [label, value] of [["人物组", "character"], ["动作组", "action"], ["取人物数", "2"], ["取动作数", "3"], ["每配方组合数上限", "6"]]) {
      fireEvent.change(screen.getByLabelText(label), { target: { value } });
    }
    fireEvent.click(screen.getByRole("button", { name: "预览测试计划" }));
    await waitFor(() => expect(api.previewMaterialPlan).toHaveBeenCalledWith("w", ["r2"], 6, {
      character_group: "character", action_group: "action", character_count: 2, action_count: 3,
    }, 1, defaults));
    expect(api.getRecipe).not.toHaveBeenCalled();
    expect(api.startTestPlan).not.toHaveBeenCalled();
  });

  it("previews one round and renders all three images per material pair", async () => {
    const done = plan("succeeded");
    const row = { ...done.items[0], role: "variant" as const, results: [0, 1, 2].map((index) => ({
      index, seed: 42 + index, status: "succeeded" as const, image_path: `/runs/${index}.png`,
    })) };
    done.items = Array.from({ length: 7 }, (_, n) => ({ ...row, id: `pair${n}`, label: `组合${n}` }));
    api.previewMaterialPlan.mockResolvedValue(done);
    render(<TestPlansDialog workspaceId="w" recipes={recipes} initialIds={["r1"]} onClose={vi.fn()} />);
    fireEvent.click(screen.getByRole("button", { name: "覆盖一轮" }));
    fireEvent.change(screen.getByLabelText("每组出图张数"), { target: { value: "3" } });
    fireEvent.click(screen.getByRole("button", { name: "预览测试计划" }));
    expect(await screen.findAllByRole("img")).toHaveLength(21);
    expect(api.previewMaterialPlan).toHaveBeenCalledWith("w", ["r1"], null, {}, 3, defaults);
  });

  it("rebuilds a historical awaiting-content plan with the current selection", async () => {
    api.listTestPlans.mockResolvedValue({ plans: [plan("awaiting_content")] });
    api.previewMaterialPlan.mockResolvedValue(plan());
    render(<TestPlansDialog workspaceId="w" recipes={recipes} initialIds={["r2"]} onClose={vi.fn()} />);
    fireEvent.click(await screen.findByRole("button", { name: /test1 · 待准备测试内容/ }));
    expect((screen.getByRole("button", { name: "开始测试生图" }) as HTMLButtonElement).disabled).toBe(true);
    fireEvent.click(screen.getByRole("button", { name: "预览测试计划" }));
    await waitFor(() => expect(api.previewMaterialPlan).toHaveBeenCalledWith("w", ["r1"], 3, {}, 1, defaults));
    expect(api.startTestPlan).not.toHaveBeenCalled();
  });
});
