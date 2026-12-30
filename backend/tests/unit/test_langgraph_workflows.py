"""Unit tests for LangGraph StateGraph workflows (SCHOLARDOCX-0260)."""
from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.services.advisor_atlas.graph import run_advisor_atlas_graph
from app.services.scholarship_deep_hunt_graph import run_deep_hunt_graph


class _FakeAtlasService:
    def __init__(self, *, cancel_after_discover: bool = False):
        self.cancel_after_discover = cancel_after_discover
        self.discover_called = False
        self.screened: list[str] = []
        self.deep_called = False
        self.updates: list[dict] = []

        self.repository = MagicMock()
        self.repository.is_cancelled.side_effect = self._is_cancelled
        self.repository.update_run.side_effect = lambda run_id, **kw: self.updates.append(kw)
        self.repository.get_run.return_value = {"candidates": []}

    def _is_cancelled(self, run_id: str) -> bool:
        return self.cancel_after_discover and self.discover_called

    def _new_usage(self) -> dict:
        return {"ai_calls": 0, "credits_charged": 0}

    async def _discover_candidates(self, run, usage):
        self.discover_called = True
        return (
            [{"display_name": "Prof. Ada", "id": "c1"}],
            [{"url": "https://example.edu/dept", "title": "Dept"}],
        )

    async def _process_candidate(self, run, user_id, candidate, discovery_sources, deep=False):
        self.screened.append(f"{candidate['display_name']}:deep={deep}")

    async def _deep_research_discovery(self, run, run_id, user_id, discovery_sources):
        self.deep_called = True


@pytest.mark.asyncio
async def test_advisor_atlas_graph_professor_mode_skips_deep_discovery():
    svc = _FakeAtlasService()
    await run_advisor_atlas_graph(
        svc,  # type: ignore[arg-type]
        {"mode": "professor", "university_name": "MIT"},
        "run-1",
        "user-1",
    )

    assert svc.screened == ["Prof. Ada:deep=True"]
    assert svc.deep_called is False
    assert svc.updates[-1]["status"] == "completed"


@pytest.mark.asyncio
async def test_advisor_atlas_graph_discovery_mode_runs_deep_research():
    svc = _FakeAtlasService()
    await run_advisor_atlas_graph(
        svc,  # type: ignore[arg-type]
        {"mode": "department", "university_name": "MIT"},
        "run-2",
        "user-1",
    )

    assert svc.screened == ["Prof. Ada:deep=False"]
    assert svc.deep_called is True
    assert svc.updates[-1]["status"] == "completed"


@pytest.mark.asyncio
async def test_advisor_atlas_graph_short_circuits_on_cancel():
    svc = _FakeAtlasService(cancel_after_discover=True)
    await run_advisor_atlas_graph(
        svc,  # type: ignore[arg-type]
        {"mode": "department", "university_name": "MIT"},
        "run-3",
        "user-1",
    )

    assert svc.discover_called is True
    assert svc.screened == []
    assert svc.deep_called is False


@pytest.mark.asyncio
async def test_deep_hunt_graph_short_circuits_when_no_matches(monkeypatch):
    import app.services.ai_tokens as ai_tokens
    import app.services.search_cache as search_cache

    monkeypatch.setattr(ai_tokens, "get_brave_call_cost_per_hit_usd", lambda session: 0.015)
    monkeypatch.setattr(ai_tokens, "charge_flat_fee", lambda *a, **kw: None)
    monkeypatch.setattr(ai_tokens, "load_user_dict", lambda uid, s: {"id": uid})
    monkeypatch.setattr(search_cache, "cache_get", lambda k: None)
    monkeypatch.setattr(search_cache, "cache_put", lambda k, v: None)

    updates: list[dict] = []
    crawler = MagicMock()
    crawler.fetch = AsyncMock()

    svc = SimpleNamespace(
        repository=MagicMock(
            is_cancelled=MagicMock(return_value=False),
            update_run=MagicMock(side_effect=lambda run_id, **kw: updates.append(kw)),
        ),
        crawler=crawler,
        ai_service=MagicMock(),
        relevance_filter=MagicMock(score=AsyncMock(return_value=[])),
        _plan_queries=AsyncMock(return_value=(["cs phd scholarship"], ["computer science"])),
        _brave_search=AsyncMock(return_value=[]),
    )

    state = await run_deep_hunt_graph(
        svc,  # type: ignore[arg-type]
        {"goal": "CS PhD scholarship", "destinations": []},
        "dh-1",
        "user-1",
        billing_session=MagicMock(),
    )

    assert state["no_matches"] is True
    crawler.fetch.assert_not_awaited()
    assert updates[-1]["status"] == "completed"
    assert updates[-1]["result_count"] == 0


@pytest.mark.asyncio
async def test_deep_hunt_graph_short_circuits_on_cancel():
    updates: list[dict] = []
    brave = AsyncMock(return_value=[])
    svc = SimpleNamespace(
        repository=MagicMock(
            is_cancelled=MagicMock(return_value=True),
            update_run=MagicMock(side_effect=lambda run_id, **kw: updates.append(kw)),
        ),
        crawler=MagicMock(fetch=AsyncMock()),
        ai_service=MagicMock(),
        relevance_filter=MagicMock(score=AsyncMock(return_value=[])),
        _plan_queries=AsyncMock(return_value=(["cs phd"], [])),
        _brave_search=brave,
    )

    state = await run_deep_hunt_graph(
        svc,  # type: ignore[arg-type]
        {"goal": "CS PhD", "destinations": []},
        "dh-2",
        "user-1",
        billing_session=MagicMock(),
    )

    assert state["cancelled"] is True
    brave.assert_not_awaited()
