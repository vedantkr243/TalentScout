# TalentScout

TalentScout is a compact hiring-market research application. Enter a role and location to retrieve live Adzuna postings and produce a validated market brief covering demand, salary disclosure, compensation, and skills.

## Features

- Searches real job postings through the existing Adzuna integration.
- Uses a LangGraph workflow with a human clarification pause for ambiguous requests.
- Broadens search terms and retries up to two times when the posting target is not met.
- Calculates posting, employer, recent-posting, and salary statistics in Python.
- Uses Gemini for evidence-based skill extraction and structured market narrative, with deterministic fallback when AI services are unavailable.
- Validates the final report with Pydantic and displays JSON and Markdown.
- Includes captured Adzuna/Gemini run reports and a demo walkthrough under `samples/`, with provenance gaps called out where the report schema does not preserve request metadata.

## Technology

Python, LangGraph, LangChain, Gemini through `langchain-google-genai`, Adzuna Jobs API, Pydantic, Streamlit, python-dotenv, and requests.

## Architecture

- `app.py` provides the Streamlit form, clarification UI, and brief display.
- `agent.py` defines the typed graph state, LangChain Adzuna tool, graph nodes, search/retry policy, calculations, and report rendering.
- `jobs.py` calls the Adzuna Jobs API and normalizes its response. It selects a supported market endpoint from common location names and defaults to India to preserve the original behavior.
- `schemas.py` defines the Pydantic models for insights, compensation, recommendations, and the final brief.
- `.env.example` documents required configuration names; keep actual credentials in the ignored `.env`.
- [`ARCHITECTURE.md`](ARCHITECTURE.md) gives a concise workflow and component overview.

## Graph workflow

`intake_request` checks whether role and location are specific enough. Clear requests go directly to `plan_search`; ambiguous requests pause in `clarify_request` using LangGraph `interrupt()`. The Streamlit UI resumes that run with `Command(resume=...)` and the same thread ID.

The graph then plans title variants and the recent-posting window deterministically, retrieves and deduplicates postings through the Adzuna LangChain tool, and checks whether the target of 30 relevant postings was reached. The `@tool` remains available for LangChain model binding, but the normal search workflow invokes it directly rather than spending a Gemini call on a deterministic query. The graph broadens the query for up to two retries, then analyzes the available data. Gemini is used for evidence-based skill extraction and the structured market narrative. Skill extraction skips empty descriptions and processes the remaining postings in sequential batches of 10. Salary/demand statistics are deterministic Python calculations, and Pydantic validates the generated brief.

The checkpointer is in-memory. Paused runs are available only while the Streamlit process is running.

## Installation

Python 3.10 or newer is recommended.

On Windows PowerShell:

```powershell
python -m venv venv
.\venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

On macOS or Linux:

```bash
python -m venv venv
source venv/bin/activate
pip install -r requirements.txt
```

## Environment configuration

Set these variables in `.env`:

```dotenv
GEMINI_API_KEY=your_gemini_api_key
GEMINI_MODEL=gemini-3.5-flash-lite
ADZUNA_APP_ID=your_adzuna_app_id
ADZUNA_APP_KEY=your_adzuna_app_key
```

If `.env` already contains working credentials, keep it as-is and do not replace it with `.env.example`. The application never prints credential values. `GEMINI_MODEL` is optional; the current source default is `gemini-3.5-flash-lite`. Gemini can be omitted for limited deterministic reporting; Adzuna credentials are required for live postings.

## Run the application

```bash
streamlit run app.py
```

Enter a job role, location, seniority, and reporting currency, then choose **Generate Market Brief**. If the role or location is ambiguous, answer the displayed questions and choose **Continue search**.

## API information

- **Adzuna Jobs API:** The application uses the existing `jobs.py` client and its `ADZUNA_APP_ID` and `ADZUNA_APP_KEY`. The API returns live job listings; HTTP errors, timeouts, missing credentials, and empty results are recorded in the run notes.
- **Gemini:** LangChain's `ChatGoogleGenerativeAI` uses `GEMINI_API_KEY`. The current source default is `gemini-3.5-flash-lite`; override it with `GEMINI_MODEL`. Google lists this model as supporting function calling and structured outputs: [Gemini 3.5 Flash Lite model documentation](https://aistudio.google.com/docs/models/gemini-3.5-flash-lite).

Adzuna requests use finite connect/read timeouts, and Gemini calls use the integration's 30-second request timeout. A Gemini HTTP 504 receives at most two retries with exponential backoff (1 second, then 2 seconds); other errors are not retried. The client timeout does not override Google's server-side deadline. The terminal logs progress for searches, model calls, analysis, report generation, and graph completion. Gemini failures include the exception class, message, HTTP/API status, response details, and cause chain in terminal diagnostics; credential values are redacted. If skill extraction remains unavailable, affected batches are omitted without inventing skills and the report run notes disclose the failure. If narrative generation remains unavailable, the report uses deterministic fallback text and records that fallback. Streamlit reports failures and clears the loading indicator when a run ends.

The captured quota-fallback reports identify `gemini-3.8-flash` in their error notes. The current source default is `gemini-3.5-flash-lite`, and `.env` does not set `GEMINI_MODEL`; therefore, those captured runs reflect an earlier model configuration and should not be read as evidence of the current default. The successful Senior-labelled report does not record its model ID.

The reporting currency follows the detected Adzuna market. The currency selector records the requested currency, but no foreign-exchange conversion is performed. Salary values returned by Adzuna are treated as annual amounts. Unreported salary is excluded from salary calculations and its disclosure rate is shown.

## Sample runs

- [`samples/clear_request.json`](samples/clear_request.json) and [`samples/clear_request.md`](samples/clear_request.md): captured Entry-level Data Analyst / Bangalore report; Adzuna returned 50 relevant postings. Gemini skill extraction and narrative generation failed with HTTP 429 `RESOURCE_EXHAUSTED`; skills are empty and the narrative is deterministic fallback, not Gemini output.
- [`samples/senior_data_analyst.json`](samples/senior_data_analyst.json) and [`samples/senior_data_analyst.md`](samples/senior_data_analyst.md): Senior-labelled Bangalore report; 45 relevant postings and skills extracted from 13 postings, with no Gemini failure/fallback note. The report JSON does not retain the original seniority form field.
- [`samples/ambiguous_request.json`](samples/ambiguous_request.json): earlier Software Engineer / Bangalore report with HTTP 429 quota fallback. It is not the final report from the newer clarification evidence run.
- [`samples/engineer_run/`](samples/engineer_run/): complete five-file Engineer/Bangalore evidence set. Screenshots show the initial request, exact clarification question, and submitted “Software Engineer” answer. The logs show the same thread ID for start and resume. The matching final report records 49 relevant postings and skills extracted from 32 postings; narrative generation fell back after HTTP 503 `UNAVAILABLE`.
- [`samples/ambiguous_request.md`](samples/ambiguous_request.md): correlates the newer transcript evidence and distinguishes it from the earlier report.
- [`samples/demo_walkthrough.md`](samples/demo_walkthrough.md): presenter script distinguishes successful Gemini skill extraction from deterministic narrative fallback.

## Known limitations

- Job-market data and salary disclosure depend on Adzuna coverage and may not represent every employer or role.
- Location-to-country selection supports common US, UK, Canadian, Australian, and Indian locations. Unrecognized locations use the India endpoint.
- Salary values are not exchange-rate converted. Values are treated as annual in the Adzuna market currency, and percentiles use each posting's reported salary midpoint (or its sole endpoint).
- Recent-posting counts exclude postings with missing or unparseable dates.
- Skill extraction depends on the text available in each posting and Gemini's ability to identify skills explicitly stated there.
- Gemini quota and availability errors can prevent skill extraction or narrative generation. Failed skill batches are omitted rather than replaced with invented skills; narrative fallback is deterministic and recorded in run notes.
- The earlier `ambiguous_request.json` is a separate HTTP 429 run; use the `engineer_run/` report pair with its screenshots and logs for the completed clarification run.
- The Engineer run's JSON and Markdown normalize the suggested title spacing differently (“Software  Engineer” vs “Software Engineer”); other report metrics and run notes match.
- The reports preserve captured output but do not serialize every form field or the effective Gemini model; see the provenance notes in the sample Markdown files.
- Hiring outlook is a qualitative assessment of the retrieved sample, not a guarantee of hiring outcomes.
