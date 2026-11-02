# 0041：V1-09 DashScope 配置与 Windows 启动入口源码对照完成

- 日期：2026-10-30；上一条：[0040](0040-2026-10-30-V1-09-reason-eval-and-model-registry-complete.md)。V1-00～08 已完成；V1-09 的推理评测、52 条用例、根模型注册表已完成源码对照，本轮补齐 DashScope 配置核对与 Windows 启动入口，V2/V3 未启动。
- 两份 config/dashscope TOML 已由用户写入；本轮按 manifest 核对冻结哈希并逐字段比较，解析数据完全一致。AI 按用户“下一步，你直接做好”的授权创建 start.ps1、start.cmd 和 LOCAL_START.md；未改动已写入的配置。
- 启动脚本只调整三处 Python 模块路径并补充中文说明，保留参数、默认值、Git Bash 查找、AGENTFORGE_* 环境变量、DPAPI 保存/读取、密钥恢复、MCP/Hook 开关和退出处理。PowerShell 去除注释与换行后的词法单元及 521 个 AST 节点类型序列与映射后的冻结源码一致，内嵌 Python AST 一致；批处理执行行一致。保留 PowerShell 的 UTF-8 BOM/CRLF 和批处理的无 BOM/LF 格式。源码对照一致（未运行测试）。
- 工作目录为 D:/My/MO-Harness；仅解析与对照源码，未执行启动脚本或 -Check，未导入目标模块、运行测试、调用模型、安装或构建，未读取或写入真实密钥。环境、鉴权、Web 启动与平台行为未验证；未初始化 Git。原版限制继续保留，启动说明明确区分设计用法与实际验证。
- V1-09 尚待 pyproject.toml 的三个命令入口与资源打包映射、根 README.md，以及正式源码/资源覆盖复核。唯一下一步：从现有 pyproject.toml 开始，按冻结映射补齐工程配置并讲解，不执行安装或构建。
