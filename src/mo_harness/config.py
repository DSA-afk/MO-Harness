"""模型注册表、密钥和框架配置。

``models.toml`` 随仓库发布；配置目录下的同名文件会覆盖或追加条目，
因此无需修改代码即可将模型指向其他端点或密钥。
"""

from __future__ import annotations

import base64
import ctypes
import json
import os
import tempfile
import tomllib
import uuid
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit


REPO_MODELS = Path(__file__).resolve().parents[2] / "models.toml"

# V2 使用统一的本地上下文策略；用量展示、压缩及后台预留共用同一口径。
CONTEXT_WINDOW = 1_000_000
CONTEXT_SOFT_BUDGET = 800_000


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


def _model_preferences(home: Path) -> dict:
    # 页面设置独立保存，避免重写人工维护的 TOML 注释和其他模型条目。
    try:
        data = json.loads((home / "web-models.json").read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {"models": {}, "keys": {}}
    except (OSError, ValueError) as error:
        raise ConfigError("无法读取本机模型设置") from error
    if (not isinstance(data, dict) or not isinstance(data.get("models"), dict)
            or not isinstance(data.get("keys"), dict)
            or not all(isinstance(k, str) and isinstance(v, str) for k, v in data["keys"].items())
            or not isinstance(data.get("deleted_models", []), list)
            or not all(isinstance(name, str) for name in data.get("deleted_models", []))):
        raise ConfigError("本机模型设置格式无效")
    return data


def _write_model_preferences(home: Path, preferences: dict) -> None:
    # 新增、编辑和删除都先写完整临时文件，再一次替换本机配置。
    home.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=home,
                                         prefix=".web-models-", suffix=".tmp", delete=False) as stream:
            temporary = Path(stream.name)
            json.dump(preferences, stream, ensure_ascii=False, indent=2)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, home / "web-models.json")
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def _crypt_model_key(data: bytes, *, decrypt: bool = False) -> bytes:
    # 使用 Windows 当前用户的 DPAPI；不调用外部进程，不把明文放到命令行或磁盘。
    if os.name != "nt":
        raise ConfigError("页面密钥安全存储当前需要 Windows")

    class Blob(ctypes.Structure):
        _fields_ = [("size", ctypes.c_uint32), ("data", ctypes.POINTER(ctypes.c_ubyte))]

    buffer = ctypes.create_string_buffer(data)
    source = Blob(len(data), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_ubyte)))
    result = Blob()
    crypt = ctypes.WinDLL("crypt32", use_last_error=True)
    function = crypt.CryptUnprotectData if decrypt else crypt.CryptProtectData
    function.argtypes = [ctypes.POINTER(Blob), ctypes.c_void_p, ctypes.c_void_p,
                         ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint32, ctypes.POINTER(Blob)]
    function.restype = ctypes.c_int
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.LocalFree.argtypes = [ctypes.c_void_p]
    kernel.LocalFree.restype = ctypes.c_void_p
    if not function(ctypes.byref(source), None, None, None, None, 1, ctypes.byref(result)):
        raise ConfigError("无法访问当前 Windows 用户的模型密钥")
    try:
        return ctypes.string_at(result.data, result.size)
    finally:
        kernel.LocalFree(result.data)


@dataclass
class ModelSpec:
    id: str
    base_url: str
    key_env: str
    family: str = ""
    context_window: int = CONTEXT_WINDOW
    soft_budget: int = CONTEXT_SOFT_BUDGET
    thinking_field: str = ""
    echo_reasoning: bool = False
    parallel_tool_calls: bool = True
    extra_body: dict[str, Any] = field(default_factory=dict)
    supports_images: bool | None = None

    @property
    def accepts_images(self) -> bool:
        # 自定义兼容端点以模型设置为准；自动模式只识别已知百炼视觉模型。
        if self.supports_images is not None:
            return self.supports_images
        return self.base_url.rstrip("/") == "https://dashscope.aliyuncs.com/compatible-mode/v1" and (
            self.id in {"qwen4-max", "kimi-k3"} or self.id.startswith(
                ("qwen4-max-", "qwen3.8-", "qwen3.7-", "qwen3.6-", "qwen3.5-", "qwen3-vl-", "qwen2.5-vl-")
            )
        )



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
    # 页面设置覆盖同名连接，并保留未编辑模型和既有高级请求参数。
    preferences = _model_preferences(paths[-1].parent)
    for model_id, entry in preferences["models"].items():
        if not isinstance(entry, dict):
            raise ConfigError("本机模型条目格式无效")
        raw_models.setdefault(model_id, {}).update(entry)
    # 记录被删除的 ID，以免仓库或本机 TOML 中的同名条目重启后重新出现。
    for model_id in preferences.get("deleted_models", []):
        raw_models.pop(model_id, None)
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
        if merged.get("supports_images") is not None and not isinstance(merged["supports_images"], bool):
            raise ConfigError(f"models.toml：模型 {model_id} 的 supports_images 必须是布尔值")
        # 兼容读取旧配置中的两个键，但不再允许默认段或模型条目覆盖统一策略。
        merged["context_window"] = CONTEXT_WINDOW
        merged["soft_budget"] = CONTEXT_SOFT_BUDGET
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
    # 密文只在当前用户进程内解开；环境变量的既有优先级保持不变。
    for name, value in _model_preferences(path.parent)["keys"].items():
        try:
            secrets[name] = _crypt_model_key(base64.b64decode(value, validate=True), decrypt=True).decode("utf-8")
        except (ValueError, UnicodeError) as error:
            raise ConfigError("已保存的模型密钥格式无效") from error
    return secrets


def save_model_connection(
    model: ModelSpec | None, model_id: str, base_url: str, api_key: str = "", *,
    make_default: bool = True, image_input: str | None = None,
) -> ModelSpec:
    # 此函数仅由明确的页面保存操作调用；先验证和加密，再原子替换本机设置。
    if image_input not in (None, "auto", "enabled", "disabled"):
        raise ConfigError("图片输入设置无效")
    model_id, base_url, api_key = model_id.strip(), base_url.strip().rstrip("/"), api_key.strip()
    if (not model_id or len(model_id) > 200 or len(base_url) > 2048 or len(api_key) > 8192
            or any(ord(c) < 32 for c in model_id + base_url + api_key)):
        raise ConfigError("模型名、Base URL 或 API Key 格式无效")
    if api_key and (api_key.endswith(".com") or "://" in api_key):
        raise ConfigError("API Key 请填写密钥本身，不要填写服务地址")
    try:
        url = urlsplit(base_url)
        valid = url.scheme in {"http", "https"} and url.hostname and not url.username and not url.password
        if not valid or url.query or url.fragment or any(c.isspace() for c in base_url):
            raise ValueError
        url.port
    except ValueError:
        raise ConfigError("Base URL 必须是有效的 HTTP 或 HTTPS 接口根地址") from None
    home = config_dir()
    preferences = _model_preferences(home)
    if api_key:
        # 每次替换使用独立凭证名，其他会话不会把新密钥发送到其仍在使用的旧地址。
        key_env = "MO_WEB_MODEL_" + uuid.uuid4().hex.upper()
        preferences["keys"][key_env] = base64.b64encode(_crypt_model_key(api_key.encode("utf-8"))).decode("ascii")
    elif model is not None:
        api_key_for(model)  # 留空只允许保留已存在的有效凭证。
        key_env = model.key_env
    else:
        raise ConfigError("新增模型需要填写 API Key")
    # 新增使用 ModelSpec 默认参数，编辑则保留原模型的高级参数。
    updated = (ModelSpec(id=model_id, base_url=base_url, key_env=key_env) if model is None
               else replace(model, id=model_id, base_url=base_url, key_env=key_env))
    if image_input is not None:
        # 老客户端省略字段时保留原值；显式恢复自动识别会清除本机覆盖。
        updated.supports_images = {"auto": None, "enabled": True, "disabled": False}[image_input]
    preferences["models"][model_id] = {key: value for key, value in asdict(updated).items()
                                       if key not in {"id", "context_window", "soft_budget"}}
    if model_id in preferences.get("deleted_models", []):
        preferences["deleted_models"].remove(model_id)
    if make_default:
        preferences["default_model"] = model_id
    _write_model_preferences(home, preferences)
    return updated


def delete_model_connection(model_id: str) -> None:
    # 默认项必须先切换，避免 CLI 和桌面下次启动找不到模型。
    home = config_dir()
    if model_id == load_settings(home / "settings.toml").default_model:
        raise ConfigError("请先对另一个模型选择“保存并使用”，再删除默认模型")
    preferences = _model_preferences(home)
    deleted = preferences.setdefault("deleted_models", [])
    if model_id not in deleted:
        deleted.append(model_id)
    # 可能有其他模型共享加密凭证，此操作只删除模型条目。
    preferences["models"].pop(model_id, None)
    _write_model_preferences(home, preferences)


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
    sandbox: str = "auto"  # auto | bwrap | off | offline（Linux 离线工具进程）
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
    selected = _model_preferences(path.parent).get("default_model")
    if selected is not None:
        if not isinstance(selected, str) or not selected:
            raise ConfigError("本机默认模型设置无效")
        settings.default_model = selected
    return settings
