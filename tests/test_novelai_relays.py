import json
from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from tags_machine_core.clients.novelai import IMAGE_BASE_URL
from tags_machine_core.config import load_config
from tags_machine_core.services.novelai_relays.registry import RelayRegistry, get_registry
from tags_machine_core.services.novelai_usage import format_usage_summary, inquire_novelai_usage
from tags_machine_core.web.app import _with_active_novelai_token, create_app
from tags_machine_core.web.services.novelai_tokens import NovelAITokenStore, TokenStoreError


TIAOSHU = "https://nai.tiaoshu.de"
TENSHIMOMONE = "https://relay.tenshimomone.com"
CUSTOM = "https://custom.example.org"
KEY = "nai-test-only-123456"


def test_auto_routing_and_manual_override(tmp_path):
    store = NovelAITokenStore(tmp_path / "tokens.json", config_token=lambda: "pst-config-test")
    added = store.add("测试", f" Bearer {KEY} ")
    assert added["base_url"] == TIAOSHU
    assert added["is_relay"] is True
    assert KEY not in json.dumps(store.describe())
    assert store.describe()["presets"] == get_registry().presets()
    preset = next(p for p in store.describe()["presets"] if p["base_url"] == TIAOSHU)
    assert preset["help_url"] == TIAOSHU + "/help"
    assert preset["draw_url"] == TIAOSHU + "/tx"
    assert "usage_adapter" not in preset
    config = load_config("configs/local.example.yaml")
    updated = _with_active_novelai_token(config, store)
    assert updated.novelai.base_url == TIAOSHU
    assert updated.novelai.access_token == KEY
    assert updated.novelai.request_interval == config.novelai.request_interval
    store.rename(added["id"], "自建", base_url=CUSTOM + "/")
    assert store.active_credentials() == (KEY, CUSTOM)
    store.rename(added["id"], "自动", base_url="")
    assert store.active_credentials() == (KEY, TIAOSHU)
    store.activate("config")
    assert store.active_credentials() == ("pst-config-test", IMAGE_BASE_URL)


def test_mixed_import_preserves_active_selection(tmp_path):
    store = NovelAITokenStore(tmp_path / "tokens.json", config_token=lambda: "pst-config-test")
    result = store.import_lines(f"鼠鼠 {KEY}\n星绘 skr_123456\npst-real-looking\n{KEY}\nnai-")
    assert [e["base_url"] for e in result["added"]] == [TIAOSHU, TENSHIMOMONE, IMAGE_BASE_URL]
    assert [e["reason"] for e in result["skipped"]] == ["duplicate", "invalid"]
    assert store.active_token() == "pst-config-test"
    with pytest.raises(TokenStoreError):
        store.add("", "nai-short@example.org")


def test_config_web_defaults_and_explicit_url(tmp_path):
    for url, expected in [(IMAGE_BASE_URL, TIAOSHU), (CUSTOM, CUSTOM)]:
        store = NovelAITokenStore(
            tmp_path / "tokens.json", config_token=lambda: KEY, config_base_url=lambda: url
        )
        assert store.active_credentials() == (KEY, expected)


def test_usage_route_sends_only_public_fields_and_keeps_official_accounts_separate(tmp_path, monkeypatch):
    from tags_machine_core.services.novelai_login import LoginResult

    store = NovelAITokenStore(
        tmp_path / "tokens.json", config_token=lambda: None, background=False,
        login=lambda *_: LoginResult(access_token="official-session", expires_at=4102444800),
    )
    client = TestClient(create_app(novelai_token_store=store))
    client.app.state.config.novelai.base_url = TIAOSHU
    result = client.post("/api/novelai/tokens", json={"token": KEY})
    assert result.status_code == 200 and KEY not in result.text
    mock_get = Mock()
    mock_get.return_value.status_code = 200
    mock_get.return_value.json.return_value = {
        "pending_activation": True, "v5": {"allowed": False}, "quota": {"token": KEY},
    }
    monkeypatch.setattr("tags_machine_core.services.novelai_usage.requests.get", mock_get)
    response = client.post("/api/novelai/usage/refresh")
    assert mock_get.call_args.args[0] == TIAOSHU + "/user/subscription"
    assert response.json()["pending_activation"] and response.json()["v5_allowed"] is False
    assert KEY not in response.text and "quota" not in response.json()
    account = store.import_accounts("test@example.org pass")["added"][0]
    store.process_login_queue()
    response = client.get(f"/api/novelai/tokens/{account['id']}/usage?refresh=true")
    assert mock_get.call_args.args[0] == IMAGE_BASE_URL + "/user/subscription"
    assert response.json()["pending_activation"] is False


def test_subscription_errors_do_not_echo_credentials():
    session = Mock()
    session.get.return_value.status_code = 502
    session.get.return_value.text = f"error with Bearer {KEY}"
    info = inquire_novelai_usage(KEY, base_url=TIAOSHU, session=session)
    assert info.error and KEY not in info.model_dump_json()


def test_standard_relay_only_needs_config(monkeypatch, tmp_path):
    registry = RelayRegistry.model_validate({"relays": {
        "sample": {"name": "样例", "base_url": CUSTOM + "/", "token_prefix": "demo_"},
    }})
    monkeypatch.setattr("tags_machine_core.web.services.novelai_tokens.get_registry", lambda: registry)
    monkeypatch.setattr("tags_machine_core.services.novelai_usage.get_registry", lambda: registry)
    store = NovelAITokenStore(tmp_path / "tokens.json", config_token=lambda: None)
    assert store.add("", "demo_123456")["base_url"] == CUSTOM
    assert store.describe()["presets"][-1]["label"] == "样例"
    info = usage(CUSTOM, {"tier": 2, "usage": {"percent": 63}}, key="demo_123456")
    assert info.tier_name == "Scroll" and info.usage_percent == 63


@pytest.mark.parametrize("change", [
    {"token_prefix": "pst-"},
    {"token_prefix": "existing-longer"},
    {"token_prefix": ""},
    {"base_url": CUSTOM + "/"},
    {"base_url": "https://user:pass@example.org"},
    {"usage_adapter": "unknown"},
    {"token": "not-for-config"},
    {"draw_url": "javascript:alert(1)"},
])
def test_invalid_registry_rejected(change):
    with pytest.raises(ValidationError):
        RelayRegistry.model_validate({"relays": {
            "first": {"name": "一", "base_url": CUSTOM, "token_prefix": "existing-"},
            "second": {"name": "二", "base_url": TIAOSHU, "token_prefix": "test-", **change},
        }})


def usage(url, data, key=KEY):
    session = Mock()
    session.get.return_value.status_code = 200
    session.get.return_value.json.return_value = data
    info = inquire_novelai_usage(key, base_url=url + "/", session=session)
    assert info.error is None
    assert session.get.call_args.args[0] == url + "/user/subscription"
    assert key not in info.model_dump_json()
    return info


def test_pending_card_and_disabled_v5():
    data = {
        "tier": 3, "active": True, "pending_activation": True, "activation_days": 30,
        "expiresAt": 1800000000, "anlas": {"total_remaining": 1400},
        "v5": {"allowed": False}, "quota": {"token": KEY},
    }
    info = usage(TIAOSHU, data)
    assert info.active and info.pending_activation and info.activation_days == 30
    assert info.subscription_expires_at is None and info.expires_at is None
    assert info.anlas == 1400 and info.v5_allowed is False
    assert not info.unlimited_v5_eligible
    summary = format_usage_summary(info)
    assert "首次出图起算 30 天" in summary and "未开放" in summary and "已耗尽" not in summary
    custom = usage(CUSTOM, data)
    assert not custom.pending_activation and custom.v5_allowed is None
    assert custom.subscription_expires_at == data["expiresAt"]


def test_activated_card_and_zero_balance():
    info = usage(TIAOSHU, {
        "tier": 3, "active": True, "expiresAt": 1800000000,
        "trainingStepsLeft": {"fixedTrainingStepsLeft": 1200}, "anlas": {"total_remaining": 0},
        "v5": {"allowed": True, "percent": 23.5, "time_until_next_percent": 60},
    })
    assert info.v5_allowed is True and info.unlimited_v5_eligible
    assert info.usage_percent == 23.5 and info.time_until_next_percent == 60
    assert info.anlas == 0 and not info.pending_activation
    assert info.subscription_expires_at == 1800000000


def test_stamina_fallback_and_exact_zero():
    stamina = {"availableImages": 12, "capacityImages": 90, "dailyImages": 5}
    payload = {"relay": {"stamina": stamina}}
    assert usage(TENSHIMOMONE, payload, "skr_test_key").stamina_available == 12
    stamina["availableImagesExact"] = 0
    info = usage(TENSHIMOMONE, payload, "skr_test_key")
    assert info.stamina_available == 0
    assert "0/90" in format_usage_summary(info)
    assert usage(TIAOSHU, payload).stamina_available is None
