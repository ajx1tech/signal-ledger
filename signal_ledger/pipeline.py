"""End-to-end SignalLedger pipeline orchestrator."""

from __future__ import annotations

import asyncio
import time
import uuid
from pathlib import Path
from typing import Optional

from signal_ledger.dedup import cluster_articles
from signal_ledger.digest import build_edition, write_edition_files
from signal_ledger.extractor import ExtractionOutcome, ResilientExtractor
from signal_ledger.grounding import ground_item
from signal_ledger.ingestion import FIXTURES_DIR, ingest_articles
from signal_ledger.models import (
    DigestEdition,
    IrrelevantItem,
    PublishedSignalItem,
    RunStats,
    utc_now,
)
from signal_ledger.storage import DEFAULT_EXAMPLES_DIR, EditionStore, UnionPath


async def run_pipeline(
    *,
    offline: bool = False,
    db_path: Optional[UnionPath] = None,
    write_examples: bool = False,
    persist: bool = True,
    extractor: Optional[ResilientExtractor] = None,
    fixtures_dir: Path = FIXTURES_DIR,
    examples_dir: Path = DEFAULT_EXAMPLES_DIR,
) -> DigestEdition:
    """Execute ingestion -> clustering -> extraction -> grounding -> ranking -> digest -> storage."""
    started = time.perf_counter()
    run_id = uuid.uuid4().hex[:12]

    articles = await ingest_articles(offline=offline, fixtures_dir=fixtures_dir)
    clusters, duplicates_merged = cluster_articles(articles)

    active_extractor = extractor or ResilientExtractor(offline=offline)
    sem = asyncio.Semaphore(5)

    async def _extract_one(cluster):
        async with sem:
            return cluster, await active_extractor.extract_cluster(cluster)

    results: list[tuple] = await asyncio.gather(*[_extract_one(c) for c in clusters])

    kept_items: list[PublishedSignalItem] = []
    irrelevant_dropped = 0
    total_in_tokens = 0
    total_out_tokens = 0
    total_cost = 0.0
    providers_used: list[str] = []
    models_used: list[str] = []

    for cluster, outcome in results:
        assert isinstance(outcome, ExtractionOutcome)
        total_in_tokens += outcome.input_tokens
        total_out_tokens += outcome.output_tokens
        total_cost += outcome.cost_usd
        if outcome.provider not in providers_used:
            providers_used.append(outcome.provider)
        if outcome.model not in models_used:
            models_used.append(outcome.model)

        if isinstance(outcome.item, IrrelevantItem):
            irrelevant_dropped += 1
            continue

        grounded = ground_item(outcome.item, cluster)
        if not isinstance(grounded, IrrelevantItem):
            kept_items.append(grounded)

    flagged_count = sum(1 for item in kept_items if item.needs_review)
    provider_label = providers_used[0] if len(providers_used) == 1 else "+".join(providers_used or ["offline"])
    model_label = models_used[0] if len(models_used) == 1 else ", ".join(models_used or ["deterministic-v1"])

    stats = RunStats(
        run_id=run_id,
        mode="offline" if (offline or provider_label == "offline") else "live",
        provider=provider_label,
        model=model_label,
        items_fetched=len(articles),
        duplicates_merged=duplicates_merged,
        clusters_created=len(clusters),
        irrelevant_dropped=irrelevant_dropped,
        items_published=len(kept_items),
        items_flagged_review=flagged_count,
        estimated_input_tokens=total_in_tokens,
        estimated_output_tokens=total_out_tokens,
        estimated_cost_usd=round(total_cost, 6),
        duration_seconds=round(time.perf_counter() - started, 4),
        generated_at=utc_now(),
    )

    edition = build_edition(kept_items, stats)

    if persist:
        store = EditionStore(db_path=db_path, examples_dir=examples_dir)
        store.save_edition(edition)

    if write_examples:
        write_edition_files(edition, examples_dir)

    return edition
