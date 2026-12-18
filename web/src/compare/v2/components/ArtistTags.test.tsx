import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { VariantSpec } from "../types";
import { matchArtistVariant, parseArtistTags } from "../artistTags";
import { ArtistTags } from "./ArtistTags";

const artist = { id: "a", name: "画风 A", createdAt: "" };
const nodeRef = "画风/原名 & 1";
const response = (data: unknown) => new Response(JSON.stringify(data));
const tags = (text: string) => response({
  files: [
    { name: "notes.md", text: "other file" },
    { name: "tags.txt", path: nodeRef + "/tags.txt", text },
  ],
});
const open = () => fireEvent.click(screen.getByRole("button", { name: "tags.txt" }));

describe("画风正文核对", () => {
  it.each(["type, flags", " TYPE ， flags", "= ", "uc, lowres"])("stops before %s", (marker) => {
    const parsed = parseArtistTags(`\uFEFFsunlight,\r\nBokeh\r\n${marker}\r\nuc, red eyes\r\ngen_json, {}`);
    expect(parsed.prompt).toBe("sunlight,\nBokeh");
    expect(parsed.rest[0]).toBe(marker);
    expect([...parsed.counts.keys()]).toEqual(["sunlight", "bokeh"]);
  });

  it("checks whole tags and their counts, including both sides of a replacement", () => {
    const { counts } = parseArtistTags("# old\nNew_Tag, 1.5::light::, light blue");
    const replaced = [{ from: "old", to: "new tag" }];
    expect(matchArtistVariant(counts, { added: [], removed: ["light"], replaced }).matched).toBe(true);
    expect(matchArtistVariant(counts, { added: ["new tag"], removed: [], replaced }).matched).toBe(false);
    expect(matchArtistVariant(counts, { added: [], removed: [], replaced: [{ from: "new tag", to: "light blue" }] }).matched).toBe(false);
    expect(matchArtistVariant(counts, undefined).matched).toBe(false);
    expect(matchArtistVariant(new Map(), { added: [], removed: ["old"] }).matched).toBe(false);
  });
});

describe("ArtistTags", () => {
  beforeEach(() => {
    Object.defineProperty(HTMLDialogElement.prototype, "showModal", { configurable: true, value() { this.open = true; } });
    Object.defineProperty(HTMLDialogElement.prototype, "close", { configurable: true, value() { this.open = false; } });
  });
  afterEach(() => {
    cleanup();
    vi.restoreAllMocks();
  });

  it("reads the linked node on demand, folds long gen_json lines and reloads from disk", async () => {
    const json = "gen_json, " + "x".repeat(3000);
    const fetchMock = vi.spyOn(globalThis, "fetch")
      .mockResolvedValueOnce(tags("first\r\n=\r\nnegative\r\n" + json))
      .mockResolvedValueOnce(tags("updated"))
      .mockResolvedValueOnce(tags("reopened"));
    render(<ArtistTags artist={{ ...artist, nodeRef }} />);
    expect(fetchMock).not.toHaveBeenCalled();
    open();
    expect(await screen.findByText("first")).toBeTruthy();
    expect(fetchMock).toHaveBeenCalledWith(expect.stringContaining(`/nodes/source-files?${new URLSearchParams({ ref: nodeRef })}`));
    expect(screen.getByText("negative")).toBeTruthy();
    expect(screen.queryByText("other file")).toBeNull();
    expect(screen.getByText(json).closest("details")?.open).toBe(false);
    fireEvent.click(screen.getByText("重新读取"));
    expect(await screen.findByText("updated")).toBeTruthy();
    expect(screen.queryByText("first")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "关闭" }));
    open();
    expect(await screen.findByText("reopened")).toBeTruthy();
  });

  it("checks a variant only when all additions are present and all removals absent, and updates on reload", async () => {
    const base: VariantSpec = { id: "base", role: "baseline", name: "基准", order: 0, visible: true };
    const variant: VariantSpec = {
      ...base, id: "v", name: "变体 A", role: "variant", promptDiff: { added: ["sunlight"], removed: ["bokeh"] },
    };
    vi.spyOn(globalThis, "fetch")
      .mockResolvedValueOnce(tags("sunlight, bokeh\n=\nuc, other"))
      .mockResolvedValueOnce(tags("other\ntype, sunlight\n=\nuc, sunlight"))
      .mockResolvedValueOnce(tags("sunlight\ntype, bokeh\n=\nuc, bokeh"));
    render(<ArtistTags artist={{ ...artist, nodeRef }} variants={[
      base, variant, { ...variant, id: "params", name: "仅参数", promptDiff: undefined },
    ]} />);
    open();
    expect(await screen.findByText("变体 A")).toBeTruthy();
    expect(screen.queryByText("基准")).toBeNull();
    expect(screen.getByText(/仍在/)).toBeTruthy();
    expect(screen.queryByText("已匹配")).toBeNull();
    fireEvent.click(screen.getByText("重新读取"));
    expect(await screen.findByText(/缺少/)).toBeTruthy();
    expect(screen.queryByText("已匹配")).toBeNull();
    fireEvent.click(screen.getByText("重新读取"));
    expect((await screen.findByText("已匹配")).closest("article")?.textContent).toContain("变体 A");
  });

  it("only uses an exact artist match when the group has no linked node", async () => {
    const fetchMock = vi.spyOn(globalThis, "fetch")
      .mockResolvedValueOnce(response({ nodes: [{ name: "画风 A2", ref: "other" }], has_more: true }))
      .mockResolvedValueOnce(response({ nodes: [{ name: artist.name, ref: "match" }] }))
      .mockResolvedValueOnce(tags("matched"));
    render(<ArtistTags artist={artist} />);
    open();
    expect(await screen.findByText("matched")).toBeTruthy();
    expect(fetchMock).toHaveBeenLastCalledWith(expect.stringContaining("/nodes/source-files?ref=match"));
  });

  it("does not guess between identically named nodes", async () => {
    const fetchMock = vi.spyOn(globalThis, "fetch").mockResolvedValueOnce(response({
      nodes: [{ name: artist.name, ref: "one" }, { name: artist.name, ref: "two" }],
    }));
    render(<ArtistTags artist={artist} />);
    open();
    expect((await screen.findByRole("alert")).textContent).toContain("多个");
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });

  it("explains when tags.txt is unavailable", async () => {
    vi.spyOn(globalThis, "fetch").mockResolvedValueOnce(response({ files: [{ name: "node.yaml" }] }));
    render(<ArtistTags artist={{ ...artist, nodeRef }} />);
    open();
    expect((await screen.findByRole("alert")).textContent).toContain("没有可读取的 tags.txt");
  });
});
