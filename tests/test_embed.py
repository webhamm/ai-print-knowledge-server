"""The embeddings client: what it sends, what it accepts, how it fails."""
import json

import httpx
import pytest

from ai_print_knowledge_server import embed
from ai_print_knowledge_server.config import RemoteInferenceBlocked, Settings

BASE = "http://192.168.1.71:11434/v1"


def vectors(request, size=4):
    texts = json.loads(request.content)["input"]
    return httpx.Response(200, json={"data": [{"index": i, "embedding": [float(i)] * size} for i in range(len(texts))]})


def client_with(handler=vectors, **settings):
    seen = []

    def record(request):
        seen.append(request)
        return handler(request)

    s = Settings(**{"vlm_base_url": BASE, "embed_model": "test-embed", **settings})
    return embed.EmbedClient(s, transport=httpx.MockTransport(record)), seen


def test_prefixes_sent():
    client, seen = client_with()
    assert client.embed(["first text", "second text"], kind="document") == [[0.0] * 4, [1.0] * 4]
    client.embed(["what was printed"], kind="query")
    document, query = (json.loads(r.content) for r in seen)
    assert seen[0].method == "POST" and str(seen[0].url) == f"{BASE}/embeddings"
    assert document == {"model": "test-embed", "input": ["search_document: first text", "search_document: second text"]}
    assert query["input"] == ["search_query: what was printed"]


def test_vectors_come_back_in_the_order_asked():
    def shuffled(request):
        return httpx.Response(200, json={"data": [{"index": 1, "embedding": [1, 1]}, {"index": 0, "embedding": [0, 0]}]})

    client, _ = client_with(shuffled)
    assert client.embed(["a", "b"], kind="document") == [[0.0, 0.0], [1.0, 1.0]]


def test_nothing_to_embed_asks_nothing():
    client, seen = client_with()
    assert client.embed([], kind="document") == [] and seen == []


def test_own_endpoint_when_one_is_set():
    client, seen = client_with(embed_base_url="http://192.168.1.80:1234/v1/")
    client.embed(["a"], kind="document")
    assert str(seen[0].url) == "http://192.168.1.80:1234/v1/embeddings"


def test_api_key_goes_to_the_vision_host_only():
    same, seen = client_with(vlm_api_key="sk-local")
    same.embed(["a"], kind="document")
    assert seen[0].headers["authorization"] == "Bearer sk-local"
    other, seen = client_with(vlm_api_key="sk-local", embed_base_url="http://192.168.1.80:1234/v1")
    other.embed(["a"], kind="document")
    assert "authorization" not in seen[0].headers


def test_long_text_is_cut_before_sending():
    client, seen = client_with()
    client.embed(["word " * 5000], kind="document")
    sent = json.loads(seen[0].content)["input"][0]
    assert sent.startswith("search_document: word word") and len(sent) <= embed.MAX_CHARS + len("search_document: ")


def test_a_question_does_not_wait_as_long_as_a_document():
    client, seen = client_with()
    client.embed(["a"], kind="document")
    client.embed(["a"], kind="query")
    document, query = (r.extensions["timeout"] for r in seen)
    assert document["read"] >= 30 and query["read"] <= 10 and query["connect"] <= 3


def test_public_endpoint_blocked():
    seen = []
    s = Settings(vlm_base_url="http://8.8.8.8/v1")
    client = embed.EmbedClient(s, transport=httpx.MockTransport(lambda r: seen.append(r) or vectors(r)))
    with pytest.raises(RemoteInferenceBlocked):
        client.embed(["a"], kind="document")
    assert client.healthy() is False and seen == []


def boom(exc):
    def handler(request):
        raise exc
    return handler


@pytest.mark.parametrize("handler", [
    boom(httpx.ConnectError("refused")), boom(httpx.ReadTimeout("slow")),
    lambda r: httpx.Response(500, text="model crashed"), lambda r: httpx.Response(200, text="not json"),
    lambda r: httpx.Response(200, json={"data": []}),
    lambda r: httpx.Response(200, json={"data": [{"index": 0, "embedding": "none"}]}),
    lambda r: httpx.Response(200, json={"data": [{"index": 0, "embedding": []}]}),
    lambda r: httpx.Response(200, json={"data": [{"index": 0, "embedding": [1.0, "x"]}]}),
    lambda r: httpx.Response(200, text='{"data": [{"index": 0, "embedding": [1.0, NaN]}]}'),
], ids=["refused", "timeout", "500", "garbled", "too-few", "not-a-list", "empty-vector", "not-numbers", "nan"])
def test_failures_are_embed_unavailable(handler):
    client, _ = client_with(handler)
    with pytest.raises(embed.EmbedUnavailable):
        client.embed(["a"], kind="document")


@pytest.mark.parametrize("status", [400, 413, 422])
def test_a_refused_input_is_told_apart_from_a_server_that_is_down(status):
    client, _ = client_with(lambda r: httpx.Response(status, json={"error": "input too long"}))
    with pytest.raises(embed.EmbedRejected) as caught:
        client.embed(["a"], kind="document")
    assert isinstance(caught.value, embed.EmbedUnavailable) and "input too long" in str(caught.value)


@pytest.mark.parametrize("status", [404, 408, 429, 503])
def test_other_errors_are_worth_trying_again(status):
    client, _ = client_with(lambda r: httpx.Response(status, text="later"))
    with pytest.raises(embed.EmbedUnavailable) as caught:
        client.embed(["a"], kind="document")
    assert not isinstance(caught.value, embed.EmbedRejected)


def test_healthy():
    up, seen = client_with(lambda r: httpx.Response(200, json={"data": []}))
    assert up.healthy() is True and seen[0].method == "GET" and str(seen[0].url) == f"{BASE}/models"
    down, _ = client_with(boom(httpx.ConnectError("refused")))
    assert down.healthy() is False


def test_without_a_transport_tests_cannot_reach_a_server():
    client = embed.EmbedClient(Settings(vlm_base_url=BASE))
    with pytest.raises(embed.EmbedUnavailable):
        client.embed(["a"], kind="query")
