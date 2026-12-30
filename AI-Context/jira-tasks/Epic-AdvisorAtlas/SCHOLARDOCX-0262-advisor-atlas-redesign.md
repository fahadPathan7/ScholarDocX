# SCHOLARDOCX-0262: Advisor Atlas Redesign — Remove Research Match/Defaults, Reliable AI Fallback, Strict Profile Link Verification & Clean Editorial UI

Status: Completed

Owner: AI Agent

Epic: Epic-AdvisorAtlas

Created: 2026-12-30

## Summary

Complete product & UX redesign of Advisor Atlas per owner feedback:
1. **Fix `0 AI analyses` in production:** add cross-provider fallback in `AgentLLMClient.complete()` when the primary provider returns `provider-error` (e.g., GLM timeout/error falls back to the next configured provider such as Groq/Gemini/Mistral, always billed through `AiService.chat`), so dossiers consistently contain rich AI-extracted background, research, grants, and lab details.
2. **Strict profile link verification:** prevent co-author ORCID/Scholar links, university `/company/` / `/school/` LinkedIn/GitHub links, and `/organisations/` / `/organizations/` / `/news/` URLs from being attached as a professor's personal profiles.
3. **Remove Research Match & Research Defaults:** students define University + Research field/department (and Professor name in professor mode) and read the verified dossier to decide fit themselves. Make `research_profile.interests`, `degree_target`, `intake_term`, and `university_url` optional in the API and remove the Research Defaults modal and Research Match/Alignment % / Decision Lane / Research Fit Bridge clutter from the UI.
4. **Clean, logical editorial dossier & brief UI:** reorganize Advisor Atlas cards, inline brief, and full dossier modal in a clear, scannable order:
   - Header (Name, Title, Department · Institution, Advising eligibility, Recruitment status, Verified Email with copy button, Save & Refresh)
   - 1. Overview & Research Focus (Prose summary, clean topic pills, lab & students)
   - 2. Career & Education (Current role, timeline, degrees)
   - 3. Funding & Grants
   - 4. Recent Publications (Verified papers with year, venue, citations, DOI link, reading status)
   - 5. Verified Profiles & Contact
   - 6. Recruitment Outlook & Verified Sources

## Acceptance Criteria

- `AgentLLMClient.complete()` automatically tries the next configured chat provider when the primary provider returns `provider-error` (each attempted call billed via `AiService.chat`).
- `discover_profile_links()` verifies ownership for LinkedIn (`/in/` + surname), GitHub (user handle + name match), Google Scholar (`user=` + surname), and ORCID (never co-author links), and excludes `/organisations/`, `/organizations/`, `/news/`, `/company/`, `/school/`.
- `CreateRunRequest` does not require `research_profile.interests` (nor forced `degree_target`/`intake_term`/`university_url` in professor mode).
- Frontend removes Research Defaults modal, Research Alignment %, Decision Lane, and Research Fit Bridge; presents the professor brief and full dossier in clean, logical editorial sections.
- Backend Docker DB tests, frontend production build, and `make guards` all pass.

## Completion Notes

Changed files:

- `backend/app/services/agent_llm.py` (automatic cross-provider fallback in `AgentLLMClient.complete` on provider error/timeout, preserving per-call billing)
- `backend/app/services/advisor_atlas/professor_research.py` (strict `_profile_belongs_to_candidate` ownership checks for LinkedIn, GitHub, Google Scholar, ORCID, Semantic Scholar, ResearchGate; drops `/organisations/`, `/organizations/`, `/news/`, `/publications/` from `other_profiles`)
- `backend/app/api/advisor_atlas.py` (removed mandatory `research_profile.interests`, `degree_target`, `intake_term`, and `university_url` gates)
- `frontend/src/components/advisor-atlas/AdvisorAtlasSearchForm.tsx` (removed Research Defaults modal & research-interests requirement; clean University / Professor modes)
- `frontend/src/components/advisor-atlas/AdvisorProfessorBrief.tsx` (removed Research fit % & Decision lane; logical editorial summary with advising eligibility, verified email, and 4 structured cards)
- `frontend/src/components/advisor-atlas/AdvisorCandidateCard.tsx` (removed Research alignment % & "Why this is a match" clutter)
- `frontend/src/components/advisor-atlas/AdvisorDossierDrawer.tsx` (reorganized into logical numbered order: 1. Research focus, 2. Background & career, 3. Funding & grants, 4. Lab & students, 5. Recent publications, 6. Verified profiles & links, 7. Contact & application path, 8. Recruitment outlook & collaborations; removed Research alignment %, Decision lane, Decision snapshot, and Research fit bridge)
- `backend/tests/unit/test_atlas_and_hunt_polish.py`, `backend/tests/unit/test_advisor_atlas.py`

Verification completed:

- Backend pytest (Docker Postgres): **116 passed, 0 failed**.
- `make guards`: all 5 static guards passed.
- `make test-frontend-build`: `tsc -b && vite build` succeeded cleanly.
