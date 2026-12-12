"""Entity-anchored story clustering and URL canonicalization."""

from __future__ import annotations

import hashlib
import re
from difflib import SequenceMatcher
from typing import Iterable
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

from signal_ledger.models import RawArticle, StoryCluster

TRACKING_PARAMS = {
    "ref",
    "fbclid",
    "gclid",
    "mc_cid",
    "mc_eid",
    "source",
}

STOPWORDS = {
    "a", "an", "and", "are", "as", "at", "be", "by", "for", "from", "has",
    "have", "he", "in", "is", "it", "its", "of", "on", "or", "that", "the",
    "their", "this", "to", "was", "were", "will", "with", "into", "over",
    "more", "than", "after", "before", "new", "how", "why", "what", "who",
}

ENTITY_STOPWORDS = {
    "The", "A", "An", "This", "That", "These", "Those", "In", "On", "At",
    "For", "From", "By", "With", "To", "Of", "As", "And", "Or", "But",
    "Series", "Seed", "Pre", "Round", "Million", "Billion", "Funding",
    "Startup", "Startups", "Company", "Companies", "Capital", "Ventures",
    "Venture", "Fund", "Funds", "Partners", "Partner", "Labs", "Lab",
    "Former", "New", "Chief", "Officer", "Technology", "Executive",
    "Engineer", "Engineering", "Head", "Product", "Lead", "Founding",
    "Staff", "Director", "President", "Vice", "Review", "Best", "How",
    "Ask", "Show", "Hiring", "Today", "Announced", "Raises", "Raised",
    "Closes", "Closed", "Lands", "Secures", "Joins", "Joined", "Named",
    "Appointed", "Unlike", "Meanwhile", "Heavy", "Commercial", "San",
    "Francisco", "New York", "York", "European", "Winter", "Batch",
    "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday",
    "Sunday", "January", "February", "March", "April", "May", "June",
    "July", "August", "September", "October", "November", "December",
    "Hacker", "News", "Discussion", "TechCrunch", "Combinator", "Candidates",
}

GENERIC_TITLE_TOKENS = {
    "raises", "raise", "raised", "closes", "close", "closed", "lands",
    "secures", "secured", "series", "seed", "round", "million", "billion",
    "funding", "startup", "startups", "new", "announces", "announced",
}

WINDOW_SECONDS = 72 * 3600


def canonicalize_url(url: str) -> str:
    """Normalize a URL by lowercasing host, stripping www., fragments, trailing slashes, and tracking params."""
    raw = (url or "").strip()
    if not raw:
        return ""

    parsed = urlparse(raw)
    scheme = (parsed.scheme or "https").lower()
    netloc = parsed.netloc.lower()
    if ":" in netloc:
        host, port = netloc.rsplit(":", 1)
        if host.startswith("www."):
            host = host[4:]
        if (scheme == "http" and port == "80") or (scheme == "https" and port == "443"):
            netloc = host
        else:
            netloc = f"{host}:{port}"
    elif netloc.startswith("www."):
        netloc = netloc[4:]

    path = re.sub(r"/{2,}", "/", parsed.path or "")
    path = path.rstrip("/")

    filtered_query = [
        (k, v)
        for k, v in parse_qsl(parsed.query, keep_blank_values=True)
        if not (k.lower().startswith("utm_") or k.lower() in TRACKING_PARAMS)
    ]
    filtered_query.sort(key=lambda pair: (pair[0].lower(), pair[1]))
    query_str = urlencode(filtered_query)

    return urlunparse((scheme, netloc, path, parsed.params, query_str, ""))


def normalize_currency_tokens(text: str) -> str:
    """Normalize common currency phrases into compact tokens (e.g. '$18 million' -> '18m')."""
    normalized = text.lower()
    normalized = re.sub(
        r"\$\s*(\d+(?:\.\d+)?)\s*(?:million|mn|m)\b",
        lambda m: f"{m.group(1)}m",
        normalized,
    )
    normalized = re.sub(
        r"\$\s*(\d+(?:\.\d+)?)\s*(?:billion|bn|b)\b",
        lambda m: f"{m.group(1)}b",
        normalized,
    )
    normalized = re.sub(
        r"\$\s*(\d+(?:\.\d+)?)\s*(?:thousand|k)\b",
        lambda m: f"{m.group(1)}k",
        normalized,
    )
    return normalized


def _tokenize(text: str, *, drop_generic_title: bool = False) -> set[str]:
    norm = normalize_currency_tokens(text)
    tokens = re.findall(r"[a-z0-9]+(?:\.[a-z0-9]+)?", norm)
    excluded = STOPWORDS | (GENERIC_TITLE_TOKENS if drop_generic_title else set())
    return {t for t in tokens if len(t) > 1 and t not in excluded}


def extract_entity_anchors(title: str, body: str = "") -> list[str]:
    """Extract proper-noun entity anchors (brands, firms, people) from title and body."""
    combined = f"{title}. {body}"
    anchors: list[str] = []
    seen_lower: set[str] = set()

    # CamelCase / PascalCase identifiers (e.g., AetherCompute, VeloGrid, QuarryDB)
    camel_matches = re.findall(r"\b[A-Z][a-z]+[A-Z][A-Za-z0-9]*\b", combined)
    # Multi-word capitalized phrases (e.g., Kestrel Robotics, Sequoia Capital, Elena Vance)
    phrase_matches = re.findall(
        r"\b[A-Z][A-Za-z0-9]*(?:\s+[A-Z][A-Za-z0-9]*){1,2}\b",
        combined,
    )
    # Single capitalized words not in ENTITY_STOPWORDS
    single_matches = re.findall(r"\b[A-Z][A-Za-z0-9]{2,}\b", combined)

    for candidate in [*camel_matches, *phrase_matches, *single_matches]:
        clean = candidate.strip()
        parts = clean.split()
        # Trim leading/trailing generic stopwords from phrases
        while parts and parts[0] in ENTITY_STOPWORDS:
            parts.pop(0)
        while parts and parts[-1] in ENTITY_STOPWORDS:
            parts.pop()
        if not parts:
            continue
        clean = " ".join(parts)
        if clean in ENTITY_STOPWORDS or len(clean) < 3:
            continue
        key = clean.lower()
        if key not in seen_lower:
            seen_lower.add(key)
            anchors.append(clean)

    return anchors


def title_similarity(title_a: str, title_b: str) -> float:
    """Compute similarity between two article titles on meaningful tokens + sequence ratio."""
    tokens_a = _tokenize(title_a, drop_generic_title=True)
    tokens_b = _tokenize(title_b, drop_generic_title=True)
    if not tokens_a or not tokens_b:
        return 0.0
    jaccard = len(tokens_a & tokens_b) / len(tokens_a | tokens_b)
    seq = SequenceMatcher(
        None,
        " ".join(sorted(tokens_a)),
        " ".join(sorted(tokens_b)),
    ).ratio()
    return 0.65 * jaccard + 0.35 * seq


def jaccard_body_overlap(text_a: str, text_b: str) -> float:
    """Compute Jaccard similarity between normalized body tokens."""
    tokens_a = _tokenize(text_a)
    tokens_b = _tokenize(text_b)
    if not tokens_a or not tokens_b:
        return 0.0
    return len(tokens_a & tokens_b) / len(tokens_a | tokens_b)


def _shared_anchors(anchors_a: Iterable[str], anchors_b: Iterable[str]) -> list[str]:
    map_a = {a.lower(): a for a in anchors_a}
    map_b = {b.lower(): b for b in anchors_b}
    shared: list[str] = []
    for k, orig in map_a.items():
        if k in map_b:
            shared.append(orig)
    return shared


def _should_merge(article: RawArticle, cluster: StoryCluster) -> bool:
    """Determine whether an article belongs to an existing StoryCluster."""
    if article.canonical_url in cluster.source_urls:
        return True

    time_diff = abs((article.published_at - cluster.published_at).total_seconds())
    if time_diff > WINDOW_SECONDS:
        return False

    art_title_anchors = extract_entity_anchors(article.title)
    cluster_title_anchors = extract_entity_anchors(cluster.canonical_title)
    shared_title = _shared_anchors(art_title_anchors, cluster_title_anchors)

    # Anti-false-merge guard: if both titles introduce distinct proper-noun entities
    # with zero shared title entities, do not merge boilerplate "$20M Series A" headlines.
    if art_title_anchors and cluster_title_anchors and not shared_title:
        return False

    t_sim = title_similarity(article.title, cluster.canonical_title)
    if t_sim >= 0.60:
        return True

    art_anchors = extract_entity_anchors(article.title, article.clean_text)
    shared_all = _shared_anchors(art_anchors, cluster.entity_anchors)
    if shared_all:
        body_sim = jaccard_body_overlap(
            f"{article.title} {article.clean_text}",
            f"{cluster.canonical_title} {cluster.combined_text}",
        )
        if body_sim >= 0.25:
            return True

    return False


def cluster_articles(articles: list[RawArticle]) -> tuple[list[StoryCluster], int]:
    """Cluster articles into StoryClusters within a 72h window.

    Returns (clusters, duplicates_merged).
    """
    sorted_articles = sorted(articles, key=lambda a: a.published_at, reverse=True)
    clusters: list[StoryCluster] = []
    duplicates_merged = 0

    for article in sorted_articles:
        matched_cluster: StoryCluster | None = None
        for cluster in clusters:
            if _should_merge(article, cluster):
                matched_cluster = cluster
                break

        art_anchors = extract_entity_anchors(article.title, article.clean_text)

        if matched_cluster is None:
            digest = hashlib.sha256(
                (article.canonical_url or article.title).encode("utf-8")
            ).hexdigest()[:12]
            clusters.append(
                StoryCluster(
                    cluster_id=f"cl_{digest}",
                    canonical_title=article.title,
                    primary_url=article.canonical_url or article.url,
                    source_urls=[article.canonical_url or article.url],
                    outlets=[article.outlet],
                    published_at=article.published_at,
                    combined_text=article.clean_text,
                    entity_anchors=art_anchors,
                    articles=[article],
                )
            )
        else:
            duplicates_merged += 1
            matched_cluster.articles.append(article)
            url_to_add = article.canonical_url or article.url
            if url_to_add and url_to_add not in matched_cluster.source_urls:
                matched_cluster.source_urls.append(url_to_add)
            if article.outlet and article.outlet not in matched_cluster.outlets:
                matched_cluster.outlets.append(article.outlet)
            if article.published_at > matched_cluster.published_at:
                matched_cluster.published_at = article.published_at
            if article.clean_text and article.clean_text not in matched_cluster.combined_text:
                matched_cluster.combined_text = (
                    f"{matched_cluster.combined_text}\n\n{article.clean_text}"
                ).strip()
            existing_lower = {a.lower() for a in matched_cluster.entity_anchors}
            for anchor in art_anchors:
                if anchor.lower() not in existing_lower:
                    matched_cluster.entity_anchors.append(anchor)
                    existing_lower.add(anchor.lower())

    return clusters, duplicates_merged
