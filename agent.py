import json
import math
import os
import re
import statistics
import time
from collections import Counter
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from typing import Any, Callable, Literal, TypedDict

import requests
from dotenv import load_dotenv
from langchain_core.tools import tool
from langgraph.checkpoint.memory import MemorySaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt
from pydantic import BaseModel, ConfigDict, Field

from jobs import country_code_for_location, search_jobs
from schemas import (
    CompensationSummary,
    HiringOutlook,
    MarketBrief,
    MarketInsight,
    MarketRecommendation,
)

load_dotenv()

TARGET_POSTINGS = 30
MAX_SEARCH_RETRIES = 2
RECENT_DAYS = 30
SKILL_BATCH_SIZE = 10
MAX_SKILLS_PER_POSTING = 12
MAX_SKILL_DESCRIPTION_CHARS = 2400
GEMINI_REQUEST_TIMEOUT_SECONDS = 30
GEMINI_504_MAX_RETRIES = 2
GEMINI_504_BACKOFF_SECONDS = 1
_CURRENCY_BY_COUNTRY = {
    "au": "AUD",
    "ca": "CAD",
    "gb": "GBP",
    "in": "INR",
    "us": "USD",
}
_SKILL_ALIASES = {
    "postgres": "PostgreSQL",
    "postgresql": "PostgreSQL",
    "js": "JavaScript",
    "javascript": "JavaScript",
    "k8s": "Kubernetes",
    "kubernetes": "Kubernetes",
}
_GENERIC_ROLE_WORDS = {
    "a", "an", "and", "at", "engineer", "job", "jobs", "of", "or",
    "role", "senior", "junior", "mid", "level", "the", "with",
}


class TalentScoutState(TypedDict, total=False):
    role: str
    location: str
    seniority: str
    requested_currency: str
    is_clear: bool
    clarification_questions: list[str]
    clarification_fields: list[str]
    clarification_answers: dict[str, str]
    plan: dict[str, Any]
    query_index: int
    retries: int
    jobs: list[dict[str, Any]]
    should_retry: bool
    run_notes: list[str]
    assumptions_and_limitations: list[str]
    analysis: dict[str, Any]
    report_json: str
    report_markdown: str
    brief: dict[str, Any]


class SkillExtraction(BaseModel):
    model_config = ConfigDict(extra="forbid")

    skills_by_job: list[list[str]] = Field(default_factory=list)


class BriefNarrative(BaseModel):
    model_config = ConfigDict(extra="forbid")

    summary: str
    demand_observation: str
    compensation_observation: str
    skills_observation: str
    hiring_outlook: HiringOutlook
    hiring_outlook_explanation: str


@lru_cache(maxsize=1)
def get_llm():
    api_key = os.getenv("GEMINI_API_KEY")
    if not api_key:
        return None

    from langchain_google_genai import ChatGoogleGenerativeAI

    return ChatGoogleGenerativeAI(
        model=os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite"),
        api_key=api_key,
        request_timeout=GEMINI_REQUEST_TIMEOUT_SECONDS,
        retries=1,
    )


def _log_progress(message: str) -> None:
    timestamp = datetime.now().astimezone().isoformat(timespec="seconds")
    print(f"[TalentScout {timestamp}] {message}", flush=True)


def redact_sensitive_text(value: Any) -> str:
    try:
        text = str(value)
    except Exception as error:
        text = f"<could not format {type(value).__name__}: {type(error).__name__}>"
    for name in ("GEMINI_API_KEY", "GOOGLE_API_KEY", "ADZUNA_APP_ID", "ADZUNA_APP_KEY"):
        secret = os.getenv(name)
        if secret:
            text = text.replace(secret, "[REDACTED]")
    text = re.sub(
        r"(?i)([?&](?:key|api_key)=)[^&\s]+",
        r"\1[REDACTED]",
        text,
    )
    text = re.sub(
        r"(?i)(x-goog-api-key\s*[:=]\s*)[^\s,;]+",
        r"\1[REDACTED]",
        text,
    )
    return re.sub(r"\bAIza[0-9A-Za-z_-]{20,}\b", "[REDACTED]", text)


def _safe_diagnostic_value(value: Any) -> Any:
    if value is None:
        return None
    if isinstance(value, dict):
        redacted = {}
        for key, item in value.items():
            normalized_key = re.sub(r"[^a-z]", "", str(key).lower())
            if normalized_key in {
                "key", "apikey", "geminiapikey", "googleapikey",
                "authorization", "xgoogapikey",
            }:
                redacted[key] = "[REDACTED]"
            else:
                redacted[key] = _safe_diagnostic_value(item)
        return redacted
    if isinstance(value, (list, tuple)):
        return [_safe_diagnostic_value(item) for item in value]
    return redact_sensitive_text(value)


def _response_diagnostics(response: Any) -> dict[str, Any] | None:
    if response is None:
        return None
    details: dict[str, Any] = {}
    for name in ("status_code", "reason", "url", "text"):
        try:
            value = getattr(response, name, None)
        except Exception as error:
            value = f"<{type(error).__name__} reading {name}>"
        if value is not None:
            details[name] = _safe_diagnostic_value(value)
    try:
        json_method = getattr(response, "json", None)
    except Exception:
        json_method = None
    if callable(json_method):
        try:
            details["json"] = _safe_diagnostic_value(json_method())
        except Exception:
            pass
    return details


def log_exception_details(operation: str, error: BaseException) -> None:
    chain = []
    current: BaseException | None = error
    seen: set[int] = set()
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        try:
            response = getattr(current, "response", None)
        except Exception:
            response = None
        try:
            http_status = getattr(response, "status_code", None)
            code = getattr(current, "code", None)
            api_status = getattr(current, "status", None)
            api_message = getattr(current, "message", None)
            response_details = getattr(current, "details", None)
        except Exception:
            http_status = None
            code = None
            api_status = None
            api_message = None
            response_details = None
        if http_status is None:
            if isinstance(code, int) and 100 <= code <= 599:
                http_status = code
        item = {
            "exception_class": f"{type(current).__module__}.{type(current).__name__}",
            "message": redact_sensitive_text(current),
            "http_status": http_status,
            "api_status": _safe_diagnostic_value(api_status),
            "api_message": _safe_diagnostic_value(api_message),
            "response_details": _safe_diagnostic_value(response_details),
            "response": _response_diagnostics(response),
        }
        chain.append(item)
        current = current.__cause__ or current.__context__

    _log_progress(
        f"{operation} exception details: "
        + json.dumps(_safe_diagnostic_value(chain), ensure_ascii=False, default=str)
    )


def _invoke_gemini(label: str, operation: Callable[[], Any]) -> Any:
    for attempt in range(GEMINI_504_MAX_RETRIES + 1):
        _log_progress(
            f"Gemini invocation started: {label} "
            f"(attempt {attempt + 1}/{GEMINI_504_MAX_RETRIES + 1})."
        )
        try:
            result = operation()
        except Exception as error:
            status = _http_status_from_exception(error)
            message = redact_sensitive_text(error).replace("\r", " ").replace("\n", " ")
            _log_progress(
                f"Gemini invocation failed: operation={label}; "
                f"status={status if status is not None else 'unknown'}; message={message}"
            )
            if status == 504 and attempt < GEMINI_504_MAX_RETRIES:
                delay = GEMINI_504_BACKOFF_SECONDS * (2 ** attempt)
                _log_progress(
                    f"Retrying Gemini operation {label} after HTTP 504 "
                    f"(retry {attempt + 1}/{GEMINI_504_MAX_RETRIES}) in {delay}s."
                )
                time.sleep(delay)
                continue
            raise
        _log_progress(f"Gemini invocation completed: {label}.")
        return result
    raise RuntimeError(f"Gemini retry loop ended unexpectedly for {label}.")


def _http_status_from_exception(error: BaseException) -> int | None:
    current: BaseException | None = error
    seen: set[int] = set()
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        try:
            response = getattr(current, "response", None)
            candidates = (
                getattr(response, "status_code", None),
                getattr(current, "status_code", None),
                getattr(current, "code", None),
                getattr(current, "status", None),
            )
        except Exception:
            candidates = ()
        for candidate in candidates:
            try:
                status = int(candidate)
            except (TypeError, ValueError):
                continue
            if 100 <= status <= 599:
                return status
        current = current.__cause__ or current.__context__
    return None


def _gemini_error_summary(error: Exception) -> str:
    status = _http_status_from_exception(error)
    message = redact_sensitive_text(error).replace("\r", " ").replace("\n", " ").strip()
    status_text = f", HTTP {status}" if status is not None else ""
    return f"{type(error).__name__}{status_text}: {message[:240]}"


def _get_llm_or_note(notes: list[str]):
    try:
        return get_llm()
    except Exception as error:
        log_exception_details("Gemini client initialization", error)
        _add_note(notes, f"Gemini could not be initialized ({type(error).__name__}); deterministic fallback will be used.")
        return None


def _add_note(notes: list[str], note: str) -> list[str]:
    if note not in notes:
        notes.append(note)
    return notes


def _number(value: Any) -> float | None:
    try:
        result = float(value)
    except (TypeError, ValueError):
        return None
    if result <= 0 or not math.isfinite(result):
        return None
    return result


def _normalize_job(job: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": str(job.get("id")).strip() if job.get("id") is not None else None,
        "title": str(job.get("title") or "").strip(),
        "company": str(job.get("company") or "").strip(),
        "location": str(job.get("location") or "").strip(),
        "description": str(job.get("description") or "").strip(),
        "salary_min": _number(job.get("salary_min")),
        "salary_max": _number(job.get("salary_max")),
        "created": str(job.get("created") or "").strip(),
        "url": str(job.get("url") or "").strip(),
    }


def _job_identity(job: dict[str, Any]) -> tuple[str, ...]:
    if job.get("id"):
        return ("id", job["id"])
    return (
        "title-company",
        re.sub(r"\W+", " ", job.get("title", "").lower()).strip(),
        re.sub(r"\W+", " ", job.get("company", "").lower()).strip(),
    )


def _role_keywords(role: str) -> set[str]:
    return {
        word for word in re.findall(r"[a-z0-9+#.]+", role.lower())
        if word not in _GENERIC_ROLE_WORDS
    }


def _is_relevant(job: dict[str, Any], role: str) -> bool:
    keywords = _role_keywords(role)
    if not keywords:
        return True
    title_words = set(re.findall(r"[a-z0-9+#.]+", job.get("title", "").lower()))
    return bool(keywords.intersection(title_words))


def _parse_tool_result(result: Any) -> list[dict[str, Any]]:
    if isinstance(result, list):
        return [item for item in result if isinstance(item, dict)]
    if isinstance(result, str):
        parsed = json.loads(result)
        if isinstance(parsed, list):
            return [item for item in parsed if isinstance(item, dict)]
    return []


@tool
def search_jobs_tool(role: str, location: str, results_per_page: int = 50) -> str:
    """Search real Adzuna job postings for a role and location. Returns JSON records."""
    jobs = search_jobs(role, location, results_per_page)
    normalized = [_normalize_job(job) for job in jobs if isinstance(job, dict)]
    unique_jobs = []
    seen = set()
    for job in normalized:
        identity = _job_identity(job)
        if identity not in seen:
            seen.add(identity)
            unique_jobs.append(job)
    return json.dumps(unique_jobs, ensure_ascii=False)


def bind_search_jobs_tool(llm: Any) -> Any:
    """Bind the Adzuna LangChain tool to a chat model when tool calling is needed."""
    return llm.bind_tools([search_jobs_tool])


def _clarification_for(role: str, location: str) -> tuple[list[str], list[str]]:
    questions: list[str] = []
    fields: list[str] = []
    if not role:
        questions.append("What job title or role are you hiring for?")
        fields.append("role")
    elif not _role_keywords(role):
        questions.append(
            f"What kind of {role} do you mean (for example, software, civil, or electrical)?"
        )
        fields.append("role")

    if not location:
        questions.append("Which city, metro area, or region should we search?")
        fields.append("location")
    elif location.strip().lower() in {
        "texas", "california", "florida", "new york", "united states", "usa", "us"
    }:
        questions.append(f"Which city or metro area in {location} should we focus on?")
        fields.append("location")

    return questions[:3], fields[:3]


def intake_request(state: TalentScoutState) -> dict[str, Any]:
    role = (state.get("role") or "").strip()
    location = (state.get("location") or "").strip()
    questions, fields = _clarification_for(role, location)
    notes = list(state.get("run_notes") or [])
    if not os.getenv("GEMINI_API_KEY"):
        _add_note(notes, "GEMINI_API_KEY is not configured; deterministic analysis and fallback report text will be used.")
    if not os.getenv("ADZUNA_APP_ID") or not os.getenv("ADZUNA_APP_KEY"):
        _add_note(notes, "Adzuna credentials are not configured; no live postings can be retrieved.")
    return {
        "role": role,
        "location": location,
        "is_clear": not questions,
        "clarification_questions": questions,
        "clarification_fields": fields,
        "run_notes": notes,
    }


def clarify_request(state: TalentScoutState) -> dict[str, Any]:
    questions = state.get("clarification_questions") or []
    answers = interrupt({
        "questions": questions,
        "fields": state.get("clarification_fields") or [],
        "role": state.get("role", ""),
        "location": state.get("location", ""),
    })
    answers = answers if isinstance(answers, dict) else {}
    role = str(answers.get("role") or state.get("role") or "").strip()
    original_location = (state.get("location") or "").strip()
    location = str(answers.get("location") or original_location).strip()
    if (
        original_location.lower() in {"texas", "california", "florida", "new york"}
        and location
        and original_location.lower() not in location.lower()
    ):
        location = f"{location}, {original_location}"
    seniority = str(answers.get("seniority") or state.get("seniority") or "Any").strip()
    notes = list(state.get("run_notes") or [])
    if not role or not location:
        _add_note(notes, "Clarification was incomplete; the search proceeded with the available request details.")
    return {
        "role": role,
        "location": location,
        "seniority": seniority,
        "clarification_answers": {str(key): str(value) for key, value in answers.items()},
        "run_notes": notes,
    }


def _title_variants(role: str, seniority: str) -> list[str]:
    variants = []
    if seniority and seniority.lower() not in {"any", "all", "not specified"}:
        variants.append(f"{seniority} {role}")
    variants.append(role)
    normalized_role = role.lower()
    synonyms = {
        "software engineer": "software developer",
        "software developer": "software engineer",
        "data analyst": "business intelligence analyst",
        "product manager": "product owner",
        "frontend developer": "frontend engineer",
        "backend developer": "backend engineer",
    }
    if normalized_role in synonyms:
        variants.append(synonyms[normalized_role])
    else:
        role_words = [
            word for word in re.findall(r"[a-z0-9+#.]+", role.lower())
            if word not in _GENERIC_ROLE_WORDS
        ]
        broadened = " ".join(role_words[:-1]) if len(role_words) > 1 else f"{role} jobs"
        variants.append(broadened)
    return list(dict.fromkeys(item.strip() for item in variants if item.strip()))[:3]


def plan_search(state: TalentScoutState) -> dict[str, Any]:
    role = state.get("role") or "job"
    location = state.get("location") or ""
    seniority = state.get("seniority") or "Any"
    market_currency = _CURRENCY_BY_COUNTRY.get(country_code_for_location(location), "INR")
    limitations = list(state.get("assumptions_and_limitations") or [])
    requested_currency = (state.get("requested_currency") or market_currency).upper()
    if requested_currency != market_currency:
        limitations.append(
            f"Adzuna results for {location} use {market_currency}; no exchange-rate conversion to "
            f"{requested_currency} was applied."
        )
    if country_code_for_location(location) == "in" and location.lower() not in {
        "india", "bangalore", "bengaluru", "mumbai", "delhi"
    }:
        limitations.append(
            "The location did not identify a supported Adzuna country, so the existing India market endpoint was used."
        )
    return {
        "plan": {
            "title_variants": _title_variants(role, seniority),
            "location": location,
            "seniority": seniority,
            "date_range_days": RECENT_DAYS,
            "target_postings": TARGET_POSTINGS,
            "market_currency": market_currency,
            "requested_currency": requested_currency,
        },
        "query_index": 0,
        "retries": 0,
        "jobs": list(state.get("jobs") or []),
        "run_notes": list(state.get("run_notes") or []),
        "assumptions_and_limitations": limitations,
    }


def _safe_search_error(error: Exception) -> str:
    if isinstance(error, ValueError):
        return str(error)
    if isinstance(error, requests.HTTPError):
        response = getattr(error, "response", None)
        status = getattr(response, "status_code", None)
        if status == 429:
            return "Adzuna rate limit reached (HTTP 429)."
        return f"Adzuna returned an HTTP error{f' ({status})' if status else ''}."
    if isinstance(error, requests.Timeout):
        return "Adzuna search timed out."
    if isinstance(error, requests.RequestException):
        return "Adzuna could not be reached."
    return f"Job search failed ({type(error).__name__})."


def fetch_jobs(state: TalentScoutState) -> dict[str, Any]:
    plan = state.get("plan") or {}
    variants = plan.get("title_variants") or [state.get("role") or "job"]
    query_index = min(state.get("query_index", 0), len(variants) - 1)
    planned_query = variants[query_index]
    location = plan.get("location") or state.get("location") or ""
    notes = list(state.get("run_notes") or [])
    found: list[dict[str, Any]] = []
    try:
        result = search_jobs_tool.invoke({
            "role": planned_query,
            "location": location,
            "results_per_page": 50,
        })
        found.extend(_parse_tool_result(result))
    except Exception as error:
        _add_note(notes, _safe_search_error(error))

    existing = list(state.get("jobs") or [])
    seen = {_job_identity(_normalize_job(job)) for job in existing}
    for raw_job in found:
        job = _normalize_job(raw_job)
        if not job["title"] or not _is_relevant(job, state.get("role") or ""):
            continue
        identity = _job_identity(job)
        if identity not in seen:
            seen.add(identity)
            existing.append(job)
    if not found:
        _add_note(notes, f"No postings were returned for the search query '{planned_query}' in {location or 'the requested area'}.")
    return {"jobs": existing, "run_notes": notes}


def check_postings(state: TalentScoutState) -> dict[str, Any]:
    plan = state.get("plan") or {}
    jobs = state.get("jobs") or []
    target = int(plan.get("target_postings", TARGET_POSTINGS))
    retries = state.get("retries", 0)
    variants = plan.get("title_variants") or []
    if len(jobs) >= target or retries >= MAX_SEARCH_RETRIES or state.get("query_index", 0) + 1 >= len(variants):
        should_retry = False
    else:
        should_retry = True
    if should_retry:
        retries += 1
        return {
            "should_retry": True,
            "retries": retries,
            "query_index": state.get("query_index", 0) + 1,
        }
    return {"should_retry": False}


def _percentile(values: list[float], percentile: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    if len(ordered) == 1:
        return ordered[0]
    position = (len(ordered) - 1) * percentile
    lower = int(position)
    upper = min(lower + 1, len(ordered) - 1)
    fraction = position - lower
    return ordered[lower] + (ordered[upper] - ordered[lower]) * fraction


def _parse_created(value: str) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(timezone.utc)
    except (TypeError, ValueError):
        return None


def _normalize_skill(skill: str) -> str:
    cleaned = re.sub(r"\s+", " ", skill).strip()
    alias = _SKILL_ALIASES.get(cleaned.lower())
    return alias or cleaned


def _skill_evidence_text(description: Any) -> str:
    text = re.sub(r"\s+", " ", str(description or "")).strip()
    if len(text) <= MAX_SKILL_DESCRIPTION_CHARS:
        return text
    separator = " ... "
    available = MAX_SKILL_DESCRIPTION_CHARS - len(separator)
    head_length = available * 2 // 3
    tail_length = available - head_length
    return f"{text[:head_length]}{separator}{text[-tail_length:]}"


def _parse_model_output(output: Any, model_type: type[BaseModel]) -> BaseModel:
    if isinstance(output, model_type):
        return output
    if isinstance(output, dict):
        return model_type.model_validate(output)
    content = getattr(output, "content", output)
    if isinstance(content, list):
        content = "\n".join(
            str(item.get("text", "")) if isinstance(item, dict) else str(item)
            for item in content
        )
    text = str(content).strip()
    code_block = re.search(r"```(?:json)?\s*(.*?)```", text, re.DOTALL | re.IGNORECASE)
    if code_block:
        text = code_block.group(1).strip()
    return model_type.model_validate_json(text)


def _extract_skills(jobs: list[dict[str, Any]], notes: list[str]) -> tuple[Counter, int]:
    _log_progress(f"Skill extraction started for {len(jobs)} postings.")
    jobs_with_descriptions = [
        job for job in jobs
        if str(job.get("description") or "").strip()
    ]
    skipped = len(jobs) - len(jobs_with_descriptions)
    if skipped:
        _add_note(
            notes,
            f"Skill extraction skipped {skipped} postings with no job-description text.",
        )
    if not jobs_with_descriptions:
        _log_progress("Skill extraction skipped: no job descriptions contain evidence.")
        return Counter(), 0

    llm = _get_llm_or_note(notes)
    if llm is None:
        _log_progress("Skill extraction skipped: Gemini is unavailable.")
        return Counter(), 0
    counts: Counter = Counter()
    jobs_with_skills = 0
    batch_count = (len(jobs_with_descriptions) + SKILL_BATCH_SIZE - 1) // SKILL_BATCH_SIZE
    for batch_number, start in enumerate(
        range(0, len(jobs_with_descriptions), SKILL_BATCH_SIZE),
        start=1,
    ):
        batch = jobs_with_descriptions[start:start + SKILL_BATCH_SIZE]
        payload = [
            {
                "index": start + index,
                "title": job.get("title", ""),
                "description": _skill_evidence_text(job.get("description", "")),
            }
            for index, job in enumerate(batch)
        ]
        prompt = (
            "Extract only skills explicitly required or mentioned in each job description. "
            "Do not infer skills. Return exactly one skills_by_job list per input job in input "
            "order. Include at most 12 concise skill names per job, without explanations or "
            "duplicates; use an empty list when no skills are explicitly stated.\n"
            f"Jobs: {json.dumps(payload, ensure_ascii=False)}"
        )
        try:
            extracted = _parse_model_output(
                _invoke_gemini(
                    f"skill extraction batch {batch_number}/{batch_count}",
                    lambda: llm.with_structured_output(SkillExtraction).invoke(prompt),
                ),
                SkillExtraction,
            )
        except Exception as error:
            log_exception_details("Gemini skill extraction", error)
            _add_note(
                notes,
                f"Gemini skill extraction failed for a batch ({_gemini_error_summary(error)}). "
                "That batch was omitted; no skills were inferred.",
            )
            if _http_status_from_exception(error) == 504:
                remaining = len(jobs_with_descriptions) - start - len(batch)
                if remaining:
                    _add_note(
                        notes,
                        f"Skill extraction stopped after repeated HTTP 504 errors; "
                        f"{remaining} postings were not sent to Gemini.",
                    )
                break
            continue
        skill_lists = extracted.skills_by_job
        if len(skill_lists) != len(batch):
            _add_note(notes, "Gemini returned an incomplete skill batch; only returned job entries were counted.")
        for skills in skill_lists[:len(batch)]:
            normalized = []
            seen_skills = set()
            for skill in skills:
                skill_name = _normalize_skill(str(skill))
                if skill_name and skill_name not in seen_skills:
                    seen_skills.add(skill_name)
                    normalized.append(skill_name)
                if len(normalized) >= MAX_SKILLS_PER_POSTING:
                    break
            if normalized:
                jobs_with_skills += 1
                counts.update(normalized)
    _log_progress(f"Skill extraction completed for {jobs_with_skills} postings with extracted skills.")
    return counts, jobs_with_skills


def analyze_market(state: TalentScoutState) -> dict[str, Any]:
    jobs = list(state.get("jobs") or [])
    notes = list(state.get("run_notes") or [])
    plan = state.get("plan") or {}
    now = datetime.now(timezone.utc)
    cutoff = now - timedelta(days=int(plan.get("date_range_days", RECENT_DAYS)))
    recent_count = sum(
        1 for job in jobs
        if (created := _parse_created(job.get("created", ""))) is not None
        and cutoff <= created <= now
    )
    employers = Counter(job["company"] for job in jobs if job.get("company"))
    top_employers = [
        {"company": company, "postings": count}
        for company, count in employers.most_common(5)
    ]

    disclosed = [
        job for job in jobs
        if _number(job.get("salary_min")) is not None or _number(job.get("salary_max")) is not None
    ]
    salary_values = []
    salary_midpoints = []
    inconsistent_salary_count = 0
    for job in disclosed:
        minimum = _number(job.get("salary_min"))
        maximum = _number(job.get("salary_max"))
        if minimum is not None and maximum is not None and minimum > maximum:
            inconsistent_salary_count += 1
            continue
        if minimum is not None:
            salary_values.append(minimum)
        if maximum is not None:
            salary_values.append(maximum)
        salary_midpoints.append(
            (minimum + maximum) / 2 if minimum is not None and maximum is not None
            else minimum if minimum is not None
            else maximum
        )
    market_currency = plan.get("market_currency", "INR")
    compensation = {
        "currency": market_currency,
        "period": "annual",
        "minimum": min(salary_values) if salary_values else None,
        "maximum": max(salary_values) if salary_values else None,
        "median": statistics.median(salary_midpoints) if salary_midpoints else None,
        "percentile_25": _percentile(salary_midpoints, 0.25),
        "percentile_75": _percentile(salary_midpoints, 0.75),
        "salary_disclosed_postings": len(disclosed),
        "salary_disclosure_percentage": round(len(disclosed) * 100 / len(jobs), 1) if jobs else 0.0,
    }

    skill_counts, jobs_with_skills = _extract_skills(jobs, notes)
    top_skills = [
        {"skill": skill, "postings": count}
        for skill, count in skill_counts.most_common(10)
    ]
    if jobs and not disclosed:
        _add_note(notes, "No postings disclosed salary; compensation figures are unavailable.")
    if inconsistent_salary_count:
        _add_note(
            notes,
            f"Excluded {inconsistent_salary_count} postings with inconsistent salary ranges from salary calculations.",
        )
    if len(jobs) < int(plan.get("target_postings", TARGET_POSTINGS)):
        _add_note(
            notes,
            f"Insufficient relevant postings: retrieved {len(jobs)} of the "
            f"{plan.get('target_postings', TARGET_POSTINGS)} target after {state.get('retries', 0)} retries.",
        )
    limitations = list(state.get("assumptions_and_limitations") or [])
    limitations.extend([
        "Recent postings means postings dated within the 30 days before this report; missing or unparsable dates are not counted as recent.",
        "Adzuna salary values are treated as annual amounts in the market currency. Values are not converted between currencies.",
        "Salary percentiles use each posting with a valid disclosed range's midpoint (or its sole reported endpoint); inconsistent ranges are excluded.",
        "Skill counts reflect skills Gemini could explicitly extract from available descriptions; descriptions can be incomplete.",
    ])
    if not jobs:
        limitations.append("No postings were available, so demand, salary, and skills conclusions are limited.")
    return {
        "analysis": {
            "total_relevant_postings": len(jobs),
            "recent_postings": recent_count,
            "top_hiring_employers": top_employers,
            "compensation": compensation,
            "top_skills": top_skills,
            "jobs_with_skills": jobs_with_skills,
        },
        "run_notes": notes,
        "assumptions_and_limitations": list(dict.fromkeys(limitations)),
    }


def _confidence(postings_count: int) -> Literal["High", "Medium", "Low"]:
    if postings_count >= 30:
        return "High"
    if postings_count >= 10:
        return "Medium"
    return "Low"


def _salary_band(compensation: dict[str, Any]) -> str:
    minimum = compensation.get("percentile_25")
    maximum = compensation.get("percentile_75")
    currency = compensation.get("currency", "INR")
    if minimum is None or maximum is None:
        return "Not available (insufficient disclosed salary data)"
    return f"{currency} {minimum:,.0f}-{maximum:,.0f} per year"


def _narrative(
    state: TalentScoutState,
    analysis: dict[str, Any],
    notes: list[str],
) -> BriefNarrative:
    jobs_count = analysis["total_relevant_postings"]
    llm = _get_llm_or_note(notes) if jobs_count else None
    if not jobs_count:
        _add_note(
            notes,
            "Gemini narrative generation was skipped because no relevant postings were available; deterministic report text was used.",
        )
    compensation = analysis["compensation"]
    top_skills = analysis["top_skills"]
    context = {
        "role": state.get("role"),
        "location": state.get("location"),
        "statistics": {
            "total_relevant_postings": jobs_count,
            "recent_postings": analysis["recent_postings"],
            "top_hiring_employers": analysis["top_hiring_employers"],
            "compensation": compensation,
            "top_skills": top_skills,
            "jobs_with_extracted_skills": analysis["jobs_with_skills"],
        },
        "rules": [
            "Use only the supplied calculated statistics.",
            "Do not invent numeric statistics, employers, skills, or market facts.",
            "Keep observations evidence-bound and concise.",
        ],
    }
    if llm is not None:
        try:
            result = _invoke_gemini(
                "structured market narrative",
                lambda: llm.with_structured_output(BriefNarrative).invoke(
                    "Write a concise market brief narrative from this computed data. "
                    "Choose the hiring outlook only from the allowed schema values.\n"
                    + json.dumps(context, ensure_ascii=False)
                ),
            )
            return _parse_model_output(result, BriefNarrative)
        except Exception as error:
            log_exception_details("Gemini structured market narrative", error)
            _add_note(
                notes,
                f"Gemini report generation failed ({_gemini_error_summary(error)}); "
                "deterministic report text was used.",
            )

    if jobs_count == 0:
        outlook: HiringOutlook = "Hard to fill"
        summary = "No relevant job postings were retrieved, so market conclusions are limited."
    elif jobs_count < TARGET_POSTINGS:
        outlook = "Hard to fill"
        summary = f"The search retrieved {jobs_count} relevant postings; this is below the target, so conclusions should be treated cautiously."
    else:
        outlook = "Competitive"
        summary = f"The search retrieved {jobs_count} relevant postings for {state.get('role')} in {state.get('location')}."
    salary_summary = (
        f"Salary disclosure was {compensation['salary_disclosure_percentage']}%."
        if compensation["salary_disclosed_postings"]
        else "No salary information was disclosed in the retrieved postings."
    )
    skill_summary = (
        "Most mentioned skills: " + ", ".join(item["skill"] for item in top_skills[:5]) + "."
        if top_skills else "Skills could not be extracted from the available job descriptions."
    )
    return BriefNarrative(
        summary=summary,
        demand_observation=f"{jobs_count} relevant postings were retrieved, including {analysis['recent_postings']} recent postings.",
        compensation_observation=salary_summary,
        skills_observation=skill_summary,
        hiring_outlook=outlook,
        hiring_outlook_explanation=(
            "The available posting volume is below the target, so attracting candidates may be difficult."
            if outlook == "Hard to fill"
            else "The retrieved posting volume provides a market benchmark; validate against candidate availability."
        ),
    )


def _render_markdown(brief: MarketBrief) -> str:
    salary = brief.compensation
    recommendation = brief.recommendation
    salary_values = (
        f"- Minimum: {salary.currency} {salary.minimum:,.0f}\n"
        f"- Maximum: {salary.currency} {salary.maximum:,.0f}\n"
        f"- Median posting midpoint: {salary.currency} {salary.median:,.0f}\n"
        f"- 25th percentile: {salary.currency} {salary.percentile_25:,.0f}\n"
        f"- 75th percentile: {salary.currency} {salary.percentile_75:,.0f}"
        if salary.minimum is not None and salary.maximum is not None
        else "- Salary statistics unavailable (no disclosed salary values)."
    )
    lines = [
        "# TalentScout Market Brief",
        "",
        brief.summary,
        "",
        "## Demand and volume",
        f"- Relevant postings: {brief.total_relevant_postings}",
        f"- Recent postings (last 30 days): {brief.recent_postings}",
        "- Top employers: " + (
            ", ".join(brief.top_hiring_employers) if brief.top_hiring_employers else "None identified"
        ),
        "",
        "## Compensation",
        f"- Salary currency and period: {salary.currency}, {salary.period}",
        salary_values,
        f"- Postings disclosing salary: {salary.salary_disclosed_postings} "
        f"({salary.salary_disclosure_percentage}%)",
        "",
        "## Insights",
    ]
    for insight in brief.insights:
        lines.append(
            f"- **{insight.dimension} ({insight.confidence} confidence; "
            f"{insight.postings_count} postings):** {insight.finding}"
        )
    lines.extend([
        "",
        "## Recommendation",
        f"- Suggested job title: {recommendation.suggested_job_title}",
        f"- Recommended salary band: {recommendation.recommended_salary_band}",
        "- Recommended skills: " + (
            ", ".join(recommendation.recommended_skills) if recommendation.recommended_skills else "No reliable skill data"
        ),
        f"- Hiring outlook: **{recommendation.hiring_outlook}** — {recommendation.hiring_outlook_explanation}",
        "",
        "## Run notes",
    ])
    lines.extend(f"- {note}" for note in brief.run_notes)
    if not brief.run_notes:
        lines.append("- No run issues reported.")
    lines.extend(["", "## Assumptions and limitations"])
    lines.extend(f"- {item}" for item in brief.assumptions_and_limitations)
    return "\n".join(lines)


def _build_report(state: TalentScoutState) -> dict[str, Any]:
    analysis = state.get("analysis") or {}
    notes = list(state.get("run_notes") or [])
    narrative = _narrative(state, analysis, notes)
    total = analysis.get("total_relevant_postings", 0)
    compensation_data = analysis.get("compensation") or {}
    top_skills = analysis.get("top_skills") or []
    employers = analysis.get("top_hiring_employers") or []
    if total < int((state.get("plan") or {}).get("target_postings", TARGET_POSTINGS)):
        _add_note(notes, "The report is based on fewer postings than the target; interpret findings with caution.")

    salary_count = compensation_data.get("salary_disclosed_postings", 0)
    skill_postings = analysis.get("jobs_with_skills", 0)
    outlook_explanation = re.sub(
        r"\s+", " ", narrative.hiring_outlook_explanation
    ).strip()
    insights = [
        MarketInsight(
            dimension="Demand and volume",
            finding=narrative.demand_observation,
            confidence=_confidence(total),
            postings_count=total,
        ),
        MarketInsight(
            dimension="Compensation",
            finding=narrative.compensation_observation,
            confidence=_confidence(salary_count),
            postings_count=salary_count,
        ),
        MarketInsight(
            dimension="Skills",
            finding=narrative.skills_observation,
            confidence=_confidence(skill_postings),
            postings_count=skill_postings,
        ),
    ]
    brief = MarketBrief(
        summary=narrative.summary,
        insights=insights,
        total_relevant_postings=total,
        recent_postings=analysis.get("recent_postings", 0),
        top_hiring_employers=[item["company"] for item in employers],
        compensation=CompensationSummary.model_validate(compensation_data),
        recommendation=MarketRecommendation(
            suggested_job_title=state.get("role") or "Unspecified role",
            recommended_salary_band=_salary_band(compensation_data),
            recommended_skills=[item["skill"] for item in top_skills[:8]],
            hiring_outlook=narrative.hiring_outlook,
            hiring_outlook_explanation=outlook_explanation,
        ),
        run_notes=notes,
        assumptions_and_limitations=state.get("assumptions_and_limitations") or [],
    )
    brief_data = brief.model_dump(mode="json")
    return {
        "brief": brief_data,
        "report_json": json.dumps(brief_data, ensure_ascii=False, indent=2),
        "report_markdown": _render_markdown(brief),
        "run_notes": notes,
    }


def generate_report(state: TalentScoutState) -> dict[str, Any]:
    _log_progress("Market report generation started.")
    try:
        report = _build_report(state)
    except Exception as error:
        log_exception_details("Market report generation", error)
        _log_progress(f"Market report generation failed ({type(error).__name__}).")
        raise
    _log_progress("Market report generation completed.")
    return report


def _route_clarity(state: TalentScoutState) -> str:
    return "plan" if state.get("is_clear") else "clarify"


def _route_postings(state: TalentScoutState) -> str:
    return "retry" if state.get("should_retry") else "analyze"


def build_graph():
    workflow = StateGraph(TalentScoutState)
    workflow.add_node("intake_request", intake_request)
    workflow.add_node("clarify_request", clarify_request)
    workflow.add_node("plan_search", plan_search)
    workflow.add_node("fetch_jobs", fetch_jobs)
    workflow.add_node("check_postings", check_postings)
    workflow.add_node("analyze_market", analyze_market)
    workflow.add_node("generate_report", generate_report)

    workflow.add_edge(START, "intake_request")
    workflow.add_conditional_edges(
        "intake_request",
        _route_clarity,
        {"clarify": "clarify_request", "plan": "plan_search"},
    )
    workflow.add_edge("clarify_request", "plan_search")
    workflow.add_edge("plan_search", "fetch_jobs")
    workflow.add_edge("fetch_jobs", "check_postings")
    workflow.add_conditional_edges(
        "check_postings",
        _route_postings,
        {"retry": "fetch_jobs", "analyze": "analyze_market"},
    )
    workflow.add_edge("analyze_market", "generate_report")
    workflow.add_edge("generate_report", END)
    return workflow.compile(checkpointer=MemorySaver())


graph = build_graph()


__all__ = [
    "Command",
    "graph",
    "log_exception_details",
    "redact_sensitive_text",
    "search_jobs_tool",
]
