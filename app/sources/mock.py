from __future__ import annotations

import asyncio
import base64
from datetime import date

from app.models import (
    Finding,
    FindingKind,
    MatchConfidence,
    SellerQuery,
    SourceName,
    SourceState,
    SourceStatus,
    utcnow,
)
from app.sources.base import SourceAdapter

DEMO_CAPTCHA_TOKEN = "demo-fssp-captcha-v1"
DEMO_CAPTCHA_ANSWER = "1234"


def _captcha_image() -> str:
    svg = (
        "<svg xmlns='http://www.w3.org/2000/svg' width='220' height='70' viewBox='0 0 220 70'>"
        "<rect width='220' height='70' rx='12' fill='#edf2f7'/>"
        "<path d='M10 55L205 15M20 15L195 58' stroke='#a7b4c4' stroke-width='2'/>"
        "<text x='110' y='46' text-anchor='middle' font-family='monospace' font-size='34' "
        "font-weight='700' letter-spacing='10' fill='#24364b'>1234</text></svg>"
    )
    return "data:image/svg+xml;base64," + base64.b64encode(svg.encode()).decode()


class MockAdapter(SourceAdapter):
    def __init__(self, delay: float = 0.35) -> None:
        self.delay = delay

    async def _pause(self) -> None:
        await asyncio.sleep(self.delay)


class MockFedresursAdapter(MockAdapter):
    name = SourceName.FEDRESURS
    manual_url = "https://bankrot.fedresurs.ru/bankrupts"
    coverage = "Демонстрация отчёта ЕФРСБ; сеть не используется"

    async def start(self, query: SellerQuery) -> SourceState:
        await self._pause()
        finding = Finding(
            source=self.name,
            kind=FindingKind.BANKRUPTCY_NOTICE,
            title="Демо: сообщение о банкротстве, похожее на данные продавца",
            date=date(2026, 11, 20),
            status="Демонстрационная запись",
            case_number="ДЕМО-001",
            court_or_authority="ЕФРСБ (демо)",
            url=self.manual_url,
            match_confidence=MatchConfidence.MEDIUM,
            raw_excerpt="Эта запись создана мок-адаптером и не относится к проверяемому человеку.",
        )
        return SourceState(
            source=self.name,
            status=SourceStatus.OK,
            message="Демонстрационные данные получены",
            finished_at=utcnow(),
            findings=[finding],
            manual_url=self.manual_url,
            coverage=self.coverage,
        )


class MockSudrfAdapter(MockAdapter):
    name = SourceName.SUDRF
    manual_url = "https://sudrf.ru/"
    coverage = "Демонстрация карточки судебного дела; общероссийский поиск не выполняется"

    async def start(self, query: SellerQuery) -> SourceState:
        await self._pause()
        finding = Finding(
            source=self.name,
            kind=FindingKind.COURT_CASE_GENERAL,
            title="Демо: имущественный спор с участием похожего человека",
            category="Имущественный спор",
            date=date(2026, 10, 15),
            status="Требует ручной проверки",
            case_number="ДЕМО-002",
            court_or_authority="Суд общей юрисдикции (демо)",
            url="https://mos-gorsud.ru/mgs/services/cases",
            match_confidence=MatchConfidence.LOW,
            raw_excerpt="Возможный имущественный спор; демонстрационная запись, не результат поиска по человеку.",
        )
        return SourceState(
            source=self.name,
            status=SourceStatus.OK,
            message="Демонстрационные данные получены; покрытие ограничено примером",
            finished_at=utcnow(),
            findings=[finding],
            manual_url=self.manual_url,
            coverage=self.coverage,
        )


class MockFSSPAdapter(MockAdapter):
    name = SourceName.FSSP
    manual_url = "https://fssp.gov.ru/iss/ip"
    coverage = "Демонстрация ручной капчи и исполнительного производства; сеть не используется"

    async def start(self, query: SellerQuery) -> SourceState:
        await self._pause()
        return SourceState(
            source=self.name,
            status=SourceStatus.CAPTCHA_REQUIRED,
            message="Демо-капча: введите код 1234",
            captcha_token=DEMO_CAPTCHA_TOKEN,
            captcha_image=_captcha_image(),
            manual_url=self.manual_url,
            coverage=self.coverage,
        )

    async def submit_captcha(self, token: str, answer: str) -> SourceState:
        await self._pause()
        if token != DEMO_CAPTCHA_TOKEN:
            return SourceState(
                source=self.name,
                status=SourceStatus.ERROR,
                message="Демонстрационная сессия капчи недействительна",
                finished_at=utcnow(),
                manual_url=self.manual_url,
                coverage=self.coverage,
            )
        if answer.strip() != DEMO_CAPTCHA_ANSWER:
            return SourceState(
                source=self.name,
                status=SourceStatus.CAPTCHA_REQUIRED,
                message="Код неверный. Для демо введите 1234",
                captcha_token=DEMO_CAPTCHA_TOKEN,
                captcha_image=_captcha_image(),
                manual_url=self.manual_url,
                coverage=self.coverage,
            )
        finding = Finding(
            source=self.name,
            kind=FindingKind.ENFORCEMENT_PROCEEDING,
            title="Демо: исполнительное производство, похожее на данные продавца",
            date=date(2026, 11, 1),
            amount=74_500,
            status="Действует (демонстрационный статус)",
            case_number="ДЕМО-003",
            court_or_authority="ФССП (демо)",
            url=self.manual_url,
            match_confidence=MatchConfidence.MEDIUM,
            raw_excerpt="Эта запись создана мок-адаптером и не относится к проверяемому человеку.",
        )
        return SourceState(
            source=self.name,
            status=SourceStatus.OK,
            message="Демонстрационные данные получены после ручного ввода капчи",
            finished_at=utcnow(),
            findings=[finding],
            manual_url=self.manual_url,
            coverage=self.coverage,
        )


def demo_adapters(delay: float = 0.35) -> dict[SourceName, SourceAdapter]:
    return {
        SourceName.FEDRESURS: MockFedresursAdapter(delay),
        SourceName.SUDRF: MockSudrfAdapter(delay * 1.4),
        SourceName.FSSP: MockFSSPAdapter(delay * 1.8),
    }
