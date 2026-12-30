"""Unit tests for SCHOLARDOCX-0261: Advisor Atlas data cleanup, fail-fast, and Hunt aggregator detection."""
from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.services.advisor_atlas.analysis import (
    analyze_professor_specialists,
    deterministic_analysis,
)
from app.services.advisor_atlas.professor_facts import (
    _institution_in,
    extract_topics,
    sanitize_scraped_text,
)
from app.services.advisor_atlas.professor_research import discover_profile_links
from app.services.scholarship_deep_hunt_graph import _is_aggregator_url


def test_sanitize_scraped_text_strips_html_comments_and_pure_chrome():
    raw = (
        "Research interests: Energy Efficiency <!--THE END--> "
        "output: Contribution to journal › Article › Scientific "
        "Open AccessFile9 Citations (Scopus)121 Downloads (Pure) "
        "Parallel Computing."
    )
    cleaned = sanitize_scraped_text(raw)
    assert "<!--" not in cleaned
    assert "THE END" not in cleaned
    assert "Citations (Scopus)" not in cleaned
    assert "Downloads (Pure)" not in cleaned
    assert "Energy Efficiency" in cleaned
    assert "Parallel Computing" in cleaned


def test_institution_in_preserves_unicode_diacritics():
    assert _institution_in("Professor at Åbo Akademi University in Turku.") == "Åbo Akademi University"
    assert _institution_in("Professor at Universität Zürich.") == "Universität Zürich"


def test_extract_topics_filters_citation_and_date_noise():
    raw = (
        "Parallel Computing, Energy Efficiency in Computing, "
        "T. W, H. & Izhak, May 2026, In: Energy, AI. 24, 100724, tree-based modelsLafond"
    )
    topics = extract_topics(raw)
    assert "Parallel Computing" in topics
    assert "Energy Efficiency in Computing" in topics
    for noisy in ("T. W", "H. & Izhak", "May 2026", "In: Energy", "AI. 24", "100724", "tree-based modelsLafond"):
        assert noisy not in topics


def test_deterministic_analysis_cleans_funding_and_methods():
    candidate = {"display_name": "Sebastien Lafond", "institution": "Åbo Akademi University"}
    sources = [
        {
            "title": "Sebastien Lafond",
            "url": "https://research.abo.fi/en/persons/sebastien-lafond",
            "content": (
                "We are recruiting PhD students for Fall 2027 with grant funding for "
                "LLM and energy-efficient edge computing. <!--THE END-->"
            ),
        }
    ]
    profile = {
        "interests": ["LLM", "energy-efficient computing"],
        "degree_target": "PhD",
        "intake_term": "Fall 2027",
    }
    result = deterministic_analysis(candidate, sources, profile)

    funding_summary = result["candidate"]["intelligence"]["funding"]["summary"]
    assert "recruiting language" not in funding_summary.lower()
    assert "grant" in funding_summary.lower() or "funded" in funding_summary.lower()

    methods = result["dossier"]["method_bridge"]["matching_methods"]
    assert "2027" not in methods
    assert "fall" not in methods
    assert "<!--" not in result["candidate"]["research_summary"]


def test_discover_profile_links_dedupes_language_mirrors_and_skips_news():
    sources = [
        {
            "title": "Sebastien Lafond - Åbo Akademi University",
            "url": "https://research.abo.fi/en/persons/sebastien-lafond/",
            "content": "Sebastien Lafond research profile",
            "source_kind": "official_profile",
        },
        {
            "title": "Sebastien Lafond - Åbo Akademi",
            "url": "https://research.abo.fi/sv/persons/sebastien-lafond",
            "content": "Sebastien Lafond research profile",
            "source_kind": "profiles",
        },
        {
            "title": "EU Invests €3.6 Million in Maritime AI",
            "url": "https://www.abo.fi/en/news/eu-invests-3-6-million/",
            "content": "Sebastien Lafond leads project",
            "source_kind": "identity",
        },
    ]
    profiles = discover_profile_links(sources, "Sebastien Lafond")
    all_urls = [profiles.get("personal_url")] + [p["url"] for p in profiles.get("other_profiles", [])]
    all_urls = [u for u in all_urls if u]
    # Language mirror should be deduplicated and /news/ press release excluded
    assert len(all_urls) == 1
    assert not any("/news/" in u for u in all_urls)


@pytest.mark.asyncio
async def test_analyze_professor_specialists_fails_fast_on_provider_error():
    ai_service = SimpleNamespace(
        settings=SimpleNamespace(glm_api_key="k", advisor_atlas_model="GLM-5.3", advisor_atlas_glm_model="GLM-5.3"),
        chat=AsyncMock(return_value={"mode": "provider-error", "answer": ""}),
    )
    sources = [
        {"source_kind": "identity", "title": "Profile", "url": "https://example.edu/p", "content": "AI"},
        {"source_kind": "publications", "title": "Pubs", "url": "https://example.edu/pubs", "content": "Paper"},
        {"source_kind": "funding", "title": "Grants", "url": "https://example.edu/grants", "content": "NSF"},
    ]
    usage: dict = {}
    res = await analyze_professor_specialists(
        ai_service,  # type: ignore[arg-type]
        {"display_name": "Ada Scholar"},
        sources,
        {},
        usage,
    )
    assert res == {}
    # Must stop after 1 failed call instead of burning all 4 passes sequentially
    assert ai_service.chat.await_count == 1
    assert usage["failed_ai_calls"] == 1


def test_is_aggregator_url():
    assert _is_aggregator_url("https://www.phdfinder.com/sweden/kth-ai") is True
    assert _is_aggregator_url("https://kth.se/en/studies/phd") is False
