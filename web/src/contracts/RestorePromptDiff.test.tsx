import { fireEvent, render, screen } from "@testing-library/react";
import { expect, it } from "vitest";

import { RestorePromptDiff } from "./RestorePromptDiff";
import type { FormatSummary } from "./types";

it("separates moved occurrences from deleted duplicates and highlights both sides of the full text", () => {
  const { container } = render(<RestorePromptDiff before={"a, b, c, a, a"} after={"b, c, a, a"}
    profile={{ separator: ",", newline: "separator" } as FormatSummary} />);
  expect(container.querySelectorAll(".is-before")).toHaveLength(1);
  expect(container.querySelectorAll(".is-moved")).toHaveLength(0);
  const reordered = render(<RestorePromptDiff before={"solo,\nstanding, smile"} after="standing, smile, solo"
    profile={{ separator: ",", newline: "separator" } as FormatSummary} />);
  expect(reordered.container.querySelectorAll(".is-moved")).toHaveLength(2);
  fireEvent.click(reordered.container.querySelector("button")!);
  expect(reordered.container.querySelectorAll("pre .is-moved")).toHaveLength(2);
  expect(reordered.container.querySelector("pre")?.textContent).toContain(",\nstanding, smile");
});

it("handles newlines in text-preserving formats inside the highlighted originals", () => {
  const { container } = render(<RestorePromptDiff before={"first\nsecond"} after={"first\nthird"}
    profile={{ separator: ",", newline: "keep" } as FormatSummary} />);
  expect(screen.getByText("second").closest("mark")?.classList.contains("is-before")).toBe(true);
  expect(container.querySelector("pre .is-after")?.textContent).toContain("third");
});
