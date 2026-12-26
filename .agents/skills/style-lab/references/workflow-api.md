# 两阶段 API

路径相对于 `/api/style-lab/workspaces/{w}`。请求和响应使用 UTF-8 JSON；图片/组/配方 id 均从实际响应读取。

## 准备

- `GET /analysis-context?offset=0&limit=20`：按投稿分页；有 posts/images/probs、next_offset、custom_groups、已有 recipes。图片记录附 `problems`，原始完整参数仍通过 `/images/{i}` 读取。
- `GET /custom-groups`：revision、groups、membership（image_id → 叶子组 id）、locked_image_ids、ungrouped_image_ids。计数、日期、可用样本由后端计算。
- `PUT /custom-groups`：带当前 revision 的完整文档，以及 `actor:agent`。Web 手动编辑使用 actor:user；Agent 不可解除人工锁定。
- `POST /recipes`：`{image_id, draft:true, source_group:{kind:custom,id:cg_...}}` 取初始完整草稿。完成实际划分，不直接把初始 subject 当成配方提取结果。
- `POST /recipes/preview`：`{recipe:完整对象}`，不出图。
- `POST /preparations`：下面结构；稳定请求 id 用于续做，不覆盖已有配方。

```json
{
  "id": "prep_task_001",
  "rules_version": "style-lab-analysis/v1",
  "summary": "投稿级分析总结",
  "custom_groups": {
    "revision": 0,
    "groups": [
      {"id":"cg_family","name":"清晰漫画","reason":"稳定画师组合","evidence_strength":"strong","updated_by":"agent"},
      {"id":"cg_main","parent_id":"cg_family","name":"基础栈 · 无 vibe"}
    ],
    "membership": {"真实图片id":"cg_main"},
    "locked_image_ids": []
  },
  "recipes": []
}
```

recipes 填从 API 草稿实际改好的完整对象，各配方有固定 id、source_image_id、source_group、stage/edit、locked/true 和 preparation/status（ready 或 needs_review）。同时保留其他已有字段。上面空数组只演示结构，不代表完成建配方。组字段还有 notes、kind（style/review/archive）、evidence_image_ids、representative_image_id、order、locked。

再次分析时提交包含已有组/人工锁定项的完整组文档，不能只用新组数组替换整份。新图片原归属留空则未分组。group.id 以 `cg_` 开头，不能复用自动画风的 g1。叶子组才能直接放图片，父组成员自动汇总。

准备结果有 id、status（succeeded/partial）、results（每个 recipe_id 的 created/failed）、groups_applied。`GET /preparations/{id}` 可恢复；partial 重发**原请求**补未完成项，改变分析内容时使用新任务 id。revision 冲突重新读取合并，不覆盖人工修改。

配方列表的 `preparation.status` 表示当前能否测试。局部重绘和图生图仅缺底图或蒙版时可为 `ready`，`preparation.warnings` 和测试计划原参重生项的 `warnings` 会提示无法完全复现。

## 测试

NovelAI 的 `seed` 和 `extra_noise_seed` 使用 [uint64](https://image.novelai.net/docs#schema-image.RequestParameters)。原图种子按原值使用，多张逐张加一，超过 4294967295 仍继续递增。超过 18446744073709551615 会报错。为避免浏览器丢失精度，工作区图片、计划预览和出图记录中的种子超过 9007199254740991 时以十进制字符串返回。指定种子也可提交十进制字符串。

常规素材测试用 `client.py preview-plan w --recipe r1` 或 `client.py preview-plan w --group cg_main`。Web 和 skill 都向工作区的 `POST /test-plans/preview` 传 `recipe_ids/group_ids`、`variant_limit` 和 `selection`（可含 character_group、character_count、action_group、action_count）。各角色来源默认取素材架，组 ID 来自 `GET /library/groups?role=character|action`。组内按相对路径自然顺序取不同素材，选择超过可用成员数会报错。后台建立本次计划的素材快照。CLI 预览、启动和等待默认只打印摘要，显式 `--output` 才保存完整响应。`variant_limit: null` 让参数预览按较多的一侧覆盖一轮，`images_per_combination` 指每组 1–8 张（默认 1），同组 seed 从原图种子逐张加一。素材图、种子和路径均保存在该组的 run.items 和计划的 results 中。多个选项可组合，`--limit 0` 仅预览原参和基准。

两个创建入口都支持顶层字段 `include_regenerate`（原参重生）、`include_baseline`（配方原图测试），默认均为 true。两者设为 false 时必须有可执行的素材变体。只跑素材并逐张随机尺寸可用 `preview-plan w --recipe r1 --skip-regenerate --skip-baseline --material-size random`。

`material_size` 默认 `source`，另可选 `random`、`portrait`、`landscape`、`square`。每个素材项的 `sizes` 按出图顺序保存选定尺寸，空数组或旧计划缺字段时使用 `preview.size`。恢复计划沿用已保存的尺寸和测试项，改变选项需重新预览。

自定义内容使用 `POST /test-plans`，传入 `recipe_ids` 或 `group_ids`、`include_materials`、`variant_limit` 及 `variants`。每个变体含 `recipe_id`、`label`、完整的 `recipe` 快照。保留基准 id、source_image_id 及画风签名；主体和所有角色框清空后按本次选择填词，快照的 materials 只列该组合的卡片与 exclusions。传 `expected_materials`（刚读取的整个素材架卡片列表）来检测并发改动，`merge_duplicate_variants:true` 会将完全相同的生成请求合并到已有项。

group_ids 只接受自定义组 id，父组展开关联配方；和 recipe_ids 合并去重。仅测前两项时明确 `include_materials:false`，或 variant_limit:0。成功出图后的漂移或参数差异默认只作记录。需要严格匹配时可在 `POST /test-plans` 显式传 `continue_on_drift:false`。

创建返回 id、status、recipe_ids、shelf 快照、items（各项 preview/原种子/生成尺寸）、estimated_count/reuse_count，以及预览时的 `anlas_estimate`。其中 `tier/is_opus` 表示当前账号档位和有效 Opus 状态，`min_anlas/max_anlas` 为计划总计，`recipes` 含每个配方的名称、ID 与同口径小计。两值相同即为单一估值。已复用结果不计费，共用原参仅计入首次执行的配方；模型或线路的计价限制见 `notes`。不出图。素材架有选择但没提供变体时返回 awaiting_content，需要准备后新建计划；不要直接开始，也不要悄悄取消素材测试。

- `POST /test-plans/{id}/start`：明确执行；成功/运行中计划重复开始会返回同一计划，其他终态可继续未完成项。
- `GET /test-plans/{id}`、`GET /test-plans`：进度与历史。items 含 status、run_id、results、reused、error、blocks_following。
- plan 终态 succeeded/partial/failed/cancelled/interrupted。原参生成失败会跳过该来源后续项；单张配方图是 reference 对照。
- 源图/完整配方内容变化（即便版本没增加）在 start 返回 409，需重新建立计划。
- 等待超时继续查原 id，不重建/重提。返回路径用原有工作区 file 接口读取，或本地绝对路径打开。

helper 快捷命令：`prepare w --body-file ...`、`start-plan w id`、`wait-plan w id --timeout 45`。准备不生成，创建计划不生成，只有 start-plan 执行。
