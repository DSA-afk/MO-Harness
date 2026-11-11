"""后台会话的配置身份采集；不启动模型、Hook 或 MCP。"""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict
from pathlib import Path

from mo_harness.config import (
    REPO_MODELS, ConfigError, config_dir, load_models,
    load_settings, workspace_root,
)
from mo_harness.extensions.mcp_client import default_mcp_files
from mo_harness.runtime.loop import default_hook_settings
from mo_harness.storage.transcript import project_slug, sessions_root
from mo_harness.tasks.models import JsonObject


def _json_hash(value: dict) -> str:
    # 配置正文只在内存计算摘要，不写入任务库。
    return JsonObject(json.dumps(value, ensure_ascii=False)).sha256

def _file_identity(path: Path) -> dict:
    candidate = path.expanduser().absolute()
    try:
        content_hash = hashlib.sha256(candidate.read_bytes()).hexdigest()
    except FileNotFoundError:
        # “不存在”也进入指纹，后来新增配置不能被静默采用。
        content_hash = None
    return {
        "path": str(candidate),
        "resolved": str(candidate.resolve()),
        "sha256": content_hash,
    }


def capture_runtime(cwd: Path, model_id: str | None = None) -> JsonObject:
    """读取实际配置并返回无凭证正文的不可变运行身份。"""
    requested = cwd.expanduser().absolute()
    resolved = requested.resolve(strict=True)
    if not resolved.is_dir():
        raise ConfigError("后台工作目录必须是现有目录")

    settings_home = config_dir().expanduser().absolute()
    settings = load_settings(settings_home / "settings.toml")
    models = load_models([REPO_MODELS, settings_home / "models.toml"])
    selected = settings.default_model if model_id is None else model_id
    if selected not in models:
        raise ConfigError("后台任务选择的模型不存在")

    # 沿用普通 CLI 的候选文件与顺序，不禁用现有权限、Hook 或 MCP。
    hook_files = [Path(p).expanduser() for p in settings.hook_settings]
    hook_files = hook_files or default_hook_settings(resolved)
    mcp_files = []
    if settings.mcp_enabled:
        mcp_files = [Path(p).expanduser() for p in settings.mcp_files]
        mcp_files = mcp_files or default_mcp_files(resolved)

    files = [
        REPO_MODELS,
        settings_home / "settings.toml",
        settings_home / "models.toml",
        settings_home / "deny.toml",
        *hook_files,
        *mcp_files,
    ]
    profile = {
        "schema_version": 1,
        "model_id": selected,
        "requested_cwd": str(requested),
        "cwd": str(resolved),
        # 相对配置路径依赖启动目录，Worker 需要复用这一环境。
        "process_cwd": str(Path.cwd().resolve()),
        "home": str(Path.home().resolve()),
        "config_dir": str(settings_home),
        "workspace_root": str(workspace_root().expanduser().absolute()),
        "sessions_root": str(sessions_root().expanduser().absolute()),
        "project_slug": project_slug(resolved),
        "settings_hash": _json_hash(asdict(settings)),
        "models_hash": _json_hash({
            name: asdict(spec) for name, spec in models.items()
        }),
        "files": [_file_identity(path) for path in files],
    }
    # secrets.env 和环境中的 API Key 不进入采集结果。
    return JsonObject(json.dumps(profile, ensure_ascii=False))