from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Any
from urllib.parse import urlparse

from app.services.advisor_atlas.crawler import EMAIL_PATTERN, canonicalize_url
from app.services.advisor_atlas.professor_facts import (
    build_enrichment,
    name_tokens,
)


PUBLICATION_BLOCKLIST = re.compile(
    r"\b(fully funded|phd position|phd opening|studentship|applykite|faculty member|"
    r"faculty profile|assistant professor|associate professor|professor of|"
    r"department of|research group|personal website|linkedin|google scholar)\b",
    re.IGNORECASE,
)
SCHOLARLY_SIGNAL = re.compile(
    r"\b(doi|journal|conference|proceedings|transactions|letters|symposium|"
    r"workshop|arxiv|springer|elsevier|wiley|acm|ieee|publication)\b",
    re.IGNORECASE,
)
PROFILE_HOSTS = {
    "linkedin.com": "linkedin_url",
    "scholar.google": "google_scholar_url",
    "orcid.org": "orcid_url",
    "semanticscholar.org": "semantic_scholar_url",
    "researchgate.net": "researchgate_url",
}
PROFILE_PLATFORM_HOSTS = (
    "linkedin.com",
    "scholar.google.",
    "orcid.org",
    "semanticscholar.org",
    "researchgate.net",
    "github.com",
)
PROFILE_BLOCKED_HOSTS = (
    "instagram.com",
    "facebook.com",
    "applykite.com",
    "adscientificindex.com",
)
SOURCE_PRIORITY = {
    "identity": 34,
    "profiles": 30,
    "research": 28,
    "publications": 32,
    "scholar_metrics": 31,
    "funding": 31,
    "recruitment": 29,
    "news_activity": 18,
    "official_profile": 36,
    "vision": 12,
}


def normalize_professor_research_voice(summary: str, professor_name: str) -> str:
    clean = re.sub(r"\s+", " ", summary or "").strip()
    if not clean:
        return ""
    _, surname = _name_parts(professor_name)
    reference = surname.title() if surname else "The professor"
    possessive = f"{reference}'" if reference.endswith("s") else f"{reference}'s"
    replacements = (
        (r"\bmy research\b", f"{possessive} research"),
        (r"\bmy work\b", f"{possessive} work"),
        (r"\bI am\b", f"{reference} is"),
        (r"\bI'm\b", f"{reference} is"),
        (r"\bI have\b", f"{reference} has"),
        (r"\bI focus\b", f"{reference} focuses"),
        (r"\bI work\b", f"{reference} works"),
        (r"\bI study\b", f"{reference} studies"),
    )
    for pattern, replacement in replacements:
        clean = re.sub(pattern, replacement, clean, flags=re.IGNORECASE)
    return clean


def professor_query_plan(
    candidate: dict[str, Any],
    run: dict[str, Any],
) -> list[dict[str, Any]]:
    name = candidate["display_name"]
    institution = candidate.get("institution") or run.get("university_name") or ""
    department = candidate.get("department") or run.get("department") or ""
    # SCHOLARDOCX-0188: was a hardcoded "2026 2025 2024 2023" / "2025 2026" —
    # correct only for as long as "today" stayed inside that literal window.
    # Compute relative to the actual current year so this doesn't go stale.
    current_year = datetime.now(timezone.utc).year
    recent_years = " ".join(str(current_year - offset) for offset in range(4))
    upcoming_years = " ".join(str(current_year + offset) for offset in range(2))
    return [
        {
            "kind": "identity",
            "query": (
                f'"{name}" "{institution}" {department} official faculty profile '
                "biography CV education appointment"
            ),
            "max_results": 10,
        },
        {
            "kind": "profiles",
            "query": (
                f'"{name}" "{institution}" personal website portfolio LinkedIn '
                '"Google Scholar" ORCID Semantic Scholar ResearchGate'
            ),
            "max_results": 10,
        },
        {
            "kind": "research",
            "query": (
                f'"{name}" "{institution}" research interests lab research group '
                "projects collaborators graduate students"
            ),
            "max_results": 10,
        },
        {
            "kind": "publications",
            "query": (
                f'"{name}" latest publications papers {recent_years} '
                "journal conference DOI"
            ),
            "max_results": 12,
        },
        {
            "kind": "scholar_metrics",
            "query": (
                f'"{name}" "Google Scholar" OR DBLP OR OpenAlex OR '
                '"Semantic Scholar" citations author profile h-index'
            ),
            "max_results": 8,
        },
        {
            "kind": "funding",
            "query": (
                f'"{name}" "{institution}" grant award funding funded project '
                "NSF NIH DOE sponsor principal investigator"
            ),
            "max_results": 10,
        },
        {
            "kind": "recruitment",
            "query": (
                f'"{name}" "{institution}" accepting recruiting seeking PhD students '
                "graduate assistant opening join lab application"
            ),
            "max_results": 10,
        },
        {
            "kind": "news_activity",
            "query": (
                f'"{name}" "{institution}" news announcement award appointment '
                f"keynote seminar talk {upcoming_years}"
            ),
            "max_results": 8,
        },
    ]


def candidate_source_relevance(source: dict[str, Any], candidate_name: str) -> bool:
    haystack = f"{source.get('title', '')} {source.get('content', '')}".lower()
    # Unicode-aware tokenisation. `[A-Za-z]` split "Jürgen Müller" into the
    # fragments "rgen"/"ller", so that professor's own sources failed this check
    # and were discarded before any extraction ran (SCHOLARDOCX-0182).
    name_parts = name_tokens(candidate_name)
    if not name_parts:
        return True
    return sum(part in haystack for part in name_parts) >= min(2, len(name_parts))


def candidate_excerpt(text: str, candidate_name: str, limit: int = 1800) -> str:
    clean = re.sub(r"\s+", " ", text or "").strip()
    if not clean:
        return ""
    matches = list(re.finditer(re.escape(candidate_name), clean, re.IGNORECASE))
    first_name, surname = _name_parts(candidate_name)
    if not matches and surname and len(surname) > 2:
        # The full name may not appear verbatim (initials, reordered directory
        # listings, "Dr. Noore"), but the surname almost always does. Anchoring
        # on it beats falling back to the head of the page, which on a shared
        # department page is somebody else's paragraph entirely.
        matches = list(
            re.finditer(rf"(?<![\w]){re.escape(surname)}(?![\w])", clean, re.IGNORECASE)
        )
    if not matches:
        return clean[:limit]
    best = max(
        matches,
        key=lambda match: _identity_window_score(
            clean[match.start() : match.start() + limit],
            first_name,
            surname,
        ),
    )
    excerpt = clean[best.start() : best.start() + limit]
    section_markers = (
        "Personnel Profile",
        "Profile picture",
    )
    boundaries = []
    for marker in section_markers:
        next_section = excerpt.lower().find(marker.lower(), 80)
        if next_section > 0:
            boundaries.append(next_section)
    return excerpt[: min(boundaries) if boundaries else len(excerpt)]


def source_score(source: dict[str, Any], institution: str | None = None) -> int:
    url = str(source.get("url") or "")
    host = urlparse(url).netloc.lower()
    kind = str(source.get("source_kind") or "")
    score = SOURCE_PRIORITY.get(kind, 10)
    if host.endswith(".edu") or ".edu." in host or host.endswith(".ac.uk"):
        score += 26
    if institution:
        tokens = [token for token in re.findall(r"[a-z0-9]+", institution.lower()) if len(token) > 3]
        if any(token in host for token in tokens):
            score += 18
    if any(value in host for value in ("doi.org", "ieee.org", "acm.org", "springer.com", "arxiv.org")):
        score += 18
    if any(value in host for value in ("applykite", "instagram.com", "facebook.com")):
        score -= 24
    provider_score = source.get("score")
    if isinstance(provider_score, (int, float)):
        score += round(provider_score * 12)
    return score


def select_crawl_targets(
    sources: list[dict[str, Any]],
    candidate_name: str,
    institution: str | None,
    limit: int = 10,
) -> list[dict[str, Any]]:
    targets = []
    seen: set[str] = set()
    blocked_hosts = ("linkedin.com", "instagram.com", "facebook.com", "x.com")
    for source in sorted(
        sources,
        key=lambda item: source_score(item, institution),
        reverse=True,
    ):
        url = str(source.get("url") or "")
        if not url or any(host in urlparse(url).netloc.lower() for host in blocked_hosts):
            continue
        if not candidate_source_relevance(source, candidate_name):
            continue
        canonical = canonicalize_url(url)
        if canonical in seen:
            continue
        targets.append(source)
        seen.add(canonical)
        if len(targets) == limit:
            break
    return targets


def select_evidence_sources(
    sources: list[dict[str, Any]],
    candidate_name: str,
    institution: str | None,
    limit: int = 12,
) -> list[dict[str, Any]]:
    ranked = sorted(
        (
            item
            for item in sources
            if item.get("url")
            and "example.invalid" not in str(item.get("url"))
            and candidate_source_relevance(item, candidate_name)
        ),
        key=lambda item: source_score(item, institution),
        reverse=True,
    )
    selected: list[dict[str, Any]] = []
    seen_urls: set[str] = set()
    seen_kinds: set[str] = set()
    for prefer_new_kind in (True, False):
        for item in ranked:
            canonical = canonicalize_url(item["url"])
            kind = str(item.get("source_kind") or "web")
            if canonical in seen_urls or (prefer_new_kind and kind in seen_kinds):
                continue
            selected.append(item)
            seen_urls.add(canonical)
            seen_kinds.add(kind)
            if len(selected) == limit:
                return selected
    return selected


def discover_profile_links(
    sources: list[dict[str, Any]],
    candidate_name: str,
) -> dict[str, Any]:
    profiles: dict[str, Any] = {"other_profiles": []}
    seen: set[str] = set()
    candidates: list[dict[str, Any]] = []
    for source in sources:
        if not candidate_source_relevance(source, candidate_name):
            continue
        candidates.append(
            {
                "url": source.get("url"),
                "label": source.get("title"),
                "content": source.get("content") or source.get("text") or "",
                "source_kind": source.get("source_kind"),
                "parent_url": None,
            }
        )
        page = source.get("page")
        if isinstance(page, dict):
            for link in page.get("links", []):
                if isinstance(link, dict):
                    candidates.append(
                        {
                            "url": link.get("url"),
                            "label": link.get("text"),
                            "content": candidate_excerpt(
                                source.get("content") or source.get("text") or "",
                                candidate_name,
                                900,
                            ),
                            "source_kind": "linked_profile",
                            "parent_url": source.get("url"),
                        }
                    )

    def _profile_dedup_key(raw_url: str) -> str:
        parsed = urlparse(canonicalize_url(raw_url))
        path = parsed.path.rstrip("/").lower()
        # Treat language-prefixed university portal mirrors (e.g. /en/persons/x vs /sv/persons/x) as one profile.
        path = re.sub(r"^/(?:en|sv|fi|de|fr|es|it|nl)/", "/", path)
        return f"{parsed.netloc.lower().removeprefix('www.')}{path}"

    _NON_PROFILE_PATH_RE = re.compile(
        r"/(?:news|press|nyheter|aktuellt|articles?|blog|events?|stories|announcements?|"
        r"organisations?|organizations?|org|units?|departments?|publications?|projects?|search|login|register)/",
        re.IGNORECASE,
    )
    _NON_PROFILE_END_RE = re.compile(
        r"/(?:organisations?|organizations?|publications?|projects?|news|press)$",
        re.IGNORECASE,
    )

    for item in candidates:
        url = str(item.get("url") or "")
        if not url:
            continue
        host = urlparse(url).netloc.lower().removeprefix("www.")
        label = str(item.get("label") or "").lower()
        if any(blocked in host for blocked in PROFILE_BLOCKED_HOSTS):
            continue
        dedup_key = _profile_dedup_key(url)
        is_linked = bool(item.get("parent_url"))
        matched_field = _profile_field(url, label)
        if matched_field and not profiles.get(matched_field):
            if _profile_belongs_to_candidate(matched_field, url, label, candidate_name, is_linked):
                profiles[matched_field] = url
                seen.add(dedup_key)
        elif _is_personal_profile(item, candidate_name) and not profiles.get("personal_url") and dedup_key not in seen:
            if not _NON_PROFILE_PATH_RE.search(url) and not _NON_PROFILE_END_RE.search(urlparse(url).path.rstrip("/")):
                profiles["personal_url"] = url
                seen.add(dedup_key)
        elif (
            not is_linked
            and item.get("source_kind") in {"identity", "profiles", "official_profile"}
            and not _NON_PROFILE_PATH_RE.search(url)
            and not _NON_PROFILE_END_RE.search(urlparse(url).path.rstrip("/"))
        ):
            if dedup_key not in seen:
                raw_label = str(item.get("label") or "").strip()
                clean_label = host if not raw_label or raw_label.startswith(("http://", "https://")) else raw_label
                profiles["other_profiles"].append(
                    {
                        "label": clean_label,
                        "url": url,
                        "type": "official" if host.endswith(".edu") or ".edu." in host else "web",
                    }
                )
                seen.add(dedup_key)
    profiles["other_profiles"] = profiles["other_profiles"][:4]
    return profiles


def linked_professor_targets(
    sources: list[dict[str, Any]],
    candidate_name: str,
    limit: int = 8,
) -> list[dict[str, Any]]:
    targets: list[dict[str, Any]] = []
    seen = {
        canonicalize_url(item["url"])
        for item in sources
        if item.get("url")
    }
    wanted = re.compile(
        r"\b(publications?|papers?|activities|experience|curriculum vitae|cv|"
        r"scholar|github|homepage|personal|research|lab)\b",
        re.IGNORECASE,
    )
    for source in sorted(sources, key=lambda item: source_score(item), reverse=True):
        if not candidate_source_relevance(source, candidate_name):
            continue
        page = source.get("page")
        if not isinstance(page, dict):
            continue
        parent_host = urlparse(str(source.get("url") or "")).netloc.lower()
        for link in page.get("links", []):
            if not isinstance(link, dict):
                continue
            url = str(link.get("url") or "")
            label = str(link.get("text") or "")
            if not url or not wanted.search(f"{label} {url}"):
                continue
            host = urlparse(url).netloc.lower()
            if any(blocked in host for blocked in PROFILE_BLOCKED_HOSTS):
                continue
            if host != parent_host and not any(platform in host for platform in PROFILE_PLATFORM_HOSTS):
                continue
            canonical = canonicalize_url(url)
            if canonical in seen:
                continue
            kind = (
                "publications"
                if re.search(r"publication|paper|scholar", f"{label} {url}", re.IGNORECASE)
                else "profiles"
                if any(platform in host for platform in PROFILE_PLATFORM_HOSTS)
                else "research"
            )
            targets.append({"url": url, "title": label or url, "source_kind": kind})
            seen.add(canonical)
            if len(targets) == limit:
                return targets
    return targets


def select_candidate_email(
    sources: list[dict[str, Any]],
    candidate_name: str,
) -> str | None:
    first_name, surname = _name_parts(candidate_name)
    scored: list[tuple[int, str]] = []
    for source in sources:
        if not candidate_source_relevance(source, candidate_name):
            continue
        page = source.get("page")
        emails = set(page.get("emails", [])) if isinstance(page, dict) else set()
        emails.update(EMAIL_PATTERN.findall(str(source.get("content") or "")))
        excerpt = candidate_excerpt(
            str(source.get("content") or ""),
            candidate_name,
            1300,
        ).lower()
        for email in emails:
            local = email.split("@", 1)[0].lower()
            score = 0
            if first_name and first_name in local:
                score += 5
            if surname and surname in local:
                score += 6
            if email.lower() in excerpt:
                score += 4
            if score >= 9:
                scored.append((score, email))
    return max(scored, default=(0, None))[1]


def extract_verified_professor_facts(
    candidate: dict[str, Any],
    sources: list[dict[str, Any]],
) -> dict[str, Any]:
    name = candidate["display_name"]
    profiles = discover_profile_links(sources, name)
    official = _best_official_profile(sources, name, candidate.get("institution"))
    if official:
        profiles["official_profile_url"] = official
    personal_host = urlparse(str(profiles.get("personal_url") or "")).netloc.lower()
    background = {"summary": "", "positions": [], "education": []}
    research = {"summary": "", "themes": [], "methods": [], "applications": []}
    recent_activity: list[str] = []
    publications: list[dict[str, Any]] = []
    career_history: list[str] = []
    lab_members: list[str] = []
    graduates: list[str] = []
    courses: list[str] = []
    service_summary = ""

    for source in sources:
        if not candidate_source_relevance(source, name):
            continue
        text = str(source.get("content") or source.get("text") or "")
        excerpt = candidate_excerpt(text, name)
        lower = excerpt.lower()
        url = str(source.get("url") or "")
        host = urlparse(url).netloc.lower()
        trusted_identity_source = (
            host == personal_host
            or host.endswith(".edu")
            or ".edu." in host
            or source.get("source_kind") == "official_profile"
        )
        if trusted_identity_source:
            # Discipline-agnostic extraction (SCHOLARDOCX-0182). This replaced:
            #   * a hardcoded eight-phrase computer-vision vocabulary, which made
            #     `themes: []` the guaranteed result for every professor outside
            #     that subfield;
            #   * degree patterns covering only "Ph.D. in …" and "B.Tech in …";
            #   * position patterns covering only student-level roles plus a
            #     blanket `if "assistant professor" in text` that asserted that
            #     rank, at the candidate's institution, from any mention anywhere
            #     on the page — reporting the wrong seniority at the wrong
            #     university.
            enrichment = build_enrichment(excerpt, name)

            for entry in enrichment["current_positions"]:
                label = entry["rank"]
                if entry.get("institution"):
                    label += f", {entry['institution']}"
                background["positions"].append(label)
            for entry in enrichment["career_history"]:
                label = entry["rank"]
                if entry.get("institution"):
                    label += f", {entry['institution']}"
                if entry.get("period"):
                    label += f" ({entry['period']})"
                career_history.append(label)

            background["education"].extend(
                item["label"] for item in enrichment["education"]
            )
            research["themes"].extend(enrichment["topics"])
            if enrichment["interests_text"] and len(enrichment["interests_text"]) > len(
                research["summary"]
            ):
                research["summary"] = enrichment["interests_text"]

            lab_members.extend(enrichment["lab_members"])
            graduates.extend(enrichment["graduates"])
            courses.extend(enrichment["courses"])
            if enrichment["service"] and len(enrichment["service"]) > len(service_summary):
                service_summary = enrichment["service"]

        new_faculty_evidence = (
            "incoming" in lower and "faculty" in lower
        ) or "new faculty" in f"{source.get('title', '')} {excerpt}".lower()
        if trusted_identity_source and new_faculty_evidence:
            # SCHOLARDOCX-0188: same unbounded-year problem as the
            # "latest_visible_year"/opportunity_forecast bug — a stray 20xx
            # number (citation count, phone fragment, etc.) could otherwise
            # be reported as the cohort year. A "new faculty" year can't be
            # in the future.
            years = [
                match
                for match in re.findall(
                    r"\b20\d{2}(?:-\d{2})?\b",
                    f"{source.get('title', '')} {excerpt}",
                )
                if int(match[:4]) <= datetime.now(timezone.utc).year
            ]
            if years:
                background["positions"].append(
                    f"Listed in the university's {years[0]} new-faculty cohort"
                )
        if trusted_identity_source and "recent updates" in lower:
            updates = _extract_after_label(
                excerpt,
                "Recent Updates",
                ("Education", "My Schedule"),
            )
            recent_activity.extend(
                part.strip()
                for part in re.split(r"(?=\b(?:January|February|March|April|May|June|July|August|September|October|November|December)\s+20\d{2})", updates)
                if len(part.strip()) > 12
            )
        publications.extend(_publications_from_table(source, name))
        publications.extend(_publications_from_google_scholar_profile(source, name))

    research["themes"] = _unique(research["themes"])[:10]
    # Methods used to be themes filtered by ("learning", "supervision", "vision"),
    # which could only ever fire for machine-learning researchers. Method-vs-topic
    # separation is a judgement call, so it is left to the GLM specialist passes
    # rather than guessed from a keyword list here.
    research["methods"] = []
    if not research["summary"] and research["themes"]:
        research["summary"] = "Verified research areas: " + ", ".join(research["themes"]) + "."
    research["summary"] = normalize_professor_research_voice(research["summary"], name)
    background["education"] = _dedupe_education(background["education"])[:8]
    background["positions"] = _dedupe_positions(background["positions"])[:8]
    background["career_history"] = _unique(career_history)[:8]
    if background["education"] or background["positions"]:
        background["summary"] = "Verified education and appointment evidence from professor-owned or official sources."

    return {
        "email": select_candidate_email(sources, name),
        "profiles": profiles,
        "background": background,
        "research_interests": research,
        "recent_activity": {
            "summary": "Recent dated activity from the professor's public site." if recent_activity else "",
            "items": _unique(recent_activity)[:8],
        },
        "publications": _dedupe_publications(publications)[:8],
        # New enrichment dimensions (FR-9.29e). Each is omitted by the consumer
        # when empty rather than rendered as an empty promise.
        "lab_and_advisees": {
            "current_members": _unique(lab_members)[:15],
            "recent_graduates": _unique(graduates)[:15],
        },
        "teaching_and_service": {
            "courses": _unique(courses)[:10],
            "service_summary": service_summary,
        },
    }


def is_scholarly_publication(item: dict[str, Any]) -> bool:
    title = re.sub(r"\s+", " ", str(item.get("title") or "")).strip()
    if len(title.split()) < 4 or PUBLICATION_BLOCKLIST.search(title):
        return False
    source_url = str(item.get("source_url") or "")
    host = urlparse(source_url).netloc.lower()
    context = " ".join(
        str(item.get(key) or "")
        for key in ("title", "venue", "doi", "relevance_reason")
    )
    scholarly_host = any(
        value in host
        for value in (
            "doi.org",
            "ieee.org",
            "acm.org",
            "springer.com",
            "sciencedirect.com",
            "arxiv.org",
            "semanticscholar.org",
            "scholar.google",
        )
    )
    return bool(item.get("doi") or item.get("venue") or scholarly_host or SCHOLARLY_SIGNAL.search(context))


def publication_authorship_matches(item: dict[str, Any], candidate_name: str) -> bool:
    authors = item.get("authors")
    if not isinstance(authors, list) or not authors:
        return False
    first_name, surname = _name_parts(candidate_name)
    for author in authors:
        normalized = re.sub(r"[^a-z ]", " ", str(author).lower())
        words = normalized.split()
        if surname and surname in words:
            if first_name in words or any(word == first_name[:1] for word in words):
                return True
    return False


def publication_supported_by_sources(
    item: dict[str, Any],
    candidate_name: str,
    sources: list[dict[str, Any]],
) -> bool:
    if not publication_authorship_matches(item, candidate_name):
        return False
    source_url = canonicalize_url(str(item.get("source_url") or ""))
    title_tokens = [
        token
        for token in re.findall(r"[a-z0-9]+", str(item.get("title") or "").lower())
        if len(token) > 4
    ][:5]
    _, surname = _name_parts(candidate_name)
    for source in sources:
        if not source.get("url") or canonicalize_url(source["url"]) != source_url:
            continue
        text = f"{source.get('title', '')} {source.get('content', '')}".lower()
        if surname in text and sum(token in text for token in title_tokens) >= min(3, len(title_tokens)):
            return True
        page = source.get("page")
        if isinstance(page, dict):
            for row in page.get("table_rows", []):
                row_text = " ".join(str(value) for value in row).lower()
                if surname in row_text and sum(token in row_text for token in title_tokens) >= min(3, len(title_tokens)):
                    return True
    return False


def estimate_tokens(text: str) -> int:
    return max(1, round(len(text) / 4))


def _name_parts(candidate_name: str) -> tuple[str, str]:
    parts = re.findall(r"[a-z]+", candidate_name.lower())
    return (parts[0], parts[-1]) if parts else ("", "")


def _identity_window_score(text: str, first_name: str, surname: str) -> int:
    lower = text.lower()
    return (
        (4 if "assistant professor" in lower or "associate professor" in lower else 0)
        + (4 if "phd" in lower else 0)
        + (4 if "research areas" in lower or "research interests" in lower else 0)
        + (5 if first_name and surname and re.search(rf"{first_name}[._-]?{surname}@", lower) else 0)
    )


_GITHUB_RESERVED_PATHS = frozenset({
    "about", "features", "login", "signup", "join", "pricing", "enterprise",
    "topics", "explore", "marketplace", "sponsors", "orgs", "settings",
    "security", "contact", "collections", "events", "trending", "site",
    "customer-stories", "solutions", "team", "readme", "new", "search",
})
_ORCID_PATH_RE = re.compile(r"^/\d{4}-\d{4}-\d{4}-\d{3}[\dX]$", re.IGNORECASE)


def _profile_belongs_to_candidate(
    field: str,
    url: str,
    label: str,
    candidate_name: str,
    is_linked: bool,
) -> bool:
    """Verify a platform profile URL actually belongs to `candidate_name`.

    Prevents university footer links (github.com/features, orcid.org/signin,
    linkedin.com/school/...) and co-author ORCID/Scholar links in publication
    lists from being misattributed to the professor.
    """
    first_name, surname = _name_parts(candidate_name)
    parsed = urlparse(canonicalize_url(url))
    path = parsed.path.rstrip("/")
    path_lower = path.lower()
    label_lower = (label or "").lower()

    if field == "linkedin_url":
        if "/in/" not in path_lower:
            return False
        slug = path_lower.split("/in/", 1)[1].split("/", 1)[0]
        return bool(surname and (surname in slug or surname in label_lower))

    if field == "github_url":
        handle = path.strip("/").lower()
        if not handle or "/" in handle or handle in _GITHUB_RESERVED_PATHS:
            return False
        return bool(
            (surname and (surname in handle or surname in label_lower))
            or (first_name and len(first_name) >= 4 and first_name in handle)
        )

    if field == "google_scholar_url":
        if "user=" not in parsed.query.lower():
            return False
        if is_linked:
            return bool(surname and surname in label_lower)
        return True

    if field == "orcid_url":
        if not _ORCID_PATH_RE.match(path):
            return False
        # Linked ORCIDs inside publication lists almost always belong to co-authors
        # unless the anchor text itself names the professor.
        if is_linked:
            return bool(surname and surname in label_lower)
        return True

    if field in {"semantic_scholar_url", "researchgate_url"}:
        return bool(surname and (surname in path_lower or surname in label_lower))

    if field == "personal_url":
        return not is_linked or bool(surname and (surname in path_lower or surname in label_lower))

    return True


def _profile_field(url: str, label: str) -> str | None:
    normalized_url = canonicalize_url(url)
    parsed = urlparse(normalized_url)
    host = parsed.netloc.lower().removeprefix("www.")
    if "linkedin.com" in host and "/in/" in parsed.path:
        return "linkedin_url"
    if "scholar.google." in host and "user=" in parsed.query:
        return "google_scholar_url"
    if "orcid.org" in host and _ORCID_PATH_RE.match(parsed.path.rstrip("/")):
        return "orcid_url"
    if "semanticscholar.org" in host and "/author/" in parsed.path:
        return "semantic_scholar_url"
    if "researchgate.net" in host and "/profile/" in parsed.path:
        return "researchgate_url"
    if "github.com" in host and len(parsed.path.strip("/").split("/")) == 1 and parsed.path.strip("/").lower() not in _GITHUB_RESERVED_PATHS:
        return "github_url"
    if "homepage" in label or "personal" in label:
        return "personal_url"
    return None


def _is_personal_profile(item: dict[str, Any], candidate_name: str) -> bool:
    url = str(item.get("url") or "")
    host = urlparse(url).netloc.lower()
    if not host or any(value in host for value in (*PROFILE_PLATFORM_HOSTS, *PROFILE_BLOCKED_HOSTS)):
        return False
    if host.endswith(".edu") or ".edu." in host:
        return False
    parent_url = str(item.get("parent_url") or "")
    if parent_url:
        parent_host = urlparse(parent_url).netloc.lower().removeprefix("www.")
        label = str(item.get("label") or "").lower()
        if host.removeprefix("www.") != parent_host and not re.search(
            r"\b(personal|homepage|portfolio)\b",
            label,
        ):
            return False
    label_content = f"{item.get('label', '')} {item.get('content', '')}"
    return candidate_name.lower() in label_content.lower()


def _best_official_profile(
    sources: list[dict[str, Any]],
    candidate_name: str,
    institution: str | None,
) -> str | None:
    eligible = []
    for source in sources:
        url = str(source.get("url") or "")
        host = urlparse(url).netloc.lower()
        if not url or not (host.endswith(".edu") or ".edu." in host):
            continue
        if not candidate_source_relevance(source, candidate_name):
            continue
        score = source_score(source, institution)
        content = str(source.get("content") or "")
        if candidate_name.lower() in str(source.get("title") or "").lower():
            score += 25
        if select_candidate_email([source], candidate_name):
            score += 18
        if "faculty" in url or "people" in url:
            score += 8
        eligible.append((score, url))
    return max(eligible, default=(0, None))[1]


def _extract_after_label(text: str, label: str, stop_labels: tuple[str, ...]) -> str:
    match = re.search(re.escape(label), text, re.IGNORECASE)
    if not match:
        return ""
    remainder = text[match.end() :]
    stops = [
        found.start()
        for stop in stop_labels
        if (found := re.search(re.escape(stop), remainder, re.IGNORECASE))
    ]
    return remainder[: min(stops) if stops else 700].strip(" :-")


def _publications_from_google_scholar_profile(
    source: dict[str, Any],
    candidate_name: str,
) -> list[dict[str, Any]]:
    """Extract publications from the candidate's own Google Scholar citations
    table (SCHOLARDOCX-0188).

    Scholar's table renders one `<td>` per row containing title, authors, and
    venue together (nested `<div>`s the generic HTML parser flattens into one
    string), with citation count and year in their own columns. `_publications_
    from_table`'s column-based author match expects authors in their OWN
    column — Scholar never satisfies that, so every row was silently dropped,
    even when the profile itself (and its `google_scholar_url`) was found and
    linked. Only reachable on the candidate's own profile page (identified by
    the `user=` query param), where page ownership already establishes
    authorship, so no per-row author match is needed here.
    """
    page = source.get("page")
    if not isinstance(page, dict):
        return []
    url = str(source.get("url") or page.get("url") or "")
    parsed = urlparse(url)
    host = parsed.netloc.lower().removeprefix("www.")
    if "scholar.google." not in host or "user=" not in parsed.query:
        return []
    rows = page.get("table_rows")
    if not isinstance(rows, list):
        return []
    # Scholar always wraps a citation's title in its own <a> tag, so the
    # crawler's captured link text is a clean title — uncontaminated by the
    # sibling author/venue text the flattened table cell otherwise merges in.
    link_texts = [
        re.sub(r"\s+", " ", str(item.get("text") or "")).strip()
        for item in page.get("links", [])
        if item.get("text")
    ]
    publications = []
    for row in rows:
        if not isinstance(row, list) or len(row) < 2:
            continue
        values = [re.sub(r"\s+", " ", str(value)).strip() for value in row]
        if not re.fullmatch(r"(19|20)\d{2}", values[-1]):
            continue
        combined = values[0]
        if not combined or len(combined.split()) < 4:
            continue
        title = next(
            (text for text in link_texts if len(text.split()) >= 4 and combined.startswith(text)),
            combined,
        )
        publications.append(
            {
                "title": title,
                "authors": [candidate_name],
                "publication_year": int(values[-1]),
                "venue": None,
                "doi": None,
                "source_url": source.get("url"),
                "relevance_reason": "Verified on the professor's own Google Scholar profile.",
                "reading_priority": 1,
            }
        )
    publications.sort(key=lambda item: item.get("publication_year") or 0, reverse=True)
    for index, publication in enumerate(publications[:8]):
        publication["reading_priority"] = max(1, 5 - index)
    return publications


def _publications_from_table(
    source: dict[str, Any],
    candidate_name: str,
) -> list[dict[str, Any]]:
    page = source.get("page")
    if not isinstance(page, dict):
        return []
    rows = page.get("table_rows")
    if not isinstance(rows, list):
        return []
    publications = []
    for row in rows:
        if not isinstance(row, list) or len(row) < 3:
            continue
        values = [re.sub(r"\s+", " ", str(value)).strip() for value in row]
        row_text = " ".join(values)
        years = re.findall(r"\b(19\d{2}|20\d{2})\b", row_text)
        if not years:
            continue
        authors_index = next(
            (index for index, value in enumerate(values[1:], 1) if _author_text_matches(value, candidate_name)),
            None,
        )
        if authors_index is None:
            continue
        title = values[0]
        if title.lower() in {"title", "publications"} or len(title.split()) < 4:
            continue
        authors = [
            value.strip()
            for value in re.split(r",|\band\b", values[authors_index])
            if value.strip()
        ]
        venue_parts = [
            value
            for index, value in enumerate(values[1:], 1)
            if index != authors_index and not re.fullmatch(r"\d+", value)
        ]
        publication = {
            "title": title,
            "authors": authors,
            "publication_year": int(years[-1]),
            "venue": venue_parts[0] if venue_parts else None,
            "doi": None,
            "source_url": source.get("url"),
            "relevance_reason": "Verified on a professor-owned publication table.",
            "reading_priority": 1,
        }
        if publication_authorship_matches(publication, candidate_name):
            publications.append(publication)
    publications.sort(key=lambda item: item.get("publication_year") or 0, reverse=True)
    for index, publication in enumerate(publications[:8]):
        publication["reading_priority"] = max(1, 5 - index)
    return publications


def _author_text_matches(value: str, candidate_name: str) -> bool:
    first_name, surname = _name_parts(candidate_name)
    normalized = re.sub(r"[^a-z ]", " ", value.lower())
    return surname in normalized.split() and (
        first_name in normalized.split() or re.search(rf"\b{first_name[:1]}\b", normalized)
    )


def _dedupe_publications(publications: list[dict[str, Any]]) -> list[dict[str, Any]]:
    unique: dict[str, dict[str, Any]] = {}
    for item in publications:
        key = re.sub(r"[^a-z0-9]", "", str(item.get("title") or "").lower())
        if key:
            unique[key] = item
    return sorted(
        unique.values(),
        key=lambda item: item.get("publication_year") or 0,
        reverse=True,
    )


def _dedupe_education(values: list[str]) -> list[str]:
    """Collapse near-duplicate phrasings of the same education entry, keeping
    the longer (more informative) variant.

    SCHOLARDOCX-0188: the institution half of the dedup key used to match
    only two literal, hardcoded strings ("Baylor University", "Institute of
    Engineering and Management") left over from whichever candidate this
    was first built against. For every other real candidate, that regex
    never matched, so the key collapsed to degree-type alone — meaning two
    genuinely different degrees from two different real institutions (e.g.
    a PhD from MIT and a PhD from Stanford) would wrongly merge into one
    entry, silently dropping one. Matched the same discipline-agnostic
    intent already applied elsewhere in this file (SCHOLARDOCX-0182) but
    missed here. Also broadened the degree pattern beyond PhD/B.Tech, which
    had the same narrowing effect for every other degree type.
    """
    degree_pattern = re.compile(
        r"\b(ph\.?d\.?|ed\.?d\.?|d\.?phil|sc\.?d\.?|m\.?d\.?|"
        r"m\.?\s?tech\.?|b\.?\s?tech\.?|m\.?\s?sc\.?|b\.?\s?sc\.?|"
        r"m\.?\s?a\.?|b\.?\s?a\.?|m\.?\s?eng\.?|b\.?\s?eng\.?|"
        r"master'?s?|bachelor'?s?)\b",
        re.IGNORECASE,
    )
    institution_pattern = re.compile(
        r"(?:[A-Za-z][\w.&'-]*\s+){0,4}(?:University|Institute|College|School)\b",
        re.IGNORECASE,
    )
    selected: dict[str, str] = {}
    for value in values:
        clean = re.sub(r"\s+", " ", str(value)).strip(" .")
        degree = degree_pattern.search(clean)
        institution = institution_pattern.search(clean)
        key = (
            f"{degree.group(0).lower() if degree else clean.lower()}|"
            f"{institution.group(0).lower() if institution else ''}"
        )
        current = selected.get(key)
        if not current or len(clean) > len(current):
            selected[key] = clean
    return list(selected.values())


def _dedupe_positions(values: list[str]) -> list[str]:
    selected: dict[str, str] = {}
    for value in _unique(values):
        lower = value.lower()
        key = "assistant professor" if lower.startswith("assistant professor") else lower
        current = selected.get(key)
        if not current or len(value) > len(current):
            selected[key] = value
    return list(selected.values())


def _unique(values: list[str]) -> list[str]:
    seen: set[str] = set()
    result = []
    for value in values:
        clean = re.sub(r"\s+", " ", str(value)).strip(" .")
        key = clean.lower()
        if clean and key not in seen:
            result.append(clean)
            seen.add(key)
    return result
