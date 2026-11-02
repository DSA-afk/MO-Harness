"""上下文规则加载、中文提示词与模型用量状态契约。"""

from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest

from mo_harness.config import ModelSpec
from mo_harness.context import context


@pytest.fixture
def context_paths(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    workspace = tmp_path / "workspace"
    cwd = workspace / "project"
    home = tmp_path / "home"
    cwd.mkdir(parents=True)
    home.mkdir()
    monkeypatch.setattr(Path, "home", lambda: home)
    return cwd, workspace, home


def model_spec() -> ModelSpec:
    return ModelSpec(
        id="test-model",
        base_url="https://example.invalid/v1",
        key_env="MO_CONTEXT_TEST_KEY",
    )


def test_read_with_imports_resolves_each_import_relative_to_its_file(tmp_path: Path):
    nested = tmp_path / "nested"
    nested.mkdir()
    (tmp_path / "AGENTS.md").write_text(
        "项目规则\n@nested/extra.md\n普通行中的 @ignored.md 不展开\n",
        encoding="utf-8",
    )
    (nested / "extra.md").write_text("扩展规则\n@leaf.md\n", encoding="utf-8")
    (nested / "leaf.md").write_text("最内层规则", encoding="utf-8")

    text = context.read_with_imports(tmp_path / "AGENTS.md")

    assert "项目规则" in text
    assert "扩展规则" in text
    assert "最内层规则" in text
    assert "@nested/extra.md" not in text
    assert "@leaf.md" not in text
    assert "普通行中的 @ignored.md 不展开" in text


def test_recursive_import_stops_expanding_at_original_depth_limit(tmp_path: Path):
    path = tmp_path / "loop.md"
    path.write_text("@loop.md", encoding="utf-8")

    assert context.read_with_imports(path) == "@loop.md"
    assert context.read_with_imports(path, depth=3) == "@loop.md"


def test_unreadable_rule_file_returns_empty_text(tmp_path: Path):
    assert context.read_with_imports(tmp_path / "missing.md") == ""


def test_rule_files_keep_directory_order_and_one_file_per_directory(context_paths):
    cwd, workspace, home = context_paths
    nested = cwd / "nested"
    nested.mkdir()
    (nested / "AGENTS.md").write_text("当前目录", encoding="utf-8")
    (cwd / ".claude").mkdir()
    preferred = cwd / ".claude" / "CLAUDE.md"
    preferred.write_text("目录内优先规则", encoding="utf-8")
    (cwd / "CLAUDE.md").write_text("低优先规则", encoding="utf-8")
    workspace_rule = workspace / "RULES.md"
    workspace_rule.write_text("工作区规则", encoding="utf-8")
    (workspace.parent / "AGENTS.md").write_text("工作区外规则", encoding="utf-8")
    (home / ".claude").mkdir()
    user_rule = home / ".claude" / "CLAUDE.md"
    user_rule.write_text("用户规则", encoding="utf-8")

    assert context.find_rule_files(nested, workspace) == [
        nested / "AGENTS.md",
        preferred,
        workspace_rule,
        user_rule,
    ]


def test_parent_search_stops_at_user_home(context_paths):
    _, workspace, home = context_paths
    cwd = home / "project"
    cwd.mkdir()
    home_rule = home / "AGENTS.md"
    home_rule.write_text("用户主目录规则", encoding="utf-8")
    (home.parent / "RULES.md").write_text("主目录外规则", encoding="utf-8")

    assert context.find_rule_files(cwd, workspace) == [home_rule]


def test_prompt_limits_each_rule_and_memory_index_without_reordering(context_paths):
    cwd, workspace, _ = context_paths
    (cwd / "AGENTS.md").write_text(
        "甲" * context.MAX_RULES_CHARS + "规则尾部不应发送", encoding="utf-8"
    )
    memory = workspace / "memory"
    memory.mkdir()
    (memory / "MEMORY.md").write_text(
        "乙" * context.MAX_RULES_CHARS + "记忆尾部不应发送", encoding="utf-8"
    )

    prompt = context.build_system_prompt(cwd, workspace, model_spec())

    assert prompt.startswith(context.HARNESS_PROMPT + "\n\n")
    assert prompt.count("甲") == context.MAX_RULES_CHARS
    assert prompt.count("乙") == context.MAX_RULES_CHARS
    assert "规则尾部不应发送" not in prompt
    assert "记忆尾部不应发送" not in prompt
    assert prompt.index("甲") < prompt.index("乙") < prompt.index("test-model")


def test_system_prompt_uses_chinese_sections_and_keeps_dynamic_values(
    context_paths, monkeypatch: pytest.MonkeyPatch
):
    cwd, workspace, _ = context_paths
    rule = cwd / "AGENTS.md"
    rule.write_text("项目约束", encoding="utf-8")
    memory_dir = workspace / "memory"
    memory_dir.mkdir()
    memory_index = memory_dir / "MEMORY.md"
    memory_index.write_text("记忆条目", encoding="utf-8")

    class FixedDate:
        @classmethod
        def today(cls):
            return date(2026, 10, 21)

    monkeypatch.setattr(context, "date", FixedDate)
    monkeypatch.setattr(context.platform, "system", lambda: "测试系统")
    monkeypatch.setattr(context.platform, "release", lambda: "1.0")

    prompt = context.build_system_prompt(cwd, workspace, model_spec())

    assert f"# 规则来源：{rule}\n\n项目约束" in prompt
    assert f"# 记忆索引（{memory_index}）\n" in prompt
    assert "每一行指向一个记忆文件；在依赖某一行的信息前，先使用 Read 读取对应文件。" in prompt
    assert "# 环境\n" in prompt
    assert f"- 工作目录：{cwd}" in prompt
    assert "- 平台：测试系统 1.0" in prompt
    assert "- 今天的日期：2026-10-21" in prompt
    assert "- 模型：test-model" in prompt
    for old_label in ("# Rules from ", "# Memory index (", "# Environment\n"):
        assert old_label not in prompt


def test_chinese_identity_precedes_inherited_claude_rules(context_paths):
    cwd, workspace, _ = context_paths
    inherited_rule = "Claude Code 的 Hook 会重写每条 Shell 命令。"
    (cwd / "CLAUDE.md").write_text(inherited_rule, encoding="utf-8")

    prompt = context.build_system_prompt(cwd, workspace, model_spec())

    assert prompt.index("你不是 Claude") < prompt.index(inherited_rule)
    assert "将这些名称理解为你和当前框架" in prompt
    assert "AgentForge Harness" in context.HARNESS_PROMPT
    assert "<system-reminder>" in context.HARNESS_PROMPT
    for tool in ("Read", "Edit", "Grep", "Glob", "TodoWrite"):
        assert tool in context.HARNESS_PROMPT


@pytest.mark.parametrize("usage", [None, {}])
def test_missing_usage_preserves_meter_state(usage):
    meter = context.ContextMeter(20_000, 10_000, prompt_tokens=100, floor_pending=True)
    before = vars(meter).copy()

    assert meter.record(usage) is False
    assert vars(meter) == before


def test_record_keeps_latest_usage_separate_from_cumulative_totals():
    meter = context.ContextMeter(20_000, 10_000)

    assert meter.record(
        {
            "prompt_tokens": "120",
            "completion_tokens": "8",
            "prompt_tokens_details": {"cached_tokens": "100"},
        }
    ) is True
    assert (meter.used, meter.cached_tokens, meter.requests) == (128, 100, 1)
    assert meter.record({"prompt_tokens": 20, "completion_tokens": 3}) is True
    assert (meter.prompt_tokens, meter.completion_tokens, meter.cached_tokens) == (20, 3, 0)
    assert (meter.total_prompt, meter.total_completion, meter.requests) == (140, 11, 2)
    assert meter.used == 23
    assert meter.fraction == 23 / 20_000


def test_nonempty_usage_with_missing_token_fields_records_original_zero_defaults():
    meter = context.ContextMeter(20_000, 10_000)

    assert meter.record({"completion_tokens": None}) is True
    assert (meter.used, meter.cached_tokens, meter.requests) == (0, 0, 1)


@pytest.mark.parametrize("value,exception", [("无效数字", ValueError), ([1], TypeError)])
def test_invalid_usage_number_keeps_original_conversion_error(value, exception):
    meter = context.ContextMeter(20_000, 10_000)

    with pytest.raises(exception):
        meter.record({"prompt_tokens": value})


def test_floor_is_captured_once_on_first_valid_usage_after_compaction():
    meter = context.ContextMeter(20_000, 10_000, floor_pending=True)

    assert meter.record(None) is False
    assert meter.floor_pending is True
    meter.record({"prompt_tokens": 8_000, "completion_tokens": 20})
    assert meter.floor == 8_000
    assert meter.floor_pending is False
    meter.record({"prompt_tokens": 9_000, "completion_tokens": 30})
    assert meter.floor == 8_000
    assert (meter.total_prompt, meter.total_completion, meter.requests) == (17_000, 50, 2)


@pytest.mark.parametrize(
    "used,floor,expected",
    [(9_999, 0, False), (10_000, 0, True), (12_999, 8_000, False), (13_000, 8_000, True)],
)
def test_compaction_keeps_budget_and_post_compaction_growth_threshold(used, floor, expected):
    meter = context.ContextMeter(20_000, 10_000, prompt_tokens=used, floor=floor)

    assert meter.over_budget is (used >= 10_000)
    assert meter.needs_compaction is expected


@pytest.mark.parametrize(
    "floor,budget,expected",
    [(10_000, 10_000, True), (9_999, 10_000, False), (10_000, 0, False)],
)
def test_floor_budget_check_requires_positive_budget(floor, budget, expected):
    meter = context.ContextMeter(20_000, budget, floor=floor)

    assert meter.floor_over_budget is expected


def test_zero_context_window_keeps_fraction_defined():
    assert context.ContextMeter(0, 10_000, prompt_tokens=100).fraction == 0.0


def test_usage_line_reports_current_and_cumulative_values_in_chinese():
    meter = context.ContextMeter(20_000, 10_000)
    meter.record(
        {
            "prompt_tokens": 1_200,
            "completion_tokens": 300,
            "prompt_tokens_details": {"cached_tokens": 1_000},
        }
    )

    assert meter.line() == (
        "上下文 1,500 / 20,000 Token（7.5%），软预算 10,000，缓存 1,000；"
        "本次会话累计输入 1,200 / 输出 300 Token，共 1 次请求"
    )
