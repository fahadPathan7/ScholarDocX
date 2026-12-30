"""Provider-agnostic LLM facade for ScholarDocX agents (SCHOLARDOCX-0260).

Advisor Atlas used to hardcode GLM (`glm_api_key`, `advisor_atlas_glm_model`,
`glm_base_url`, `provider="glm"`). This module provides a single abstraction
(`AgentLLMClient`) that routes text completions, tool-calling steps, and
multimodal vision calls across any configured ScholarDocX chat provider
(`glm`, `gemini`, `groq`, `mistral`) while keeping every call behind
`AiService` and `ai_tokens` so the billing contract (`billing-contract.md`)
remains strictly enforced.
"""
from __future__ import annotations

import logging
from typing import Any

import httpx

from app.services.ai import (
    AiService,
    GEMINI_FAST_MODEL,
    GLM_FAST_MODEL,
    GROQ_FAST_MODEL,
    MISTRAL_FAST_MODEL,
    PROVIDER_FAILURE_MODES,
)

logger = logging.getLogger(__name__)

_FALLBACK_ORDER: tuple[tuple[str, str], ...] = (
    ("groq", GROQ_FAST_MODEL),
    ("gemini", GEMINI_FAST_MODEL),
    ("mistral", MISTRAL_FAST_MODEL),
    ("glm", GLM_FAST_MODEL),
)


def _str_setting(settings: Any, attr: str) -> str:
    value = getattr(settings, attr, None)
    return value.strip() if isinstance(value, str) else ""


def _safe_provider_configured(settings: Any, provider: str) -> bool:
    helper = AiService(settings)
    try:
        return bool(helper._provider_configured(provider))
    except AttributeError:
        return False

# Vision-capable default models when a provider is used without an explicit
# vision model override.
DEFAULT_VISION_MODELS: dict[str, str] = {
    "glm": "GLM-4.6V",
    "gemini": "gemini-3.5-flash-lite",
    "mistral": "pixtral-12b-2409",
    "groq": "meta-llama/llama-4-scout-17b-16e-instruct",
}


def resolve_agent_model(
    settings: Any,
    preferred_model: str | None = None,
    *,
    allow_provider_fallback: bool = True,
) -> tuple[str, str]:
    """Resolve `(provider, model_name)` for an agent call.

    Accepts ``"provider:model"`` or bare model names (e.g. ``"GLM-5.3"``,
    ``"gemini-2.5-flash"``, ``"llama-3.3-70b-versatile"``). When
    ``allow_provider_fallback`` is True and the preferred model's provider has
    no API key configured, falls back to the first configured chat provider via
    ``AiService._default_fast_model()`` so agents keep working on any key.
    """
    spec = preferred_model.strip() if isinstance(preferred_model, str) else ""
    if spec:
        provider, model_name = AiService._parse_model_choice(spec)
        if _safe_provider_configured(settings, provider) or not allow_provider_fallback:
            return provider, model_name

    if allow_provider_fallback:
        for provider, fast_model in _FALLBACK_ORDER:
            if _safe_provider_configured(settings, provider):
                return provider, fast_model

    if spec:
        return AiService._parse_model_choice(spec)
    return "glm", _str_setting(settings, "advisor_atlas_glm_model") or "GLM-5.3"


def resolve_advisor_atlas_model(settings: Any) -> tuple[str, str]:
    """Return `(provider, model_name)` for Advisor Atlas text analysis."""
    preferred = (
        _str_setting(settings, "advisor_atlas_model")
        or _str_setting(settings, "advisor_atlas_glm_model")
        or "GLM-5.3"
    )
    return resolve_agent_model(settings, preferred, allow_provider_fallback=True)


def resolve_advisor_atlas_vision_model(settings: Any) -> tuple[str, str]:
    """Return `(provider, model_name)` for Advisor Atlas visual inspection."""
    preferred = _str_setting(settings, "advisor_atlas_vision_model")
    if preferred:
        provider, model_name = AiService._parse_model_choice(preferred)
        if _safe_provider_configured(settings, provider):
            return provider, model_name
    for provider, default_model in DEFAULT_VISION_MODELS.items():
        if _safe_provider_configured(settings, provider):
            return provider, default_model
    if preferred:
        return AiService._parse_model_choice(preferred)
    return "glm", DEFAULT_VISION_MODELS["glm"]


def format_model_spec(provider: str, model_name: str) -> str:
    return f"{provider}:{model_name}"


def _parse_data_url(data_url: str) -> tuple[str, str] | None:
    """Split ``data:<mime>;base64,<payload>`` into ``(mime_type, base64_data)``."""
    if not data_url or not data_url.startswith("data:") or ";base64," not in data_url:
        return None
    header, b64_data = data_url.split(";base64,", 1)
    mime_type = header[5:].strip() or "image/png"
    return mime_type, b64_data


class AgentLLMClient:
    """Provider-agnostic LLM client backed by ``AiService``.

    Every external call is billed through ``ai_service`` (never optional).
    """

    def __init__(
        self,
        ai_service: AiService,
        *,
        default_model: str | None = None,
        vision_model: str | None = None,
    ) -> None:
        self.ai_service = ai_service
        self.default_model = default_model
        self.vision_model = vision_model

    @property
    def settings(self) -> Any:
        return self.ai_service.settings

    def resolve_model(self, model: str | None = None) -> tuple[str, str]:
        spec = model or self.default_model
        return resolve_agent_model(self.settings, spec, allow_provider_fallback=True)

    def resolve_vision_model(self, model: str | None = None) -> tuple[str, str]:
        if model:
            return resolve_agent_model(self.settings, model, allow_provider_fallback=True)
        if self.vision_model:
            return resolve_agent_model(self.settings, self.vision_model, allow_provider_fallback=True)
        return resolve_advisor_atlas_vision_model(self.settings)

    def is_configured(self, model: str | None = None) -> bool:
        provider, _ = self.resolve_model(model)
        return _safe_provider_configured(self.settings, provider)

    def is_vision_configured(self, model: str | None = None) -> bool:
        provider, _ = self.resolve_vision_model(model)
        return _safe_provider_configured(self.settings, provider)

    async def complete(
        self,
        prompt: str,
        *,
        system_prompt: str,
        model: str | None = None,
        max_tokens: int | None = None,
        request_label: str = "agent_completion",
        enforce_model_active: bool = False,
        allow_cross_provider_fallback: bool = True,
    ) -> dict[str, Any]:
        """Run a billed text completion on any configured provider.

        When ``allow_cross_provider_fallback`` is True and the primary provider
        returns a transport/provider failure, automatically tries the remaining
        configured chat providers sequentially so Advisor Atlas does not degrade
        to 0 AI analyses when one upstream provider times out or errors.
        """
        failed_providers: set[str] = getattr(self.ai_service, "_agent_failed_providers", None)
        if failed_providers is None:
            failed_providers = set()
            try:
                setattr(self.ai_service, "_agent_failed_providers", failed_providers)
            except AttributeError:
                pass

        primary_provider, primary_model = self.resolve_model(model)
        attempts: list[tuple[str, str]] = []
        if primary_provider not in failed_providers:
            attempts.append((primary_provider, primary_model))
        if allow_cross_provider_fallback:
            for fb_provider, fb_model in _FALLBACK_ORDER:
                if (
                    fb_provider != primary_provider
                    and fb_provider not in failed_providers
                    and _safe_provider_configured(self.settings, fb_provider)
                ):
                    attempts.append((fb_provider, fb_model))
        if not attempts:
            attempts.append((primary_provider, primary_model))

        last_response: dict[str, Any] = {"mode": "local-fallback", "answer": ""}
        for provider, model_name in attempts:
            kwargs: dict[str, Any] = {
                "model": format_model_spec(provider, model_name),
                "override_system_prompt": system_prompt,
                "request_label": request_label,
                "enforce_model_active": enforce_model_active,
            }
            if max_tokens is not None:
                kwargs["max_tokens"] = max_tokens
            response = await self.ai_service.chat(prompt, **kwargs)
            last_response = response
            if response.get("mode") not in PROVIDER_FAILURE_MODES:
                return response
            failed_providers.add(provider)
            logger.warning(
                "AgentLLMClient %s:%s returned %s for %s; skipping %s for rest of run",
                provider,
                model_name,
                response.get("mode"),
                request_label,
                provider,
            )
        return last_response

    async def complete_with_tools(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        *,
        model: str | None = None,
        max_tokens: int = 1500,
        request_label: str = "agent_step",
    ) -> dict[str, Any]:
        """Run a billed tool-calling completion on any configured provider."""
        resolved_spec: str | None = None
        if model or self.default_model:
            provider, model_name = self.resolve_model(model)
            resolved_spec = format_model_spec(provider, model_name)
        return await self.ai_service.chat_with_tools(
            messages,
            tools,
            model=resolved_spec,
            max_tokens=max_tokens,
            request_label=request_label,
        )

    async def analyze_image(
        self,
        data_url: str,
        prompt: str,
        *,
        model: str | None = None,
        request_label: str = "advisor_atlas_vision",
    ) -> dict[str, Any] | None:
        """Inspect a validated data-URL image using any configured vision provider.

        Charges tokens via ``ai_service.charge_tokens`` immediately after the
        HTTP response and before parsing, matching the billing contract.
        Returns ``{"answer", "provider", "model", "credits_charged"}`` or ``None``
        on missing configuration or transport error.
        """
        provider, model_name = self.resolve_vision_model(model)
        if not _safe_provider_configured(self.settings, provider):
            return None

        settings = self.settings
        try:
            async with httpx.AsyncClient(timeout=90) as client:
                if provider == "gemini":
                    parsed = _parse_data_url(data_url)
                    if parsed is None:
                        return None
                    mime_type, b64_data = parsed
                    url = f"{settings.gemini_base_url.rstrip('/')}/models/{model_name}:generateContent"
                    payload = {
                        "contents": [
                            {
                                "role": "user",
                                "parts": [
                                    {"inline_data": {"mime_type": mime_type, "data": b64_data}},
                                    {"text": prompt},
                                ],
                            }
                        ],
                        "generationConfig": {"temperature": 0.1},
                    }
                    response = await client.post(
                        url,
                        json=payload,
                        headers={
                            "x-goog-api-key": settings.gemini_api_key,
                            "Content-Type": "application/json",
                        },
                    )
                    response.raise_for_status()
                    data = response.json()
                    parser = AiService(settings)
                    usage_meta = parser._extract_gemini_usage(data)
                    answer = parser._extract_gemini_text(data)
                else:
                    if provider == "groq":
                        url, api_key = settings.groq_base_url, settings.groq_api_key
                    elif provider == "mistral":
                        url, api_key = settings.mistral_base_url, settings.mistral_api_key
                    else:
                        url, api_key = settings.glm_base_url, settings.glm_api_key
                    payload = {
                        "model": model_name,
                        "messages": [
                            {
                                "role": "user",
                                "content": [
                                    {"type": "image_url", "image_url": {"url": data_url}},
                                    {"type": "text", "text": prompt},
                                ],
                            }
                        ],
                        "temperature": 0.1,
                    }
                    if provider == "glm":
                        payload["thinking"] = {"type": "enabled"}
                    response = await client.post(
                        url,
                        json=payload,
                        headers={
                            "Authorization": f"Bearer {api_key}",
                            "Content-Type": "application/json",
                        },
                    )
                    response.raise_for_status()
                    data = response.json()
                    usage_meta = AiService(settings)._extract_openai_usage(data)
                    answer = (
                        data.get("choices", [{}])[0]
                        .get("message", {})
                        .get("content", "")
                    )
        except (httpx.HTTPError, ValueError) as exc:
            logger.info("Vision request to %s:%s failed: %s", provider, model_name, exc)
            return None

        charge_result = self.ai_service.charge_tokens(
            model_id=model_name,
            provider=provider,
            input_tokens=usage_meta.get("input_tokens", 0),
            output_tokens=usage_meta.get("output_tokens", 0),
            source=request_label,
        )
        credits_charged = int(charge_result.get("charged", 0)) if charge_result is not None else 0
        return {
            "answer": answer,
            "provider": provider,
            "model": model_name,
            "credits_charged": credits_charged,
        }


__all__ = [
    "AgentLLMClient",
    "DEFAULT_VISION_MODELS",
    "PROVIDER_FAILURE_MODES",
    "format_model_spec",
    "resolve_advisor_atlas_model",
    "resolve_advisor_atlas_vision_model",
    "resolve_agent_model",
]
