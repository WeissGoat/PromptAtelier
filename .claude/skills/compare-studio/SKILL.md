---
name: compare-studio
description: Agent-first orchestration and image generation workflow for PromptAtelier Compare Studio v2. Use when the user asks an Agent to design, assemble, sweep, ablate, run, or iterate Prompt/Parameter/Vibe comparison experiments (e.g. from local images/folders, generation history, or previous ★ ratings) so the user can inspect and rate results in the Web UI.
---

# Compare Studio (Agent-First Workflow)

Drive PromptAtelier Compare Studio v2 programmatically so the Agent handles **sampling, planning, variant generation, dry-run validation, and batch execution**, while the human reviews, compares visually, and rates (`★ / ✓ / ✗` + notes) in the Web UI.

All calls go through [scripts/client.py](scripts/client.py), which automatically discovers the running backend and frontend ports from `runtime/dev_web.json` (fallback `53211` / `53173`). Never hardcode ports when `dev_web.json` is available.

---

## Standard Operating Protocol

### 0. Inspect Sample Images First (Avoid No-Op Variants)
Before writing tag removals, replacements, or Vibe overrides, inspect 1–2 source images so your plan matches the actual prompt, parameters, and Vibe setup:
```bash
.venv/Scripts/python.exe .agents/skills/compare-studio/scripts/client.py inspect-image "G:\path\to\sample.png"
# Or inspect existing cases in an experiment (compact & token-safe):
.venv/Scripts/python.exe .agents/skills/compare-studio/scripts/client.py cases <exp_id> --limit 10
```
- If you are removing tags (ablation), verify those tags actually exist in the inspected `promptTags`.
- Check `vibeSummary.count` and `vibeSummary.strengths` before deciding between `vibe_scale`, `vibe_strength`, `vibe_off`, or `artist_vibe`.

### 1. Prepare & Preview First (Zero Quota Spend)
Build or update experiments declaratively with `apply-plan` (or `import-cases` + `build-variants` + `set-brief`), which automatically runs `preview-run` and **never spends NovelAI quota**:
```bash
.venv/Scripts/python.exe .agents/skills/compare-studio/scripts/client.py apply-plan --file plan.json
```
Always check the returned `preview` breakdown:
- `runnableCount`: exact number of images that will be generated.
- `noopCount`: cells automatically skipped because the change has no effect on that case (e.g. removing an absent tag).
- `duplicateEffectiveCount`: cells automatically deduplicated because effective Prompt/Params/Vibe match an earlier variant.
- `alreadyDoneCount`: cells already generated and skipped when `skipCompleted=true`.

Always write a concise `brief` (`goal`, `hypothesis`, `planSummary`, `tags`) so the user sees the experiment intent directly in the Web UI banner.

### 2. Quota Guardrail Before Running
- **Always include Baseline (`对照组 (基准)`) by default**: Unless the user explicitly asks to skip the baseline, ALWAYS run ALL pending variants including `对照组 (基准)` (do **NOT** pass `--variant-ids` to omit baseline). In quota previews, clearly state both baseline and variant counts (e.g., `对照组 6 张 + 变体 6 张 = 共 12 张`).
- **Run immediately (`≤ 24` images)**: If the user explicitly asked you to generate/run images (e.g. “帮我跑一组对比”, “生图对比一下”) **and** `preview.runnableCount <= 24`, run it directly with `--wait`:
  ```bash
  .venv/Scripts/python.exe .agents/skills/compare-studio/scripts/client.py run <exp_id> --wait --timeout 180
  ```
- **Confirm above threshold (`> 24` images) or when planning only**: If `runnableCount > 24`, OR the user only asked to design/prepare the experiment, **do NOT call `run` yet**. Report the exact `runnableCount` (+ skipped/deduped counts), variant matrix, and Web deep-link, and ask the user whether to start all images or smoke-test 1–2 cases (`--case-ids`) first.

### 3. Long Jobs: Never Blind-Retry on Timeout
- If `run --wait` or `wait` returns `wait_timed_out: true`, **NEVER call `run` again** (that could duplicate pending requests or skip state awareness).
- Report the `job_id`, completed/total progress (`counts`), and Web deep-link so the user can watch live in the browser, or poll safely with `wait <job_id>` / `job-status <job_id>`.
- If a batch was paused or interrupted (`cancelled` / `interrupted` / `failed`), use `resume <job_id> --wait`.

### 4. Deliver Clickable Web Review Deep-Link
Every time you prepare or finish running an experiment, get its direct Web link and present it prominently to the user:
```bash
.venv/Scripts/python.exe .agents/skills/compare-studio/scripts/client.py web-url <exp_id> --view diff-group
```
Along with the link, give a short 2–3 bullet checklist of what changed across variants and what to pay attention to when reviewing.

### 5. Feedback Loop & Next-Round Iteration
When the user says they finished reviewing/rating (`★` / `✓` / `✗`) or left notes in the Web UI:
1. Call `summary <exp_id>` and `feedback <exp_id>` (keep context clean — never dump raw experiment JSON unless needed).
2. Summarize the winner/loser patterns by variant and actual diff.
3. Record your conclusion in the experiment banner:
   ```bash
   .venv/Scripts/python.exe .agents/skills/compare-studio/scripts/client.py set-brief <exp_id> --conclusion "..."
   ```
4. If continuing to a next refinement round:
   - Either re-use the best source cases (`source: "experiment"`, `ratings: ["star"]`) with finer parameter steps,
   - Or chain from winning **generated images** (`source: "experiment"`, `ratings: ["star"]`, `useResultImage: true`) to stack the next change on top of the winner.

---

## Command Quick Reference

| Task | Command |
|---|---|
| Inspect local PNG | `client.py inspect-image <path>` |
| List artists & experiments | `client.py index` |
| Apply declarative plan (no spend) | `client.py apply-plan --file plan.json` |
| Import external folder compare | `client.py import-folder <dir> [--scan-only] [--target-exp <exp>]` |
| Import cases from paths/history/★ | `client.py import-cases <exp_id> --source <...> ...` |
| Dry-run preview | `client.py preview-run <exp_id> [--case-ids ...] [--variant-ids ...]` |
| Start batch & wait | `client.py run <exp_id> [--interval 1.0] [--wait] [--timeout 180]` |
| Check/Wait/Cancel/Resume job | `client.py job-status|wait|cancel|resume <job_id>` |
| Get Web UI jump URL | `client.py web-url <exp_id> [--view diff-group|matrix|case-focus]` |
| Read compact summary / feedback | `client.py summary <exp_id>` / `client.py feedback <exp_id>` |
| Backfill image similarity metrics | `client.py compute-similarity <exp_id> [--force]` |
| Update experiment brief / conclusion | `client.py set-brief <exp_id> --goal ... --conclusion ...` |

See [references/recipes.md](references/recipes.md) for full declarative plan examples (`matrix`, `ablate`, `sweep`, `regexReplaces`, `artist_vibe`, `image_vibe`, `seed_fanout`, and `★` chained derivation).
