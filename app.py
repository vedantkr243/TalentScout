import os
import uuid
from datetime import datetime

import streamlit as st
from langgraph.types import Command

from agent import graph, log_exception_details, redact_sensitive_text


def _show_result(result: dict) -> None:
    interrupts = result.get("__interrupt__", ())
    if interrupts:
        interrupt_value = getattr(interrupts[0], "value", {})
        st.session_state["pending_questions"] = interrupt_value.get("questions", [])
        st.session_state["pending_fields"] = interrupt_value.get("fields", [])
        st.session_state["pending_request"] = {
            "role": interrupt_value.get("role", ""),
            "location": interrupt_value.get("location", ""),
        }
        st.session_state["brief_result"] = None
        return

    st.session_state["pending_questions"] = []
    if not result.get("brief"):
        raise RuntimeError("The workflow returned without a market brief.")
    st.session_state["brief_result"] = result


def _log_progress(message: str) -> None:
    timestamp = datetime.now().astimezone().isoformat(timespec="seconds")
    print(f"[TalentScout {timestamp}] {message}", flush=True)


def _thread_config() -> dict:
    return {"configurable": {"thread_id": st.session_state["active_thread_id"]}}


def _invoke_graph(graph_input: dict | Command) -> dict:
    _log_progress("LangGraph execution started.")
    try:
        config = _thread_config()
        action = "resume" if isinstance(graph_input, Command) else "start"
        _log_progress(
            f"LangGraph {action} invocation thread_id="
            f"{config['configurable']['thread_id']}."
        )
        result = graph.invoke(graph_input, config=config)
    except Exception as error:
        log_exception_details("LangGraph execution", error)
        _log_progress(f"LangGraph execution failed ({type(error).__name__}).")
        raise

    if result.get("__interrupt__"):
        _log_progress("LangGraph paused for clarification.")
    else:
        _log_progress("LangGraph execution completed.")
    return result


def _safe_error_detail(error: Exception) -> str:
    detail = redact_sensitive_text(error).replace("\r", " ").replace("\n", " ").strip()
    return detail[:240] if detail else type(error).__name__


def _run_workflow(graph_input: dict | Command, spinner_text: str) -> None:
    st.session_state["is_loading"] = True
    try:
        with st.spinner(spinner_text):
            result = _invoke_graph(graph_input)
            _show_result(result)
    except Exception as error:
        _log_progress(f"Streamlit request failed ({type(error).__name__}).")
        if "timeout" in type(error).__name__.lower():
            st.error(
                "A request timed out while preparing the market brief. "
                "Check the terminal progress log for the operation and retry."
            )
        else:
            st.error(
                f"Market brief failed ({type(error).__name__}): {_safe_error_detail(error)}. "
                "Check the terminal progress log for the failed operation."
            )
    finally:
        st.session_state["is_loading"] = False


def _render_brief(result: dict) -> None:
    brief = result.get("brief")
    if not brief:
        return

    recommendation = brief["recommendation"]
    compensation = brief["compensation"]
    st.header("Market brief")
    st.write(brief["summary"])
    first, second = st.columns(2)
    first.metric("Relevant postings", brief["total_relevant_postings"])
    second.metric("Recent postings (30 days)", brief["recent_postings"])

    st.subheader("Market insights")
    for insight in brief["insights"]:
        with st.container(border=True):
            st.markdown(f"**{insight['dimension']}**")
            st.write(insight["finding"])
            st.caption(
                f"Confidence: {insight['confidence']} · "
                f"Based on {insight['postings_count']} postings"
            )

    st.subheader("Compensation")
    st.caption(f"Annual amounts in {compensation['currency']}; no currency conversion applied.")
    salary_columns = st.columns(5)
    salary_labels = [
        ("Minimum", "minimum"),
        ("25th percentile", "percentile_25"),
        ("Median", "median"),
        ("75th percentile", "percentile_75"),
        ("Maximum", "maximum"),
    ]
    for column, (label, key) in zip(salary_columns, salary_labels):
        value = compensation.get(key)
        display = f"{compensation['currency']} {value:,.0f}" if value is not None else "Not disclosed"
        column.metric(label, display)
    st.write(
        f"Salary disclosed in {compensation['salary_disclosed_postings']} postings "
        f"({compensation['salary_disclosure_percentage']}%)."
    )

    st.subheader("Top skills")
    if recommendation["recommended_skills"]:
        st.write(" · ".join(recommendation["recommended_skills"]))
    else:
        st.info("No skills could be extracted from the available descriptions.")
    if brief["top_hiring_employers"]:
        st.caption("Top employers: " + ", ".join(brief["top_hiring_employers"]))

    st.subheader("Hiring outlook")
    st.markdown(f"**{recommendation['hiring_outlook']}** — {recommendation['hiring_outlook_explanation']}")
    st.write(f"Suggested job title: **{recommendation['suggested_job_title']}**")
    st.write(f"Recommended salary band: **{recommendation['recommended_salary_band']}**")

    if brief["run_notes"]:
        st.warning("Some service or data issues were recorded. Expand Run notes for details.")
        with st.expander("Run notes"):
            for note in brief["run_notes"]:
                st.write(f"- {note}")
    if brief["assumptions_and_limitations"]:
        with st.expander("Assumptions and limitations"):
            for item in brief["assumptions_and_limitations"]:
                st.write(f"- {item}")

    with st.expander("JSON output"):
        st.code(result["report_json"], language="json")
    with st.expander("Markdown report"):
        st.markdown(result["report_markdown"])


def main() -> None:
    st.set_page_config(page_title="TalentScout", page_icon="🔎", layout="wide")
    st.title("TalentScout")
    st.write("Explore hiring demand, compensation, and skills using live Adzuna job postings.")
    if not os.getenv("ADZUNA_APP_ID") or not os.getenv("ADZUNA_APP_KEY"):
        st.warning("Adzuna API credentials are missing. Add them to `.env` to retrieve live postings.")
    if not os.getenv("GEMINI_API_KEY"):
        st.warning("Gemini API key is missing. Search and deterministic reporting can still run, but AI analysis will be limited.")

    with st.form("market_request"):
        role = st.text_input("Job role", placeholder="e.g. Data Analyst")
        location = st.text_input("Location", placeholder="e.g. Bangalore")
        seniority = st.selectbox("Seniority", ["Any", "Entry level", "Mid-level", "Senior", "Lead"])
        currency = st.selectbox("Reporting currency", ["INR", "USD", "GBP", "EUR", "CAD", "AUD"])
        submitted = st.form_submit_button("Generate Market Brief", type="primary")

    if submitted:
        st.session_state["active_thread_id"] = str(uuid.uuid4())
        st.session_state["brief_result"] = None
        st.session_state["pending_questions"] = []
        initial_state = {
            "role": role,
            "location": location,
            "seniority": seniority,
            "requested_currency": currency,
            "run_notes": [],
            "assumptions_and_limitations": [],
        }
        _run_workflow(initial_state, "Searching postings and preparing the market brief...")

    questions = st.session_state.get("pending_questions", [])
    if questions:
        st.subheader("A little more detail")
        st.write("Please answer the questions below so the search is relevant.")
        fields = st.session_state.get("pending_fields", [])
        answers = {}
        with st.form("clarification_answers"):
            for question, field in zip(questions, fields):
                default = st.session_state.get("pending_request", {}).get(field, "")
                answers[field] = st.text_input(question, value=default, key=f"clarification_{field}")
            resumed = st.form_submit_button("Continue search", type="primary")
        if resumed:
            _run_workflow(
                Command(resume=answers),
                "Resuming the search and preparing the brief...",
            )

    result = st.session_state.get("brief_result")
    if result:
        _render_brief(result)


if __name__ == "__main__":
    main()
