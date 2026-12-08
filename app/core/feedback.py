from __future__ import annotations

import sqlite3
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator, Literal

from pydantic import BaseModel, ConfigDict, Field, UUID4

PAGE_SIZE = 25

CLARITY_LABELS = {"yes": "Да", "partly": "Частично", "no": "Нет"}
OPERATION_LABELS = {
    "ok": "Да, всё работало",
    "minor_issues": "Были небольшие проблемы",
    "major_issues": "Были серьёзные проблемы",
}


class FeedbackSubmission(BaseModel):
    model_config = ConfigDict(extra="forbid")

    submission_id: UUID4
    clarity: Literal["yes", "partly", "no"]
    operation: Literal["ok", "minor_issues", "major_issues"]
    comment: str = Field(default="", max_length=800)


class FeedbackConflict(Exception):
    pass


class FeedbackStore:
    def __init__(self, path: Path) -> None:
        self.path = path

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        self.path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
        with closing(sqlite3.connect(self.path)) as conn, conn:
            conn.row_factory = sqlite3.Row
            conn.execute("""
                CREATE TABLE IF NOT EXISTS feedback (
                    id TEXT PRIMARY KEY NOT NULL,
                    submitted_at TEXT NOT NULL,
                    clarity TEXT NOT NULL,
                    operation TEXT NOT NULL,
                    comment TEXT NOT NULL
                )
            """)
            conn.execute("""
                CREATE INDEX IF NOT EXISTS feedback_recent ON feedback(submitted_at DESC, id DESC)
            """)
            yield conn

    def save(self, submission: FeedbackSubmission) -> bool:
        record_id = str(submission.submission_id)
        answers = (submission.clarity, submission.operation, submission.comment.strip())
        submitted_at = datetime.now(timezone.utc).isoformat(timespec="microseconds")
        with self._connect() as conn:
            inserted = conn.execute(
                """
                INSERT INTO feedback (id, submitted_at, clarity, operation, comment)
                VALUES (?, ?, ?, ?, ?) ON CONFLICT(id) DO NOTHING
                """,
                (record_id, submitted_at, *answers),
            )
            if inserted.rowcount == 1:
                return True
            original = conn.execute(
                "SELECT clarity, operation, comment FROM feedback WHERE id = ?", (record_id,)
            ).fetchone()
            if tuple(original) != answers:
                raise FeedbackConflict
            return False

    def page(self, number: int) -> tuple[list[sqlite3.Row], bool]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT submitted_at, clarity, operation, comment FROM feedback
                ORDER BY submitted_at DESC, id DESC LIMIT ? OFFSET ?
                """,
                (PAGE_SIZE + 1, (number - 1) * PAGE_SIZE),
            ).fetchall()
        return rows[:PAGE_SIZE], len(rows) > PAGE_SIZE
