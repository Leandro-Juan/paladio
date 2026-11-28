import asyncio
import logging
from typing import Any, Literal

import httpx
from app.domain.interfaces.embedding_provider import IEmbeddingProvider
from app.infrastructure.providers.onnx_embedding_provider import (
    EmbeddingProviderError,
    validate_and_normalize_batch,
    validate_and_normalize_vector,
)
from app.services.llm_service import _resolve_ollama_root_url, resolve_ollama_base_url

logger = logging.getLogger(__name__)


class RemoteEmbeddingProvider(IEmbeddingProvider):
    """
    External / user-configured embedding adapter supporting OpenAI, Google Gemini,
    Ollama, OpenRouter, Together AI, and Custom OpenAI-compatible (vLLM / TEI / LocalAI) endpoints.
    Produces unit L2-normalized 768D dense vectors for Paladio pgvector retrieval.
    """

    def __init__(
        self,
        provider: str,
        model: str,
        api_key: str | None = None,
        base_url: str | None = None,
        dimension: int = 768,
        timeout: float = 30.0,
    ):
        self.provider = provider.lower().strip()
        self.model = model.strip()
        self.api_key = api_key.strip() if api_key else None
        self.base_url = base_url.strip().rstrip("/") if base_url else None
        self._dim = dimension
        self.timeout = timeout
        self._omit_dimensions = self.provider == "together"

    @property
    def dimension(self) -> int:
        return self._dim

    def _provider_label(self) -> str:
        return f"{self.provider}/{self.model}"

    def _prepare_text(self, text: str, input_type: Literal["document", "query"]) -> str:
        clean = text.strip()
        # Apply task prefixes for nomic-embed-text models served via Ollama/vLLM
        if (
            self.provider in ("ollama", "custom_openai")
            and "nomic" in self.model.lower()
        ):
            if input_type == "query" and not clean.startswith("search_query: "):
                return f"search_query: {clean}"
            if input_type != "query" and not clean.startswith("search_document: "):
                return f"search_document: {clean}"
        return clean

    def _should_send_dimensions(self) -> bool:
        if self._omit_dimensions:
            return False
        if self.provider in ("openai", "openrouter", "custom_openai", "ollama"):
            return True
        return False

    @staticmethod
    def _is_dimensions_unsupported_error(status_code: int, body_text: str) -> bool:
        if status_code not in (400, 422):
            return False
        lowered = body_text.lower()
        return any(
            tok in lowered
            for tok in (
                "dimensions",
                "extra_forbidden",
                "extra inputs are not permitted",
                "unknown field",
                "unrecognized",
            )
        )

    async def _embed_openai_compatible(
        self, client: httpx.AsyncClient, texts: list[str]
    ) -> list[list[float]]:
        if not self.base_url:
            raise EmbeddingProviderError(
                f"Base URL is required for embedding provider '{self.provider}'."
            )
        url = (
            self.base_url
            if self.base_url.endswith("/embeddings")
            else f"{self.base_url}/embeddings"
        )
        headers: dict[str, str] = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"

        payload: dict[str, Any] = {
            "model": self.model,
            "input": texts,
        }
        if self._should_send_dimensions():
            payload["dimensions"] = self._dim

        resp = await client.post(url, json=payload, headers=headers)
        if "dimensions" in payload and self._is_dimensions_unsupported_error(
            resp.status_code, resp.text
        ):
            self._omit_dimensions = True
            payload.pop("dimensions", None)
            resp = await client.post(url, json=payload, headers=headers)

        if resp.status_code >= 400:
            detail = resp.text[:300].strip()
            raise EmbeddingProviderError(
                f"Embedding API HTTP {resp.status_code} ({self._provider_label()}): {detail}"
            )

        data = resp.json()
        items = data.get("data")
        if not isinstance(items, list):
            raise EmbeddingProviderError(
                f"Invalid embeddings response from {self._provider_label()}: missing 'data' list"
            )
        sorted_items = sorted(
            items,
            key=lambda item: item.get("index", 0) if isinstance(item, dict) else 0,
        )
        return [
            item["embedding"]
            for item in sorted_items
            if isinstance(item, dict) and isinstance(item.get("embedding"), list)
        ]

    async def _embed_google(
        self,
        client: httpx.AsyncClient,
        texts: list[str],
        input_type: Literal["document", "query"],
    ) -> list[list[float]]:
        if not self.api_key:
            raise EmbeddingProviderError(
                "Google Gemini API key is required for Gemini embeddings."
            )
        base = (self.base_url or "https://generativelanguage.googleapis.com").rstrip(
            "/"
        )
        model_id = (
            self.model[len("models/") :]
            if self.model.startswith("models/")
            else self.model
        )
        task_type = "RETRIEVAL_QUERY" if input_type == "query" else "RETRIEVAL_DOCUMENT"
        headers = {
            "Content-Type": "application/json",
            "x-goog-api-key": self.api_key,
        }

        if len(texts) == 1:
            url = f"{base}/v1beta/models/{model_id}:embedContent"
            payload = {
                "model": f"models/{model_id}",
                "content": {"parts": [{"text": texts[0]}]},
                "taskType": task_type,
                "outputDimensionality": self._dim,
            }
            resp = await client.post(url, json=payload, headers=headers)
            if resp.status_code >= 400:
                detail = resp.text[:300].strip()
                raise EmbeddingProviderError(
                    f"Google Gemini embedding HTTP {resp.status_code} ({self._provider_label()}): {detail}"
                )
            data = resp.json()
            values = (data.get("embedding") or {}).get("values")
            if not isinstance(values, list):
                raise EmbeddingProviderError(
                    f"Invalid Gemini embedContent response for {self._provider_label()}"
                )
            return [values]

        url = f"{base}/v1beta/models/{model_id}:batchEmbedContents"
        payload = {
            "requests": [
                {
                    "model": f"models/{model_id}",
                    "content": {"parts": [{"text": t}]},
                    "taskType": task_type,
                    "outputDimensionality": self._dim,
                }
                for t in texts
            ]
        }
        resp = await client.post(url, json=payload, headers=headers)
        if resp.status_code >= 400:
            detail = resp.text[:300].strip()
            raise EmbeddingProviderError(
                f"Google Gemini batchEmbedContents HTTP {resp.status_code} ({self._provider_label()}): {detail}"
            )
        data = resp.json()
        raw_embs = data.get("embeddings")
        if not isinstance(raw_embs, list):
            raise EmbeddingProviderError(
                f"Invalid Gemini batchEmbedContents response for {self._provider_label()}"
            )
        return [
            item["values"]
            for item in raw_embs
            if isinstance(item, dict) and isinstance(item.get("values"), list)
        ]

    async def _embed_ollama(
        self, client: httpx.AsyncClient, texts: list[str]
    ) -> list[list[float]]:
        root_url = _resolve_ollama_root_url(self.base_url)
        headers: dict[str, str] = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"

        payload: dict[str, Any] = {
            "model": self.model,
            "input": texts,
        }
        if self._should_send_dimensions():
            payload["dimensions"] = self._dim

        resp = await client.post(f"{root_url}/api/embed", json=payload, headers=headers)
        if "dimensions" in payload and self._is_dimensions_unsupported_error(
            resp.status_code, resp.text
        ):
            self._omit_dimensions = True
            payload.pop("dimensions", None)
            resp = await client.post(
                f"{root_url}/api/embed", json=payload, headers=headers
            )

        if resp.status_code == 404:
            # Fallback to OpenAI-compatible /v1/embeddings endpoint
            original_base = self.base_url
            try:
                self.base_url = resolve_ollama_base_url(self.base_url)
                return await self._embed_openai_compatible(client, texts)
            finally:
                self.base_url = original_base

        if resp.status_code >= 400:
            detail = resp.text[:300].strip()
            raise EmbeddingProviderError(
                f"Ollama embedding HTTP {resp.status_code} ({self._provider_label()}): {detail}"
            )

        data = resp.json()
        embs = data.get("embeddings")
        if not isinstance(embs, list):
            raise EmbeddingProviderError(
                f"Invalid Ollama /api/embed response for {self._provider_label()}"
            )
        return embs

    async def _dispatch_chunk(
        self,
        client: httpx.AsyncClient,
        texts: list[str],
        input_type: Literal["document", "query"],
    ) -> list[list[float]]:
        try:
            if self.provider == "google":
                return await self._embed_google(client, texts, input_type)
            if self.provider == "ollama":
                return await self._embed_ollama(client, texts)
            return await self._embed_openai_compatible(client, texts)
        except EmbeddingProviderError:
            raise
        except httpx.TimeoutException as exc:
            raise EmbeddingProviderError(
                f"Embedding request timed out for {self._provider_label()}: {exc}"
            ) from exc
        except httpx.HTTPError as exc:
            raise EmbeddingProviderError(
                f"Embedding HTTP transport error for {self._provider_label()}: {exc}"
            ) from exc
        except Exception as exc:
            raise EmbeddingProviderError(
                f"Embedding inference failed for {self._provider_label()}: {exc}"
            ) from exc

    async def embed_text(
        self, text: str, input_type: Literal["document", "query"] = "document"
    ) -> list[float]:
        """Generates a normalized 768D semantic embedding vector for a single text."""
        if not text or not text.strip():
            raise EmbeddingProviderError("Cannot generate embedding for empty text")

        prepared = self._prepare_text(text, input_type)
        async with httpx.AsyncClient(
            timeout=self.timeout, headers={"User-Agent": "Paladio/3.0"}
        ) as client:
            raw_vecs = await self._dispatch_chunk(client, [prepared], input_type)

        if len(raw_vecs) != 1:
            raise EmbeddingProviderError(
                f"Expected 1 embedding vector from {self._provider_label()}, got {len(raw_vecs)}"
            )
        return validate_and_normalize_vector(
            raw_vecs[0], self._dim, provider_label=self._provider_label()
        )

    async def embed_batch(
        self,
        texts: list[str],
        input_type: Literal["document", "query"] = "document",
        batch_size: int = 128,
        max_concurrency: int = 4,
    ) -> list[list[float]]:
        """Generates normalized 768D semantic embedding vectors for a batch of texts."""
        if not texts:
            return []

        for t in texts:
            if not t or not t.strip():
                raise EmbeddingProviderError(
                    "Cannot generate embedding for empty text in batch"
                )

        prepared_texts = [self._prepare_text(t, input_type) for t in texts]
        effective_batch_size = max(1, batch_size)
        if self.provider == "google":
            effective_batch_size = min(effective_batch_size, 100)

        chunks = [
            prepared_texts[i : i + effective_batch_size]
            for i in range(0, len(prepared_texts), effective_batch_size)
        ]
        sem = asyncio.Semaphore(max(1, max_concurrency))

        async with httpx.AsyncClient(
            timeout=self.timeout, headers={"User-Agent": "Paladio/3.0"}
        ) as client:

            async def _run_chunk(chunk: list[str]) -> list[list[float]]:
                async with sem:
                    raw = await self._dispatch_chunk(client, chunk, input_type)
                    return validate_and_normalize_batch(
                        raw,
                        len(chunk),
                        self._dim,
                        provider_label=self._provider_label(),
                    )

            chunk_results = await asyncio.gather(*(_run_chunk(c) for c in chunks))

        flattened: list[list[float]] = []
        for res in chunk_results:
            flattened.extend(res)
        return flattened
