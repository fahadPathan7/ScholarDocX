"""LangGraph StateGraph orchestration for Scholarship Deep Hunt (SCHOLARDOCX-0260).

Models the 5-stage scholarship discovery funnel as an explicit StateGraph:

    START -> plan_queries -> search_and_filter -> crawl_pages -> extract_details -> score_and_finalize -> END

Conditional edges short-circuit to END when the run is cancelled or when hard
filters leave zero on-target candidates (completing the run cleanly without
spending crawl/extraction credits). Existing Postgres persistence via
`ScholarshipDeepHuntRepository` remains the source of truth.
"""
from __future__ import annotations

from datetime import datetime, timezone
import logging
from typing import TYPE_CHECKING, Any, Literal, TypedDict
from urllib.parse import urlparse

import httpx
from langgraph.graph import END, START, StateGraph

from app.services.advisor_atlas.crawler import canonicalize_url

_AGGREGATOR_HOSTS: frozenset[str] = frozenset({
    "phdfinder.com",
    "scholars4dev.com",
    "opportunitiescorners.com",
    "scholarshippositions.com",
    "opportunitiesforafricans.com",
    "afterschoolafrica.com",
    "youthop.com",
    "scholarshipsads.com",
    "globalscholarships.com",
})
MAX_PRIMARY_SOURCE_HOPS = 3


def _is_aggregator_url(url: str) -> bool:
    host = urlparse(url or "").netloc.lower().removeprefix("www.")
    return any(host == agg or host.endswith(f".{agg}") for agg in _AGGREGATOR_HOSTS)
from app.services.news_filter_rules import (
    conflicts_with_destinations,
    conflicts_with_fields,
)
from app.services.news_service import (
    _has_explicit_closed_status,
    _is_stale_cycle,
)
from app.services.scholarship_catalog import normalize_url
from app.services.scholarship_extraction import scholarship_extraction_service

if TYPE_CHECKING:  # pragma: no cover
    from app.services.scholarship_deep_hunt import ScholarshipDeepHuntService

logger = logging.getLogger(__name__)


class DeepHuntState(TypedDict):
    """State passed across Scholarship Deep Hunt LangGraph nodes."""

    run_id: str
    user_id: str
    run: dict[str, Any]
    queries: list[str]
    field_synonyms: list[str]
    ranked_results: list[dict[str, Any]]
    total_scanned: int
    total_filtered: int
    crawled_pages: dict[str, dict[str, Any]]
    extracted_items: list[dict[str, Any]]
    cancelled: bool
    no_matches: bool


def build_deep_hunt_graph(service: "ScholarshipDeepHuntService", *, billing_session):
    """Compile the LangGraph StateGraph for one Scholarship Deep Hunt run."""
    from app.services.scholarship_deep_hunt import (
        MAX_CRAWL_PAGES,
        MAX_EXTRACTIONS,
        MAX_RESULTS_PER_PASS,
        _dedup_key,
        _is_acceptable,
        _is_better_candidate,
        all_deadlines_passed,
        focused_excerpt,
    )

    async def plan_queries(state: DeepHuntState) -> dict[str, Any]:
        run_id = state["run_id"]
        service.repository.update_run(
            run_id,
            status="running",
            current_stage="planning",
            started_at=datetime.now(timezone.utc).isoformat(),
            progress_json={
                "completed": 0,
                "total": None,
                "message": "Planning search passes",
                "sources_scanned": 0,
                "sources_filtered": 0,
                "opportunities_extracted": 0,
            },
        )
        queries, field_synonyms = await service._plan_queries(state["run"])
        return {
            "queries": queries,
            "field_synonyms": field_synonyms,
            "cancelled": bool(service.repository.is_cancelled(run_id)),
        }

    async def search_and_filter(state: DeepHuntState) -> dict[str, Any]:
        run_id = state["run_id"]
        user_id = state["user_id"]
        run = state["run"]
        queries = state["queries"]

        service.repository.update_run(
            run_id,
            current_stage="searching",
            progress_json={
                "completed": 0,
                "total": len(queries),
                "message": "Searching for opportunities",
                "sources_scanned": 0,
                "sources_filtered": 0,
                "opportunities_extracted": 0,
            },
        )
        from app.services.ai_tokens import (
            charge_flat_fee,
            get_brave_call_cost_per_hit_usd,
            load_user_dict,
        )
        from app.services.search_cache import cache_get, cache_put, make_key

        per_hit_cost = get_brave_call_cost_per_hit_usd(billing_session)
        results: dict[str, dict[str, Any]] = {}
        total_scanned = 0
        for index, query in enumerate(queries):
            if service.repository.is_cancelled(run_id):
                return {"cancelled": True, "total_scanned": total_scanned}
            cache_key = make_key(user_id, "brave", query.strip().casefold(), MAX_RESULTS_PER_PASS)
            pass_items = cache_get(cache_key)
            cache_hit = pass_items is not None
            if not cache_hit:
                pass_items = await service._brave_search(query, MAX_RESULTS_PER_PASS)
                cache_put(cache_key, pass_items)
            hits_this_pass = len(pass_items)
            if hits_this_pass > 0 and not cache_hit:
                charge_flat_fee(
                    load_user_dict(user_id, billing_session),
                    billing_session,
                    hits_this_pass * per_hit_cost,
                    source="scholarship_hunt_hit",
                )
            total_scanned += hits_this_pass
            for item in pass_items:
                canon = canonicalize_url(item["url"])
                if canon not in results:
                    results[canon] = item
            service.repository.update_run(
                run_id,
                progress_json={
                    "completed": index + 1,
                    "total": len(queries),
                    "message": f"Completed search pass {index + 1} of {len(queries)}",
                    "sources_scanned": total_scanned,
                    "sources_filtered": 0,
                    "opportunities_extracted": 0,
                },
            )

        selected_destinations = run.get("destinations") or []
        selected_fields_raw = run.get("fields_of_study")
        selected_fields = (
            [selected_fields_raw]
            if isinstance(selected_fields_raw, str) and selected_fields_raw
            else []
        )
        today = datetime.now(timezone.utc).date()
        filtered: dict[str, dict[str, Any]] = {}
        for canon, item in results.items():
            article = {
                "title": item.get("title") or "",
                "description": item.get("content") or item.get("description") or "",
                "content": item.get("content") or "",
                "link": item.get("url") or "",
            }
            if _has_explicit_closed_status(article):
                continue
            if _is_stale_cycle(article, today):
                continue
            if selected_destinations and conflicts_with_destinations(article, selected_destinations):
                continue
            if selected_fields and conflicts_with_fields(article, selected_fields):
                continue
            filtered[canon] = item

        total_filtered = len(filtered)
        ranked_results = sorted(
            filtered.values(),
            key=lambda item: item.get("score") or item.get("_search_score") or 0,
            reverse=True,
        )
        if service.repository.is_cancelled(run_id):
            return {
                "cancelled": True,
                "total_scanned": total_scanned,
                "total_filtered": total_filtered,
                "ranked_results": ranked_results,
            }
        if not ranked_results:
            service.repository.update_run(
                run_id,
                status="completed",
                current_stage="completed",
                completed_at=datetime.now(timezone.utc).isoformat(),
                result_count=0,
                progress_json={
                    "completed": len(queries),
                    "total": len(queries),
                    "message": "No on-target opportunities matched your filters.",
                    "sources_scanned": total_scanned,
                    "sources_filtered": total_filtered,
                    "opportunities_extracted": 0,
                },
            )
            return {
                "ranked_results": [],
                "total_scanned": total_scanned,
                "total_filtered": total_filtered,
                "no_matches": True,
                "cancelled": False,
            }
        return {
            "ranked_results": ranked_results,
            "total_scanned": total_scanned,
            "total_filtered": total_filtered,
            "no_matches": False,
            "cancelled": False,
        }

    async def crawl_pages(state: DeepHuntState) -> dict[str, Any]:
        run_id = state["run_id"]
        crawl_targets = state["ranked_results"][:MAX_CRAWL_PAGES]
        total_scanned = state["total_scanned"]
        total_filtered = state["total_filtered"]

        service.repository.update_run(
            run_id,
            current_stage="crawling",
            progress_json={
                "completed": 0,
                "total": len(crawl_targets),
                "message": f"Inspecting {len(crawl_targets)} pages",
                "sources_scanned": total_scanned,
                "sources_filtered": total_filtered,
                "opportunities_extracted": 0,
            },
        )
        crawled_pages: dict[str, dict[str, Any]] = {}
        for index, item in enumerate(crawl_targets):
            if service.repository.is_cancelled(run_id):
                return {"crawled_pages": crawled_pages, "cancelled": True}
            try:
                page = await service.crawler.fetch(item["url"])
                crawled_pages[canonicalize_url(item["url"])] = page
            except (httpx.HTTPError, PermissionError, ValueError) as exc:
                logger.info("Scholarship Hunt crawl skipped for %s: %s", item["url"], exc)
            service.repository.update_run(
                run_id,
                progress_json={
                    "completed": index + 1,
                    "total": len(crawl_targets),
                    "message": f"Inspected {index + 1} of {len(crawl_targets)} pages",
                    "sources_scanned": total_scanned,
                    "sources_filtered": total_filtered,
                    "opportunities_extracted": 0,
                },
            )
        return {
            "crawled_pages": crawled_pages,
            "cancelled": bool(service.repository.is_cancelled(run_id)),
        }

    async def extract_details(state: DeepHuntState) -> dict[str, Any]:
        run_id = state["run_id"]
        extraction_targets = state["ranked_results"][:MAX_EXTRACTIONS]
        crawled_pages = state["crawled_pages"]
        total_scanned = state["total_scanned"]
        total_filtered = state["total_filtered"]

        service.repository.update_run(
            run_id,
            current_stage="extracting",
            progress_json={
                "completed": 0,
                "total": len(extraction_targets),
                "message": f"Extracting structured details from {len(extraction_targets)} sources",
                "sources_scanned": total_scanned,
                "sources_filtered": total_filtered,
                "opportunities_extracted": 0,
            },
        )
        extracted_items: list[dict[str, Any]] = []
        primary_hops_used = 0
        for index, item in enumerate(extraction_targets):
            if service.repository.is_cancelled(run_id):
                return {"extracted_items": extracted_items, "cancelled": True}
            page = crawled_pages.get(canonicalize_url(item["url"]))
            if page:
                source_url = page["url"]
                source_title = page["title"] or item.get("title", "")
                source_snippet = focused_excerpt(page["text"] or "")
            else:
                source_url = item["url"]
                source_title = item.get("title", "")
                source_snippet = (item.get("content") or "")[:3000]

            extracted = await scholarship_extraction_service.extract(
                service.ai_service,
                source_url=source_url,
                source_title=source_title,
                source_snippet=source_snippet,
            )

            # Bounded 1-hop primary-source upgrade (SCHOLARDOCX-0261): when an
            # aggregator page links to an official application_url on another
            # domain and is missing deadlines or sponsor details, crawl that
            # official page once (sequential, capped at MAX_PRIMARY_SOURCE_HOPS).
            app_url = str(extracted.get("application_url") or "").strip()
            if (
                primary_hops_used < MAX_PRIMARY_SOURCE_HOPS
                and _is_aggregator_url(source_url)
                and app_url.startswith(("http://", "https://"))
                and not _is_aggregator_url(app_url)
                and (not extracted.get("deadlines") or not extracted.get("sponsor"))
            ):
                primary_hops_used += 1
                try:
                    official_page = await service.crawler.fetch(app_url)
                    official_excerpt = focused_excerpt(official_page.get("text") or "")
                    if official_excerpt:
                        official_extracted = await scholarship_extraction_service.extract(
                            service.ai_service,
                            source_url=official_page["url"],
                            source_title=official_page.get("title") or source_title,
                            source_snippet=official_excerpt,
                        )
                        for field in ("deadlines", "requirements", "sponsor", "funding", "eligible_nationalities"):
                            if official_extracted.get(field) and not extracted.get(field):
                                extracted[field] = official_extracted[field]
                        source_url = official_page["url"]
                        source_title = official_page.get("title") or source_title
                except (httpx.HTTPError, PermissionError, ValueError) as exc:
                    logger.info("Primary-source hop skipped for %s: %s", app_url, exc)
            extracted_items.append(
                {
                    "extracted": extracted,
                    "source_url": source_url,
                    "source_title": source_title,
                    "tavily_score": float(item.get("score") or item.get("_search_score") or 0),
                }
            )
            service.repository.update_run(
                run_id,
                progress_json={
                    "completed": index + 1,
                    "total": len(extraction_targets),
                    "message": f"Extracted {index + 1} of {len(extraction_targets)} sources",
                    "sources_scanned": total_scanned,
                    "sources_filtered": total_filtered,
                    "opportunities_extracted": index + 1,
                },
            )
        return {
            "extracted_items": extracted_items,
            "cancelled": bool(service.repository.is_cancelled(run_id)),
        }

    async def score_and_finalize(state: DeepHuntState) -> dict[str, Any]:
        run_id = state["run_id"]
        run = state["run"]
        extracted_items = state["extracted_items"]
        extraction_targets = state["ranked_results"][:MAX_EXTRACTIONS]
        selected_destinations = run.get("destinations") or []
        today = datetime.now(timezone.utc).date()

        well_formed = [
            e["extracted"] for e in extracted_items if e["extracted"].get("canonical_name")
        ]
        relevance_scores: list[float] = []
        if well_formed:
            relevance_scores = await service.relevance_filter.score(
                str(run.get("goal") or ""),
                well_formed,
                ai_service=service.ai_service,
                field_synonyms=state["field_synonyms"],
                degree_level=run.get("degree_level"),
                filters={
                    "degree_level": run.get("degree_level"),
                    "destinations": selected_destinations,
                    "field_of_study": run.get("fields_of_study"),
                    "intake_term": run.get("intake_term"),
                },
            )

        score_by_url: dict[str, float] = {}
        score_iter = iter(relevance_scores)
        for entry in extracted_items:
            ext = entry["extracted"]
            if ext.get("canonical_name"):
                score_by_url[entry["source_url"]] = next(score_iter, 0.0)
            else:
                score_by_url[entry["source_url"]] = 0.0

        best_by_key: dict[str, dict[str, Any]] = {}
        for entry in extracted_items:
            extracted = entry["extracted"]
            source_url = entry["source_url"]
            relevance = score_by_url.get(source_url, 0.0)
            if not _is_acceptable(extracted, relevance_score=relevance):
                continue
            stated = extracted.get("destination_countries") or []
            if selected_destinations and stated and conflicts_with_destinations(
                {"title": "", "description": "; ".join(map(str, stated)), "content": "", "link": ""},
                selected_destinations,
            ):
                continue
            if all_deadlines_passed(extracted, today):
                continue
            key = _dedup_key(extracted["canonical_name"])
            candidate = {**entry, "relevance": relevance}
            current = best_by_key.get(key)
            if current is None or _is_better_candidate(candidate, current):
                best_by_key[key] = candidate

        results: list[dict[str, Any]] = []
        for candidate in best_by_key.values():
            extracted = candidate["extracted"]
            funding = extracted.get("funding") or {}
            results.append(
                {
                    "normalized_url": normalize_url(candidate["source_url"]),
                    "source_url": candidate["source_url"],
                    "source_title": candidate["source_title"],
                    "relevance_score": round(candidate["relevance"], 3),
                    "canonical_name": extracted.get("canonical_name"),
                    "sponsor": extracted.get("sponsor"),
                    "degree_levels": extracted.get("degree_levels") or [],
                    "fields_of_study": extracted.get("fields_of_study") or [],
                    "destination_countries": extracted.get("destination_countries") or [],
                    "eligible_nationalities": extracted.get("eligible_nationalities") or [],
                    "funding": funding,
                    "deadlines": extracted.get("deadlines") or [],
                    "requirements": extracted.get("requirements") or [],
                    "application_url": extracted.get("application_url"),
                }
            )
        accepted = len(results)

        if service.repository.is_cancelled(run_id):
            return {"cancelled": True}

        service.repository.update_run(
            run_id,
            status="completed",
            current_stage="completed",
            completed_at=datetime.now(timezone.utc).isoformat(),
            result_count=accepted,
            results_json=results,
            progress_json={
                "completed": len(extraction_targets),
                "total": len(extraction_targets),
                "message": f"Found {accepted} opportunit{'y' if accepted == 1 else 'ies'}",
                "sources_scanned": state["total_scanned"],
                "sources_filtered": state["total_filtered"],
                "opportunities_extracted": accepted,
            },
        )
        return {}

    def route_after_plan(
        state: DeepHuntState,
    ) -> Literal["search_and_filter", "__end__"]:
        return END if state.get("cancelled") else "search_and_filter"

    def route_after_search(
        state: DeepHuntState,
    ) -> Literal["crawl_pages", "__end__"]:
        if state.get("cancelled") or state.get("no_matches"):
            return END
        return "crawl_pages"

    def route_after_crawl(
        state: DeepHuntState,
    ) -> Literal["extract_details", "__end__"]:
        return END if state.get("cancelled") else "extract_details"

    def route_after_extract(
        state: DeepHuntState,
    ) -> Literal["score_and_finalize", "__end__"]:
        return END if state.get("cancelled") else "score_and_finalize"

    graph = StateGraph(DeepHuntState)
    graph.add_node("plan_queries", plan_queries)
    graph.add_node("search_and_filter", search_and_filter)
    graph.add_node("crawl_pages", crawl_pages)
    graph.add_node("extract_details", extract_details)
    graph.add_node("score_and_finalize", score_and_finalize)

    graph.add_edge(START, "plan_queries")
    graph.add_conditional_edges(
        "plan_queries",
        route_after_plan,
        {"search_and_filter": "search_and_filter", END: END},
    )
    graph.add_conditional_edges(
        "search_and_filter",
        route_after_search,
        {"crawl_pages": "crawl_pages", END: END},
    )
    graph.add_conditional_edges(
        "crawl_pages",
        route_after_crawl,
        {"extract_details": "extract_details", END: END},
    )
    graph.add_conditional_edges(
        "extract_details",
        route_after_extract,
        {"score_and_finalize": "score_and_finalize", END: END},
    )
    graph.add_edge("score_and_finalize", END)
    return graph.compile()


async def run_deep_hunt_graph(
    service: "ScholarshipDeepHuntService",
    run: dict[str, Any],
    run_id: str,
    user_id: str,
    *,
    billing_session,
) -> DeepHuntState:
    """Invoke the compiled Scholarship Deep Hunt LangGraph workflow."""
    initial_state: DeepHuntState = {
        "run_id": run_id,
        "user_id": user_id,
        "run": run,
        "queries": [],
        "field_synonyms": [],
        "ranked_results": [],
        "total_scanned": 0,
        "total_filtered": 0,
        "crawled_pages": {},
        "extracted_items": [],
        "cancelled": False,
        "no_matches": False,
    }
    compiled = build_deep_hunt_graph(service, billing_session=billing_session)
    return await compiled.ainvoke(initial_state)
