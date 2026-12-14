
import os
import requests
from datetime import datetime
from dotenv import load_dotenv

load_dotenv()

BASE_URL = "https://api.adzuna.com/v1/api/jobs"

_COUNTRY_CODES = {
    "us": (
        "us", "usa", "united states", "united states of america", "austin",
        "houston", "dallas", "san antonio", "new york city", "los angeles",
        "san francisco", "chicago", "seattle", "boston", "denver", "miami",
        "atlanta",
    ),
    "gb": ("gb", "uk", "united kingdom", "england", "scotland", "wales", "london", "manchester"),
    "ca": ("ca", "canada", "toronto", "vancouver", "montreal"),
    "au": ("au", "australia", "sydney", "melbourne", "brisbane"),
    "in": ("in", "india", "bangalore", "bengaluru", "mumbai", "delhi", "hyderabad"),
}
_US_STATES = (
    "alabama", "alaska", "arizona", "arkansas", "california", "colorado",
    "connecticut", "delaware", "florida", "georgia", "hawaii", "idaho",
    "illinois", "indiana", "iowa", "kansas", "kentucky", "louisiana",
    "maine", "maryland", "massachusetts", "michigan", "minnesota",
    "mississippi", "missouri", "montana", "nebraska", "nevada",
    "new hampshire", "new jersey", "new mexico", "new york",
    "north carolina", "north dakota", "ohio", "oklahoma", "oregon",
    "pennsylvania", "rhode island", "south carolina", "south dakota",
    "tennessee", "texas", "utah", "vermont", "virginia", "washington",
    "west virginia", "wisconsin", "wyoming",
)


def _log_progress(message):
    timestamp = datetime.now().astimezone().isoformat(timespec="seconds")
    print(f"[TalentScout {timestamp}] {message}", flush=True)


def country_code_for_location(location):
    """Choose an Adzuna market from a location, preserving India as the default."""
    normalized = (location or "").strip().lower()
    for country_code, terms in _COUNTRY_CODES.items():
        if normalized in terms or any(term in normalized for term in terms if len(term) > 3):
            return country_code
    if any(state in normalized for state in _US_STATES):
        return "us"
    return "in"


def search_jobs(role, location, results_per_page=10):
    _log_progress(f"Adzuna search started for {role!r} in {location!r}.")
    app_id = os.getenv("ADZUNA_APP_ID")
    app_key = os.getenv("ADZUNA_APP_KEY")

    if not app_id or not app_key:
        _log_progress("Adzuna search failed: credentials are missing.")
        raise ValueError("Adzuna API credentials are missing in .env")

    country_code = country_code_for_location(location)
    url = f"{BASE_URL}/{country_code}/search/1"

    params = {
        "app_id": app_id,
        "app_key": app_key,
        "results_per_page": min(max(int(results_per_page), 1), 50),
        "what": role,
        "where": location,
        "content-type": "application/json"
    }

    try:
        response = requests.get(url, params=params, timeout=(5, 20))
        response.raise_for_status()
        data = response.json()
    except requests.Timeout:
        _log_progress("Adzuna search timed out.")
        raise
    except requests.RequestException as error:
        status = getattr(getattr(error, "response", None), "status_code", None)
        _log_progress(
            f"Adzuna search failed ({type(error).__name__}"
            f"{f', HTTP {status}' if status else ''})."
        )
        raise
    except ValueError as error:
        _log_progress(f"Adzuna response could not be decoded ({type(error).__name__}).")
        raise

    if not isinstance(data, dict):
        _log_progress("Adzuna returned an unexpected response format.")
        raise ValueError("Adzuna returned an unexpected response format")

    jobs = []

    for job in data.get("results") or []:
        if not isinstance(job, dict):
            continue
        company = job.get("company") or {}
        job_location = job.get("location") or {}
        jobs.append({
            "id": job.get("id"),
            "title": job.get("title"),
            "company": company.get("display_name") if isinstance(company, dict) else None,
            "location": job_location.get("display_name") if isinstance(job_location, dict) else None,
            "description": job.get("description"),
            "salary_min": job.get("salary_min"),
            "salary_max": job.get("salary_max"),
            "created": job.get("created"),
            "url": job.get("redirect_url")
        })

    _log_progress(f"Adzuna search completed with {len(jobs)} postings.")
    return jobs


if __name__ == "__main__":
    results = search_jobs("Python Developer", "Bangalore")

    print(f"\nFound {len(results)} jobs\n")

    for job in results:
        print("Title:", job["title"])
        print("Company:", job["company"])
        print("Location:", job["location"])
        print("Salary:", job["salary_min"], "-", job["salary_max"])
        print("-" * 40)
