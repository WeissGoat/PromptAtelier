import { describe, expect, it } from "vitest";

import {
  createParameterSweepVariants,
  formatActualDiffBadges,
  formatSimilarityPercent,
  groupExperimentCellsByDiff,
  pickPrimarySimilarity,
  resolveCellEffective,
} from "./diffEngine";
import type { CompareExperiment, SourceCase, VariantSpec } from "./types";
import { parsePastedPaths } from "./components/ImportCasesModal";
import { filterDuplicateSourceCases } from "./useCompareV2Workspace";

function makeCase(id: string, prompt: string, overrides: Partial<SourceCase["template"]> = {}): SourceCase {
  return {
    id,
    name: id,
    artist: "test_artist",
    template: {
      prompt,
      negative: "lowres",
      seed: 1001,
      width: 1024,
      height: 1024,
      steps: 28,
      scale: 6.0,
      cfg_rescale: 0.7,
      sampler: "k_euler_ancestral",
      model: "nai-diffusion-4-5-full",
      vibeSummary: {
        count: 2,
        hashes: ["aaaa1111", "bbbb2222"],
        strengths: [0.15, 0.15],
        infoExtracted: [1.0, 1.0],
      },
      ...overrides,
    },
  };
}

describe("Compare v2 diffEngine", () => {
  it("keeps CFG precision when resolving requests and distinguishing similar variants", () => {
    const sigma = 88.87784456804029;
    const source = makeCase("c", "sky", {
      scale: 5.000001, cfg_rescale: 0.1234567, raw_parameters: { skip_cfg_above_sigma: sigma },
    });
    const base: VariantSpec = { id: "b", name: "base", role: "baseline", order: 0, visible: true };
    const baseline = resolveCellEffective(source, base);
    expect(baseline.effectiveParams).toMatchObject({
      scale: 5.000001, cfg_rescale: 0.1234567, skip_cfg_above_sigma: sigma,
    });
    const tiny = resolveCellEffective(source, {
      ...base, role: "variant", paramOverrides: { skip_cfg_above_sigma: 88.877844 },
    });
    expect(tiny.isNoOp).toBe(false);
    expect(tiny.effectiveSignature).not.toBe(baseline.effectiveSignature);
    expect(formatActualDiffBadges(tiny.actualDiff)[0].text).toContain(`${sigma}→88.877844`);
    const adjusted = resolveCellEffective(source, {
      ...base, role: "variant", paramOverrides: {
        scale: { mode: "set", value: 5.000002 },
        cfg_rescale: { mode: "delta", value: 0.000001 },
        skip_cfg_above_sigma: null,
      },
    });
    expect(adjusted.effectiveParams.scale).toBe(5.000002);
    expect(adjusted.effectiveParams.cfg_rescale).toBe(0.1234567 + 0.000001);
    expect(adjusted.effectiveParams.skip_cfg_above_sigma).toBeUndefined();
    expect(formatActualDiffBadges(adjusted.actualDiff).map(b => b.text)).toContain("SkipCFG: 88.8778→-");
  });

  it("applies seed offsets without truncating large source seeds", () => {
    const res = resolveCellEffective(makeCase("c", "sky", { seed: 6193685524 }), {
      id: "v", name: "Seed +2", role: "variant", order: 1, visible: true,
      paramOverrides: { seedOffset: 2 },
    });
    expect(res.effectiveParams.seed).toBe(6193685526);
  });

  it("uses the saved Vibe precision for both the diff label and the group key", () => {
    const res = resolveCellEffective(makeCase("c", "sky"), {
      id: "v", name: "Vibe", role: "variant", order: 1, visible: true,
      vibeOverride: { mode: "image_vibe", paths: ["ref.bin"], strengths: [100 / 255] },
    });
    expect(res.actualDiff.vibeChange?.toSummary).toBe("ref.bin [0.3922]");
    expect(res.actualDiffKey).toBe("vibe=img:ref.bin@0.3922#1");
  });

  it("computes actual applied diff and marks absent-tag removal as no-op", () => {
    const caseA = makeCase("caseA", "1girl, solo, shiny skin");
    const caseB = makeCase("caseB", "1girl, solo");

    const variant: VariantSpec = {
      id: "var_remove",
      name: "去高光",
      role: "variant",
      order: 1,
      visible: true,
      promptDiff: { added: [], removed: ["shiny skin", "bokeh"] },
    };

    const resA = resolveCellEffective(caseA, variant);
    expect(resA.effectivePrompt).toBe("1girl, solo");
    expect(resA.actualDiff.promptRemoved).toEqual(["shiny skin"]);
    expect(resA.isNoOp).toBe(false);
    expect(resA.diffKinds).toContain("prompt");

    const resB = resolveCellEffective(caseB, variant);
    expect(resB.effectivePrompt).toBe("1girl, solo");
    expect(resB.actualDiff.promptRemoved).toEqual([]);
    expect(resB.isNoOp).toBe(true);
    expect(resB.actualDiffKey).toBe("baseline");
  });

  it("resolves CFG delta, Rescale, Vibe off and Vibe adjust_source overrides", () => {
    const sc = makeCase("c1", "1girl, solo");
    const variant: VariantSpec = {
      id: "var_combo",
      name: "CFG-1 + Vibe 0.3",
      role: "variant",
      order: 1,
      visible: true,
      paramOverrides: {
        scale: { mode: "delta", value: -1.0 },
        cfg_rescale: { mode: "set", value: 0.3 },
      },
      vibeOverride: {
        mode: "adjust_source",
        strengths: [0.3],
        infoExtracted: [0.8],
      },
    };

    const resolved = resolveCellEffective(sc, variant);
    expect(resolved.effectiveParams.scale).toBe(5.0);
    expect(resolved.effectiveParams.cfg_rescale).toBe(0.3);
    expect(resolved.effectiveVibe.strengths).toEqual([0.3, 0.3]);
    expect(resolved.effectiveVibe.infoExtracted).toEqual([0.8, 0.8]);
    expect(resolved.diffKinds).toEqual(["cfg", "vibe"]);
    expect(resolved.actualDiff.vibeChange?.label).toContain("0.3");

    const offVariant: VariantSpec = {
      id: "var_off",
      name: "Vibe Off",
      role: "variant",
      order: 2,
      visible: true,
      vibeOverride: { mode: "off" },
    };
    const offRes = resolveCellEffective(sc, offVariant);
    expect(offRes.effectiveVibe.mode).toBe("off");
    expect(offRes.effectiveVibe.count).toBe(0);
    expect(offRes.actualDiff.vibeChange?.label).toBe("Vibe: Off");
  });

  it("creates parameter sweep variants and groups by actual diff", () => {
    const sweep = createParameterSweepVariants("vibe_strength", "off, 0.1, 0.25", 1);
    expect(sweep).toHaveLength(3);
    expect(sweep[0].vibeOverride).toEqual({ mode: "off" });
    expect(sweep[1].vibeOverride).toEqual({ mode: "adjust_source", strengths: [0.1] });

    const exp: CompareExperiment = {
      schema: "promptatelier.compare-experiment/v2",
      id: "exp1",
      artistId: "a1",
      name: "测试",
      cases: [
        makeCase("c1", "1girl, shiny skin"),
        makeCase("c2", "1girl"),
      ],
      variants: [
        { id: "v0", name: "对照组", role: "baseline", order: 0, visible: true },
        {
          id: "v1",
          name: "去高光",
          role: "variant",
          order: 1,
          visible: true,
          promptDiff: { added: [], removed: ["shiny skin"] },
        },
      ],
      cells: {
        c1: {
          v0: { status: "succeeded", resultImage: { path: "p0.png" } },
          v1: { status: "succeeded", resultImage: { path: "p1.png" }, rating: "star" },
        },
        c2: {
          v0: { status: "succeeded", resultImage: { path: "p2.png" } },
          v1: { status: "idle" },
        },
      },
      createdAt: "",
      updatedAt: "",
    };

    const groups = groupExperimentCellsByDiff(exp, "actual_diff");
    // Baseline group contains c1/v0 and c2/v0; c2/v1 had no shiny skin -> grouped under __noop__
    const baseGroup = groups.find((g) => g.isBaseline);
    expect(baseGroup?.totalCount).toBe(2);
    const noopGroup = groups.find((g) => g.key === "__noop__");
    expect(noopGroup?.totalCount).toBe(1);
    const removeGroup = groups.find((g) => !g.isBaseline && g.key !== "__noop__");
    expect(removeGroup?.totalCount).toBe(1);
    expect(removeGroup?.ratings.star).toBe(1);
  });

  it("supports regexReplaces, seedOffset, smea/skipCfg, relative vibe scale/delta, artist_vibe and image_vibe", () => {
    const sc = makeCase("c1", "1.2::artist_a::, shiny skin");

    const vScale = resolveCellEffective(sc, {
      id: "v_rel",
      name: "Vibe x0.5",
      role: "variant",
      order: 1,
      visible: true,
      promptDiff: {
        added: [],
        removed: [],
        regexReplaces: [{ pattern: "1\\.2::(.*?)::", replacement: "0.85::$1::" }],
      },
      paramOverrides: {
        seedOffset: 3,
        smea: true,
        skip_cfg_above_sigma: 19.5,
      },
      vibeOverride: {
        mode: "adjust_source",
        strengthScale: 0.5,
        strengthDelta: 0.05,
      },
    });
    expect(vScale.effectivePrompt).toBe("0.85::artist_a::, shiny skin");
    expect(vScale.effectiveParams.seed).toBe(1004);
    expect(vScale.effectiveParams.smea).toBe(true);
    expect(vScale.effectiveParams.skip_cfg_above_sigma).toBe(19.5);
    // 0.15 * 0.5 + 0.05 = 0.125
    expect(vScale.effectiveVibe.strengths).toEqual([0.125, 0.125]);
    expect(vScale.diffKinds).toContain("vibe");
    expect(vScale.diffKinds).toContain("cfg");

    const vArtist = resolveCellEffective(sc, {
      id: "v_art",
      name: "Artist Vibe",
      role: "variant",
      order: 2,
      visible: true,
      vibeOverride: { mode: "artist_vibe", artistRef: "画风/other_artist", strengths: [0.3] },
    });
    expect(vArtist.effectiveVibe.mode).toBe("artist_vibe");
    expect(vArtist.actualDiff.vibeChange?.label).toContain("画风/other_artist");

    const vImg = resolveCellEffective(sc, {
      id: "v_img",
      name: "Image Vibe",
      role: "variant",
      order: 3,
      visible: true,
      vibeOverride: { mode: "image_vibe", paths: ["C:/tmp/mood_ref.png"], strengths: [0.4] },
    });
    expect(vImg.effectiveVibe.mode).toBe("image_vibe");
    expect(vImg.actualDiff.vibeChange?.label).toContain("mood_ref.png");
  });

  it("formats similarity and computes diff-group average similarities", () => {
    expect(formatSimilarityPercent({ similarity: 0.9425, dhashDistance: 3 })).toBe("94.3%");
    const picked = pickPrimarySimilarity(
      {
        vsSource: { similarity: 0.88, dhashDistance: 6 },
        vsBaseline: { similarity: 0.95, dhashDistance: 2 },
      },
      false,
    );
    expect(picked?.label).toBe("基准");
    expect(picked?.score.similarity).toBe(0.95);

    const exp: CompareExperiment = {
      schema: "promptatelier.compare-experiment/v2",
      id: "exp_sim",
      artistId: "a1",
      name: "相似度均值",
      cases: [makeCase("c1", "1girl, shiny skin")],
      variants: [
        { id: "v0", name: "对照组", role: "baseline", order: 0, visible: true },
        { id: "v1", name: "去高光", role: "variant", order: 1, visible: true, promptDiff: { added: [], removed: ["shiny skin"] } },
      ],
      cells: {
        c1: {
          v0: { status: "succeeded", resultImage: { path: "p0.png" }, similarity: { vsSource: { similarity: 0.99, dhashDistance: 0 } } },
          v1: {
            status: "succeeded",
            resultImage: { path: "p1.png" },
            similarity: { vsSource: { similarity: 0.9, dhashDistance: 4 }, vsBaseline: { similarity: 0.92, dhashDistance: 3 } },
          },
        },
      },
      createdAt: "",
      updatedAt: "",
    };
    const groups = groupExperimentCellsByDiff(exp, "actual_diff");
    const varGrp = groups.find((g) => !g.isBaseline);
    expect(varGrp?.avgSimVsBaseline).toBe(0.92);
    expect(varGrp?.avgSimVsSource).toBe(0.9);
  });

  it("deduplicates incoming cases within the same experiment by sourceHash and falls back to sourcePath", () => {
    const existing: SourceCase[] = [
      {
        ...makeCase("c1", "1girl", {
          sourceImage: { filename: "a.png", sourcePath: "D:/img/a.png", sourceHash: "aaa111" },
        }),
      },
      {
        ...makeCase("c2", "1boy", {
          sourceImage: { filename: "legacy.png", sourcePath: "D:/img/legacy.png" },
        }),
      },
    ];
    const incoming: SourceCase[] = [
      makeCase("n1", "1girl", {
        sourceImage: { filename: "renamed.png", sourcePath: "D:/other/renamed.png", sourceHash: "AAA111" },
      }),
      makeCase("n2", "1girl", {
        sourceImage: { filename: "fresh.png", sourcePath: "D:/img/fresh.png", sourceHash: "bbb222" },
      }),
      makeCase("n3", "1girl", {
        sourceImage: { filename: "fresh_dup.png", sourcePath: "D:/other/fresh_dup.png", sourceHash: "bbb222" },
      }),
      makeCase("n4", "1boy", {
        sourceImage: { filename: "legacy.png", sourcePath: "D:/img/legacy.png" },
      }),
    ];

    const res = filterDuplicateSourceCases(existing, incoming);
    expect(res.added).toHaveLength(1);
    expect(res.added[0].id).toBe("n2");
    expect(res.skippedCount).toBe(3);
  });

  it("splits space-separated, quoted, and multi-line Windows paths accurately", () => {
    const sixPaths =
      "d:\\AI\\design\\账号\\rp_one\\0317\\待投稿\\new\\blackboard_tags_machine_1788667236_31788667249_450375928_0.png " +
      "d:\\AI\\design\\账号\\rp_one\\0317\\待投稿\\new\\blackboard_tags_machine_1788667236_31788667516_979688135_0.png " +
      "d:\\AI\\design\\账号\\rp_one\\0317\\待投稿\\new\\blackboard_tags_machine_1788667236_31788667712_491464551_0.png " +
      "d:\\AI\\design\\账号\\rp_one\\0317\\待投稿\\new\\blackboard_tags_machine_1788667236_31788668692_3681107283_0.png " +
      "d:\\AI\\design\\账号\\rp_one\\0317\\待投稿\\new\\blackboard_tags_machine_1788673739_31788673848_3417671889_0.png " +
      "d:\\AI\\design\\账号\\rp_one\\0317\\待投稿\\new\\blackboard_tags_machine_1788673739_31788673995_1852094668_0.png";
    expect(parsePastedPaths(sixPaths)).toHaveLength(6);

    expect(parsePastedPaths("D:\\My Art\\a.png D:\\My Art\\b.png")).toEqual([
      "D:\\My Art\\a.png",
      "D:\\My Art\\b.png",
    ]);
    expect(parsePastedPaths('"D:\\My Art\\folder a" "D:\\My Art\\folder b"')).toEqual([
      "D:\\My Art\\folder a",
      "D:\\My Art\\folder b",
    ]);
  });
});
