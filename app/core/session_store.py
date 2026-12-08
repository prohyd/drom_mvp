from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from app.core.risk import evaluate_risk, overall_status
from app.models import CheckResult, SourceState


@dataclass
class _Session:
    result: CheckResult


class SessionStore:
    """Process-local TTL storage; no query or response is written to disk."""

    def __init__(self, ttl: timedelta = timedelta(minutes=15)) -> None:
        self.ttl = ttl
        self._sessions: dict[str, _Session] = {}
        self._lock = asyncio.Lock()

    async def create(self, result: CheckResult) -> None:
        async with self._lock:
            self._sessions[result.id] = _Session(result=result)

    async def get(self, check_id: str) -> CheckResult | None:
        async with self._lock:
            self._purge_expired_locked()
            session = self._sessions.get(check_id)
            return session.result.model_copy(deep=True) if session else None

    async def update_source(self, check_id: str, state: SourceState) -> bool:
        async with self._lock:
            self._purge_expired_locked()
            session = self._sessions.get(check_id)
            if session is None:
                return False
            session.result.sources[state.source] = state
            states = session.result.sources.values()
            session.result.risk = evaluate_risk(states)
            session.result.status = overall_status(states)
            return True

    async def delete(self, check_id: str) -> bool:
        async with self._lock:
            return self._sessions.pop(check_id, None) is not None

    async def cleanup_expired(self) -> int:
        async with self._lock:
            before = len(self._sessions)
            self._purge_expired_locked()
            return before - len(self._sessions)

    def _purge_expired_locked(self) -> None:
        now = datetime.now(timezone.utc)
        expired = [key for key, session in self._sessions.items() if session.result.expires_at <= now]
        for key in expired:
            del self._sessions[key]
