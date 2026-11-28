# Compare Studio Plan & Builder Recipes

All plans are submitted to `POST /api/compare/v2/plan/apply` via `client.py apply-plan --file <plan.json>`.

---

## 1. 2D Matrix: `CFG × Relative Vibe Scale` (From External Folder)

```json
{
  "artist": "动画_电影感_nai4_改3",
  "experiment": {
    "name": "CFG × Vibe 相对强度矩阵",
    "upsertByName": true
  },
  "brief": {
    "goal": "找出不削弱线稿表现力的最佳 CFG 与 Vibe 强度组合",
    "hypothesis": "CFG 5.5 搭配 Vibe ×0.7 可减少过曝高光",
    "tags": ["CFG", "Vibe", "矩阵"]
  },
  "caseSources": [
    {
      "source": "folder",
      "path": "G:/ai_auto/20251021",
      "limit": 6,
      "sample": "evenly",
      "artistFilter": "动画_电影感_nai4_改3"
    }
  ],
  "variants": [
    {
      "type": "matrix",
      "axes": [
        { "axis": "scale", "values": [4.5, 5.5, 6.5] },
        { "axis": "vibe_scale", "values": ["off", 0.7, 1.0], "labels": ["Vibe Off", "Vibe ×0.7", "Vibe 原强度"] }
      ]
    }
  ]
}
```

---

## 2. Tag Ablation (`leave_one_out` & `cumulative`)

```json
{
  "artist": "动画_电影感_nai4_改3",
  "experiment": { "name": "高光与虚化词消融" },
  "brief": {
    "goal": "定位导致画面油腻和背景过虚的画风词",
    "tags": ["消融"]
  },
  "caseSources": [
    { "source": "paths", "paths": ["output/sample_01.png", "output/sample_02.png"] }
  ],
  "variants": [
    {
      "type": "ablate",
      "mode": "leave_one_out",
      "tags": ["shiny skin", "bokeh", "blurry background"]
    },
    {
      "type": "ablate",
      "mode": "cumulative",
      "tags": ["shiny skin", "bokeh", "blurry background"]
    }
  ]
}
```

---

## 3. Regex Weight Tuning + Negative Prompt Diff

```json
{
  "artist": "test_artist",
  "experiment": { "name": "画师权重与负面词对比" },
  "variants": [
    {
      "type": "single",
      "name": "降画师权重 1.2→0.85",
      "promptDiff": {
        "regexReplaces": [
          { "pattern": "1\\.2::(.*?)::", "replacement": "0.85::$1::" }
        ]
      }
    },
    {
      "type": "single",
      "name": "负面加 glossy skin + oil",
      "negativeDiff": {
        "added": ["glossy skin", "oil", "plastic"]
      }
    }
  ]
}
```

---

## 4. Cross-Artist Vibe Swap (`artist_vibe`) & Local Image Vibe (`image_vibe`)

```json
{
  "builders": [
    {
      "type": "single",
      "name": "借用 画师B Vibe [0.25]",
      "vibeOverride": {
        "mode": "artist_vibe",
        "artistRef": "画风/artist_b",
        "strengths": [0.25],
        "infoExtracted": [0.85]
      }
    },
    {
      "type": "single",
      "name": "本地参考图 Vibe [0.35]",
      "vibeOverride": {
        "mode": "image_vibe",
        "paths": ["output/ref_mood.png"],
        "strengths": [0.35],
        "infoExtracted": [0.9]
      }
    }
  ]
}
```

---

## 5. Multi-Seed Stability Check (`seed_fanout`)

```json
{
  "builders": [
    {
      "type": "seed_fanout",
      "offsets": [1, 2, 3],
      "base": {
        "promptDiff": { "removed": ["shiny skin"] },
        "paramOverrides": { "scale": { "mode": "set", "value": 5.5 } }
      }
    }
  ]
}
```

---

## 6. Chained Refinement From User `★` Selections

Pull the user's `★` (`star`) generated images from an earlier experiment as the **new baseline cases** for the next fine-tuning pass:

```json
{
  "artistId": "<artist_id>",
  "experiment": { "name": "第二轮精调 (基于 ★ 胜出图)" },
  "brief": {
    "goal": "在第一轮 ★ 胜出配方的基础上微调 Rescale 与 SMEA",
    "tags": ["链式迭代"]
  },
  "caseSources": [
    {
      "source": "experiment",
      "sourceExperimentId": "<prev_exp_id>",
      "ratings": ["star"],
      "useResultImage": true
    }
  ],
  "variants": [
    {
      "type": "matrix",
      "axes": [
        { "axis": "cfg_rescale", "values": [0.2, 0.4, 0.6] },
        { "axis": "smea_dyn", "values": [false, true] }
      ]
    }
  ]
}
```
