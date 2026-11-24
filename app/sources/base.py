from __future__ import annotations

from abc import ABC, abstractmethod

from app.models import SellerQuery, SourceName, SourceState, SourceStatus, utcnow


class SourceAdapter(ABC):
    name: SourceName
    manual_url: str
    coverage: str
    demo: bool = True
    partial_coverage: bool = False
    start_timeout: float = 30.0

    def pending_state(self) -> SourceState:
        return SourceState(
            source=self.name,
            status=SourceStatus.PENDING,
            message="Поиск выполняется",
            manual_url=self.manual_url,
            coverage=self.coverage,
            demo=self.demo,
            partial_coverage=self.partial_coverage,
        )

    @abstractmethod
    async def start(self, query: SellerQuery) -> SourceState:
        """Start a search without storing the query after this call."""

    async def submit_captcha(self, token: str, answer: str) -> SourceState:
        return SourceState(
            source=self.name,
            status=SourceStatus.ERROR,
            message="Этот источник не поддерживает продолжение по капче",
            finished_at=utcnow(),
            manual_url=self.manual_url,
            coverage=self.coverage,
            demo=self.demo,
        )

    async def collect_manual(self, token: str) -> SourceState:
        return SourceState(
            source=self.name,
            status=SourceStatus.ERROR,
            message="Этот источник не поддерживает ручной браузерный запрос",
            finished_at=utcnow(),
            manual_url=self.manual_url,
            coverage=self.coverage,
            demo=self.demo,
        )

    async def discard_captcha(self, token: str) -> None:
        """Release source-side state when the user deletes a check."""

    async def discard_manual(self, token: str) -> None:
        """Release a browser session when the user deletes a check."""

    async def cleanup_expired(self) -> None:
        """Release source-side sessions whose TTL has elapsed."""

    async def close(self) -> None:
        """Release adapter resources during application shutdown."""
