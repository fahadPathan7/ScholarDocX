# ScholarDocX

A private workspace for Bachelor's, Master's, and PhD applicants to track applications, deadlines, and documents alongside AI agents that find advisors, hunt scholarships, and analyze research papers.

Live at **[scholardocx.onrender.com](https://scholardocx.onrender.com)** · React + FastAPI + LangGraph + PostgreSQL (`pgvector`)

---

## Screenshots

| | |
|---|---|
| ![Landing page](docs/screenshots/landing.png) **Landing** | ![Dashboard](docs/screenshots/dashboard.png) **Dashboard**: counts, pinned items, calendar, notes |
| ![Projects](docs/screenshots/projects.png) **Projects**: one per application goal | ![Project sheets](docs/screenshots/sheet.png) **Project view**: sheets, rows, dates |
| ![AI assistant](docs/screenshots/assistant.png) **Lumi, the AI assistant**: chat + workspace agent | ![Advisor Atlas](docs/screenshots/advisor-atlas.png) **Advisor Atlas**: find and rank professors |
| ![Scholarship Hunt](docs/screenshots/scholarship-hunt.png) **Scholarship Hunt**: goal-driven funding search | ![Research Expert](docs/screenshots/research-expert.png) **Research Expert**: ask questions of a paper |
| ![Sticky notes](docs/screenshots/sticky-notes.png) **Sticky notes** with checklists and due dates | |

---

## Core Functionality

- **Application Workspace**: projects, spreadsheet-style sheets with typed columns, calendar synced to deadlines, sticky notes, whiteboard, and a document vault.
- **Research Expert**: upload paper PDFs and ask questions with passage-grounded answers (`pgvector` + embeddings).
- **Connected Apps (MCP)**: connect Claude Code, Cursor, or VS Code to `/mcp` with a scoped access key to read your workspace and propose changes.
- **Privacy & Metering**: all provider keys stay server-side, user data is strictly isolated, and every AI/search call is credit-metered.

---

## AI Agents

ScholarDocX runs its agentic workflows on **LangGraph** (`StateGraph`) behind a provider-agnostic `AgentLLMClient` facade (GLM, Gemini, Groq, Mistral), so models can be swapped via environment configuration without code changes.

| Agent | Orchestration | What it does |
|---|---|---|
| **Lumi** (`ai_agent.py`) | LangGraph tool loop (≤ 5 steps) | Reads workspace data via `run_read_action` and prepares edits via `propose_changes`. Writes always require explicit user confirmation. |
| **Advisor Atlas** (`advisor_atlas/graph.py`) | LangGraph 4-stage pipeline | Maps academic units, discovers faculty, screens candidates, and builds evidence-backed dossiers with OpenAlex publications and recruitment outlooks. Model-agnostic via `ADVISOR_ATLAS_MODEL`. |
| **Scholarship Deep Hunt** (`scholarship_deep_hunt_graph.py`) | LangGraph 5-stage pipeline | Expands a funding goal into queries, searches, filters, crawls official pages, extracts structured details, and ranks deduplicated opportunities. |

All external AI/search calls degrade gracefully to deterministic fallbacks when a provider key is unavailable.

---

## Connect Your Own AI App (MCP)

Generate an access key in **Profile → Connected apps** and connect your client:

```bash
claude mcp add --transport http scholardocx <backend-url>/mcp --header "Authorization: Bearer <access-key>"
```

Connected apps can read projects, sheets, rows, and deadlines, and queue write suggestions for approval inside ScholarDocX (zero ScholarDocX AI credits used).

---

## Tech Stack

- **Frontend**: React, TypeScript, Vite, Tailwind CSS
- **Backend**: FastAPI (Python 3.13), SQLAlchemy, LangGraph
- **Data**: PostgreSQL + `pgvector` & Object Storage (Supabase)
- **AI & Search**: GLM, Gemini, Groq, Mistral, OpenRouter · Jina embeddings · Brave, Tavily, OpenAlex

---

## Run Locally

```bash
make setup     # install backend + frontend dependencies
make run       # FastAPI on :8000, Vite on :5173
make test      # backend pytest + frontend vitest
```

Configure `backend/.env` with `DATABASE_URL`, `JWT_SECRET`, and any optional provider keys (`GLM_API_KEY`, `GEMINI_API_KEY`, `GROQ_API_KEY`, `MISTRAL_API_KEY`, `TAVILY_API_KEY`, `BRAVE_API_KEY`, `JINA_API_KEY`, `OPENROUTER_API_KEY`). Use `ADVISOR_ATLAS_MODEL` (e.g. `gemini:gemini-2.5-flash` or `GLM-5.3`) to choose the Advisor Atlas model.

Detailed architecture and task history live in [`AI-Context/`](AI-Context/README.md).
