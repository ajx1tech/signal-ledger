# SignalLedger

**SignalLedger** is a provenance-anchored Automated Startup News Gathering & Digest Pipeline built with Python, Pydantic v2, FastAPI, and SQLite.

## Architecture

```
  +---------------------+     +----------------------+     +--------------------+
  | TechCrunch Startups |     | Hacker News Startups |     | Y Combinator Blog  |
  | (RSS XML)           |     | (RSS XML)            |     | (HTML + BS4 Strip) |
  +----------+----------+     +----------+-----------+     +---------+----------+
             |                           |                           |
             +---------------------------+---------------------------+
                                         |
                                         v
                    +----------------------------------------+
                    |   URL Canonicalization & Entity-       |
                    |   Anchored Story Clustering (72h win)  |
                    +--------------------+-------------------+
                                         |
                                         v
                    +----------------------------------------+
                    |   Resilient Multi-Provider Extractor   |
                    |   Tier 1: Gemini (429 backoff+jitter)  |
                    |   Tier 2: Groq OpenAI-compatible       |
                    |   Tier 3: Deterministic --offline      |
                    +--------------------+-------------------+
                                         |
                                         v
                    +----------------------------------------+
                    |   Sentence-Window Co-Occurrence Gate   |
                    |   (+-1 sentence windows + URL Gate)    |
                    +--------------------+-------------------+
                                         |
                                         v
                    +----------------------------------------+
                    |   Explainable Composite Ranker         |
                    |   -> edition.md + edition.json         |
                    |   -> SQLite (/tmp on Vercel, local DB) |
                    |   -> FastAPI Reader & JSON Endpoints   |
                    +----------------------------------------+
```

## Core Engineering Mechanisms

1. **Entity-Anchored Story Clustering (`signal_ledger/dedup.py`)**:
   - Canonicalizes URLs (lowercased host, stripped `www.`, fragments, trailing slashes, and `utm_*`, `ref`, `fbclid`, `gclid`, `mc_cid`, `mc_eid`, `source` query parameters).
   - Clusters cross-outlet coverage within a 72-hour window using title similarity (`>= 0.60`) or shared proper-noun entity anchors + Jaccard body overlap (`>= 0.25`), with an entity conflict guard so unrelated `"$20M Series A"` stories never falsely merge.
   - Preserves all deduplicated `source_urls` and `outlets` on every `StoryCluster`.

2. **Sentence-Window Co-Occurrence Grounding (`signal_ledger/grounding.py`)**:
   - Splits source text into overlapping `+-1` sentence windows and normalizes currency expressions (`$18 million` <-> `18m`, `$1.2 billion` <-> `1.2b`, `$500k` <-> `500k`).
   - Verifies that funding amounts and leadership roles co-occur with their target `company` or `person` in the same sentence window and do not belong to another entity (such as an investor's `$500M` fund or another executive's title). Flagged items receive `needs_review: true`, `confidence <= 0.55`, and explicit `grounding_notes`.
   - Enforces a strict **URL Provenance Gate**: any URL in `source_urls` not originating from `cluster.source_urls` is flagged and repaired from cluster provenance.

3. **Resilient Multi-Provider Extraction (`signal_ledger/extractor.py`)**:
   - Classifies each cluster into `Fundraising`, `Talent / Leadership Moves`, `Startups Hiring`, `Company Spotlight`, or `Irrelevant` using Pydantic v2 models.
   - Supports Gemini REST (`GEMINI_MODEL`, default `gemini-4-hydrogen`, fallback `gemini-3.5-flash-lite`), Groq OpenAI-compatible (`GROQ_MODEL`, default `openai/gpt-oss-120b`, fallback `openai/gpt-oss-20b`) with HTTP 429 exponential backoff + jitter, and deterministic `--offline` mode.

## Local Quickstart

```bash
python -m venv .venv
# Windows PowerShell:
.\.venv\Scripts\Activate.ps1
# macOS/Linux:
# source .venv/bin/activate

pip install -r requirements.txt
```

Run in deterministic offline mode (zero API keys required) and write sample artifacts:

```bash
python -m signal_ledger.cli run --offline --write-examples
```

Run live mode (after copying `.env.example` to `.env` and setting `GEMINI_API_KEY` or `GROQ_API_KEY`):

```bash
python -m signal_ledger.cli run --write-examples
```

Start the FastAPI server:

```bash
uvicorn main:app --reload
```

## API Endpoints

- `GET /` — Minimalist dark-slate server-rendered editorial reader
- `POST /editions/generate?offline=true|false` — Run pipeline, persist to SQLite, return JSON + markdown + stats
- `GET /editions/latest` — Latest edition JSON, stats, and markdown
- `GET /editions/latest/markdown` — Raw `text/markdown` edition
- `GET /health` — Service health and active provider/mode status
- `GET /docs` — Interactive OpenAPI documentation

## Testing

```bash
pytest -v
```

## Vercel Deployment Notes

- `main.py` re-exports `app` from `signal_ledger.api` for native Vercel FastAPI detection.
- `vercel.json` sets `maxDuration: 60` for `main.py`.
- When `VERCEL` is set in the environment, `signal_ledger/storage.py` stores SQLite in `/tmp/editions.db` and automatically seeds an empty database from `examples/edition.json` and `examples/edition.md` on cold start so `GET /editions/latest` never 404s.
