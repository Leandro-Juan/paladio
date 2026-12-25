"""Phase 0 tests: shared persistence lifespan, LLM capability gate, and WorkflowRunService."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest
from langgraph.checkpoint.memory import MemorySaver
from langgraph.store.memory import InMemoryStore

from app.swarm.checkpoint import swarm_persistence_lifespan
from app.swarm.llm_gate import check_llm_agent_capability, reset_capability_cache


@pytest.mark.asyncio
async def test_swarm_persistence_lifespan_memory_mode(monkeypatch):
    monkeypatch.setenv("SWARM_CHECKPOINTER", "memory")
    async with swarm_persistence_lifespan() as (saver, store, is_durable):
        assert isinstance(saver, MemorySaver)
        assert isinstance(store, InMemoryStore)
        assert is_durable is False


@pytest.mark.asyncio
async def test_llm_gate_opt_in_disabled():
    reset_capability_cache()
    cap = await check_llm_agent_capability(require_opt_in=True, opt_in_enabled=False)
    assert cap.available is False
    assert cap.reason == "opt_in_disabled"
    assert cap.features["ai_deep_plan"] is False


@pytest.mark.asyncio
async def test_llm_gate_cloud_provider_with_key():
    reset_capability_cache()
    fake_cfg = MagicMock(
        provider="openai", model="gpt-4o-mini", base_url=None, api_key="sk-test-key"
    )
    with (
        patch(
            "app.swarm.llm_gate.HardwareService.check_memory_safety",
            return_value=(True, "ok"),
        ),
        patch(
            "app.swarm.llm_gate.LLMService.get_fallback_config",
            return_value=fake_cfg,
        ),
    ):
        # Clear cached config so fallback mock is used
        with patch("app.swarm.llm_gate.LLMService._cached_config", None):
            cap = await check_llm_agent_capability()
    assert cap.available is True
    assert cap.provider == "openai"
    assert cap.features["concierge"] is True


@pytest.mark.asyncio
async def test_llm_gate_missing_api_key_degrades_gracefully():
    reset_capability_cache()
    fake_cfg = MagicMock(
        provider="anthropic", model="claude-3-5-sonnet", base_url=None, api_key=""
    )
    with (
        patch(
            "app.swarm.llm_gate.HardwareService.check_memory_safety",
            return_value=(True, "ok"),
        ),
        patch(
            "app.swarm.llm_gate.LLMService.get_fallback_config",
            return_value=fake_cfg,
        ),
        patch("app.swarm.llm_gate.LLMService._cached_config", None),
        patch(
            "app.swarm.llm_gate.LLMService._resolve_provider_credentials",
            return_value=(None, None),
        ),
    ):
        cap = await check_llm_agent_capability()
    assert cap.available is False
    assert cap.reason == "missing_api_key"
