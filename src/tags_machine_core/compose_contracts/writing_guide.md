# Agent 拼接契约编写与复核规范

本规范已按角色拆分为四份单一职责文件，按需读取或由 `contract pack-review` 自动嵌入，以减少上下文占用与角色噪音：

- [authoring_guide.md](authoring_guide.md)：主 Agent 首次编写、头脑风暴与方案确认、计划区格式、外部提示词 Skill 覆盖边界、提示词编写原则。
- [review_guide.md](review_guide.md)：主 Agent 复核调度与验收手册（分级评审、3 轮出图熔断、报告落盘、一键打包派单与退回标准）。
- [prompt_reviewer_guide.md](prompt_reviewer_guide.md)：提示词复核子 Agent 专用规范（缺陷审计器、零评价原则、固定 4 节骨架、词块视角四项红线，由 `pack-review --kind prompt` 自动嵌入材料包）。
- [image_reviewer_guide.md](image_reviewer_guide.md)：图片复核子 Agent 专用规范（缺陷审计器、逐张候选独立挑刺、零评价原则、固定 4 节骨架、画面视角四项红线，由 `pack-review --kind image` 自动嵌入材料包）。
