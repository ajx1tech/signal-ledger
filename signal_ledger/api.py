"""FastAPI service and lightweight server-rendered editorial reader for SignalLedger."""

from __future__ import annotations

import os
from typing import Any

from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import HTMLResponse, PlainTextResponse, Response

from signal_ledger.config import GEMINI_PRIMARY_MODEL, GROQ_PRIMARY_MODEL
from signal_ledger.ingestion import LiveIngestionError
from signal_ledger.pipeline import run_pipeline
from signal_ledger.storage import EditionStore, resolve_db_path
from signal_ledger.ui import render_reader_html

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
        active_model = os.getenv("GEMINI_MODEL") or GEMINI_PRIMARY_MODEL
        mode = "live"
    else:
        active_provider = "groq"
        active_model = os.getenv("GROQ_MODEL") or GROQ_PRIMARY_MODEL
        mode = "live"
    return {
        "mode": mode,
        "active_provider": active_provider,
        "active_model": active_model,
        "gemini_configured": has_gemini,
        "groq_configured": has_groq,
    }


FAVICON_SVG = (
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 32 32">'
    '<rect width="32" height="32" rx="6" fill="#0B0B0C"/>'
    '<path d="M8 22V10h3.2l4.8 7.4L20.8 10H24v12h-2.8v-7.1l-4.2 6.4h-2l-4.2-6.4V22H8z" fill="#22C55E"/>'
    "</svg>"
)


@app.get("/favicon.ico", include_in_schema=False)
def favicon() -> Response:
    """Serve an inline SVG favicon to avoid browser 404 noise in server logs."""
    return Response(content=FAVICON_SVG, media_type="image/svg+xml")


@app.get("/", response_class=HTMLResponse)
def read_root() -> HTMLResponse:
    """Render the editorial intelligence broadsheet reader for the latest edition."""
    store = _get_store()
    edition = store.get_latest_edition()
    return HTMLResponse(content=render_reader_html(edition))


@app.post("/editions/generate")
async def generate_edition(
    offline: bool = Query(default=False, description="Run deterministic offline mode with zero API keys"),
) -> dict[str, Any]:
    """Run the full SignalLedger pipeline, persist to SQLite, and return JSON + markdown + stats."""
    custom_db = getattr(app.state, "db_path", None) or os.getenv("SIGNAL_LEDGER_DB_PATH")
    try:
        edition = await run_pipeline(offline=offline, db_path=custom_db, persist=True)
    except LiveIngestionError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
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
