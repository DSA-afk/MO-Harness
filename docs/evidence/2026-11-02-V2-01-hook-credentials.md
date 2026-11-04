# V2-01：Hook 模型凭证过滤修复

- 日期：2026-11-02；目录：`D:/My/MO-Harness`；Windows、Python 3.12.14、pytest 9.1.1。
- 比较基准为本批前 MO 工作区；0064～0068 的未提交实现、测试、规则与文档保持。Git HEAD 为 `5e483b094119211c0c32549e0fe16893a8750785`；未执行 Git 写入。
- 范围：按原版既有缺陷持续修复授权，修改 Hook 环境构造、Session 名称注入及模型切换，新增必要定向测试并维护阶段验收说明；未创建共用进程模块、配置或依赖。

## 冻结来源、调用链与后果

只读核对 manifest 与冻结 owning source：

| 文件 | 字节 | SHA-256 |
| --- | --- | --- |
| agentforge_harness/hooks.py | 10108 | `7a52cb13b36f51c260f94932da428a6a0eb2e4c3862b6a4710eb36f593de31d0` |
| agentforge_harness/loop.py | 35369 | `cbe2278bae71f5fd26222bc5f064bc3fd3cd3bcc612ac88175f239695d624606` |

两份均与 `docs/baseline/manifest.json` 一致，快照根为 `D:/My/MO-Harness-baselines/agentforge-harness-b0bdc57-dirty-20261018/content`；未修改或运行参考项目／冻结快照。

原版 `Session.__init__` 已将注册表的 key_env 名称用于 Shell／MCP，但 HookEngine 无该参数；`HookEngine.run → _run_one` 使用完整 os.environ 再覆盖兼容字段，交给 create_subprocess_shell。修改前 MO 保留相同环境构造，0064 的前置顺序和 0065 的清理修复没有改变它。若父环境含模型密钥变量，脚本及继承环境的后代就能收到；无需触发错误或非零退出。

本次实测使用虚构 `MO_HOOK_ALPHA/BETA/GAMMA` 和虚构值，证明修改前 spawn 的 env 含这些变量；没有读取真实模型凭证、调用模型或证明真实外传。潜在后果是 Hook 可读取／误输出／外传模型凭证；后两者是风险推断，本次没有制造外传。

## 逐处变化与保持

| 位置 | 修改前 MO → 修复后 |
| --- | --- |
| hooks.py / HookEngine.__init__ | 无凭证名称参数 → 可选关键字 secret_env，默认空 frozenset，保存名称；不存凭证值 |
| hooks.py / _run_one | 全量环境展开 → 每次启动按名称构造过滤副本，Windows 大写比较、POSIX 精确比较；再覆盖原兼容字段 |
| loop.py / Session.__init__ | 不向 Hook 注入名称 → 传入当前模型与注册表模型的 key_env 并集，兼容当前模型未在注入注册表的情况 |
| loop.py / Session.set_model | 仅切换模型／预算／缓存 → 先累积新模型的凭证名，保留旧名称，再执行原切换逻辑 |
| tests/unit/test_hooks.py | 假 os 只有 environ → 补 name=os.name；原继承／stdin／解码断言保持 |
| tests/v2/test_hook_credentials.py | 新增 7 项：4 项 Session／前后台，2 项平台名称语义，1 项真实 Hook 与后代 |

这是行为修复，不是性能优化或跨主体统一重构。只过滤会话明确知道的模型凭证名；普通 PATH／自定义变量、Hook 业务服务 TOKEN／API_KEY 不因名称正则被删除；不使用 Shell 的 bash_env_keep。两个兼容字段继续由框架覆盖，父环境不变。独立 HookEngine 默认空集合保持旧调用兼容，但独立使用者需显式传入名称。

Shell／MCP 策略、模型注册表、Provider、默认配置、Hook 注册、权限、stdin JSON、默认 Shell、输出解码及正常退出码保持。启动 OSError 仍返回原失败元组，其他启动错误及非超时通信异常继续传播；超时／取消的 shield 清理、失败诊断与取消传播保持。源文件反向去除上述本批改动后，与会话内保存的本批前源码完全一致；未覆盖此前 Hook 输入链／清理或 Session 其他改动。

## 实际验证

所有命令目录均为 `D:/My/MO-Harness`，环境为 `PYTHONIOENCODING=utf-8`、`PYTEST_DISABLE_PLUGIN_AUTOLOAD=1`，使用 `python -B`、`-p no:cacheprovider`；每个 basetemp 事先确认不存在并创建其独立父目录。

修改前：

```powershell
./.venv/Scripts/python.exe -B -m pytest -q --tb=short -p no:cacheprovider --basetemp=D:/My/MO-Harness/.local/test-tmp/v201-hook-credentials-before-20261102-r3/tmp tests/v2/test_hook_credentials.py::test_session_filters_known_model_names_before_hook_spawn
```

实际 **4 failed in 0.36s**，退出 1；均在完整 spawn env 对比中发现虚构模型凭证仍在环境中。[日志](2026-11-02-V2-01-hook-credentials-before.txt)。原断言修复后原样保留。

前两次准备尝试未完成有效回归：r1 未创建 basetemp 父目录，4 项均在 pytest tmp_path 准备报错；r2 普通沙箱拒绝创建临时目录和日志，未执行 pytest。随后自动审批通过已授权的提升调用，r3 才得到上述实际产品失败；前两次不计入产品失败或通过结果。

修复后：

```powershell
./.venv/Scripts/python.exe -B -m pytest -q --tb=short -p no:cacheprovider --basetemp=D:/My/MO-Harness/.local/test-tmp/v201-hook-credentials-after-20261102-r1/tmp tests/v2/test_hook_credentials.py tests/unit/test_hooks.py tests/v2/test_hook_input_chain.py tests/v2/test_hook_process_cleanup.py tests/v2/test_final_tool_input.py -k 'not test_foreground_hooks_run_concurrently_but_merge_in_registration_order'
```

实际 **105 passed, 1 deselected in 5.59s**，退出 0。[日志](2026-11-02-V2-01-hook-credentials-after.txt)。未选中的是此前已知与 V2 顺序契约冲突的旧 PreToolUse 并行测试；其断言保留，历史失败不回写。本结果不代表全库全绿。

关键断言：

- Session 的当前／备用模型、注册表外当前模型、切换后新模型，以及前台／后台 Hook，均在真正 spawn 参数边界移除对应虚构凭证；旧模型名不因切换丢失。
- Windows 名称比较同时去掉大小写变体；POSIX 模拟分支保留大小写不同的独立名称。普通服务 API_KEY／TOKEN 保留，源环境完整不变。
- 默认 Windows Shell 真实启动带空格路径中的 Python Hook，再启动 Python 后代。两层读取自己的环境并报告凭证不存在，普通虚构服务变量、兼容字段存在；stdin JSON 原样到达。进程正常完成，不涉及网络、模型或用户脚本。
- 直接受影响的已有输入链、权限、超时／取消与真实进程清理定向回归通过。AST 解析与 git diff --check 通过。

## 证据标识与产物清理

| 文件 | SHA-256 |
| --- | --- |
| src/mo_harness/security/hooks.py | `3e9cb5263a10c09639647debddd368e49c427cae524ce9e0e9d337c02e5f99e3` |
| src/mo_harness/runtime/loop.py | `1f0ddddc75f8fe3ab2c280f40270fafaa742384e96a5c53070e99cc0512c65de` |
| tests/unit/test_hooks.py | `26bfd6acb9575c5b32fbcefe9a5d3e5f29f29ab3e987fef37c3a6567132ca9f2` |
| tests/v2/test_hook_credentials.py | `ea60a008e25f9e670797d90fd0f55ed06d8506f02462f4f159c5f75c9a8ebe68` |
| 修改前日志 | `271a20f312cb9ca61b46b93953634d6b94745293a630b90f2b18416e19e8f7b9` |
| 修改后日志 | `8600a42f7288273208c5ad62eb7a93788c5a07243d1a8cb077fbb37704480e24` |

完成后已核对本批 before-r3 与 after-r1 的绝对路径均在项目 `.local/test-tmp` 内，祖先与子项无链接，仅清理这两份本批测试目录，证据日志保留；准备失败的 before-r1／r2 均不存在，未清理其他历史产物。Windows 命令行长度限制曾阻止一次只读源码比较脚本启动；后续改在会话内比较源码并使用短命令校验 AST／哈希，没有写入额外比较脚本。

## 未验证与剩余边界

真实进程只在本机 Windows 验证；POSIX 名称匹配是模拟分支，不是实际 POSIX 子进程验收。未测试真实供应商、用户 Hook、真实模型／MCP、网络外传、UI／桌面或服务加载；未重启服务，既有进程不会自动加载修改。

这是按已知名称防止环境继承，不是全局未知秘密识别、文件系统／网络隔离或同用户进程隔离。未声明的模型凭证名、凭证文件、由脚本另行读取／重新注入的秘密不由该过滤保证。直接更改 models 字典或 ModelSpec.key_env 而不重新装配／调用 set_model 的热变更不在本批契约中；其他会话独有且本会话未知的名称也不宣称已过滤。

V2-01 仍需共用启动／环境／清理模块、基础输出上限、真实平台补验。此前符号链接能力、真实 UNC／跨盘 I/O、底层枚举／路径变化、主进程提前退出／后代脱离、启动中断、POSIX／WSL、Job Object 和完整隔离等边界不由本批通过替代。其他历史失败与跳过继续保留；未运行全量、Shell 或 MCP 的独立测试集。
