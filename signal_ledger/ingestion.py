"""Modular async multi-source ingestion for RSS feeds and HTML pages."""

from __future__ import annotations

import hashlib
import logging
import re
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Optional

import feedparser
import httpx
from bs4 import BeautifulSoup

from signal_ledger.dedup import canonicalize_url
from signal_ledger.models import RawArticle

logger = logging.getLogger(__name__)

TECHCRUNCH_FEED_URL = "https://techcrunch.com/category/startups/feed/"
HN_FEED_URL = "https://hnrss.org/newest?q=Series+A+OR+seed+round+OR+startup+hiring"
YC_BLOG_URL = "https://www.ycombinator.com/blog"

FIXTURES_DIR = Path(__file__).resolve().parent.parent / "tests" / "fixtures"

NOISE_TAGS = ("script", "style", "nav", "header", "footer", "aside", "noscript", "iframe")
AD_CLASS_PATTERNS = re.compile(
    r"(?:ad[-_]?banner|ad[-_]?container|advertisement|sponsored|promo[-_]?sidebar|cookie[-_]?banner)",
    re.IGNORECASE,
)


def clean_html_to_text(html: str) -> str:
    """Strip scripts, styles, navigation, sidebars, footers, and ad containers into clean text."""
    if not html:
        return ""
    soup = BeautifulSoup(html, "html.parser")

    for tag_name in NOISE_TAGS:
        for el in soup.find_all(tag_name):
            el.decompose()

    for el in list(soup.find_all(True)):
        classes = " ".join(el.get("class", []) if isinstance(el.get("class"), list) else [])
        el_id = str(el.get("id", "") or "")
        if AD_CLASS_PATTERNS.search(classes) or AD_CLASS_PATTERNS.search(el_id):
            el.decompose()

    text = soup.get_text(separator=" ", strip=True)
    return re.sub(r"\s+", " ", text).strip()


def _parse_datetime(raw_value: Optional[str]) -> datetime:
    if not raw_value:
        return datetime.now(timezone.utc)
    try:
        dt = datetime.fromisoformat(raw_value.replace("Z", "+00:00"))
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except ValueError:
        pass
    try:
        dt = parsedate_to_datetime(raw_value)
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return datetime.now(timezone.utc)


def _article_id(canonical_url: str, title: str) -> str:
    seed = canonical_url or title
    return f"art_{hashlib.sha256(seed.encode('utf-8')).hexdigest()[:12]}"


def parse_rss_feed(xml_text: str, outlet: str) -> list[RawArticle]:
    """Parse an RSS/Atom XML payload into normalized RawArticle objects."""
    parsed = feedparser.parse(xml_text)
    articles: list[RawArticle] = []
    for entry in parsed.entries:
        title = clean_html_to_text(entry.get("title", ""))
        url = (entry.get("link") or "").strip()
        if not title or not url:
            continue
        canonical = canonicalize_url(url)

        content_blocks: list[str] = []
        if entry.get("summary"):
            content_blocks.append(str(entry["summary"]))
        if entry.get("content"):
            for c in entry["content"]:
                if isinstance(c, dict) and c.get("value"):
                    content_blocks.append(str(c["value"]))
        raw_html = "\n".join(content_blocks)
        clean_text = clean_html_to_text(raw_html) or title

        published_raw = entry.get("published") or entry.get("updated")
        published_at = _parse_datetime(published_raw)

        articles.append(
            RawArticle(
                id=_article_id(canonical, title),
                title=title,
                url=url,
                canonical_url=canonical,
                outlet=outlet,
                published_at=published_at,
                raw_html=raw_html,
                clean_text=clean_text,
                source_type="rss",
            )
        )
    return articles


def parse_yc_blog_html(html: str, base_url: str = YC_BLOG_URL) -> list[RawArticle]:
    """Parse Y Combinator blog HTML into normalized RawArticle objects."""
    soup = BeautifulSoup(html, "html.parser")
    articles: list[RawArticle] = []

    post_nodes = soup.select("article.post-card, article")
    if post_nodes:
        for node in post_nodes:
            heading = node.find(["h1", "h2", "h3"])
            link_tag = heading.find("a") if heading else node.find("a", href=True)
            title = clean_html_to_text(heading.get_text(" ", strip=True)) if heading else ""
            href = (link_tag.get("href") if link_tag else "") or base_url
            if href.startswith("/"):
                href = f"https://www.ycombinator.com{href}"
            canonical = canonicalize_url(href)
            raw_html = str(node)
            clean_text = clean_html_to_text(raw_html)
            # Remove duplicate title prefix if present
            if title and clean_text.startswith(title):
                clean_text = clean_text[len(title) :].strip(" :-")
            published_at = _parse_datetime(node.get("data-published"))
            if title:
                articles.append(
                    RawArticle(
                        id=_article_id(canonical, title),
                        title=title,
                        url=href,
                        canonical_url=canonical,
                        outlet="Y Combinator Blog",
                        published_at=published_at,
                        raw_html=raw_html,
                        clean_text=clean_text or title,
                        source_type="html",
                    )
                )
        if articles:
            return articles

    # Fallback for generic YC blog markup
    for link in soup.select("main a[href*='/blog/'], a[href*='/blog/']"):
        title = clean_html_to_text(link.get_text(" ", strip=True))
        href = str(link.get("href", ""))
        if not title or len(title) < 12:
            continue
        if href.startswith("/"):
            href = f"https://www.ycombinator.com{href}"
        canonical = canonicalize_url(href)
        parent_text = clean_html_to_text(str(link.parent)) if link.parent else title
        articles.append(
            RawArticle(
                id=_article_id(canonical, title),
                title=title,
                url=href,
                canonical_url=canonical,
                outlet="Y Combinator Blog",
                published_at=datetime.now(timezone.utc),
                raw_html=str(link.parent or link),
                clean_text=parent_text or title,
                source_type="html",
            )
        )
    return articles


def load_offline_fixtures(fixtures_dir: Path = FIXTURES_DIR) -> list[RawArticle]:
    """Load deterministic offline RSS and HTML fixtures."""
    tc_xml = (fixtures_dir / "techcrunch_startups.xml").read_text(encoding="utf-8")
    hn_xml = (fixtures_dir / "hn_startups.xml").read_text(encoding="utf-8")
    yc_html = (fixtures_dir / "yc_blog.html").read_text(encoding="utf-8")

    articles: list[RawArticle] = []
    articles.extend(parse_rss_feed(tc_xml, outlet="TechCrunch Startups"))
    articles.extend(parse_rss_feed(hn_xml, outlet="Hacker News"))
    articles.extend(parse_yc_blog_html(yc_html))
    return articles


async def fetch_live_sources(timeout_seconds: float = 12.0) -> list[RawArticle]:
    """Fetch articles concurrently from TechCrunch RSS, HN RSS, and YC Blog HTML."""
    headers = {"User-Agent": "SignalLedger/1.0 (+https://github.com/signalledger)"}
    articles: list[RawArticle] = []

    async with httpx.AsyncClient(timeout=timeout_seconds, headers=headers, follow_redirects=True) as client:
        sources = [
            ("rss", "TechCrunch Startups", TECHCRUNCH_FEED_URL),
            ("rss", "Hacker News", HN_FEED_URL),
            ("html", "Y Combinator Blog", YC_BLOG_URL),
        ]
        for kind, outlet, url in sources:
            try:
                resp = await client.get(url)
                resp.raise_for_status()
                if kind == "rss":
                    articles.extend(parse_rss_feed(resp.text, outlet=outlet))
                else:
                    articles.extend(parse_yc_blog_html(resp.text, base_url=url))
            except Exception as exc:  # pragma: no cover - network resilience
                logger.warning("Failed fetching %s (%s): %s", outlet, url, exc)

    return articles


async def ingest_articles(*, offline: bool = False, fixtures_dir: Path = FIXTURES_DIR) -> list[RawArticle]:
    """Ingest articles from offline fixtures or live sources with clean fallback."""
    if offline:
        return load_offline_fixtures(fixtures_dir)
    live = await fetch_live_sources()
    if not live:
        logger.warning("Live ingestion returned 0 articles; falling back to offline fixtures.")
        return load_offline_fixtures(fixtures_dir)
    return live
