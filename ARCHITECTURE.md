# TalentScout Architecture

TalentScout is a small Streamlit application backed by a LangGraph workflow. The UI collects a hiring request, starts the graph, and displays the resulting validated market brief as JSON and Markdown.

## Workflow and state

`agent.py` defines `TalentScoutState` as a `TypedDict` and builds a `StateGraph` with nodes for intake, clarification, search planning, fetching postings, checking posting volume, market analysis, and report generation. Conditional routing sends clear requests to planning and sends ambiguous requests to a human pause. The posting check either broadens the planned title variant, up to the configured retry limit, or continues to analysis.

The graph uses LangGraph's in-memory `MemorySaver` checkpointer. `clarify_request` calls `interrupt()` with the questions and request fields. `app.py` displays those questions and resumes the same run using `Command(resume=answers)` with the same `thread_id`. The in-memory checkpoint lasts only while that process is running.

## Search and analysis

`jobs.py` is the existing Adzuna API client. `agent.py` exposes its real results through `search_jobs_tool`, a LangChain `@tool`, and invokes it directly after deterministic query planning. A binding helper keeps the tool available for LangChain model tool calling without an extra Gemini call for routine planning.

Python normalizes and deduplicates postings and calculates demand, recent postings, employer counts, and compensation statistics. Gemini is used for evidence-based skill extraction and concise structured narrative. Skill extraction uses batches and only description text as evidence. HTTP 504 failures receive a bounded retry policy; if AI analysis remains unavailable, affected skills are omitted and deterministic narrative is clearly noted as fallback.

## Validation and reports

Gemini structured narrative and skill extraction use Pydantic models. The final `MarketBrief`, its insights, confidence levels, evidence counts, compensation, and recommendation are validated with Pydantic. Report generation serializes the validated brief to JSON and renders a readable Markdown version. Neither deterministic fallback nor an unavailable AI result is represented as a successful Gemini response.

## Main components

- `app.py`: Streamlit request form, clarification/resume interaction, and report display.
- `agent.py`: typed graph state, nodes, routing, Adzuna tool, analysis, bounded Gemini calls, fallbacks, and report rendering.
- `jobs.py`: Adzuna HTTP integration and posting normalization.
- `schemas.py`: Pydantic market report schemas.
