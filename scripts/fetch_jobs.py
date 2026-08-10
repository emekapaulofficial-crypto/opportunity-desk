"""
Fetches jobs from Adzuna + Arbeitnow, classifies visa-sponsorship status,
and pushes ONLY NEW listings (never seen before) to a Google Sheet via SheetDB.

Env vars required (set as GitHub Actions secrets):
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

ADZUNA_APP_ID = os.environ.get("ADZUNA_APP_ID", "")
ADZUNA_APP_KEY = os.environ.get("ADZUNA_APP_KEY", "")
SHEETDB_API_URL = os.environ.get("SHEETDB_API_URL", "")

ADZUNA_ENDPOINT = "https://api.adzuna.com/v1/api/jobs/{country}/search/1"
ARBEITNOW_ENDPOINT = "https://www.arbeitnow.com/api/job-board-api"

TODAY = datetime.date.today().isoformat()

# ---------------------------------------------------------------------------
# Search plan: countries x job categories that Nigerian skilled/manual
# workers commonly get sponsored for. Edit this list any time -- add a row,
# commit, done. Kept to ~8 combos to stay inside Adzuna's free monthly quota
# (roughly 1000 calls/month, script runs 4x/day).
# Adzuna country codes: gb, us, de, fr, nl, ca, au, in, br, pl, za, sg, mx, it, at
# ---------------------------------------------------------------------------
ADZUNA_SEARCHES = [
    {"country": "au", "what": "construction visa sponsorship"},
    {"country": "au", "what": "agriculture farm worker visa sponsorship"},
    {"country": "au", "what": "aged care worker visa sponsorship"},
    {"country": "au", "what": "skilled trade visa sponsorship"},
    {"country": "gb", "what": "care worker visa sponsorship"},
    {"country": "gb", "what": "construction visa sponsorship"},
    {"country": "ca", "what": "agriculture worker visa sponsorship"},
    {"country": "de", "what": "construction visa sponsorship"},
]

# ---------------------------------------------------------------------------
# Visa sponsorship keyword classifier (Adzuna results aren't structurally
# tagged, so we scan the text). Arbeitnow is tagged natively by the platform.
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
# Duplicate prevention -- ask the sheet what it already has BEFORE fetching,
# so we never re-add a listing that's already there.
# ---------------------------------------------------------------------------
def get_existing_ids() -> set:
    if not SHEETDB_API_URL:
        return set()
    try:
        # ?ignore_cache=1 forces SheetDB to read the LIVE sheet instead of
        # a cached snapshot -- critical after you've just cleared old rows.
        r = requests.get(f"{SHEETDB_API_URL}?ignore_cache=1", timeout=30)
        r.raise_for_status()
        rows = r.json()
        return {row.get("id", "") for row in rows if row.get("id")}
    except Exception as e:
        print(f"Could not fetch existing IDs (continuing without dedup check): {e}")
        return set()


# ---------------------------------------------------------------------------
# Platform fetchers -- each returns a list of normalized row dicts
# ---------------------------------------------------------------------------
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
            "sort_by": "date",  # newest first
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
            date_posted = (job.get("created") or "")[:10]

            rows.append({
                "id": make_id(source_url),
                "type": "job",
                "source_platform": "Adzuna",
                "title": job.get("title", ""),
                "company": company,
                "location": location,
                "salary": salary,
                "level": "",
                "sponsorship_status": classify_sponsorship(blob),
                "ielts_status": "",
                "nigeria_note": "",
                "application_status": "",
                "source_url": source_url,
                "date_posted": date_posted,
                "deadline": "",
                "date_scraped": TODAY,
                "search_term": search["what"] + " (" + search["country"] + ")",
                "notes": "",
            })
        time.sleep(1)
    return rows


def fetch_arbeitnow():
    rows = []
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
            "salary": "",
            "level": "",
            "sponsorship_status": "SPONSORED",  # structurally verified by platform
            "ielts_status": "",
            "nigeria_note": "",
            "application_status": "",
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
        print("No new rows to push -- everything found was already in the sheet.")
        return
    chunk_size = 50
    for i in range(0, len(rows), chunk_size):
        chunk = rows[i:i + chunk_size]
        resp = requests.post(SHEETDB_API_URL, json={"data": chunk}, timeout=30)
        print(f"Pushed {len(chunk)} NEW rows -> status {resp.status_code}")


def main():
    if not SHEETDB_API_URL:
        raise SystemExit("Missing SHEETDB_API_URL env var.")

    print("Checking what's already in the sheet...")
    existing_ids = get_existing_ids()
    print(f"Sheet already has {len(existing_ids)} listings.")

    all_rows = []
    all_rows += fetch_adzuna()
    all_rows += fetch_arbeitnow()
    print(f"Fetched {len(all_rows)} total listings from all platforms.")

    # Keep only rows we haven't seen before, and de-duplicate within this
    # batch too (in case the same job showed up in two searches).
    new_rows = []
    seen_this_run = set()
    for row in all_rows:
        if row["id"] in existing_ids or row["id"] in seen_this_run:
            continue
        seen_this_run.add(row["id"])
        new_rows.append(row)

    print(f"{len(new_rows)} of those are genuinely new -- pushing only these.")
    push_to_sheetdb(new_rows)


if __name__ == "__main__":
    main()
