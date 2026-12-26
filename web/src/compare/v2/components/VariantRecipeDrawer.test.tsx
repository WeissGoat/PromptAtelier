import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import * as api from "../api";
import { VariantRecipeDrawer } from "./VariantRecipeDrawer";
import type { CompareExperiment, VariantSpec } from "../types";

afterEach(cleanup);

function openDrawer() {
  const replaced = [{ from: "red", to: "blue" }];
  const variant: VariantSpec = {
    id: "history_variant", name: "对比", role: "variant", order: 1, visible: true,
    promptDiff: { added: [], removed: [], replaced },
  };
  const experiment: CompareExperiment = {
    id: "exp", schema: "v2", artistId: "artist", name: "配方", createdAt: "", updatedAt: "",
    variants: [variant], cells: {}, cases: [{ id: "case", name: "底图", template: {
      prompt: "red, sky, clouds", negative: "", model: "nai-diffusion-4-5-full",
      seed: 1, width: 64, height: 64, scale: 5, steps: 28, sampler: "k_euler",
    } }],
  };
  const update = vi.fn();
  render(<VariantRecipeDrawer isOpen sweepModalOpen={false} experiment={experiment}
    onClose={vi.fn()} onCloseSweep={vi.fn()} onAddVariant={() => ""} onAddSweep={vi.fn()}
    onUpdateVariant={update} onDuplicateVariant={vi.fn()} onRemoveVariant={vi.fn()} onReorderVariants={vi.fn()} />);
  return { update, replaced };
}

it("preserves imported replacements when editing added tags", () => {
  const { update, replaced } = openDrawer();
  const input = screen.getByLabelText("+ 新增 Tag");
  fireEvent.blur(input);
  expect(update).not.toHaveBeenCalled();
  fireEvent.change(input, { target: { value: "sun" } });
  fireEvent.blur(input);
  expect(update).toHaveBeenCalledWith("history_variant", {
    promptDiff: { added: ["sun"], removed: [], replaced },
  }, true);
});

it("only saves extracted recipes that reproduce the edited order", () => {
  const { update } = openDrawer();
  fireEvent.click(screen.getByText("从某张底图直接编辑提取 Diff"));
  const input = screen.getByDisplayValue("blue, sky, clouds");
  fireEvent.change(input, { target: { value: "sky, red, clouds" } });
  fireEvent.click(screen.getByText("自动计算并写入 Diff"));
  expect(screen.getByRole("alert")).toBeTruthy();
  expect(update).not.toHaveBeenCalled();
  fireEvent.change(input, { target: { value: "green, sky, clouds" } });
  fireEvent.click(screen.getByText("自动计算并写入 Diff"));
  expect(update).toHaveBeenCalledWith("history_variant", {
    promptDiff: { added: [], removed: [], replaced: [{ from: "red", to: "green" }] },
  }, true);
});

it("previews the whole character column and invalidates the preview after editing", async () => {
  const { update } = openDrawer();
  const preview = vi.spyOn(api, "previewPositions").mockResolvedValue({
    rolePreview: true, counts: { total: 21, ready: 19, pending: 1, duplicate: 1, noop: 0, done: 0 }, issues: [],
  });
  try {
    fireEvent.click(screen.getByText("跨角色配方"));
    const button = screen.getByText("应用角色配方") as HTMLButtonElement;
    expect(button.disabled).toBe(true);
    fireEvent.click(screen.getByText("预览跨角色配方"));
    await screen.findByText(/共 21 行/);
    expect(preview).toHaveBeenCalledWith("exp", expect.objectContaining({
      roleEdit: { source: { role: "<name>", work: "" }, target: { role: "2.0::<name>::", work: "" } },
    }), "case");
    expect(button.disabled).toBe(false);
    fireEvent.change(screen.getByLabelText("变体角色预设"), { target: { value: "1.5::<name>::" } });
    expect(button.disabled).toBe(true);
    fireEvent.click(screen.getByText("预览跨角色配方"));
    await screen.findByText(/共 21 行/);
    fireEvent.click(button);
    expect(update).toHaveBeenCalledWith("history_variant", {
      roleEdit: { source: { role: "<name>", work: "" }, target: { role: "1.5::<name>::", work: "" } },
    }, true);
  } finally {
    preview.mockRestore();
  }
});
