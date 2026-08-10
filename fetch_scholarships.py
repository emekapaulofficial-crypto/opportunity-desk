"""
Scrapes scholarship listing pages and pushes classified rows to the same
SheetDB sheet used for jobs, including a best-effort deadline extraction.

Currently covers ScholarshipTab. Add more listing URLs to LISTING_PAGES as
you find other free-to-scrape sources -- the scraping logic is generic
enough to reuse for similarly structured sites.

NOTE: no scholarship site publishes a public API, so this is HTML scraping.
Page markup changes over time -- if this starts returning 0 results, open
the listing URL in a browser, inspect the HTML, and update the CSS
selectors below (marked with # SELECTOR).

Env vars required:
  SHEETDB_API_URL - same sheet as fetch_jobs.py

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
TODAY = datetime.date.today().isoformat()

LISTING_PAGES = [
    "https://scholarshiptab.com/scholarships/fully-funded",
    "https://scholarshiptab.com/scholarships/undergraduate",
    "https://scholarshiptab.com/scholarships/masters",
    "https://scholarshiptab.com/scholarships/phd",
]

HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; OpportunityDeskBot/1.0)"}

FULLY_FUNDED_PHRASES = [
    "fully funded", "full scholarship", "covers tuition", "tuition, accommodation",
    "stipend", "all expenses covered", "100% scholarship",
]
PARTIAL_PHRASES = [
    "partial scholarship", "tuition waiver only", "partial funding",
]

# Matches things like "Deadline: 15 October 2026", "Application Deadline: October 2026",
# "Deadline: 2026-10-15", "Closes 15 Oct 2026"
DEADLINE_PATTERN = re.compile(
    r"(?:deadline|closes|closing date)[:\s]*"
    r"((?:\d{1,2}\s+)?(?:January|February|March|April|May|June|July|August|"
    r"September|October|November|December)\s+\d{4}|\d{4}-\d{2}-\d{2})",
    re.IGNORECASE,
)


def extract_deadline(text: str) -> str:
    match = DEADLINE_PATTERN.search(text or "")
    return match.group(1) if match else ""


def classify_funding(text: str) -> str:
    t = (text or "").lower()
    for phrase in FULLY_FUNDED_PHRASES:
        if phrase in t:
            return "FULLY FUNDED"
    for phrase in PARTIAL_PHRASES:
        if phrase in t:
            return "PARTIAL FUNDING"
    return "UNCLEAR"


def make_id(url: str) -> str:
    return hashlib.sha1(url.encode("utf-8")).hexdigest()[:12]


def scrape_listing_page(url: str):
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

        rows.append({
            "id": make_id(link),
            "type": "scholarship",
            "source_platform": "ScholarshipTab",
            "title": title,
            "company": "",  # not applicable
            "location": "",
            "salary": "",
            "sponsorship_status": classify_funding(summary),
            "source_url": link,
            "date_posted": "",  # ScholarshipTab listing pages don't expose this
            "deadline": extract_deadline(summary),
            "date_scraped": TODAY,
            "search_term": url,
            "notes": "",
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
    for page in LISTING_PAGES:
        rows = scrape_listing_page(page)
        print(f"{page}: {len(rows)} scholarships found")
        all_rows.extend(rows)
        time.sleep(2)  # be polite

    print(f"Total scholarships fetched: {len(all_rows)}")
    push_to_sheetdb(all_rows)


if __name__ == "__main__":
    main()
