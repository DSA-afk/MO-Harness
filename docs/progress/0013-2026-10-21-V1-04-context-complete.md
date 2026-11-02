# 0013：V1-04 上下文构建与计量模块已完成

- 记录日期：2026-10-21。
- 当前版本：V1。
- 当前阶段：V1-04：Session 与工具的基础依赖。
- 当前模块或小功能：规则加载、中文系统提示词、usage 计量和压缩阈值。
- 里程碑状态：进行中。
- 上一条记录：[0012：上下文模块行为已核对，中文输出待验收](0012-2026-10-21-V1-04-context-zh-pending.md)。

## 项目进度

- V1-00、V1-01、V1-02、V1-03 保持已完成。
- V1-04 的 ObservationPack 独立模块和 `context/context.py` 均已完成本阶段模块验收，V1-04 整体仍在进行中。
- 用户已将 `HARNESS_PROMPT` 和 `build_system_prompt` 的中文替换写入实际文件；此前两项中文输出测试已通过，没有删改、跳过或放宽断言。
- 规则加载、相对引用展开、深度与字符上限、读取失败、目录优先级、usage 累计、无 usage、数值异常、floor 状态、预算及压缩触发边界均已验证。
- 中文化属于 [ADR-0005](../decisions/ADR-0005-chinese-natural-language.md) 已接受差异：固定提示词人工核对含义；构建函数按明确字符串映射核对，除此及 `ModelSpec` import 映射外，整文件 AST 与冻结原版一致。没有全局忽略字符串差异。
- 测试继续由 AI 按 [ADR-0004](../decisions/ADR-0004-ai-authored-tests.md) 直接维护和执行；业务实现由用户写入。

## 关键验证

2026-10-21，在 `D:/My/MO-Harness`、Windows、项目 `.venv/Scripts/python.exe`（Python 3.12.14）、进程内 `PYTHONIOENCODING=utf-8` 环境下实际执行，以下命令均退出 0：

- `./.venv/Scripts/python.exe -B -m pytest -q -p no:cacheprovider --basetemp=D:/My/MO-Harness/.pytest-tmp-v104-context-final-20261021-r1 tests/unit/test_context.py`：`24 passed in 0.25s`。
- `./.venv/Scripts/python.exe -B -m pytest -q -p no:cacheprovider --basetemp=D:/My/MO-Harness/.pytest-tmp-v104-context-final-all-20261021-r1 tests/unit`：`82 passed in 0.53s`。
- `./.venv/Scripts/python.exe -B -m ruff check --no-cache --select E9,F src/mo_harness tests/unit`：`All checks passed!`。
- 测试使用运行前已确认不存在的两个专用临时目录；产物保留在对应目录。
- 当前 MO `context.py` SHA-256：`0812d724883faa5dbef5cd9e4d196cf0862dafe12afc196b16c12f121b1a303a`。AI 本次未改写业务源码。
- 下一模块的冻结 `transcript.py` 与 `tests/test_transcript_recovery.py` 字节数及 SHA-256 已与 manifest 核对一致；这属于源码预检，不是 MO 转录功能验收。

## 阻塞与未完成

- 当前无上下文模块阻塞；V1-04 整体尚未完成。
- `storage/__init__.py` 和 `storage/transcript.py` 当前尚不存在；转录、权限、沙箱和 Hook 均待迁移验收。
- ObservationPack 的真实 Session 集成、模型使用中文提示词的实际效果，以及默认运行资源、CLI、Web、MCP 和 Jev 均未验收。
- 其他已迁移模块中的英文归档/解释性错误文案仍需按 ADR-0005 分批核对，不代表全库中文化已完成。
- 项目仍未初始化 Git，没有提交号或标签。

## 下一步

由用户迁移冻结 `agentforge_harness/transcript.py` 到 `src/mo_harness/storage/transcript.py`，保留 JSONL 字段、消息链、usage 映射、恢复及未知工具结果修补行为，按 ADR-0005 中文化自然语言；写入后由 AI 直接迁移并补充测试、执行验收。
