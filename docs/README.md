# MO-Harness 文档入口

本页提供稳定阅读入口，不保存当前开发状态。接续开发先阅读 [AGENTS](../AGENTS.md)、[进度规则](progress/README.md)及编号最大的进度记录，再核对对应阶段和实际文件。

## 版本设计

| 版本 | 目标 | 开发文档 |
| --- | --- | --- |
| V1 | 严格复现冻结原版与既定中文化 | [V1 严格复现](V1-严格复现开发文档.md) |
| V2 | 可恢复任务、调度、安全与交付验收 | [V2 能力完善](V2-能力完善开发文档.md) |
| V3 | Agent 评测、受控策略优化与递归改进实验 | [V3 Agent 评测与受控自我改进](V3-Agent评测与受控自我改进开发文档.md) |
| V4 | 上下文与记忆治理、日志、可观测性及运行稳定性 | [V4 治理与可观测性](V4-治理与可观测性开发文档.md) |

规划存在不代表实现或验收完成。版本切换依据前置验收与用户明确要求，不能从文档编号推断当前已经进入对应版本。

V4 的三方依据与方案取舍见 [2026-11-02 DeepSeek Harness / Codex / Claude Code 调研](references/V4-three-harness-research-2026-11-02.md)；详细策略与阶段验收统一维护在 V4 总设计。

## 实施与证据

- [分阶段计划索引](stages/README.md)：阶段范围、依赖与验收入口。
- [当前状态读取入口](STATUS.md)：通过追加式进度确定真实状态。
- [基线清单](baseline/manifest.json)与[选择规则](baseline/SELECTION.md)：冻结参考证据。
- [项目协作 Skill](../.agents/skills/mo-harness-development/SKILL.md)：代码交付、审查、验收和接续方法。

## 设计决定

- [ADR-0001：项目目录与协作边界](decisions/ADR-0001-project-boundaries.md)。
- [ADR-0002：追加式进度](decisions/ADR-0002-append-only-progress-records.md)。
- [ADR-0003：许可证文件暂缓](decisions/ADR-0003-license-files-deferred.md)。
- [ADR-0004：AI 编写测试的持续授权](decisions/ADR-0004-ai-authored-tests.md)。
- [ADR-0005：自然语言中文化](decisions/ADR-0005-chinese-natural-language.md)。
- [ADR-0006：V3 评测与受控自我改进](decisions/ADR-0006-v3-evaluation-and-self-improvement.md)。
- [ADR-0007：V1 仅做冻结源码对照，不编写或运行测试](decisions/ADR-0007-v1-source-comparison-only.md)。
- [ADR-0008：Web 视觉与内容展示改版](decisions/ADR-0008-web-visual-redesign.md)。
- [ADR-0009：V4 治理、可观测性与运行稳定性](decisions/ADR-0009-v4-governance-and-observability.md)。
- [ADR-0010：V2 取消本地 V1 独立归档前置](decisions/ADR-0010-v2-local-archive-waived.md)。
