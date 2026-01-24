import hashlib
import sqlite3
import time
from collections import deque
from datetime import datetime, timezone
from urllib.parse import urljoin, urlparse

from bs4 import BeautifulSoup
from playwright.sync_api import sync_playwright

try:
    import trafilatura
    HAS_TRAFILATURA = True
except ImportError:
    HAS_TRAFILATURA = False


START_URL = "https://pebblewatch.com/"
MAX_PAGES = 30
DELAY = 2.0


def stable_id(url: str) -> str:
    return hashlib.sha256(url.encode()).hexdigest()[:24]


def extract_text(html: str, url: str) -> tuple[str | None, str]:
    if HAS_TRAFILATURA:
        text = trafilatura.extract(html, url=url) or ""
    else:
        soup = BeautifulSoup(html, "html.parser")
        for bad in soup(["script", "style", "noscript", "header", "footer", "nav", "aside"]):
            bad.decompose()
        text = soup.get_text("\n", strip=True)

    soup = BeautifulSoup(html, "html.parser")
    title = soup.title.string.strip() if soup.title and soup.title.string else None
    return title, text


def init_db(db_path: str):
    con = sqlite3.connect(db_path)
    cur = con.cursor()
    cur.execute("""
        CREATE TABLE IF NOT EXISTS documents (
            doc_id TEXT PRIMARY KEY,
            url TEXT,
            domain TEXT,
            title TEXT,
            retrieved_utc TEXT,
            clean_text TEXT
        )
    """)
    con.commit()
    con.close()


def save_row(db_path: str, row: dict):
    con = sqlite3.connect(db_path)
    cur = con.cursor()
    cur.execute("""
        INSERT OR REPLACE INTO documents
        (doc_id, url, domain, title, retrieved_utc, clean_text)
        VALUES (?, ?, ?, ?, ?, ?)
    """, (
        row["doc_id"], row["url"], row["domain"],
        row["title"], row["retrieved_utc"], row["clean_text"]
    ))
    con.commit()
    con.close()


def crawl_domain(start_url: str, db_path: str, max_pages: int = 30):
    init_db(db_path)

    start_domain = urlparse(start_url).netloc

    seen = set()
    queue = deque([(start_url, 0)])

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context = browser.new_context()
        page = context.new_page()

        while queue and len(seen) < max_pages:
            url, depth = queue.popleft()
            if url in seen:
                continue
            seen.add(url)

            try:
                print("Fetching:", url)
                page.goto(url, wait_until="domcontentloaded", timeout=60000)
                page.wait_for_timeout(1500)
                html = page.content()

                title, text = extract_text(html, url)

                save_row(db_path, {
                    "doc_id": stable_id(url),
                    "url": url,
                    "domain": start_domain,
                    "title": title,
                    "retrieved_utc": datetime.now(timezone.utc).isoformat(),
                    "clean_text": text,
                })

                soup = BeautifulSoup(html, "html.parser")
                for a in soup.select("a[href]"):
                    href = a.get("href")
                    if not href:
                        continue
                    full = urljoin(url, href)
                    purl = urlparse(full)
                    if purl.netloc == start_domain:
                        if full not in seen:
                            queue.append((full, depth + 1))

            except Exception as e:
                print("  error:", e)

            time.sleep(DELAY)

        browser.close()


if __name__ == "__main__":
    crawl_domain(
        start_url=START_URL,
        db_path="epa_pebble_crawl.sqlite",
        max_pages=40,
    )

    print("\nLoad with pandas:")
    print("import pandas as pd, sqlite3")
    print("con = sqlite3.connect('epa_pebble_crawl.sqlite')")
    print("df = pd.read_sql('SELECT * FROM documents', con)")
