"""通过百炼 CLI 读取中国站北京地域仍有免费额度的模型。"""

import asyncio
import contextlib
import json
import os
import re
import shutil
import subprocess
from collections.abc import Collection
from pathlib import Path

from mo_harness.config import REPO_MODELS, ConfigError, ModelSpec
from mo_harness.security import processes

BAILIAN_BASE_URL = "https://dashscope.aliyuncs.com/compatible-mode/v1"
BAILIAN_KEY_ENV = "DASHSCOPE_API_KEY"
_QUERY = ("usage", "free", "--all", "--output", "json",
          "--console-site", "domestic", "--console-region", "cn-beijing")
_LOGIN = ("auth", "login", "--console", "--console-site", "domestic", "--output", "text")
_MODEL_CODE = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9._-]{0,199}")
_MODEL_TYPE_PRIORITY = {"Text": 0, "Multimodal": 1, "Vision": 2}


def is_bailian_model(model: ModelSpec) -> bool:
    return model.base_url.rstrip("/") == BAILIAN_BASE_URL and model.key_env == BAILIAN_KEY_ENV


def _cli_command() -> tuple[str, ...]:
    # 优先使用项目本地的官方 npm 包，Windows 全局 npm 安装也直接调用 Node 入口。
    entry = Path("node_modules/bailian-cli/dist/bailian.mjs")
    local = REPO_MODELS.parent / ".local" / "bailian-cli" / entry
    node = shutil.which("node")
    if node and local.is_file():
        return node, str(local)
    cli = shutil.which("bl") or shutil.which("bailian")
    if cli:
        if os.name != "nt" or Path(cli).suffix.lower() == ".exe":
            return (cli,)
        installed = Path(cli).parent / entry
        if node and installed.is_file():
            return node, str(installed)
    raise ConfigError("未找到百炼 CLI，请先安装官方 bailian-cli，再刷新模型。")


async def _stop(process: asyncio.subprocess.Process) -> str:
    # 关闭工作台或等待超时时，结束 CLI 及其本地登录回调；浏览器由用户控制。
    if process.returncode is None:
        with contextlib.suppress(ProcessLookupError):
            process.kill()
        await process.communicate()
    return ""


async def _run(owner: object, command: tuple[str, ...], args: tuple[str, ...],
               env: dict[str, str], timeout: int) -> tuple[int, bytes]:
    options = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}
    startup = processes.ProcessStartup(owner, "百炼 CLI", _stop)
    process = await processes.start_exec(
        *command, *args, env=env, startup=startup, stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, **options,
    )
    async with processes.cleanup_on_exit(lambda: _stop(process)):
        output, _ = await asyncio.wait_for(processes.communicate_bounded(process, None, limit=2**20), timeout)
    assert process.returncode is not None
    return process.returncode, output


async def list_free_models(owner: object, model_key_envs: Collection[str]) -> list[str]:
    # 额度按 CLI 控制台会话查询，项目推理密钥只留给模型请求的 Provider。
    command = _cli_command()
    env = processes.build_env(os.environ, secret_env={BAILIAN_KEY_ENV, *model_key_envs},
                              case_sensitive=os.name != "nt")
    try:
        status, output = await _run(owner, command, _QUERY, env, 60)
        if status == 3:
            # 凭据无效时由官方 CLI 打开浏览器，用户授权后只重查一次。
            status, _ = await _run(owner, command, _LOGIN, env, 16 * 60)
            if status:
                raise ConfigError("百炼控制台授权失败或已取消，请重试刷新。")
            status, output = await _run(owner, command, _QUERY, env, 60)
    except TimeoutError as error:
        raise ConfigError("百炼登录或查询超时，请重试刷新。") from error
    except (OSError, processes.OutputLimitExceeded, processes.OutputDrainTimeout) as error:
        raise ConfigError("无法读取百炼 CLI 的查询结果，请检查 CLI 后重试。") from error
    if status:
        raise ConfigError(f"百炼免费额度查询失败（CLI 退出码 {status}），请重试刷新。")

    # CLI 已排除无效及过期额度。只取指定类型且有余量的模型，同类型再按 ID 排序。
    try:
        rows = json.loads(output)
        if not isinstance(rows, list):
            raise TypeError("expected a quota array")
        ordered = sorted(
            (_MODEL_TYPE_PRIORITY[row["type"]], row["model"])
            for row in rows
            if row["type"] in _MODEL_TYPE_PRIORITY
            and type(row["remaining"]) in (int, float) and row["remaining"] > 0
            and _MODEL_CODE.fullmatch(row["model"])
        )
        # 同一模型出现在多个类型时只保留位置最靠前的一项。
        return list(dict.fromkeys(model for _, model in ordered))
    except (KeyError, TypeError, ValueError) as error:
        raise ConfigError("百炼 CLI 返回的免费额度数据格式有误，原列表仍可使用。") from error
