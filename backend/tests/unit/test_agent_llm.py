"""Unit tests for the provider-agnostic AgentLLMClient abstraction (SCHOLARDOCX-0260)."""
from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

import app.services.agent_llm as agent_llm
from app.services.advisor_atlas.analysis import analyze_with_llm
from app.services.agent_llm import (
    AgentLLMClient,
    resolve_advisor_atlas_model,
    resolve_advisor_atlas_vision_model,
)


def _settings(**overrides):
    defaults = {
        "glm_api_key": "",
        "gemini_api_key": "",
        "groq_api_key": "",
        "mistral_api_key": "",
        "glm_base_url": "https://api.z.ai/api/coding/paas/v4/chat/completions",
        "gemini_base_url": "https://generativelanguage.googleapis.com/v1beta",
        "groq_base_url": "https://api.groq.com/openai/v1/chat/completions",
        "mistral_base_url": "https://api.mistral.ai/v1/chat/completions",
        "advisor_atlas_glm_model": "GLM-5.3",
        "advisor_atlas_model": "GLM-5.3",
        "advisor_atlas_vision_model": "GLM-4.6V",
    }
    defaults.update(overrides)
    return SimpleNamespace(**defaults)


def test_resolve_advisor_atlas_model_uses_explicit_provider_model():
    settings = _settings(
        gemini_api_key="gem-key",
        advisor_atlas_model="gemini:gemini-2.5-flash",
    )
    assert resolve_advisor_atlas_model(settings) == ("gemini", "gemini-2.5-flash")


def test_resolve_advisor_atlas_model_falls_back_when_glm_key_missing():
    settings = _settings(
        gemini_api_key="gem-key",
        advisor_atlas_model="GLM-5.3",
    )
    provider, model_name = resolve_advisor_atlas_model(settings)
    assert provider == "gemini"
    assert model_name.startswith("gemini-")


def test_resolve_advisor_atlas_vision_model_picks_configured_provider():
    settings = _settings(
        gemini_api_key="gem-key",
        advisor_atlas_vision_model="GLM-4.6V",
    )
    assert resolve_advisor_atlas_vision_model(settings) == ("gemini", "gemini-2.5-flash")


@pytest.mark.asyncio
async def test_analyze_with_llm_works_with_gemini_without_glm_key():
    calls: list[dict] = []

    class FakeAiService:
        settings = _settings(
            gemini_api_key="gem-key",
            advisor_atlas_model="gemini:gemini-2.5-flash",
        )

        async def chat(self, message, **kwargs):
            calls.append({"message": message, **kwargs})
            return {"mode": "gemini-gemini-2.5-flash", "answer": '{"candidate": {}}'}

    result = await analyze_with_llm(
        FakeAiService(),  # type: ignore[arg-type]
        {"display_name": "Ada Scholar"},
        [{"title": "Profile", "url": "https://example.edu/ada", "content": "ML research."}],
        {"interests": ["machine learning"]},
    )

    assert result == {"candidate": {}}
    assert len(calls) == 1
    assert calls[0]["model"] == "gemini:gemini-2.5-flash"
    assert "max_tokens" not in calls[0]


@pytest.mark.asyncio
async def test_agent_llm_analyze_image_supports_gemini_and_charges(monkeypatch):
    captured: dict = {}

    class FakeResponse:
        def raise_for_status(self):
            return None

        def json(self):
            return {
                "candidates": [{"content": {"parts": [{"text": '{"relevant": true}'}]}}],
                "usageMetadata": {"promptTokenCount": 120, "candidatesTokenCount": 30},
            }

    class FakeAsyncClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def post(self, url, json=None, headers=None):
            captured["url"] = url
            captured["json"] = json
            captured["headers"] = headers
            return FakeResponse()

    monkeypatch.setattr(agent_llm.httpx, "AsyncClient", FakeAsyncClient)

    ai_service = MagicMock()
    ai_service.settings = _settings(
        gemini_api_key="gem-key",
        advisor_atlas_vision_model="gemini:gemini-2.5-flash",
    )
    ai_service._extract_gemini_usage.return_value = {"input_tokens": 120, "output_tokens": 30}
    ai_service._extract_gemini_text.return_value = '{"relevant": true}'
    ai_service.charge_tokens.return_value = {"charged": 7}

    client = AgentLLMClient(ai_service)
    result = await client.analyze_image(
        "data:image/png;base64,iVBORw0KGgo=",
        "Inspect this poster.",
    )

    assert result is not None
    assert result["provider"] == "gemini"
    assert result["model"] == "gemini-2.5-flash"
    assert result["credits_charged"] == 7
    assert "generateContent" in captured["url"]
    ai_service.charge_tokens.assert_called_once_with(
        model_id="gemini-2.5-flash",
        provider="gemini",
        input_tokens=120,
        output_tokens=30,
        source="advisor_atlas_vision",
    )
