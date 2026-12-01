"""页面模型设置：当前连接应用、本机密钥保护和失败时保持原配置。"""

import asyncio
import json
import os

import httpx
import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from mo_harness import config
from mo_harness.interfaces.web.server import create_app
from mo_harness.providers.client import OpenAICompatProvider
from mo_harness.runtime.loop import Session


pytestmark = pytest.mark.skipif(os.name != "nt", reason="本地密钥复用 Windows 用户 DPAPI")


@pytest.fixture
def configured(tmp_path, monkeypatch):
    home = tmp_path / "config"
    home.mkdir()
    monkeypatch.setenv("AGENTFORGE_HARNESS_CONFIG", str(home))
    monkeypatch.setenv("AGENTFORGE_WORKSPACE", str(tmp_path))
    monkeypatch.setenv("AGENTFORGE_SESSIONS_DIR", str(tmp_path / "sessions"))
    monkeypatch.setenv("MO_SETTINGS_OLD_KEY", "old-fixture-only")
    model = config.ModelSpec("original", "https://old.invalid/v1", "MO_SETTINGS_OLD_KEY",
                             family="fixture", extra_body={"max_tokens": 4096})
    models = {model.id: model}
    session = Session(cwd=tmp_path, model=model, provider=OpenAICompatProvider({}),
                      settings=config.Settings(default_model=model.id, sandbox="off", mcp_enabled=False),
                      hook_settings=[], models=models, skills={}, commands={}, agents={}, system_prompt="受控设置验证")
    app = create_app(session, models, "settings-fixture", 8765, manage_session=False)
    return app, session, home


def call(app, action="get", **values):
    queue = asyncio.Queue()
    tab = app.state.panel.first
    message = {"type": "model_settings", "request_id": "fixture-request", "tab": tab.id,
               "action": action, "source_model": tab.session.model.id, "apply_to_tab": True, **values}
    app.state.panel.model_settings(message, queue)
    return queue.get_nowait()


def test_saved_connection_is_private_persistent_and_used_by_next_request(configured, monkeypatch):
    app, session, home = configured
    current = call(app)
    assert current["ok"] and current["has_api_key"] and "api_key" not in current and not current["applied"]
    response = call(app, "save", version=current["version"], model_id="configured-model",
                    base_url="https://new.invalid/v1/", api_key="new-fixture-secret-only",
                    image_input="enabled")
    assert response["ok"] and "new-fixture-secret-only" not in json.dumps(response)
    assert response["image_input"] == "enabled"
    assert session.model.id == "configured-model" and session.model.base_url == "https://new.invalid/v1"
    assert session.model.extra_body == {"max_tokens": 4096}
    raw = (home / "web-models.json").read_text(encoding="utf-8")
    assert "new-fixture-secret-only" not in raw
    assert "context_window" not in json.loads(raw)["models"][session.model.id]
    reloaded = config.load_models()[session.model.id]
    assert reloaded == session.model
    assert reloaded.accepts_images
    assert config.load_settings().default_model == session.model.id
    assert config.api_key_for(reloaded, config.load_secrets()) == "new-fixture-secret-only"
    # 验证真正构造的 HTTP 地址、模型正文和 Authorization，不只核对内部属性。
    observed = {}
    def respond(request):
        observed.update(url=str(request.url), authorization=request.headers["Authorization"],
                        body=json.loads(request.content))
        return httpx.Response(200, headers={"content-type": "text/event-stream"},
                              text='data: {"choices":[{"delta":{"content":"ok"}}]}\n\ndata: [DONE]\n\n')
    original_client = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kwargs: original_client(
        transport=httpx.MockTransport(respond), **kwargs))
    async def request():
        return [chunk async for chunk in session.provider.stream(session.model, "test", [], [])]
    assert asyncio.run(request())
    assert observed["url"] == "https://new.invalid/v1/chat/completions"
    assert observed["authorization"] == "Bearer new-fixture-secret-only"
    assert observed["body"]["model"] == "configured-model"


def test_busy_stale_invalid_and_failed_save_keep_original(configured, monkeypatch):
    app, session, home = configured
    first = call(app)
    assert call(app, "save", version=first["version"], model_id="original",
                base_url="https://new.invalid/v1", api_key="private-fixture-only")["ok"]
    saved = (home / "web-models.json").read_bytes()
    current = call(app)
    # 空密钥保留当前凭证，不创建新的加密凭证名。
    old_key = session.model.key_env
    assert call(app, "save", version=current["version"], model_id="original",
                base_url=session.model.base_url, api_key="")["ok"]
    assert session.model.key_env == old_key
    saved = (home / "web-models.json").read_bytes()
    current = call(app)
    tab = app.state.panel.first
    tab.turn = type("Working", (), {"done": lambda self: False})()
    busy = call(app, "save", version=current["version"], model_id="original",
                base_url="https://other.invalid/v1", api_key="must-not-appear")
    tab.turn = None
    assert not busy["ok"] and "must-not-appear" not in json.dumps(busy)
    for updates in ({"version": "stale"}, {"base_url": "file:///secret"},
                    {"api_key": "https://invalid.example"}, {"api_key": {"value": "must-not-appear"}}):
        values = {"version": current["version"], "model_id": "original",
                  "base_url": "https://other.invalid/v1", "api_key": "must-not-appear", **updates}
        result = call(app, "save", **values)
        assert not result["ok"] and "must-not-appear" not in json.dumps(result)
        assert (home / "web-models.json").read_bytes() == saved
    def fail_replace(*args):
        raise OSError("fixture write failure")
    with monkeypatch.context() as patch:
        patch.setattr(config.os, "replace", fail_replace)
        result = call(app, "save", version=current["version"], model_id="original",
                      base_url="https://other.invalid/v1", api_key="must-not-appear")
    assert not result["ok"] and session.model.base_url == "https://new.invalid/v1"
    assert (home / "web-models.json").read_bytes() == saved
    assert not list(home.glob(".web-models-*.tmp"))


def test_settings_messages_require_websocket_access(configured):
    app, session, home = configured
    with TestClient(app, base_url="http://127.0.0.1:8765") as client:
        for token, origin in (("wrong", "http://127.0.0.1:8765"),
                              ("settings-fixture", "https://untrusted.example")):
            with pytest.raises(WebSocketDisconnect):
                with client.websocket_connect("/ws?token=" + token, headers={"origin": origin}):
                    pass
    assert not (home / "web-models.json").exists()


def test_any_model_can_be_saved_without_switching_or_changing_default(configured):
    app, session, home = configured
    other = config.ModelSpec("second-model", "https://second.invalid/v1", "MO_SECOND_SETTINGS_KEY")
    app.state.panel.models[other.id] = other
    original = session.model
    original_default = config.load_settings().default_model
    selected = call(app, source_model=other.id, apply_to_tab=False)
    assert selected["ok"] and set(selected["models"]) == {"original", "second-model"}
    assert selected["model_id"] == other.id and selected["active_model"] == original.id
    assert not (home / "web-models.json").exists()
    # 编辑非当前项可单独保存；正在执行的当前会话和下次启动默认项保持不变。
    tab = app.state.panel.first
    tab.turn = type("Working", (), {"done": lambda self: False})()
    saved = call(app, "save", source_model=other.id, apply_to_tab=False, make_default=False,
                 version=selected["version"], model_id=other.id,
                 base_url="https://edited.invalid/v1", api_key="second-fixture-secret-only")
    assert saved["ok"] and not saved["applied"]
    assert session.model is original and config.load_settings().default_model == original_default
    assert config.load_models()[other.id].base_url == "https://edited.invalid/v1"
    before = (home / "web-models.json").read_bytes()
    blocked = call(app, "save", source_model=other.id, apply_to_tab=True, make_default=True,
                   version=saved["version"], model_id=other.id, base_url=saved["base_url"], api_key="")
    assert not blocked["ok"] and (home / "web-models.json").read_bytes() == before
    tab.turn = None
    applied = call(app, "save", source_model=other.id, apply_to_tab=True, make_default=True,
                   version=saved["version"], model_id=other.id, base_url=saved["base_url"], api_key="")
    assert applied["ok"] and applied["applied"] and session.model.id == other.id
    assert applied["active_model"] == other.id and config.load_settings().default_model == other.id


def test_add_and_delete_update_local_catalog_without_switching_session(configured, monkeypatch):
    app, session, home = configured
    (home / "settings.toml").write_text('default_model = "original"\n', encoding="utf-8")
    (home / "models.toml").write_text(
        '[models.preset]\nbase_url = "https://preset.invalid/v1"\nkey_env = "MO_SETTINGS_OLD_KEY"\n',
        encoding="utf-8",
    )
    panel = app.state.panel
    panel.models["preset"] = config.load_models()["preset"]
    original = session.model
    add = {"source_model": None, "model_id": "new-model", "base_url": "https://added.invalid/v1",
           "apply_to_tab": False, "make_default": False}

    assert not call(app, "add", **add)["ok"]  # 新模型无法借用原条目的密钥。
    created = call(app, "add", api_key="new-fixture-only", **add)
    assert created["ok"] and created["models"] == ["original", "preset", "new-model"]
    assert session.model is original and config.load_settings().default_model == original.id
    reloaded = config.load_models()["new-model"]
    assert not reloaded.extra_body and config.api_key_for(reloaded) == "new-fixture-only"
    assert not call(app, "add", api_key="duplicate-fixture-only", **add)["ok"]

    selected = call(app, source_model="preset")
    deleting = {"source_model": "preset", "version": selected["version"]}
    assert not call(app, "delete", source_model="preset", version="stale")["ok"]
    before = (home / "web-models.json").read_bytes()
    with monkeypatch.context() as patch:
        def fail_replace(*args):
            raise OSError("fixture write failure")
        patch.setattr(config.os, "replace", fail_replace)
        assert not call(app, "delete", **deleting)["ok"]
    assert (home / "web-models.json").read_bytes() == before and "preset" in panel.models

    deleted = call(app, "delete", **deleting)
    assert deleted["ok"] and deleted["models"] == ["original", "new-model"]
    assert "preset" not in config.load_models() and "preset" not in session.models
    assert "[models.preset]" in (home / "models.toml").read_text(encoding="utf-8")
    active = call(app)
    assert "正在使用" in call(app, "delete", version=active["version"])["error"]
    session.set_model(panel.models["new-model"])
    assert "默认模型" in call(app, "delete", source_model=original.id, version=active["version"])["error"]

    restored = call(app, "add", api_key="restore-fixture-only", **{**add, "model_id": "preset"})
    assert restored["ok"] and config.load_models()["preset"].base_url == add["base_url"]
