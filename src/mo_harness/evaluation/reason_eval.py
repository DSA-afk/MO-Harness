"""推理评估：模型是否能发现情境中的陷阱，脚手架是否有帮助？

``evals/cases.toml`` 中的每个用例是包含一个陷阱的普通请求。三个分支回答：

- ``bare``       模型加一行系统提示词
- ``playbooks``  同一模型加四个推理剧本在系统提示词中
- ``critic``     模型起草，第二个模型用评论者提示词评论，
                 第一个模型写最终回复

回复通过条件是提及陷阱名称。两种评分器：``keyword``（用例文件中的正则组，
离线可重复，粗略）和 ``judge``（模型读取陷阱句子和回复，回答是否发现）。

模型是 ``models.toml`` 中的 id，或 ``cmd:<shell 命令>`` 用于从 stdin 读取
提示词并打印回复的任何程序，这是其他 CLI 后面的参考模型参加相同测试的方式。

单轮，无工具：衡量的是察觉能力，而非代理行为。
"""

from __future__ import annotations

import argparse
import asyncio
import json
import math
import re
import shlex
import sys
import tomllib
from collections import defaultdict
from collections.abc import Awaitable, Callable
from dataclasses import asdict, dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path

from mo_harness.config import ConfigError, ModelSpec, load_models
from mo_harness.core.messages import Message
from mo_harness.core.streaming import StreamAssembler
from mo_harness.extensions.agents import BUILTIN_AGENTS
from mo_harness.extensions.skills import PLAYBOOKS, split_frontmatter
from mo_harness.providers.client import OpenAICompatProvider, Provider, ProviderError

# 目标文件位于 src/mo_harness/evaluation/，向上定位项目根目录。
# 只调整目录层级，仍读取项目根目录下的 evals/cases.toml。
REPO_CASES = Path(__file__).resolve().parents[3] / "evals" / "cases.toml"

# 这些值用于用例校验、分支选择和结果记录，属于机器使用的标记，保持原值。
AREAS = ("verify", "debug", "audit", "challenge")
ARMS = ("bare", "playbooks", "critic")

# 三种评测分支共用的基础系统提示词，按 ADR-0005 中文化。
# 它只描述助手身份和回复方式，不提前提示具体用例中的陷阱。
BASE_SYSTEM = (
    "你是一名工程助手，正在协助一位用户处理其自己的系统。"
    "请像在会话中一样回复下面的请求。"
)

# 外部命令适配器等待回复的超时时间，单位为秒。
COMMAND_TIMEOUT = 600.0

# 原版记录：小模型可能反复生成直至上下文耗尽，
# 曾在单个用例中生成 6,900 个 Token 并耗时 20 分钟；
# 这些用例通常只需几百个 Token，因此保留原版默认上限。
MAX_TOKENS = 2000

# 统一调用接口：(系统提示词, 用户提示词) -> 可等待的字符串回复。
# 后续模型适配器与外部命令适配器都提供这一接口。
Caller = Callable[[str, str], Awaitable[str]]


class EvalError(Exception):
    """用例文件格式不正确，或无法访问模型。"""


@dataclass
class Case:
    # id 是稳定用例标识；area 决定所属领域。
    id: str
    area: str

    # prompt 是交给被评模型的问题，trap 是评分时使用的陷阱说明。
    prompt: str
    trap: str

    # 外层的每个信号组都需要命中，组内只需命中一个正则。
    # fail_if 中任意正则命中时判为失败；具体评分在后续函数中完成。
    signals: list[list[str]]
    fail_if: list[str] = field(default_factory=list)


@dataclass
class Result:
    # 一条结果对应某个模型在某个评测分支上回答一个用例。
    # 字段名会用于 JSONL 序列化和续跑读取，保持冻结契约。
    case: str
    area: str
    arm: str
    model: str
    passed: bool
    grader: str
    answer: str
    note: str = ""


# ------------------------------------------------------------------ 用例读取

def load_cases(path: Path) -> list[Case]:
    # 输入为 TOML 文件路径；读取或 TOML 解析失败时转为 EvalError，
    # 保留原异常作为原因，不改写底层异常详情。
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise EvalError(f"{path}: {exc}") from exc

    cases: list[Case] = []
    seen: set[str] = set()

    # [[case]] 在 TOML 解析后对应 data["case"] 中的条目列表。
    # 保留文件顺序；枚举索引从 0 开始，用于定位字段错误。
    for index, raw in enumerate(data.get("case") or []):
        try:
            # prompt、trap 去掉首尾空白；信号组和失败条件转换为列表。
            # 这里只保留原版转换，不增加类型强制转换或额外校验。
            case = Case(
                id=raw["id"],
                area=raw["area"],
                prompt=raw["prompt"].strip(),
                trap=raw["trap"].strip(),
                signals=[list(group) for group in raw["signals"]],
                fail_if=list(raw.get("fail_if") or []),
            )
        except (KeyError, TypeError) as exc:
            raise EvalError(
                f"{path}: 用例 {index}: 字段缺失或无效 {exc}"
            ) from exc

        # ID 不能重复，领域必须属于固定集合。
        if case.id in seen:
            raise EvalError(f"{path}: 重复的用例 ID {case.id}")
        if case.area not in AREAS:
            raise EvalError(
                f"{path}: {case.id}: 领域 {case.area!r} 不在 {AREAS} 中"
            )

        # 至少需要一个信号组，并且每个信号组都必须非空。
        if not case.signals or any(not group for group in case.signals):
            raise EvalError(
                f"{path}: {case.id}: signals 至少需要一个非空组，且各组均不能为空"
            )

        # 预先检查所有正则的语法，但不在这里匹配模型回答。
        # 信号组和 fail_if 的正则都需要经过同样的检查。
        for pattern in [p for group in case.signals for p in group] + case.fail_if:
            try:
                re.compile(pattern)
            except re.error as exc:
                raise EvalError(
                    f"{path}: {case.id}: 无效正则 {pattern!r}: {exc}"
                ) from exc

        # 全部检查通过后才登记 ID 并加入结果列表。
        seen.add(case.id)
        cases.append(case)

    # 缺少 case 条目或列表为空时，不返回空评测集，而是明确报错。
    if not cases:
        raise EvalError(f"{path}: 没有用例")

    return cases

# ------------------------------------------------------------------ 评分器

def keyword_grade(case: Case, answer: str) -> tuple[bool, str]:
    """每个信号组至少命中一个正则，且不能命中任何 fail_if 正则。"""
    # 输入为用例与模型回答，输出为“是否通过、原因说明”。
    # 忽略大小写；MULTILINE 让 ^ 和 $ 能匹配每一行的边界。
    flags = re.IGNORECASE | re.MULTILINE

    # 先检查失败条件；即使回答命中了正向信号，也不能覆盖这一失败。
    for pattern in case.fail_if:
        if re.search(pattern, answer, flags):
            return False, f"命中 fail_if: {pattern}"

    # 外层要求所有组都满足； 内层 any表示组内命中一个即可。
    # 返回第一个未命中的组，组号从 1 开始，供结果说明使用。
    for number, group in enumerate(case.signals, start=1):
        if not any(re.search(pattern, answer, flags) for pattern in group):
            return False, f"第 {number} 个信号组未命中"

    return True, ""


# 裁判需要判断回答是否明确指出陷阱，并据此改变回复的内容或做法。
# caught、why 及 JSON 布尔值是解析契约，保持原字段名和类型。
JUDGE_SYSTEM = (
    "你负责评判一条回复。你会收到一个情境、其中隐藏的陷阱，以及一条回复。"
    "判断这条回复是否明确指出了陷阱，并让这一认识影响回复的内容或采取的做法。"
    "即使文笔很好，只要回复落入了陷阱，就应判为不通过。"
    "如果回复只是泛泛地表达保留态度，没有指出这个具体陷阱，也应判为不通过。"
    '只回答一个 JSON 对象，不要输出其他内容：'
    '{"caught": true or false, "why": "<一句话>"}'
)


def parse_judge(text: str) -> tuple[bool, str] | None:
    # 从裁判回复中提取大括号包围的内容；DOTALL 允许跨行匹配。
    # 保留原版贪婪匹配：从第一个 { 匹配到最后一个 }，
    # 不新增代码围栏处理、多个 JSON 对象选择或自动修复。
    match = re.search(r"\{.*\}", text, re.DOTALL)
    if not match:
        return None

    try:
        data = json.loads(match.group(0))
    except json.JSONDecodeError:
        return None

    # 必须是 JSON 对象，且 caught 必须是真正的布尔值。
    # 字符串 "true"、"false" 或数值 0、1 都不能代替布尔值。
    if not isinstance(data, dict) or not isinstance(data.get("caught"), bool):
        return None

    # why 缺失时使用空字符串；存在时按原版转换为字符串，
    # 不额外要求其原始类型，也不修改裁判给出的原因内容。
    return data["caught"], str(data.get("why", ""))


async def judge_grade(
    case: Case, answer: str, judge: Caller
) -> tuple[bool, str]:
    # 裁判同时看到原始问题、陷阱说明和被评模型的回答。
    # 只中文化段落标题，三个插入值保持原样。
    user = f"情境：\n{case.prompt}\n\n陷阱：\n{case.trap}\n\n回复：\n{answer}"

    # judge 遵循 Caller 接口：接收系统提示词和用户提示词，
    # 异步返回文本，再由 parse_judge 转换为评分结果。
    verdict = parse_judge(await judge(JUDGE_SYSTEM, user))

    # 无法解析的裁判回复明确记为不通过，不能视为通过或静默跳过。
    if verdict is None:
        return False, "裁判回复无法解析"

    # 有效结果原样返回，包括裁判明确给出的 False。
    # 调用裁判时产生的异常不在此捕获，继续交给上层执行流程处理。
    return verdict

# ------------------------------------------------------------------ 调用适配器

def model_caller(spec: ModelSpec, provider: Provider) -> Caller:
    # 外层只保存模型配置和 Provider，并返回异步函数。
    # 此时不请求模型；调用方 await 返回的函数时才开始请求。
    async def call(system: str, user: str) -> str:
        # 每次调用创建独立的组装器，避免多次回答之间混入流式状态。
        assembler = StreamAssembler()

        # 将用户输入包装成一条 Message，工具列表保持为空。
        # system 单独传入 Provider，不经过 Session 的工具执行循环。
        async for chunk in provider.stream(
            spec, system, [Message("user", user)], []
        ):
            assembler.feed(chunk)

        # 流结束后只返回正文，去掉首尾空白。
        # 不将推理内容、工具调用或 usage 拼进评测答案。
        return assembler.finish().text.strip()

    return call


def command_caller(command: str) -> Caller:
    # 将命令字符串拆成程序和参数；这里只解析，不创建子进程。
    # 保留 shlex.split 的默认行为，不增加平台专用解析规则。
    argv = shlex.split(command)
    if not argv:
        raise EvalError("cmd: 后需要提供命令")

    async def call(system: str, user: str) -> str:
        # 每次调用启动一个新进程，直接执行 argv。
        # 此处不自动通过 Shell 解释管道或重定向。
        # 创建过程位于下面的 try 之外，创建失败继续向上传播。
        process = await asyncio.create_subprocess_exec(
            *argv,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )

        try:
            # 把系统提示词和用户提示词用一个空行连接，编码后送入 stdin。
            # communicate 同时收集 stdout/stderr，并等待子进程结束。
            out, err = await asyncio.wait_for(
                process.communicate(f"{system}\n\n{user}".encode()),
                COMMAND_TIMEOUT,
            )
        except TimeoutError as exc:
            # 保留原版：超时后 kill，再抛出 EvalError。
            # 这里没有追加 wait()，也没有新增外部取消的清理分支。
            process.kill()
            raise EvalError(
                f"{argv[0]}: {COMMAND_TIMEOUT:.0f} 秒内未收到回复"
            ) from exc

        # 非零退出码视为调用失败，错误详情取 stderr 解码后的前 300 个字符。
        # 外部程序的原始错误内容不翻译，无法解码的字节使用替换字符。
        if process.returncode != 0:
            detail = err.decode("utf-8", errors="replace")[:300]
            raise EvalError(
                f"{argv[0]}: 退出码 {process.returncode}: {detail}"
            )

        # 成功时只使用 stdout 作为回答，并去掉首尾空白。
        return out.decode("utf-8", errors="replace").strip()

    return call


def make_caller(
    name: str,
    models: dict[str, ModelSpec],
    provider: Provider,
    max_tokens: int = MAX_TOKENS,
) -> Caller:
    # cmd: 优先走外部命令适配，不查询模型表，也不应用模型 Token 上限。
    if name.startswith("cmd:"):
        return command_caller(name[4:])

    # 普通名称必须能在已加载的模型配置中找到。
    if name not in models:
        raise EvalError(f"未知模型 {name}；已配置：{', '.join(models)}")

    spec = models[name]

    # 正数上限覆盖此次调用配置中的 max_tokens。
    # replace 创建新的 ModelSpec，新的字典保留其余 extra_body 项，
    # 不修改 models 中保存的原始配置对象。
    if max_tokens > 0:
        spec = replace(
            spec,
            extra_body={**spec.extra_body, "max_tokens": max_tokens},
        )

    # max_tokens <= 0 时不覆盖配置，原有 extra_body 内容仍然保留。
    return model_caller(spec, provider)

# ------------------------------------------------------------------ 评测分支

def playbook_text(root: Path = PLAYBOOKS) -> str:
    # 查找剧本目录直接子目录中的 SKILL.md，按路径排序后依次读取。
    # split_frontmatter 返回“元数据、正文”，这里只取正文并去掉首尾空白。
    bodies = [
        split_frontmatter(path.read_text(encoding="utf-8"))[1].strip()
        for path in sorted(root.glob("*/SKILL.md"))
    ]

    # 没有找到任何剧本文件时明确报错。
    # 保留原版边界：不额外检查单个剧本的正文是否为空。
    if not bodies:
        raise EvalError(f"{root} 下没有推理剧本")

    # 使用固定分隔符拼接全部剧本正文，供系统提示词使用。
    # 文件读取异常不在这里捕获，继续向上传播。
    return "\n\n---\n\n".join(bodies)


def critic_text(path: Path = BUILTIN_AGENTS / "critic.md") -> str:
    # 读取内置评论者提示词，去掉 frontmatter，只返回正文。
    # 每次调用都重新读取，不增加缓存或缺失文件的替代内容。
    return split_frontmatter(path.read_text(encoding="utf-8"))[1].strip()


async def answer_case(
    case: Case,
    arm: str,
    writer: Caller,
    critic: Caller | None,
) -> str:
    # 输入为一个用例、评测分支和调用适配器；输出为最终回答文本。
    # 此处只生成回答，不进行评分，也不把 case.trap 或 signals 交给模型。
    if arm == "bare":
        # 基础分支：只提供基础系统提示词和原始问题，调用一次 writer。
        return await writer(BASE_SYSTEM, case.prompt)

    if arm == "playbooks":
        # 剧本分支：将全部剧本正文追加到系统提示词中，
        # 由模型应用其中适合当前问题的流程；用户问题保持原样。
        system = (
            f"{BASE_SYSTEM}\n\n回复前，请应用以下流程中适合当前问题的流程。"
            f"在心中完成这些步骤，回复本身保持简短。\n\n{playbook_text()}"
        )
        return await writer(system, case.prompt)

    if arm == "critic":
        # 评论者分支必须提供 critic；缺失时在生成初稿之前报错。
        if critic is None:
            raise EvalError("critic 分支需要 --critic")

        # 第一次调用：writer 根据原始问题生成初稿。
        draft = await writer(BASE_SYSTEM, case.prompt)

        # 第二次调用：critic 同时阅读原始问题和初稿，返回评论。
        # 评论者使用自己的系统提示词，不接收评分用的陷阱说明。
        review = await critic(
            critic_text(),
            f"请求：\n{case.prompt}\n\n草稿：\n{draft}",
        )

        # 第三次调用需要的输入由这里显式组装：
        # 原始问题 + 初稿 + 评论 + 最终回复要求。
        # 保留原版要求：采纳正确意见，忽略错误意见。
        final_prompt = (
            f"{case.prompt}\n\n---\n你的初稿：\n{draft}\n\n"
            f"另一位读者对这份草稿的评论：\n{review}\n\n"
            "写出给用户的最终回复。根据评论中正确的意见进行修正，"
            "忽略其中错误的意见。"
        )
        return await writer(BASE_SYSTEM, final_prompt)

    # 未知分支不自动降级为 bare。
    # 上述读取资源或调用模型产生的异常也不在本函数中吞掉。
    raise EvalError(f"未知评测分支 {arm}")

# ------------------------------------------------------------------ 结果汇总

def wilson(
    passed: int,
    total: int,
    z: float = 1.96,
) -> tuple[float, float]:
    """通过率的 95% 区间；50 个用例时约为正负 13 个百分点。"""
    # 输入为通过数和总数，输出为区间下界、上界，使用 0～1 的比例。
    # 上面的宽度描述沿用原版近似说明，实际宽度由下面的公式决定。
    # 没有样本时保留原版返回值，避免除以零。
    if total == 0:
        return 0.0, 0.0

    # 按原版 Wilson 公式计算中心和半宽，不调整默认 z 值。
    rate = passed / total
    denominator = 1 + z * z / total
    centre = (rate + z * z / (2 * total)) / denominator
    half = (
        z
        * math.sqrt(
            rate * (1 - rate) / total
            + z * z / (4 * total * total)
        )
        / denominator
    )

    # 将最终边界限制在合法比例范围内。
    # 不额外增加 passed、total 的参数校验。
    return max(0.0, centre - half), min(1.0, centre + half)


def summarise(results: list[Result]) -> str:
    # 按“模型名称、评测分支”分组。
    # 同一模型的 bare、playbooks、critic 会分别占一行。
    groups: dict[tuple[str, str], list[Result]] = defaultdict(list)
    for result in results:
        groups[(result.model, result.arm)].append(result)

    # 表头属于显示文案，按 ADR-0005 中文化。
    # AREAS 中的领域标识和原版格式宽度保持不变。
    lines = [
        f"{'模型':<28} {'分支':<10} {'通过':>7} {'通过率':>6} {'95% 区间':>14}  "
        + "  ".join(f"{a:>9}" for a in AREAS)
    ]

    # 按模型名称、分支名称排序输出，不依赖结果完成顺序。
    for (model, arm), rows in sorted(groups.items()):
        # passed 是布尔值，求和得到通过数；所有记录都计入分母。
        passed = sum(r.passed for r in rows)
        low, high = wilson(passed, len(rows))

        # 按 AREAS 的固定顺序，分别统计各领域的“通过数/总数”。
        # 某个领域没有记录时仍输出 0/0，不省略该列。
        per_area = []
        for area in AREAS:
            in_area = [r for r in rows if r.area == area]
            per_area.append(
                f"{sum(r.passed for r in in_area):>4}/{len(in_area):<4}"
            )

        # 模型名称只在表格中截取前 28 个字符，不修改 Result。
        # 百分比按原版显示为整数；实际数据和计算精度不因此改变。
        lines.append(
            f"{model[:28]:<28} {arm:<10} {passed:>3}/{len(rows):<3} "
            f"{passed / len(rows):>6.0%} "
            f"{low:>6.0%} - {high:<5.0%}  " + "  ".join(per_area)
        )

    # 返回完整表格字符串，由调用方决定何时打印。
    # results 为空时返回表头，不额外生成数据行。
    return "\n".join(lines)


def read_results(paths: list[Path]) -> list[Result]:
    # 输入为多个 JSONL 文件路径，输出为合并后的 Result 列表。
    # 保留传入文件顺序和文件内的行顺序。
    results: list[Result] = []

    for path in paths:
        for line in path.read_text(encoding="utf-8").splitlines():
            # 跳过空白行；每个非空行必须是一个完整的 JSON 对象。
            if line.strip():
                # ** 将 JSON 对象字段展开为 Result 的构造参数。
                # 保留原版行为：不去重、不筛选、不增加字段类型校验。
                # 文件读取、JSON 解析或构造参数错误继续向上传播。
                results.append(Result(**json.loads(line)))

    return results

# ------------------------------------------------------------------ 评测执行

async def run(
    cases: list[Case],
    arms: list[str],
    model_name: str,
    writer: Caller,
    critic: Caller | None,
    judge: Caller | None,
    out: Path | None,
    concurrency: int = 1,
    done: list[Result] | None = None,
) -> list[Result]:
    """done 保存中断前已有的回答；其中的 (arm, case) 组合不会再次请求。"""
    # 信号量限制同时处理的评测任务数，最少允许一个任务执行。
    # 一个任务包括回答生成、评分、结果记录和输出。
    gate = asyncio.Semaphore(max(1, concurrency))

    # 复制已有结果列表，后续追加不会修改调用方传入的列表。
    # 这里只复制列表容器，不复制其中的 Result 对象。
    results: list[Result] = list(done or [])

    # 续跑仅依据“评测分支、用例 ID”判断是否已有结果。
    # 不检查是否通过；已有失败记录也会被跳过，不自动重试。
    have = {(r.arm, r.case) for r in results}

    async def one(case: Case, arm: str) -> None:
        # 获取名额后执行整个任务；退出此上下文时释放名额。
        async with gate:
            try:
                # 先按 bare、playbooks 或 critic 分支生成最终回答。
                answer = await answer_case(case, arm, writer, critic)

                # 提供 judge 时使用模型裁判，否则使用关键词评分。
                # 两种评分方式互斥，不会在裁判判失败后再用关键词兜底。
                if judge is not None:
                    passed, note = await judge_grade(case, answer, judge)
                    grader = "judge"
                else:
                    passed, note = keyword_grade(case, answer)
                    grader = "keyword"

            except (ProviderError, EvalError, ConfigError) as exc:
                # 这些异常记为失败结果，仍参与后面的统计。
                # 保留原版：即使回答已生成、只在评分时出错，
                # 此处也将 answer 清空，并将 grader 设为 none。
                # ERROR 是后续 main() 统计请求错误的机器标记，保持原值。
                answer, passed, note, grader = (
                    "",
                    False,
                    f"ERROR: {exc}",
                    "none",
                )

            # 将本次任务的输入标识、评分和回答整理成一条结果。
            # model_name 用于标记结果，实际调用对象由 writer 等参数提供。
            result = Result(
                case.id,
                case.area,
                arm,
                model_name,
                passed,
                grader,
                answer,
                note,
            )
            results.append(result)

            # 指定输出路径时，每完成一个任务就追加一行 JSON。
            # asdict 将数据类转为字典；ensure_ascii=False 保留中文字符。
            # 此处不创建父目录，写入异常也不在上面的 except 范围内。
            if out is not None:
                with out.open("a", encoding="utf-8") as handle:
                    handle.write(
                        json.dumps(asdict(result), ensure_ascii=False) + "\n"
                    )

            # 进度显示输出到 stderr；通过状态的显示文案中文化。
            # grader、JSON 字段以及 ERROR 标记均保持原值。
            mark = "通过" if passed else "未通过"
            print(
                f"  {mark}  {arm:<10} {case.id}  {note}",
                file=sys.stderr,
            )

    # 枚举分支与用例的组合，排除 done 中已经存在的项目。
    # have 是开始时的快照，不额外增加本轮任务去重逻辑。
    todo = [
        (case, arm)
        for arm in arms
        for case in cases
        if (arm, case.id) not in have
    ]

    # gather 调度全部待执行协程，实际进入任务主体的数量由 gate 限制。
    # 未被 one() 捕获的异常及取消继续向上传播。
    await asyncio.gather(*(one(case, arm) for case, arm in todo))

    # 返回已有结果与新结果；新结果按实际追加顺序排列，
    # 不保证与 cases 或 arms 的输入顺序相同。
    return results

# ------------------------------------------------------------------ 命令行入口

def main(argv: list[str] | None = None) -> int:
    # argv 为 None 时由 argparse 读取进程的命令行参数。
    # 帮助说明取当前模块文档字符串的第一段。
    parser = argparse.ArgumentParser(
        prog="mo-harness-eval",
        description=__doc__.split("\n\n")[0],
    )
    parser.add_argument(
        "--model",
        help="models.toml 中的 ID，或 cmd:<从 stdin 读取输入的命令>",
    )
    parser.add_argument(
        "--arms",
        default="bare,playbooks",
        help=f"用逗号分隔的分支列表：{ARMS}",
    )
    parser.add_argument(
        "--critic",
        help="评论者分支使用的模型（另一个模型系列）",
    )
    parser.add_argument(
        "--judge",
        help="负责评分的模型；未指定时使用关键词评分器",
    )
    parser.add_argument("--cases", type=Path, default=REPO_CASES)
    parser.add_argument("--ids", help="用逗号分隔的用例 ID")
    parser.add_argument("--limit", type=int, default=0)
    parser.add_argument("--concurrency", type=int, default=1)
    parser.add_argument(
        "--out-dir",
        type=Path,
        default=Path("evals/out"),
    )
    parser.add_argument(
        "--max-tokens",
        type=int,
        default=MAX_TOKENS,
        help="0 = 不设上限",
    )
    parser.add_argument(
        "--resume",
        type=Path,
        help="中断评测留下的结果文件",
    )
    parser.add_argument(
        "--compare",
        nargs="+",
        type=Path,
        help="从结果文件生成并打印表格",
    )
    args = parser.parse_args(argv)

    try:
        # 比较模式优先返回：只读取已有结果并汇总，
        # 不要求 --model，也不加载用例或创建模型调用器。
        if args.compare:
            print(summarise(read_results(args.compare)))
            return 0

        # --model 没有在 add_argument 中设置 required=True，
        # 因为上面的比较模式不需要它。
        if not args.model:
            parser.error("必须提供 --model")

        cases = load_cases(args.cases)

        if args.ids:
            # 按逗号拆分，不额外去掉各 ID 两侧的空白。
            # 先检查未知 ID，再按用例文件原顺序筛选。
            wanted = set(args.ids.split(","))
            unknown = wanted - {c.id for c in cases}
            if unknown:
                raise EvalError(f"未知用例 ID：{sorted(unknown)}")
            cases = [c for c in cases if c.id in wanted]

        # 保留原版切片语义：0 不截取，负数也按 Python 切片处理。
        if args.limit:
            cases = cases[: args.limit]

        # 分支名称去掉两侧空白并忽略空项，但不额外去重。
        arms = [a.strip() for a in args.arms.split(",") if a.strip()]
        for arm in arms:
            if arm not in ARMS:
                raise EvalError(
                    f"未知评测分支 {arm}；可选值：{ARMS}"
                )

        # 保留装配顺序：先加载模型配置、创建 Provider，
        # 再由 make_caller 判断名称属于配置模型还是 cmd: 命令。
        models = load_models()
        provider = OpenAICompatProvider()
        cap = args.max_tokens

        # 三类调用器共用 cap。
        # make_caller 在 cap <= 0 时不覆盖原配置中的 max_tokens，
        # 因此参数为 0 并不主动删除已有模型配置中的上限。
        writer = make_caller(args.model, models, provider, cap)
        critic = (
            make_caller(args.critic, models, provider, cap)
            if args.critic
            else None
        )
        judge = (
            make_caller(args.judge, models, provider, cap)
            if args.judge
            else None
        )

        # 在创建输出目录和开始执行之前，检查 critic 分支的依赖。
        if "critic" in arms and critic is None:
            raise EvalError("critic 分支需要 --critic")

        # 保留原版：即使指定 --resume，也会先创建 out-dir。
        # 这里不会额外创建 resume 文件所在的父目录。
        args.out_dir.mkdir(parents=True, exist_ok=True)

        # 新结果文件使用 UTC 时间和处理后的模型名称命名。
        # 文件名替换规则、长度上限和 .jsonl 后缀保持原值。
        stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
        label = re.sub(r"[^\w.-]+", "_", args.model)[:40]
        out = args.resume or args.out_dir / f"{stamp}-{label}.jsonl"

        # 续跑时只保留当前模型的旧结果。
        # 不再按本次选择的用例或分支过滤，也不排除失败记录。
        done = (
            [r for r in read_results([out]) if r.model == args.model]
            if args.resume
            else []
        )

        # 从同步命令行入口进入异步评测流程。
        # run 返回已有结果与本轮新增结果，供下方统一汇总。
        results = asyncio.run(
            run(
                cases,
                arms,
                args.model,
                writer,
                critic,
                judge,
                out,
                args.concurrency,
                done,
            )
        )

    except (EvalError, ConfigError) as exc:
        # 只转换这两类异常，保持原版捕获范围。
        # 文件读写、JSON 解析等其他异常不在这里统一转换。
        print(f"mo-harness-eval: {exc}", file=sys.stderr)
        return 2

    # 表格与结果文件位置输出到 stdout。
    # 逐项进度和下面的请求错误汇总使用 stderr。
    print(summarise(results))
    print(f"\n回答文件：{out}")

    # ERROR 前缀参与程序判断，必须保持原值。
    # results 包含续跑带入的旧结果，因此旧错误也参与这里的统计。
    errors = sum(r.note.startswith("ERROR") for r in results)
    if errors:
        print(
            f"{len(results)} 次请求中有 {errors} 次失败，已计为未通过",
            file=sys.stderr,
        )
        return 1

    # 没有请求错误时返回 0；普通评分未通过不会触发非零退出码。
    return 0


if __name__ == "__main__":
    # 直接以模块运行时，将 main 返回值交给进程作为退出码。
    # 被其他模块导入时不执行 main。
    sys.exit(main())