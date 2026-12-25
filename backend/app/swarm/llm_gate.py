"""LLM capability gate and graceful degradation helper for LangGraph agents."""

from __future__ import annotations

import logging
import os
import sys
import time
from typing import Any

import httpx
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from app.services.hardware_service import HardwareService
from app.services.llm_service import LLMService, _resolve_ollama_root_url

logger = logging.getLogger(__name__)

_OLLAMA_REACHABLE_CACHE: dict[str, tuple[float, bool]] = {}
_OLLAMA_CACHE_TTL_SECONDS = 30.0


class LLMAgentCapability(BaseModel):
    """Capability descriptor indicating whether opt-in LLM agent workflows can run."""

    available: bool
    provider: str | None = None
    model: str | None = None
    reason: str = ""
    features: dict[str, bool] = {}


def reset_capability_cache() -> None:
    """Clear cached Ollama reachability probes (used by tests and config updates)."""
    _OLLAMA_REACHABLE_CACHE.clear()


async def _probe_ollama_reachable(base_url: str | None) -> bool:
    root = _resolve_ollama_root_url(base_url)
    now = time.monotonic()
    cached = _OLLAMA_REACHABLE_CACHE.get(root)
    if cached and (now - cached[0]) < _OLLAMA_CACHE_TTL_SECONDS:
        return cached[1]
    try:
        async with httpx.AsyncClient(timeout=1.5) as client:
            resp = await client.get(f"{root.rstrip('/')}/api/tags")
            ok = resp.status_code == 200
    except (httpx.HTTPError, OSError, TimeoutError):
        ok = False
    _OLLAMA_REACHABLE_CACHE[root] = (now, ok)
    return ok


def _build_features(available: bool) -> dict[str, bool]:
    return {
        "ai_deep_plan": available,
        "concierge": available,
        "guardian": available,
        "reconciler": available,
    }


async def check_llm_agent_capability(
    session: AsyncSession | None = None,
    *,
    require_opt_in: bool = False,
    opt_in_enabled: bool = True,
    probe_local: bool = True,
) -> LLMAgentCapability:
    """Return whether LLM-backed LangGraph agent workflows are safely runnable.

    Never raises; falls back deterministically to available=False with a reason.
    """
    if require_opt_in and not opt_in_enabled:
        return LLMAgentCapability(
            available=False,
            reason="opt_in_disabled",
            features=_build_features(False),
        )

    try:
        is_safe, mem_msg = HardwareService.check_memory_safety()
        if not is_safe:
            return LLMAgentCapability(
                available=False,
                reason=f"low_memory: {mem_msg}",
                features=_build_features(False),
            )
    except Exception as exc:
        logger.debug("Memory safety check skipped: %s", exc)

    config: Any | None = None
    try:
        if session is not None:
            config = await LLMService.get_config_from_db(session)
        elif LLMService._cached_config is not None:
            config = LLMService._cached_config
        else:
            config = LLMService.get_fallback_config()
    except Exception as exc:
        logger.debug("Could not resolve LLM config for capability check: %s", exc)
        return LLMAgentCapability(
            available=False,
            reason="config_unavailable",
            features=_build_features(False),
        )

    provider = (getattr(config, "provider", None) or "").strip().lower()
    model = (getattr(config, "model", None) or "").strip() or None
    base_url = getattr(config, "base_url", None)
    api_key = getattr(config, "api_key", None)

    if not provider:
        return LLMAgentCapability(
            available=False,
            reason="no_provider_configured",
            features=_build_features(False),
        )

    # Cloud providers require a non-empty API key.
    if provider not in ("ollama", "custom_openai"):
        if not api_key:
            try:
                resolved_key, _ = await LLMService._resolve_provider_credentials(
                    provider=provider, session=session
                )
                api_key = resolved_key
            except Exception:
                api_key = None
        if not api_key:
            return LLMAgentCapability(
                available=False,
                provider=provider,
                model=model,
                reason="missing_api_key",
                features=_build_features(False),
            )
        return LLMAgentCapability(
            available=True,
            provider=provider,
            model=model,
            reason="ok",
            features=_build_features(True),
        )

    # custom_openai requires an explicit base_url.
    if provider == "custom_openai":
        if not base_url:
            return LLMAgentCapability(
                available=False,
                provider=provider,
                model=model,
                reason="missing_base_url",
                features=_build_features(False),
            )
        return LLMAgentCapability(
            available=True,
            provider=provider,
            model=model,
            reason="ok",
            features=_build_features(True),
        )

    # Ollama: avoid blocking offline pytest runs when unconfigured.
    if not probe_local:
        return LLMAgentCapability(
            available=bool(model),
            provider=provider,
            model=model,
            reason="ok" if model else "missing_model",
            features=_build_features(bool(model)),
        )

    if (os.getenv("TESTING") == "1" or "pytest" in sys.modules) and os.getenv(
        "ALLOW_OLLAMA_PROBE_IN_TESTS"
    ) != "1":
        return LLMAgentCapability(
            available=False,
            provider=provider,
            model=model,
            reason="ollama_probe_skipped_in_test",
            features=_build_features(False),
        )

    reachable = await _probe_ollama_reachable(base_url)
    if not reachable:
        return LLMAgentCapability(
            available=False,
            provider=provider,
            model=model,
            reason="ollama_unreachable",
            features=_build_features(False),
        )

    return LLMAgentCapability(
        available=True,
        provider=provider,
        model=model,
        reason="ok",
        features=_build_features(True),
    )
