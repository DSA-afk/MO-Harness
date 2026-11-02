"""Judge：向 Jev 请求类型化的第二意见。每次调用都记入决策日志。"""

from __future__ import annotations

import json
from typing import Any

from mo_harness.config import ConfigError
from mo_harness.extensions.jev import JevClient, JevError, check_questions
from mo_harness.tools.base import Tool, ToolContext, ToolResult

class Judge(Tool):
    name = "Judge"
    description = (
        "向快速分类模型 Jev 提问，针对一段文本或数据（state）提出类型化问题。"
        "问题类型：noul 表示是/否问题为真的概率；"
        "choice 从 criteria（{option: description}）中选择一个选项；"
        "score 对 criteria（由低到高的等级说明列表）给出等级。"
        "Jev 返回概率和置信度，不返回文本。"
        "将它作为其他证据之外的一票（例如对研究或知识库条目分类、为已描述的情形评分），"
        "绝不能作为决策的唯一依据。"
        "state 会离开本机：不要包含姓名、账号或密钥。"
        "每次调用都会记录 id；请报告该 id，以便后续记录真实结果并跟踪 Jev 的命中率。"
    )
    input_schema = {  # noqa: RUF012
        "type": "object",
        "properties": {
            "state": {
                "type": "string",
                "description": "待判断的文本或数据",
            },
            "questions": {
                "type": "object",
                "description": (
                    "{name: {type: noul|choice|score, instructions, criteria}}"
                ),
            },
            "domain": {
                "type": "string",
                "description": "research、brain、trading 或 other",
            },
            "label": {
                "type": "string",
                "description": "判断对象，例如策略名称",
            },
        },
        "required": ["state", "questions"],
    }

    # 继承 Tool.read_only=False，实际权限判断和审批由 Session 调用链负责。

    def __init__(self, client: JevClient | None = None) -> None:
        # 允许测试注入受控客户端；未注入时在每次 run 中创建默认客户端。
        self._client = client

    def refusal(
        self,
        tool_input: dict[str, Any],
        ctx: ToolContext,
    ) -> str | None:
        # Session 在权限结果为 ask 时，于审批前调用此方法。
        # 提前拒绝无效问题，避免让用户批准一个必然失败的请求。
        return check_questions(tool_input.get("questions"))

    async def run(
        self,
        tool_input: dict[str, Any],
        ctx: ToolContext,
    ) -> ToolResult:
        client = self._client or JevClient()

        try:
            # state 和 questions 保持原输入；可选分类字段按原版归一化。
            # caller 是日志中的机器标识，保持冻结原值。
            verdict = await client.ask(
                tool_input["state"],
                tool_input["questions"],
                domain=str(tool_input.get("domain") or "other"),
                label=str(tool_input.get("label") or ""),
                caller="harness:Judge",
            )
        except (JevError, ConfigError) as exc:
            # 将服务判断失败及配置问题转换为模型可见的工具错误。
            # 其他异常和取消继续传播，保留原版异常边界。
            return ToolResult(
                f"Jev 未给出判断（{exc}）。请在没有该意见的情况下继续决策。",
                True,
            )

        # JevClient 已完成决策日志写入；工具返回关联 ID、答案和日志位置。
        body = {
            "decision_id": verdict.id,
            "decisions": verdict.decisions(),
            "answers": verdict.answers,
            "latency_ms": verdict.latency_ms,
            "logged_to": str(client.log.path),
        }

        # 保留原版直接返回 JSON 的路径、字段顺序及缩进参数。
        return ToolResult(json.dumps(body, ensure_ascii=False, indent=1))