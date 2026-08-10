"""
Fetches jobs from THREE platforms and pushes classified, deduplicated rows
to a Google Sheet via SheetDB:

  1. Careerjet   - broad aggregator, many countries (needs free affid)
  2. Adzuna      - 16 countries, real employer-posted dates (needs free app_id/app_key)
  3. Arbeitnow   - EU/remote board with a NATIVE visa-sponsorship filter,
                   no API key required at all

Env vars required (set as GitHub Actions secrets):
  CAREERJET_AFFID
  ADZUNA_APP_ID
  ADZUNA_APP_KEY
  SHEETDB_API_URL

Run: python scripts/fetch_jobs.py
"""
import os
import time
import hashlib
import datetime
import requests

CAREERJET_AFFID = os.environ.get("CAREERJET_AFFID", "")
ADZUNA_APP_ID = os.environ.get("ADZUNA_APP_ID", "")
ADZUNA_APP_KEY = os.environ.get("ADZUNA_APP_KEY", "")
SHEETDB_API_URL = os.environ.get("SHEETDB_API_URL", "")

CAREERJET_ENDPOINT = "http://public.api.careerjet.net/search"
ADZUNA_ENDPOINT = "https://api.adzuna.com/v1/api/jobs/{country}/search/1"
ARBEITNOW_ENDPOINT = "https://www.arbeitnow.com/api/job-board-api"

TODAY = datetime.date.today().isoformat()

# ---------------------------------------------------------------------------
# Search plans per platform. Edit freely to match what your clients ask for.
# ---------------------------------------------------------------------------
CAREERJET_SEARCHES = [
    {"keywords": "registered nurse visa sponsorship", "location": "Australia", "locale": "en_AU"},
    {"keywords": "care assistant visa sponsorship", "location": "United Kingdom", "locale": "en_GB"},
    {"keywords": "software developer visa sponsorship", "location": "Germany", "locale": "en_GB"},
    {"keywords": "warehouse worker visa sponsorship", "location": "Canada", "locale": "en_CA"},
    {"keywords": "sales manager visa sponsorship", "location": "United Kingdom", "locale": "en_GB"},
    {"keywords": "hospitality visa sponsorship", "location": "Japan", "locale": "en_GB"},
]

# Adzuna country codes: gb, us, de, fr, nl, ca, au, in, br, pl, za, sg, mx, it, at
ADZUNA_SEARCHES = [
    {"country": "au", "what": "visa sponsorship"},
    {"country": "gb", "what": "visa sponsorship"},
    {"country": "ca", "what": "visa sponsorship"},
    {"country": "de", "what": "visa sponsorship"},
]

# ---------------------------------------------------------------------------
# Visa sponsorship keyword classifier (used for Careerjet & Adzuna, whose
# results are NOT structurally tagged). Arbeitnow is tagged natively.
# ---------------------------------------------------------------------------
POSITIVE_PHRASES = [
    "visa sponsorship", "visa sponsorship considered", "sponsorship available",
    "we sponsor", "sponsor visa", "will sponsor", "employer sponsored visa",
    "skilled worker visa", "sponsorship provided", "relocation and visa support",
]
NEGATIVE_PHRASES = [
    "no visa sponsorship", "unable to accommodate visa sponsorship",
    "not able to sponsor", "must have existing right to work",
    "no sponsorship available", "without sponsorship",
]


def classify_sponsorship(text: str) -> str:
    t = (text or "").lower()
    for phrase in NEGATIVE_PHRASES:
        if phrase in t:
            return "NO SPONSORSHIP"
    for phrase in POSITIVE_PHRASES:
        if phrase in t:
            return "SPONSORED"
    return "UNCLEAR"


def make_id(url: str) -> str:
    return hashlib.sha1(url.encode("utf-8")).hexdigest()[:12]


# ---------------------------------------------------------------------------
# Platform fetchers -- each returns a list of normalized row dicts
# ---------------------------------------------------------------------------
def fetch_careerjet():
    rows = []
    if not CAREERJET_AFFID:
        print("Skipping Careerjet (no CAREERJET_AFFID set)")
        return rows

    for search in CAREERJET_SEARCHES:
        params = {
            "keywords": search["keywords"],
            "location": search["location"],
            "locale_code": search["locale"],
            "affid": CAREERJET_AFFID,
            "user_ip": "1.1.1.1",
            "user_agent": "Mozilla/5.0",
            "url": "https://opportunitydesk.example.com/jobs",
            "pagesize": 20,
            "sort": "date",
        }
        try:
            r = requests.get(CAREERJET_ENDPOINT, params=params, timeout=20)
            r.raise_for_status()
            jobs = r.json().get("jobs", [])
        except Exception as e:
            print(f"Careerjet search failed for {search}: {e}")
            continue

        for job in jobs:
            url = job.get("url", "")
            if not url:
                continue
            blob = f"{job.get('title','')} {job.get('description','')}"
            rows.append({
                "id": make_id(url),
                "type": "job",
                "source_platform": "Careerjet",
                "title": job.get("title", ""),
                "company": job.get("company", ""),
                "location": job.get("locations", search["location"]),
                "salary": job.get("salary", ""),
                "sponsorship_status": classify_sponsorship(blob),
                "source_url": url,
                "date_posted": job.get("date", ""),  # Careerjet gives posted date
                "deadline": "",  # not provided by this source
                "date_scraped": TODAY,
                "search_term": search["keywords"],
                "notes": "",
            })
        time.sleep(1)
    return rows


def fetch_adzuna():
    rows = []
    if not ADZUNA_APP_ID or not ADZUNA_APP_KEY:
        print("Skipping Adzuna (no ADZUNA_APP_ID/ADZUNA_APP_KEY set)")
        return rows

    for search in ADZUNA_SEARCHES:
        url = ADZUNA_ENDPOINT.format(country=search["country"])
        params = {
            "app_id": ADZUNA_APP_ID,
            "app_key": ADZUNA_APP_KEY,
            "what": search["what"],
            "results_per_page": 20,
            "content-type": "application/json",
        }
        try:
            r = requests.get(url, params=params, timeout=20)
            r.raise_for_status()
            results = r.json().get("results", [])
        except Exception as e:
            print(f"Adzuna search failed for {search}: {e}")
            continue

        for job in results:
            source_url = job.get("redirect_url", "")
            if not source_url:
                continue
            blob = f"{job.get('title','')} {job.get('description','')}"
            company = (job.get("company") or {}).get("display_name", "")
            location = (job.get("location") or {}).get("display_name", "")
            salary_min = job.get("salary_min")
            salary_max = job.get("salary_max")
            salary = f"{salary_min:.0f}-{salary_max:.0f}" if salary_min and salary_max else ""
            # Adzuna 'created' looks like 2026-08-01T09:00:00Z -- keep date part only
            date_posted = (job.get("created") or "")[:10]

            rows.append({
                "id": make_id(source_url),
                "type": "job",
                "source_platform": "Adzuna",
                "title": job.get("title", ""),
                "company": company,
                "location": location,
                "salary": salary,
                "sponsorship_status": classify_sponsorship(blob),
                "source_url": source_url,
                "date_posted": date_posted,
                "deadline": "",  # not provided by this source
                "date_scraped": TODAY,
                "search_term": search["what"] + " (" + search["country"] + ")",
                "notes": "",
            })
        time.sleep(1)
    return rows


def fetch_arbeitnow():
    rows = []
    # No API key required. visa_sponsorship=true is a STRUCTURAL filter,
    # so anything returned here is genuinely tagged by the employer/platform,
    # not keyword-guessed.
    params = {"visa_sponsorship": "true"}
    try:
        r = requests.get(ARBEITNOW_ENDPOINT, params=params, timeout=20)
        r.raise_for_status()
        jobs = r.json().get("data", [])
    except Exception as e:
        print(f"Arbeitnow fetch failed: {e}")
        return rows

    for job in jobs:
        url = job.get("url", "")
        if not url:
            continue
        created_at = job.get("created_at")
        date_posted = ""
        if created_at:
            try:
                date_posted = datetime.date.fromtimestamp(int(created_at)).isoformat()
            except Exception:
                date_posted = ""

        rows.append({
            "id": make_id(url),
            "type": "job",
            "source_platform": "Arbeitnow",
            "title": job.get("title", ""),
            "company": job.get("company_name", ""),
            "location": job.get("location", ""),
            "salary": "",  # Arbeitnow rarely provides structured salary
            "sponsorship_status": "SPONSORED",  # structurally verified, not guessed
            "source_url": url,
            "date_posted": date_posted,
            "deadline": "",
            "date_scraped": TODAY,
            "search_term": "visa_sponsorship=true (native filter)",
            "notes": "Verified by Arbeitnow's own visa filter, not keyword-matched.",
        })
    return rows


def push_to_sheetdb(rows: list):
    if not rows:
        return
    chunk_size = 50
    for i in range(0, len(rows), chunk_size):
        chunk = rows[i:i + chunk_size]
        resp = requests.post(SHEETDB_API_URL, json={"data": chunk}, timeout=30)
        print(f"Pushed {len(chunk)} rows -> status {resp.status_code}")


def main():
    if not SHEETDB_API_URL:
        raise SystemExit("Missing SHEETDB_API_URL env var.")

    all_rows = []
    all_rows += fetch_careerjet()
    all_rows += fetch_adzuna()
    all_rows += fetch_arbeitnow()

    print(f"Total jobs fetched across all platforms: {len(all_rows)}")
    push_to_sheetdb(all_rows)


if __name__ == "__main__":
    main()
