from __future__ import annotations

import asyncio
import re
from collections.abc import Callable
from datetime import datetime
from typing import Any

import httpx
from bs4 import BeautifulSoup, Tag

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

MANUAL_URL = "https://mos-gorsud.ru/mgs/services/cases/first-civil"
ALLOWED_HOST = "mos-gorsud.ru"
MAX_RESPONSE_BYTES = 5 * 1024 * 1024
DATE_PATTERN = re.compile(r"\b\d{2}\.\d{2}\.\d{4}\b")


class SudrfParseError(RuntimeError):
    """The official portal returned an unknown or unsafe result structure."""


class SudrfUnavailableError(RuntimeError):
    """The official portal is unavailable or refused the request."""


def _text(node: Tag | None) -> str:
    if node is None:
        return ""
    return " ".join(node.get_text(" ", strip=True).split())


def _normalized(value: str) -> str:
    return " ".join(value.lower().replace("ё", "е").split())


def participant_name(query: SellerQuery) -> str:
    initials = [query.first_name[0].upper()]
    if query.patronymic:
        initials.append(query.patronymic[0].upper())
    return f"{query.last_name} {'.'.join(initials)}."


def is_not_found(html: str) -> bool:
    text = _normalized(BeautifulSoup(html, "html.parser").get_text(" ", strip=True))
    return "ничего не найдено" in text and re.search(r"найдено записей:\s*0\b", text) is not None


def _column(headers: list[str], phrase: str) -> int | None:
    for index, header in enumerate(headers):
        if phrase in _normalized(header):
            return index
    return None


def _date(value: str):
    match = DATE_PATTERN.search(value)
    if not match:
        return None
    try:
        return datetime.strptime(match.group(0), "%d.%m.%Y").date()
    except ValueError:
        return None


def _participant_matches(parties: str, query: SellerQuery) -> bool:
    normalized = _normalized(parties)
    full_names = [query.last_name, query.first_name]
    if query.patronymic:
        full_names.append(query.patronymic)
    if all(_normalized(name) in normalized for name in full_names):
        return True
    compact = re.sub(r"[\s.]", "", normalized)
    initials = query.first_name[0].lower() + (query.patronymic[0].lower() if query.patronymic else "")
    return f"{_normalized(query.last_name).replace(' ', '')}{initials}" in compact


def parse_sudrf_findings(html: str, query: SellerQuery) -> list[Finding]:
    soup = BeautifulSoup(html, "html.parser")
    result_table: Tag | None = None
    headers: list[str] = []
    for table in soup.find_all("table"):
        first_row = table.find("tr")
        if not isinstance(first_row, Tag):
            continue
        candidate = [_text(cell) for cell in first_row.find_all("th", recursive=False)]
        if _column(candidate, "номер дела") is not None and _column(candidate, "стороны") is not None:
            result_table = table
            headers = candidate
            break
    if result_table is None:
        raise SudrfParseError("На странице московского портала не найдена таблица судебных дел")

    case_column = _column(headers, "номер дела")
    parties_column = _column(headers, "стороны")
    state_column = _column(headers, "текущее состояние")
    category_column = _column(headers, "категория")
    hearing_column = _column(headers, "дата и время")
    stage_column = _column(headers, "стадия")
    assert case_column is not None and parties_column is not None
    findings: list[Finding] = []
    data_rows = 0

    for row in result_table.find_all("tr")[1:]:
        cells = row.find_all("td", recursive=False)
        if len(cells) <= max(case_column, parties_column):
            continue
        data_rows += 1

        def cell(index: int | None) -> str:
            return _text(cells[index]) if index is not None and index < len(cells) else ""

        parties = cell(parties_column)
        if not _participant_matches(parties, query):
            continue
        category = cell(category_column)
        excerpt = f"Стороны: {parties}"
        if category:
            excerpt += f"; категория: {category}"
        findings.append(
            Finding(
                source=SourceName.SUDRF,
                kind=FindingKind.COURT_CASE_GENERAL,
                title="Найдено гражданское дело первой инстанции, похожее на данные продавца",
                date=_date(cell(hearing_column)),
                status=cell(state_column) or cell(stage_column) or "Состояние дела не указано",
                case_number=cell(case_column) or None,
                court_or_authority="Суды общей юрисдикции города Москвы",
                url=MANUAL_URL,
                match_confidence=MatchConfidence.LOW,
                raw_excerpt=excerpt[:1000],
            )
        )

    if data_rows and not findings:
        raise SudrfParseError("Не удалось безопасно сопоставить стороны дела с входными данными")
    if not data_rows:
        raise SudrfParseError("Таблица московского портала не содержит распознанных строк")
    return findings


class MoscowSudrfAdapter(SourceAdapter):
    name = SourceName.SUDRF
    manual_url = MANUAL_URL
    coverage = "Официальный портал судов Москвы; гражданские дела первой инстанции; не вся Россия"
    demo = False
    partial_coverage = True
    start_timeout = 50.0

    def __init__(
        self,
        contact: str,
        *,
        timeout: float = 20,
        client_factory: Callable[[], httpx.AsyncClient] | None = None,
    ) -> None:
        contact = contact.strip()
        if not contact or len(contact) > 200 or "\r" in contact or "\n" in contact:
            raise ValueError("Для московского судебного адаптера нужен контакт проекта без переводов строк")
        self.user_agent = f"SellerCheck/0.3 ({contact})"
        self.timeout = timeout
        self._client_factory = client_factory or self._create_client

    def _create_client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            timeout=httpx.Timeout(self.timeout),
            follow_redirects=False,
            headers={"User-Agent": self.user_agent, "Accept": "text/html"},
        )

    def _state(self, status: SourceStatus, message: str, **kwargs: Any) -> SourceState:
        return SourceState(
            source=self.name,
            status=status,
            message=message,
            finished_at=utcnow(),
            manual_url=self.manual_url,
            coverage=self.coverage,
            demo=False,
            partial_coverage=True,
            **kwargs,
        )

    async def start(self, query: SellerQuery) -> SourceState:
        if "-1" not in query.regions and "77" not in query.regions:
            return self._state(
                SourceStatus.INSUFFICIENT_INPUT,
                "Выбранные регионы не включают Москву; судебный запрос не выполнялся. Другие регионы этот адаптер не проверяет",
            )
        client = self._client_factory()
        try:
            response = await self._get(client, query)
            html = response.text
            search_form = BeautifulSoup(html, "html.parser").find("form", id="searchForm")
            if isinstance(search_form, Tag) and "captcha" in str(search_form).lower():
                return self._state(SourceStatus.UNAVAILABLE, "Московский судебный портал запросил проверку в форме поиска; выполните её на официальном сайте")
            if is_not_found(html):
                return self._state(
                    SourceStatus.NOT_FOUND,
                    "Московский портал сообщил об отсутствии гражданских дел первой инстанции по указанному участнику; это не проверка других регионов и категорий",
                )
            findings = parse_sudrf_findings(html, query)
            return self._state(
                SourceStatus.OK,
                f"Сопоставлено записей на текущей странице: {len(findings)}. Проверены только гражданские дела первой инстанции Москвы",
                findings=findings,
            )
        except asyncio.CancelledError:
            raise
        except SudrfUnavailableError as exc:
            return self._state(SourceStatus.UNAVAILABLE, str(exc))
        except (SudrfParseError, httpx.HTTPError, ValueError, TypeError):
            return self._state(SourceStatus.ERROR, "Московский судебный портал изменил формат ответа; проверьте дело на официальном сайте")
        finally:
            await client.aclose()

    async def _get(self, client: httpx.AsyncClient, query: SellerQuery) -> httpx.Response:
        params = {"formType": "shortForm", "participant": participant_name(query)}
        for attempt in range(2):
            try:
                response = await client.get(MANUAL_URL, params=params)
            except (httpx.ConnectTimeout, httpx.ConnectError) as exc:
                if attempt == 0:
                    await asyncio.sleep(0.5)
                    continue
                raise SudrfUnavailableError("Не удалось установить соединение с московским судебным порталом; повторите позже") from exc
            except (httpx.TimeoutException, httpx.TransportError) as exc:
                if attempt == 0:
                    await asyncio.sleep(0.5)
                    continue
                raise SudrfUnavailableError("Московский судебный портал не ответил; результат не получен") from exc
            if response.status_code in {502, 503, 504} and attempt == 0:
                await asyncio.sleep(0.5)
                continue
            if len(response.content) > MAX_RESPONSE_BYTES:
                raise SudrfParseError("Ответ московского судебного портала превышает допустимый размер")
            if response.status_code == 403:
                raise SudrfUnavailableError("Московский судебный портал отказал в доступе; используйте официальный сайт")
            if response.status_code == 429:
                raise SudrfUnavailableError("Московский судебный портал ограничил частоту запросов; повторите позже")
            if response.status_code != 200:
                raise SudrfUnavailableError(f"Московский судебный портал недоступен (HTTP {response.status_code})")
            if response.url.host != ALLOWED_HOST or response.url.scheme != "https":
                raise SudrfParseError("Московский судебный портал вернул недопустимый адрес ответа")
            return response
        raise SudrfUnavailableError("Московский судебный портал не ответил; результат не получен")
