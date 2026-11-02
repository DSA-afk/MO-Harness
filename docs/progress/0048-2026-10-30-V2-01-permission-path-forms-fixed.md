# 0048：Windows 凭证路径分隔符匹配修复完成

- 记录日期：2026-10-30。
- 当前版本：V2。
- 当前阶段：[V2-01：路径、最终输入与进程清理](../stages/V2-01.md)，阶段仍在进行中。
- 当前小功能：permissions 的 read 规则兼容原生/正斜杠路径表示。
- 里程碑状态：本批修复已完成。
- 上一条记录：[0047](0047-2026-10-30-V2-01-started.md)。

## 项目进度

- 用户明确要求“这个你直接修复”，授权 AI 写入上一轮给出的三处 Permissions.denied 修复。本次授权针对该修复，不解释为后续全部业务实现的持续授权。
- [permissions.py](../../src/mo_harness/security/permissions.py) 对已解析的读取和编辑路径同时匹配原生字符串及 as_posix() 表示；修复 Windows 分隔符导致凭证拒绝规则不命中的问题，保留原生自定义正则。同步一处路径说明注释；工具输入、原有正则、模式顺序和路径解析异常边界保持。
- V2-00 已按 ADR-0010 调整范围收尾，独立归档不再是前置；上游冻结快照、本地哈希清单和历史失败证据保留。V1-00～09 的历史源码对照结论不回写，ADR-0008 Web 浏览器效果仍未确认。V3/V4 均未启动实现。

## 关键验证

2026-10-30，在 `D:/My/MO-Harness`、Windows、项目 `.venv/Scripts/python.exe` 执行；沿用 Python 3.12.14 / pytest 9.1.1，测试进程设置 `PYTHONIOENCODING=utf-8`、`PYTEST_DISABLE_PLUGIN_AUTOLOAD=1`。

```powershell
./.venv/Scripts/python.exe -B -m pytest -q --tb=short -p no:cacheprovider --basetemp=D:/My/MO-Harness/.local/test-tmp/v201-path-forms-20261030-r2/tmp tests/v2/test_permission_path_forms.py tests/unit/test_permissions.py
```

- 预期：新增 23 个路径用例及既有权限模块回归全部通过，强制拒绝与自定义规则保持正确。
- 实际：**126 passed in 0.54s**，退出码 0；[修复后日志](../evidence/2026-10-30-V2-01-path-forms-after.txt)。上一轮新增用例的 21 失败、2 通过现全部通过；既有 Windows 敏感路径失败断言亦通过，未修改或放宽测试。
- 日志 SHA-256：adbce76e0d9a86971d25daa1d901a6590c36ebe03edb80dbf08b48204e3d0b02。业务文件 SHA-256：0477ed497f4ac65bef230962e5c0ce65aef96b1ebe71f6f7e470b4adedf293be。
- 对照编辑前内容，变化仅为约定三处逻辑、一处相关注释及文件尾换行；与原 83 份清单核对，仅 permissions.py 改变，旧测试/配置等均未变。日志保存后检查路径边界及祖先/子项链接，仅清理本次独立测试目录。
- 未初始化 Git，`git status --short` 返回 not a git repository，无提交或 Git 写操作。未安装依赖、运行全量、启动应用、调用真实模型或执行测试输入中的命令。

## 未完成范围

本批完成不等于整个 V2-01 完成。目录本身、默认搜索路径、链接/UNC/盘符等统一路径策略，Hook 最终输入校验与顺序，以及跨平台超时/取消和真实进程树清理仍待后续批次。真实平台隔离、真实服务和 Web 浏览器效果未验收；0046 中其他失败没有被本轮修复或重新运行。

## 下一步

按 V2-01 第二批推进统一路径处理与策略补齐，先核对权限检查和文件工具的解析调用点，再提供业务补丁及必要定向测试。
