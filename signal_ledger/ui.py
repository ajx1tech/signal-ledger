"""Server-rendered editorial broadsheet & intelligence terminal UI for SignalLedger."""

from __future__ import annotations

import html
from datetime import datetime
from typing import Any, Optional
from urllib.parse import urlparse

from signal_ledger.models import SECTION_ORDER, DigestEdition

_OUTLET_HOST_LABELS: dict[str, str] = {
    "news.ycombinator.com": "Hacker News",
    "techcrunch.com": "TechCrunch",
    "ycombinator.com": "Y Combinator",
    "github.com": "GitHub",
    "arxiv.org": "arXiv",
    "bloomberg.com": "Bloomberg",
    "reuters.com": "Reuters",
    "ft.com": "Financial Times",
    "wsj.com": "WSJ",
    "theinformation.com": "The Information",
}


def _safe_href(url: str) -> str:
    raw = (url or "").strip()
    parsed = urlparse(raw)
    if parsed.scheme in ("http", "https") and parsed.netloc:
        return html.escape(raw, quote=True)
    return "#"


def _format_source_label(url: str) -> str:
    parsed = urlparse((url or "").strip())
    host = (parsed.netloc or "").lower()
    if host.startswith("www."):
        host = host[4:]
    if not host:
        return "Source"
    if host in _OUTLET_HOST_LABELS:
        return _OUTLET_HOST_LABELS[host]
    return host


def _format_published(value: Any) -> str:
    if not value:
        return ""
    if isinstance(value, datetime):
        dt = value
    else:
        raw = str(value).strip()
        if raw.endswith("Z"):
            raw = raw[:-1] + "+00:00"
        try:
            dt = datetime.fromisoformat(raw)
        except ValueError:
            return ""
    return dt.strftime("%b %d · %H:%M UTC")


def _build_search_blob(section: str, item: dict[str, Any]) -> str:
    parts: list[str] = [section]
    for key in (
        "company",
        "round",
        "amount",
        "summary",
        "person",
        "previous_role",
        "new_role",
        "stage",
        "what_they_do",
        "why_it_matters",
    ):
        val = item.get(key)
        if val:
            parts.append(str(val))
    for list_key in ("investors", "notable_roles", "outlets"):
        vals = item.get(list_key) or []
        parts.extend(str(v) for v in vals if v)
    return " ".join(parts).lower()


def _render_score_bars(confidence: float, breakdown: dict[str, Any]) -> str:
    rows: list[tuple[str, float, float, str]] = [
        ("Confidence", max(0.0, min(1.0, confidence)), 1.0, f"{confidence * 100:.0f}%"),
    ]
    if breakdown:
        if "recency" in breakdown:
            val = float(breakdown["recency"])
            rows.append(("Recency", max(0.0, val), 0.35, f"{val:.3f}"))
        if "corroboration" in breakdown:
            val = float(breakdown["corroboration"])
            rows.append(("Corroboration", max(0.0, val), 0.25, f"{val:.3f}"))
        if "confidence" in breakdown:
            val = float(breakdown["confidence"])
            rows.append(("Conf. Weight", max(0.0, val), 0.45, f"{val:.3f}"))
        if "review_penalty" in breakdown:
            val = float(breakdown["review_penalty"])
            rows.append(("Review Penalty", abs(val), 0.25, f"{val:+.3f}"))

    bars_html: list[str] = []
    for label, value, scale, display in rows:
        pct = max(0.0, min(100.0, (value / scale) * 100.0)) if scale > 0 else 0.0
        is_penalty = label == "Review Penalty" and float(breakdown.get("review_penalty", 0.0)) < 0
        fill_cls = "audit-bar-fill is-penalty" if is_penalty else "audit-bar-fill"
        bars_html.append(
            f"""
            <div class="audit-bar-row">
              <span class="audit-bar-label">{html.escape(label)}</span>
              <span class="audit-bar-track"><span class="{fill_cls}" style="width: {pct:.1f}%"></span></span>
              <span class="audit-bar-val">{html.escape(display)}</span>
            </div>
            """
        )
    return "".join(bars_html)


def _render_card_headline_and_meta(section: str, item: dict[str, Any]) -> tuple[str, str, str]:
    if section == "Fundraising":
        company = str(item.get("company", ""))
        amount = str(item.get("amount", ""))
        round_name = str(item.get("round", ""))
        headline = f"{company} — {amount} {round_name}".strip()

        investors = [str(inv) for inv in (item.get("investors") or []) if inv]
        investor_chips = (
            "".join(f'<span class="meta-chip">{html.escape(inv)}</span>' for inv in investors)
            if investors
            else '<span class="meta-chip is-muted">Undisclosed</span>'
        )
        meta_html = f"""
        <div class="meta-strip">
          <div class="meta-group">
            <span class="meta-key">Investors</span>
            <div class="meta-chips">{investor_chips}</div>
          </div>
          <div class="meta-group">
            <span class="meta-key">Round</span>
            <span class="meta-val-mono">{html.escape(round_name or "—")}</span>
          </div>
          <div class="meta-group">
            <span class="meta-key">Amount</span>
            <span class="meta-val-mono">{html.escape(amount or "—")}</span>
          </div>
        </div>
        """
        summary_text = str(item.get("summary", ""))
        body_html = f'<p class="story-summary">{html.escape(summary_text)}</p>' if summary_text else ""
        return headline, meta_html, body_html

    if section == "Talent / Leadership Moves":
        person = str(item.get("person", ""))
        prev_role = str(item.get("previous_role", ""))
        new_role = str(item.get("new_role", ""))
        headline = f"{person} — {new_role}".strip()

        meta_html = f"""
        <div class="meta-strip">
          <div class="meta-group meta-transition">
            <span class="meta-key">Transition</span>
            <div class="transition-flow">
              <span class="meta-chip is-muted">{html.escape(prev_role or "Previous Role Unspecified")}</span>
              <span class="transition-arrow" aria-hidden="true">→</span>
              <span class="meta-chip">{html.escape(new_role or "New Role")}</span>
            </div>
          </div>
        </div>
        """
        summary_text = str(item.get("summary", ""))
        body_html = f'<p class="story-summary">{html.escape(summary_text)}</p>' if summary_text else ""
        return headline, meta_html, body_html

    if section == "Startups Hiring":
        company = str(item.get("company", ""))
        stage = str(item.get("stage", ""))
        headline = f"{company} — {stage}" if stage else company

        roles = [str(r) for r in (item.get("notable_roles") or []) if r]
        roles_chips = (
            "".join(f'<span class="meta-chip">{html.escape(r)}</span>' for r in roles)
            if roles
            else '<span class="meta-chip is-muted">Multiple Roles</span>'
        )
        apply_url = str(item.get("apply_or_source_url", "")).strip()
        apply_html = ""
        if apply_url:
            apply_html = (
                f'<div class="meta-group">'
                f'<span class="meta-key">Careers</span>'
                f'<a class="domain-pill" href="{_safe_href(apply_url)}" title="{html.escape(apply_url, quote=True)}" target="_blank" rel="noopener noreferrer">'
                f'{html.escape(_format_source_label(apply_url))} <span aria-hidden="true">↗</span>'
                f"</a>"
                f"</div>"
            )
        meta_html = f"""
        <div class="meta-strip">
          <div class="meta-group">
            <span class="meta-key">Stage</span>
            <span class="meta-val-mono">{html.escape(stage or "—")}</span>
          </div>
          <div class="meta-group">
            <span class="meta-key">Notable Roles</span>
            <div class="meta-chips">{roles_chips}</div>
          </div>
          {apply_html}
        </div>
        """
        summary_text = str(item.get("summary", ""))
        body_html = f'<p class="story-summary">{html.escape(summary_text)}</p>' if summary_text else ""
        return headline, meta_html, body_html

    # Company Spotlight
    company = str(item.get("company", ""))
    what_they_do = str(item.get("what_they_do", ""))
    why_it_matters = str(item.get("why_it_matters", ""))
    meta_html = ""
    body_html = f"""
    <div class="spotlight-grid">
      <div class="spotlight-block">
        <span class="meta-key">What They Do</span>
        <p class="story-summary">{html.escape(what_they_do)}</p>
      </div>
      <div class="spotlight-block">
        <span class="meta-key">Why It Matters</span>
        <p class="story-summary">{html.escape(why_it_matters)}</p>
      </div>
    </div>
    """
    return company, meta_html, body_html


def _render_item_card(section: str, item: dict[str, Any], card_index: int) -> str:
    needs_review = bool(item.get("needs_review"))
    status_key = "review" if needs_review else "verified"
    status_label = "Needs Review" if needs_review else "Verified"
    card_cls = "story-card is-review" if needs_review else "story-card"

    score = float(item.get("score") or 0.0)
    confidence = float(item.get("confidence") or 0.0)
    breakdown = item.get("score_breakdown") or {}
    published_fmt = _format_published(item.get("published_at"))

    headline, meta_html, body_html = _render_card_headline_and_meta(section, item)

    sources = [str(u) for u in (item.get("source_urls") or []) if u]
    outlets = [str(o) for o in (item.get("outlets") or []) if o]

    pill_items: list[str] = []
    for idx, url in enumerate(sources):
        label = _format_source_label(url)
        outlet_note = f"{outlets[idx]} — {url}" if idx < len(outlets) and outlets[idx] else url
        pill_items.append(
            f'<a class="domain-pill" href="{_safe_href(url)}" title="{html.escape(outlet_note, quote=True)}" target="_blank" rel="noopener noreferrer">'
            f"{html.escape(label)} <span aria-hidden=\"true\">↗</span></a>"
        )
    pills_html = "".join(pill_items) if pill_items else '<span class="muted-note">No provenance URLs</span>'

    notes = [str(n) for n in (item.get("grounding_notes") or []) if n]
    if notes:
        notes_html = "".join(f"<p>{html.escape(n)}</p>" for n in notes)
    else:
        notes_html = "<p>No grounding notes recorded for this item.</p>"

    raw_urls_html = (
        "".join(
            f'<li><a href="{_safe_href(u)}" target="_blank" rel="noopener noreferrer">{html.escape(u)}</a></li>'
            for u in sources
        )
        if sources
        else "<li class=\"muted-note\">No source URLs recorded.</li>"
    )

    score_bars_html = _render_score_bars(confidence, breakdown)
    search_blob = _build_search_blob(section, item)
    drawer_id = f"audit-drawer-{card_index}"

    published_html = (
        f'<span class="eyebrow-sep" aria-hidden="true">·</span><time class="eyebrow-time">{html.escape(published_fmt)}</time>'
        if published_fmt
        else ""
    )

    return f"""
    <article class="{card_cls}" data-section="{html.escape(section, quote=True)}" data-status="{status_key}" data-search="{html.escape(search_blob, quote=True)}">
      <div class="card-top">
        <div class="card-eyebrow">
          <span class="eyebrow-tag">{html.escape(section)}</span>
          {published_html}
        </div>
        <div class="card-signals">
          <span class="status-indicator status-{status_key}">
            <span class="status-dot" aria-hidden="true"></span>
            <span>{status_label}</span>
          </span>
          <span class="score-pill" title="Composite ranking score">{score:.3f}</span>
        </div>
      </div>

      <h3 class="story-title">{html.escape(headline)}</h3>
      {meta_html}
      {body_html}

      <footer class="card-footer">
        <div class="source-pills" aria-label="Provenance sources">
          {pills_html}
        </div>
        <button type="button" class="audit-toggle" aria-expanded="false" aria-controls="{drawer_id}">
          <span>Grounding &amp; Score Audit</span>
          <svg class="chevron" width="12" height="12" viewBox="0 0 12 12" fill="none" aria-hidden="true">
            <path d="M2.5 4.5L6 8L9.5 4.5" stroke="currentColor" stroke-width="1.3" stroke-linecap="round" stroke-linejoin="round"/>
          </svg>
        </button>
      </footer>

      <div class="audit-drawer" id="{drawer_id}" aria-hidden="true">
        <div class="audit-drawer-inner">
          <div class="audit-grid">
            <div class="audit-col">
              <div class="audit-heading">Grounding Verification</div>
              <div class="grounding-callout">
                {notes_html}
              </div>
              <div class="audit-heading audit-heading-urls">Exact Source URLs</div>
              <ul class="raw-url-list">
                {raw_urls_html}
              </ul>
            </div>
            <div class="audit-col">
              <div class="audit-heading">Confidence &amp; Score Breakdown</div>
              <div class="audit-bars">
                {score_bars_html}
              </div>
            </div>
          </div>
        </div>
      </div>
    </article>
    """


def _render_edition_body(edition: Optional[DigestEdition]) -> tuple[str, str]:
    if edition is None:
        edition_pill = '<span class="edition-pill is-empty">NO EDITION</span>'
        body_html = """
        <section class="empty-edition">
          <p class="eyebrow-tag">Standby</p>
          <h2 class="empty-title">No Edition Published Yet</h2>
          <p class="empty-copy">
            Trigger <code>POST /editions/generate?offline=false</code> or run a live digest directly from the masthead to compile the first provenance-anchored edition.
          </p>
          <div class="empty-actions">
            <button type="button" class="btn-primary js-run-digest" data-offline="false">
              <span class="spinner" aria-hidden="true"></span>
              <span class="btn-label">Run Live Digest</span>
            </button>
            <button type="button" class="btn-secondary js-run-digest" data-offline="true">
              <span class="spinner" aria-hidden="true"></span>
              <span class="btn-label">Offline Demo</span>
            </button>
          </div>
        </section>
        """
        return edition_pill, body_html

    stats = edition.stats
    edition_id_esc = html.escape(edition.edition_id)
    edition_pill = (
        f'<button type="button" class="edition-pill" id="copy-edition-btn" '
        f'data-edition-id="{html.escape(edition.edition_id, quote=True)}" '
        f'title="Click to copy edition ID">'
        f'<span class="edition-pill-text">{edition_id_esc}</span>'
        f'<span class="edition-copy-tag" aria-live="polite">Copy</span>'
        f"</button>"
    )

    sections_map = edition.sections or {}
    total_items = sum(len(sections_map.get(sec) or []) for sec in SECTION_ORDER)
    tabs_html: list[str] = [
        f'<button type="button" class="sec-tab is-active" data-section-tab="all">'
        f'<span>All Stories</span><span class="tab-count" data-count-for="all">{total_items}</span>'
        f"</button>"
    ]

    sections_html: list[str] = []
    card_index = 0
    for sec in SECTION_ORDER:
        items = sections_map.get(sec) or []
        tabs_html.append(
            f'<button type="button" class="sec-tab" data-section-tab="{html.escape(sec, quote=True)}">'
            f'<span>{html.escape(sec)}</span><span class="tab-count" data-count-for="{html.escape(sec, quote=True)}">{len(items)}</span>'
            f"</button>"
        )
        if items:
            cards_rendered = "\n".join(
                _render_item_card(sec, it, (card_index := card_index + 1)) for it in items
            )
        else:
            cards_rendered = '<p class="section-empty-note">No stories published in this section.</p>'

        sections_html.append(
            f"""
            <section class="digest-section" data-section-group="{html.escape(sec, quote=True)}">
              <div class="section-header">
                <h2>{html.escape(sec)}</h2>
                <span class="section-count" data-section-group-count="{html.escape(sec, quote=True)}">{len(items)}</span>
              </div>
              <div class="section-cards">
                {cards_rendered}
              </div>
            </section>
            """
        )

    review_cell_cls = "ledger-val is-review" if stats.items_flagged_review > 0 else "ledger-val"
    mode_label = f"{stats.mode} · {stats.provider}"

    if stats.mode == "offline":
        mode_notice_html = """
    <div class="mode-banner is-offline" role="status">
      <span class="mode-dot" aria-hidden="true"></span>
      <span>Viewing deterministic offline test fixtures (synthetic companies &amp; URLs for zero-key evaluation). Click 'Run Live Digest' to ingest real current news.</span>
    </div>
        """
    else:
        mode_notice_html = """
    <div class="mode-status-row" role="status">
      <span class="mode-pill is-live">
        <span class="mode-dot" aria-hidden="true"></span>
        <span>Live Web Edition — Verified Source URLs</span>
      </span>
    </div>
        """

    body_html = f"""
    <section class="telemetry-ledger" aria-label="Edition telemetry ledger">
      <div class="ledger-cell ledger-cell-id">
        <span class="ledger-label">Edition ID</span>
        <span class="ledger-val ledger-id">{edition_id_esc}</span>
      </div>
      <div class="ledger-cell">
        <span class="ledger-label">Mode</span>
        <span class="ledger-val">{html.escape(mode_label)}</span>
      </div>
      <div class="ledger-cell">
        <span class="ledger-label">Fetched</span>
        <span class="ledger-val">{stats.items_fetched}</span>
      </div>
      <div class="ledger-cell">
        <span class="ledger-label">Duplicates Merged</span>
        <span class="ledger-val">{stats.duplicates_merged}</span>
      </div>
      <div class="ledger-cell">
        <span class="ledger-label">Published</span>
        <span class="ledger-val">{stats.items_published}</span>
      </div>
      <div class="ledger-cell">
        <span class="ledger-label">Flagged for Review</span>
        <span class="{review_cell_cls}">{stats.items_flagged_review}</span>
      </div>
    </section>

    {mode_notice_html}

    <div class="filter-bar" id="filter-bar">
      <div class="filter-tabs" role="tablist" aria-label="Digest sections">
        {"".join(tabs_html)}
      </div>
      <div class="filter-controls">
        <div class="search-wrap">
          <svg class="search-icon" width="14" height="14" viewBox="0 0 16 16" fill="none" aria-hidden="true">
            <circle cx="7" cy="7" r="4.75" stroke="currentColor" stroke-width="1.3"/>
            <path d="M10.5 10.5L13.75 13.75" stroke="currentColor" stroke-width="1.3" stroke-linecap="round"/>
          </svg>
          <input
            type="search"
            id="story-search"
            class="search-input"
            placeholder="Filter companies, investors, roles...  /"
            aria-label="Filter stories"
            autocomplete="off"
            spellcheck="false"
          />
          <button type="button" id="clear-search-btn" class="search-clear" aria-label="Clear search" hidden>&times;</button>
        </div>
        <div class="status-segmented" role="group" aria-label="Filter by verification status">
          <button type="button" class="seg-btn is-active" data-status-filter="all">All</button>
          <button type="button" class="seg-btn" data-status-filter="verified">Verified</button>
          <button type="button" class="seg-btn" data-status-filter="review">Needs Review</button>
        </div>
      </div>
    </div>

    <div id="digest-feed">
      {"".join(sections_html)}
    </div>

    <section class="empty-filter" id="empty-filter" hidden>
      <p class="empty-filter-title">No stories match your filter</p>
      <p class="empty-filter-sub">Adjust your section, verification status, or search query.</p>
      <button type="button" class="btn-secondary" id="reset-filters-btn">Reset</button>
    </section>
    """
    return edition_pill, body_html


def render_reader_html(edition: Optional[DigestEdition]) -> str:
    """Render the high-craft editorial intelligence broadsheet HTML for GET /."""
    edition_pill, body_html = _render_edition_body(edition)

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>SignalLedger — Startup Intelligence Terminal</title>
  <link rel="icon" href="/favicon.ico" type="image/svg+xml" />
  <link rel="preconnect" href="https://fonts.googleapis.com" />
  <link rel="preconnect" href="https://fonts.gstatic.com" crossorigin />
  <link href="https://fonts.googleapis.com/css2?family=Instrument+Serif:ital@0;1&family=Inter:wght@400;500;600&family=JetBrains+Mono:wght@400;500&display=swap" rel="stylesheet" />
  <script>
    (function () {{
      try {{
        var saved = localStorage.getItem("sl-theme");
        if (saved === "light") {{
          document.documentElement.setAttribute("data-theme", "light");
        }}
      }} catch (e) {{}}
    }})();
  </script>
  <style>
    :root {{
      --bg-canvas: #0B0B0C;
      --bg-surface: #121214;
      --bg-elevated: #18181B;
      --border-hairline: #26262A;
      --border-hover: #3A3A42;
      --ink-primary: #F2F2F0;
      --ink-secondary: #A1A1AA;
      --ink-muted: #71717A;
      --accent-verified: #22C55E;
      --accent-review: #D97706;
      --accent-editorial: #E5E5E0;
      --accent-editorial-ink: #0B0B0C;
      --masthead-bg: rgba(11, 11, 12, 0.92);
      --filter-bg: rgba(11, 11, 12, 0.94);
      --masthead-h: 57px;
      --font-serif: 'Instrument Serif', Georgia, serif;
      --font-sans: 'Inter', system-ui, -apple-system, sans-serif;
      --font-mono: 'JetBrains Mono', ui-monospace, SFMono-Regular, monospace;
    }}

    [data-theme="light"] {{
      --bg-canvas: #FAF8F5;
      --bg-surface: #FFFFFF;
      --bg-elevated: #F3F0EA;
      --border-hairline: #E5E0D8;
      --border-hover: #CFC8BC;
      --ink-primary: #141413;
      --ink-secondary: #52524E;
      --ink-muted: #787670;
      --accent-verified: #15803D;
      --accent-review: #B45309;
      --accent-editorial: #141413;
      --accent-editorial-ink: #FAF8F5;
      --masthead-bg: rgba(250, 248, 245, 0.92);
      --filter-bg: rgba(250, 248, 245, 0.95);
    }}

    *, *::before, *::after {{
      box-sizing: border-box;
    }}

    html {{
      background: var(--bg-canvas);
      color: var(--ink-primary);
      -webkit-font-smoothing: antialiased;
      -moz-osx-font-smoothing: grayscale;
    }}

    body {{
      margin: 0;
      background: var(--bg-canvas);
      color: var(--ink-primary);
      font-family: var(--font-sans);
      font-size: 14.5px;
      line-height: 1.6;
      min-height: 100vh;
    }}

    a {{
      color: inherit;
    }}

    button, input {{
      font: inherit;
      color: inherit;
    }}

    /* Sticky Masthead */
    .masthead {{
      position: sticky;
      top: 0;
      z-index: 50;
      background: var(--masthead-bg);
      backdrop-filter: blur(10px);
      -webkit-backdrop-filter: blur(10px);
      border-bottom: 1px solid var(--border-hairline);
    }}

    .masthead-inner {{
      max-width: 980px;
      margin: 0 auto;
      padding: 11px 20px;
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 12px;
      flex-wrap: wrap;
    }}

    .masthead-left {{
      display: flex;
      align-items: center;
      gap: 12px;
      min-width: 0;
      flex-wrap: wrap;
    }}

    .wordmark-group {{
      display: inline-flex;
      align-items: center;
      gap: 8px;
      text-decoration: none;
    }}

    .wordmark {{
      font-family: var(--font-serif);
      font-size: 1.625rem;
      font-weight: 400;
      line-height: 1;
      letter-spacing: -0.02em;
      color: var(--ink-primary);
    }}

    .pulse-dot {{
      width: 6px;
      height: 6px;
      border-radius: 50%;
      background: var(--accent-verified);
      flex-shrink: 0;
      animation: pulse-subtle 2.8s ease-in-out infinite;
    }}

    @keyframes pulse-subtle {{
      0%, 100% {{ opacity: 1; }}
      50% {{ opacity: 0.35; }}
    }}

    .edition-pill {{
      display: inline-flex;
      align-items: center;
      gap: 8px;
      padding: 4px 9px;
      border: 1px solid var(--border-hairline);
      background: var(--bg-surface);
      border-radius: 4px;
      font-family: var(--font-mono);
      font-size: 11.5px;
      font-variant-numeric: tabular-nums;
      color: var(--ink-secondary);
      white-space: nowrap;
      cursor: pointer;
      transition: border-color 150ms ease, color 150ms ease;
    }}

    .edition-pill:hover {{
      border-color: var(--border-hover);
      color: var(--ink-primary);
    }}

    .edition-pill.is-empty {{
      cursor: default;
      color: var(--ink-muted);
    }}

    .edition-copy-tag {{
      font-size: 10px;
      text-transform: uppercase;
      letter-spacing: 0.06em;
      color: var(--ink-muted);
      padding-left: 6px;
      border-left: 1px solid var(--border-hairline);
    }}

    .edition-pill.is-copied .edition-copy-tag {{
      color: var(--accent-verified);
    }}

    .masthead-right {{
      display: flex;
      align-items: center;
      gap: 6px;
      flex-wrap: wrap;
    }}

    .btn-hairline {{
      display: inline-flex;
      align-items: center;
      gap: 6px;
      padding: 5px 10px;
      border: 1px solid var(--border-hairline);
      background: var(--bg-surface);
      border-radius: 4px;
      font-size: 12.5px;
      font-weight: 500;
      color: var(--ink-secondary);
      cursor: pointer;
      transition: border-color 150ms ease, color 150ms ease, background 150ms ease;
    }}

    .btn-hairline:hover {{
      border-color: var(--border-hover);
      color: var(--ink-primary);
    }}

    .btn-hairline:disabled {{
      opacity: 0.55;
      cursor: not-allowed;
    }}

    .btn-primary {{
      display: inline-flex;
      align-items: center;
      gap: 7px;
      padding: 5px 11px;
      border: 1px solid var(--accent-editorial);
      background: var(--accent-editorial);
      color: var(--accent-editorial-ink);
      border-radius: 4px;
      font-size: 12.5px;
      font-weight: 500;
      cursor: pointer;
      transition: opacity 150ms ease;
    }}

    .btn-primary:hover {{
      opacity: 0.88;
    }}

    .btn-primary:disabled {{
      opacity: 0.6;
      cursor: not-allowed;
    }}

    .btn-secondary {{
      display: inline-flex;
      align-items: center;
      padding: 6px 14px;
      border: 1px solid var(--border-hairline);
      background: var(--bg-surface);
      color: var(--ink-primary);
      border-radius: 4px;
      font-size: 13px;
      font-weight: 500;
      cursor: pointer;
      transition: border-color 150ms ease;
    }}

    .btn-secondary:hover {{
      border-color: var(--border-hover);
    }}

    .spinner {{
      width: 12px;
      height: 12px;
      border: 1.5px solid currentColor;
      border-right-color: transparent;
      border-radius: 50%;
      animation: spin 0.7s linear infinite;
      display: none;
    }}

    .is-loading .spinner {{
      display: inline-block;
    }}

    @keyframes spin {{
      to {{ transform: rotate(360deg); }}
    }}

    .utility-links {{
      display: inline-flex;
      align-items: center;
      gap: 2px;
      margin-left: 4px;
      padding-left: 8px;
      border-left: 1px solid var(--border-hairline);
    }}

    .utility-link {{
      padding: 4px 7px;
      font-size: 12px;
      color: var(--ink-muted);
      text-decoration: none;
      border-radius: 4px;
      transition: color 150ms ease, background 150ms ease;
      white-space: nowrap;
    }}

    .utility-link:hover {{
      color: var(--ink-primary);
      background: var(--bg-elevated);
    }}

    /* Main Column */
    .reader-main {{
      max-width: 980px;
      margin: 0 auto;
      padding: 20px 20px 72px;
    }}

    /* Telemetry Ledger */
    .telemetry-ledger {{
      display: flex;
      flex-wrap: wrap;
      align-items: stretch;
      border: 1px solid var(--border-hairline);
      background: var(--bg-surface);
      border-radius: 6px;
      margin-bottom: 16px;
      overflow: hidden;
    }}

    .ledger-cell {{
      flex: 1 1 115px;
      padding: 10px 14px;
      display: flex;
      flex-direction: column;
      gap: 3px;
      border-right: 1px solid var(--border-hairline);
      border-bottom: 1px solid var(--border-hairline);
      margin-bottom: -1px;
      min-width: 0;
    }}

    .ledger-cell:last-child {{
      border-right: none;
    }}

    .ledger-cell-id {{
      flex: 1.9 1 225px;
    }}

    .ledger-label {{
      font-size: 10.5px;
      font-weight: 500;
      text-transform: uppercase;
      letter-spacing: 0.06em;
      color: var(--ink-muted);
      white-space: nowrap;
    }}

    .ledger-val {{
      font-family: var(--font-mono);
      font-size: 13px;
      font-weight: 500;
      font-variant-numeric: tabular-nums;
      color: var(--ink-primary);
    }}

    .ledger-id {{
      white-space: nowrap;
    }}

    .ledger-val.is-review {{
      color: var(--accent-review);
    }}

    /* Mode Status Banner & Pill */
    .mode-banner {{
      display: flex;
      align-items: center;
      gap: 9px;
      padding: 9px 14px;
      border-radius: 6px;
      font-size: 12.5px;
      line-height: 1.45;
      margin-bottom: 14px;
      border: 1px solid rgba(217, 119, 6, 0.35);
      background: rgba(217, 119, 6, 0.08);
      color: #FBBF24;
    }}

    [data-theme="light"] .mode-banner {{
      border-color: rgba(180, 83, 9, 0.3);
      background: rgba(217, 119, 6, 0.08);
      color: #92400E;
    }}

    .mode-status-row {{
      display: flex;
      align-items: center;
      margin-bottom: 14px;
    }}

    .mode-pill {{
      display: inline-flex;
      align-items: center;
      gap: 7px;
      padding: 4px 11px;
      border-radius: 999px;
      font-size: 12px;
      font-weight: 500;
      border: 1px solid rgba(34, 197, 94, 0.35);
      background: rgba(34, 197, 94, 0.09);
      color: #4ADE80;
    }}

    [data-theme="light"] .mode-pill {{
      border-color: rgba(21, 128, 61, 0.3);
      background: rgba(21, 128, 61, 0.08);
      color: #15803D;
    }}

    .mode-dot {{
      width: 6px;
      height: 6px;
      border-radius: 50%;
      flex-shrink: 0;
      background: currentColor;
    }}

    .empty-actions {{
      display: inline-flex;
      align-items: center;
      gap: 8px;
      flex-wrap: wrap;
      justify-content: center;
    }}

    /* Sticky Filter Bar */
    .filter-bar {{
      position: sticky;
      top: var(--masthead-h);
      z-index: 40;
      background: var(--filter-bg);
      backdrop-filter: blur(10px);
      -webkit-backdrop-filter: blur(10px);
      border-bottom: 1px solid var(--border-hairline);
      padding: 10px 0 12px;
      margin-bottom: 24px;
      display: flex;
      flex-direction: column;
      gap: 10px;
    }}

    .filter-tabs {{
      display: flex;
      align-items: center;
      gap: 6px;
      overflow-x: auto;
      scrollbar-width: none;
      padding-bottom: 2px;
    }}

    .filter-tabs::-webkit-scrollbar {{
      display: none;
    }}

    .sec-tab {{
      display: inline-flex;
      align-items: center;
      gap: 7px;
      padding: 5px 10px;
      border: 1px solid transparent;
      background: transparent;
      border-radius: 4px;
      font-size: 12.5px;
      font-weight: 500;
      color: var(--ink-secondary);
      white-space: nowrap;
      cursor: pointer;
      transition: border-color 150ms ease, color 150ms ease, background 150ms ease;
    }}

    .sec-tab:hover {{
      color: var(--ink-primary);
      background: var(--bg-elevated);
    }}

    .sec-tab.is-active {{
      background: var(--bg-surface);
      border-color: var(--border-hover);
      color: var(--ink-primary);
    }}

    .tab-count {{
      font-family: var(--font-mono);
      font-size: 11px;
      font-variant-numeric: tabular-nums;
      color: var(--ink-muted);
    }}

    .sec-tab.is-active .tab-count {{
      color: var(--ink-secondary);
    }}

    .filter-controls {{
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 10px;
      flex-wrap: wrap;
    }}

    .search-wrap {{
      position: relative;
      flex: 1 1 280px;
      display: flex;
      align-items: center;
    }}

    .search-icon {{
      position: absolute;
      left: 10px;
      color: var(--ink-muted);
      pointer-events: none;
    }}

    .search-input {{
      width: 100%;
      padding: 6px 28px 6px 32px;
      border: 1px solid var(--border-hairline);
      background: var(--bg-surface);
      border-radius: 4px;
      font-size: 13px;
      color: var(--ink-primary);
      outline: none;
      transition: border-color 150ms ease;
    }}

    .search-input::placeholder {{
      color: var(--ink-muted);
    }}

    .search-input:focus {{
      border-color: var(--border-hover);
    }}

    .search-input::-webkit-search-cancel-button {{
      -webkit-appearance: none;
    }}

    .search-clear {{
      position: absolute;
      right: 6px;
      border: none;
      background: transparent;
      color: var(--ink-muted);
      cursor: pointer;
      padding: 2px 6px;
      font-size: 15px;
      line-height: 1;
    }}

    .search-clear:hover {{
      color: var(--ink-primary);
    }}

    .status-segmented {{
      display: inline-flex;
      border: 1px solid var(--border-hairline);
      background: var(--bg-surface);
      border-radius: 4px;
      padding: 2px;
      gap: 2px;
    }}

    .seg-btn {{
      border: none;
      background: transparent;
      padding: 4px 10px;
      font-size: 12px;
      font-weight: 500;
      color: var(--ink-secondary);
      border-radius: 3px;
      cursor: pointer;
      white-space: nowrap;
      transition: background 150ms ease, color 150ms ease;
    }}

    .seg-btn:hover {{
      color: var(--ink-primary);
    }}

    .seg-btn.is-active {{
      background: var(--accent-editorial);
      color: var(--accent-editorial-ink);
    }}

    /* Sections & Story Cards */
    .digest-section {{
      margin-bottom: 34px;
    }}

    .digest-section[hidden] {{
      display: none;
    }}

    .section-header {{
      display: flex;
      align-items: baseline;
      justify-content: space-between;
      border-bottom: 1px solid var(--border-hairline);
      padding-bottom: 8px;
      margin-bottom: 14px;
    }}

    .section-header h2 {{
      margin: 0;
      font-family: var(--font-serif);
      font-size: 1.5rem;
      font-weight: 400;
      letter-spacing: -0.015em;
      color: var(--ink-primary);
    }}

    .section-count {{
      font-family: var(--font-mono);
      font-size: 12px;
      font-variant-numeric: tabular-nums;
      color: var(--ink-muted);
    }}

    .section-cards {{
      display: flex;
      flex-direction: column;
      gap: 12px;
    }}

    .section-empty-note {{
      margin: 4px 0 0;
      font-size: 13.5px;
      color: var(--ink-muted);
    }}

    .story-card {{
      background: var(--bg-surface);
      border: 1px solid var(--border-hairline);
      border-radius: 6px;
      padding: 18px 20px 15px;
      transition: border-color 150ms ease;
    }}

    .story-card:hover {{
      border-color: var(--border-hover);
    }}

    .story-card.is-review {{
      border-left: 2px solid var(--accent-review);
    }}

    .story-card[hidden] {{
      display: none;
    }}

    .card-top {{
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 12px;
      margin-bottom: 8px;
      flex-wrap: wrap;
    }}

    .card-eyebrow {{
      display: inline-flex;
      align-items: center;
      gap: 7px;
      flex-wrap: wrap;
    }}

    .eyebrow-tag {{
      font-size: 11px;
      font-weight: 600;
      text-transform: uppercase;
      letter-spacing: 0.08em;
      color: var(--ink-muted);
    }}

    .eyebrow-sep {{
      color: var(--ink-muted);
      font-size: 11px;
    }}

    .eyebrow-time {{
      font-family: var(--font-mono);
      font-size: 11px;
      font-variant-numeric: tabular-nums;
      color: var(--ink-muted);
    }}

    .card-signals {{
      display: inline-flex;
      align-items: center;
      gap: 10px;
    }}

    .status-indicator {{
      display: inline-flex;
      align-items: center;
      gap: 6px;
      font-size: 12px;
      font-weight: 500;
      color: var(--ink-secondary);
    }}

    .status-dot {{
      width: 6px;
      height: 6px;
      border-radius: 50%;
      flex-shrink: 0;
    }}

    .status-verified .status-dot {{
      background: var(--accent-verified);
    }}

    .status-review .status-dot {{
      background: var(--accent-review);
    }}

    .status-review {{
      color: var(--accent-review);
    }}

    .score-pill {{
      font-family: var(--font-mono);
      font-size: 11.5px;
      font-weight: 500;
      font-variant-numeric: tabular-nums;
      padding: 2px 7px;
      border: 1px solid var(--border-hairline);
      background: var(--bg-elevated);
      border-radius: 4px;
      color: var(--ink-primary);
    }}

    .story-title {{
      margin: 0 0 10px;
      font-family: var(--font-serif);
      font-size: 1.65rem;
      font-weight: 400;
      line-height: 1.18;
      letter-spacing: -0.015em;
      color: var(--ink-primary);
    }}

    /* Structured Metadata Strip */
    .meta-strip {{
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      gap: 10px 20px;
      padding: 9px 12px;
      margin-bottom: 12px;
      border: 1px solid var(--border-hairline);
      background: var(--bg-elevated);
      border-radius: 4px;
    }}

    .meta-group {{
      display: inline-flex;
      align-items: center;
      gap: 8px;
      flex-wrap: wrap;
    }}

    .meta-key {{
      font-size: 11px;
      font-weight: 500;
      text-transform: uppercase;
      letter-spacing: 0.06em;
      color: var(--ink-muted);
    }}

    .meta-chips {{
      display: inline-flex;
      align-items: center;
      gap: 5px;
      flex-wrap: wrap;
    }}

    .meta-chip {{
      font-size: 12px;
      font-weight: 500;
      padding: 1px 7px;
      border: 1px solid var(--border-hairline);
      background: var(--bg-surface);
      border-radius: 3px;
      color: var(--ink-primary);
    }}

    .meta-chip.is-muted {{
      color: var(--ink-secondary);
    }}

    .meta-val-mono {{
      font-family: var(--font-mono);
      font-size: 12.5px;
      font-variant-numeric: tabular-nums;
      color: var(--ink-primary);
    }}

    .transition-flow {{
      display: inline-flex;
      align-items: center;
      gap: 7px;
      flex-wrap: wrap;
    }}

    .transition-arrow {{
      font-family: var(--font-mono);
      font-size: 12px;
      color: var(--ink-muted);
    }}

    .story-summary {{
      margin: 0;
      font-size: 14.5px;
      line-height: 1.62;
      color: var(--ink-secondary);
    }}

    .spotlight-grid {{
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(260px, 1fr));
      gap: 14px;
      margin-top: 2px;
    }}

    .spotlight-block {{
      display: flex;
      flex-direction: column;
      gap: 4px;
    }}

    /* Provenance Footer */
    .card-footer {{
      margin-top: 14px;
      padding-top: 12px;
      border-top: 1px solid var(--border-hairline);
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 10px;
      flex-wrap: wrap;
    }}

    .source-pills {{
      display: flex;
      align-items: center;
      gap: 6px;
      flex-wrap: wrap;
    }}

    .domain-pill {{
      display: inline-flex;
      align-items: center;
      gap: 4px;
      padding: 3px 8px;
      border: 1px solid var(--border-hairline);
      background: var(--bg-elevated);
      border-radius: 4px;
      font-size: 12px;
      font-weight: 500;
      color: var(--ink-secondary);
      text-decoration: none;
      transition: border-color 150ms ease, color 150ms ease;
    }}

    .domain-pill:hover {{
      border-color: var(--border-hover);
      color: var(--ink-primary);
    }}

    .muted-note {{
      font-size: 12px;
      color: var(--ink-muted);
    }}

    .audit-toggle {{
      display: inline-flex;
      align-items: center;
      gap: 6px;
      padding: 4px 9px;
      border: 1px solid var(--border-hairline);
      background: transparent;
      border-radius: 4px;
      font-size: 12px;
      font-weight: 500;
      color: var(--ink-secondary);
      cursor: pointer;
      transition: border-color 150ms ease, color 150ms ease;
    }}

    .audit-toggle:hover {{
      border-color: var(--border-hover);
      color: var(--ink-primary);
    }}

    .audit-toggle .chevron {{
      transition: transform 180ms ease;
    }}

    .audit-toggle[aria-expanded="true"] .chevron {{
      transform: rotate(180deg);
    }}

    /* Grounding & Score Audit Drawer */
    .audit-drawer {{
      display: grid;
      grid-template-rows: 0fr;
      transition: grid-template-rows 220ms ease;
    }}

    .audit-drawer.is-open {{
      grid-template-rows: 1fr;
    }}

    .audit-drawer-inner {{
      overflow: hidden;
    }}

    .audit-grid {{
      margin-top: 12px;
      padding-top: 12px;
      border-top: 1px dashed var(--border-hairline);
      display: grid;
      grid-template-columns: 1.35fr 1fr;
      gap: 18px;
    }}

    .audit-heading {{
      font-size: 10.5px;
      font-weight: 600;
      text-transform: uppercase;
      letter-spacing: 0.07em;
      color: var(--ink-muted);
      margin-bottom: 6px;
    }}

    .audit-heading-urls {{
      margin-top: 12px;
    }}

    .grounding-callout {{
      border-left: 2px solid var(--border-hover);
      padding: 6px 10px;
      background: var(--bg-elevated);
      font-family: var(--font-mono);
      font-size: 12px;
      line-height: 1.55;
      color: var(--ink-secondary);
    }}

    .grounding-callout p {{
      margin: 0;
    }}

    .grounding-callout p + p {{
      margin-top: 4px;
    }}

    .raw-url-list {{
      margin: 0;
      padding: 0;
      list-style: none;
      display: flex;
      flex-direction: column;
      gap: 4px;
    }}

    .raw-url-list a {{
      font-family: var(--font-mono);
      font-size: 11.5px;
      color: var(--ink-secondary);
      text-decoration: none;
      word-break: break-all;
    }}

    .raw-url-list a:hover {{
      color: var(--ink-primary);
      text-decoration: underline;
    }}

    .audit-bars {{
      display: flex;
      flex-direction: column;
      gap: 7px;
    }}

    .audit-bar-row {{
      display: grid;
      grid-template-columns: 98px 1fr 48px;
      align-items: center;
      gap: 8px;
    }}

    .audit-bar-label {{
      font-size: 11.5px;
      color: var(--ink-secondary);
    }}

    .audit-bar-track {{
      height: 5px;
      background: var(--bg-elevated);
      border: 1px solid var(--border-hairline);
      border-radius: 2px;
      overflow: hidden;
    }}

    .audit-bar-fill {{
      display: block;
      height: 100%;
      background: var(--ink-primary);
      border-radius: 1px;
    }}

    .audit-bar-fill.is-penalty {{
      background: var(--accent-review);
    }}

    .audit-bar-val {{
      font-family: var(--font-mono);
      font-size: 11.5px;
      font-variant-numeric: tabular-nums;
      text-align: right;
      color: var(--ink-secondary);
    }}

    /* Empty States & Toast */
    .empty-edition, .empty-filter {{
      border: 1px solid var(--border-hairline);
      background: var(--bg-surface);
      border-radius: 6px;
      padding: 40px 24px;
      text-align: center;
      margin-top: 16px;
    }}

    .empty-title, .empty-filter-title {{
      margin: 8px 0 6px;
      font-family: var(--font-serif);
      font-size: 1.65rem;
      font-weight: 400;
      color: var(--ink-primary);
    }}

    .empty-copy, .empty-filter-sub {{
      margin: 0 auto 18px;
      max-width: 480px;
      font-size: 13.5px;
      color: var(--ink-secondary);
    }}

    .empty-copy code {{
      font-family: var(--font-mono);
      font-size: 12px;
      padding: 1px 5px;
      border: 1px solid var(--border-hairline);
      background: var(--bg-elevated);
      border-radius: 3px;
    }}

    .toast {{
      position: fixed;
      right: 20px;
      bottom: 20px;
      z-index: 80;
      padding: 9px 14px;
      border: 1px solid var(--border-hover);
      background: var(--bg-elevated);
      color: var(--ink-primary);
      border-radius: 5px;
      font-size: 12.5px;
      font-family: var(--font-sans);
      opacity: 0;
      transform: translateY(6px);
      pointer-events: none;
      transition: opacity 160ms ease, transform 160ms ease;
    }}

    .toast.is-visible {{
      opacity: 1;
      transform: translateY(0);
    }}

    @media (max-width: 760px) {{
      .masthead-inner {{
        padding: 10px 14px;
      }}
      .utility-links {{
        margin-left: 0;
        padding-left: 0;
        border-left: none;
        width: 100%;
        padding-top: 4px;
        border-top: 1px solid var(--border-hairline);
      }}
      .reader-main {{
        padding: 16px 14px 56px;
      }}
      .story-card {{
        padding: 15px 15px 13px;
      }}
      .story-title {{
        font-size: 1.45rem;
      }}
      .audit-grid {{
        grid-template-columns: 1fr;
      }}
    }}
  </style>
</head>
<body>
  <header class="masthead" id="masthead">
    <div class="masthead-inner">
      <div class="masthead-left">
        <a class="wordmark-group" href="/">
          <span class="wordmark">SignalLedger</span>
          <span class="pulse-dot" aria-hidden="true" title="Edition reader active"></span>
        </a>
        {edition_pill}
      </div>
      <div class="masthead-right">
        <button type="button" class="btn-hairline" id="theme-toggle-btn" title="Toggle theme (T)">
          <span id="theme-toggle-label">Light</span>
        </button>
        <button type="button" class="btn-hairline js-run-digest" id="run-offline-btn" data-offline="true" title="Run deterministic offline fixtures">
          <span class="spinner" aria-hidden="true"></span>
          <span class="btn-label">Offline Demo</span>
        </button>
        <button type="button" class="btn-primary js-run-digest" id="run-digest-btn" data-offline="false" title="Ingest real current startup &amp; venture news">
          <span class="spinner" aria-hidden="true"></span>
          <span class="btn-label">Run Live Digest</span>
        </button>
        <nav class="utility-links" aria-label="API and export endpoints">
          <a class="utility-link" href="/docs">API Docs</a>
          <a class="utility-link" href="/editions/latest">JSON</a>
          <a class="utility-link" href="/editions/latest/markdown">Markdown</a>
          <a class="utility-link" href="/health">Health</a>
        </nav>
      </div>
    </div>
  </header>

  <main class="reader-main">
    {body_html}
  </main>

  <div class="toast" id="sl-toast" role="status" aria-live="polite"></div>

  <script>
    (function () {{
      var root = document.documentElement;
      var masthead = document.getElementById("masthead");
      var themeBtn = document.getElementById("theme-toggle-btn");
      var themeLabel = document.getElementById("theme-toggle-label");
      var copyBtn = document.getElementById("copy-edition-btn");
      var toastEl = document.getElementById("sl-toast");
      var toastTimer = null;

      function syncStickyOffset() {{
        if (!masthead) return;
        root.style.setProperty("--masthead-h", masthead.offsetHeight + "px");
      }}
      syncStickyOffset();
      window.addEventListener("resize", syncStickyOffset);

      function showToast(msg) {{
        if (!toastEl) return;
        toastEl.textContent = msg;
        toastEl.classList.add("is-visible");
        clearTimeout(toastTimer);
        toastTimer = setTimeout(function () {{
          toastEl.classList.remove("is-visible");
        }}, 2800);
      }}

      function updateThemeLabel() {{
        if (!themeLabel) return;
        var isLight = root.getAttribute("data-theme") === "light";
        themeLabel.textContent = isLight ? "Obsidian" : "Light";
      }}

      function toggleTheme() {{
        var isLight = root.getAttribute("data-theme") === "light";
        if (isLight) {{
          root.removeAttribute("data-theme");
          try {{ localStorage.setItem("sl-theme", "obsidian"); }} catch (e) {{}}
        }} else {{
          root.setAttribute("data-theme", "light");
          try {{ localStorage.setItem("sl-theme", "light"); }} catch (e) {{}}
        }}
        updateThemeLabel();
      }}

      updateThemeLabel();
      if (themeBtn) {{
        themeBtn.addEventListener("click", toggleTheme);
      }}

      if (copyBtn) {{
        copyBtn.addEventListener("click", function () {{
          var edId = copyBtn.getAttribute("data-edition-id") || "";
          if (!edId) return;
          var tag = copyBtn.querySelector(".edition-copy-tag");
          function markCopied() {{
            copyBtn.classList.add("is-copied");
            if (tag) tag.textContent = "Copied";
            setTimeout(function () {{
              copyBtn.classList.remove("is-copied");
              if (tag) tag.textContent = "Copy";
            }}, 1500);
          }}
          if (navigator.clipboard && navigator.clipboard.writeText) {{
            navigator.clipboard.writeText(edId).then(markCopied).catch(function () {{
              showToast("Edition ID: " + edId);
            }});
          }} else {{
            showToast("Edition ID: " + edId);
          }}
        }});
      }}

      var runButtons = document.querySelectorAll(".js-run-digest");
      runButtons.forEach(function (btn) {{
        btn.addEventListener("click", function () {{
          var isOffline = btn.getAttribute("data-offline") === "true";
          runButtons.forEach(function (b) {{
            b.disabled = true;
          }});
          btn.classList.add("is-loading");
          showToast(isOffline ? "Running offline demo pipeline..." : "Running live web digest pipeline...");
          var endpoint = isOffline ? "/editions/generate?offline=true" : "/editions/generate?offline=false";
          fetch(endpoint, {{ method: "POST" }})
            .then(function (res) {{
              if (!res.ok) {{
                return res.json().catch(function () {{ return {{}}; }}).then(function (errBody) {{
                  throw new Error((errBody && errBody.detail) || ("HTTP " + res.status));
                }});
              }}
              return res.json();
            }})
            .then(function (data) {{
              var edId = (data && data.edition && data.edition.edition_id) || "";
              showToast(edId ? "Compiled " + edId + " — reloading" : "Digest updated — reloading");
              setTimeout(function () {{
                window.location.reload();
              }}, 550);
            }})
            .catch(function (err) {{
              runButtons.forEach(function (b) {{
                b.disabled = false;
                b.classList.remove("is-loading");
              }});
              showToast("Digest failed: " + (err && err.message ? err.message : "unknown error"));
            }});
        }});
      }});

      // Grounding & Score Audit Drawers
      document.querySelectorAll(".audit-toggle").forEach(function (btn) {{
        btn.addEventListener("click", function () {{
          var id = btn.getAttribute("aria-controls");
          var drawer = id ? document.getElementById(id) : null;
          if (!drawer) return;
          var expanded = btn.getAttribute("aria-expanded") === "true";
          btn.setAttribute("aria-expanded", expanded ? "false" : "true");
          drawer.classList.toggle("is-open", !expanded);
          drawer.setAttribute("aria-hidden", expanded ? "true" : "false");
        }});
      }});

      // Filtering & Instant Search
      var activeSection = "all";
      var activeStatus = "all";
      var searchInput = document.getElementById("story-search");
      var clearSearchBtn = document.getElementById("clear-search-btn");
      var resetFiltersBtn = document.getElementById("reset-filters-btn");
      var emptyFilterEl = document.getElementById("empty-filter");
      var cards = Array.prototype.slice.call(document.querySelectorAll(".story-card"));
      var sectionGroups = Array.prototype.slice.call(document.querySelectorAll(".digest-section"));
      var secTabs = Array.prototype.slice.call(document.querySelectorAll(".sec-tab"));
      var statusBtns = Array.prototype.slice.call(document.querySelectorAll(".seg-btn"));

      function applyFilters() {{
        var q = searchInput ? searchInput.value.trim().toLowerCase() : "";
        if (clearSearchBtn) {{
          clearSearchBtn.hidden = q.length === 0;
        }}

        var countsBySection = {{}};
        sectionGroups.forEach(function (g) {{
          countsBySection[g.getAttribute("data-section-group")] = 0;
        }});
        var totalMatchingStatusAndQuery = 0;
        var visibleCardsTotal = 0;

        cards.forEach(function (card) {{
          var sec = card.getAttribute("data-section");
          var st = card.getAttribute("data-status");
          var blob = card.getAttribute("data-search") || "";

          var matchesStatus = activeStatus === "all" || st === activeStatus;
          var matchesQuery = !q || blob.indexOf(q) !== -1;

          if (matchesStatus && matchesQuery) {{
            totalMatchingStatusAndQuery += 1;
            if (Object.prototype.hasOwnProperty.call(countsBySection, sec)) {{
              countsBySection[sec] += 1;
            }}
          }}

          var matchesSection = activeSection === "all" || sec === activeSection;
          var visible = matchesSection && matchesStatus && matchesQuery;
          card.hidden = !visible;
          if (visible) visibleCardsTotal += 1;
        }});

        // Update section tab counts dynamically
        secTabs.forEach(function (tab) {{
          var sec = tab.getAttribute("data-section-tab");
          var countEl = tab.querySelector(".tab-count");
          if (!countEl) return;
          if (sec === "all") {{
            countEl.textContent = String(totalMatchingStatusAndQuery);
          }} else if (Object.prototype.hasOwnProperty.call(countsBySection, sec)) {{
            countEl.textContent = String(countsBySection[sec]);
          }}
        }});

        var isFiltered = Boolean(q) || activeStatus !== "all" || activeSection !== "all";

        sectionGroups.forEach(function (group) {{
          var sec = group.getAttribute("data-section-group");
          var groupCountEl = group.querySelector("[data-section-group-count]");
          var matchingInGroup = countsBySection[sec] || 0;
          if (groupCountEl) groupCountEl.textContent = String(matchingInGroup);

          var inActiveTab = activeSection === "all" || activeSection === sec;
          if (!inActiveTab) {{
            group.hidden = true;
          }} else if (isFiltered && matchingInGroup === 0) {{
            group.hidden = true;
          }} else {{
            group.hidden = false;
          }}
        }});

        if (emptyFilterEl) {{
          emptyFilterEl.hidden = !(cards.length > 0 && visibleCardsTotal === 0);
        }}
      }}

      secTabs.forEach(function (tab) {{
        tab.addEventListener("click", function () {{
          activeSection = tab.getAttribute("data-section-tab") || "all";
          secTabs.forEach(function (t) {{
            t.classList.toggle("is-active", t === tab);
          }});
          applyFilters();
        }});
      }});

      statusBtns.forEach(function (btn) {{
        btn.addEventListener("click", function () {{
          activeStatus = btn.getAttribute("data-status-filter") || "all";
          statusBtns.forEach(function (b) {{
            b.classList.toggle("is-active", b === btn);
          }});
          applyFilters();
        }});
      }});

      if (searchInput) {{
        searchInput.addEventListener("input", applyFilters);
      }}

      if (clearSearchBtn && searchInput) {{
        clearSearchBtn.addEventListener("click", function () {{
          searchInput.value = "";
          applyFilters();
          searchInput.focus();
        }});
      }}

      if (resetFiltersBtn) {{
        resetFiltersBtn.addEventListener("click", function () {{
          activeSection = "all";
          activeStatus = "all";
          if (searchInput) searchInput.value = "";
          secTabs.forEach(function (t) {{
            t.classList.toggle("is-active", t.getAttribute("data-section-tab") === "all");
          }});
          statusBtns.forEach(function (b) {{
            b.classList.toggle("is-active", b.getAttribute("data-status-filter") === "all");
          }});
          applyFilters();
        }});
      }}

      // Keyboard shortcuts: '/' focuses search, 'T' toggles theme, 'Escape' blurs/clears search
      document.addEventListener("keydown", function (e) {{
        var target = e.target;
        var isTyping = target && (target.tagName === "INPUT" || target.tagName === "TEXTAREA" || target.tagName === "SELECT" || target.isContentEditable);

        if (e.key === "/" && !isTyping && searchInput) {{
          e.preventDefault();
          searchInput.focus();
          searchInput.select();
          return;
        }}

        if ((e.key === "t" || e.key === "T") && !isTyping && !e.metaKey && !e.ctrlKey && !e.altKey) {{
          e.preventDefault();
          toggleTheme();
          return;
        }}

        if (e.key === "Escape" && searchInput && document.activeElement === searchInput) {{
          if (searchInput.value) {{
            searchInput.value = "";
            applyFilters();
          }} else {{
            searchInput.blur();
          }}
        }}
      }});
    }})();
  </script>
</body>
</html>
"""
