import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { apiPost } from "../../../api/client";
import { type HistoryController } from "../useCustomHistory";
import { HistoryImport } from "./HistoryImport";

vi.mock("../../../api/client", async importOriginal => ({
  ...(await importOriginal<typeof import("../../../api/client")>()),
  apiPost: vi.fn(),
}));

const history: HistoryController = {
  refresh: vi.fn(async () => {}), error: "",
  listing: { ready: true, scanning: false, error: "", pendingRuns: 1, groups: [{
    key: "x", name: "Vibe 素材", artist: "画风 A", rows: 1, runs: 1, newRows: 1,
    experimentId: null, artistId: null, blocked: false,
  }] },
};
const preview = {
  direction: "B", token: "valid", newRows: 1, failed: 0, recipe: { vibe: { mode: "image_vibe", references: 1 } },
  rows: [{ id: "row", run: "compare_test", seed: 42, base: "b.png", result: "a.png", existing: false }],
};

describe("Custom 历史预览", () => {
  beforeEach(() => {
    Object.defineProperty(HTMLDialogElement.prototype, "showModal", { configurable: true, value() { this.open = true; } });
    Object.defineProperty(HTMLDialogElement.prototype, "close", { configurable: true, value() { this.open = false; } });
  });
  afterEach(() => { cleanup(); vi.clearAllMocks(); });

  it("shows the validated direction and waits for confirmation before saving", async () => {
    vi.mocked(apiPost).mockResolvedValueOnce(preview).mockResolvedValueOnce({ artistId: "artist", experimentId: "exp" });
    const onOpen = vi.fn(async () => {});
    render(<HistoryImport history={history} onClose={() => {}} onOpen={onOpen} />);
    fireEvent.click(screen.getByText("预览校验"));
    await screen.findByText(/基准 B → 对比 A/);
    expect(screen.getByText(/提取 1 份内嵌素材/)).toBeTruthy();
    expect(apiPost).toHaveBeenCalledTimes(1);
    fireEvent.click(screen.getByText("确认导入"));
    await waitFor(() => expect(onOpen).toHaveBeenCalledWith("artist", "exp"));
    expect(apiPost).toHaveBeenLastCalledWith("/compare/v2/custom-history/commit", { token: "valid" });
  });

  it("disables confirmation and shows a row's error when validation fails", async () => {
    vi.mocked(apiPost).mockResolvedValueOnce({ ...preview, failed: 1, token: null,
      rows: [{ ...preview.rows[0], error: "原图缺少 seed" }] });
    render(<HistoryImport history={history} onClose={() => {}} onOpen={async () => {}} />);
    fireEvent.click(screen.getByText("预览校验"));
    await screen.findByText(/原图缺少 seed/);
    expect((screen.getByText("确认导入") as HTMLButtonElement).disabled).toBe(true);
    expect(apiPost).toHaveBeenCalledTimes(1);
  });
});
