import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { useState } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { createDefaultPromptBehavior } from "../workspace/storage";
import { buildComposeRenderRequest } from "../workspace/requestBuilder";
import type { PromptBehaviorParams } from "../workspace/types";
import { PromptBehaviorPanel } from "./PromptBehaviorPanel";

describe("PromptBehaviorPanel", () => {
  afterEach(cleanup);

  it("edits negative suppression rules and restores project options after deletion", () => {
    let current = createDefaultPromptBehavior();
    function Editor() {
      const [value, setValue] = useState(createDefaultPromptBehavior);
      current = value;
      return <PromptBehaviorPanel characterSections={[]} onChange={setValue} value={value} />;
    }
    function policy() {
      return buildComposeRenderRequest(
        { artist: null, character: null, action: null },
        { negative: "", width: 832, height: 1216, nt: 1, n: 1, seed: "-1" },
        { promptBehavior: current },
      ).compose.prompt_policy?.rules.negative_suppression;
    }
    render(<Editor />);
    const change = (label: string, value: string) =>
      fireEvent.change(screen.getByLabelText(label), { target: { value } });
    change("Negative Suppression state", "enabled");
    fireEvent.click(screen.getByText("添加过滤规则"));
    expect(screen.getByRole("alert")).toBeTruthy();
    change("规则 ID 1", "action");
    change("正向任一命中", "motion_blur， depth_of_field, ");
    change("正向全部命中", "outdoors");
    change("命中则跳过", "sharp_focus");
    change("移除画风正向词", "no_text");
    expect(screen.queryByRole("alert")).toBeNull();
    change("移除负面词", "blur, blurry");
    expect(screen.queryByRole("alert")).toBeNull();
    expect(policy()).toEqual({ enabled: true, options: { rules: [{
      id: "action", when_any: ["motion_blur", "depth_of_field"], when_all: ["outdoors"],
      unless_any: ["sharp_focus"], remove_artist_positive: ["no_text"], remove: ["blur", "blurry"],
    }] } });
    fireEvent.click(screen.getByText("添加过滤规则"));
    change("规则 ID 2", "action");
    expect(screen.getAllByText("请填写唯一的规则 ID。")).toHaveLength(2);
    fireEvent.click(screen.getByLabelText("删除规则 2"));
    fireEvent.click(screen.getByLabelText("删除规则 1"));
    expect(policy()?.options?.rules).toBeUndefined();
    change("Negative Suppression state", "disabled");
    expect(policy()).toEqual({ enabled: false });
    change("Negative Suppression state", "inherit");
    expect(policy()).toBeUndefined();
  });

  it("defaults to auto character prompts and inherited policy rules", () => {
    render(<PromptBehaviorPanel characterSections={["character", "role", "hair"]} onChange={vi.fn()} value={createDefaultPromptBehavior()} />);

    expect((screen.getByLabelText("Character Prompts Auto") as HTMLInputElement).checked).toBe(true);
    expect((screen.getByLabelText("Visibility Policy state") as HTMLSelectElement).value).toBe("inherit");
  });

  it("marks the NovelAI-only options when ComfyUI artists are in the workspace", () => {
    const view = render(<PromptBehaviorPanel characterSections={[]} onChange={vi.fn()} value={createDefaultPromptBehavior()} />);
    expect(screen.queryByText("ComfyUI 画风不使用此项")).toBeNull();

    view.rerender(<PromptBehaviorPanel characterSections={[]} comfyuiArtists onChange={vi.fn()} value={createDefaultPromptBehavior()} />);

    expect(screen.getAllByText("ComfyUI 画风不使用此项")).toHaveLength(2);
  });

  it("does not allow removing the last identity section", () => {
    const value: PromptBehaviorParams = {
      ...createDefaultPromptBehavior(),
      identityMinimal: { mode: "override", sections: ["character"] },
    };
    const onChange = vi.fn();
    render(<PromptBehaviorPanel characterSections={["character"]} onChange={onChange} value={value} />);

    fireEvent.click(screen.getByLabelText("Identity section character"));

    expect(onChange).not.toHaveBeenCalled();
    expect(screen.getByText(/At least one section/)).not.toBeNull();
  });

  it("shows advanced options only for enabled rules", () => {
    const onChange = vi.fn();
    const view = render(<PromptBehaviorPanel characterSections={[]} onChange={onChange} value={createDefaultPromptBehavior()} />);

    expect(screen.queryByLabelText("Visibility mode")).toBeNull();
    fireEvent.change(screen.getByLabelText("Visibility Policy state"), { target: { value: "enabled" } });

    expect(onChange).toHaveBeenCalledWith(expect.objectContaining({
      policyRules: expect.objectContaining({ visibility_policy: { state: "enabled" } }),
    }));
    view.rerender(<PromptBehaviorPanel characterSections={[]} onChange={onChange} value={{
      ...createDefaultPromptBehavior(),
      policyRules: { visibility_policy: { state: "enabled" } },
    }} />);
    expect(screen.getByLabelText("Visibility mode")).not.toBeNull();
  });
});
