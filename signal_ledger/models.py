"""Pydantic v2 domain models for SignalLedger."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Annotated, Any, Literal, Optional, Union

from pydantic import BaseModel, Field

SECTION_ORDER: tuple[str, ...] = (
    "Fundraising",
    "Talent / Leadership Moves",
    "Startups Hiring",
    "Company Spotlight",
)


def utc_now() -> datetime:
    """Return current timezone-aware UTC datetime."""
    return datetime.now(timezone.utc)


class RawArticle(BaseModel):
    """Normalized ingested article prior to clustering."""

    id: str
    title: str
    url: str
    canonical_url: str
    outlet: str
    published_at: datetime
    raw_html: str = ""
    clean_text: str
    source_type: Literal["rss", "html"] = "rss"


class StoryCluster(BaseModel):
    """Cross-outlet cluster of articles covering the same underlying story."""

    cluster_id: str
    canonical_title: str
    primary_url: str
    source_urls: list[str]
    outlets: list[str]
    published_at: datetime
    combined_text: str
    entity_anchors: list[str] = Field(default_factory=list)
    articles: list[RawArticle] = Field(default_factory=list)


class BaseSignalItem(BaseModel):
    """Common provenance, grounding, and ranking metadata for published items."""

    source_urls: list[str] = Field(default_factory=list)
    outlets: list[str] = Field(default_factory=list)
    cluster_id: str = ""
    published_at: Optional[datetime] = None
    confidence: float = Field(default=0.85, ge=0.0, le=1.0)
    needs_review: bool = False
    grounding_notes: list[str] = Field(default_factory=list)
    score: float = 0.0
    score_breakdown: dict[str, float] = Field(default_factory=dict)


class FundraisingItem(BaseSignalItem):
    """Structured extraction for a startup fundraising announcement."""

    section: Literal["Fundraising"] = "Fundraising"
    company: str
    round: str
    amount: str
    investors: list[str] = Field(default_factory=list)
    summary: str


class TalentMoveItem(BaseSignalItem):
    """Structured extraction for an executive or leadership move."""

    section: Literal["Talent / Leadership Moves"] = "Talent / Leadership Moves"
    person: str
    previous_role: str
    new_role: str
    summary: str


class StartupsHiringItem(BaseSignalItem):
    """Structured extraction for a startup hiring signal."""

    section: Literal["Startups Hiring"] = "Startups Hiring"
    company: str
    stage: str
    notable_roles: list[str] = Field(default_factory=list)
    apply_or_source_url: str


class CompanySpotlightItem(BaseSignalItem):
    """Structured extraction for a noteworthy startup spotlight."""

    section: Literal["Company Spotlight"] = "Company Spotlight"
    company: str
    what_they_do: str
    why_it_matters: str


class IrrelevantItem(BaseModel):
    """Marker for stories excluded from the digest."""

    section: Literal["Irrelevant"] = "Irrelevant"
    reason: str = ""
    source_urls: list[str] = Field(default_factory=list)
    cluster_id: str = ""


ExtractedSignalItem = Annotated[
    Union[
        FundraisingItem,
        TalentMoveItem,
        StartupsHiringItem,
        CompanySpotlightItem,
        IrrelevantItem,
    ],
    Field(discriminator="section"),
]

PublishedSignalItem = Annotated[
    Union[
        FundraisingItem,
        TalentMoveItem,
        StartupsHiringItem,
        CompanySpotlightItem,
    ],
    Field(discriminator="section"),
]


class RunStats(BaseModel):
    """Execution telemetry and cost estimation for a pipeline run."""

    run_id: str
    mode: Literal["offline", "live"] = "offline"
    provider: str = "offline"
    model: str = "deterministic-v1"
    items_fetched: int = 0
    duplicates_merged: int = 0
    clusters_created: int = 0
    irrelevant_dropped: int = 0
    items_published: int = 0
    items_flagged_review: int = 0
    estimated_input_tokens: int = 0
    estimated_output_tokens: int = 0
    estimated_cost_usd: float = 0.0
    duration_seconds: float = 0.0
    generated_at: datetime = Field(default_factory=utc_now)


class DigestEdition(BaseModel):
    """Complete serialized edition stored in SQLite and exported to JSON/MD."""

    edition_id: str
    title: str
    generated_at: datetime
    sections: dict[str, list[dict[str, Any]]]
    stats: RunStats
    markdown: str = ""
