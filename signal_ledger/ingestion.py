"""Modular async multi-source ingestion for RSS feeds and HTML pages."""

from __future__ import annotations

import asyncio
import hashlib
import logging
import re
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any, Optional
from urllib.parse import urljoin, urlparse

import feedparser
import httpx
from bs4 import BeautifulSoup

from signal_ledger.config import (
    BROWSER_USER_AGENT,
    HN_STARTUP_FEED_URL,
    LIVE_REQUEST_TIMEOUT_SECONDS,
    LIVE_SOURCES,
    TECHCRUNCH_STARTUPS_FEED_URL,
    TECHCRUNCH_VENTURE_FEED_URL,
    YC_BASE_URL,
    YC_BLOG_URL,
)
from signal_ledger.dedup import canonicalize_url
from signal_ledger.models import DigestEdition, RawArticle

logger = logging.getLogger(__name__)

# Backwards-compatible aliases
TECHCRUNCH_FEED_URL = TECHCRUNCH_STARTUPS_FEED_URL
HN_FEED_URL = HN_STARTUP_FEED_URL

FIXTURES_DIR = Path(__file__).resolve().parent.parent / "tests" / "fixtures"

NOISE_TAGS = ("script", "style", "nav", "header", "footer", "aside", "noscript", "iframe")
AD_CLASS_PATTERNS = re.compile(
    r"(?:ad[-_]?banner|ad[-_]?container|advertisement|sponsored|promo[-_]?sidebar|cookie[-_]?banner)",
    re.IGNORECASE,
)

YC_EXCLUDED_PATH_PREFIXES = (
    "/blog/category/",
    "/blog/tag/",
    "/blog/author/",
    "/blog/jobs",
    "/blog/startup-school",
    "/blog/page/",
    "/blog/content/",
)


class LiveIngestionError(RuntimeError):
    """Raised when live ingestion fails across all configured web sources."""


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
    cleaned = raw_value.strip()
    try:
        dt = datetime.fromisoformat(cleaned.replace("Z", "+00:00"))
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except ValueError:
        pass
    try:
        dt = parsedate_to_datetime(cleaned)
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        pass
    # Handle MM/DD/YYYY dates used on YC Blog cards
    m_us = re.search(r"\b(\d{1,2})/(\d{1,2})/(\d{4})\b", cleaned)
    if m_us:
        try:
            month, day, year = int(m_us.group(1)), int(m_us.group(2)), int(m_us.group(3))
            return datetime(year, month, day, tzinfo=timezone.utc)
        except ValueError:
            pass
    return datetime.now(timezone.utc)


def _article_id(canonical_url: str, title: str) -> str:
    seed = canonical_url or title
    return f"art_{hashlib.sha256(seed.encode('utf-8')).hexdigest()[:12]}"


def _is_valid_yc_blog_url(raw_href: str) -> tuple[bool, str]:
    """Resolve a YC blog href with urljoin and filter out nav/category/fragment links."""
    stripped = (raw_href or "").strip()
    if not stripped or stripped.startswith(("#", "mailto:", "javascript:")):
        return False, ""

    resolved = urljoin(YC_BASE_URL, stripped)
    parsed = urlparse(resolved)
    if parsed.scheme not in ("http", "https"):
        return False, ""
    if not parsed.netloc.lower().endswith("ycombinator.com"):
        return False, ""

    path = re.sub(r"/{2,}", "/", parsed.path or "/").rstrip("/")
    if not path.startswith("/blog/"):
        return False, ""

    for prefix in YC_EXCLUDED_PATH_PREFIXES:
        if path == prefix.rstrip("/") or path.startswith(prefix):
            return False, ""

    return True, resolved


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
    seen_canonical: set[str] = set()

    post_nodes = soup.select("article.post-card, article")
    if post_nodes:
        for node in post_nodes:
            heading = node.find(["h1", "h2", "h3"])
            link_tag = heading.find("a", href=True) if heading else node.find("a", href=True)
            title = clean_html_to_text(heading.get_text(" ", strip=True)) if heading else ""
            raw_href = str(link_tag.get("href", "")) if link_tag else ""
            valid, href = _is_valid_yc_blog_url(raw_href)
            if not valid:
                href = urljoin(YC_BASE_URL, raw_href) if raw_href else base_url
            canonical = canonicalize_url(href)
            if not title or canonical in seen_canonical:
                continue
            seen_canonical.add(canonical)
            raw_html = str(node)
            clean_text = clean_html_to_text(raw_html)
            if clean_text.startswith(title):
                clean_text = clean_text[len(title) :].strip(" :-")
            published_at = _parse_datetime(node.get("data-published"))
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

    # Modern YC Blog markup: anchor cards linking to /blog/<slug>
    for link in soup.select("main a[href*='/blog/'], a[href*='/blog/']"):
        raw_href = str(link.get("href", ""))
        valid, href = _is_valid_yc_blog_url(raw_href)
        if not valid:
            continue

        p_tags = link.find_all("p")
        if len(p_tags) >= 2:
            title = clean_html_to_text(p_tags[0].get_text(" ", strip=True))
            excerpt = " ".join(
                clean_html_to_text(p.get_text(" ", strip=True)) for p in p_tags[1:]
            ).strip()
        else:
            title = clean_html_to_text(link.get_text(" ", strip=True))
            excerpt = ""

        if not title or len(title) < 12 or title.lower() in {"read more", "all posts", "yc blog"}:
            continue

        canonical = canonicalize_url(href)
        if not canonical or canonical in seen_canonical:
            continue
        seen_canonical.add(canonical)

        # Look for date in nearby card container
        card_node = link.parent
        for _ in range(3):
            if card_node and card_node.parent and len(card_node.get_text(" ", strip=True)) < len(title) + 40:
                card_node = card_node.parent
            else:
                break

        card_text = clean_html_to_text(str(card_node)) if card_node else ""
        published_at = _parse_datetime(card_text)

        clean_text = excerpt
        if not clean_text:
            clean_text = card_text
            if clean_text.startswith(title):
                clean_text = clean_text[len(title) :].strip(" :-")
        clean_text = clean_text or title

        articles.append(
            RawArticle(
                id=_article_id(canonical, title),
                title=title,
                url=href,
                canonical_url=canonical,
                outlet="Y Combinator Blog",
                published_at=published_at,
                raw_html=str(card_node or link),
                clean_text=clean_text,
                source_type="html",
            )
        )
    return articles


def load_offline_fixtures(fixtures_dir: Path = FIXTURES_DIR) -> list[RawArticle]:
    """Load deterministic offline RSS and HTML fixtures (strictly for offline=True and tests)."""
    tc_xml = (fixtures_dir / "techcrunch_startups.xml").read_text(encoding="utf-8")
    hn_xml = (fixtures_dir / "hn_startups.xml").read_text(encoding="utf-8")
    yc_html = (fixtures_dir / "yc_blog.html").read_text(encoding="utf-8")

    articles: list[RawArticle] = []
    articles.extend(parse_rss_feed(tc_xml, outlet="TechCrunch Startups"))
    articles.extend(parse_rss_feed(hn_xml, outlet="Hacker News"))
    articles.extend(parse_yc_blog_html(yc_html))
    return articles


async def _fetch_single_source(
    client: httpx.AsyncClient,
    kind: str,
    outlet: str,
    url: str,
) -> tuple[bool, list[RawArticle], Optional[str]]:
    try:
        resp = await client.get(url)
        resp.raise_for_status()
        if kind == "rss":
            parsed = parse_rss_feed(resp.text, outlet=outlet)
        else:
            parsed = parse_yc_blog_html(resp.text, base_url=url)
        logger.info("Fetched %d articles from %s (%s)", len(parsed), outlet, url)
        return True, parsed, None
    except Exception as exc:  # pragma: no cover - network resilience
        msg = f"{outlet} ({url}): {exc}"
        logger.warning("Failed fetching %s", msg)
        return False, [], msg


async def fetch_live_sources(
    timeout_seconds: float = LIVE_REQUEST_TIMEOUT_SECONDS,
    http_client: Optional[httpx.AsyncClient] = None,
) -> list[RawArticle]:
    """Fetch articles concurrently from TechCrunch Startups, TechCrunch Venture, HN RSS, and YC Blog."""
    headers = {
        "User-Agent": BROWSER_USER_AGENT,
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "en-US,en;q=0.9",
    }

    async def _run(client: httpx.AsyncClient) -> list[RawArticle]:
        results = await asyncio.gather(
            *[
                _fetch_single_source(client, kind, outlet, url)
                for kind, outlet, url in LIVE_SOURCES
            ]
        )
        articles: list[RawArticle] = []
        errors: list[str] = []
        succeeded = 0
        for ok, parsed, err in results:
            if ok:
                succeeded += 1
                articles.extend(parsed)
            elif err:
                errors.append(err)

        if succeeded == 0 or not articles:
            detail = "; ".join(errors) if errors else "no articles parsed from live feeds"
            raise LiveIngestionError(f"Live ingestion failed across all sources: {detail}")

        return articles

    if http_client is not None:
        return await _run(http_client)

    async with httpx.AsyncClient(
        timeout=timeout_seconds,
        headers=headers,
        follow_redirects=True,
    ) as client:
        return await _run(client)


async def ingest_articles(
    *,
    offline: bool = False,
    fixtures_dir: Path = FIXTURES_DIR,
    http_client: Optional[httpx.AsyncClient] = None,
) -> list[RawArticle]:
    """Ingest articles strictly from offline fixtures when offline=True, or real live sources when offline=False."""
    if offline:
        return load_offline_fixtures(fixtures_dir)
    return await fetch_live_sources(http_client=http_client)


async def _probe_url(client: httpx.AsyncClient, url: str) -> dict[str, Any]:
    try:
        resp = await client.head(url)
        if resp.status_code in (403, 405, 501):
            resp = await client.get(url)
        ok = resp.status_code in (200, 301, 302, 303, 307, 308)
        return {"url": url, "status_code": resp.status_code, "ok": ok, "error": None}
    except Exception as exc:  # pragma: no cover - network resilience
        return {"url": url, "status_code": None, "ok": False, "error": str(exc)}


async def verify_edition_urls(
    edition: DigestEdition,
    *,
    timeout_seconds: float = 10.0,
    http_client: Optional[httpx.AsyncClient] = None,
) -> list[dict[str, Any]]:
    """Concurrently verify HTTP reachability (200/301/302) for all unique source_urls in an edition."""
    urls: list[str] = []
    seen: set[str] = set()
    for items in (edition.sections or {}).values():
        for item in items or []:
            for u in item.get("source_urls") or []:
                if u and u not in seen:
                    seen.add(u)
                    urls.append(u)

    if not urls:
        return []

    headers = {"User-Agent": BROWSER_USER_AGENT}
    if http_client is not None:
        return list(await asyncio.gather(*[_probe_url(http_client, u) for u in urls]))

    async with httpx.AsyncClient(
        timeout=timeout_seconds,
        headers=headers,
        follow_redirects=False,
    ) as client:
        return list(await asyncio.gather(*[_probe_url(client, u) for u in urls]))
