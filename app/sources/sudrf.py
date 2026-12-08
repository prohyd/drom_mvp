from __future__ import annotations

import asyncio
import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any

import httpx
from bs4 import BeautifulSoup, NavigableString, Tag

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
ORIGIN = "https://mos-gorsud.ru"
ALLOWED_HOST = "mos-gorsud.ru"
CASE_DETAILS_PATH = re.compile(
    r"^/mgs/services/cases/first-civil/details/"
    r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}/?$",
    re.IGNORECASE,
)
REPUTATION_SEARCH_URL = "https://reputation.su/search"
REPUTATION_ORIGIN = "https://reputation.su"
REPUTATION_ALLOWED_HOST = "reputation.su"
MAX_RESPONSE_BYTES = 5 * 1024 * 1024
DATE_PATTERN = re.compile(r"\b\d{2}\.\d{2}\.\d{4}\b")
REPUTATION_EMPTY_TEXT = "По вашему запросу ничего не найдено."
UNKNOWN_ROLE = "Роль в деле не установлена"
MOSCOW_ORIGIN = "Официальный портал судов Москвы"
REPUTATION_PROVIDER = "Сторонний агрегатор «Репутация»"
ROLE_PREFIX = re.compile(
    r"(?<!\w)(истец|истцы|ответчик|ответчики|третье лицо|третьи лица|заявитель|заявители|"
    r"заинтересованное лицо|заинтересованные лица|другие участники)\s*:",
    re.IGNORECASE,
)
ROLE_NAMES = {
    "истец": "истец", "истцы": "истец",
    "ответчик": "ответчик", "ответчики": "ответчик",
    "третье лицо": "третье лицо", "третьи лица": "третье лицо",
    "заявитель": "заявитель", "заявители": "заявитель",
    "заинтересованное лицо": "заинтересованное лицо", "заинтересованные лица": "заинтересованное лицо",
    "другие участники": "другой участник",
}


class SudrfParseError(RuntimeError):
    """A court search service returned an unknown or unsafe result structure."""


class SudrfUnavailableError(RuntimeError):
    """A court search service is unavailable or refused the request."""


@dataclass
class _SearchOutcome:
    label: str
    status: SourceStatus
    message: str
    findings: list[Finding]
    incomplete: bool = False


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


def full_participant_name(query: SellerQuery) -> str:
    return " ".join(part for part in (query.last_name, query.first_name, query.patronymic) if part)


def is_not_found(html: str) -> bool:
    text = _normalized(BeautifulSoup(html, "html.parser").get_text(" ", strip=True))
    return "ничего не найдено" in text and re.search(r"найдено записей:\s*0\b", text) is not None


def is_reputation_not_found(html: str) -> bool:
    soup = BeautifulSoup(html, "html.parser")
    banner = soup.select_one(".srch-p-search__banner")
    return isinstance(banner, Tag) and _text(banner) == REPUTATION_EMPTY_TEXT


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


def _participant_match_basis(parties: str, query: SellerQuery) -> str | None:
    normalized = _normalized(parties)
    last_name = re.escape(_normalized(query.last_name))
    first_name = re.escape(_normalized(query.first_name))
    full_name = re.search(rf"(?<!\w){last_name}\s+{first_name}(?!\w)(?:\s+([а-яё*-]+))?", normalized)
    if full_name:
        patronymic = full_name[1]
        if not query.patronymic or not patronymic or "*" in patronymic:
            return "Совпали фамилия и имя"
        # A conflicting explicit patronymic cannot identify the searched person.
        if re.search(r"(?:вич|вна|ична)$", patronymic):
            return "Совпало полное ФИО" if patronymic == _normalized(query.patronymic) else None
        return "Совпали фамилия и имя"
    initials = [re.escape(_normalized(query.first_name)[0])]
    if query.patronymic:
        initials.append(re.escape(_normalized(query.patronymic)[0]))
    pattern = r"\s*\.\s*".join(initials)
    if re.search(rf"(?<!\w){last_name}\s+{pattern}(?!\w)", normalized):
        return "Совпали фамилия и инициалы"
    return None


def _participant_matches(parties: str, query: SellerQuery) -> bool:
    return _participant_match_basis(parties, query) is not None


def _role_description(matches: list[tuple[str | None, str]]) -> tuple[str, str | None]:
    if len(matches) != 1 or matches[0][0] is None:
        return UNKNOWN_ROLE, None
    label = matches[0][0]
    role = ROLE_NAMES[label]
    return f"Возможное совпадение: {role}", label.capitalize()


def _moscow_participants(parties: Tag, query: SellerQuery) -> list[tuple[str | None, str]]:
    parts = []
    for node in parties.descendants:
        if isinstance(node, NavigableString):
            parts.append(str(node).strip())
        elif isinstance(node, Tag) and node.name in {"br", "li", "p", "div"}:
            parts.append("|")
    text = " ".join(part for part in parts if part)
    prefix_roles = list(ROLE_PREFIX.finditer(text))
    matches: list[tuple[str | None, str]] = []
    delimiter = r"\s*[;,|]\s*|\s+[—–]\s+"
    if prefix_roles:
        # Preserve text before the first marked group as an unlabelled participant.
        for value in re.split(delimiter, text[:prefix_roles[0].start()]):
            if _participant_matches(value, query):
                matches.append((None, value))
        for index, role in enumerate(prefix_roles):
            end = prefix_roles[index + 1].start() if index + 1 < len(prefix_roles) else len(text)
            segment = text[role.end():end]
            for value in re.split(delimiter, segment):
                if _participant_matches(value, query):
                    label = _normalized(role[1])
                    # Individual labels are valid only on their own line.
                    if "|" in segment and label in {"истец", "ответчик", "третье лицо", "заявитель"}:
                        if not _participant_matches(segment.split("|", 1)[0], query):
                            label = None
                    matches.append((label, value))
        return matches

    for value in re.split(delimiter, text):
        if _participant_matches(value, query):
            suffix = re.search(r"\(([^()]*)\)\s*$", value)
            label = _normalized(suffix[1]) if suffix else None
            matches.append((label if label in ROLE_NAMES else None, value))
    if not matches and _participant_matches(text, query):
        matches.append((None, text))
    return matches


def parse_sudrf_findings(html: str, query: SellerQuery) -> list[Finding]:
    findings, _ = _parse_moscow_rows(html, query)
    return findings


def _parse_moscow_rows(html: str, query: SellerQuery) -> tuple[list[Finding], bool]:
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
    first_decision_column = _column(headers, "решение первой инстанции")
    appeal_decision_column = _column(headers, "решение апелляционной инстанции")
    assert case_column is not None and parties_column is not None
    findings: list[Finding] = []
    data_rows = 0
    unparsed = 0

    for row in result_table.find_all("tr")[1:]:
        cells = row.find_all("td", recursive=False)
        if len(cells) <= max(case_column, parties_column):
            unparsed += bool(cells)
            continue
        data_rows += 1

        def cell(index: int | None) -> str:
            return _text(cells[index]) if index is not None and index < len(cells) else ""

        parties = cell(parties_column)
        matches = _moscow_participants(cells[parties_column], query)
        if not matches:
            unparsed += 1
            continue
        category = cell(category_column)
        hearing = cell(hearing_column)
        hearing_date = _date(hearing)
        detail_link = cells[case_column].find("a", class_="detailsLink")
        href = detail_link.get("href") if isinstance(detail_link, Tag) else None
        if not isinstance(href, str) or CASE_DETAILS_PATH.fullmatch(href) is None:
            unparsed += 1
            continue
        role, group = _role_description(matches)
        excerpt = f"Стороны: {parties}"
        if category:
            excerpt += f"; категория: {category}"
        findings.append(
            Finding(
                source=SourceName.SUDRF,
                kind=FindingKind.COURT_CASE_GENERAL,
                title="Найдено гражданское дело первой инстанции, похожее на данные продавца",
                date=hearing_date,
                status=cell(state_column) or cell(stage_column) or "Состояние дела не указано",
                case_number=cell(case_column) or None,
                court_or_authority="Суды общей юрисдикции города Москвы",
                url=ORIGIN + href,
                match_confidence=MatchConfidence.LOW,
                match_basis="Совпадение по имени или инициалам участника",
                court_role=role,
                participant_group=group,
                category=category or None,
                stage=cell(stage_column) or None,
                origin=MOSCOW_ORIGIN,
                court_hearing=hearing if hearing_date else None,
                court_first_decision=cell(first_decision_column) or None,
                court_appeal_decision=cell(appeal_decision_column) or None,
                raw_excerpt=excerpt[:1000],
            )
        )

    if data_rows and not findings:
        raise SudrfParseError("Не удалось безопасно сопоставить стороны дела с входными данными")
    if not data_rows:
        raise SudrfParseError("Таблица московского портала не содержит распознанных строк")
    return findings, bool(unparsed)


def parse_reputation_findings(html: str, query: SellerQuery) -> list[Finding]:
    """Parse the current server-rendered result page, without pagination."""
    findings, _ = _parse_reputation_rows(html, query)
    return findings


def _parse_reputation_rows(html: str, query: SellerQuery) -> tuple[list[Finding], bool]:
    soup = BeautifulSoup(html, "html.parser")
    cards = [
        card
        for card in soup.select(".srch-p-search__list .srch-card__affairs")
        if isinstance(card, Tag)
    ]
    if not cards:
        if is_reputation_not_found(html):
            return [], False
        raise SudrfParseError("На странице агрегатора не найдены карточки дел или подтверждённый пустой ответ")

    findings: list[Finding] = []
    unparsed = 0
    for card in cards:
        fields: dict[str, list[str]] = {}
        for item in card.select("ul.srch-card__affairs-list li"):
            if not isinstance(item, Tag):
                continue
            label = _text(item.find("span")).rstrip(":").strip()
            values = [_text(value) for value in item.find_all("p") if _text(value)]
            if label:
                fields.setdefault(_normalized(label), []).extend(values)

        matches = [
            (label, value, basis)
            for label in ("истцы", "ответчики", "другие участники")
            for value in fields.get(label, [])
            if (basis := _participant_match_basis(value, query))
        ]
        if not matches:
            unparsed += 1
            continue

        detail_link = card.find("a", href=re.compile(r"^/sudrf/\d+/?$"))
        href = detail_link.get("href") if isinstance(detail_link, Tag) else None
        if not isinstance(href, str) or re.fullmatch(r"/sudrf/\d+/?", href) is None:
            unparsed += 1
            continue

        def first_value(*labels: str) -> str:
            return next((fields[label][0] for label in labels if fields.get(label)), "")

        category = first_value("категория")
        role, group = _role_description([(label, value) for label, value, _ in matches])
        several = len(matches) != 1
        participant = "несколько похожих участников" if several else f"совпавший участник: {matches[0][1]}"
        excerpt = (
            f"{REPUTATION_PROVIDER}; {participant}"
            + (f"; категория: {category}" if category else "")
            + ". Требуется проверить личность и сведения в официальном источнике"
        )
        findings.append(
            Finding(
                source=SourceName.SUDRF,
                kind=FindingKind.COURT_CASE_GENERAL,
                title="Сторонний агрегатор содержит судебное дело с похожим участником",
                date=_date(first_value("регистрация")),
                status=first_value("статус") or "Статус дела не указан",
                case_number=_text(card.find("h3")) or None,
                court_or_authority=first_value("суд") or "Суд не указан агрегатором",
                url=REPUTATION_ORIGIN + href,
                match_confidence=MatchConfidence.LOW,
                match_basis="Найдено несколько похожих участников" if several else matches[0][2],
                court_role=role,
                participant_group=group,
                category=category or None,
                stage=first_value("стадия") or None,
                origin=REPUTATION_PROVIDER,
                court_date_label="Дата регистрации",
                court_subject=first_value("предмет требования", "предмет спора", "предмет иска", "предмет") or None,
                court_outcome=first_value("результат рассмотрения", "итог рассмотрения", "решение") or None,
                raw_excerpt=excerpt[:1000],
            )
        )

    if not findings:
        raise SudrfParseError("В карточках агрегатора не удалось безопасно сопоставить участников с входными данными")
    return findings, bool(unparsed)


class MoscowSudrfAdapter(SourceAdapter):
    """Combined regional search; the historical class name is kept for compatibility."""

    name = SourceName.SUDRF
    manual_url = MANUAL_URL
    coverage = "Москва — официальный портал; другие регионы — сторонний агрегатор «Репутация»; текущая страница, не все суды и категории"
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
            raise ValueError("Для судебного адаптера нужен контакт проекта без переводов строк")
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
        all_regions = "-1" in query.regions
        include_moscow = all_regions or "77" in query.regions
        reputation_regions = [] if all_regions else [region for region in query.regions if region != "77"]
        include_reputation = all_regions or bool(reputation_regions)

        client = self._client_factory()
        try:
            searches = []
            if include_moscow:
                searches.append(self._search_moscow(client, query))
            if include_reputation:
                searches.append(self._search_reputation(client, query, reputation_regions))
            outcomes = await asyncio.gather(*searches)
            return self._combine_outcomes(outcomes)
        finally:
            await client.aclose()

    async def _search_moscow(self, client: httpx.AsyncClient, query: SellerQuery) -> _SearchOutcome:
        label = "Москва, официальный портал"
        try:
            response = await self._get(client, query)
            html = response.text
            search_form = BeautifulSoup(html, "html.parser").find("form", id="searchForm")
            if isinstance(search_form, Tag) and "captcha" in str(search_form).lower():
                return _SearchOutcome(
                    label,
                    SourceStatus.UNAVAILABLE,
                    "Московский судебный портал запросил проверку в форме поиска; выполните её на официальном сайте",
                    [],
                )
            if is_not_found(html):
                return _SearchOutcome(
                    label,
                    SourceStatus.NOT_FOUND,
                    "Официальный портал Москвы сообщил об отсутствии гражданских дел первой инстанции по указанному участнику",
                    [],
                )
            findings, incomplete = _parse_moscow_rows(html, query)
            return _SearchOutcome(
                label,
                SourceStatus.OK,
                f"Официальный портал Москвы: сопоставлено записей на текущей странице — {len(findings)}; только гражданские дела первой инстанции",
                findings,
                incomplete,
            )
        except SudrfUnavailableError as exc:
            return _SearchOutcome(label, SourceStatus.UNAVAILABLE, str(exc), [])
        except (SudrfParseError, httpx.HTTPError, ValueError, TypeError):
            return _SearchOutcome(
                label,
                SourceStatus.ERROR,
                "Московский судебный портал изменил формат ответа; проверьте дело на официальном сайте",
                [],
            )

    async def _search_reputation(
        self,
        client: httpx.AsyncClient,
        query: SellerQuery,
        regions: list[str],
    ) -> _SearchOutcome:
        label = "Репутация, сторонний агрегатор"
        try:
            response = await self._get_reputation(client, query, regions)
            html = response.text
            if self._has_captcha(html):
                return _SearchOutcome(
                    label,
                    SourceStatus.UNAVAILABLE,
                    "Сторонний агрегатор запросил капчу; автоматический поиск остановлен",
                    [],
                )
            findings, incomplete = _parse_reputation_rows(html, query)
            if not findings:
                return _SearchOutcome(
                    label,
                    SourceStatus.NOT_FOUND,
                    "Сторонний агрегатор «Репутация» сообщил об отсутствии дел по выбранным регионам на текущей странице",
                    [],
                )
            return _SearchOutcome(
                label,
                SourceStatus.OK,
                f"Сторонний агрегатор «Репутация»: сопоставлено записей на текущей странице — {len(findings)}; требуется проверка личности и официального источника",
                findings,
                incomplete,
            )
        except SudrfUnavailableError as exc:
            return _SearchOutcome(label, SourceStatus.UNAVAILABLE, str(exc), [])
        except (SudrfParseError, httpx.HTTPError, ValueError, TypeError):
            return _SearchOutcome(
                label,
                SourceStatus.ERROR,
                "Сторонний агрегатор изменил формат ответа или не позволил безопасно сопоставить участника; отсутствие дел не подтверждено",
                [],
            )

    @staticmethod
    def _has_captcha(html: str) -> bool:
        soup = BeautifulSoup(html, "html.parser")
        return soup.select_one(
            '[class*="captcha" i], [id*="captcha" i], input[name*="captcha" i], iframe[src*="captcha" i]'
        ) is not None

    def _combine_outcomes(self, outcomes: list[_SearchOutcome]) -> SourceState:
        if len(outcomes) == 1:
            outcome = outcomes[0]
            return self._state(outcome.status, outcome.message, findings=outcome.findings, incomplete=outcome.incomplete)

        findings: list[Finding] = []
        seen: set[tuple[str, str, str]] = set()
        for outcome in outcomes:
            for finding in outcome.findings:
                key = (
                    _normalized(finding.case_number or ""),
                    _normalized(finding.court_or_authority or ""),
                    finding.url,
                )
                if key not in seen:
                    seen.add(key)
                    findings.append(finding)

        messages = [f"{outcome.label}: {outcome.message}" for outcome in outcomes]
        failed = [outcome for outcome in outcomes if outcome.status not in {SourceStatus.OK, SourceStatus.NOT_FOUND}]
        if findings:
            status = SourceStatus.OK
            prefix = f"Сопоставлено уникальных записей на текущих страницах: {len(findings)}. Проверка частичная; возможны тёзки. "
        elif all(outcome.status is SourceStatus.NOT_FOUND for outcome in outcomes):
            status = SourceStatus.NOT_FOUND
            prefix = "Оба поисковых ответа успешно распознаны; находок на текущих страницах нет. Это не полная проверка всех судов и категорий. "
        elif any(outcome.status is SourceStatus.ERROR for outcome in outcomes):
            status = SourceStatus.ERROR
            prefix = "Часть судебных источников не проверена; отсутствие дел не подтверждено. "
        else:
            status = SourceStatus.UNAVAILABLE
            prefix = "Часть судебных источников недоступна; отсутствие дел не подтверждено. "
        incomplete = bool(failed) or any(outcome.incomplete for outcome in outcomes)
        if incomplete:
            prefix += "Есть неполученные ответы. "
        return self._state(status, prefix + " ".join(messages), findings=findings, incomplete=incomplete)

    async def _get(self, client: httpx.AsyncClient, query: SellerQuery) -> httpx.Response:
        params = {"formType": "shortForm", "participant": participant_name(query)}
        return await self._request(
            client,
            MANUAL_URL,
            params=params,
            allowed_host=ALLOWED_HOST,
            service_name="Московский судебный портал",
        )

    async def _get_reputation(
        self,
        client: httpx.AsyncClient,
        query: SellerQuery,
        regions: list[str],
    ) -> httpx.Response:
        params: list[tuple[str, str]] = [("query", full_participant_name(query))]
        params.extend(("region", region) for region in regions)
        return await self._request(
            client,
            REPUTATION_SEARCH_URL,
            params=params,
            allowed_host=REPUTATION_ALLOWED_HOST,
            service_name="Сторонний агрегатор «Репутация»",
        )

    async def _request(
        self,
        client: httpx.AsyncClient,
        url: str,
        *,
        params: dict[str, str] | list[tuple[str, str]],
        allowed_host: str,
        service_name: str,
    ) -> httpx.Response:
        for attempt in range(2):
            try:
                response = await client.get(url, params=params)
            except (httpx.ConnectTimeout, httpx.ConnectError) as exc:
                if attempt == 0:
                    await asyncio.sleep(0.5)
                    continue
                raise SudrfUnavailableError(f"{service_name}: не удалось установить соединение; повторите позже") from exc
            except (httpx.TimeoutException, httpx.TransportError) as exc:
                if attempt == 0:
                    await asyncio.sleep(0.5)
                    continue
                raise SudrfUnavailableError(f"{service_name}: ответ не получен; повторите позже") from exc
            if response.status_code in {502, 503, 504} and attempt == 0:
                await asyncio.sleep(0.5)
                continue
            if len(response.content) > MAX_RESPONSE_BYTES:
                raise SudrfParseError(f"{service_name}: ответ превышает допустимый размер")
            if response.status_code == 403:
                raise SudrfUnavailableError(f"{service_name}: доступ отклонён; автоматический поиск остановлен")
            if response.status_code == 429:
                raise SudrfUnavailableError(f"{service_name}: частота запросов ограничена; повторите позже")
            if response.status_code != 200:
                raise SudrfUnavailableError(f"{service_name}: недоступен (HTTP {response.status_code})")
            if response.url.host != allowed_host or response.url.scheme != "https":
                raise SudrfParseError(f"{service_name}: получен недопустимый адрес ответа")
            return response
        raise SudrfUnavailableError(f"{service_name}: ответ не получен")
