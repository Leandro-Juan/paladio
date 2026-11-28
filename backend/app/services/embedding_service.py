import asyncio
import logging
import os
import time
from typing import Any, Dict, List, Optional, Tuple

import httpx
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.interfaces.embedding_provider import IEmbeddingProvider
from app.infrastructure.providers.onnx_embedding_provider import (
    DEFAULT_ONNX_MODEL,
    OnnxEmbeddingProvider,
)
from app.infrastructure.providers.remote_embedding_provider import (
    RemoteEmbeddingProvider,
)
from app.services.llm_service import (
    _dedupe_preserve_order,
    _get_env_api_key,
    _is_masked_key,
    _resolve_ollama_root_url,
    mask_api_key,
    resolve_ollama_base_url,
)

logger = logging.getLogger(__name__)

EMBEDDING_CONFIG_KEY = "embedding_config"
REQUIRED_EMBEDDING_DIMENSION = 768

SUPPORTED_EMBEDDING_PROVIDERS: Dict[str, Dict[str, Any]] = {
    "onnx": {
        "name": "Shipped ONNX (Local CPU)",
        "default_base_url": None,
        "requires_key": False,
        "is_builtin": True,
        "recommended_models": [
            DEFAULT_ONNX_MODEL,
            "BAAI/bge-base-en-v1.5",
        ],
        "default_model": DEFAULT_ONNX_MODEL,
    },
    "openai": {
        "name": "OpenAI",
        "default_base_url": "https://api.openai.com/v1",
        "requires_key": True,
        "is_builtin": False,
        "recommended_models": [
            "text-embedding-3-small",
            "text-embedding-3-large",
        ],
        "default_model": "text-embedding-3-small",
    },
    "google": {
        "name": "Google Gemini",
        "default_base_url": "https://generativelanguage.googleapis.com",
        "requires_key": True,
        "is_builtin": False,
        "recommended_models": [
            "gemini-embedding-001",
            "text-embedding-004",
        ],
        "default_model": "gemini-embedding-001",
    },
    "ollama": {
        "name": "Ollama (Local)",
        "default_base_url": "http://localhost:11434/v1",
        "requires_key": False,
        "is_builtin": False,
        "recommended_models": [
            "nomic-embed-text",
            "nomic-embed-text:latest",
            "bge-base-en-v1.5",
            "snowflake-arctic-embed:137m",
        ],
        "default_model": "nomic-embed-text",
    },
    "openrouter": {
        "name": "OpenRouter",
        "default_base_url": "https://openrouter.ai/api/v1",
        "requires_key": True,
        "is_builtin": False,
        "recommended_models": [
            "openai/text-embedding-3-small",
            "google/gemini-embedding-001",
        ],
        "default_model": "openai/text-embedding-3-small",
    },
    "together": {
        "name": "Together AI",
        "default_base_url": "https://api.together.xyz/v1",
        "requires_key": True,
        "is_builtin": False,
        "recommended_models": [
            "BAAI/bge-base-en-v1.5",
            "togethercomputer/m2-bert-80M-8k-retrieval",
        ],
        "default_model": "BAAI/bge-base-en-v1.5",
    },
    "custom_openai": {
        "name": "Custom OpenAI Compatible / vLLM / TEI / LocalAI",
        "default_base_url": "http://localhost:8000/v1",
        "requires_key": False,
        "is_builtin": False,
        "recommended_models": [
            "default",
            "BAAI/bge-base-en-v1.5",
            "nomic-embed-text-v1.5",
        ],
        "default_model": "default",
    },
}


class EmbeddingConfig(BaseModel):
    provider: str = "onnx"
    model: str = DEFAULT_ONNX_MODEL
    api_key: Optional[str] = None
    base_url: Optional[str] = None


def _get_embedding_env_api_key(provider: str) -> Optional[str]:
    specific = os.getenv("EMBEDDING_API_KEY", "").strip()
    if specific:
        return specific
    return _get_env_api_key(provider)


class EmbeddingService:
    """
    Central service for multi-provider embedding engine resolution and configuration.

    Behavior Invariant:
    - Default is the shipped in-process CPU ONNX engine (nomic-ai/nomic-embed-text-v1.5-Q, 768D).
    - Users/admins can optionally configure an external embedding engine via Settings
      (OpenAI, Google Gemini, Ollama, OpenRouter, Together AI, or Custom OpenAI-compatible).
    - All providers produce L2-normalized 768D vectors compatible with Paladio's pgvector schema.
    """

    _cached_config: Optional[EmbeddingConfig] = None

    @classmethod
    def _invalidate_downstream_caches(cls) -> None:
        """Clears cached anchor vectors and provider instances when embedding engine changes."""
        try:
            from app.engine.nlp.intent_extractor import PromptIntentExtractor

            PromptIntentExtractor.clear_embedding_cache()
        except Exception:
            pass
        try:
            from app.application.taste.taste_service import TasteService

            TasteService.clear_embedding_cache()
        except Exception:
            pass
        try:
            from app.api import system as system_api

            system_api.clear_taste_anchors_cache()
        except Exception:
            pass

    @classmethod
    def get_default_onnx_config(
        cls, model_name: Optional[str] = None
    ) -> EmbeddingConfig:
        model = model_name or os.getenv("FASTEMBED_MODEL") or DEFAULT_ONNX_MODEL
        return EmbeddingConfig(
            provider="onnx",
            model=model,
            api_key=None,
            base_url=None,
        )

    @classmethod
    def get_fallback_config(cls) -> EmbeddingConfig:
        """
        Derive embedding configuration from explicit EMBEDDING_* environment variables,
        or default to the shipped local ONNX engine.
        """
        provider = os.getenv("EMBEDDING_PROVIDER", "").lower().strip()
        model = os.getenv("EMBEDDING_MODEL", "").strip()
        api_key = os.getenv("EMBEDDING_API_KEY", "").strip()
        base_url = os.getenv("EMBEDDING_BASE_URL", "").strip()

        if not provider or provider == "onnx":
            return cls.get_default_onnx_config(model_name=model or None)

        if provider not in SUPPORTED_EMBEDDING_PROVIDERS:
            provider = "custom_openai" if base_url else "onnx"
            if provider == "onnx":
                return cls.get_default_onnx_config()

        meta = SUPPORTED_EMBEDDING_PROVIDERS[provider]
        if not api_key:
            api_key = _get_env_api_key(provider) or ""

        if meta.get("requires_key", False) and not api_key:
            return cls.get_default_onnx_config()

        effective_model = model or meta.get("default_model", DEFAULT_ONNX_MODEL)
        if provider == "ollama":
            effective_base_url: Optional[str] = resolve_ollama_base_url(
                base_url or None
            )
        else:
            effective_base_url = base_url or meta.get("default_base_url")

        return EmbeddingConfig(
            provider=provider,
            model=effective_model,
            api_key=api_key or None,
            base_url=effective_base_url or None,
        )

    @classmethod
    async def get_config_from_db(cls, session: AsyncSession) -> EmbeddingConfig:
        """Fetch active embedding configuration from system_config table or return default ONNX."""
        from app.db.models import SystemConfigModel

        stmt = select(SystemConfigModel).where(
            SystemConfigModel.key == EMBEDDING_CONFIG_KEY
        )
        result = await session.execute(stmt)
        record = result.scalar_one_or_none()

        if record is None or not record.value:
            fallback = cls.get_fallback_config()
            cls._cached_config = fallback
            return fallback

        val = record.value
        provider = str(val.get("provider", "onnx")).lower().strip()
        if provider not in SUPPORTED_EMBEDDING_PROVIDERS:
            onnx_cfg = cls.get_default_onnx_config()
            cls._cached_config = onnx_cfg
            return onnx_cfg

        if provider == "onnx":
            onnx_cfg = cls.get_default_onnx_config(model_name=val.get("model") or None)
            cls._cached_config = onnx_cfg
            return onnx_cfg

        meta = SUPPORTED_EMBEDDING_PROVIDERS[provider]
        provider_keys = val.get("provider_keys") or {}
        provider_base_urls = val.get("provider_base_urls") or {}
        provider_models = val.get("provider_models") or {}

        api_key = (
            val.get("api_key")
            or provider_keys.get(provider)
            or _get_embedding_env_api_key(provider)
        )
        model = (
            val.get("model")
            or provider_models.get(provider)
            or meta.get("default_model", DEFAULT_ONNX_MODEL)
        )
        base_url = (
            val.get("base_url")
            or provider_base_urls.get(provider)
            or meta.get("default_base_url")
        )

        if meta.get("requires_key", False) and not api_key:
            onnx_cfg = cls.get_default_onnx_config()
            cls._cached_config = onnx_cfg
            return onnx_cfg

        if provider == "ollama":
            base_url = resolve_ollama_base_url(base_url)

        config = EmbeddingConfig(
            provider=provider,
            model=model,
            api_key=api_key,
            base_url=base_url,
        )
        cls._cached_config = config
        return config

    @classmethod
    async def save_config(
        cls,
        session: AsyncSession,
        provider: str,
        model: str,
        api_key: Optional[str] = None,
        base_url: Optional[str] = None,
    ) -> EmbeddingConfig:
        """Update and persist active embedding configuration in PostgreSQL."""
        from app.db.models import SystemConfigModel

        clean_provider = provider.lower().strip()
        if clean_provider not in SUPPORTED_EMBEDDING_PROVIDERS:
            raise ValueError(f"Unsupported embedding provider '{provider}'.")

        clean_model = model.strip()
        if not clean_model:
            raise ValueError("Embedding model identifier cannot be empty.")

        provider_meta = SUPPORTED_EMBEDDING_PROVIDERS[clean_provider]

        stmt = select(SystemConfigModel).where(
            SystemConfigModel.key == EMBEDDING_CONFIG_KEY
        )
        result = await session.execute(stmt)
        record = result.scalar_one_or_none()

        val: Dict[str, Any] = dict(record.value) if record and record.value else {}
        provider_keys: Dict[str, str] = dict(val.get("provider_keys", {}))
        provider_base_urls: Dict[str, str] = dict(val.get("provider_base_urls", {}))
        provider_models: Dict[str, str] = dict(val.get("provider_models", {}))

        if clean_provider == "onnx":
            provider_models["onnx"] = clean_model
            persisted_config = EmbeddingConfig(
                provider="onnx",
                model=clean_model,
                api_key=None,
                base_url=None,
            )
            data = persisted_config.model_dump(mode="json")
            data["provider_keys"] = provider_keys
            data["provider_base_urls"] = provider_base_urls
            data["provider_models"] = provider_models

            if record is None:
                record = SystemConfigModel(key=EMBEDDING_CONFIG_KEY, value=data)
                session.add(record)
            else:
                record.value = data
            await session.commit()
            await session.refresh(record)
            cls._cached_config = persisted_config
            cls._invalidate_downstream_caches()
            return persisted_config

        existing_key = (
            val.get("api_key") if val.get("provider") == clean_provider else None
        )
        explicit_key = None if _is_masked_key(api_key) else api_key.strip()  # type: ignore[union-attr]
        db_key = explicit_key or provider_keys.get(clean_provider) or existing_key
        final_key = db_key or _get_embedding_env_api_key(clean_provider)

        if provider_meta.get("requires_key", True) and not final_key:
            raise ValueError(
                f"API key is required for {provider_meta.get('name', clean_provider)}."
            )

        if db_key:
            provider_keys[clean_provider] = db_key

        if base_url is not None:
            stripped_url = base_url.strip()
            if stripped_url:
                if clean_provider == "ollama":
                    effective_base_url: Optional[str] = resolve_ollama_base_url(
                        stripped_url
                    )
                else:
                    effective_base_url = stripped_url
                provider_base_urls[clean_provider] = effective_base_url
            else:
                provider_base_urls.pop(clean_provider, None)
                effective_base_url = (
                    resolve_ollama_base_url(None)
                    if clean_provider == "ollama"
                    else provider_meta.get("default_base_url")
                )
        else:
            saved_url = provider_base_urls.get(clean_provider)
            if clean_provider == "ollama":
                effective_base_url = resolve_ollama_base_url(saved_url)
            else:
                effective_base_url = saved_url or provider_meta.get("default_base_url")

        provider_models[clean_provider] = clean_model

        persisted_config = EmbeddingConfig(
            provider=clean_provider,
            model=clean_model,
            api_key=db_key or None,
            base_url=effective_base_url or None,
        )
        data = persisted_config.model_dump(mode="json")
        data["provider_keys"] = provider_keys
        data["provider_base_urls"] = provider_base_urls
        data["provider_models"] = provider_models

        if record is None:
            record = SystemConfigModel(key=EMBEDDING_CONFIG_KEY, value=data)
            session.add(record)
        else:
            record.value = data

        await session.commit()
        await session.refresh(record)

        effective_config = EmbeddingConfig(
            provider=clean_provider,
            model=clean_model,
            api_key=final_key or None,
            base_url=effective_base_url or None,
        )
        cls._cached_config = effective_config
        cls._invalidate_downstream_caches()
        return effective_config

    @classmethod
    async def delete_provider_credentials(
        cls,
        session: AsyncSession,
        provider: str,
    ) -> EmbeddingConfig:
        """Remove stored credentials, base URL, and saved model for an embedding provider."""
        from app.db.models import SystemConfigModel

        clean_provider = provider.lower().strip()
        if clean_provider not in SUPPORTED_EMBEDDING_PROVIDERS:
            raise ValueError(f"Unsupported embedding provider '{provider}'.")

        stmt = select(SystemConfigModel).where(
            SystemConfigModel.key == EMBEDDING_CONFIG_KEY
        )
        result = await session.execute(stmt)
        record = result.scalar_one_or_none()

        if record is None or not record.value:
            return await cls.get_config_from_db(session)

        val: Dict[str, Any] = dict(record.value)
        provider_keys: Dict[str, str] = dict(val.get("provider_keys", {}))
        provider_base_urls: Dict[str, str] = dict(val.get("provider_base_urls", {}))
        provider_models: Dict[str, str] = dict(val.get("provider_models", {}))

        provider_keys.pop(clean_provider, None)
        provider_base_urls.pop(clean_provider, None)
        provider_models.pop(clean_provider, None)

        active_provider = str(val.get("provider", "onnx")).lower().strip()
        if active_provider == clean_provider:
            fallback = cls.get_default_onnx_config()
            val.update(fallback.model_dump(mode="json"))

        val["provider_keys"] = provider_keys
        val["provider_base_urls"] = provider_base_urls
        val["provider_models"] = provider_models
        record.value = val

        await session.commit()
        await session.refresh(record)
        cfg = await cls.get_config_from_db(session)
        cls._invalidate_downstream_caches()
        return cfg

    @classmethod
    async def get_configured_providers(
        cls, session: AsyncSession
    ) -> Dict[str, Dict[str, Any]]:
        """Return map of configured/ready embedding providers and their available models."""
        from app.db.models import SystemConfigModel

        stmt = select(SystemConfigModel).where(
            SystemConfigModel.key == EMBEDDING_CONFIG_KEY
        )
        result = await session.execute(stmt)
        record = result.scalar_one_or_none()

        db_provider_keys: Dict[str, str] = {}
        provider_base_urls: Dict[str, str] = {}
        provider_models: Dict[str, str] = {}
        active_provider = "onnx"
        active_model = DEFAULT_ONNX_MODEL
        active_base_url: Optional[str] = None

        if record and record.value:
            val = record.value
            active_provider = str(val.get("provider", "onnx")).lower().strip()
            active_model = val.get("model", DEFAULT_ONNX_MODEL)
            active_base_url = val.get("base_url")
            db_provider_keys = dict(val.get("provider_keys", {}))
            provider_base_urls = dict(val.get("provider_base_urls", {}))
            provider_models = dict(val.get("provider_models", {}))
            if val.get("provider") and val.get("api_key"):
                db_provider_keys[active_provider] = val["api_key"]
            if val.get("provider") and active_base_url:
                provider_base_urls[active_provider] = active_base_url

        provider_keys: Dict[str, str] = dict(db_provider_keys)
        for prov_key in SUPPORTED_EMBEDDING_PROVIDERS:
            if prov_key == "onnx":
                continue
            env_key = _get_env_api_key(prov_key)
            if env_key and prov_key not in provider_keys:
                provider_keys[prov_key] = env_key

        # Probe Ollama for installed embedding models
        ollama_reachable = False
        ollama_installed_models: list[str] = []
        ollama_custom_url = provider_base_urls.get("ollama") or (
            active_base_url if active_provider == "ollama" else None
        )
        ollama_root_url = _resolve_ollama_root_url(ollama_custom_url)
        ollama_headers: Dict[str, str] = {}
        if provider_keys.get("ollama"):
            ollama_headers["Authorization"] = f"Bearer {provider_keys['ollama']}"
        try:
            async with httpx.AsyncClient(timeout=1.5) as client:
                resp = await client.get(
                    f"{ollama_root_url}/api/tags", headers=ollama_headers
                )
                if resp.status_code == 200:
                    data = resp.json()
                    ollama_reachable = True
                    all_names = [
                        str(m.get("name"))
                        for m in data.get("models", [])
                        if isinstance(m, dict) and m.get("name")
                    ]
                    embed_first = [
                        n
                        for n in all_names
                        if any(
                            tok in n.lower()
                            for tok in ("embed", "bge", "arctic", "minilm", "gte", "e5")
                        )
                    ]
                    ollama_installed_models = embed_first or all_names
        except Exception:
            ollama_reachable = False

        result_map: Dict[str, Dict[str, Any]] = {}
        for prov_key, meta in SUPPORTED_EMBEDDING_PROVIDERS.items():
            is_active = prov_key == active_provider
            has_key = bool(provider_keys.get(prov_key))
            has_saved_key = bool(db_provider_keys.get(prov_key))

            if prov_key == "onnx":
                is_configured = True
            elif prov_key == "ollama":
                is_configured = (
                    ollama_reachable
                    or is_active
                    or has_key
                    or bool(provider_base_urls.get("ollama"))
                    or bool(provider_models.get("ollama"))
                )
            elif prov_key == "custom_openai":
                is_configured = bool(
                    has_key
                    or provider_base_urls.get("custom_openai")
                    or provider_models.get("custom_openai")
                    or is_active
                )
            else:
                is_configured = has_key or is_active

            if is_configured:
                raw_key = provider_keys.get(prov_key)
                saved_model = (
                    active_model if is_active else provider_models.get(prov_key)
                )
                base_models = (
                    list(ollama_installed_models)
                    if prov_key == "ollama" and ollama_installed_models
                    else list(meta.get("recommended_models", []))
                )
                models_to_use = (
                    [saved_model, *[m for m in base_models if m != saved_model]]
                    if saved_model
                    else base_models
                )
                resolved_base_url = (
                    resolve_ollama_base_url(provider_base_urls.get("ollama"))
                    if prov_key == "ollama"
                    else (
                        provider_base_urls.get(prov_key) or meta.get("default_base_url")
                    )
                )

                result_map[prov_key] = {
                    "provider": prov_key,
                    "name": meta.get("name", prov_key),
                    "is_active": is_active,
                    "active_model": saved_model
                    or (
                        models_to_use[0] if models_to_use else meta.get("default_model")
                    ),
                    "available_models": models_to_use,
                    "masked_key": mask_api_key(raw_key) if raw_key else None,
                    "has_saved_key": has_saved_key,
                    "base_url": resolved_base_url,
                    "requires_key": meta.get("requires_key", True),
                }

        return result_map

    @classmethod
    def create_provider(cls, config: EmbeddingConfig) -> IEmbeddingProvider:
        """Instantiate an IEmbeddingProvider for the given EmbeddingConfig."""
        provider = config.provider.lower().strip()
        model_name = config.model.strip() or DEFAULT_ONNX_MODEL

        if provider == "onnx":
            return OnnxEmbeddingProvider(model=model_name)

        meta = SUPPORTED_EMBEDDING_PROVIDERS.get(provider, {})
        base_url = config.base_url or meta.get("default_base_url")
        if provider == "ollama":
            base_url = resolve_ollama_base_url(base_url)

        if meta.get("requires_key", True) and not config.api_key:
            raise ValueError(
                f"API key is required for embedding provider '{meta.get('name', provider)}'."
            )
        if provider != "ollama" and not base_url:
            raise ValueError(
                f"Base URL is required for embedding provider '{provider}'."
            )

        return RemoteEmbeddingProvider(
            provider=provider,
            model=model_name,
            api_key=config.api_key,
            base_url=base_url,
            dimension=REQUIRED_EMBEDDING_DIMENSION,
        )

    @classmethod
    def get_provider(
        cls, config: Optional[EmbeddingConfig] = None
    ) -> IEmbeddingProvider:
        """Synchronously resolves the active IEmbeddingProvider."""
        active_config = config or cls._cached_config or cls.get_fallback_config()
        meta = SUPPORTED_EMBEDDING_PROVIDERS.get(active_config.provider, {})
        if meta.get("requires_key", False) and not active_config.api_key:
            active_config = cls.get_default_onnx_config()
        return cls.create_provider(active_config)

    @classmethod
    async def get_provider_async(
        cls, session: Optional[AsyncSession] = None
    ) -> IEmbeddingProvider:
        """Asynchronously resolves the active IEmbeddingProvider, refreshing from DB if session is provided."""
        if session is not None:
            config = await cls.get_config_from_db(session)
        else:
            config = cls._cached_config or cls.get_fallback_config()

        meta = SUPPORTED_EMBEDDING_PROVIDERS.get(config.provider, {})
        if meta.get("requires_key", False) and not config.api_key:
            config = cls.get_default_onnx_config()
        return cls.create_provider(config)

    @classmethod
    async def _resolve_provider_credentials(
        cls,
        provider: str,
        api_key: Optional[str] = None,
        base_url: Optional[str] = None,
        session: Optional[AsyncSession] = None,
    ) -> Tuple[Optional[str], Optional[str]]:
        """Resolve effective API key and base URL without leaking stored keys to untrusted URLs."""
        clean_provider = provider.lower().strip()
        meta = SUPPORTED_EMBEDDING_PROVIDERS.get(clean_provider, {})

        if clean_provider == "onnx":
            return None, None

        effective_key = (
            api_key.strip()
            if isinstance(api_key, str) and not _is_masked_key(api_key)
            else None
        )
        explicit_key = effective_key is not None
        explicit_base_url = (
            base_url.strip() if isinstance(base_url, str) and base_url.strip() else None
        )
        effective_base_url = explicit_base_url

        db_val: Dict[str, Any] = {}
        if session is not None and (not effective_key or not effective_base_url):
            from app.db.models import SystemConfigModel

            stmt = select(SystemConfigModel).where(
                SystemConfigModel.key == EMBEDDING_CONFIG_KEY
            )
            result = await session.execute(stmt)
            record = result.scalar_one_or_none()
            if record and record.value:
                db_val = dict(record.value)

        provider_base_urls = db_val.get("provider_base_urls") or {}
        active_db_prov = str(db_val.get("provider", "")).lower().strip()
        saved_base_url = (
            provider_base_urls.get(clean_provider)
            or (db_val.get("base_url") if active_db_prov == clean_provider else None)
            or (
                cls._cached_config.base_url
                if cls._cached_config
                and cls._cached_config.provider.lower().strip() == clean_provider
                else None
            )
        )

        if not effective_base_url:
            effective_base_url = saved_base_url or meta.get("default_base_url")

        if clean_provider == "ollama":
            effective_base_url = resolve_ollama_base_url(effective_base_url)

        allow_stored_key = True
        if explicit_base_url and not explicit_key:
            norm_requested = (effective_base_url or "").rstrip("/")
            known_urls = {
                str(u).strip().rstrip("/")
                for u in (saved_base_url, meta.get("default_base_url"))
                if u and str(u).strip()
            }
            if clean_provider == "ollama":
                known_urls = {
                    resolve_ollama_base_url(u).rstrip("/") for u in known_urls
                }
            if norm_requested not in known_urls:
                allow_stored_key = False

        if not effective_key and allow_stored_key:
            provider_keys = db_val.get("provider_keys") or {}
            effective_key = (
                provider_keys.get(clean_provider)
                or (db_val.get("api_key") if active_db_prov == clean_provider else None)
                or (
                    cls._cached_config.api_key
                    if cls._cached_config
                    and cls._cached_config.provider.lower().strip() == clean_provider
                    else None
                )
                or _get_embedding_env_api_key(clean_provider)
            )
        elif (
            not effective_key
            and not allow_stored_key
            and meta.get("requires_key", True)
        ):
            raise ValueError(
                "Explicit API key is required when querying a custom base URL."
            )

        return effective_key, effective_base_url

    @classmethod
    async def test_connection(
        cls,
        provider: str,
        model: str,
        api_key: Optional[str] = None,
        base_url: Optional[str] = None,
        session: Optional[AsyncSession] = None,
    ) -> Dict[str, Any]:
        """Generate a test 768D embedding vector and verify dimension and latency."""
        clean_provider = provider.lower().strip()
        clean_model = model.strip()
        start_time = time.time()

        if clean_provider not in SUPPORTED_EMBEDDING_PROVIDERS:
            return {
                "success": False,
                "latency_ms": 0,
                "error": f"Unsupported embedding provider '{provider}'.",
                "provider": provider,
                "model": model,
            }
        if not clean_model:
            return {
                "success": False,
                "latency_ms": 0,
                "error": "Embedding model identifier cannot be empty.",
                "provider": clean_provider,
                "model": model,
            }

        effective_key, effective_base_url = await cls._resolve_provider_credentials(
            clean_provider,
            api_key=api_key,
            base_url=base_url,
            session=session,
        )

        test_config = EmbeddingConfig(
            provider=clean_provider,
            model=clean_model,
            api_key=effective_key,
            base_url=effective_base_url,
        )
        try:
            prov_instance = cls.create_provider(test_config)
            vec = await asyncio.wait_for(
                prov_instance.embed_text(
                    "Paladio semantic embedding connectivity verification",
                    input_type="query",
                ),
                timeout=25.0,
            )
            elapsed_ms = int((time.time() - start_time) * 1000)
            return {
                "success": True,
                "latency_ms": elapsed_ms,
                "dimensions": len(vec),
                "provider": clean_provider,
                "model": clean_model,
            }
        except Exception as exc:
            elapsed_ms = int((time.time() - start_time) * 1000)
            logger.warning(
                "Embedding connection test failed for %s/%s: %s",
                clean_provider,
                clean_model,
                exc,
            )
            return {
                "success": False,
                "latency_ms": elapsed_ms,
                "error": str(exc),
                "provider": clean_provider,
                "model": clean_model,
            }

    @classmethod
    async def list_provider_models(
        cls,
        provider: str,
        api_key: Optional[str] = None,
        base_url: Optional[str] = None,
        session: Optional[AsyncSession] = None,
    ) -> Dict[str, Any]:
        """Query the live provider models endpoint and return embedding-capable model IDs."""
        clean_provider = provider.lower().strip()
        if clean_provider not in SUPPORTED_EMBEDDING_PROVIDERS:
            return {
                "success": False,
                "provider": provider,
                "models": [],
                "error": f"Unsupported embedding provider '{provider}'.",
            }

        meta = SUPPORTED_EMBEDDING_PROVIDERS[clean_provider]
        if clean_provider == "onnx":
            return {
                "success": True,
                "provider": "onnx",
                "models": list(meta.get("recommended_models", [DEFAULT_ONNX_MODEL])),
                "source": "builtin",
            }

        effective_key, effective_base_url = await cls._resolve_provider_credentials(
            clean_provider,
            api_key=api_key,
            base_url=base_url,
            session=session,
        )

        key_optional_for_listing = clean_provider in (
            "openrouter",
            "ollama",
            "custom_openai",
        )
        if (
            meta.get("requires_key", True)
            and not key_optional_for_listing
            and not effective_key
        ):
            return {
                "success": False,
                "provider": clean_provider,
                "models": [],
                "error": f"API key is required to list models for {meta.get('name', clean_provider)}.",
            }

        target_base = (effective_base_url or meta.get("default_base_url") or "").rstrip(
            "/"
        )
        if not target_base:
            return {
                "success": False,
                "provider": clean_provider,
                "models": [],
                "error": f"Base URL is required to list models for {meta.get('name', clean_provider)}.",
            }

        try:
            async with httpx.AsyncClient(
                timeout=10.0,
                headers={"User-Agent": "Paladio/3.0"},
            ) as client:
                models: List[str] = []

                if clean_provider == "google":
                    resp = await client.get(
                        f"{target_base}/v1beta/models",
                        headers={"x-goog-api-key": effective_key or ""},
                    )
                    resp.raise_for_status()
                    payload = resp.json()
                    for item in payload.get("models", []):
                        if not isinstance(item, dict):
                            continue
                        methods = item.get("supportedGenerationMethods")
                        if methods is not None and "embedContent" not in methods:
                            continue
                        raw_name = str(item.get("name") or "")
                        model_id = (
                            raw_name[len("models/") :]
                            if raw_name.startswith("models/")
                            else raw_name
                        )
                        if model_id:
                            models.append(model_id)

                elif clean_provider == "ollama":
                    root_url = _resolve_ollama_root_url(target_base)
                    headers = (
                        {"Authorization": f"Bearer {effective_key}"}
                        if effective_key
                        else {}
                    )
                    resp = await client.get(f"{root_url}/api/tags", headers=headers)
                    resp.raise_for_status()
                    payload = resp.json()
                    all_names = [
                        str(item["name"])
                        for item in payload.get("models", [])
                        if isinstance(item, dict) and item.get("name")
                    ]
                    embed_first = [
                        n
                        for n in all_names
                        if any(
                            tok in n.lower()
                            for tok in ("embed", "bge", "arctic", "minilm", "gte", "e5")
                        )
                    ]
                    models = [
                        *embed_first,
                        *[n for n in all_names if n not in embed_first],
                    ]

                else:
                    headers = (
                        {"Authorization": f"Bearer {effective_key}"}
                        if effective_key
                        else {}
                    )
                    resp = await client.get(f"{target_base}/models", headers=headers)
                    resp.raise_for_status()
                    payload = resp.json()

                    if clean_provider == "together" and isinstance(payload, list):
                        raw_items = payload
                        filtered = [
                            str(item["id"])
                            for item in raw_items
                            if isinstance(item, dict)
                            and item.get("id")
                            and (
                                item.get("type") == "embedding"
                                or "embed" in str(item["id"]).lower()
                                or "bge" in str(item["id"]).lower()
                                or "m2-bert" in str(item["id"]).lower()
                            )
                        ]
                        models = filtered or [
                            str(item["id"])
                            for item in raw_items
                            if isinstance(item, dict) and item.get("id")
                        ]
                    else:
                        data_items = (
                            payload.get("data", []) if isinstance(payload, dict) else []
                        )
                        raw_ids = [
                            str(item["id"])
                            for item in data_items
                            if isinstance(item, dict) and item.get("id")
                        ]
                        if clean_provider == "openai":
                            filtered = [
                                mid for mid in raw_ids if "embedding" in mid.lower()
                            ]
                            models = filtered or raw_ids
                        elif clean_provider == "openrouter":
                            filtered = [
                                mid for mid in raw_ids if "embed" in mid.lower()
                            ]
                            models = filtered or raw_ids
                        else:
                            embed_first = [
                                mid for mid in raw_ids if "embed" in mid.lower()
                            ]
                            models = [
                                *embed_first,
                                *[mid for mid in raw_ids if mid not in embed_first],
                            ]

            clean_models = _dedupe_preserve_order(models)
            return {
                "success": True,
                "provider": clean_provider,
                "models": clean_models,
                "source": "live",
            }
        except httpx.HTTPStatusError as e:
            detail = e.response.text[:240].strip() if e.response is not None else str(e)
            msg = (
                f"HTTP {e.response.status_code}: {detail}"
                if e.response is not None
                else str(e)
            )
            logger.warning(
                "Live embedding model listing failed for %s: %s", clean_provider, msg
            )
            return {
                "success": False,
                "provider": clean_provider,
                "models": [],
                "error": msg,
            }
        except Exception as e:
            logger.warning(
                "Live embedding model listing failed for %s: %s", clean_provider, e
            )
            return {
                "success": False,
                "provider": clean_provider,
                "models": [],
                "error": str(e),
            }
