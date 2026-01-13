#!/usr/bin/env python3
from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Optional, List
from urllib.parse import urlparse

from bs4 import BeautifulSoup
from playwright.sync_api import sync_playwright

# Optional: best-in-class main-text extraction
try:
    import trafilatura
    HAS_TRAFILATURA = True
except ImportError:
    HAS_TRAFILATURA = False


@dataclass
class Document:
    doc_id: str
    url: str
    domain: str
    retrieved_utc: str
    title: Optional[str]
    published_date: Optional[str]
    source_type: str
    project: str
    location_tags: str  # JSON array string
    agency_tags: str    # JSON array string
    clean_text: Optional[str]
    content_hash: str


def stable_doc_id(url: str) -> str:
    return hashlib.sha256(url.strip().encode("utf-8")).hexdigest()[:24]


def hash_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def normalize_whitespace(text: str) -> str:
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def guess_published_date_from_meta(soup: BeautifulSoup) -> Optional[str]:
    # Best-effort: common meta/time patterns
    meta_keys = [
        ("meta", {"property": "article:published_time"}, "content"),
        ("meta", {"name": "pubdate"}, "content"),
        ("meta", {"name": "publish_date"}, "content"),
        ("meta", {"name": "date"}, "content"),
        ("meta", {"name": "DC.date.issued"}, "content"),
        ("meta", {"name": "DC.Date"}, "content"),
    ]
    for tag, attrs, attr_name in meta_keys:
        el = soup.find(tag, attrs=attrs)
        if el and el.get(attr_name):
            return el.get(attr_name)[:60]

    time_el = soup.find("time")
    if time_el:
        return (time_el.get("datetime") or time_el.get_text(strip=True) or "")[:60] or None

    return None


def extract_text_from_html(html: str, url: str) -> dict:
    soup = BeautifulSoup(html, "html.parser")

    title = None
    if soup.title and soup.title.string:
        title = soup.title.string.strip()
    else:
        h1 = soup.find("h1")
        if h1:
            title = h1.get_text(strip=True)

    published = guess_published_date_from_meta(soup)

    clean_text = None

    # Prefer trafilatura (better “main content” extraction)
    if HAS_TRAFILATURA:
        extracted = trafilatura.extract(
            html,
            url=url,
            include_tables=False,
            include_comments=False,
            no_fallback=False,
        )
        if extracted:
            clean_text = normalize_whitespace(extracted)

    # Fallback: rough visible-text extraction
    if not clean_text:
        for bad in soup(["script", "style", "noscript", "header", "footer", "nav", "aside"]):
            bad.decompose()
        clean_text = normalize_whitespace(soup.get_text("\n", strip=True))

    return {"title": title, "published_date": published, "clean_text": clean_text}


def init_sqlite(db_path: str) -> None:
    con = sqlite3.connect(db_path)
    cur = con.cursor()
    cur.execute("""
        CREATE TABLE IF NOT EXISTS documents (
            doc_id TEXT PRIMARY KEY,
            url TEXT NOT NULL,
            domain TEXT NOT NULL,
            retrieved_utc TEXT NOT NULL,
            title TEXT,
            published_date TEXT,
            source_type TEXT NOT NULL,
            project TEXT NOT NULL,
            location_tags TEXT NOT NULL,
            agency_tags TEXT NOT NULL,
            clean_text TEXT,
            content_hash TEXT NOT NULL
        )
    """)
    cur.execute("CREATE INDEX IF NOT EXISTS idx_documents_project ON documents(project)")
    cur.execute("CREATE INDEX IF NOT EXISTS idx_documents_domain ON documents(domain)")
    con.commit()
    con.close()


def upsert_document(db_path: str, doc: Document) -> None:
    con = sqlite3.connect(db_path)
    cur = con.cursor()
    cur.execute("""
        INSERT INTO documents (
            doc_id, url, domain, retrieved_utc, title, published_date,
            source_type, project, location_tags, agency_tags, clean_text, content_hash
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(doc_id) DO UPDATE SET
            retrieved_utc=excluded.retrieved_utc,
            title=excluded.title,
            published_date=excluded.published_date,
            source_type=excluded.source_type,
            project=excluded.project,
            location_tags=excluded.location_tags,
            agency_tags=excluded.agency_tags,
            clean_text=excluded.clean_text,
            content_hash=excluded.content_hash
    """, (
        doc.doc_id, doc.url, doc.domain, doc.retrieved_utc, doc.title, doc.published_date,
        doc.source_type, doc.project, doc.location_tags, doc.agency_tags, doc.clean_text, doc.content_hash
    ))
    con.commit()
    con.close()


def fetch_html_playwright(url: str, timeout_ms: int = 60000) -> str:
    """
    Fetch HTML using a real headless Chromium browser.
    This is the most reliable way to avoid 403s for many sites.
    """
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)

        context = browser.new_context(
            user_agent=(
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/120.0.0.0 Safari/537.36"
            ),
            locale="en-US",
            viewport={"width": 1280, "height": 800},
        )

        page = context.new_page()

        # A: navigate
        page.goto(url, wait_until="domcontentloaded", timeout=timeout_ms)

        # B: give dynamic pages a moment
        page.wait_for_timeout(1500)

        # Optional: some pages need network to go idle; safe to try
        try:
            page.wait_for_load_state("networkidle", timeout=10000)
        except Exception:
            pass

        html = page.content()
        browser.close()
        return html


def scrape_urls(
    urls: List[str],
    db_path: str,
    project: str = "Pebble",
    source_type: str = "regulatory",
    location_tags: Optional[List[str]] = None,
    agency_tags: Optional[List[str]] = None,
    sleep_seconds: float = 2.0
) -> None:
    init_sqlite(db_path)

    location_tags = location_tags or ["Bristol Bay", "Southwest Alaska"]
    agency_tags = agency_tags or ["EPA", "USACE"]

    for url in urls:
        print(f"\nFetching (Playwright): {url}")
        try:
            html = fetch_html_playwright(url)
            parsed = extract_text_from_html(html, url)

            retrieved = datetime.now(timezone.utc).isoformat()
            clean = parsed.get("clean_text") or ""
            content_hash = hash_text(clean)

            doc = Document(
                doc_id=stable_doc_id(url),
                url=url,
                domain=urlparse(url).netloc,
                retrieved_utc=retrieved,
                title=parsed.get("title"),
                published_date=parsed.get("published_date"),
                source_type=source_type,
                project=project,
                location_tags=json.dumps(location_tags),
                agency_tags=json.dumps(agency_tags),
                clean_text=clean,
                content_hash=content_hash
            )

            upsert_document(db_path, doc)
            print(f"Saved doc_id={doc.doc_id} | title={doc.title!r} | chars={len(clean)}")

        except Exception as e:
            print(f"[Error] {url} -> {e}")

        time.sleep(sleep_seconds)


if __name__ == "__main__":
    # Put your target URLs here
    URLS = [
        # Example placeholders:
        "https://alaskabeacon.com/briefs/pebble-mine-halted-by-epa-order-gets-support-from-national-development-groups/"
        # "https://www.federalregister.gov/....",
        # "https://www.usace.army.mil/....",
    ]

    scrape_urls(
        urls=URLS,
        db_path="view_data/pebble_documents.sqlite",
        project="Pebble",
        source_type="mixed",
        location_tags=["Bristol Bay", "Kvichak/Nushagak watershed"],
        agency_tags=["EPA", "USACE"],
        sleep_seconds=2.0
    )

    print("\nDone.")
