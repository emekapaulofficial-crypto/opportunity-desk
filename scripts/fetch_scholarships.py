"""
Scrapes scholarship listing pages across degree levels, and for each one:
  - classifies funding level (fully funded / partial / unclear)
  - classifies whether IELTS is required, not required, or not stated
  - flags any explicit mention of Nigeria/Africa/developing-country eligibility
  - extracts a deadline and works out if it's still OPEN or already CLOSED
  - pushes ONLY genuinely new rows (never re-adds something already in the sheet)

Env vars required:
  SHEETDB_API_URL - same sheet used by fetch_jobs.py

Run: python scripts/fetch_scholarships.py
"""
import os
import re
import time
import hashlib
import datetime
import requests
from bs4 import BeautifulSoup

SHEETDB_API_URL = os.environ.get("SHEETDB_API_URL", "")
TODAY = datetime.date.today()

# Each listing page tagged with the degree level it covers.
LISTING_PAGES = [
    {"url": "https://scholarshiptab.com/scholarships/undergraduate", "level": "Undergraduate"},
    {"url": "https://scholarshiptab.com/scholarships/masters", "level": "Masters"},
    {"url": "https://scholarshiptab.com/scholarships/phd", "level": "PhD / Postgraduate"},
    {"url": "https://scholarshiptab.com/scholarships/fully-funded", "level": "Mixed / Fully Funded"},
]

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/webp,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
    "Referer": "https://www.google.com/",
}

# --- Funding classifier ------------------------------------------------
FULLY_FUNDED_PHRASES = [
    "fully funded", "full scholarship", "covers tuition", "tuition, accommodation",
    "stipend", "all expenses covered", "100% scholarship",
]
PARTIAL_PHRASES = ["partial scholarship", "tuition waiver only", "partial funding"]

# --- IELTS classifier ----------------------------------------------------
IELTS_NOT_REQUIRED_PHRASES = [
    "ielts not required", "no ielts", "without ielts", "ielts waived",
    "ielts is not required", "english proficiency not required",
]
IELTS_MENTION_PHRASES = ["ielts"]

# --- Nigeria / Africa eligibility hints -----------------------------------
NIGERIA_PHRASES = ["nigeria", "nigerian"]
AFRICA_PHRASES = ["africa", "sub-saharan", "developing countries", "developing country"]

# Matches deadlines like "Deadline: 15 October 2026", "Deadline: October 2026",
# "Deadline: 2026-10-15", "Closes 15 Oct 2026"
DEADLINE_PATTERN = re.compile(
    r"(?:deadline|closes|closing date)[:\s]*"
    r"((?:\d{1,2}\s+)?(?:January|February|March|April|May|June|July|August|"
    r"September|October|November|December)\s+\d{4}|\d{4}-\d{2}-\d{2})",
    re.IGNORECASE,
)

MONTHS = {
    "january": 1, "february": 2, "march": 3, "april": 4, "may": 5, "june": 6,
    "july": 7, "august": 8, "september": 9, "october": 10, "november": 11, "december": 12,
}


def extract_deadline(text: str) -> str:
    match = DEADLINE_PATTERN.search(text or "")
    return match.group(1) if match else ""


def parse_deadline(deadline_str: str):
    """Best-effort parse of the extracted deadline text into a date.
    If only a month+year is given (no day), assumes the LAST day of that
    month so we don't prematurely mark something closed."""
    if not deadline_str:
        return None
    deadline_str = deadline_str.strip()

    # Format: 2026-10-15
    iso_match = re.match(r"(\d{4})-(\d{2})-(\d{2})", deadline_str)
    if iso_match:
        try:
            return datetime.date(int(iso_match[1]), int(iso_match[2]), int(iso_match[3]))
        except ValueError:
            return None

    # Format: "15 October 2026" or "October 2026"
    parts = deadline_str.lower().split()
    year = None
    month = None
    day = None
    for p in parts:
        if p.isdigit() and len(p) == 4:
            year = int(p)
        elif p.isdigit():
            day = int(p)
        elif p in MONTHS:
            month = MONTHS[p]

    if year and month:
        if day:
            try:
                return datetime.date(year, month, day)
            except ValueError:
                return None
        else:
            # No day given -- assume last day of that month
            if month == 12:
                return datetime.date(year, 12, 31)
            return datetime.date(year, month + 1, 1) - datetime.timedelta(days=1)

    return None


def classify_application_status(deadline_str: str) -> str:
    parsed = parse_deadline(deadline_str)
    if parsed is None:
        return "UNKNOWN"
    return "OPEN" if parsed >= TODAY else "CLOSED"


def classify_funding(text: str) -> str:
    t = (text or "").lower()
    for phrase in FULLY_FUNDED_PHRASES:
        if phrase in t:
            return "FULLY FUNDED"
    for phrase in PARTIAL_PHRASES:
        if phrase in t:
            return "PARTIAL FUNDING"
    return "UNCLEAR"


def classify_ielts(text: str) -> str:
    t = (text or "").lower()
    for phrase in IELTS_NOT_REQUIRED_PHRASES:
        if phrase in t:
            return "NOT REQUIRED"
    for phrase in IELTS_MENTION_PHRASES:
        if phrase in t:
            return "REQUIRED"
    return "NOT STATED"


def classify_nigeria_note(text: str) -> str:
    t = (text or "").lower()
    for phrase in NIGERIA_PHRASES:
        if phrase in t:
            return "Nigeria mentioned directly -- good sign"
    for phrase in AFRICA_PHRASES:
        if phrase in t:
            return "Africa/developing countries mentioned -- worth checking"
    return "Not stated -- verify eligibility on listing page"


def make_id(url: str) -> str:
    return hashlib.sha1(url.encode("utf-8")).hexdigest()[:12]


def scrape_listing_page(url: str, level: str):
    rows = []
    try:
        r = requests.get(url, headers=HEADERS, timeout=20)
        r.raise_for_status()
    except Exception as e:
        print(f"Failed to fetch {url}: {e}")
        return rows

    soup = BeautifulSoup(r.text, "html.parser")

    # SELECTOR: each scholarship listing card -- adjust if site markup changes
    cards = soup.select("article, .scholarship-item, .post-item")

    for card in cards:
        link_tag = card.find("a", href=True)
        if not link_tag:
            continue
        title = link_tag.get_text(strip=True)
        link = link_tag["href"]
        if link.startswith("/"):
            link = "https://scholarshiptab.com" + link
        summary = card.get_text(" ", strip=True)

        if not title or len(title) < 5:
            continue

        deadline = extract_deadline(summary)

        rows.append({
            "id": make_id(link),
            "type": "scholarship",
            "source_platform": "ScholarshipTab",
            "title": title,
            "company": "",
            "location": "",
            "salary": "",
            "level": level,
            "sponsorship_status": classify_funding(summary),
            "ielts_status": classify_ielts(summary),
            "nigeria_note": classify_nigeria_note(summary),
            "application_status": classify_application_status(deadline),
            "source_url": link,
            "date_posted": "",
            "deadline": deadline,
            "date_scraped": TODAY.isoformat(),
            "search_term": url,
            "notes": "",
        })

    return rows


def get_existing_ids() -> set:
    if not SHEETDB_API_URL:
        return set()
    try:
        r = requests.get(f"{SHEETDB_API_URL}?ignore_cache=1", timeout=30)
        r.raise_for_status()
        rows = r.json()
        return {row.get("id", "") for row in rows if row.get("id")}
    except Exception as e:
        print(f"Could not fetch existing IDs (continuing without dedup check): {e}")
        return set()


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
    for page in LISTING_PAGES:
        rows = scrape_listing_page(page["url"], page["level"])
        print(f"{page['url']}: {len(rows)} scholarships found")
        all_rows.extend(rows)
        time.sleep(2)

    print(f"Total scholarships fetched: {len(all_rows)}")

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
