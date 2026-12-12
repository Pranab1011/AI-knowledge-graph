"""What every model request sends, and the Voyage embedder's batching and retries."""

import asyncio
from types import SimpleNamespace
from unittest import mock

import pytest
from conftest import make_settings

from context_engine.core import llm
from context_engine.core.llm import VoyageEmbedder


class Stream:
    def __init__(self, message):
        self.message = message

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def get_final_message(self):
        return self.message


class FakeClient:
    def __init__(self, stop_reason="end_turn"):
        self.requests = []
        self._message = SimpleNamespace(stop_reason=stop_reason, stop_details=SimpleNamespace(category="cyber"),
                                        content=[SimpleNamespace(type="text", text="ok")],
                                        usage=SimpleNamespace(input_tokens=10, output_tokens=5))
        self.beta = SimpleNamespace(messages=SimpleNamespace(stream=self._stream))

    def _stream(self, **request):
        self.requests.append(request)
        return Stream(self._message)


def test_request_shape():
    client = FakeClient()
    asyncio.run(llm.complete(client, 1200, make_settings(), system="s", messages=[{"role": "user", "content": "hi"}]))
    request = client.requests[0]
    assert request["model"] == "claude-haiku-5-5"
    assert request["output_config"] == {"effort": "high"}
    assert request["thinking"] == {"type": "adaptive"}
    assert request["max_tokens"] == 1200 + llm.THINKING_ROOM
    for rejected in ("fallbacks", "temperature", "top_p", "top_k"):
        assert rejected not in request


def test_model_and_effort_are_settings():
    client = FakeClient()
    settings = make_settings(CONTEXT_MODEL="claude-sonnet-5-5", CONTEXT_EFFORT="medium")
    text, i, o = asyncio.run(llm.write("s", "p", 100, settings, client))
    assert (text, i, o) == ("ok", 10, 5)
    assert client.requests[0]["model"] == "claude-sonnet-5-5"
    assert client.requests[0]["output_config"] == {"effort": "medium"}


def test_refusal_raises():
    with pytest.raises(llm.Refused, match="cyber"):
        asyncio.run(llm.complete(FakeClient("refusal"), 100, make_settings(), messages=[]))


def test_missing_key_is_named():
    with pytest.raises(RuntimeError, match="ANTHROPIC_API_KEY"):
        llm.anthropic_client(make_settings())
    with pytest.raises(RuntimeError, match="VOYAGE_API_KEY"):
        llm.embedder(make_settings())


class Response:
    def __init__(self, status, vectors=None):
        self.status_code, self._vectors, self.text = status, vectors, "error"

    def json(self):
        # Out of order on purpose: the embedder must put them back by index.
        return {"data": [{"index": i, "embedding": v} for i, v in reversed(list(enumerate(self._vectors)))]}


class FakeHttp:
    def __init__(self, statuses=()):
        self.statuses, self.bodies = list(statuses), []

    async def post(self, url, json, headers):
        self.bodies.append(json)
        status = self.statuses.pop(0) if self.statuses else 200
        return Response(status, [[float(len(text))] * 3 for text in json["input"]])


def embedder(http):
    e = VoyageEmbedder(api_key="test-key")
    e._http = http
    return e


async def no_sleep(_):
    return None


def test_embedding_request():
    http = FakeHttp()
    vector = asyncio.run(embedder(http).create(["Harbor Books", "paused ads"]))
    assert vector == [23.0] * 3
    assert http.bodies == [{"input": ["Harbor Books paused ads"], "model": "voyage-4", "output_dimension": 1024,
                            "truncation": True}]


def test_empty_and_long_text():
    assert VoyageEmbedder._text("") == " "
    assert len(VoyageEmbedder._text("x" * 50000)) == VoyageEmbedder.MAX_CHARS


def test_batch_keeps_order_across_requests():
    http = FakeHttp()
    texts = ["a" * (i % 7 + 1) for i in range(300)]
    vectors = asyncio.run(embedder(http).create_batch(texts))
    assert [v[0] for v in vectors] == [float(len(t)) for t in texts]
    assert [len(b["input"]) for b in http.bodies] == [128, 128, 44]


def test_batches_respect_the_character_budget():
    batches = list(VoyageEmbedder.batches(["x" * 30000] * 30))
    assert all(sum(map(len, b)) <= VoyageEmbedder.BATCH_CHARS for b in batches)
    assert sum(map(len, batches)) == 30


def test_retries_rate_limits_then_succeeds():
    http = FakeHttp([429, 503])
    with mock.patch.object(llm.asyncio, "sleep", no_sleep):
        assert asyncio.run(embedder(http).create("hi")) == [2.0] * 3
    assert len(http.bodies) == 3


def test_bad_key_fails_at_once():
    http = FakeHttp([401])
    with pytest.raises(RuntimeError, match="401"):
        asyncio.run(embedder(http).create("hi"))
    assert len(http.bodies) == 1


def test_graph_uses_voyage_and_the_engine_model():
    settings = make_settings(VOYAGE_API_KEY="k", NEO4J_URI="bolt://localhost:7687", NEO4J_PASSWORD="p",
                             ANTHROPIC_API_KEY="k")
    graphiti = llm.make_graphiti(settings)
    assert isinstance(graphiti.embedder, VoyageEmbedder)
    assert isinstance(graphiti.llm_client, llm.GraphClient)
    assert graphiti.llm_client.engine_settings is settings
