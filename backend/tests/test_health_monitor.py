from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

_SCRIPT_PATH = Path(__file__).resolve().parents[2] / "scripts" / "health_monitor.py"
_SPEC = importlib.util.spec_from_file_location("health_monitor", _SCRIPT_PATH)
assert _SPEC and _SPEC.loader
health_monitor = importlib.util.module_from_spec(_SPEC)
sys.modules[_SPEC.name] = health_monitor
_SPEC.loader.exec_module(health_monitor)


def test_redact_masks_secrets():
    raw = "err postgresql+psycopg://u:pw@host/db nvapi-abc123 rnd_xyz987 Bearer secret-tok"
    cleaned = health_monitor.redact(raw)
    assert "pw@host" not in cleaned
    assert "nvapi-abc123" not in cleaned
    assert "rnd_xyz987" not in cleaned
    assert "secret-tok" not in cleaned


def test_build_updated_env_payload_preserves_other_keys():
    items = [
        {"key": "DATABASE_URL", "value": "db"},
        {"key": "LLM_MODEL", "value": "old-model"},
    ]
    updated = health_monitor.build_updated_env_payload(items, "LLM_MODEL", "new-model")
    assert updated == [
        {"key": "DATABASE_URL", "value": "db"},
        {"key": "LLM_MODEL", "value": "new-model"},
    ]


def test_check_llm_auto_switches_when_enabled(monkeypatch):
    calls: list[tuple[str, str]] = []

    def fake_http_json(url, *, method="GET", headers=None, payload=None, timeout=15.0):
        calls.append((method, url))
        if url.endswith("/models"):
            return 200, {}, json.dumps({"data": [{"id": "backup-model-1"}]}), 40
        raise AssertionError(f"Unexpected HTTP call: {method} {url}")

    switched_to: list[str] = []
    monkeypatch.setattr(health_monitor, "http_json", fake_http_json)
    monkeypatch.setattr(
        health_monitor,
        "update_render_llm_model",
        lambda service_id, render_key, new_model: switched_to.append(f"{service_id}:{new_model}"),
    )

    results, switched = health_monitor.check_llm(
        {
            "LLM_BASE_URL": "https://example.com/v1",
            "LLM_API_KEY": "nvapi-test",
            "LLM_MODEL": "retired-model",
            "LLM_FALLBACK_MODELS": "missing-model,backup-model-1",
            "LLM_AUTO_SWITCH": "true",
            "RENDER_API_KEY": "rnd_test",
            "RENDER_SERVICE_ID": "srv-test",
        }
    )
    assert switched is True
    assert switched_to == ["srv-test:backup-model-1"]
    assert any(r.name == "LLM Auto-Switch" and "backup-model-1" in r.detail for r in results)


def test_check_llm_reports_suggestion_without_auto_switch(monkeypatch):
    monkeypatch.setattr(
        health_monitor,
        "http_json",
        lambda url, **_kw: (200, {}, json.dumps({"data": [{"id": "backup-model-2"}]}), 35),
    )
    results, switched = health_monitor.check_llm(
        {
            "LLM_BASE_URL": "https://example.com/v1",
            "LLM_API_KEY": "nvapi-test",
            "LLM_MODEL": "retired-model",
            "LLM_FALLBACK_MODELS": "backup-model-2",
            "LLM_AUTO_SWITCH": "false",
        }
    )
    assert switched is False
    assert any(r.status == "FAIL" and "suggested fallback: backup-model-2" in r.detail for r in results)
