from __future__ import annotations

import asyncio
import json
import re
import secrets
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from typing import TYPE_CHECKING, Any
from urllib.parse import parse_qs, urlsplit

from app.models import (
    BankruptcyStatus,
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

if TYPE_CHECKING:
    from playwright.async_api import Browser, BrowserContext, Page, Playwright, Response

MANUAL_URL = "https://bankrot.fedresurs.ru/bankrupts"
PERSON_CARD_URL = "https://fedresurs.ru/persons"
GUID_PATTERN = re.compile(
    r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}",
    re.IGNORECASE,
)
ALLOWED_HOST = "bankrot.fedresurs.ru"
SEARCH_PATH = "/backend/prsnbankrupts"
MAX_RESPONSE_BYTES = 5 * 1024 * 1024
MAX_BROWSER_SESSIONS = 3


class FedresursParseError(RuntimeError):
    """The browser received a response that cannot be interpreted safely."""


def parse_fedresurs_cookie(value: str) -> list[dict[str, str]]:
    candidate = value.strip()
    if candidate.lower().startswith("cookie:"):
        candidate = candidate[7:].lstrip()
    if not candidate:
        return []
    if "\r" in candidate or "\n" in candidate:
        raise ValueError("SELLERCHECK_FEDRESURS_COOKIE должна быть задана одной строкой")

    cookies: list[dict[str, str]] = []
    for part in candidate.split(";"):
        name, separator, cookie_value = part.strip().partition("=")
        name = name.strip()
        cookie_value = cookie_value.strip()
        valid_name = re.fullmatch(r"[!#$%&'*+\-.^_`|~0-9A-Za-z]+", name)
        if not separator or not valid_name or any(ord(char) < 0x20 or ord(char) == 0x7F for char in cookie_value):
            raise ValueError("SELLERCHECK_FEDRESURS_COOKIE должна иметь формат имя=значение или Cookie: имя=значение")
        cookies.append({"name": name, "value": cookie_value, "url": f"https://{ALLOWED_HOST}"})
    return cookies


@dataclass
class _BrowserSession:
    context: BrowserContext
    page: Page
    query: SellerQuery
    search_term: str
    expires_at: datetime
    payload: dict[str, Any] | None = None
    response_error: str | None = None
    capture_tasks: set[asyncio.Task[None]] = field(default_factory=set)


def _normalized(value: str) -> str:
    return " ".join(value.lower().replace("ё", "е").split())


def _string(record: dict[str, Any], *keys: str) -> str | None:
    for key in keys:
        value = record.get(key)
        if isinstance(value, str) and value.strip():
            return " ".join(value.split())
    return None


def _date(value: str | None) -> date | None:
    if not value:
        return None
    candidate = value.strip()
    try:
        if re.fullmatch(r"\d{2}\.\d{2}\.\d{4}", candidate):
            return datetime.strptime(candidate, "%d.%m.%Y").date()
        return datetime.fromisoformat(candidate.replace("Z", "+00:00")).date()
    except ValueError:
        return None


def parse_fedresurs_payload(payload: Any, query: SellerQuery) -> tuple[int, list[Finding]]:
    total, findings, _ = parse_fedresurs_search(payload, query)
    return total, findings


def parse_fedresurs_search(payload: Any, query: SellerQuery) -> tuple[int, list[Finding], bool]:
    if not isinstance(payload, dict) or isinstance(payload.get("total"), bool) or not isinstance(payload.get("total"), int):
        raise FedresursParseError("В ответе ЕФРСБ отсутствует корректное число записей")
    total = payload["total"]
    page_data = payload.get("pageData")
    if total < 0 or not isinstance(page_data, list) or len(page_data) > total:
        raise FedresursParseError("ЕФРСБ вернула неожиданную структуру списка")
    if total == 0:
        if page_data:
            raise FedresursParseError("ЕФРСБ вернула противоречивый пустой результат")
        return 0, [], False
    if not page_data:
        raise FedresursParseError("ЕФРСБ сообщила о записях, но не вернула текущую страницу")

    expected_names = [query.last_name, query.first_name]
    if query.patronymic:
        expected_names.append(query.patronymic)
    expected_names = [_normalized(value) for value in expected_names]
    name_prefix = " ".join(expected_names)
    findings: list[Finding] = []
    unrelated = 0

    for item in page_data:
        if not isinstance(item, dict):
            raise FedresursParseError("Запись ЕФРСБ имеет неподдерживаемый формат")
        nested = item.get("data")
        if nested is not None and not isinstance(nested, dict):
            raise FedresursParseError("Сведения должника ЕФРСБ имеют неподдерживаемый формат")
        record = {**item, **(nested or {})}
        fio = _string(record, "fio", "fullName", "name") or " ".join(
            filter(None, [_string(record, "lastName"), _string(record, "firstName"), _string(record, "middleName")])
        )
        normalized_fio = _normalized(fio)
        record_inn = _string(record, "inn", "INN")
        birth_date = _date(_string(record, "birthDate", "birthdate", "birth_date"))
        names_match = normalized_fio == name_prefix or (
            not query.patronymic and normalized_fio.startswith(f"{name_prefix} ")
        )

        if query.inn and record_inn:
            if record_inn != query.inn:
                unrelated += 1
                continue
            if birth_date and birth_date != query.birth_date:
                confidence = MatchConfidence.LOW
                match_basis = "Совпал ИНН, но дата рождения в ЕФРСБ отличается"
            elif normalized_fio and not names_match:
                confidence = MatchConfidence.LOW
                match_basis = "Совпал ИНН, но имя в ЕФРСБ отличается"
            else:
                confidence = MatchConfidence.HIGH
                match_basis = "Совпал ИНН"
        else:
            if birth_date and birth_date != query.birth_date:
                unrelated += 1
                continue
            if not names_match:
                continue
            confidence = MatchConfidence.MEDIUM if birth_date else MatchConfidence.LOW
            match_basis = (
                "Совпали ФИО и дата рождения; требуется ручная проверка"
                if birth_date
                else "Совпадение только по ФИО; запись может относиться к тёзке"
            )

        legal_case = record.get("lastLegalCase")
        if legal_case is not None and not isinstance(legal_case, dict):
            legal_case = None
        case = legal_case or {}
        case_number = _string(case, "number", "caseNumber", "caseNo")
        case_status = _string(case, "status", "statusName")
        modified = _date(_string(record, "dateLastModif", "dateLastModified", "date"))
        debtor_guid = _string(record, "guid", "Guid", "GUID")
        card_url = (
            f"{PERSON_CARD_URL}/{debtor_guid}"
            if debtor_guid and GUID_PATTERN.fullmatch(debtor_guid)
            else MANUAL_URL
        )
        findings.append(
            Finding(
                source=SourceName.FEDRESURS,
                kind=FindingKind.BANKRUPTCY_NOTICE,
                title="Найдена карточка в ЕФРСБ, похожая на данные продавца",
                date=modified,
                status=case_status or "Запись ЕФРСБ; статус дела проверяется на официальном сайте",
                case_number=case_number,
                court_or_authority="ЕФРСБ / Федресурс",
                url=card_url,
                match_confidence=confidence,
                raw_excerpt=match_basis,
                match_basis=match_basis,
                bankruptcy_status=_site_bankruptcy_status(case_status),
                origin="ЕФРСБ / Федресурс",
            )
        )

    if not findings and unrelated == len(page_data) == total:
        return 0, [], False
    if not findings:
        raise FedresursParseError("Не удалось безопасно сопоставить записи ЕФРСБ с входными данными")
    unparsed = len(page_data) != len(findings) + unrelated
    return total, findings, unparsed


def _site_bankruptcy_status(status: str | None) -> BankruptcyStatus:
    value = _normalized(status or "")
    if value in {"active", "в производстве", "процедура действует", "процедура введена"}:
        return BankruptcyStatus.ACTIVE
    if value in {
        "closed", "completed", "terminated", "завершено", "прекращено",
        "производство по делу завершено", "производство по делу прекращено",
    }:
        return BankruptcyStatus.CLOSED
    return BankruptcyStatus.UNKNOWN


class FedresursBrowserAdapter(SourceAdapter):
    name = SourceName.FEDRESURS
    manual_url = MANUAL_URL
    coverage = "Официальный поиск ЕФРСБ в отдельном окне Edge; ручной запуск; текущая страница результата"
    demo = False
    partial_coverage = True

    def __init__(
        self,
        *,
        channel: str = "msedge",
        automatic: bool = False,
        session_cookie: str = "",
        session_ttl: timedelta = timedelta(minutes=15),
    ) -> None:
        if channel not in {"msedge", "chromium"}:
            raise ValueError("SELLERCHECK_FEDRESURS_BROWSER_CHANNEL должен быть msedge или chromium")
        self.channel = channel
        self.automatic = automatic
        self.session_cookies = parse_fedresurs_cookie(session_cookie)
        self.automatic_result_timeout = 12.0
        self.coverage = (
            "Официальный поиск ЕФРСБ в отдельном окне Edge; автоматический запуск с ручным fallback; текущая страница результата"
            if automatic
            else "Официальный поиск ЕФРСБ в отдельном окне Edge; ручной запуск; текущая страница результата"
        )
        self.session_ttl = session_ttl
        self._playwright: Playwright | None = None
        self._browser: Browser | None = None
        self._browser_lock = asyncio.Lock()
        self._sessions: dict[str, _BrowserSession] = {}

    def _state(self, status: SourceStatus, message: str, **kwargs: Any) -> SourceState:
        finished = status not in {SourceStatus.PENDING, SourceStatus.CAPTCHA_REQUIRED, SourceStatus.MANUAL_REQUIRED}
        return SourceState(
            source=self.name,
            status=status,
            message=message,
            finished_at=utcnow() if finished else None,
            manual_url=self.manual_url,
            coverage=self.coverage,
            demo=False,
            partial_coverage=self.partial_coverage,
            **kwargs,
        )

    def _manual_state(self, token: str, message: str) -> SourceState:
        return self._state(SourceStatus.MANUAL_REQUIRED, message, action_token=token)

    async def _ensure_browser(self) -> Browser:
        async with self._browser_lock:
            if self._browser and self._browser.is_connected():
                return self._browser
            if self._playwright is None:
                from playwright.async_api import async_playwright

                self._playwright = await async_playwright().start()
            self._browser = await self._playwright.chromium.launch(channel=self.channel, headless=False)
            return self._browser

    @staticmethod
    def _search_term(query: SellerQuery) -> str:
        return query.inn or " ".join(filter(None, [query.last_name, query.first_name, query.patronymic]))

    async def start(self, query: SellerQuery) -> SourceState:
        await self.cleanup_expired()
        if len(self._sessions) >= MAX_BROWSER_SESSIONS:
            return self._state(SourceStatus.UNAVAILABLE, "Уже открыты три браузерные проверки; завершите или удалите одну из них")
        context: BrowserContext | None = None
        try:
            browser = await self._ensure_browser()
            context = await browser.new_context(locale="ru-RU")
            if self.session_cookies:
                await context.add_cookies(self.session_cookies)
            page = await context.new_page()
            response = await page.goto(MANUAL_URL, wait_until="domcontentloaded", timeout=20_000)
            if response is None:
                await context.close()
                return self._state(SourceStatus.UNAVAILABLE, "Федресурс не вернул ответ в открытом браузере")
            if response.status == 403:
                await context.close()
                return self._state(SourceStatus.UNAVAILABLE, "Федресурс отказал в доступе (HTTP 403); автоматический обход не выполняется")
            if response.status == 429:
                await context.close()
                return self._state(SourceStatus.UNAVAILABLE, "Федресурс ограничил частоту запросов; повторите позже")
            if response.status != 200:
                await context.close()
                return self._state(SourceStatus.UNAVAILABLE, f"Федресурс недоступен в браузере (HTTP {response.status})")

            session = _BrowserSession(
                context=context,
                page=page,
                query=query,
                search_term=self._search_term(query),
                expires_at=utcnow() + self.session_ttl,
            )
            page.on("response", lambda item: self._response_received(session, item))
            await self._fill_search(session)
            token = secrets.token_urlsafe(32)
            self._sessions[token] = session
            if not self.automatic:
                return self._manual_state(
                    token,
                    "В отдельном окне Edge проверьте заполненный запрос, пройдите проверку сайта, если она появится, и нажмите поиск. После загрузки результата вернитесь сюда и нажмите «Считать результаты»",
                )
            return await self._start_automatic_search(token, session)
        except asyncio.CancelledError:
            if context:
                await context.close()
            raise
        except Exception:
            if context:
                await context.close()
            return self._state(SourceStatus.UNAVAILABLE, "Не удалось открыть форму Федресурса в Edge; проверьте установку Playwright и браузера")

    async def _start_automatic_search(self, token: str, session: _BrowserSession) -> SourceState:
        if not await self._click_search(session):
            return self._manual_state(
                token,
                "Не удалось автоматически нажать поиск. В открытом окне Edge пройдите проверку сайта, если она появилась, нажмите «Найти», затем нажмите «Считать результаты»",
            )

        loop = asyncio.get_running_loop()
        deadline = loop.time() + self.automatic_result_timeout
        while loop.time() < deadline:
            if session.payload is not None or session.response_error or session.page.is_closed():
                return await self.collect_manual(token)
            await asyncio.sleep(0.05)
        if session.capture_tasks:
            await asyncio.gather(*list(session.capture_tasks))
        if session.payload is not None or session.response_error or session.page.is_closed():
            return await self.collect_manual(token)
        return self._manual_state(
            token,
            "Поиск нажат автоматически, но ответ пока не получен. В окне Edge пройдите проверку сайта, если она появилась, дождитесь результата и нажмите «Считать результаты»",
        )

    async def _click_search(self, session: _BrowserSession) -> bool:
        try:
            form = session.page.locator('form:has(input[formcontrolname="searchString"])')
            await form.wait_for(state="visible", timeout=5_000)
            if await self._click_first_visible(form.locator('button[type="submit"]')):
                return True
            named_buttons = form.get_by_role("button", name=re.compile(r"^\s*(Найти|Поиск)\s*$", re.IGNORECASE))
            return await self._click_first_visible(named_buttons)
        except Exception:
            return False

    @staticmethod
    async def _click_first_visible(locator: Any) -> bool:
        for index in range(await locator.count()):
            button = locator.nth(index)
            if await button.is_visible():
                await button.click(timeout=5_000)
                return True
        return False

    async def _fill_search(self, session: _BrowserSession) -> bool:
        try:
            field_locator = session.page.locator('input[formcontrolname="searchString"]')
            await field_locator.wait_for(state="visible", timeout=5_000)
            if not await field_locator.input_value():
                await field_locator.fill(session.search_term)
            return True
        except Exception:
            return False

    def _response_received(self, session: _BrowserSession, response: Response) -> None:
        target = urlsplit(response.url)
        params = parse_qs(target.query)
        if (
            target.scheme != "https"
            or target.hostname != ALLOWED_HOST
            or target.path != SEARCH_PATH
            or params.get("searchString") != [session.search_term]
        ):
            return
        task = asyncio.create_task(self._capture_response(session, response))
        session.capture_tasks.add(task)
        task.add_done_callback(session.capture_tasks.discard)

    async def _capture_response(self, session: _BrowserSession, response: Response) -> None:
        try:
            body = await response.body()
            if len(body) > MAX_RESPONSE_BYTES:
                raise FedresursParseError("Ответ ЕФРСБ превышает допустимый размер")
            if response.status == 403:
                session.response_error = "Федресурс отказал в доступе к поиску (HTTP 403); результат не получен"
                return
            if response.status == 429:
                session.response_error = "Федресурс ограничил частоту поисковых запросов; повторите позже"
                return
            if response.status != 200:
                session.response_error = f"Поиск ЕФРСБ недоступен (HTTP {response.status}); результат не получен"
                return
            payload = json.loads(body)
            if not isinstance(payload, dict):
                raise FedresursParseError("ЕФРСБ вернула неожиданный формат вместо объекта")
            session.payload = payload
            session.response_error = None
        except asyncio.CancelledError:
            raise
        except (FedresursParseError, UnicodeDecodeError, json.JSONDecodeError):
            session.payload = None
            session.response_error = "ЕФРСБ изменила формат ответа; результат не считан"
        except Exception:
            session.payload = None
            session.response_error = "Не удалось прочитать ответ ЕФРСБ из открытого браузера"

    async def collect_manual(self, token: str) -> SourceState:
        await self.cleanup_expired()
        session = self._sessions.get(token)
        if session is None:
            return self._state(SourceStatus.ERROR, "Браузерная сессия истекла или недействительна; начните новую проверку")
        if session.capture_tasks:
            await asyncio.gather(*list(session.capture_tasks))
        if session.payload is not None:
            try:
                total, findings, incomplete = parse_fedresurs_search(session.payload, session.query)
            except FedresursParseError:
                await self._close_session(token)
                return self._state(SourceStatus.ERROR, "Не удалось безопасно разобрать ответ ЕФРСБ; проверьте результат на официальном сайте")
            await self._close_session(token)
            if total == 0:
                return self._state(SourceStatus.NOT_FOUND, "ЕФРСБ сообщила об отсутствии записей по запросу в открытом браузере")
            return self._state(
                SourceStatus.OK,
                f"ЕФРСБ сообщила о записях: {total}; безопасно сопоставлено на текущей странице: {len(findings)}",
                findings=findings,
                incomplete=incomplete,
            )
        if session.response_error:
            message = session.response_error
            await self._close_session(token)
            return self._state(SourceStatus.UNAVAILABLE, message)
        if session.page.is_closed():
            await self._close_session(token)
            return self._state(SourceStatus.UNAVAILABLE, "Окно Федресурса было закрыто до получения результата")
        await self._fill_search(session)
        return self._manual_state(
            token,
            "Ответ по исходному запросу пока не получен. В окне Edge нажмите поиск и дождитесь результата, не меняя ФИО или ИНН; затем повторите считывание",
        )

    async def _close_session(self, token: str) -> None:
        session = self._sessions.pop(token, None)
        if session is None:
            return
        tasks = list(session.capture_tasks)
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        await session.context.close()

    async def discard_manual(self, token: str) -> None:
        await self._close_session(token)

    async def cleanup_expired(self) -> None:
        now = datetime.now(timezone.utc)
        expired = [token for token, session in self._sessions.items() if session.expires_at <= now]
        for token in expired:
            await self._close_session(token)

    async def close(self) -> None:
        for token in list(self._sessions):
            await self._close_session(token)
        try:
            if self._browser:
                await self._browser.close()
        finally:
            self._browser = None
            if self._playwright:
                await self._playwright.stop()
                self._playwright = None
