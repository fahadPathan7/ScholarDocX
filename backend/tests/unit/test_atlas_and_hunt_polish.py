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


def test_discover_profile_links_rejects_wrong_platform_and_org_links():
    sources = [
        {
            "title": "Sebastien Lafond - Åbo Akademi University",
            "url": "https://research.abo.fi/en/persons/sebastien-lafond",
            "content": "Sebastien Lafond profile",
            "source_kind": "official_profile",
            "page": {
                "links": [
                    {"url": "https://github.com/features", "text": "GitHub"},
                    {"url": "https://github.com/abo-akademi", "text": "Abo Akademi"},
                    {"url": "https://orcid.org/signin", "text": "ORCID"},
                    {"url": "https://orcid.org/0000-0001-2345-6789", "text": "Coauthor Name"},
                    {"url": "https://fi.linkedin.com/in/someone-else", "text": "LinkedIn"},
                    {"url": "https://fi.linkedin.com/in/sebastien-lafond-123", "text": "Sebastien Lafond"},
                ]
            },
        },
        {
            "title": "https://research.abo.fi/en/organisations/information-technology",
            "url": "https://research.abo.fi/en/organisations/information-technology",
            "content": "Sebastien Lafond is a member of this organisation",
            "source_kind": "profiles",
        },
    ]
    profiles = discover_profile_links(sources, "Sebastien Lafond")
    assert profiles.get("github_url") is None
    assert profiles.get("orcid_url") is None
    assert profiles.get("linkedin_url") == "https://fi.linkedin.com/in/sebastien-lafond-123"
    assert not any("/organisations/" in p["url"] for p in profiles.get("other_profiles", []))


def test_create_run_request_allows_empty_research_interests():
    from app.api.advisor_atlas import CreateRunRequest

    dept_req = CreateRunRequest(
        mode="department",
        university_name="Åbo Akademi University",
        department="Computer Science",
    )
    assert dept_req.research_profile.interests == []

    prof_req = CreateRunRequest(
        mode="professor",
        professor_name="Sebastien Lafond",
        university_name="Åbo Akademi University",
        department="Computer Science",
    )
    assert prof_req.university_url is None
    assert prof_req.research_profile.interests == []


@pytest.mark.asyncio
async def test_agent_llm_complete_falls_back_across_providers_on_error():
    from app.services.agent_llm import AgentLLMClient

    calls: list[str] = []

    class FakeAi:
        settings = SimpleNamespace(
            glm_api_key="glm-k",
            groq_api_key="groq-k",
            gemini_api_key="",
            mistral_api_key="",
            advisor_atlas_model="GLM-5.3",
            advisor_atlas_glm_model="GLM-5.3",
        )

        async def chat(self, prompt, **kwargs):
            calls.append(kwargs["model"])
            if kwargs["model"].startswith("glm:"):
                return {"mode": "provider-error", "answer": ""}
            return {"mode": "groq-ok", "answer": '{"ok": true}'}

    client = AgentLLMClient(FakeAi(), default_model="glm:GLM-5.3")  # type: ignore[arg-type]
    resp = await client.complete("test", system_prompt="sys")
    assert resp["mode"] == "groq-ok"
    assert len(calls) == 2
    assert calls[0].startswith("glm:")
    assert calls[1].startswith("groq:")

    # Second call on the same AiService skips GLM immediately (failover memory)
    resp2 = await client.complete("test2", system_prompt="sys")
    assert resp2["mode"] == "groq-ok"
    assert len(calls) == 3
    assert calls[2].startswith("groq:")
