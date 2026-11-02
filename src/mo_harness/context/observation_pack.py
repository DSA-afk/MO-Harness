"""ObservationPack：停止在每次请求中重新发送大型工具结果。

工具结果在会话剩余时间内保留在历史中，因此 40 KB 的日志在后续每次请求中
都会再次计入。此处，超过大小限制的结果在前 ``full_requests`` 次请求中完整发送；
之后请求仅携带摘要和保存完整文本的文件路径。模型需要部分内容时通过
Read（offset 和 limit）读取该文件。

仅修改请求。``Session.messages`` 和转录保留完整文本，因此 Hook、压缩和恢复
都能看到工具的原始返回。

机制来自 SoL-Pi（Liu 等人 2026，arXiv 2609.20519，ObservationPack 章节）：
10 KiB 限制，完整发送两次请求，1 KB 摘要。
"""

from __future__ import annotations

import hashlib
from dataclasses import replace
from pathlib import Path

from mo_harness.core.messages import Block, Message, _result_text

PACK_LIMIT = 10 * 1024  # 字符数
FULL_REQUESTS = 2
EXCERPT = 1024  # 字符数：结果的前半和后半



def archive_path(scratch: Path, text: str) -> Path:
    """相同文本对应相同文件：打包后的请求文本在请求间保持字节稳定，
    从而保持提供商的提示词缓存有效。"""
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]
    return scratch / f"observation-{digest}.txt"



def packed_text(text: str, path: Path, excerpt: int = EXCERPT) -> str:
    half = excerpt // 2
    lines = text.count("\n") + 1
    return (
        f"[大型工具结果已归档：{len(text):,} 个字符，{lines:,} 行。"
        f"完整文本位于 {path}；可使用 Read 的 offset 和 limit 参数读取任意部分。"
        f"以下为开头和结尾各 {half} 个字符。]\n"
        f"{text[:half]}\n[...]\n{text[-half:]}"
    )



def pack_observations(
    messages: list[Message],
    scratch: Path,
    limit: int = PACK_LIMIT,
    full_requests: int = FULL_REQUESTS,
    excerpt: int = EXCERPT,
) -> tuple[list[Message], list[str]]:
    """返回要发送的历史，其中旧的大型工具结果已打包，以及无法写入的归档文件错误。
    归档失败的结果完整发送：模型绝不能收到指向不存在文件的路径。

    结果的年龄是其后的助手消息数：工具运行后的请求为 0，下一次为 1。
    达到 ``full_requests`` 及更老的结果会被打包。修改的消息会被复制；
    输入列表及其消息不会被修改。
    """
    assistants_after = 0
    out: list[Message] = []
    errors: list[str] = []
    for message in reversed(messages):
        if message.role == "assistant":
            assistants_after += 1
            out.append(message)
            continue
        if assistants_after < full_requests or isinstance(message.content, str):
            out.append(message)
            continue
        blocks: list[Block] = []
        changed = False
        for block in message.content:
            text = _result_text(block.get("content")) if block.get("type") == "tool_result" else ""
            if len(text) > limit:
                path = archive_path(scratch, text)
                try:
                    if not path.exists():
                        scratch.mkdir(parents=True, exist_ok=True)
                        path.write_text(text, encoding="utf-8")
                except OSError as exc:
                    errors.append(f"{path}: {exc}")
                else:
                    block = {**block, "content": packed_text(text, path, excerpt)}
                    changed = True
            blocks.append(block)
        out.append(replace(message, content=blocks) if changed else message)
    out.reverse()
    return out, errors
