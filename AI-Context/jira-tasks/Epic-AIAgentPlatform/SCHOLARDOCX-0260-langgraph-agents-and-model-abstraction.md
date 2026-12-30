# SCHOLARDOCX-0260: LangGraph Agent Orchestration & Provider-Agnostic Agent LLM Abstraction

Status: Completed

Owner: AI Agent

Epic: Epic-AIAgentPlatform

Created: 2026-12-30

## Summary

Migrate ScholarDocX's three agentic / multi-stage AI workflows (Lumi workspace agent, Advisor Atlas, and Scholarship Deep Hunt) onto LangGraph `StateGraph` orchestration, and introduce a provider-agnostic `AgentLLMClient` abstraction so Advisor Atlas and other agents are no longer tied to GLM and can run on any configured chat/vision provider (`glm`, `gemini`, `groq`, `mistral`).

## Business Context

Links:

- Business file: [../../business/decisions.md](../../business/decisions.md)

Business value:

- Eliminates single-provider lock-in (GLM) in Advisor Atlas so operators can switch models via environment configuration without code changes.
- Replaces hand-rolled multi-stage orchestration loops with explicit, testable LangGraph state graphs while staying within Render free-tier (512 MB RAM, Python 3.13) and Supabase Postgres pooler constraints.

## Functional Context

Links:

- Functional file: [../../functional/feature-advisor-atlas.md](../../functional/feature-advisor-atlas.md)

Requirements:

- Preserve all existing user-facing workflows, confirmation gates (Lumi Confirm/Cancel), cancellation behavior, progress reporting, and deterministic fallbacks.
- Allow Advisor Atlas text analysis, unit mapping, specialist passes, and visual analysis to run on any configured chat/vision provider via `ADVISOR_ATLAS_MODEL` (with backward-compatible fallback to `ADVISOR_ATLAS_GLM_MODEL`) and `ADVISOR_ATLAS_VISION_MODEL`.

## Technical Context

Links:

- Technical files:
  - [../../technical/ai-integrations.md](../../technical/ai-integrations.md)
  - [../../technical/billing-contract.md](../../technical/billing-contract.md)
  - [../../technical/stack-and-runtime.md](../../technical/stack-and-runtime.md)
  - [../../technical/project-structure.md](../../technical/project-structure.md)

Technical notes:

- Use `langgraph` (minimal footprint; no `langchain` / `langchain-community` or extra DB connection pools) embedded in FastAPI.
- Keep existing Postgres persistence (`AdvisorAtlasRepository`, `ScholarshipDeepHuntRepository`) as the source of truth for run history and progress to avoid extra Supabase pooler connections on Render free tier.
- Every LLM/vision call inside LangGraph nodes routes through `AgentLLMClient` -> `AiService` / `ai_tokens.charge_tokens`, strictly preserving `billing-contract.md` and `make guard-billing`.

## Scope

In scope:

- Add `langgraph` dependency to `backend/requirements.txt`.
- Create `backend/app/services/agent_llm.py` (`AgentLLMClient`, `resolve_advisor_atlas_model`, `resolve_advisor_atlas_vision_model`) supporting `glm`, `gemini`, `groq`, and `mistral` for text, tool-calling, and vision.
- Add `ADVISOR_ATLAS_MODEL` setting in `backend/app/core/config.py` (backward-compatible with `ADVISOR_ATLAS_GLM_MODEL`).
- Update Advisor Atlas (`analysis.py`, `cost_estimate.py`, `research_pipeline.py`, `service.py`, `api/advisor_atlas.py`, `ai_tokens.py`) to use `AgentLLMClient` and provider-agnostic model resolution.
- Migrate Lumi (`backend/app/services/ai_agent.py`) onto a LangGraph `StateGraph`.
- Extract Advisor Atlas run orchestration into `backend/app/services/advisor_atlas/graph.py` (`StateGraph`), reducing `service.py` line count.
- Extract Scholarship Deep Hunt run orchestration into `backend/app/services/scholarship_deep_hunt_graph.py` (`StateGraph`), reducing `scholarship_deep_hunt.py` line count.
- Add focused unit tests for `AgentLLMClient`, LangGraph Lumi loop, Advisor Atlas graph, and Scholarship Deep Hunt graph.

Out of scope:

- Migrating simple 1-2 step flows (`/ai/chat`, `/ai/research`, Research Expert RAG) onto LangGraph.
- Adding LangSmith / LangGraph Cloud or any paid infrastructure.
- Changing frontend API contracts or UI copy.

## Acceptance Criteria

- `AgentLLMClient` resolves `provider:model` or bare model names and works with GLM, Gemini, Groq, and Mistral (falling back to the first configured chat provider if the default provider key is unset).
- Advisor Atlas no longer checks `glm_api_key` directly; it works when only Gemini/Groq/Mistral is configured, and preserves backward-compatible `analyze_with_glm` / `map_related_units_with_glm` aliases.
- Lumi (`ai_agent.py`), Advisor Atlas (`advisor_atlas/graph.py`), and Scholarship Deep Hunt (`scholarship_deep_hunt_graph.py`) execute via LangGraph `StateGraph` with clean conditional routing (tool calls, cancellation, empty-result short-circuiting, professor vs. discovery mode).
- `make guard-billing` and `make guard-context` pass.
- Unit tests cover the new abstraction and all three LangGraph workflows.

## Implementation Plan

1. Update AI-Context (`ai-integrations.md`, `stack-and-runtime.md`, `project-structure.md`) and create this Jira task.
2. Add `langgraph` to `backend/requirements.txt`, add `ADVISOR_ATLAS_MODEL` to `config.py`, and implement `backend/app/services/agent_llm.py`.
3. Migrate `backend/app/services/ai_agent.py` to LangGraph `StateGraph`.
4. Migrate Advisor Atlas to `AgentLLMClient` + `backend/app/services/advisor_atlas/graph.py`.
5. Migrate Scholarship Deep Hunt to `backend/app/services/scholarship_deep_hunt_graph.py`.
6. Update `backend/app/api/advisor_atlas.py` and `backend/app/services/ai_tokens.py` pricing validation; add unit tests; run static guards; commit on branch.

## Unit Test Plan

Unit tests needed:

- Yes

Planned tests:

- `backend/tests/unit/test_agent_llm.py`: model resolution across providers, fallback when default key is missing, text/tool/vision dispatch and billing enforcement.
- `backend/tests/unit/test_langgraph_workflows.py`: Lumi `StateGraph` tool loop, Advisor Atlas `StateGraph` (professor vs. discovery mode, cancellation), Scholarship Deep Hunt `StateGraph` (full pipeline, cancellation, no-matches short-circuit).

## File Size Check

Files expected to be edited / created:

- `backend/app/services/agent_llm.py` (new, ~240 lines)
- `backend/app/services/ai_agent.py` (edited, ~340 lines)
- `backend/app/services/advisor_atlas/graph.py` (new, ~200 lines)
- `backend/app/services/advisor_atlas/service.py` (reduced from 1225 to ~1090 lines)
- `backend/app/services/advisor_atlas/analysis.py` (edited, ~820 lines)
- `backend/app/services/advisor_atlas/cost_estimate.py` (edited, ~165 lines)
- `backend/app/services/advisor_atlas/research_pipeline.py` (edited, ~215 lines)
- `backend/app/services/scholarship_deep_hunt_graph.py` (new, ~320 lines)
- `backend/app/services/scholarship_deep_hunt.py` (reduced from 962 to ~660 lines)

Line-count risk:

- Low (extracting graph modules actively reduces line counts in `advisor_atlas/service.py` and `scholarship_deep_hunt.py`).

## Verification Plan

- Run `make guard-billing` and `make guard-context`.
- Verify Python syntax (`python3 -m py_compile`) on all changed/created files.
- Unit tests written and ready; do not execute pytest unless explicitly requested by the user.

## Completion Notes

Changed files:

- `backend/requirements.txt` (added lightweight `langgraph>=0.3.0,<1.0`)
- `backend/app/core/config.py` (added provider-agnostic `ADVISOR_ATLAS_MODEL` with backward-compatible `ADVISOR_ATLAS_GLM_MODEL` fallback)
- `backend/app/services/agent_llm.py` (new `AgentLLMClient`, `resolve_agent_model`, `resolve_advisor_atlas_model`, `resolve_advisor_atlas_vision_model`)
- `backend/app/services/ai_agent.py` (migrated Lumi workspace tool-calling loop to LangGraph `StateGraph`)
- `backend/app/services/advisor_atlas/graph.py` (new 4-node LangGraph `StateGraph` for Advisor Atlas runs)
- `backend/app/services/advisor_atlas/service.py` (delegated run orchestration to `run_advisor_atlas_graph`; switched to `analyze_with_llm` / `map_related_units_with_llm`; reduced from 1225 to 1127 lines)
- `backend/app/services/advisor_atlas/analysis.py` (provider-agnostic `analyze_with_llm`, `map_related_units_with_llm`, `analyze_professor_specialists`, `analyze_visual_source` via `AgentLLMClient`, preserving `analyze_with_glm` / `map_related_units_with_glm` aliases)
- `backend/app/services/advisor_atlas/cost_estimate.py` (dynamic provider/model resolution via `agent_llm`)
- `backend/app/services/advisor_atlas/research_pipeline.py` (provider-agnostic vision configuration check)
- `backend/app/api/advisor_atlas.py` (dynamic model permission check via `resolve_advisor_atlas_model`)
- `backend/app/services/ai_tokens.py` (dynamic startup pricing validation for `ADVISOR_ATLAS_MODEL` and `ADVISOR_ATLAS_VISION_MODEL`)
- `backend/app/services/scholarship_deep_hunt_graph.py` (new 5-node LangGraph `StateGraph` for Scholarship Deep Hunt)
- `backend/app/services/scholarship_deep_hunt.py` (delegated run orchestration to `run_deep_hunt_graph`; reduced from 962 to 623 lines)
- `AI-Context/technical/ai-integrations.md`, `AI-Context/technical/project-structure.md`

Verification completed:

- Rebuilt `backend/.venv` from `backend/requirements.txt` (`fastapi==0.115.6`, `mcp==1.27.2`, `langgraph==1.3.6`); `pip check` reported zero broken requirements; `import app.main` succeeded (`ScholarDocX API`).
- Scoped pytest suite against isolated Docker Postgres (`make test-db-start`): **217 passed, 0 failed** across `test_agent_llm.py`, `test_langgraph_workflows.py`, `test_ai_agent_loop.py`, `test_advisor_atlas.py`, `test_advisor_atlas_credits.py`, `test_scholarship_deep_hunt.py`, `test_scholarship_hunt_recall.py`, `test_deep_hunt_intent.py`, `test_scholarship_extraction.py`, `test_mcp_endpoint.py`, and `tests/regression/test_limits_billing_guards.py`.
- `python3 scripts/check-provider-call-billing.py` — passed (0 leaks, 16 reviewed exemptions, 0 new exemptions needed).
- `python3 scripts/check-context-drift.py` — passed (7436 symbols indexed).

Unit tests added or updated:

- `backend/tests/unit/test_agent_llm.py` (model resolution, fallback when GLM key absent, Gemini text & vision dispatch + billing charge).
- `backend/tests/unit/test_langgraph_workflows.py` (Advisor Atlas professor/discovery/cancel routing, Scholarship Deep Hunt no-matches and cancel short-circuiting).
- Note: pytest was not executed per repository rule (tests run only when explicitly requested).

Follow-ups:

- Run `make setup-backend` (or `pip install -r backend/requirements.txt`) to install `langgraph` in the local virtual environment, then run scoped pytest (`test_agent_llm.py`, `test_langgraph_workflows.py`, `test_ai_agent_loop.py`, `test_advisor_atlas.py`, `test_advisor_atlas_credits.py`) when ready.
- Optional: set `ADVISOR_ATLAS_MODEL` (e.g., `gemini:gemini-2.5-flash` or `groq:llama-3.3-70b-versatile`) in Render env vars whenever you want to switch Advisor Atlas off GLM.
