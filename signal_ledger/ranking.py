"""Explainable composite ranking for grounded startup intelligence items."""

from __future__ import annotations

import math
from datetime import datetime, timezone
from typing import Optional

from signal_ledger.models import PublishedSignalItem


def score_item(
    item: PublishedSignalItem,
    *,
    reference_time: Optional[datetime] = None,
) -> PublishedSignalItem:
    """Compute explainable composite score combining recency, corroboration, confidence, and review penalty."""
    ref = reference_time or datetime.now(timezone.utc)
    if ref.tzinfo is None:
        ref = ref.replace(tzinfo=timezone.utc)

    pub = item.published_at or ref
    if pub.tzinfo is None:
        pub = pub.replace(tzinfo=timezone.utc)

    age_hours = max(0.0, (ref - pub).total_seconds() / 3600.0)
    recency = round(0.35 * math.exp(-age_hours / 36.0), 4)

    extra_sources = max(0, len(item.source_urls) - 1)
    corroboration = round(min(0.25, 0.15 * extra_sources), 4)

    confidence_component = round(0.45 * float(item.confidence), 4)
    review_penalty = -0.25 if item.needs_review else 0.0

    total = round(
        max(0.0, recency + corroboration + confidence_component + review_penalty),
        4,
    )

    item.score = total
    item.score_breakdown = {
        "recency": recency,
        "corroboration": corroboration,
        "confidence": confidence_component,
        "review_penalty": review_penalty,
        "total": total,
    }
    return item


def rank_items(
    items: list[PublishedSignalItem],
    *,
    reference_time: Optional[datetime] = None,
) -> list[PublishedSignalItem]:
    """Score and sort items descending by composite score, then recency."""
    ref = reference_time
    if ref is None and items:
        dated = [i.published_at for i in items if i.published_at is not None]
        if dated:
            ref = max(dated)
    scored = [score_item(item, reference_time=ref) for item in items]
    scored.sort(
        key=lambda x: (
            x.score,
            x.published_at.timestamp() if x.published_at else 0.0,
        ),
        reverse=True,
    )
    return scored
