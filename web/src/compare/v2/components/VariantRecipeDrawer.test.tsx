import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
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
