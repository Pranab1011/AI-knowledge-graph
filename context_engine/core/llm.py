"""The model, embedder and reranker the engine uses.

- Every model call goes to the Anthropic API (``ANTHROPIC_API_KEY``), at ``CONTEXT_MODEL`` (default
  Claude Haiku 5.5) and ``CONTEXT_EFFORT`` (default high), streamed, with adaptive thinking. A forced
  tool call skips thinking, so Graphiti's Anthropic client is adapted: the tool is offered (tool_choice
  auto) and the system prompt asks for it, and its JSON-from-text fallback stays. A request the model
  declines fails as ``Refused``; the event can be retried.
- Embeddings come from Voyage AI (``VOYAGE_API_KEY``; the Anthropic API has none), default voyage-4 at
  1024 dimensions. Every vector in the graph must come from the same model at the same size: changing
  either means re-embedding the graph.
- A pass-through reranker: Graphiti's default reranker calls OpenAI. The searches here merge results with
  reciprocal rank fusion and do not need one.
"""

from __future__ import annotations

import asyncio
import json
import logging

from graphiti_core.cross_encoder.client import CrossEncoderClient
from graphiti_core.embedder.client import EmbedderClient
from graphiti_core.llm_client.anthropic_client import AnthropicClient
from graphiti_core.llm_client.config import ModelSize

# GRAPHITI_TELEMETRY_ENABLED defaults to false in context_engine/__init__.py, which Python runs before
# this module (and so before graphiti_core) is imported.
from ..settings import Settings, get_settings

EMBED_CONCURRENCY = 8
THINKING_ROOM = 32000          # added to every max_tokens: thinking counts against it

log = logging.getLogger("context_engine.llm")


class Refused(RuntimeError):
    """The model declined the request."""


def anthropic_client(settings: Settings | None = None):
    from anthropic import AsyncAnthropic

    settings = settings or get_settings()
    if not settings.anthropic_api_key:
        raise RuntimeError("ANTHROPIC_API_KEY is not set")
    return AsyncAnthropic(api_key=settings.anthropic_api_key, max_retries=4)


async def complete(client, max_tokens, settings: Settings | None = None, **request):
    """One request at the engine's model and effort, streamed. Returns the final message."""
    settings = settings or get_settings()
    async with client.beta.messages.stream(
        model=settings.model, max_tokens=max_tokens + THINKING_ROOM,
        thinking={"type": "adaptive"}, output_config={"effort": settings.effort}, **request,
    ) as stream:
        message = await stream.get_final_message()
    if message.stop_reason == "refusal":
        details = getattr(message, "stop_details", None)
        raise Refused(f"the model declined ({getattr(details, 'category', None) or 'no category'})")
    if message.stop_reason == "max_tokens":
        log.warning("a reply reached max_tokens (%s) and may be cut short", max_tokens + THINKING_ROOM)
    return message


async def write(system, prompt, max_tokens=1200, settings: Settings | None = None, client=None):
    """One plain model call. Returns (text, input tokens, output tokens). `max_tokens` bounds the
    written answer; thinking gets its own room on top."""
    settings = settings or get_settings()
    message = await complete(client or anthropic_client(settings), max_tokens, settings, system=system,
                             messages=[{"role": "user", "content": prompt}])
    text = "".join(block.text for block in message.content if block.type == "text").strip()
    return text, message.usage.input_tokens, message.usage.output_tokens


class VoyageEmbedder(EmbedderClient):
    """Voyage AI embeddings over its HTTP API.

    Graphiti embeds names and facts on the way in and the question on every search through the same
    `create`, so no input_type is sent: the same text always gets the same vector."""

    URL = "https://api.voyageai.com/v1/embeddings"
    MAX_CHARS = 30000                  # per text, well inside voyage-4's 32k-token context
    BATCH_TEXTS = 128                  # per request (the API allows 1000)
    BATCH_CHARS = 400000               # per request, about 100k tokens
    ATTEMPTS = 6

    def __init__(self, model="voyage-4", dimensions=1024, api_key=None):
        if not api_key:
            raise RuntimeError("VOYAGE_API_KEY is not set")
        self.model, self.dimensions = model, dimensions
        self._key = api_key
        self._limit = asyncio.Semaphore(EMBED_CONCURRENCY)
        self._http = None

    @staticmethod
    def _text(input_data):
        text = input_data if isinstance(input_data, str) else " ".join(map(str, input_data))
        return text[:VoyageEmbedder.MAX_CHARS] or " "

    @classmethod
    def batches(cls, texts):
        """Splits texts into requests within the API's limits, keeping their order."""
        batch, size = [], 0
        for text in texts:
            if batch and (len(batch) >= cls.BATCH_TEXTS or size + len(text) > cls.BATCH_CHARS):
                yield batch
                batch, size = [], 0
            batch.append(text)
            size += len(text)
        if batch:
            yield batch

    async def _request(self, texts):
        import httpx

        if self._http is None:
            self._http = httpx.AsyncClient(timeout=60)
        body = {"input": texts, "model": self.model, "output_dimension": self.dimensions, "truncation": True}
        for attempt in range(self.ATTEMPTS):
            try:
                async with self._limit:
                    response = await self._http.post(self.URL, json=body, headers={"Authorization": f"Bearer {self._key}"})
            except httpx.TransportError as error:
                if attempt == self.ATTEMPTS - 1:
                    raise
                log.warning("Voyage request failed (%s); retrying", type(error).__name__)
            else:
                if response.status_code == 200:
                    data = sorted(response.json()["data"], key=lambda item: item["index"])
                    return [item["embedding"] for item in data]
                if response.status_code not in (429, 500, 502, 503, 504) or attempt == self.ATTEMPTS - 1:
                    raise RuntimeError(f"Voyage embeddings failed: {response.status_code} {response.text[:300]}")
                log.warning("Voyage returned %s; retrying", response.status_code)
            await asyncio.sleep(min(2 ** attempt, 30))

    async def create(self, input_data):
        return (await self._request([self._text(input_data)]))[0]

    async def create_batch(self, input_data_list):
        texts = [self._text(text) for text in input_data_list]
        results = await asyncio.gather(*(self._request(batch) for batch in self.batches(texts)))
        return [vector for result in results for vector in result]


class PassThroughReranker(CrossEncoderClient):
    """Keeps the order it is given."""

    async def rank(self, query, passages):
        count = len(passages)
        return [(passage, 1.0 - index / max(count, 1)) for index, passage in enumerate(passages)]


class GraphClient(AnthropicClient):
    """Graphiti's Anthropic client for the engine's model: no temperature, thinking on (so no forced tool
    call), the engine's effort."""

    engine_settings: Settings | None = None

    async def _generate_response(self, messages, response_model=None, max_tokens=None, model_size=ModelSize.medium):
        import anthropic
        from graphiti_core.llm_client.errors import RateLimitError, RefusalError

        tools, tool_choice = self._create_tool(response_model)
        system = (f"{messages[0].content}\n\nGive your answer by calling the {tool_choice['name']} tool exactly once, "
                  "with every required field.")
        try:
            result = await complete(
                self.client, self._resolve_max_tokens(max_tokens, self.model), self.engine_settings, system=system,
                messages=[{"role": m.role, "content": m.content} for m in messages[1:]],
                tools=tools, tool_choice={"type": "auto"},
            )
        except anthropic.RateLimitError as error:
            raise RateLimitError(f"Rate limit exceeded: {error}") from error
        except Refused as error:
            raise RefusalError(str(error)) from error
        usage = result.usage
        input_tokens, output_tokens = (usage.input_tokens or 0, usage.output_tokens or 0) if usage else (0, 0)
        for block in result.content:
            if block.type == "tool_use":
                arguments = block.input if isinstance(block.input, dict) else json.loads(str(block.input))
                return arguments, input_tokens, output_tokens
        text = "".join(block.text for block in result.content if block.type == "text")
        if text:
            return self._extract_json_from_text(text), input_tokens, output_tokens
        raise ValueError(f"Could not extract structured data from the model's reply: {result.content}")


def graph_llm(settings: Settings | None = None):
    from graphiti_core.llm_client.config import LLMConfig

    settings = settings or get_settings()
    client = GraphClient(
        config=LLMConfig(model=settings.model, small_model=settings.model, max_tokens=16384),
        client=anthropic_client(settings),
    )
    client.engine_settings = settings
    return client


def embedder(settings: Settings | None = None):
    settings = settings or get_settings()
    return VoyageEmbedder(settings.embedding_model, settings.embedding_dimensions, settings.voyage_api_key)


def make_graphiti(settings: Settings | None = None):
    from graphiti_core import Graphiti
    from graphiti_core.driver.neo4j_driver import Neo4jDriver

    settings = settings or get_settings()
    # Neo4j warns about every property a query names that no record has yet; on a young graph that is noise.
    logging.getLogger("neo4j.notifications").setLevel(logging.ERROR)
    uri, user, password, database = settings.neo4j()
    return Graphiti(
        graph_driver=Neo4jDriver(uri, user, password, database=database),
        llm_client=graph_llm(settings),
        embedder=embedder(settings),
        cross_encoder=PassThroughReranker(),
        max_coroutines=6,  # a handful of parallel calls per event keeps within the API's rate limits
    )
