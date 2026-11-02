# V1 原版基线选择说明

- 选择日期：2026-10-18。
- 来源目录：`D:/My/AgentForge-Harness`。
- 观察到的 Git HEAD：`b0bdc57bf20303a7683f0e8defe71711436b946c`。
- 分支状态：`main...origin/main [behind 2]`。
- 工作区状态：存在已修改和未跟踪文件，因此不能仅用 Git HEAD 代表 V1 参考内容。
- 精确白名单：[source-files.txt](source-files.txt)，共 78 个文件。

## 纳入规则

1. 纳入当前 71 个 Git 跟踪文件，覆盖 Python 源码、内置 Agent 与 Skill 资源、Web 静态资源、测试、评测与 spike 资料、工程配置、许可证及说明文档。
2. 额外纳入 7 个会影响当前本地行为或其验证的未跟踪文件：
   - `LOCAL_START.md`
   - `agentforge_harness/ui_text.py`
   - `config/dashscope/models.toml`
   - `config/dashscope/settings.toml`
   - `start.cmd`
   - `start.ps1`
   - `tests/test_local_startup.py`
3. `agentforge_harness/repl/terminal.py` 已直接导入 `agentforge_harness.ui_text`；启动脚本、DashScope 配置和本地启动测试共同描述并检查当前本地启动链路，不能因其未提交而漏掉。
4. 对上述 7 个未跟踪文件进行了不输出配置值的敏感赋值形态检查，未发现硬编码的 API Key、secret、token 或 password 赋值。此检查不代替后续逐文件内容哈希。

## 排除规则

以下内容不进入 V1 源码基线快照：

| 路径或模式 | 排除原因 |
| --- | --- |
| `.git/**` | Git 内部元数据，不是待复现源码内容 |
| `.idea/**` | IDE 配置与个人工作区状态 |
| `.venv/**` | 可重建的本机虚拟环境 |
| `.local/**` | 本机会话、运行状态和可能的秘密配置；本轮未读取其内容 |
| `.pytest_cache/**`、`.ruff_cache/**`、`**/__pycache__/**`、`*.pyc` | 可重建缓存与字节码 |
| `*.egg-info/**` | 构建或可编辑安装生成物 |
| `secrets.env` | 明确的秘密配置文件 |
| `*.jsonl` | 会话或运行日志 |
| `spike/out/**`、`evals/out/**` | 运行生成结果 |

参考目录中的 `app/`、`alembic/`、`docs/` 在检查时均没有文件；空目录不进入逐文件白名单，也不把这些历史目录误认为当前核心包。

## 当前边界

本文件只记录 V1-00-A 的“选什么”决策。在该步骤完成时尚未创建内容快照，因此当时的 `baseline_status` 为 `not_frozen`。后续冻结结果、快照位置和逐文件哈希以 [manifest.json](manifest.json) 的当前事实为准。

升级基线时仍必须严格按 `source-files.txt` 逐项读取来源文件，保存到新的独立受控目录，记录字节数与 SHA-256，并在复制后再次核对。若来源文件在采集期间变化，应重新采集对应文件，不能把混合版本标记为已冻结。
