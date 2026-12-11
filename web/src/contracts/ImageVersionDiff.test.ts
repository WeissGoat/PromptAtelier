import { expect, it } from "vitest";
import { previousVersion } from "./ImageVersionDiff";
import type { ContractResultImage } from "./types";

it("finds the preceding distinct version in frame history even when the viewer is filtered or reordered", () => {
  const image = (time: number, hash?: string, frame = "f01"): ContractResultImage => ({
    path: String(time), run: String(time), frame_id: frame, created_at: time, prompt_hash: hash, current: false, picked: false,
  });
  const selected = image(7, "a");
  const previous = image(4, "b");
  const history = [image(8, "newer"), image(6, "a"), image(5.9, "another-frame", "f02"), selected,
    image(1, "c"), image(5, undefined), previous];
  expect(previousVersion(selected, history)).toBe(previous);
  expect(previousVersion(previous, history)?.prompt_hash).toBe("c");
  expect(previousVersion(history[4], history)).toBeUndefined();
});
