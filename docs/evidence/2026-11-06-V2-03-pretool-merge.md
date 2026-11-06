# V2-03：PreToolUse 判定合并定向验证

- 日期：2026-11-06，Asia/Shanghai；执行目录 `D:/My/MO-Harness`，Windows PowerShell，项目 `.venv`。
- 范围：用户已写入的 runtime/executor.py::merge_pretool_permission；比较基准为当前 MO Session 的既有合并规则。
- 结果：**6 passed in 0.24s**，退出 0；[原始输出](2026-11-06-V2-03-pretool-merge.txt)。
- 本轮 AI 未修改业务源码、SQL、配置、环境或 Git；只增加合并函数关键分支测试及维护文档。

## 必要验证与结果

该函数是短小纯计算，但直接影响拒绝优先和 Hook 能否放行，保留必要安全分支验证。只在 `tests/v2/test_execution_policy.py` 增加三个测试函数、参数化后六项，没有重跑此前八项策略接缝用例或其他模块。

- 原始策略 deny 加 Hook allow，仍拒绝。
- Hook 明确 deny 时拒绝，并采用 Hook 的权限原因。
- Hook blocked 时拒绝，阻断原因优先于其他权限原因。
- 原始 ask 加 Hook allow，现有开关关闭时仍 ask。
- 同样输入，开关开启时合并为 allow。
- 原始 allow 加 Hook ask，收紧为 ask，并保留 Hook 的审批原因。

每项都检查返回独立 Decision，原始 policy 的 verdict／reason 保持。这只证明纯合并规则和对象保留，不证明已完成权限授权、运行时接入或工具执行。原始策略事件本来已经冻结为 JSON，不把此次对象拆分说成已修复数据库审计被改写的问题。

## 实际命令与源码

使用项目 Python 的 `-B -m pytest -q --tb=short -p no:cacheprovider`，仅选择：

```text
tests/v2/test_execution_policy.py::test_merge_pretool_deny_precedence_preserves_original
tests/v2/test_execution_policy.py::test_merge_pretool_hook_allow_requires_existing_switch
tests/v2/test_execution_policy.py::test_merge_pretool_hook_ask_tightens_policy_allow
```

指定事先确认不存在的 `.local/test-tmp/v2-03-pretool-merge-20261106-r1` 为 basetemp。本次纯计算未使用临时目录；结束后确认该目录没有生成，没有执行删除。禁用字节码和 pytest cache，没有启动 Hook 进程、审批 UI、模型、MCP、工具或网络服务。

三份直接相关源码运行前后哈希一致：

| 文件 | SHA-256 |
| --- | --- |
| runtime/executor.py | 1dc9fd9e3968183aa9b94a5e429b60249b5b344ad67a3e06b1134adb27d4d93e |
| security/hooks.py | d623cd931f4f3ef0e22d05d0354e77ea726d454d86244bd7339aa7b5d22dab0b |
| security/permissions.py | 7518e19d7891115e918aa5d6cc73f00d107cf11622ce7dc513b9d1da20d40a50 |

## 下一步与边界

Session 仍使用原内联路径，本轮没有替换。下一步先交付审批请求登记、输入快照及回答保存，以支持随后真正的异步 PermissionRequest／人工审批接入。

现有 `_approve` 包含两处 await。仅有内存返回值无法在退出后区分未开始、已运行但回答未落盘或明确拒绝；这是源码推断的待处理恢复风险，本轮未执行真实 Hook 中断。新增请求记录必须先提交再开始外部调用，保存审批所见的输入版本和正文；回答只属于该请求的历史快照，不授予新输入执行权。

版本 4 SQL、迁移登记及审批存储方法仅在聊天交付，尚未落盘、升级或测试。审批调用、恢复核对、完整授权、结果／检查点、文件回退和实际 Session 接入均未完成。没有全量、构建、安装、跨进程、断电或真实模型／MCP 验收。

HEAD `e6d0089921ff76b2d494aaea71f0a47a936b4693`，相关改动未提交，既有差异保留，无 Git 写入。
