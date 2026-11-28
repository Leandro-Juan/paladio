import uuid
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import numpy as np
import pytest

from app.core.security import create_access_token
from app.db.models import SystemConfigModel, UserModel
from app.infrastructure.providers.onnx_embedding_provider import (
    DEFAULT_ONNX_MODEL,
    EmbeddingProviderError,
    OnnxEmbeddingProvider,
)
from app.infrastructure.providers.remote_embedding_provider import (
    RemoteEmbeddingProvider,
)
from app.services.embedding_service import (
    EMBEDDING_CONFIG_KEY,
    EmbeddingService,
    SUPPORTED_EMBEDDING_PROVIDERS,
)


class _FakeAsyncSession:
    """In-memory AsyncSession stub for SystemConfigModel persistence tests."""

    def __init__(self, initial_record=None):
        self.record = initial_record

    async def execute(self, _stmt):
        res = MagicMock()
        res.scalar_one_or_none.return_value = self.record
        return res

    def add(self, obj):
        self.record = obj

    async def commit(self):
        return None

    async def refresh(self, _obj):
        return None


def _make_unit_vec(seed: int = 7, dim: int = 768) -> list[float]:
    rng = np.random.RandomState(seed)
    v = rng.randn(dim).astype(np.float32)
    v /= np.linalg.norm(v)
    return [float(x) for x in v.tolist()]


@pytest.fixture(autouse=True)
def _reset_embedding_cache():
    EmbeddingService._cached_config = None
    yield
    EmbeddingService._cached_config = None


def test_default_embedding_config_remains_shipped_onnx_even_with_llm_env_keys(
    monkeypatch,
):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-chat-only")
    monkeypatch.setenv("GEMINI_API_KEY", "AIza-chat-only")
    monkeypatch.delenv("EMBEDDING_PROVIDER", raising=False)

    cfg = EmbeddingService.get_fallback_config()
    assert cfg.provider == "onnx"
    assert cfg.model == DEFAULT_ONNX_MODEL

    prov = EmbeddingService.get_provider(cfg)
    assert isinstance(prov, OnnxEmbeddingProvider)
    assert prov.dimension == 768


def test_env_embedding_provider_override(monkeypatch):
    monkeypatch.setenv("EMBEDDING_PROVIDER", "openai")
    monkeypatch.setenv("EMBEDDING_MODEL", "text-embedding-3-small")
    monkeypatch.setenv("EMBEDDING_API_KEY", "sk-embed-123")

    cfg = EmbeddingService.get_fallback_config()
    assert cfg.provider == "openai"
    assert cfg.model == "text-embedding-3-small"
    assert cfg.api_key == "sk-embed-123"

    prov = EmbeddingService.get_provider(cfg)
    assert isinstance(prov, RemoteEmbeddingProvider)
    assert prov.provider == "openai"
    assert prov.model == "text-embedding-3-small"
    assert prov.dimension == 768


@pytest.mark.asyncio
async def test_embedding_service_save_load_delete_and_cache_invalidation():
    session = _FakeAsyncSession()

    with patch.object(
        EmbeddingService, "_invalidate_downstream_caches"
    ) as mock_invalidate:
        saved = await EmbeddingService.save_config(
            session=session,
            provider="openai",
            model="text-embedding-3-small",
            api_key="sk-embed-secret-9999",
            base_url="https://api.openai.com/v1",
        )
        assert saved.provider == "openai"
        assert saved.model == "text-embedding-3-small"
        assert saved.api_key == "sk-embed-secret-9999"
        assert mock_invalidate.call_count == 1

        loaded = await EmbeddingService.get_config_from_db(session)
        assert loaded.provider == "openai"
        assert loaded.model == "text-embedding-3-small"
        assert loaded.api_key == "sk-embed-secret-9999"

        # Switching back to shipped ONNX preserves saved provider keys for later
        onnx_cfg = await EmbeddingService.save_config(
            session=session,
            provider="onnx",
            model=DEFAULT_ONNX_MODEL,
        )
        assert onnx_cfg.provider == "onnx"
        assert onnx_cfg.model == DEFAULT_ONNX_MODEL
        assert mock_invalidate.call_count == 2

        # Deleting provider credentials while active reverts to ONNX
        await EmbeddingService.save_config(
            session=session,
            provider="custom_openai",
            model="bge-base-en-v1.5",
            base_url="http://localhost:8000/v1",
        )
        reverted = await EmbeddingService.delete_provider_credentials(
            session=session,
            provider="custom_openai",
        )
        assert reverted.provider == "onnx"
        assert reverted.model == DEFAULT_ONNX_MODEL


@pytest.mark.asyncio
async def test_remote_embedding_provider_openai_and_dimension_fallback():
    vec = _make_unit_vec(1)
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        import json

        body = json.loads(request.content.decode("utf-8"))
        calls.append(body)
        if "dimensions" in body:
            return httpx.Response(
                400,
                json={
                    "error": {"message": "Extra inputs are not permitted: dimensions"}
                },
            )
        return httpx.Response(
            200,
            json={
                "data": [
                    {"index": 1, "embedding": [x * 2.0 for x in vec]},
                    {"index": 0, "embedding": vec},
                ]
            },
        )

    transport = httpx.MockTransport(handler)
    real_async_client = httpx.AsyncClient

    with patch(
        "app.infrastructure.providers.remote_embedding_provider.httpx.AsyncClient",
        side_effect=lambda **kwargs: real_async_client(
            transport=transport, **{k: v for k, v in kwargs.items() if k != "transport"}
        ),
    ):
        prov = RemoteEmbeddingProvider(
            provider="custom_openai",
            model="bge-base-en-v1.5",
            base_url="http://localhost:8000/v1",
        )
        out = await prov.embed_batch(["first", "second"], input_type="document")
        assert len(out) == 2
        assert len(out[0]) == 768
        assert abs(np.linalg.norm(out[0]) - 1.0) < 1e-4
        assert abs(np.linalg.norm(out[1]) - 1.0) < 1e-4
        # First request attempted dimensions=768, second omitted it
        assert "dimensions" in calls[0]
        assert "dimensions" not in calls[1]
        assert prov._omit_dimensions is True


@pytest.mark.asyncio
async def test_remote_embedding_provider_google_single_and_batch():
    vec = _make_unit_vec(3)
    captured_urls = []
    captured_payloads = []

    def handler(request: httpx.Request) -> httpx.Response:
        import json

        captured_urls.append(str(request.url))
        body = json.loads(request.content.decode("utf-8"))
        captured_payloads.append(body)
        if str(request.url).endswith(":embedContent"):
            return httpx.Response(200, json={"embedding": {"values": vec}})
        return httpx.Response(
            200, json={"embeddings": [{"values": vec}, {"values": vec}]}
        )

    transport = httpx.MockTransport(handler)
    real_async_client = httpx.AsyncClient

    with patch(
        "app.infrastructure.providers.remote_embedding_provider.httpx.AsyncClient",
        side_effect=lambda **kwargs: real_async_client(
            transport=transport, **{k: v for k, v in kwargs.items() if k != "transport"}
        ),
    ):
        prov = RemoteEmbeddingProvider(
            provider="google",
            model="gemini-embedding-001",
            api_key="AIza-test-key",
            base_url="https://generativelanguage.googleapis.com",
        )
        single = await prov.embed_text("historic museum", input_type="query")
        assert len(single) == 768
        assert captured_urls[0].endswith(
            "/v1beta/models/gemini-embedding-001:embedContent"
        )
        assert captured_payloads[0]["taskType"] == "RETRIEVAL_QUERY"
        assert captured_payloads[0]["outputDimensionality"] == 768

        batch = await prov.embed_batch(["doc1", "doc2"], input_type="document")
        assert len(batch) == 2
        assert captured_urls[1].endswith(
            "/v1beta/models/gemini-embedding-001:batchEmbedContents"
        )
        assert captured_payloads[1]["requests"][0]["taskType"] == "RETRIEVAL_DOCUMENT"


@pytest.mark.asyncio
async def test_remote_embedding_provider_ollama_nomic_prefix_and_dim_mismatch():
    vec_1024 = _make_unit_vec(9, dim=1024)
    vec_768 = _make_unit_vec(9, dim=768)
    sent_inputs = []

    def handler_ok(request: httpx.Request) -> httpx.Response:
        import json

        body = json.loads(request.content.decode("utf-8"))
        sent_inputs.append(body["input"])
        return httpx.Response(200, json={"embeddings": [vec_768]})

    def handler_wrong_dim(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"embeddings": [vec_1024]})

    real_async_client = httpx.AsyncClient
    with patch(
        "app.infrastructure.providers.remote_embedding_provider.httpx.AsyncClient",
        side_effect=lambda **kwargs: real_async_client(
            transport=httpx.MockTransport(handler_ok),
            **{k: v for k, v in kwargs.items() if k != "transport"},
        ),
    ):
        prov = RemoteEmbeddingProvider(
            provider="ollama",
            model="nomic-embed-text",
            base_url="http://localhost:11434/v1",
        )
        res = await prov.embed_text("cozy cafe", input_type="query")
        assert len(res) == 768
        assert sent_inputs[0] == ["search_query: cozy cafe"]

    with patch(
        "app.infrastructure.providers.remote_embedding_provider.httpx.AsyncClient",
        side_effect=lambda **kwargs: real_async_client(
            transport=httpx.MockTransport(handler_wrong_dim),
            **{k: v for k, v in kwargs.items() if k != "transport"},
        ),
    ):
        prov_bad = RemoteEmbeddingProvider(
            provider="ollama",
            model="mxbai-embed-large",
            base_url="http://localhost:11434/v1",
        )
        with pytest.raises(EmbeddingProviderError, match="expected 768D"):
            await prov_bad.embed_text("cozy cafe", input_type="query")


async def _create_auth_headers(db_session, role: str) -> dict[str, str]:
    uid = str(uuid.uuid4())
    user = UserModel(
        id=uid,
        email=f"emb_{role}_{uid[:8]}@example.com",
        username=f"emb_{role}_{uid[:8]}",
        hashed_password="fakehashedpwd",
        role=role,
        is_active=True,
    )
    db_session.add(user)
    await db_session.commit()
    token = create_access_token(subject=uid, extra_claims={"role": role})
    return {"Authorization": f"Bearer {token}"}


@pytest.mark.asyncio
async def test_embedding_system_api_endpoints_and_security(async_client, db_session):
    from sqlalchemy import delete

    await db_session.execute(
        delete(SystemConfigModel).where(SystemConfigModel.key == EMBEDDING_CONFIG_KEY)
    )
    await db_session.commit()

    user_headers = await _create_auth_headers(db_session, "user")
    admin_headers = await _create_auth_headers(db_session, "admin")

    # 1. Auth enforcement
    assert (await async_client.get("/api/system/embeddings/config")).status_code == 401
    assert (
        await async_client.post(
            "/api/system/embeddings/config",
            headers=user_headers,
            json={"provider": "onnx", "model": DEFAULT_ONNX_MODEL},
        )
    ).status_code == 403
    assert (
        await async_client.post(
            "/api/system/embeddings/models",
            headers=user_headers,
            json={"provider": "openai"},
        )
    ).status_code == 403

    # 2. Default config is shipped ONNX
    get_res = await async_client.get(
        "/api/system/embeddings/config", headers=user_headers
    )
    assert get_res.status_code == 200
    body = get_res.json()
    assert body["provider"] == "onnx"
    assert body["model"] == DEFAULT_ONNX_MODEL
    assert body["is_default_builtin"] is True
    assert body["dimension"] == 768
    assert set(SUPPORTED_EMBEDDING_PROVIDERS.keys()).issubset(
        set(body["supported_providers"].keys())
    )

    # 3. Admin saves OpenAI embedding config -> masked key returned, never raw key
    save_res = await async_client.post(
        "/api/system/embeddings/config",
        headers=admin_headers,
        json={
            "provider": "openai",
            "model": "text-embedding-3-small",
            "api_key": "sk-embed-supersecret-1234",
        },
    )
    assert save_res.status_code == 200
    saved_cfg = save_res.json()["config"]
    assert saved_cfg["provider"] == "openai"
    assert saved_cfg["model"] == "text-embedding-3-small"
    assert saved_cfg["has_api_key"] is True
    assert saved_cfg["masked_api_key"] == "sk-e...1234"
    assert "sk-embed-supersecret-1234" not in save_res.text

    # 4. SSRF / key exfiltration guard on /embeddings/models with custom base_url
    with patch("app.services.embedding_service.httpx.AsyncClient") as mock_client_cls:
        exfil_res = await async_client.post(
            "/api/system/embeddings/models",
            headers=admin_headers,
            json={"provider": "openai", "base_url": "https://attacker.tld/v1"},
        )
        assert exfil_res.status_code == 200
        exfil_body = exfil_res.json()
        assert exfil_body["success"] is False
        assert "Explicit API key is required" in exfil_body["error"]
        mock_client_cls.assert_not_called()

    # 5. Test connection endpoint delegates to EmbeddingService.test_connection
    with patch(
        "app.services.embedding_service.RemoteEmbeddingProvider.embed_text",
        new=AsyncMock(return_value=_make_unit_vec(5)),
    ):
        test_res = await async_client.post(
            "/api/system/embeddings/test",
            headers=admin_headers,
            json={"provider": "openai", "model": "text-embedding-3-small"},
        )
        assert test_res.status_code == 200
        test_body = test_res.json()
        assert test_body["success"] is True
        assert test_body["dimensions"] == 768

    # 6. Deleting OpenAI embedding credentials reverts active provider to ONNX
    del_res = await async_client.delete(
        "/api/system/embeddings/provider/openai",
        headers=admin_headers,
    )
    assert del_res.status_code == 200
    assert del_res.json()["config"]["provider"] == "onnx"
