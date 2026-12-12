"""The graph side of memory: turning saved events into facts, finding facts, and correcting them.

Rules applied on top of Graphiti:

- Two searches per question. One finds facts that are true now (no invalid_at, not expired); the other
  searches all of history, so older facts that matter still appear, with their dates.
- Volatile facts (status, next steps, owners) older than the stale age are marked "check live".
- Durable facts (lessons, preferences, constraints, decisions) are never ranked down for age.
- Events keep the date they happened (reference_time), not the date they were loaded.
- Corrections add; they never delete. A retired fact keeps its text and gets an end date.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

TRUST_LABEL = {"exact": "exact record", "high": "said by a person", "medium": "automated input", "low": "unverified"}


def _utc(value):
    if value is None:
        return None
    if isinstance(value, str):
        value = datetime.fromisoformat(value)
    if hasattr(value, "to_native"):  # neo4j DateTime
        value = value.to_native()
    # Always plain UTC: psycopg returns the session's zone (a zoneinfo object), which the neo4j driver
    # cannot always pack.
    return value.astimezone(timezone.utc) if value.tzinfo else value.replace(tzinfo=timezone.utc)


def _day(value):
    value = _utc(value)
    return value.date().isoformat() if value else None


class Memory:
    def __init__(self, store, graphiti=None, profile=None, settings=None):
        self.store = store
        self._graphiti = graphiti
        self._profile = profile
        self._settings = settings

    @property
    def profile(self):
        if self._profile is None:
            from .profile import get_profile

            self._profile = get_profile()
        return self._profile

    @property
    def settings(self):
        if self._settings is None:
            from ..settings import get_settings

            self._settings = get_settings()
        return self._settings

    @property
    def graphiti(self):
        if self._graphiti is None:
            from .llm import make_graphiti

            self._graphiti = make_graphiti(self.settings)
        return self._graphiti

    async def setup(self):
        await self.graphiti.build_indices_and_constraints()

    async def close(self):
        if self._graphiti is not None and hasattr(self._graphiti, "close"):
            await self._graphiti.close()

    # ---- writing --------------------------------------------------------------------------------

    async def ingest(self, episode):
        """Adds one saved event to the graph. Returns (graph uuid, input tokens, output tokens)."""
        tracker = self.graphiti.token_tracker
        before = tracker.get_total_usage()
        if episode["kind"] == "triplet":
            uuid = await self._add_known_fact(episode)
        else:
            from graphiti_core.nodes import EpisodeType

            trust = TRUST_LABEL.get(episode["trust"], episode["trust"])
            result = await self.graphiti.add_episode(
                name=episode["name"],
                episode_body=episode["body"],
                source_description=f"{episode['kind']} from {episode['author']} ({trust})",
                reference_time=_utc(episode["reference_time"]),
                source=EpisodeType.text,
                group_id=episode["group_id"],
                **self.profile.graphiti_kwargs(),
            )
            uuid = result.episode.uuid
        after = tracker.get_total_usage()
        return uuid, after.input_tokens - before.input_tokens, after.output_tokens - before.output_tokens

    async def _add_known_fact(self, episode):
        """A relationship known exactly (X's contact is Y), written directly. The model only matches the two
        ends to existing records; it does not decide whether the fact is true.

        The body is JSON: {"source": {"name", "label"}, "target": {"name", "label"}, "relation", "fact", "valid_at"?}"""
        from graphiti_core.edges import EntityEdge
        from graphiti_core.nodes import EntityNode

        spec = json.loads(episode["body"])
        when = _utc(spec.get("valid_at")) or _utc(episode["reference_time"])
        group = episode["group_id"]
        source = EntityNode(name=spec["source"]["name"], group_id=group, labels=["Entity", spec["source"]["label"]])
        target = EntityNode(name=spec["target"]["name"], group_id=group, labels=["Entity", spec["target"]["label"]])
        edge = EntityEdge(
            group_id=group, source_node_uuid=source.uuid, target_node_uuid=target.uuid,
            name=spec["relation"], fact=spec["fact"], episodes=[], created_at=datetime.now(timezone.utc),
            valid_at=when, reference_time=when,
            attributes={"recorded_by": episode["author"], "context_episode_id": episode["id"]},
        )
        result = await self.graphiti.add_triplet(source, edge, target)
        edges = getattr(result, "edges", None) or [edge]
        return edges[0].uuid

    # ---- reading --------------------------------------------------------------------------------

    async def recall(self, query, group_ids=None, limit=12, now=None):
        from graphiti_core.search.search_filters import ComparisonOperator, DateFilter, SearchFilters

        now = now or datetime.now(timezone.utc)
        unset = [[DateFilter(comparison_operator=ComparisonOperator.is_null)]]
        current = await self.graphiti.search(
            query, group_ids=group_ids, num_results=limit,
            search_filter=SearchFilters(invalid_at=unset, expired_at=unset),
        )
        history = await self.graphiti.search(query, group_ids=group_ids, num_results=limit)
        return self.present(current, history, now)

    def present(self, current, history, now):
        """Merges the two searches into facts with their sources, dates and ageing."""
        seen, ordered = set(), []
        for edge in list(current) + list(history):
            if edge.uuid not in seen:
                seen.add(edge.uuid)
                ordered.append(edge)
        sources = self.store.episodes_for_graph({uuid for edge in ordered for uuid in (edge.episodes or [])})
        stale_after = timedelta(days=self.settings.stale_after_days)
        facts = []
        for edge in ordered:
            retired = bool(edge.invalid_at or edge.expired_at)
            since = _utc(edge.valid_at) or _utc(edge.created_at)
            ageing = self.profile.ageing(edge.name)
            attributes = edge.attributes or {}
            facts.append({
                "id": edge.uuid,
                "fact": edge.fact,
                "relation": edge.name,
                "group": edge.group_id,
                "status": "retired" if retired else "current",
                "true_from": _day(edge.valid_at),
                "true_until": _day(edge.invalid_at),
                "recorded": _day(edge.created_at),
                "ageing": ageing,
                "check_live": (not retired and ageing == "volatile" and since is not None and now - since > stale_after),
                "retired_note": attributes.get("retired_note"),
                "sources": [
                    {"event": src["id"], "kind": src["kind"], "by": src["author"], "trust": src["trust"],
                     "title": src["name"], "date": _day(src["reference_time"]),
                     **({"where": src["source_description"]} if src.get("source") else {})}
                    for uuid in (edge.episodes or []) if (src := sources.get(uuid))
                ] or ([{"by": attributes["recorded_by"], "kind": "known fact"}] if attributes.get("recorded_by") else []),
            })
        return facts

    # ---- correcting -----------------------------------------------------------------------------

    async def correct(self, fact_id, action, note, person, replacement=None):
        """Retires or restores one fact, and optionally records the right one as a new event."""
        from graphiti_core.edges import EntityEdge

        if action not in ("retire", "restore"):
            raise ValueError("action must be 'retire' or 'restore'")
        driver = self.graphiti.driver
        edge = await EntityEdge.get_by_uuid(driver, fact_id)
        await edge.load_fact_embedding(driver)
        now = datetime.now(timezone.utc)
        if action == "retire":
            edge.invalid_at = edge.invalid_at or now
            edge.expired_at = now
            edge.attributes = {**(edge.attributes or {}), "retired_by": person, "retired_note": note}
        else:
            edge.invalid_at = None
            edge.expired_at = None
            edge.attributes = {**(edge.attributes or {}), "restored_by": person, "restored_note": note}
        await edge.save(driver)
        episode_id = None
        if replacement:
            episode_id = self.store.queue_episode(
                group_id=edge.group_id, kind="correction", trust="high", author=person,
                name=f"Correction by {person}",
                body=(f"Correction recorded by {person} on {now.date().isoformat()}: {replacement}\n"
                      f"This replaces the earlier statement \"{edge.fact}\". Reason: {note}"),
                source_description=f"correction by {person}",
            )
        self.store.add_correction(person, "replace" if replacement else action, note, fact_id, replacement, episode_id)
        return {"fact": edge.fact, "action": action, "replacement_event": episode_id}
