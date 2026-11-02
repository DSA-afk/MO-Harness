"""Jev（TypeSafe AI，"System One" 模型）：第二意见，从不做决策者。

Jev 回答关于某段状态的类型化问题：是/否概率（noul）、封闭集合中的一个选项
（choice）或有序尺度上的等级（score）。它不写文本也不调用工具，因此不能
作为聊天模型。它是评判者：研究和知识库条目的分类器，其他证据之外的额外投票。

每次调用都写入决策日志。真实结果稍后通过 ``record_outcome`` 添加；
``report`` 合并两者并给出命中率，因此 Jev 的权重由其实际记录而非
厂商声明决定。

API 参考（2026-09-20 读取）：POST https://api.typesafe.ai/v1/systemone，
``Authorization: Bearer``，请求体 ``{state, model, questions}``；
401 密钥错误，422 请求错误，429 限速，529 过载。

仅由 ``choice`` 问题组成的调用会路由到 Cloudflare 的 Clef（Workers AI，
相同请求格式）当设置了 Cloudflare 凭据时：在 2026-10-04 对比测试中，
Clef 对 50 个分块的正确路由率为 94%，Jev 为 86%。是/否和 score 问题
留在 Jev，其 Brier 分数更好（0.292 vs 0.400）。Clef 调用失败时记录日志
并在 Jev 上重试。
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import sys
import time
import uuid
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx

from mo_harness.config import ConfigError, load_secrets, workspace_root

# 保留冻结原版的服务地址、模型名称、环境变量和机器状态值。
API_URL = "https://api.typesafe.ai/v1/systemone"
KEY_ENV = "TYPESAFE_API_KEY"
DEFAULT_MODEL = "jev-latest"
AUTO_MODEL = "auto"
CLEF_MODELS = ("clef", "clef-flash")
CLEF_DEFAULT = "clef"
CLEF_URL = (
    "https://api.cloudflare.com/client/v4/accounts/"
    "{account}/ai/run/@cf/cloudflare/{model}"
)
CF_TOKEN_ENV = "CLOUDFLARE_API_TOKEN"
CF_ACCOUNT_ENV = "CLOUDFLARE_ACCOUNT_ID"
RETRY_STATUSES = (429, 529)
QUESTION_TYPES = ("noul", "choice", "score")
STATE_PREVIEW_CHARS = 400


class JevError(Exception):
    """请求失败或格式错误；调用方应在没有 Jev 意见的情况下继续。"""


def log_path() -> Path:
    """所有调用方共用一份日志，使命中率统计覆盖全部调用方。"""
    # 显式路径优先，其次使用已存在的工作区，最后回退到用户数据目录。
    override = os.environ.get("AGENTFORGE_JEV_LOG")
    if override:
        return Path(override).expanduser()
    workspace = workspace_root()
    if workspace.is_dir():
        return workspace / "data" / "jev" / "decisions.jsonl"
    return (
        Path.home()
        / ".local"
        / "share"
        / "agentforge-harness"
        / "jev"
        / "decisions.jsonl"
    )


def check_questions(questions: Any) -> str | None:
    """问题集合不符合接口要求时返回错误说明，否则返回 None。"""
    # 输入是以问题名称为键的非空字典；返回首个错误，不发起网络请求。
    if not isinstance(questions, dict) or not questions:
        return (
            "questions 必须是非空对象："
            "{name: {type, instructions, criteria}}"
        )

    for name, question in questions.items():
        if not isinstance(question, dict):
            return f"问题 {name!r} 必须是对象"

        kind = question.get("type")
        if kind not in QUESTION_TYPES:
            return (
                f"问题 {name!r}：type 必须是 "
                f"{', '.join(QUESTION_TYPES)} 之一"
            )
        if not question.get("instructions"):
            return f"问题 {name!r}：必须提供 instructions"

        # choice 使用选项字典，score 使用从低到高的等级列表。
        # 这里只保留原版的类型、数量和真值检查，不额外校验内部文字类型。
        criteria = question.get("criteria")
        if kind == "choice" and not (
            isinstance(criteria, dict) and 2 <= len(criteria) <= 255
        ):
            return (
                f"问题 {name!r}：choice 需要 "
                "criteria = {option: description}，包含 2 至 255 项"
            )
        if kind == "score" and not (
            isinstance(criteria, list) and 2 <= len(criteria) <= 10
        ):
            return (
                f"问题 {name!r}：score 需要 "
                "criteria = [等级说明]，包含 2 至 10 项"
            )

    return None



def decision_of(answer: dict[str, Any]) -> Any:
    """提取供调用方使用的单个结果：布尔值、选项名称或等级编号。"""
    kind = answer.get("type")
    if kind == "noul":
        return float(answer.get("noul", 0.0)) >= 0.5
    if kind == "choice":
        return answer.get("choice")
    if kind == "score":
        return round(float(answer.get("score", 0.0)))
    return None


@dataclass
class Verdict:
    """一次已记录的调用；id 用于后续关联真实结果。"""

    id: str
    answers: dict[str, dict[str, Any]]
    model: str
    usage: dict[str, int]
    latency_ms: int

    def decisions(self) -> dict[str, Any]:
        # 保留完整 answers，同时提供调用方容易消费的简化结果。
        return {
            name: decision_of(answer)
            for name, answer in self.answers.items()
        }


@dataclass
class DecisionLog:
    path: Path = field(default_factory=log_path)

    def _append(self, record: dict[str, Any]) -> None:
        # 每次追加一条 JSONL，不覆盖历史内容；目录和文件错误继续传播。
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")

    def decision(
        self,
        verdict: Verdict,
        state: Any,
        questions: dict[str, Any],
        domain: str,
        label: str,
        caller: str,
    ) -> None:
        # state 保存哈希和前 400 个字符；问题、回答和简化结果完整记录。
        text = (
            state
            if isinstance(state, str)
            else json.dumps(state, ensure_ascii=False)
        )
        self._append(
            {
                "kind": "decision",
                "id": verdict.id,
                "ts": datetime.now(UTC).isoformat(timespec="seconds"),
                "domain": domain,
                "label": label,
                "caller": caller,
                "model": verdict.model,
                "latency_ms": verdict.latency_ms,
                "usage": verdict.usage,
                "state_sha256": hashlib.sha256(
                    text.encode("utf-8")
                ).hexdigest(),
                "state_preview": text[:STATE_PREVIEW_CHARS],
                "questions": questions,
                "answers": verdict.answers,
                "decisions": verdict.decisions(),
            }
        )

    def failure(self, error: str, domain: str, label: str, caller: str) -> None:
        # 失败单独生成记录 ID，保留原版 500 字符的错误说明上限。
        self._append(
            {
                "kind": "failure",
                "id": uuid.uuid4().hex[:12],
                "ts": datetime.now(UTC).isoformat(timespec="seconds"),
                "domain": domain,
                "label": label,
                "caller": caller,
                "error": error[:500],
            }
        )

    def outcome(
        self,
        decision_id: str,
        question: str,
        truth: Any,
        note: str = "",
    ) -> None:
        """追加记录真实结果，不修改已有日志。"""
        # 先确认决策及问题存在，避免把结果关联到未知对象。
        known = {
            r["id"]: r
            for r in self.records()
            if r.get("kind") == "decision" and "id" in r
        }
        if decision_id not in known:
            raise JevError(f"{self.path} 中不存在 id 为 {decision_id} 的决策")
        if question not in known[decision_id]["answers"]:
            names = ", ".join(known[decision_id]["answers"])
            raise JevError(
                f"决策 {decision_id} 没有问题 {question!r}；已有问题：{names}"
            )

        self._append(
            {
                "kind": "outcome",
                "id": decision_id,
                "question": question,
                "truth": truth,
                "note": note,
                "ts": datetime.now(UTC).isoformat(timespec="seconds"),
            }
        )

    def records(self) -> list[dict[str, Any]]:
        if not self.path.is_file():
            return []

        # 按原版逐行解析，跳过 JSON 格式错误的行，其余异常继续传播。
        rows = []
        for line in self.path.read_text(encoding="utf-8").splitlines():
            try:
                rows.append(json.loads(line))
            except json.JSONDecodeError:
                continue
        return rows


def _same(decision: Any, truth: Any) -> bool:
    # 按原版的布尔、整数、字符串顺序比较预测与真实结果。
    if isinstance(decision, bool) or isinstance(truth, bool):
        return bool(decision) == _as_bool(truth)
    if isinstance(decision, int):
        try:
            return decision == round(float(truth))
        except (TypeError, ValueError):
            return False
    return str(decision) == str(truth)


def _as_bool(value: Any) -> bool:
    if isinstance(value, str):
        return value.strip().lower() in ("1", "true", "yes", "y")
    return bool(value)



def report(log: DecisionLog | None = None) -> dict[str, Any]:
    """按 domain 和 label 统计已知真实结果的决策命中率。

    对是/否问题同时计算 Brier 分数，即预测概率与真实结果之差的平方均值。
    始终预测 50% 的基准分数为 0.25，越低越好，用于检验概率校准表现。
    """
    log = log or DecisionLog()
    rows = log.records()
    decisions = {
        r["id"]: r
        for r in rows
        if r.get("kind") == "decision"
    }

    # 同一决策的同一问题可多次追加结果，统计时使用最后一条。
    outcomes: dict[tuple[str, str], dict[str, Any]] = {}
    for row in rows:
        if row.get("kind") == "outcome":
            outcomes[(row["id"], row["question"])] = row

    groups: dict[str, dict[str, Any]] = defaultdict(
        lambda: {
            "judged": 0,
            "hits": 0,
            "brier_sum": 0.0,
            "brier_n": 0,
        }
    )

    for (decision_id, question), outcome in outcomes.items():
        record = decisions.get(decision_id)
        if record is None or question not in record["answers"]:
            continue

        answer = record["answers"][question]
        hit = _same(decision_of(answer), outcome["truth"])

        # 依次累计全局、业务域、业务域/标签三个层面的统计。
        for key in (
            "all",
            f"{record['domain']}",
            f"{record['domain']}/{record['label']}",
        ):
            group = groups[key]
            group["judged"] += 1
            group["hits"] += int(hit)

            # Brier 只针对 noul 的概率判断计算。
            if answer.get("type") == "noul":
                gap = (
                    float(answer.get("noul", 0.0))
                    - float(_as_bool(outcome["truth"]))
                )
                group["brier_sum"] += gap * gap
                group["brier_n"] += 1

    asked = sum(len(r["answers"]) for r in decisions.values())
    table = {}
    for key, group in sorted(groups.items()):
        table[key] = {
            "judged": group["judged"],
            "hits": group["hits"],
            "hit_rate": round(
                group["hits"] / group["judged"], 4
            ),
            "brier": (
                round(group["brier_sum"] / group["brier_n"], 4)
                if group["brier_n"]
                else None
            ),
        }

    return {
        "log": str(log.path),
        "calls": len(decisions),
        "failures": sum(
            1 for r in rows if r.get("kind") == "failure"
        ),
        "questions_asked": asked,
        "questions_with_outcome": len(outcomes),
        "groups": table,
    }


def format_report(data: dict[str, Any]) -> str:
    # 只将展示文案中文化，report 返回的机器字段保持原值。
    lines = [
        f"Jev 决策日志：{data['log']}",
        (f"{data['calls']} 次调用，{data['questions_asked']} 个问题，"
        f"{data['questions_with_outcome']} 个已有真实结果，"
        f"{data['failures']} 次调用失败"),
    ]
    if not data["groups"]:
        lines.append(
            "尚未记录真实结果，暂时无法计算命中率。"
            "可使用以下命令记录："
        )
        lines.append(
            "  mo-harness-jev outcome DECISION_ID QUESTION TRUTH"
        )
        return "\n".join(lines)

    lines.append(
        f"{'分组':40} {'已判定':>6} {'命中':>5} "
        f"{'命中率':>9} {'Brier':>7}"
    )
    for key, row in data["groups"].items():
        brier = "" if row["brier"] is None else f"{row['brier']:.3f}"
        lines.append(
            f"{key[:40]:40} {row['judged']:>6} {row['hits']:>5} "
            f"{row['hit_rate']:>8.1%} {brier:>7}"
        )
    lines.append(
        "即使有 30 项判定，95% 区间仍约为正负 18 个百分点；"
        "样本更少时应将命中率视为噪声。"
    )
    return "\n".join(lines)


class JevClient:
    def __init__(
        self,
        api_key: str | None = None,
        log: DecisionLog | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
        retries: int = 3,
        timeout: float = 30.0,
        cloudflare: tuple[str, str] | tuple[()] | None = None,
    ) -> None:
        # 构造时仅保存配置；transport 供后续受控网络测试注入。
        self._key = api_key
        self.log = log or DecisionLog()
        self._transport = transport
        self._retries = retries
        self._timeout = timeout
        self._cf = cloudflare

    def _api_key(self) -> str:
        # 优先级：显式非空参数 → 环境变量 → secrets.env。
        key = (
            self._key
            or os.environ.get(KEY_ENV)
            or load_secrets().get(KEY_ENV, "")
        )
        if not key:
            raise ConfigError(
                f"缺少 Jev 密钥：请在环境变量或 secrets.env 中设置 {KEY_ENV}"
            )
        return key

    async def ask(
        self,
        state: Any,
        questions: dict[str, Any],
        domain: str = "other",
        label: str = "",
        caller: str = "",
        model: str = AUTO_MODEL,
    ) -> Verdict:
        """请求判断、记录日志并返回；调用失败时记录日志并抛出 JevError。

        model="auto" 时，若全部是 choice 问题且存在 Cloudflare 凭据，
        则使用 Clef；其他情况使用 Jev。
        """
        # 校验位于请求异常处理之前，失败直接返回调用方，不写请求失败日志。
        problem = check_questions(questions)
        if problem:
            raise JevError(problem)
        if state in ("", None, [], {}):
            raise JevError("state 为空：Jev 需要待判断的内容")

        auto = model == AUTO_MODEL
        if auto:
            only_choice = all(
                q.get("type") == "choice"
                for q in questions.values()
            )
            model = (
                CLEF_DEFAULT
                if only_choice and self._cloudflare()
                else DEFAULT_MODEL
            )

        body = {
            "state": state,
            "model": model,
            "questions": questions,
        }

        try:
            if model in CLEF_MODELS:
                try:
                    verdict = await self._post_clef(body)
                except JevError as exc:
                    # 只有自动选出的 Clef 失败才允许回退到 Jev。
                    if not auto:
                        raise
                    self.log.failure(
                        f"{exc}；已改用 Jev 重试",
                        domain,
                        label,
                        caller,
                    )
                    body["model"] = DEFAULT_MODEL
                    verdict = await self._post(body)
            else:
                verdict = await self._post(body)
        except JevError as exc:
            self.log.failure(str(exc), domain, label, caller)
            raise

        # 先成功追加日志再返回；日志写入失败按原版继续向外传播。
        self.log.decision(
            verdict, state, questions, domain, label, caller
        )
        return verdict

    def _cloudflare(self) -> tuple[str, str] | None:
        """返回 Workers AI 的令牌账户 ID 和；缺少任一项时返回 None。"""
        # None 表示尚未读取；空元组表示已经读取但凭据不完整。
        if self._cf is None:
            secrets = load_secrets()
            token = os.environ.get(CF_TOKEN_ENV) or secrets.get(CF_TOKEN_ENV, "")
            account = os.environ.get(CF_ACCOUNT_ENV) or secrets.get(CF_ACCOUNT_ENV, "")
            self._cf = (account, token) if token and account else ()
        return self._cf or None

    async def _post_clef(self, body: dict[str, Any]) -> Verdict:
        creds = self._cloudflare()
        if creds is None:
            raise JevError(f"缺少 Clef 凭据：请设置 {CF_TOKEN_ENV} 和 {CF_ACCOUNT_ENV}")

        account, token = creds
        url = CLEF_URL.format(account=account, model=body["model"])

        # Clef 复用请求和重试逻辑，但读取 Cloudflare 的 result 包装。
        return await self._post(
            body,
            url=url,
            token=token,
            wrapped=True,
            vendor="Clef",
        )

    async def _post(
        self,
        body: dict[str, Any],
        url: str = API_URL,
        token: str | None = None,
        wrapped: bool = False,
        vendor: str = "Jev",
    ) -> Verdict:
        """发送 POST 并按原规则重试；wrapped 表示读取 Cloudflare 的 result 包装。"""
        headers = {"Authorization": f"Bearer {token or self._api_key()}"}
        started = time.monotonic()
        last = ""

        async with httpx.AsyncClient(
            timeout=self._timeout,
            transport=self._transport,
        ) as client:
            # retries 保留原版语义：总尝试次数，不是首次之后的额外次数。
            for attempt in range(self._retries):
                try:
                    response = await client.post(url, json=body, headers=headers)
                except httpx.HTTPError as exc:
                    last = f"{type(exc).__name__}: {exc}"
                else:
                    if response.status_code == 200:
                        try:
                            data = response.json()
                            if wrapped:
                                data = data["result"]
                            answers = data["answers"]
                        except (ValueError, KeyError, TypeError) as exc:
                            raise JevError(f"无法读取 {vendor} 的回答：{exc}") from exc

                        return Verdict(
                            id=uuid.uuid4().hex[:12],
                            answers=answers,
                            model=(str(data.get("model", "")) or body["model"]),
                            usage=data.get("usage") or {},
                            latency_ms=int((time.monotonic() - started) * 1000),
                        )

                    last = f"HTTP {response.status_code}: {response.text[:300]}"

                    # HTTP 响应仅对 429、529 重试，其他状态立即结束。
                    if response.status_code not in RETRY_STATUSES:
                        break

                # HTTP 传输异常也会走到这里；最后一次不再等待。
                if attempt + 1 < self._retries:
                    await asyncio.sleep(0.5 * 2**attempt)

        # CancelledError 不在捕获范围内，取消继续向调用方传播。
        raise JevError(f"{vendor} 请求失败：{last}")


def judge(
    state: Any, questions: dict[str, Any], **fields: Any
) -> Verdict:
    """供同步脚本使用的阻塞入口，接收状态、问题集合及其他调用字段。"""
    return asyncio.run(
        JevClient().ask(state, questions, **fields)
    )


# ------------------------------------------------------------------ 命令入口


def _parse_truth(text: str) -> Any:
    # 能解析为 JSON 时保留布尔值、数字等类型，否则保留原字符串。
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return text


def main(argv: list[str] | None = None) -> int:
    # 帮助名称与 pyproject.toml 注册的命令一致；子命令和参数语义保持原版。
    parser = argparse.ArgumentParser(
        prog="mo-harness-jev",
        description=__doc__.split("\n\n")[0],
    )
    sub = parser.add_subparsers(
        dest="command", required=True
    )

    ask = sub.add_parser(
        "ask",
        help="向 Jev 提问；state 来自 --state 或标准输入",
    )
    ask.add_argument(
        "--questions",
        required=True,
        help="JSON 对象，或 @file.json",
    )
    ask.add_argument(
        "--state",
        help="待判断文本（默认从标准输入读取）",
    )
    ask.add_argument(
        "--domain",
        default="other",
        help="业务域，例如 research、brain、trading",
    )
    ask.add_argument(
        "--label",
        default="",
        help="判断对象的标签，例如策略名称",
    )
    # caller 会进入决策日志，属于记录契约，保留原版默认值。
    ask.add_argument("--caller", default="agentforge-jev")

    outcome = sub.add_parser(
        "outcome",
        help="记录某个问题的真实结果",
    )
    outcome.add_argument("decision_id")
    outcome.add_argument("question")
    outcome.add_argument(
        "truth",
        help="true/false、选项名称或等级编号",
    )
    outcome.add_argument("--note", default="")

    rep = sub.add_parser(
        "report",
        help="按 domain 和 label 显示命中率",
    )
    rep.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)

    try:
        if args.command == "ask":
            # 问题来自 JSON 参数或 @文件；状态来自参数或标准输入。
            raw = args.questions
            questions = json.loads(
                Path(raw[1:]).read_text()
                if raw.startswith("@")
                else raw
            )
            state = (
                args.state
                if args.state is not None
                else sys.stdin.read()
            )
            verdict = judge(
                state,
                questions,
                domain=args.domain,
                label=args.label,
                caller=args.caller,
            )
            print(
                json.dumps(
                    {
                        "id": verdict.id,
                        "decisions": verdict.decisions(),
                        "answers": verdict.answers,
                        "latency_ms": verdict.latency_ms,
                    },
                    ensure_ascii=False,
                )
            )
        elif args.command == "outcome":
            DecisionLog().outcome(
                args.decision_id,
                args.question,
                _parse_truth(args.truth),
                args.note,
            )
            print(
                f"已记录：{args.decision_id} "
                f"{args.question} = {args.truth}"
            )
        else:
            data = report()
            print(
                json.dumps(data, indent=2)
                if args.json
                else format_report(data)
            )
    except (
        JevError,
        ConfigError,
        OSError,
        json.JSONDecodeError,
    ) as exc:
        print(f"mo-harness-jev: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
