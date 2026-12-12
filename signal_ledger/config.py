"""Centralized configuration and December 2026 defaults for SignalLedger."""

from __future__ import annotations

# Verified active December 2026 LLM model defaults
GEMINI_PRIMARY_MODEL = "gemini-4-hydrogen"
GEMINI_FALLBACK_MODEL = "gemini-3.5-flash-lite"

GROQ_PRIMARY_MODEL = "openai/gpt-oss-120b"
GROQ_FALLBACK_MODEL = "openai/gpt-oss-20b"

# Live public ingestion sources (3 RSS + 1 HTML)
TECHCRUNCH_STARTUPS_FEED_URL = "https://techcrunch.com/category/startups/feed/"
TECHCRUNCH_VENTURE_FEED_URL = "https://techcrunch.com/category/venture/feed/"
HN_STARTUP_FEED_URL = (
    "https://hnrss.org/newest?q=Series+A+OR+seed+round+OR+raises+OR+hiring&points=10"
)
YC_BLOG_URL = "https://www.ycombinator.com/blog"
YC_BASE_URL = "https://www.ycombinator.com"

LIVE_SOURCES: tuple[tuple[str, str, str], ...] = (
    ("rss", "TechCrunch Startups", TECHCRUNCH_STARTUPS_FEED_URL),
    ("rss", "TechCrunch Venture", TECHCRUNCH_VENTURE_FEED_URL),
    ("rss", "Hacker News", HN_STARTUP_FEED_URL),
    ("html", "Y Combinator Blog", YC_BLOG_URL),
)

LIVE_REQUEST_TIMEOUT_SECONDS = 12.0
BROWSER_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/131.0.0.0 Safari/537.36"
)
