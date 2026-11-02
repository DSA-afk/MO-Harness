from pathlib import Path

import pytest

from mo_harness import config


def test_repository_and_environment_paths_follow_original_contract(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    configured = tmp_path / "config"
    workspace = tmp_path / "workspace"

    monkeypatch.setenv("AGENTFORGE_HARNESS_CONFIG", str(configured))
    monkeypatch.setenv("AGENTFORGE_WORKSPACE", str(workspace))

    project_root = Path(__file__).resolve().parents[2]

    assert config.REPO_MODELS == project_root / "models.toml"
    assert config.config_dir() == configured
    assert config.workspace_root() == workspace


def test_load_models_merges_files_in_order(tmp_path: Path):
    base = tmp_path / "base.toml"
    override = tmp_path / "override.toml"

    base.write_text(
        """
[defaults]
base_url = "https://base.invalid/v1"
key_env = "BASE_KEY"
context_window = 4096

[models.alpha]
family = "first"

[models.shared]
family = "old"
soft_budget = 1234
""".strip(),
        encoding="utf-8",
    )
    override.write_text(
        """
[defaults]
key_env = "OVERRIDE_KEY"
soft_budget = 3000

[models.shared]
family = "new"

[models.beta]
base_url = "https://beta.invalid/v1"
""".strip(),
        encoding="utf-8",
    )

    models = config.load_models([base, override])

    assert models["alpha"] == config.ModelSpec(
        id="alpha",
        base_url="https://base.invalid/v1",
        key_env="OVERRIDE_KEY",
        family="first",
        context_window=4096,
        soft_budget=3000,
    )
    assert models["shared"] == config.ModelSpec(
        id="shared",
        base_url="https://base.invalid/v1",
        key_env="OVERRIDE_KEY",
        family="new",
        context_window=4096,
        soft_budget=1234,
    )
    assert models["beta"] == config.ModelSpec(
        id="beta",
        base_url="https://beta.invalid/v1",
        key_env="OVERRIDE_KEY",
        context_window=4096,
        soft_budget=3000,
    )


@pytest.mark.parametrize(
    ("contents", "expected_message"),
    [
        (
            """
[defaults]
base_url = "https://example.invalid/v1"
key_env = "TEST_KEY"
""",
            "尚未配置模型",
        ),
        (
            """
[models.demo]
base_url = "https://example.invalid/v1"
""",
            "需要 base_url 和 key_env",
        ),
        (
            """
[models.demo]
base_url = "https://example.invalid/v1"
key_env = "TEST_KEY"
unexpected = true
""",
            "未知配置项",
        ),
    ],
)
def test_load_models_rejects_invalid_registry(
    tmp_path: Path,
    contents: str,
    expected_message: str,
):
    path = tmp_path / "models.toml"
    path.write_text(contents.strip(), encoding="utf-8")

    with pytest.raises(config.ConfigError) as raised:
        config.load_models([path])

    assert expected_message in str(raised.value)
    assert raised.value.code == 3


def test_load_secrets_and_api_key_precedence(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    path = tmp_path / "secrets.env"
    path.write_text(
        """
# comment
NO_EQUALS
TEST_KEY = 'from-file'
SECOND = "value=with=equals"
EMPTY =
""".strip(),
        encoding="utf-8",
    )

    secrets = config.load_secrets(path)

    assert secrets == {
        "TEST_KEY": "from-file",
        "SECOND": "value=with=equals",
        "EMPTY": "",
    }

    spec = config.ModelSpec(
        id="demo",
        base_url="https://example.invalid/v1",
        key_env="TEST_KEY",
    )

    monkeypatch.setenv("TEST_KEY", "from-environment")
    assert config.api_key_for(spec, secrets) == "from-environment"

    monkeypatch.delenv("TEST_KEY")
    assert config.api_key_for(spec, secrets) == "from-file"


@pytest.mark.parametrize(
    ("value", "expected_message"),
    [
        (None, "缺少 API Key"),
        ("https://example.com", "域名或 URL"),
        ("example.com", "域名或 URL"),
    ],
)
def test_api_key_for_rejects_missing_and_url_values(
    monkeypatch: pytest.MonkeyPatch,
    value: str | None,
    expected_message: str,
):
    monkeypatch.delenv("TEST_KEY", raising=False)
    secrets = {} if value is None else {"TEST_KEY": value}
    spec = config.ModelSpec(
        id="demo",
        base_url="https://example.invalid/v1",
        key_env="TEST_KEY",
    )

    with pytest.raises(config.MissingKey) as raised:
        config.api_key_for(spec, secrets)

    assert expected_message in str(raised.value)
    assert raised.value.code == 2
    assert config.ConfigError.code == 3


def test_load_settings_applies_known_values_and_preserves_defaults(tmp_path: Path):
    missing = config.load_settings(tmp_path / "missing.toml")

    assert missing == config.Settings()

    path = tmp_path / "settings.toml"
    path.write_text(
        """
default_model = "custom-model"
permission_mode = "bypassPermissions"
mcp_enabled = false
extra_writable = ["D:/data"]

[agent_models]
opus = "custom-model"
""".strip(),
        encoding="utf-8",
    )

    settings = config.load_settings(path)

    assert settings.default_model == "custom-model"
    assert settings.permission_mode == "bypassPermissions"
    assert settings.mcp_enabled is False
    assert settings.extra_writable == ["D:/data"]
    assert settings.agent_models == {"opus": "custom-model"}

    assert settings.sandbox == "auto"
    assert settings.max_requests_per_turn == 60
    assert settings.observation_pack_limit == 10 * 1024
    assert settings.skill_exclude == []


def test_load_settings_rejects_unknown_keys(tmp_path: Path):
    path = tmp_path / "settings.toml"
    path.write_text("unknown_option = true", encoding="utf-8")

    with pytest.raises(config.ConfigError) as raised:
        config.load_settings(path)

    assert "未知配置项 unknown_option" in str(raised.value)