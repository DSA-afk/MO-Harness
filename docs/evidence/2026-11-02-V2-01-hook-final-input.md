# V2-01：Hook 最终输入与顺序变换修复

- 日期：2026-11-02；执行目录：`D:/My/MO-Harness`；Windows 11 / 10.0.22621，Python 3.12.14，pytest 9.1.1。
- 比较基准：修改前 MO，Git HEAD `dda3313c3ec7d89ec12193f65865136ecc492e93`，开始时工作区干净；本轮未暂存、提交或推送。
- 依据：V2 总设计 8.1 和 V2-01 第三批；用户持续授权直接修复原版缺陷。顺序变换是 MO 已接受的设计选择，不宣称 Claude Code 内部也采用此实现。

## 三个问题的触发、后果和根因

### 最终输入未重新校验

模型提交 `{"command":"echo original"}`，第一次 `tool.check()` 通过；PreToolUse 返回 `updatedInput={}` 或 `{"command":42}`，并给出 allow。修改前 Session 直接替换输入，进入 Permissions 和工具执行；记录型假 Bash 实际收到非法参数。这证明参数到达执行边界，不代表已经执行了真实 Shell 命令。实际工具可能抛异常，或按自己的缺省／类型转换执行不符合 schema 的操作。

冻结 `agentforge_harness/loop.py:657` 只在 Hook 前检查参数，667～668 行替换 `pre.updated_input` 后没有复检。修改前 MO `runtime/loop.py` 保留同一顺序。0046 的缺字段／错误类型两项失败，本次使用原断言重新复现并转为通过。

### 多个前置 Hook 读取相同原始输入

Hook A 将 `original` 改为 `original/first`；Hook B 应在此基础上追加 `/second`。原版 `HookEngine.run()` 使用一个 payload 创建所有协程，再 `asyncio.gather()` 并行运行；B 收到的仍是 original。`_merge()` 虽按注册顺序合并，但只保留最后一个 updatedInput，因此最终为 `original/second`，A 的变换丢失。

配置顺序只决定最后采用谁的结果，没有形成输入变换链。这个缺口会使后续校验 Hook 检查旧参数，或使前一项重写被后一项基于旧输入的重写覆盖。是否构成具体业务绕过取决于已配置的 Hook；本次证实的是输入和输出传递错误，不泛化为所有 Hook 配置都存在漏洞。

### 旧 allow 被复用于新参数

在 default 模式且 `hooks_may_approve=True` 时，Hook A 对原始命令给出 allow；Hook B 修改命令但不提供新授权。原来的 `_merge()` 将 permission 和 updated_input 分别保存，旧 allow 没有失效。Session 对最终命令原本得到 ask，却因旧 allow 自动放行。

本次真实 Session 入口加记录型工具复现了“不请求用户审批而执行新参数”；修复后向审批器传入最终命令，审批器拒绝时工具调用次数为零。默认 `hooks_may_approve=False` 时不能按此路径跳过普通审批；强制拒绝原本就优先于 Hook allow，本次保持。

## 冻结原版核对

冻结路径：`D:/My/MO-Harness-baselines/agentforge-harness-b0bdc57-dirty-20261018/content`。以下两份文件大小及 SHA-256 与冻结清单一致，未运行或修改参考项目：

| 文件 | 字节数 | SHA-256 |
| --- | ---: | --- |
| agentforge_harness/hooks.py | 10108 | 7a52cb13b36f51c260f94932da428a6a0eb2e4c3862b6a4710eb36f593de31d0 |
| agentforge_harness/loop.py | 35369 | cbe2278bae71f5fd26222bc5f064bc3fd3cd3bcc612ac88175f239695d624606 |

原版与修改前 MO 的主链均为 `Session._run_one_tool -> tool.check -> HookEngine.run(PreToolUse) -> _run_one / _merge -> 替换输入 -> Permissions.decide -> _approve -> tool.run -> PostToolUse`。原版 hooks.py:127～148 为并发调度，238～246 为 permission 排序和最后输入覆盖。原有 deny > ask > allow 排序正确，无需重做。

## 逐函数修改与边界

| 位置 | 原来 | 改后 |
| --- | --- | --- |
| security/hooks.py / HookOutcome | 仅保存最终 updated_input | 增加 input_updates，保存各次前台重写的来源、命令和独立输入快照 |
| HookEngine.run | 所有前台 Hook 共用原始 payload 并行执行 | 仅 PreToolUse 前台按注册顺序 await；后项收到前项输出；其他事件保持并行 |
| HookEngine.run 后台分支 | 前置后台 Hook 使用共享原始 payload | 使用其注册位置输入的深拷贝；不合并后台结果，drain 语义保持 |
| _merge | 输入和权限互不关联 | 输入改变时清除旧 allow 及其原因；保留 deny/ask；随后合并同一 Hook 对自身输出给出的决定 |
| Session._run_one_tool | 替换参数后直接进行权限检查 | 用原有 Tool.check 复检最终参数；失败在路径、审批和执行之前返回 ToolResult 错误 |
| Session._run_one_tool 转录 | 无各次重写证据 | 链返回后写入 hook_input system 记录，关联 tool_use_id、tool_name、原输入和各次重写；load_messages 不将其注入模型历史 |

输入是否改变按排序键后的 JSON 值比较：true 与 1 视为不同，不因 Python 的 bool/int 相等复用旧授权；仅对象键顺序改变不撤销授权。updatedInput 仍是完整对象替换，空对象也保留。非对象 updatedInput 仍按原协议解析边界忽略，本次未扩张响应 schema。

保持原始参数初检、强制拒绝、权限模式、hooks_may_approve 默认值、PermissionRequest 协议、工具 schema、PostToolUse 顺序、Hook 非零退出通知与异常传播。既有 Tool.check 只覆盖必填项及支持的简单字段类型，不是完整 JSON Schema 校验器；本轮没有扩展其语义。重写后强制拒绝仍不可被 allow 覆盖。

顺序执行会使前置 Hook 耗时按链累积，不宣称性能提升。取消当前前置 Hook 后，不启动后续项；真实子进程树清理仍未修复。链正常返回后才写各版本，链中途取消／崩溃的逐项持久化、审批持久化与恢复绑定仍属后续任务契约。

## 定向验证与旧契约冲突

环境变量：`PYTHONIOENCODING=utf-8`、`PYTEST_DISABLE_PLUGIN_AUTOLOAD=1`；每次 basetemp 创建前确认不存在。

修改前：

```powershell
./.venv/Scripts/python.exe -B -m pytest -q --tb=short -p no:cacheprovider --basetemp=D:/My/MO-Harness/.local/test-tmp/v201-hooks-before-20261102-r1/tmp tests/v2/test_final_tool_input.py tests/v2/test_hook_input_chain.py
```

实际 **9 failed, 11 passed in 0.70s**，退出 1；[失败日志](2026-11-02-V2-01-hooks-before.txt)。原有缺字段／类型错误失败 2 项，加上最终参数检查顺序、旧授权、变换链、授权不复活、后台快照及取消顺序失败。随后新增 JSON 类型／键顺序两项和真实 Hook 进程链一项，以补充授权绑定与进程传输边界。

修复后：

```powershell
./.venv/Scripts/python.exe -B -m pytest -q --tb=short -p no:cacheprovider --basetemp=D:/My/MO-Harness/.local/test-tmp/v201-hooks-after-20261102-r1/tmp tests/v2/test_final_tool_input.py tests/v2/test_hook_input_chain.py tests/unit/test_hooks.py tests/unit/test_tools_base.py tests/unit/test_permissions.py tests/v2/test_search_candidate_policy.py tests/v2/test_windows_project_alias.py tests/v2/test_subagent_chat.py -k 'not test_foreground_hooks_run_concurrently_but_merge_in_registration_order and not test_native_windows_timeout_should_return_failure_instead_of_cleanup_attribute_error and not test_native_windows_cancel_should_propagate_cancelled_error_after_cleanup'
```

实际 **261 passed, 3 deselected in 2.65s**，退出 0；[通过日志](2026-11-02-V2-01-hooks-after.txt)。当前两个 V2 Hook 文件共 23 项全部通过；含真实 Session／Permissions／记录型工具、两个真实 Python Hook 子进程通过 Shell 接收逐次 JSON 输入、真实目录联接回归。原始模型输入和快照不被后台修改，审批收到最终输入，system 变换记录不进入恢复消息。

3 项未选中原因分别为：旧 PreToolUse 并行契约 1 项另跑；0046 已知 Windows 超时／取消清理缺陷 2 项留到下一批，本轮没有修复、重跑或删除。

旧契约单独执行：

```powershell
./.venv/Scripts/python.exe -B -m pytest -q --tb=short -p no:cacheprovider --basetemp=D:/My/MO-Harness/.local/test-tmp/v201-hooks-legacy-20261102-r1/tmp tests/unit/test_hooks.py::test_foreground_hooks_run_concurrently_but_merge_in_registration_order
```

实际 **1 failed in 1.26s**，退出 1；[旧契约日志](2026-11-02-V2-01-hooks-legacy.txt)。旧夹具要求两个前置 Hook 同时启动，第一个等待 both_started，顺序执行时超时。该测试及其断言完全未改，`git diff --exit-code -- tests/unit/test_hooks.py` 通过；没有 xfail 或隐藏失败。V2 新测试另验证 PostToolUse、SessionStart、PermissionRequest 仍并行，PreToolUse 顺序执行。这是已接受行为变更与旧契约冲突，不把当前整个测试库描述为全绿。

未运行全量、真实模型、MCP、用户业务命令、浏览器或桌面验收；真实子进程只执行本轮临时 Python 测试脚本及既有 Hook 单元测试脚本，未重启用户服务。`git diff --check` 与修改文件 AST／重复定义检查通过。三次日志复制前后哈希相同，绝对路径、祖先及子项无链接核对后，仅清理本轮三个测试目录。

| 证据 | SHA-256 |
| --- | --- |
| hooks-before.txt | 0704D81309585281A68E0B092AE2AEE44793CD78C01F01682C99654C18C175A5 |
| hooks-after.txt | E871CE73DFDCA5C2EBF1CB7A4D9713F50BB078CB8C8E083F1F4E3106156D0A94 |
| hooks-legacy.txt | ABB71DA608A00B78076E5FD80FC1205D88FA7BFA458C3D11AAD921D98D587138 |

## 最终源码标识

| 文件 | SHA-256 |
| --- | --- |
| src/mo_harness/security/hooks.py | 6628c89684cebe2d748df3ff485d315c0cc20d74a2c068eee06b8df6f15aacfc |
| src/mo_harness/runtime/loop.py | ed3914519f180d0da17b7e038ff277b0aff2a7f751afb3bc342702850ef9416a |
| tests/v2/test_hook_input_chain.py | e5971904ae519efce9d1b5f6531954d644418cb1f6fb5520a970c253b2837c8a |
| tests/v2/test_final_tool_input.py | 2f1df19e8648f0f6a2471a480353130a51d9902b937537d4a52e3f58baf28030 |
