# 上游来源与许可声明

MO-Harness 的 V1 基于本机 AgentForge Harness 的冻结源码，后续修改包括目录分层、自然语言中文化、Web/桌面展示及 V2 缺陷修复。精确来源、参考仓库当时的本地修改及文件哈希见[基线清单](baseline/manifest.json)和[基线选择说明](baseline/SELECTION.md)。

本文件随源码保留冻结快照中的上游版权、许可与第三方声明，不修改冻结快照，也不将上游许可声明解释为整个 MO-Harness 新增内容的许可证选择。根目录暂不创建 `LICENSE`、`NOTICE` 的约定继续见 [ADR-0003](decisions/ADR-0003-license-files-deferred.md)。

## 冻结快照的 LICENSE 原文

```text
MIT License

Copyright (c) 2026 MWM AI

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```

## 冻结快照的 NOTICE 原文

```text
Third-party software notice

AgentForge Harness includes code from MWM Harness:
https://github.com/Matswm86/mwm-harness
Imported revision: 6f70724e6b84ade0f13600d5ab058153a7e34418

Copyright (c) 2026 MWM AI
Licensed under the MIT License. The original copyright and permission notice
are retained in LICENSE and apply to the included upstream software.

Local modifications include project branding, transcript recovery validation,
unknown-outcome reporting for interrupted tools, incremental transcript reads,
and documentation changes.
```

以上为上游历史原文；其中 `LICENSE` 的引用对应冻结快照的文件。本仓库在本文件上一节完整保留了该许可文本。
