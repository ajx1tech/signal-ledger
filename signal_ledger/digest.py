"""Editorial Markdown and CMS-ready JSON digest builder."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from signal_ledger.models import (
    SECTION_ORDER,
    CompanySpotlightItem,
    DigestEdition,
    FundraisingItem,
    PublishedSignalItem,
    RunStats,
    StartupsHiringItem,
    TalentMoveItem,
)
from signal_ledger.ranking import rank_items


def _badge(item: PublishedSignalItem) -> str:
    return "[NEEDS REVIEW]" if item.needs_review else "[VERIFIED]"


def _format_sources(item: PublishedSignalItem) -> str:
    links = [f"[{url}]({url})" for url in item.source_urls]
    outlets_str = ", ".join(item.outlets) if item.outlets else "Unknown Outlet"
    return f"Sources ({outlets_str}): " + " | ".join(links)


def _render_item_markdown(item: PublishedSignalItem) -> list[str]:
    lines: list[str] = []
    badge = _badge(item)

    if isinstance(item, FundraisingItem):
        investors = ", ".join(item.investors) if item.investors else "Undisclosed"
        lines.append(f"### {badge} {item.company} — {item.amount} {item.round}")
        lines.append(f"- **Investors:** {investors}")
        lines.append(f"- **Summary:** {item.summary}")
    elif isinstance(item, TalentMoveItem):
        lines.append(f"### {badge} {item.person} — {item.new_role}")
        lines.append(f"- **Previous Role:** {item.previous_role}")
        lines.append(f"- **Summary:** {item.summary}")
    elif isinstance(item, StartupsHiringItem):
        roles = ", ".join(item.notable_roles) if item.notable_roles else "Multiple Roles"
        lines.append(f"### {badge} {item.company} ({item.stage})")
        lines.append(f"- **Notable Roles:** {roles}")
        lines.append(f"- **Apply / Source:** [{item.apply_or_source_url}]({item.apply_or_source_url})")
    elif isinstance(item, CompanySpotlightItem):
        lines.append(f"### {badge} {item.company}")
        lines.append(f"- **What They Do:** {item.what_they_do}")
        lines.append(f"- **Why It Matters:** {item.why_it_matters}")

    lines.append(
        f"- **Score:** `{item.score:.4f}` | **Confidence:** `{item.confidence:.2f}` "
        f"(recency={item.score_breakdown.get('recency', 0):.3f}, "
        f"corroboration={item.score_breakdown.get('corroboration', 0):.3f}, "
        f"penalty={item.score_breakdown.get('review_penalty', 0):.2f})"
    )
    lines.append(f"- **{_format_sources(item)}**")
    if item.grounding_notes:
        lines.append(f"- **Grounding Notes:** {'; '.join(item.grounding_notes)}")
    lines.append("")
    return lines


def render_markdown(
    sections_items: dict[str, list[PublishedSignalItem]],
    stats: RunStats,
    edition_id: str,
    title: str,
) -> str:
    """Render an editorial-grade Markdown digest with badges, sources, and run telemetry."""
    lines: list[str] = [
        f"# {title}",
        "",
        f"**Edition ID:** `{edition_id}` | **Generated:** `{stats.generated_at.isoformat()}` | "
        f"**Mode:** `{stats.mode}` (`{stats.provider}` / `{stats.model}`)",
        "",
        "## Run Telemetry",
        "",
        "| Metric | Value |",
        "| --- | --- |",
        f"| Items Fetched | {stats.items_fetched} |",
        f"| Duplicates Merged | {stats.duplicates_merged} |",
        f"| Clusters Created | {stats.clusters_created} |",
        f"| Irrelevant Dropped | {stats.irrelevant_dropped} |",
        f"| Items Published | {stats.items_published} |",
        f"| Items Flagged for Review | {stats.items_flagged_review} |",
        f"| Estimated Input Tokens | {stats.estimated_input_tokens} |",
        f"| Estimated Output Tokens | {stats.estimated_output_tokens} |",
        f"| Estimated Cost (USD) | ${stats.estimated_cost_usd:.6f} |",
        "",
    ]

    for section_name in SECTION_ORDER:
        lines.append(f"## {section_name}")
        lines.append("")
        items = sections_items.get(section_name, [])
        if not items:
            lines.append("_No verified signals in this section for this edition._")
            lines.append("")
            continue
        for item in items:
            lines.extend(_render_item_markdown(item))

    return "\n".join(lines).rstrip() + "\n"


def build_edition(
    items: list[PublishedSignalItem],
    stats: RunStats,
) -> DigestEdition:
    """Rank items, group by section, render Markdown, and assemble a DigestEdition."""
    ranked = rank_items(items)

    grouped_models: dict[str, list[PublishedSignalItem]] = {sec: [] for sec in SECTION_ORDER}
    for item in ranked:
        grouped_models.setdefault(item.section, []).append(item)

    sections_serialized: dict[str, list[dict[str, Any]]] = {
        sec: [it.model_dump(mode="json") for it in grouped_models[sec]]
        for sec in SECTION_ORDER
    }

    edition_id = f"ed_{stats.generated_at.strftime('%Y%m%d_%H%M%S')}_{stats.run_id[:6]}"
    title = f"SignalLedger Startup Intelligence Digest — {stats.generated_at.strftime('%Y-%m-%d')}"
    markdown = render_markdown(grouped_models, stats, edition_id=edition_id, title=title)

    return DigestEdition(
        edition_id=edition_id,
        title=title,
        generated_at=stats.generated_at,
        sections=sections_serialized,
        stats=stats,
        markdown=markdown,
    )


def write_edition_files(edition: DigestEdition, output_dir: Path) -> tuple[Path, Path]:
    """Write edition.json and edition.md cleanly to output_dir."""
    output_dir.mkdir(parents=True, exist_ok=True)
    json_path = output_dir / "edition.json"
    md_path = output_dir / "edition.md"

    json_payload = edition.model_dump(mode="json")
    json_path.write_text(
        json.dumps(json_payload, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    md_path.write_text(edition.markdown, encoding="utf-8")
    return json_path, md_path
