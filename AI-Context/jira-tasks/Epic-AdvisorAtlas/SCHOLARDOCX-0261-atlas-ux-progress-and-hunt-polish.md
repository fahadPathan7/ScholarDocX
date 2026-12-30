# SCHOLARDOCX-0261: Advisor Atlas Live Processing UX, Fail-Fast & Data Cleanup + Scholarship Hunt Primary-Source Hop

Status: Completed

Owner: AI Agent

Epic: Epic-AdvisorAtlas

Created: 2026-12-30

## Summary

Fix live production UX and data-presentation issues uncovered during Chrome inspection of Advisor Atlas and Scholarship Hunt:
1. Add Render-safe live sub-stage progress updates (no aggressive parallelism that could trigger provider 429s or RAM spikes on Render free tier), fail-fast on provider failure in `analyze_professor_specialists`, and an animated live processing stepper + elapsed timer UI in `AdvisorRunWorkspace.tsx`.
2. Clean up Advisor Atlas data-presentation bugs (HTML comments / Pure-portal boilerplate, Unicode `Åbo` truncation, citation/intake-term noise in Themes & Methods, wrong recruitment copy in Funding card, duplicate/news links in Professor profiles, duplicate Decision snapshot bullets, publication count copy, and `1 profile` pluralization).
3. Add a bounded, Render-safe 1-hop primary-source crawl for aggregator URLs in Scholarship Deep Hunt (`scholarship_deep_hunt_graph.py`) and polish `DeepHuntResultCard.tsx` (degree capitalization, capped `fields_of_study` pills).

## Scope

In scope:

- `backend/app/services/advisor_atlas/service.py`: emit live sub-stage progress updates during `_process_candidate` for focused professor runs.
- `backend/app/services/advisor_atlas/analysis.py`: fail-fast in `analyze_professor_specialists` when step 0 fails with provider error/fallback; sanitize scraped text in `deterministic_analysis`; fix Funding card summary; filter intake/year tokens out of `matching_methods`; deduplicate `fit_summary` / `why_this_professor`.
- `backend/app/services/advisor_atlas/professor_facts.py`: Unicode-safe `_institution_in` (fixes `Åbo Akademi University`), strip HTML comments & Pure-portal boilerplate, filter citation/author/date fragments from extracted `topics`.
- `backend/app/services/advisor_atlas/professor_research.py`: deduplicate profile URLs (trailing slash / language path variants) and exclude news/press-release URLs from `other_profiles`.
- `frontend/src/components/advisor-atlas/AdvisorRunWorkspace.tsx` + `advisor-atlas.css`: animated live processing stepper, elapsed timer, animated progress bar when `completed === 0`, skeleton preview cards.
- `frontend/src/components/advisor-atlas/AdvisorDossierDrawer.tsx` & `AdvisorAtlasView.tsx`: fix dynamic publication count label and `1 profile` pluralization.
- `backend/app/services/scholarship_deep_hunt_graph.py`: bounded 1-hop primary-source crawl when an aggregator result points to an official `application_url` on another domain.
- `frontend/src/components/news/DeepHuntResultCard.tsx`: title-case degree levels (`PhD`, `Master's`, `Bachelor's`) and cap `fields_of_study` display (`max 4 + "+N more"`).

Out of scope:

- Aggressive LLM/Tavily parallelism (deliberately avoided to protect Render 512 MB RAM and provider RPM limits).

## Acceptance Criteria

- Single-professor Advisor Atlas runs emit live stage transitions (`searching`, `crawling`, `publications`, `analyzing`, `synthesizing`, `verifying`) and display a live animated stepper + elapsed timer in the UI.
- Specialist LLM passes fail fast on provider failure instead of burning 4 × 90s sequentially.
- Scraped HTML comments, Pure-portal artifacts, citation fragments, and intake tokens (`2027`, `fall`) do not appear in Themes, Methods, or Research summaries; Unicode university names (`Åbo Akademi University`) stay intact; Funding never shows recruitment copy.
- Scholarship Hunt follows an aggregator's official `application_url` (1 hop, sequential) and caps noisy `fields_of_study` lists on result cards.
- Scoped backend pytest (Docker DB), frontend vitest + build, and static guards all pass.

## Completion Notes

Changed files:

- `backend/app/services/advisor_atlas/service.py` (live sub-stage progress updates for single-professor runs)
- `backend/app/services/advisor_atlas/analysis.py` (fail-fast in `analyze_professor_specialists`; sanitized fallback text; fixed Funding summary; filtered intake/year tokens from `matching_methods`; deduplicated Decision snapshot bullets)
- `backend/app/services/advisor_atlas/professor_facts.py` (added `sanitize_scraped_text`, Unicode-aware `_institution_in`, hardened `extract_topics` against citation/date noise)
- `backend/app/services/advisor_atlas/professor_research.py` (deduplicated language-mirror profile URLs, excluded `/news/` press releases)
- `backend/app/services/scholarship_deep_hunt_graph.py` (bounded sequential 1-hop primary-source crawl for aggregator results)
- `frontend/src/lib/advisorAtlasApi.ts` (added `started_at`, `sources_found`, `pages_crawled` to `AdvisorRun`)
- `frontend/src/components/advisor-atlas/AdvisorRunWorkspace.tsx` + `advisor-atlas.css` (live stage stepper, elapsed timer, animated progress bar when `completed === 0`, shimmer skeleton preview)
- `frontend/src/components/advisor-atlas/AdvisorDossierDrawer.tsx`, `AdvisorAtlasView.tsx` (dynamic publication count copy, `1 profile` pluralization)
- `frontend/src/components/news/DeepHuntResultCard.tsx` (title-cased degree labels, capped `fields_of_study` to 4 + `+N more`)
- `backend/tests/unit/test_atlas_and_hunt_polish.py` (new), `backend/tests/unit/test_advisor_atlas.py` (cleared all 4 chat keys in offline `make_settings`)

Verification completed:

- Backend pytest against isolated Docker Postgres (`make test-db-start`): **128 passed, 0 failed**.
- `make guards`: all 5 guards passed (`guard-billing`, `guard-context`, `guard-css`).
- `make test-frontend-build` (`tsc -b && vite build`): passed.
