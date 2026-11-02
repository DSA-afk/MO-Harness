"""会话转录：每行一个 JSON 对象，采用原版的兼容格式。

工作区的 Stop 读拦截门取 ``transcript_path`` 并查找 ``type`` 为
"user"/"assistant" 且含 ``message.content`` 块的条目。当行无法解析时
它们以 0 退出，因此错误格式会静默关闭所有拦截门。本模块是该文件的唯一
写入者，也是 ``/resume`` 使用的读取者。
"""

from __future__ import annotations

import json
import os
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from mo_harness import __version__
from mo_harness.core.messages import Message


# 写入方向：Session 的 Message -> Transcript.append() -> JSONL 文件。
# 恢复方向：JSONL 文件 -> load_messages() -> repair_history() -> Message 历史。
# 本模块只记录和恢复消息，不负责重新执行工具。
def sessions_root() -> Path:
    # 显式环境变量优先；名称和默认目录沿用原版，保持已有调用与配置兼容。
    configured = os.environ.get("AGENTFORGE_SESSIONS_DIR")
    if configured:
        return Path(configured)
    return Path.home() / ".local" / "share" / "agentforge-harness" / "sessions"


def project_slug(cwd: Path) -> str:
    # 绝对项目路径转换为目录名，使不同项目的会话记录分开保存。
    # as_posix() 统一使用正斜杠，再移除 Windows 盘符冒号并替换目录分隔符。
    return cwd.resolve().as_posix().replace(":", "").replace("/", "-")


class Transcript:
    def __init__(self, path: Path, session_id: str, cwd: Path) -> None:
        # path 决定文件位置，session_id 标识会话，cwd 写入每条消息的元数据。
        self.path = path
        self.session_id = session_id
        self.cwd = cwd
        # 记录上一条消息的 UUID，供下一条消息的 parentUuid 建立关联。
        self._last_uuid: str | None = None
        # 此时只创建父目录；首次 append()/note() 才会创建 JSONL 文件。
        path.parent.mkdir(parents=True, exist_ok=True)

    @classmethod
    def create(cls, cwd: Path, root: Path | None = None) -> Transcript:
        # 日志按“根目录 / 项目标识 / 会话 UUID.jsonl”组织。
        # 调用方传入 root 时使用该目录，否则读取原版配置位置。
        session_id = str(uuid.uuid4())
        folder = (root or sessions_root()) / project_slug(cwd)
        return cls(folder / f"{session_id}.jsonl", session_id, cwd)

    def append(self, message: Message, **fields: Any) -> str:
        """写入一条用户或助手消息，返回记录的 UUID。"""
        entry_uuid = str(uuid.uuid4())
        # 第一步：保留内部消息正文，再合并 model、usage 等额外消息字段。
        # update 的覆盖顺序属于原版契约：extra 可以覆盖已有同名正文键。
        body: dict[str, Any] = {
            "role": message.role,
            "content": message.content,
        }
        body.update(message.extra)
        # 第二步：包裹日志元数据。字段名由恢复逻辑及 Hook 消费，保持原值。
        entry: dict[str, Any] = {
            "parentUuid": self._last_uuid,
            "isSidechain": False,
            "type": message.role,
            "message": body,
            "uuid": entry_uuid,
            "timestamp": _now(),
            "cwd": str(self.cwd),
            "sessionId": self.session_id,
            "version": f"agentforge-harness/{__version__}",
        }
        if message.is_meta:
            entry["isMeta"] = True
        # 调用方字段最后合并，例如压缩摘要标志 isCompactSummary。
        entry.update(fields)
        self._write(entry)
        # 只有写入成功后才推进消息链；写入异常继续向上传播。
        self._last_uuid = entry_uuid
        return entry_uuid

    def note(self, subtype: str, content: str, **fields: Any) -> None:
        """写入 system 记录，供人工查看，拦截门忽略该记录。"""
        # 系统说明同样落盘，但不会更新 _last_uuid，也不会被恢复为对话消息。
        entry = {
            "type": "system",
            "subtype": subtype,
            "content": content,
            "timestamp": _now(),
            "sessionId": self.session_id,
        }
        entry.update(fields)
        self._write(entry)

    def _write(self, entry: dict[str, Any]) -> None:
        # 追加模式保留已有记录；每条 JSON 后补换行，构成 JSONL。
        # ensure_ascii=False 让中文直接以 UTF-8 保存；I/O 错误不在这里吞掉。
        with self.path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(entry, ensure_ascii=False) + "\n")



def usage_to_anthropic(usage: dict[str, Any] | None) -> dict[str, int]:
    """将 OpenAI usage 数值映射为转录使用的字段名。"""
    # 无用量时使用零值；这里只沿用原版数值映射，不额外执行 int() 转换。
    usage = usage or {}
    cached = (usage.get("prompt_tokens_details") or {}).get("cached_tokens") or 0
    prompt = usage.get("prompt_tokens") or 0
    return {
        # 日志将非缓存输入与缓存命中输入分别记录；非缓存输入最低为 0。
        "input_tokens": max(prompt - cached, 0),
        "cache_read_input_tokens": cached,
        "cache_creation_input_tokens": 0,
        "output_tokens": usage.get("completion_tokens") or 0,
    }


def load_messages(path: Path) -> list[Message]:
    """从转录文件重建模型可见的消息历史。

    跳过无效记录：会话在写入过程中被终止，可能留下不完整的最后一行。
    逐行读取，避免为长日志再创建一份完整文本副本。
    """
    messages: list[Message] = []
    # UTF-8 解码错误用替代字符表示；文件打不开等 I/O 异常仍向外抛出。
    with path.open(encoding="utf-8", errors="replace") as handle:
        for raw in handle:
            if not raw.strip():
                continue
            try:
                entry = json.loads(raw)
            except json.JSONDecodeError:
                # 崩溃可能留下写到一半的行，跳过它并继续读取后续记录。
                continue
            # 只恢复用户和助手消息，system 说明及不符合顶层结构的记录被跳过。
            if not isinstance(entry, dict) or entry.get("type") not in (
                "user",
                "assistant",
            ):
                continue
            body = entry.get("message")
            if not isinstance(body, dict):
                continue
            content = body.get("content")
            if not isinstance(content, (str, list)):
                continue
            if entry.get("isCompactSummary"):
                # 摘要成为新的历史起点；检查结构有效之后才清空旧历史。
                messages = []  # 压缩前的所有内容已被其摘要替换
            # model、usage 等正文扩展字段保留，外层时间戳和 UUID 不放进 Message。
            extra = {
                key: value
                for key, value in body.items()
                if key not in ("role", "content")
            }
            messages.append(
                Message(
                    # 原版以外层 type 确定角色，而不是采用正文中可能冲突的 role。
                    entry["type"],
                    content,
                    bool(entry.get("isMeta")),
                    extra,
                )
            )
    # 恢复出的调用可能尚无结果，补齐错误结果后再交给模型使用。
    return repair_history(messages)


def repair_history(messages: list[Message]) -> list[Message]:
    """为缺少结果的工具调用补充错误结果。

    取消或崩溃可能留下已经记录工具调用、却没有对应结果的助手消息；
    模型端点会拒绝这样的消息历史。
    """
    # 新建的是返回列表；其中仍复用原 Message 对象，并非对输入做深复制。
    repaired: list[Message] = []
    for position, message in enumerate(messages):
        repaired.append(message)
        if message.role != "assistant" or not message.tool_uses():
            continue
        # 保留原版边界：只检查紧随其后的 user 消息，不向更后面搜索结果。
        following = messages[position + 1] if position + 1 < len(messages) else None
        # 根据 tool_use_id 建立已回答集合，保留调用与结果的 ID 关联。
        answered = {
            block.get("tool_use_id")
            for block in (
                following.blocks()
                if following and following.role == "user"
                else []
            )
            if block.get("type") == "tool_result"
        }
        missing = [
            block
            for block in message.tool_uses()
            if block["id"] not in answered
        ]
        if not missing:
            continue
        # 只能确认日志缺少结果，无法判断工具是否已产生副作用，所以报告结果未知。
        blocks = [
            {
                "type": "tool_result",
                "tool_use_id": block["id"],
                "content": (
                    "在记录工具结果之前发生了中断；执行结果未知。"
                    "重试此操作前，请先核实现有状态和副作用。"
                ),
                "is_error": True,
            }
            for block in missing
        ]
        if following and following.role == "user" and answered:
            # 已有部分结果：将缺失结果补在前面，再保留原有结果及文本。
            # 此分支会直接修改输入列表中的下一条 Message，属于原版行为。
            following.content = blocks + following.blocks()
        else:
            # 完全没有结果消息：在调用之后插入一条框架生成的 user 元消息。
            repaired.append(Message("user", blocks, is_meta=True))
    return repaired


def list_sessions(cwd: Path, root: Path | None = None) -> list[Path]:
    folder = (root or sessions_root()) / project_slug(cwd)
    if not folder.is_dir():
        return []
    # 仅列出当前项目的 JSONL，按文件修改时间从新到旧排列。
    return sorted(
        folder.glob("*.jsonl"),
        key=lambda path: path.stat().st_mtime,
        reverse=True,
    )


def _now() -> str:
    # 日志统一使用带毫秒精度的 UTC 时间，末尾 Z 表示 UTC。
    return datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")
