"""Comprehensive offline test suite for SignalLedger (zero API keys required)."""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
from fastapi.testclient import TestClient

from signal_ledger.api import app
from signal_ledger.cli import main as cli_main
from signal_ledger.dedup import canonicalize_url, cluster_articles
from signal_ledger.extractor import ResilientExtractor
from signal_ledger.grounding import ground_item, normalize_amount_expr
from signal_ledger.ingestion import (
    FIXTURES_DIR,
    LiveIngestionError,
    clean_html_to_text,
    ingest_articles,
    load_offline_fixtures,
    parse_yc_blog_html,
    verify_edition_urls,
)
from signal_ledger.models import (
    DigestEdition,
    FundraisingItem,
    RawArticle,
    RunStats,
    StoryCluster,
    TalentMoveItem,
)
from signal_ledger.pipeline import run_pipeline
from signal_ledger.ranking import score_item
from signal_ledger.storage import EditionStore, resolve_db_path


def test_url_canonicalization_edge_cases() -> None:
    raw = (
        "HTTPS://WWW.TechCrunch.com/2026/12/12/aethercompute-raises-18m/"
        "?utm_source=rss&utm_medium=feed&fbclid=xyz&gclid=123&mc_cid=abc&mc_eid=def&ref=hn&source=web&id=42#comments"
    )
    assert canonicalize_url(raw) == "https://techcrunch.com/2026/12/12/aethercompute-raises-18m?id=42"

    assert (
        canonicalize_url("http://www.example.com:80/blog/")
        == "http://example.com/blog"
    )


def test_html_noise_and_ad_stripping() -> None:
    yc_html = (FIXTURES_DIR / "yc_blog.html").read_text(encoding="utf-8")
    cleaned = clean_html_to_text(yc_html)

    assert "HeliosForge" in cleaned
    assert "QuarryDB" in cleaned
    # Stripped tags and ad containers must be absent
    assert "__YC_ANALYTICS__" not in cleaned
    assert "font-family" not in cleaned
    assert "Apply to YC" not in cleaned
    assert "Winter Batch" not in cleaned
    assert "Sponsored: Cloud credits" not in cleaned
    assert "Privacy Policy" not in cleaned


def test_rss_and_html_fixture_ingestion() -> None:
    articles = load_offline_fixtures()
    assert len(articles) == 10
    outlets = {a.outlet for a in articles}
    assert outlets == {"TechCrunch Startups", "Hacker News", "Y Combinator Blog"}
    assert all(a.canonical_url for a in articles)
    assert all(a.clean_text for a in articles)


def test_cross_outlet_clustering_preserves_sources() -> None:
    articles = load_offline_fixtures()
    clusters, duplicates_merged = cluster_articles(articles)

    assert duplicates_merged >= 1
    aether_clusters = [c for c in clusters if "AetherCompute" in c.canonical_title]
    assert len(aether_clusters) == 1

    cluster = aether_clusters[0]
    assert len(cluster.source_urls) == 2
    assert set(cluster.outlets) == {"TechCrunch Startups", "Hacker News"}


def test_anti_false_merge_unrelated_20m_series_a() -> None:
    now = datetime(2026, 12, 12, 12, 0, tzinfo=timezone.utc)
    art1 = RawArticle(
        id="a1",
        title="AlphaPay raises $20M Series A for treasury automation",
        url="https://outlet1.example/alphapay",
        canonical_url="https://outlet1.example/alphapay",
        outlet="Outlet One",
        published_at=now,
        clean_text="AlphaPay closed a $20M Series A round to automate enterprise treasury operations.",
    )
    art2 = RawArticle(
        id="a2",
        title="BetaCloud raises $20M Series A for GPU scheduling",
        url="https://outlet2.example/betacloud",
        canonical_url="https://outlet2.example/betacloud",
        outlet="Outlet Two",
        published_at=now - timedelta(hours=1),
        clean_text="BetaCloud closed a $20M Series A round to schedule multi-region inference clusters.",
    )
    clusters, merged = cluster_articles([art1, art2])
    assert merged == 0
    assert len(clusters) == 2

    # Also verify fixture partners Kestrel Robotics and VeloGrid stay separate
    fixture_clusters, _ = cluster_articles(load_offline_fixtures())
    kestrel = [c for c in fixture_clusters if "Kestrel Robotics" in c.canonical_title]
    velogrid = [c for c in fixture_clusters if "VeloGrid" in c.canonical_title]
    assert len(kestrel) == 1
    assert len(velogrid) == 1
    assert kestrel[0].cluster_id != velogrid[0].cluster_id


def test_72_hour_window_prevents_stale_merge() -> None:
    now = datetime(2026, 12, 12, 12, 0, tzinfo=timezone.utc)
    recent = RawArticle(
        id="r1",
        title="NovaGrid raises $15M Series A",
        url="https://news.example/novagrid-follow",
        canonical_url="https://news.example/novagrid-follow",
        outlet="Outlet A",
        published_at=now,
        clean_text="NovaGrid raised $15M Series A led by Sequoia Capital.",
    )
    stale = RawArticle(
        id="r2",
        title="NovaGrid raises $15M Series A",
        url="https://other.example/novagrid-old",
        canonical_url="https://other.example/novagrid-old",
        outlet="Outlet B",
        published_at=now - timedelta(hours=80),
        clean_text="NovaGrid raised $15M Series A led by Sequoia Capital.",
    )
    clusters, merged = cluster_articles([recent, stale])
    assert merged == 0
    assert len(clusters) == 2


def test_currency_normalization_variants() -> None:
    assert normalize_amount_expr("$18 million") == "18m"
    assert normalize_amount_expr("$18M") == "18m"
    assert normalize_amount_expr("$1.2 billion") == "1.2b"
    assert normalize_amount_expr("1.2B") == "1.2b"
    assert normalize_amount_expr("$500k") == "500k"
    assert normalize_amount_expr("$500 thousand") == "500k"


def test_grounding_valid_fundraising_passes() -> None:
    cluster = StoryCluster(
        cluster_id="cl_cinder",
        canonical_title="CinderBio raises $18 million Series A to scale industrial enzyme discovery",
        primary_url="https://techcrunch.com/2026/12/11/cinderbio-raises-18m-series-a",
        source_urls=["https://techcrunch.com/2026/12/11/cinderbio-raises-18m-series-a"],
        outlets=["TechCrunch Startups"],
        published_at=datetime(2026, 12, 11, 19, 0, tzinfo=timezone.utc),
        combined_text=(
            "CinderBio announced an $18 million Series A financing round to expand its computational enzyme foundry. "
            "Lead backer BioVentures recently closed a separate $500 million flagship life-sciences fund."
        ),
    )
    item = FundraisingItem(
        company="CinderBio",
        round="Series A",
        amount="$18M",
        investors=["BioVentures"],
        summary="CinderBio raised $18M to expand its computational enzyme foundry.",
        source_urls=["https://techcrunch.com/2026/12/11/cinderbio-raises-18m-series-a"],
        confidence=0.88,
    )
    grounded = ground_item(item, cluster)
    assert isinstance(grounded, FundraisingItem)
    assert grounded.needs_review is False
    assert grounded.confidence >= 0.85


def test_adversarial_investor_fund_amount_trap() -> None:
    cluster = StoryCluster(
        cluster_id="cl_cinder_trap",
        canonical_title="CinderBio raises $18 million Series A to scale industrial enzyme discovery",
        primary_url="https://techcrunch.com/2026/12/11/cinderbio-raises-18m-series-a",
        source_urls=["https://techcrunch.com/2026/12/11/cinderbio-raises-18m-series-a"],
        outlets=["TechCrunch Startups"],
        published_at=datetime(2026, 12, 11, 19, 0, tzinfo=timezone.utc),
        combined_text=(
            "CinderBio announced an $18 million Series A financing round to expand its computational enzyme foundry. "
            "The startup cuts wet-lab cycles by 60 percent. "
            "Commercial pilots are underway in Europe. "
            "Lead backer BioVentures recently closed a separate $500 million flagship life-sciences fund."
        ),
    )
    # Swapped $500M investor fund instead of $18M startup round
    swapped_item = FundraisingItem(
        company="CinderBio",
        round="Series A",
        amount="$500M",
        investors=["BioVentures"],
        summary="CinderBio raised $500M backed by BioVentures.",
        source_urls=["https://techcrunch.com/2026/12/11/cinderbio-raises-18m-series-a"],
        confidence=0.92,
    )
    grounded = ground_item(swapped_item, cluster)
    assert isinstance(grounded, FundraisingItem)
    assert grounded.needs_review is True
    assert grounded.confidence <= 0.55
    assert any("500m" in note.lower() or "misattribution" in note.lower() for note in grounded.grounding_notes)


def test_role_misattribution_trap_on_talent_moves() -> None:
    cluster = StoryCluster(
        cluster_id="cl_talent_trap",
        canonical_title="Former Stripe VP Elena Vance joins Meridian Payments as Chief Technology Officer",
        primary_url="https://techcrunch.com/2026/12/12/elena-vance-joins-meridian-payments-cto",
        source_urls=["https://techcrunch.com/2026/12/12/elena-vance-joins-meridian-payments-cto"],
        outlets=["TechCrunch Startups"],
        published_at=datetime(2026, 12, 12, 7, 45, tzinfo=timezone.utc),
        combined_text=(
            "Meridian Payments has appointed Elena Vance as Chief Technology Officer. "
            "Elena Vance previously served as VP of Infrastructure at Stripe. "
            "Meridian founder Marcus Cho remains Chief Executive Officer."
        ),
    )
    # Trap: misattribute Marcus Cho's Chief Executive Officer role to Elena Vance
    wrong_role_item = TalentMoveItem(
        person="Elena Vance",
        previous_role="VP of Infrastructure at Stripe",
        new_role="Chief Executive Officer",
        summary="Elena Vance joins Meridian Payments.",
        source_urls=["https://techcrunch.com/2026/12/12/elena-vance-joins-meridian-payments-cto"],
        confidence=0.90,
    )
    flagged = ground_item(wrong_role_item, cluster)
    assert isinstance(flagged, TalentMoveItem)
    assert flagged.needs_review is True
    assert flagged.confidence <= 0.55
    assert any("misattribution" in note.lower() or "does not cleanly co-occur" in note.lower() for note in flagged.grounding_notes)

    # Valid role passes cleanly
    valid_item = TalentMoveItem(
        person="Elena Vance",
        previous_role="VP of Infrastructure at Stripe",
        new_role="Chief Technology Officer",
        summary="Elena Vance joins Meridian Payments as CTO.",
        source_urls=["https://techcrunch.com/2026/12/12/elena-vance-joins-meridian-payments-cto"],
        confidence=0.88,
    )
    verified = ground_item(valid_item, cluster)
    assert verified.needs_review is False


def test_invented_url_provenance_gate_flags_and_repairs() -> None:
    cluster = StoryCluster(
        cluster_id="cl_url_gate",
        canonical_title="VeloGrid raises $20M Series A for grid-scale battery orchestration",
        primary_url="https://velogrid.io/blog/series-a-announcement",
        source_urls=["https://velogrid.io/blog/series-a-announcement"],
        outlets=["Hacker News"],
        published_at=datetime(2026, 12, 12, 11, 5, tzinfo=timezone.utc),
        combined_text="VeloGrid has raised a $20 million Series A led by Accel.",
    )
    item = FundraisingItem(
        company="VeloGrid",
        round="Series A",
        amount="$20M",
        investors=["Accel"],
        summary="VeloGrid raised $20M led by Accel.",
        source_urls=["https://hallucinated-news.example.com/fake-url"],
        confidence=0.91,
    )
    grounded = ground_item(item, cluster)
    assert grounded.needs_review is True
    assert grounded.confidence <= 0.55
    assert grounded.source_urls == ["https://velogrid.io/blog/series-a-announcement"]
    assert any("provenance gate" in note.lower() for note in grounded.grounding_notes)


def test_mocked_gemini_429_failover_to_groq() -> None:
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(str(request.url))
        if "generativelanguage.googleapis.com" in str(request.url):
            return httpx.Response(429, json={"error": {"message": "Rate limit exceeded"}})
        if "api.groq.com" in str(request.url):
            payload = {
                "choices": [
                    {
                        "message": {
                            "content": json.dumps(
                                {
                                    "section": "Fundraising",
                                    "company": "VeloGrid",
                                    "round": "Series A",
                                    "amount": "$20M",
                                    "investors": ["Accel"],
                                    "summary": "VeloGrid raised $20M Series A led by Accel.",
                                    "source_urls": ["https://velogrid.io/blog/series-a-announcement"],
                                }
                            )
                        }
                    }
                ],
                "usage": {"prompt_tokens": 120, "completion_tokens": 45},
            }
            return httpx.Response(200, json=payload)
        return httpx.Response(500)

    cluster = StoryCluster(
        cluster_id="cl_failover",
        canonical_title="VeloGrid raises $20M Series A",
        primary_url="https://velogrid.io/blog/series-a-announcement",
        source_urls=["https://velogrid.io/blog/series-a-announcement"],
        outlets=["Hacker News"],
        published_at=datetime(2026, 12, 12, 11, 5, tzinfo=timezone.utc),
        combined_text="VeloGrid raised a $20M Series A led by Accel.",
    )

    async def _run():
        transport = httpx.MockTransport(handler)
        async with httpx.AsyncClient(transport=transport) as client:
            extractor = ResilientExtractor(
                offline=False,
                gemini_api_key="fake-gemini-key",
                groq_api_key="fake-groq-key",
                max_retries=1,
                base_delay=0.001,
                http_client=client,
            )
            return await extractor.extract_cluster(cluster)

    outcome = asyncio.run(_run())
    assert outcome.provider == "groq"
    assert outcome.model == "openai/gpt-oss-120b"
    assert isinstance(outcome.item, FundraisingItem)
    assert outcome.item.company == "VeloGrid"
    assert any("generativelanguage.googleapis.com" in u for u in calls)
    assert any("api.groq.com" in u for u in calls)


def test_ranking_corroboration_and_review_penalty() -> None:
    ref = datetime(2026, 12, 12, 15, 0, tzinfo=timezone.utc)
    clean_multi = FundraisingItem(
        company="AetherCompute",
        round="Series A",
        amount="$18M",
        investors=["Sequoia Capital"],
        summary="Multi-source raise.",
        source_urls=["https://a.example/1", "https://b.example/2"],
        published_at=ref,
        confidence=0.93,
        needs_review=False,
    )
    flagged_single = FundraisingItem(
        company="TrapCo",
        round="Series A",
        amount="$500M",
        investors=["VC"],
        summary="Flagged raise.",
        source_urls=["https://c.example/3"],
        published_at=ref,
        confidence=0.50,
        needs_review=True,
    )
    score_item(clean_multi, reference_time=ref)
    score_item(flagged_single, reference_time=ref)

    assert clean_multi.score_breakdown["corroboration"] == 0.15
    assert flagged_single.score_breakdown["review_penalty"] == -0.25
    assert clean_multi.score > flagged_single.score


def test_storage_vercel_tmp_path_and_cold_start_autoseed(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("VERCEL", "1")
    vercel_path = resolve_db_path()
    assert vercel_path.as_posix().endswith("/tmp/editions.db")
    monkeypatch.delenv("VERCEL", raising=False)

    # Create a sample edition in a temp examples dir, then verify empty SQLite DB auto-seeds
    examples_dir = tmp_path / "examples"
    db_file = tmp_path / "fresh.db"
    edition = asyncio.run(
        run_pipeline(offline=True, persist=False, write_examples=True, examples_dir=examples_dir)
    )
    assert (examples_dir / "edition.json").exists()
    assert (examples_dir / "edition.md").exists()

    store = EditionStore(db_path=db_file, examples_dir=examples_dir)
    assert store.count_editions() == 0
    latest = store.get_latest_edition()
    assert latest is not None
    assert latest.edition_id == edition.edition_id
    assert store.count_editions() == 1


def test_end_to_end_offline_cli_run(tmp_path: Path) -> None:
    db_file = tmp_path / "cli_test.db"
    exit_code = cli_main(["run", "--offline", "--db-path", str(db_file)])
    assert exit_code == 0

    store = EditionStore(db_path=db_file)
    latest = store.get_latest_edition()
    assert latest is not None
    assert latest.stats.items_fetched == 10
    assert latest.stats.duplicates_merged == 1
    assert latest.stats.clusters_created == 9
    assert latest.stats.irrelevant_dropped == 1
    assert latest.stats.items_published == 8
    assert len(latest.sections["Fundraising"]) >= 3
    assert len(latest.sections["Talent / Leadership Moves"]) >= 1
    assert len(latest.sections["Startups Hiring"]) >= 2
    assert len(latest.sections["Company Spotlight"]) >= 1


def test_fastapi_endpoints_generate_latest_markdown_root_health(tmp_path: Path) -> None:
    app.state.db_path = tmp_path / "api_test.db"
    try:
        client = TestClient(app)

        gen_resp = client.post("/editions/generate?offline=true")
        assert gen_resp.status_code == 200
        gen_data = gen_resp.json()
        assert "edition" in gen_data
        assert "markdown" in gen_data
        assert gen_data["stats"]["items_published"] == 8

        latest_resp = client.get("/editions/latest")
        assert latest_resp.status_code == 200
        assert latest_resp.json()["edition"]["edition_id"] == gen_data["edition"]["edition_id"]

        md_resp = client.get("/editions/latest/markdown")
        assert md_resp.status_code == 200
        assert "text/markdown" in md_resp.headers["content-type"]
        assert "AetherCompute" in md_resp.text
        assert "[VERIFIED]" in md_resp.text

        root_resp = client.get("/")
        assert root_resp.status_code == 200
        assert "SignalLedger" in root_resp.text
        assert "/editions/latest" in root_resp.text

        health_resp = client.get("/health")
        assert health_resp.status_code == 200
        assert health_resp.json()["status"] == "ok"
        assert health_resp.json()["editions_count"] >= 1

        favicon_resp = client.get("/favicon.ico")
        assert favicon_resp.status_code == 200
        assert "image/svg+xml" in favicon_resp.headers["content-type"]

        # Verify offline notice banner and both Run Live Digest / Offline Demo buttons
        assert "Viewing deterministic offline test fixtures" in root_resp.text
        assert "Run Live Digest" in root_resp.text
        assert "Offline Demo" in root_resp.text
        assert "/editions/generate?offline=false" in root_resp.text
    finally:
        app.state.db_path = None


def test_yc_blog_urljoin_and_nav_filtering() -> None:
    sample_html = """
    <html><body>
      <main>
        <a href="/blog">All Posts</a>
        <a href="/blog/category/engineering">Engineering Category</a>
        <a href="/blog/tag/ai">AI Tag Posts</a>
        <a href="/blog/author/founder">Author Profile</a>
        <a href="#top">Jump to top</a>
        <div>
          <a href="/blog/beacon-health-first-engineer">
            <p>How Beacon Health built an internal language for claims</p>
            <p>Beacon Health explains how a two-person engineering team shipped faster.</p>
          </a>
          <a href="/blog/beacon-health-first-engineer">Read More</a>
          <span>11/25/2026</span>
        </div>
      </main>
    </body></html>
    """
    articles = parse_yc_blog_html(sample_html)
    assert len(articles) == 1
    assert articles[0].url == "https://www.ycombinator.com/blog/beacon-health-first-engineer"
    assert articles[0].canonical_url == "https://ycombinator.com/blog/beacon-health-first-engineer"
    assert articles[0].title == "How Beacon Health built an internal language for claims"
    assert "two-person engineering team" in articles[0].clean_text


def test_live_ingestion_never_falls_back_to_fixtures_on_partial_or_total_failure() -> None:
    rss_payload = """<?xml version="1.0" encoding="UTF-8"?>
    <rss version="2.0"><channel><title>TC</title>
      <item>
        <title>RealStartup raises $12M Series A for grid AI</title>
        <link>https://techcrunch.com/2026/12/12/realstartup-raises-12m/</link>
        <pubDate>Sat, 12 Dec 2026 10:00:00 +0000</pubDate>
        <description>RealStartup closed a $12M Series A led by Index Ventures.</description>
      </item>
    </channel></rss>
    """

    def partial_handler(request: httpx.Request) -> httpx.Response:
        if "techcrunch.com/category/startups" in str(request.url):
            return httpx.Response(200, text=rss_payload)
        return httpx.Response(502, text="Bad Gateway")

    async def _run_partial():
        async with httpx.AsyncClient(transport=httpx.MockTransport(partial_handler)) as client:
            return await ingest_articles(offline=False, http_client=client)

    articles = asyncio.run(_run_partial())
    assert len(articles) == 1
    assert articles[0].url == "https://techcrunch.com/2026/12/12/realstartup-raises-12m/"
    assert all("aethercompute" not in a.url.lower() and "velogrid" not in a.url.lower() for a in articles)

    def all_fail_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(503, text="Unavailable")

    async def _run_all_fail():
        async with httpx.AsyncClient(transport=httpx.MockTransport(all_fail_handler)) as client:
            return await ingest_articles(offline=False, http_client=client)

    try:
        asyncio.run(_run_all_fail())
        raise AssertionError("Expected LiveIngestionError when all sources fail")
    except LiveIngestionError:
        pass


def test_root_renders_live_edition_with_partial_sections_and_url_check(tmp_path: Path) -> None:
    now = datetime(2026, 12, 12, 16, 0, tzinfo=timezone.utc)
    live_edition = DigestEdition(
        edition_id="ed_live_partial",
        title="SignalLedger Startup Intelligence Digest — 2026-12-12",
        generated_at=now,
        sections={
            "Fundraising": [
                {
                    "section": "Fundraising",
                    "company": "RealCo",
                    "round": "Series A",
                    "amount": "$15M",
                    "investors": ["Accel"],
                    "summary": "RealCo raised $15M.",
                    "source_urls": ["https://techcrunch.com/2026/12/12/realco/"],
                    "outlets": ["TechCrunch Startups"],
                    "confidence": 0.9,
                    "needs_review": False,
                    "score": 0.8,
                }
            ],
            "Company Spotlight": [
                {
                    "section": "Company Spotlight",
                    "company": "SpotCo",
                    "what_they_do": "Builds developer tools.",
                    "why_it_matters": "Cuts build times.",
                    "source_urls": ["https://www.ycombinator.com/blog/spotco"],
                    "outlets": ["Y Combinator Blog"],
                    "confidence": 0.85,
                    "needs_review": False,
                    "score": 0.7,
                }
            ],
        },
        stats=RunStats(
            run_id="live123",
            mode="live",
            provider="deterministic",
            model="deterministic-v1",
            items_fetched=2,
            items_published=2,
            generated_at=now,
        ),
        markdown="# Live Digest\n",
    )

    db_file = tmp_path / "live_partial.db"
    EditionStore(db_path=db_file).save_edition(live_edition)

    app.state.db_path = db_file
    try:
        client = TestClient(app)
        resp = client.get("/")
        assert resp.status_code == 200
        assert "Live Web Edition — Verified Source URLs" in resp.text
        assert "Viewing deterministic offline test fixtures" not in resp.text
        assert "RealCo" in resp.text
        assert "SpotCo" in resp.text
    finally:
        app.state.db_path = None

    def url_handler(request: httpx.Request) -> httpx.Response:
        if "techcrunch.com" in str(request.url):
            return httpx.Response(200)
        return httpx.Response(404)

    async def _verify():
        async with httpx.AsyncClient(transport=httpx.MockTransport(url_handler)) as client:
            return await verify_edition_urls(live_edition, http_client=client)

    checks = asyncio.run(_verify())
    by_url = {c["url"]: c for c in checks}
    assert by_url["https://techcrunch.com/2026/12/12/realco/"]["ok"] is True
    assert by_url["https://www.ycombinator.com/blog/spotco"]["ok"] is False
