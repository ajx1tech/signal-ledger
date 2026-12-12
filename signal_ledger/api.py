"""FastAPI service and lightweight server-rendered editorial reader for SignalLedger."""

from __future__ import annotations

import html
import os
from typing import Any, Optional

from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import HTMLResponse, PlainTextResponse

from signal_ledger.models import SECTION_ORDER, DigestEdition
from signal_ledger.pipeline import run_pipeline
from signal_ledger.storage import EditionStore, resolve_db_path

load_dotenv()

app = FastAPI(
    title="SignalLedger",
    description="Provenance-anchored Automated Startup News Gathering & Digest Pipeline",
    version="1.0.0",
)


def _get_store() -> EditionStore:
    custom_db = getattr(app.state, "db_path", None) or os.getenv("SIGNAL_LEDGER_DB_PATH")
    return EditionStore(db_path=custom_db)


def _active_mode_info() -> dict[str, Any]:
    has_gemini = bool(os.getenv("GEMINI_API_KEY", "").strip())
    has_groq = bool(os.getenv("GROQ_API_KEY", "").strip())
    pref = (os.getenv("LLM_PROVIDER") or "auto").strip().lower()
    if pref == "offline" or (not has_gemini and not has_groq):
        active_provider = "offline"
        active_model = "deterministic-v1"
        mode = "offline"
    elif (pref in ("auto", "gemini") and has_gemini) or not has_groq:
        active_provider = "gemini"
        active_model = os.getenv("GEMINI_MODEL") or "gemini-4-hydrogen"
        mode = "live"
    else:
        active_provider = "groq"
        active_model = os.getenv("GROQ_MODEL") or "openai/gpt-oss-120b"
        mode = "live"
    return {
        "mode": mode,
        "active_provider": active_provider,
        "active_model": active_model,
        "gemini_configured": has_gemini,
        "groq_configured": has_groq,
    }


def _render_item_html(section: str, item: dict[str, Any]) -> str:
    needs_review = bool(item.get("needs_review"))
    badge_cls = "badge-review" if needs_review else "badge-verified"
    badge_txt = "NEEDS REVIEW" if needs_review else "VERIFIED"

    if section == "Fundraising":
        heading = f"{item.get('company', '')} — {item.get('amount', '')} {item.get('round', '')}"
        investors = ", ".join(item.get("investors") or []) or "Undisclosed"
        body = (
            f"<p><strong>Investors:</strong> {html.escape(investors)}</p>"
            f"<p>{html.escape(str(item.get('summary', '')))}</p>"
        )
    elif section == "Talent / Leadership Moves":
        heading = f"{item.get('person', '')} — {item.get('new_role', '')}"
        body = (
            f"<p><strong>Previous Role:</strong> {html.escape(str(item.get('previous_role', '')))}</p>"
            f"<p>{html.escape(str(item.get('summary', '')))}</p>"
        )
    elif section == "Startups Hiring":
        heading = f"{item.get('company', '')} ({item.get('stage', '')})"
        roles = ", ".join(item.get("notable_roles") or []) or "Multiple Roles"
        apply_url = str(item.get("apply_or_source_url", ""))
        body = (
            f"<p><strong>Notable Roles:</strong> {html.escape(roles)}</p>"
            f"<p><strong>Apply / Source:</strong> <a href=\"{html.escape(apply_url)}\" target=\"_blank\" rel=\"noopener\">{html.escape(apply_url)}</a></p>"
        )
    else:
        heading = str(item.get("company", ""))
        body = (
            f"<p><strong>What They Do:</strong> {html.escape(str(item.get('what_they_do', '')))}</p>"
            f"<p><strong>Why It Matters:</strong> {html.escape(str(item.get('why_it_matters', '')))}</p>"
        )

    sources = item.get("source_urls") or []
    outlets = ", ".join(item.get("outlets") or []) or "Unknown"
    source_links = " &middot; ".join(
        f'<a href="{html.escape(u)}" target="_blank" rel="noopener">{html.escape(u)}</a>'
        for u in sources
    )
    notes = item.get("grounding_notes") or []
    notes_html = (
        f'<p class="notes"><strong>Grounding:</strong> {html.escape("; ".join(notes))}</p>'
        if notes
        else ""
    )
    score = float(item.get("score") or 0.0)
    conf = float(item.get("confidence") or 0.0)

    return f"""
    <article class="card">
      <div class="card-head">
        <h3>{html.escape(heading)}</h3>
        <span class="badge {badge_cls}">{badge_txt}</span>
      </div>
      {body}
      {notes_html}
      <div class="meta">
        <span>Score: <code>{score:.3f}</code></span>
        <span>Confidence: <code>{conf:.2f}</code></span>
        <span>Outlets: {html.escape(outlets)}</span>
      </div>
      <div class="sources">{source_links}</div>
    </article>
    """


def _render_reader_html(edition: Optional[DigestEdition]) -> str:
    if edition is None:
        body_html = """
        <section class="empty">
          <h2>No Edition Available</h2>
          <p>Trigger <code>POST /editions/generate?offline=true</code> to build the first digest.</p>
        </section>
        """
    else:
        stats = edition.stats
        sections_html: list[str] = []
        for sec in SECTION_ORDER:
            items = edition.sections.get(sec, [])
            cards = (
                "\n".join(_render_item_html(sec, it) for it in items)
                if items
                else '<p class="muted">No items in this section.</p>'
            )
            sections_html.append(f'<section class="digest-section"><h2>{html.escape(sec)}</h2>{cards}</section>')

        body_html = f"""
        <section class="telemetry">
          <div><span class="label">Edition</span><strong>{html.escape(edition.edition_id)}</strong></div>
          <div><span class="label">Mode</span><strong>{html.escape(stats.mode)} ({html.escape(stats.provider)})</strong></div>
          <div><span class="label">Fetched</span><strong>{stats.items_fetched}</strong></div>
          <div><span class="label">Merged</span><strong>{stats.duplicates_merged}</strong></div>
          <div><span class="label">Published</span><strong>{stats.items_published}</strong></div>
          <div><span class="label">Needs Review</span><strong>{stats.items_flagged_review}</strong></div>
        </section>
        {"".join(sections_html)}
        """

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>SignalLedger — Startup Intelligence Digest</title>
  <style>
    :root {{
      --bg: #0f172a;
      --surface: #1e293b;
      --border: #334155;
      --text: #e2e8f0;
      --muted: #94a3b8;
      --accent: #38bdf8;
      --ok-bg: #064e3b;
      --ok-fg: #6ee7b7;
      --warn-bg: #78350f;
      --warn-fg: #fcd34d;
    }}
    * {{ box-sizing: border-box; }}
    body {{
      margin: 0;
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
      background: var(--bg);
      color: var(--text);
      line-height: 1.55;
    }}
    .wrap {{ max-width: 960px; margin: 0 auto; padding: 2rem 1.25rem 4rem; }}
    header {{
      display: flex; flex-wrap: wrap; justify-content: space-between; align-items: center;
      gap: 1rem; border-bottom: 1px solid var(--border); padding-bottom: 1.25rem; margin-bottom: 1.5rem;
    }}
    h1 {{ margin: 0; font-size: 1.65rem; letter-spacing: -0.02em; }}
    .sub {{ margin: 0.25rem 0 0; color: var(--muted); font-size: 0.92rem; }}
    nav.links {{ display: flex; gap: 0.75rem; flex-wrap: wrap; }}
    nav.links a {{
      color: var(--accent); text-decoration: none; font-size: 0.88rem;
      border: 1px solid var(--border); padding: 0.35rem 0.7rem; border-radius: 6px;
      background: var(--surface);
    }}
    nav.links a:hover {{ border-color: var(--accent); }}
    .telemetry {{
      display: grid; grid-template-columns: repeat(auto-fit, minmax(130px, 1fr));
      gap: 0.75rem; margin-bottom: 2rem;
    }}
    .telemetry > div {{
      background: var(--surface); border: 1px solid var(--border); border-radius: 8px; padding: 0.75rem;
    }}
    .telemetry .label {{ display: block; color: var(--muted); font-size: 0.75rem; text-transform: uppercase; }}
    .digest-section {{ margin-bottom: 2rem; }}
    .digest-section h2 {{
      font-size: 1.2rem; color: var(--accent); border-bottom: 1px solid var(--border);
      padding-bottom: 0.4rem; margin-bottom: 1rem;
    }}
    .card {{
      background: var(--surface); border: 1px solid var(--border); border-radius: 10px;
      padding: 1rem 1.15rem; margin-bottom: 0.9rem;
    }}
    .card-head {{ display: flex; justify-content: space-between; align-items: flex-start; gap: 0.75rem; }}
    .card-head h3 {{ margin: 0 0 0.5rem; font-size: 1.05rem; }}
    .badge {{
      font-size: 0.72rem; font-weight: 700; padding: 0.2rem 0.5rem; border-radius: 999px; white-space: nowrap;
    }}
    .badge-verified {{ background: var(--ok-bg); color: var(--ok-fg); }}
    .badge-review {{ background: var(--warn-bg); color: var(--warn-fg); }}
    .card p {{ margin: 0.35rem 0; font-size: 0.94rem; }}
    .notes {{ color: #fde68a; font-size: 0.86rem; }}
    .meta {{ display: flex; flex-wrap: wrap; gap: 1rem; margin-top: 0.65rem; font-size: 0.82rem; color: var(--muted); }}
    .sources {{ margin-top: 0.4rem; font-size: 0.82rem; word-break: break-all; }}
    .sources a, .card a {{ color: var(--accent); }}
    .muted {{ color: var(--muted); }}
  </style>
</head>
<body>
  <div class="wrap">
    <header>
      <div>
        <h1>SignalLedger</h1>
        <p class="sub">Provenance-Anchored Startup Intelligence Digest</p>
      </div>
      <nav class="links">
        <a href="/docs">API Docs</a>
        <a href="/editions/latest">JSON Edition</a>
        <a href="/editions/latest/markdown">Raw Markdown</a>
        <a href="/health">Health</a>
      </nav>
    </header>
    {body_html}
  </div>
</body>
</html>
"""


@app.get("/", response_class=HTMLResponse)
def read_root() -> HTMLResponse:
    """Render the lightweight dark-slate editorial reader for the latest edition."""
    store = _get_store()
    edition = store.get_latest_edition()
    return HTMLResponse(content=_render_reader_html(edition))


@app.post("/editions/generate")
async def generate_edition(
    offline: bool = Query(default=False, description="Run deterministic offline mode with zero API keys"),
) -> dict[str, Any]:
    """Run the full SignalLedger pipeline, persist to SQLite, and return JSON + markdown + stats."""
    custom_db = getattr(app.state, "db_path", None) or os.getenv("SIGNAL_LEDGER_DB_PATH")
    edition = await run_pipeline(offline=offline, db_path=custom_db, persist=True)
    edition_dict = edition.model_dump(mode="json")
    return {
        "edition": edition_dict,
        "markdown": edition.markdown,
        "stats": edition_dict["stats"],
    }


@app.get("/editions/latest")
def get_latest_edition() -> dict[str, Any]:
    """Return the latest edition JSON, stats, and markdown."""
    store = _get_store()
    edition = store.get_latest_edition()
    if edition is None:
        raise HTTPException(status_code=404, detail="No editions found.")
    edition_dict = edition.model_dump(mode="json")
    return {
        "edition": edition_dict,
        "markdown": edition.markdown,
        "stats": edition_dict["stats"],
    }


@app.get("/editions/latest/markdown", response_class=PlainTextResponse)
def get_latest_markdown() -> PlainTextResponse:
    """Return raw text/markdown of the latest edition."""
    store = _get_store()
    edition = store.get_latest_edition()
    if edition is None:
        raise HTTPException(status_code=404, detail="No editions found.")
    return PlainTextResponse(content=edition.markdown, media_type="text/markdown; charset=utf-8")


@app.get("/health")
def health_check() -> dict[str, Any]:
    """Return service health, active provider mode, and SQLite status."""
    store = _get_store()
    store.seed_from_examples_if_empty()
    info = _active_mode_info()
    return {
        "status": "ok",
        **info,
        "db_path": str(resolve_db_path(getattr(app.state, "db_path", None) or os.getenv("SIGNAL_LEDGER_DB_PATH"))),
        "editions_count": store.count_editions(),
    }
