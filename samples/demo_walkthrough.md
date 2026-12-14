# TalentScout Demo Walkthrough

Use the captured sample reports and state AI fallbacks explicitly. A deterministic narrative is not Gemini-generated content.

## 1. Entry-level Data Analyst / Bangalore — quota fallback

Open `samples/clear_request.md` and its JSON. Adzuna returned 50 relevant postings. Gemini skill extraction and narrative generation returned HTTP 429 `RESOURCE_EXHAUSTED`; the report therefore has zero extracted skills and deterministic narrative fallback.

## 2. Senior Data Analyst / Bangalore — Gemini success

Open `samples/senior_data_analyst.md` and its JSON. It records 45 relevant postings, skills extracted from 13 postings, and no Gemini failure/fallback notes. This report indicates successful Gemini skill extraction and structured narrative. Its report JSON does not retain the original seniority form field or model ID.

## 3. Engineer / Bangalore — clarification resumed, narrative fallback

The five files in `samples/engineer_run/` capture the same run:

1. `clarification_question.png` shows the initial Engineer/Bangalore request and the displayed question: “What kind of Engineer do you mean (for example, software, civil, or electrical)?”
2. `submitted_answer.png` shows the answer **Software Engineer**.
3. `execution_logs.txt` records a pause, then start/resume invocations with the same thread ID, `67d0df76-a6ac-40b2-8755-ddb5acf61380`.
4. `final_report.json` and `final_report.md` agree on 49 relevant postings, 20 recent postings, 19 salary disclosures, and 32 postings with extracted skills. All five skill batches completed. Narrative generation received HTTP 503 `UNAVAILABLE`; the final narrative is deterministic fallback.

The root `samples/ambiguous_request.json` is an earlier, separate HTTP 429 run. Do not pair it with the newer screenshots or logs. The new JSON report has a double space in “Software  Engineer,” while its Markdown counterpart has one; the metrics and run notes align.
