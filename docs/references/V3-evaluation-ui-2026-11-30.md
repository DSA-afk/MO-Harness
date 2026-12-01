# V3 评测页面参考与取舍

2026-11-30，用户明确要求在工作台侧栏设置独立“评测”页面，通过前端进行测试，并参考 GitHub 成熟项目和前端规则。以下记录信息架构来源与本批取舍，不将参考项目能力写成 MO 已实现。

## 已阅读来源

| 来源 | 核对内容 | 采用方式 |
| --- | --- | --- |
| [Langfuse DatasetRunsTable](https://github.com/langfuse/langfuse/blob/main/web/src/features/datasets/components/DatasetRunsTable.tsx)、[UI experiments](https://github.com/langfuse/langfuse-docs/blob/main/content/docs/evaluation/experiments/experiments-via-ui.mdx) | 以运行记录表为中心，区分配置、运行与下钻详情；同条件比较后再查看具体输出与 trace | 运行记录表 → 选中记录详情；模型、时间和状态可扫描，不把长配置表单作为整个页面 |
| [promptfoo ResultsView](https://github.com/promptfoo/promptfoo/blob/main/src/app/src/pages/eval/components/ResultsView.tsx)、[Web viewer](https://www.promptfoo.dev/docs/usage/web-ui/) | 运行选择、结果筛选、输出详情以及推理指标；控制长输出和原始配置的展示密度 | 简单状态筛选，模型/工具事实使用表格，完整答卷与原始报告分层展示 |
| [Inspect AI viewer](https://github.com/UKGovernmentBEIS/inspect_ai/tree/main/src/inspect_ai/_view)、[Log Viewer](https://inspect.aisi.org.uk/log-viewer.html) | 运行历史、运行中观测、消息/评分/元数据下钻，查看记录不等于重跑 | 运行状态与消息/调用详情分开；正在执行和待评分不混为通过 |
| [Vercel Web Interface Guidelines](https://github.com/vercel-labs/web-interface-guidelines/blob/main/README.md)、[WAI table pattern](https://www.w3.org/WAI/ARIA/apg/patterns/table/) | 原生语义、键盘、可见焦点、字段标签和错误、异步状态、幂等提交、数值对齐 | 使用原生表单与 table，文字说明状态，保存请求身份，轮询保留焦点和展开状态 |

GitHub 阅读定位：promptfoo `ResultsView.tsx` blob `a6eca755d08d530c60ba5a45ac96c17551d4814d`，Langfuse `DatasetRunsTable.tsx` blob `c35e72ec3440e7186f2270abff6cd23185f6439c`，Vercel `README.md` blob `50a75237d11f9ea6d6ed576d4e494759e67b48f4`。这些是本次读取的文件对象，不作为项目版本或依赖。

## 本批页面范围

- 侧栏“评测”进入独立工作区，沿用 PRODUCT.md/DESIGN.md 的 Operate 视觉、字体、主题与间距。
- 默认查看运行记录；新建配置在同页按需展开，首次无记录可直接配置 DEV-001、模型和预算。
- 选中运行后查看概览、答卷、模型/工具执行轨迹及配置/原始报告。只展示已采集事实，缺失用量和费用保持未知，内容质量保持未评分。
- 刷新和查看历史通过只读接口读取记录。DEV-001 提交复用现有单题启动器，同一请求键返回同一运行。页面在启动器完成答卷与报告收尾后显示终态。
- 暂无正式版本比较、评分器或模型评委，因此不放置假比较、假评分、虚构成功率或演示费用。当前先交付单题链路，不扩展成熟项目的完整平台。

参考限于模式与规则；不引入其 React/Next.js、表格库或服务依赖，也不复制上游组件源码。

## Harness 观星台的展示口径

- 视觉按用户确认的《Harness 观星台 · 视觉稿》实施。星图、悬停螺线和底部山脊共用一个 Canvas。滑块回放两个已存运行的逐星状态。判词和运行摘要供读屏使用，数据源收在底部控件，夹具声明紧邻时间轴。
- 观星台和运行记录可读取已有产物。DEV-001 可从运行记录页启动，页面取消仍待接入。
- 当前 benchmark 两份历史产物针对同一源码版本，12 个共同用例从初始化异常变为通过。页面的耗时是受控用例耗时，夹具声明同时可见。
- DEV-001 的执行状态和评分分别展示。已有步骤保留可测耗时和异常。旧报告缺事件时间时标明「顺序为推断」。比较中未运行的任务显示「尚未测量」。
- 仍缺独立质量评分、可比的供应商价格版本与币种、实际费用、seed、统一失败枚举和独立诚实度核验。费用、稳定性与诚实度显示「尚未测量」。夹具 Token 只描述已观测用量和缓存数据。
