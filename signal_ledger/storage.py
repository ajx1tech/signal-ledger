"""SQLite edition persistence with Vercel /tmp detection and cold-start example auto-seeding."""

from __future__ import annotations

import json
import os
import sqlite3
from pathlib import Path
from typing import Optional

from signal_ledger.models import DigestEdition

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_EXAMPLES_DIR = REPO_ROOT / "examples"


def resolve_db_path(db_path: Optional[UnionPath] = None) -> Path:
    """Resolve SQLite path: /tmp/editions.db on Vercel, data/editions.db locally."""
    if db_path is not None:
        path = Path(db_path)
    elif os.getenv("VERCEL"):
        path = Path("/tmp/editions.db")
    else:
        path = REPO_ROOT / "data" / "editions.db"
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


UnionPath = Path | str


class EditionStore:
    """Lightweight SQLite store for SignalLedger DigestEditions."""

    def __init__(
        self,
        db_path: Optional[UnionPath] = None,
        examples_dir: Path = DEFAULT_EXAMPLES_DIR,
    ) -> None:
        self.db_path = resolve_db_path(db_path)
        self.examples_dir = examples_dir
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path))
        conn.row_factory = sqlite3.Row
        return conn

    def _init_schema(self) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS editions (
                    edition_id TEXT PRIMARY KEY,
                    generated_at TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    markdown TEXT NOT NULL
                )
                """
            )
            conn.commit()

    def count_editions(self) -> int:
        with self._connect() as conn:
            row = conn.execute("SELECT COUNT(*) AS cnt FROM editions").fetchone()
            return int(row["cnt"]) if row else 0

    def save_edition(self, edition: DigestEdition) -> None:
        """Persist a DigestEdition to SQLite (upsert by edition_id)."""
        payload_json = json.dumps(edition.model_dump(mode="json"), ensure_ascii=False)
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO editions (edition_id, generated_at, payload_json, markdown)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(edition_id) DO UPDATE SET
                    generated_at = excluded.generated_at,
                    payload_json = excluded.payload_json,
                    markdown = excluded.markdown
                """,
                (
                    edition.edition_id,
                    edition.generated_at.isoformat(),
                    payload_json,
                    edition.markdown,
                ),
            )
            conn.commit()

    def seed_from_examples_if_empty(self) -> bool:
        """Auto-seed from committed examples/edition.json & edition.md on cold start."""
        if self.count_editions() > 0:
            return False

        json_file = self.examples_dir / "edition.json"
        md_file = self.examples_dir / "edition.md"
        if not json_file.exists():
            return False

        data = json.loads(json_file.read_text(encoding="utf-8"))
        if not data.get("markdown") and md_file.exists():
            data["markdown"] = md_file.read_text(encoding="utf-8")

        edition = DigestEdition.model_validate(data)
        self.save_edition(edition)
        return True

    def get_latest_edition(self) -> Optional[DigestEdition]:
        """Return the most recent DigestEdition, auto-seeding from examples on empty DB."""
        self.seed_from_examples_if_empty()
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT payload_json, markdown
                FROM editions
                ORDER BY generated_at DESC, rowid DESC
                LIMIT 1
                """
            ).fetchone()
            if row is None:
                return None
            data = json.loads(row["payload_json"])
            if not data.get("markdown"):
                data["markdown"] = row["markdown"]
            return DigestEdition.model_validate(data)
