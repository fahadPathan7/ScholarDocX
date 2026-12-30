"""LangGraph StateGraph orchestration for Advisor Atlas runs (SCHOLARDOCX-0260).

Replaces the monolithic sequential orchestration in `AdvisorAtlasService.run`
with an explicit 4-node graph:

    START -> discover -> screen_candidates -> [deep_research] -> finalize -> END

Conditional edges short-circuit to END whenever the user cancels the run, and
skip `deep_research` for focused single-professor runs (which already execute
deep research during screening). Existing Postgres persistence via
`AdvisorAtlasRepository` remains the source of truth so no extra database
connection pools or checkpointer tables are required on Render's free tier.
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import logging
from typing import TYPE_CHECKING, Any, Literal, TypedDict

from langgraph.graph import END, START, StateGraph

from app.services import ai_tokens
from app.services.advisor_atlas.discovery import build_discovery_action_center

if TYPE_CHECKING:  # pragma: no cover
    from app.services.advisor_atlas.service import AdvisorAtlasService

logger = logging.getLogger(__name__)

MAX_CANDIDATES_PER_RUN = 80
SCREENING_CONCURRENCY = 4


class AdvisorAtlasState(TypedDict):
    """State passed across Advisor Atlas LangGraph nodes."""

    run_id: str
    user_id: str
    run: dict[str, Any]
    candidates: list[dict[str, Any]]
    discovery_sources: list[dict[str, Any]]
    completed_count: int
    cancelled: bool


def build_advisor_atlas_graph(service: "AdvisorAtlasService"):
    """Compile the LangGraph StateGraph for one Advisor Atlas run."""

    async def discover(state: AdvisorAtlasState) -> dict[str, Any]:
        run_id = state["run_id"]
        run = state["run"]
        service.repository.update_run(
            run_id,
            status="running",
            current_stage="resolving",
            started_at=datetime.now(timezone.utc).isoformat(),
            progress_json={
                "completed": 0,
                "total": None,
                "message": "Resolving the institution and search scope",
            },
        )
        discovery_usage = service._new_usage()
        candidates, discovery_sources = await service._discover_candidates(run, discovery_usage)
        if service.repository.is_cancelled(run_id):
            return {"cancelled": True, "candidates": [], "discovery_sources": discovery_sources}
        if not candidates:
            raise ValueError(
                "No professor candidates were discovered. Add an official department URL "
                "or use Focused Dossier with a professor name."
            )
        candidates = candidates[:MAX_CANDIDATES_PER_RUN]
        service.repository.update_run(
            run_id,
            current_stage="profiles",
            progress_json={
                "completed": 0,
                "total": len(candidates),
                "message": f"Building {len(candidates)} evidence-backed advisor dossiers",
            },
        )
        return {
            "candidates": candidates,
            "discovery_sources": discovery_sources,
            "cancelled": False,
        }

    async def screen_candidates(state: AdvisorAtlasState) -> dict[str, Any]:
        run_id = state["run_id"]
        user_id = state["user_id"]
        run = state["run"]
        candidates = state["candidates"]
        discovery_sources = state["discovery_sources"]

        completed = 0
        semaphore = asyncio.Semaphore(SCREENING_CONCURRENCY)

        async def screen_one(candidate: dict[str, Any]) -> None:
            nonlocal completed
            async with semaphore:
                if service.repository.is_cancelled(run_id):
                    return
                try:
                    await service._process_candidate(
                        run,
                        user_id,
                        candidate,
                        discovery_sources,
                        deep=run["mode"] == "professor",
                    )
                except ai_tokens.OutOfTokens:
                    raise
                except Exception:
                    if run["mode"] == "professor":
                        raise
                    logger.exception(
                        "Candidate screening failed for %s",
                        candidate.get("display_name"),
                    )
                completed += 1
                service.repository.update_run(
                    run_id,
                    current_stage="matching",
                    progress_json={
                        "completed": completed,
                        "total": len(candidates),
                        "message": f"Completed {candidate['display_name']}",
                    },
                )

        await asyncio.gather(
            *(asyncio.create_task(screen_one(candidate)) for candidate in candidates)
        )
        return {
            "completed_count": completed,
            "cancelled": bool(service.repository.is_cancelled(run_id)),
        }

    async def deep_research(state: AdvisorAtlasState) -> dict[str, Any]:
        run_id = state["run_id"]
        await service._deep_research_discovery(
            state["run"],
            run_id,
            state["user_id"],
            state["discovery_sources"],
        )
        return {"cancelled": bool(service.repository.is_cancelled(run_id))}

    async def finalize(state: AdvisorAtlasState) -> dict[str, Any]:
        run_id = state["run_id"]
        user_id = state["user_id"]
        run_result = service.repository.get_run(run_id, user_id)
        action_center = build_discovery_action_center(
            run_result["candidates"],
            state["discovery_sources"],
            state["run"],
        )
        service.repository.update_run(
            run_id,
            status="completed",
            current_stage="completed",
            completed_at=datetime.now(timezone.utc).isoformat(),
            action_center_json=action_center,
            progress_json={
                "completed": state["completed_count"],
                "total": len(state["candidates"]),
                "message": "Advisor Atlas is ready",
            },
        )
        return {}

    def route_after_discover(
        state: AdvisorAtlasState,
    ) -> Literal["screen_candidates", "__end__"]:
        return END if state.get("cancelled") else "screen_candidates"

    def route_after_screen(
        state: AdvisorAtlasState,
    ) -> Literal["deep_research", "finalize", "__end__"]:
        if state.get("cancelled"):
            return END
        if state["run"].get("mode") == "professor":
            return "finalize"
        return "deep_research"

    def route_after_deep(
        state: AdvisorAtlasState,
    ) -> Literal["finalize", "__end__"]:
        return END if state.get("cancelled") else "finalize"

    graph = StateGraph(AdvisorAtlasState)
    graph.add_node("discover", discover)
    graph.add_node("screen_candidates", screen_candidates)
    graph.add_node("deep_research", deep_research)
    graph.add_node("finalize", finalize)

    graph.add_edge(START, "discover")
    graph.add_conditional_edges(
        "discover",
        route_after_discover,
        {"screen_candidates": "screen_candidates", END: END},
    )
    graph.add_conditional_edges(
        "screen_candidates",
        route_after_screen,
        {"deep_research": "deep_research", "finalize": "finalize", END: END},
    )
    graph.add_conditional_edges(
        "deep_research",
        route_after_deep,
        {"finalize": "finalize", END: END},
    )
    graph.add_edge("finalize", END)
    return graph.compile()


async def run_advisor_atlas_graph(
    service: "AdvisorAtlasService",
    run: dict[str, Any],
    run_id: str,
    user_id: str,
) -> AdvisorAtlasState:
    """Invoke the compiled Advisor Atlas LangGraph workflow for one run."""
    initial_state: AdvisorAtlasState = {
        "run_id": run_id,
        "user_id": user_id,
        "run": run,
        "candidates": [],
        "discovery_sources": [],
        "completed_count": 0,
        "cancelled": False,
    }
    compiled = build_advisor_atlas_graph(service)
    return await compiled.ainvoke(initial_state)
