"""模型注册表、密钥和框架配置。

``models.toml`` 随仓库发布；配置目录下的同名文件会覆盖或追加条目，
因此无需修改代码即可将模型指向其他端点或密钥。
"""

from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


REPO_MODELS = Path(__file__).resolve().parents[2] / "models.toml"


class ConfigError(Exception):
    """运行框架的人需要修复的问题。``agentforge`` 以 ``code`` 退出。"""

    code = 3


class MissingKey(ConfigError):
    """无可用 API Key。退出码 2，以便脚本将其与模型或代理名拼写错误区分。"""

    code = 2


def config_dir() -> Path:
    return Path(
        os.environ.get(
            "AGENTFORGE_HARNESS_CONFIG", Path.home() / ".config" / "agentforge-harness"
        )
    )


def workspace_root() -> Path:
    """拥有规则、记忆索引和项目 Hook 的工作区。"""
    return Path(os.environ.get("AGENTFORGE_WORKSPACE", Path.home() / "AgentForge"))


@dataclass
class ModelSpec:
    id: str
    base_url: str
    key_env: str
    family: str = ""
    context_window: int = 128_000
    soft_budget: int = 100_000
    thinking_field: str = ""
    echo_reasoning: bool = False
    parallel_tool_calls: bool = True
    extra_body: dict[str, Any] = field(default_factory=dict)



def load_models(paths: list[Path] | None = None) -> dict[str, ModelSpec]:
    paths = paths or [REPO_MODELS, config_dir() / "models.toml"]
    defaults: dict[str, Any] = {}
    raw_models: dict[str, dict[str, Any]] = {}
    for path in paths:
        if not path.is_file():
            continue
        data = tomllib.loads(path.read_text(encoding="utf-8"))
        defaults.update(data.get("defaults") or {})
        for model_id, entry in (data.get("models") or {}).items():
            raw_models.setdefault(model_id, {}).update(entry)
    known = set(ModelSpec.__dataclass_fields__)
    models: dict[str, ModelSpec] = {}
    for model_id, entry in raw_models.items():
        merged = {**defaults, **entry}
        unknown = set(merged) - known
        if unknown:
            raise ConfigError(
                f"models.toml：模型 {model_id} 存在未知配置项：{sorted(unknown)}"
            )
        if not merged.get("base_url") or not merged.get("key_env"):
            raise ConfigError(f"models.toml：模型 {model_id} 需要 base_url 和 key_env")
        models[model_id] = ModelSpec(id=model_id, **merged)
    if not models:
        raise ConfigError("尚未配置模型")
    return models


def load_secrets(path: Path | None = None) -> dict[str, str]:
    """从 secrets.env 读取 KEY=VALUE 行。环境变量优先于文件。"""
    path = path or config_dir() / "secrets.env"
    secrets: dict[str, str] = {}
    if path.is_file():
        for line in path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, value = line.partition("=")
            secrets[key.strip()] = value.strip().strip("'\"")
    return secrets


def api_key_for(spec: ModelSpec, secrets: dict[str, str] | None = None) -> str:
    key = os.environ.get(spec.key_env) or (
        secrets if secrets is not None else load_secrets()
    ).get(spec.key_env, "")
    if not key:
        raise MissingKey(
            f"缺少 API Key：请在环境变量中设置 {spec.key_env}，或配置到 "
            f"{config_dir() / 'secrets.env'}（Linux 文件权限应设为 600）"
        )
    if key.endswith(".com") or "://" in key:
        raise MissingKey(f"{spec.key_env} 填写的是域名或 URL，请改为 API Key")
    return key




@dataclass
class Settings:
    """框架行为。从配置目录的 ``settings.toml`` 读取。"""

    default_model: str = "qwen3.8-max"
    permission_mode: str = "default"
    sandbox: str = "auto"  # auto | bwrap | off
    extra_writable: list[str] = field(default_factory=list)
    # 项目外允许读取工具直接打开的目录。工作区根目录、临时目录和 extra_writable 始终包含在内。
    extra_readable: list[str] = field(default_factory=list)
    # 名称看起来像密钥但 Bash 命令仍可见的环境变量。
    bash_env_keep: list[str] = field(default_factory=list)
    hook_settings: list[str] = field(default_factory=list)
    hook_timeout: float = 60.0
    max_stop_blocks: int = 3
    # 一轮中模型可发起的最大请求数，超过后框架终止本轮。弱模型可能无限重复同一工具调用；0 关闭此上限。
    max_requests_per_turn: int = 60
    # 同一工具调用（名称和输入）连续重复此次数后，轮次结束且不再运行该调用。
    # 实际遇到（09-20）：一个 4B 模型连续发送了 14 次相同的过期 Edit。0 关闭此刹车。
    max_identical_calls: int = 3
    # 连续"编辑-执行"循环中执行均失败且中间无 Read、Grep、Glob、Web 或 Task 调用时，
    # 超过此次数后拒绝 Edit 或 Write。此机制捕获交替不同编辑和失败运行的修复循环，
    # 这是 max_identical_calls 无法检测的。成功的 Bash 运行或任何查看操作会重置计数。0 = 关闭。
    max_blind_fix_cycles: int = 4
    hooks_may_approve: bool = False  # PreToolUse 的 "allow" 跳过确认提示
    tool_output_cap: int = 30_000
    mcp_enabled: bool = True
    mcp_files: list[str] = field(
        default_factory=list
    )  # 默认：当前目录和工作区的 .mcp.json
    mcp_allow: list[str] = field(
        default_factory=list
    )  # 无需确认即可运行的工具名称匹配规则
    # 上下文窗口小于此值的模型仅获取 MCP 工具名称，并通过 ToolSearch 按需加载定义。0 表示向每个模型发送所有定义。
    defer_mcp_tools_below: int = 65_536
    max_tabs: int = 6  # 浏览器面板同时打开的会话数
    web_allow_private: bool = False  # WebFetch 是否允许访问回环和私有地址
    skill_dirs: list[str] = field(default_factory=list)  # "文件夹" 或 "前缀=文件夹"
    # 不向模型提供的 Skill 名称，例如许可证禁止在所属产品外使用的 Skill。
    # 名称匹配时有无 "前缀:" 均可。
    skill_exclude: list[str] = field(default_factory=list)
    agent_models: dict[str, str] = field(
        default_factory=dict
    )  # 例如 opus = "qwen3.8-max"
    auto_compact: bool = True  # 达到软预算时自动压缩历史
    # 超过此字符数的工具结果在前两次请求中完整发送，之后仅发送摘要及保存完整文本的临时文件路径。0 关闭此功能。
    observation_pack_limit: int = 10 * 1024


def load_settings(path: Path | None = None) -> Settings:
    path = path or config_dir() / "settings.toml"
    settings = Settings()
    if path.is_file():
        data = tomllib.loads(path.read_text(encoding="utf-8"))
        for key, value in data.items():
            if key not in Settings.__dataclass_fields__:
                raise ConfigError(f"settings.toml：未知配置项 {key}")
            setattr(settings, key, value)
    return settings