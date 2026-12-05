"""The embedding model, over the OpenAI-compatible API: text in, vectors out."""
from __future__ import annotations

import math
from typing import Literal

import httpx

from .config import RemoteInferenceBlocked, Settings, assert_private_url

MAX_CHARS = 8000            # of one text; the longest chunks (tables, picture descriptions) stay under the model's limit
DEFAULT_TRANSPORT: httpx.BaseTransport | None = None     # the test suite swaps this so nothing leaves the machine

_PREFIX = {"document": "search_document: ", "query": "search_query: "}   # as the nomic models expect
_TIMEOUT = {
    "document": httpx.Timeout(60.0, connect=5.0),
    "query": httpx.Timeout(8.0, connect=2.0),       # someone is waiting for search results
}
_REFUSED = (400, 413, 422)


class EmbedUnavailable(Exception):
    """The embedding model could not be reached or gave no usable answer. Worth trying again later."""


class EmbedRejected(EmbedUnavailable):
    """The model answered, and refused this input (too long, for one). Asking again will not help."""


class EmbedClient:
    def __init__(self, s: Settings, transport: httpx.BaseTransport | None = None):
        self.s = s
        self._http = httpx.Client(transport=transport or DEFAULT_TRANSPORT)

    def embed(self, texts: list[str], *, kind: Literal["document", "query"]) -> list[list[float]]:
        """One vector per text, in the order given."""
        if not texts:
            return []
        base = self.s.effective_embed_base_url
        assert_private_url(base, self.s)
        body = {"model": self.s.embed_model, "input": [_PREFIX[kind] + text[:MAX_CHARS] for text in texts]}
        try:
            response = self._http.post(f"{base}/embeddings", json=body, headers=self._headers(base),
                                       timeout=_TIMEOUT[kind])
        except httpx.HTTPError as exc:
            raise EmbedUnavailable(f"the embedding model did not answer: {type(exc).__name__}: {exc}") from exc
        if response.status_code in _REFUSED:
            raise EmbedRejected(f"the embedding model refused the text ({response.status_code}): {response.text[:200]}")
        if response.status_code != 200:
            raise EmbedUnavailable(f"the embedding model answered {response.status_code}: {response.text[:200]}")
        try:
            items = response.json()["data"]
            items = sorted(items, key=lambda item: item.get("index", 0)) if all("index" in i for i in items) else items
            vectors = [[float(x) for x in item["embedding"]] for item in items]
        except (ValueError, LookupError, TypeError, AttributeError) as exc:
            raise EmbedUnavailable("the embedding model's answer could not be read") from exc
        if len(vectors) != len(texts) or any(not v or not all(math.isfinite(x) for x in v) for v in vectors):
            raise EmbedUnavailable("the embedding model's answer does not fit what was asked")
        return vectors

    def healthy(self) -> bool:
        """Whether the endpoint answers at all. Quick, and never raises."""
        base = self.s.effective_embed_base_url
        try:
            assert_private_url(base, self.s)
            return self._http.get(f"{base}/models", headers=self._headers(base), timeout=5.0).status_code == 200
        except (RemoteInferenceBlocked, httpx.HTTPError):
            return False

    def close(self) -> None:
        self._http.close()

    def _headers(self, base: str) -> dict:
        # The key belongs to the vision endpoint; it is not handed to a different server.
        if self.s.vlm_api_key and base == self.s.vlm_base_url:
            return {"Authorization": f"Bearer {self.s.vlm_api_key}"}
        return {}
