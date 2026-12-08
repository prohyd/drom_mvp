from __future__ import annotations

import asyncio
import base64
import binascii
import json
import re
import secrets
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from typing import Any
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit, urlunsplit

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
from app.sources.captcha import CaptchaSolveError, ImageCaptchaSolver

MANUAL_URL = "https://fssp.gov.ru/iss/ip"
SEARCH_URL = "https://is-go.fssp.gov.ru/ajax_search"
ALLOWED_HOST = "is-go.fssp.gov.ru"
CALLBACK = "sellercheck"
# Current public nscript.js adds this field before submitting the captcha form.
FORM_TOKEN = "eb6237r6793v6f"
MAX_RESPONSE_BYTES = 5 * 1024 * 1024
MAX_CAPTCHA_BYTES = 256 * 1024
MAX_CAPTCHA_ATTEMPTS = 5
DATE_PATTERN = re.compile(r"\b\d{2}\.\d{2}\.\d{4}\b")
CASE_PATTERN = re.compile(r"(?<![\d/])\d+(?:/\d+){2,3}(?:-ИП)?(?![\d/])", re.IGNORECASE)
AMOUNT_PATTERN = re.compile(
    r"(?<!\d)((?:\d{1,3}(?:[ \u00a0]\d{3})+|\d+)(?:[,.]\d{2})?)\s*(?:₽|руб(?:\.|ля|лей)?)",
    re.IGNORECASE,
)
DATA_IMAGE_PATTERN = re.compile(r"data:image/(png|jpeg|gif|webp);base64,([A-Za-z0-9+/=\s]+)", re.IGNORECASE)


class FsspParseError(RuntimeError):
    """The source returned a response that cannot be interpreted safely."""


class FsspUnavailableError(RuntimeError):
    """The source is unavailable or refused the request."""


@dataclass
class _CaptchaDetails:
    continuation_url: str
    code_id: str
    image: str


@dataclass
class _CaptchaSession:
    client: httpx.AsyncClient
    query: SellerQuery
    continuation_url: str
    code_id: str
    image: str
    expires_at: datetime
    attempts: int = 0


def _text(node: Tag | None) -> str:
    if node is None:
        return ""
    return " ".join(node.get_text(" ", strip=True).split())


def _normalized(value: str) -> str:
    return " ".join(value.lower().replace("ё", "е").split())


def decode_fssp_response(body: str) -> str:
    """Decode JSON or JSONP without executing the callback."""
    if len(body.encode("utf-8")) > MAX_RESPONSE_BYTES:
        raise FsspParseError("Ответ ФССП превышает допустимый размер")
    stripped = body.strip()
    if not stripped:
        raise FsspParseError("ФССП вернула пустой ответ")
    if stripped.startswith("{"):
        candidate = stripped
    else:
        match = re.fullmatch(r"(?:[A-Za-z_$][\w$]*\s*)?\((.*)\)\s*;?", stripped, re.DOTALL)
        if not match:
            raise FsspParseError("ФССП вернула неожиданный формат вместо JSONP")
        candidate = match.group(1)
    try:
        payload: Any = json.loads(candidate)
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise FsspParseError("Не удалось разобрать JSON ответа ФССП") from exc
    if not isinstance(payload, dict) or not isinstance(payload.get("data"), str):
        raise FsspParseError("В ответе ФССП отсутствует HTML в поле data")
    return payload["data"]


def parse_captcha(html: str) -> _CaptchaDetails:
    soup = BeautifulSoup(html, "html.parser")
    form = soup.find("form", id="ncapcha")
    if not isinstance(form, Tag):
        raise FsspParseError("В ответе ФССП не найдена форма капчи")
    action = form.get("action")
    continuation = form.get("url")
    if not isinstance(action, str) or not isinstance(continuation, str):
        raise FsspParseError("Форма капчи ФССП не содержит адрес продолжения")
    target = urlsplit(urljoin(action, continuation))
    if (
        target.scheme != "https"
        or target.hostname != ALLOWED_HOST
        or target.path != "/ajax_search"
        or target.username
        or target.password
        or target.port not in {None, 443}
    ):
        raise FsspParseError("Форма капчи содержит недопустимый адрес продолжения")

    code_input = form.find("input", {"name": "code_id"})
    code_id = code_input.get("value") if isinstance(code_input, Tag) else None
    if not isinstance(code_id, str) or not code_id or len(code_id) > 512:
        raise FsspParseError("В форме капчи отсутствует code_id")
    if not isinstance(form.find("input", {"name": "code"}), Tag):
        raise FsspParseError("В форме капчи отсутствует поле для ручного ввода")

    image = form.find("img", id="capchaVisualImage")
    source = image.get("src") if isinstance(image, Tag) else None
    if not isinstance(source, str):
        raise FsspParseError("В форме капчи отсутствует изображение")
    match = DATA_IMAGE_PATTERN.fullmatch(source.strip())
    if not match:
        raise FsspParseError("Капча ФССП пришла в неподдерживаемом формате")
    try:
        encoded_image = re.sub(r"\s+", "", match.group(2))
        raw_image = base64.b64decode(encoded_image, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise FsspParseError("Не удалось прочитать изображение капчи") from exc
    if not raw_image or len(raw_image) > MAX_CAPTCHA_BYTES:
        raise FsspParseError("Изображение капчи имеет недопустимый размер")
    media_type = match.group(1).lower()
    normalized_image = f"data:image/{media_type};base64,{base64.b64encode(raw_image).decode('ascii')}"
    return _CaptchaDetails(urlunsplit(target), code_id, normalized_image)


def is_not_found(html: str) -> bool:
    text = _normalized(BeautifulSoup(html, "html.parser").get_text(" ", strip=True))
    return any(
        phrase in text
        for phrase in (
            "по вашему запросу ничего не найдено",
            "по вашему запросу не найдено записей",
            "по вашему запросу найдено 0 записей",
        )
    )


def _column(headers: list[str], phrase: str) -> int | None:
    for index, header in enumerate(headers):
        if phrase in _normalized(header):
            return index
    return None


def _date_from(value: str):
    match = DATE_PATTERN.search(value)
    if not match:
        return None
    try:
        return datetime.strptime(match.group(0), "%d.%m.%Y").date()
    except ValueError:
        return None


def _amount_from(match: re.Match[str]) -> Decimal | None:
    try:
        return Decimal(match.group(1).replace(" ", "").replace("\u00a0", "").replace(",", "."))
    except (InvalidOperation, ValueError):
        return None


def parse_fssp_findings(html: str, query: SellerQuery) -> list[Finding]:
    findings, _ = _parse_fssp_rows(html, query)
    return findings


def _parse_fssp_rows(html: str, query: SellerQuery) -> tuple[list[Finding], bool]:
    soup = BeautifulSoup(html, "html.parser")
    result_table: Tag | None = None
    headers: list[str] = []
    for table in soup.find_all("table"):
        first_row = table.find("tr")
        if not isinstance(first_row, Tag):
            continue
        candidate = [_text(cell) for cell in first_row.find_all("th", recursive=False)]
        if _column(candidate, "должник") is not None and _column(candidate, "исполнительное производство") is not None:
            result_table = table
            headers = candidate
            break
    if result_table is None:
        raise FsspParseError("В ответе ФССП не найдена таблица исполнительных производств")

    debtor_column = _column(headers, "должник")
    proceeding_column = _column(headers, "исполнительное производство")
    document_column = _column(headers, "реквизиты исполнительного документа")
    end_column = _column(headers, "дата, причина")
    subject_column = _column(headers, "предмет исполнения")
    department_column = _column(headers, "отдел судебных приставов")
    assert debtor_column is not None and proceeding_column is not None

    expected_names = [query.last_name, query.first_name]
    if query.patronymic:
        expected_names.append(query.patronymic)
    expected_names = [_normalized(name) for name in expected_names]
    expected_birth_date = query.birth_date.strftime("%d.%m.%Y")
    findings: list[Finding] = []
    data_rows = 0
    unparsed = 0

    for row in result_table.find_all("tr")[1:]:
        cells = row.find_all("td", recursive=False)
        if len(cells) <= max(debtor_column, proceeding_column):
            unparsed += bool(cells)
            continue
        data_rows += 1

        def cell(index: int | None) -> str:
            return _text(cells[index]) if index is not None and index < len(cells) else ""

        debtor = cell(debtor_column)
        normalized_debtor = _normalized(debtor)
        debtor_dates = DATE_PATTERN.findall(debtor)
        if debtor_dates and expected_birth_date not in debtor_dates:
            continue
        expected_full_name = " ".join(expected_names)
        if not re.search(rf"(?<!\w){re.escape(expected_full_name)}(?!\w)", normalized_debtor):
            unparsed += 1
            continue
        confidence = MatchConfidence.MEDIUM if expected_birth_date in debtor_dates else MatchConfidence.LOW

        proceeding = cell(proceeding_column)
        subject = cell(subject_column)
        end_status = cell(end_column)
        case_match = CASE_PATTERN.search(proceeding)
        case_number = case_match.group(0).upper() if case_match else None
        if not proceeding:
            unparsed += 1
            continue
        if case_number is None:
            unparsed += 1
        case_url = MANUAL_URL
        if case_number:
            case_url = f"{MANUAL_URL}?{urlencode({'is[extended]': '1', 'is[variant]': '3', 'is[ip_number]': case_number})}"
        amount_match = AMOUNT_PATTERN.search(subject)
        exact_amount = _amount_from(amount_match) if amount_match else None
        end_date = _date_from(end_status)
        debt_paid = None
        subject_normalized = _normalized(subject)
        if exact_amount is not None and exact_amount > 0 and re.search(
            r"\b(?:остаток задолженности|остаток долга|непогашенная задолженность|текущая задолженность)\b",
            subject_normalized,
        ):
            debt_paid = False
        elif exact_amount in {None, 0} and re.search(
            r"\b(?:долг|задолженность) (?:полностью )?погашен[а]?\b", subject_normalized
        ):
            debt_paid = True
        findings.append(
            Finding(
                source=SourceName.FSSP,
                kind=FindingKind.ENFORCEMENT_PROCEEDING,
                title="Найдено исполнительное производство, похожее на данные продавца",
                date=_date_from(proceeding) or _date_from(cell(document_column)),
                amount=int(exact_amount) if exact_amount is not None else None,
                amount_text=amount_match.group(0) if amount_match else None,
                status=end_status or "Дата окончания или прекращения не указана",
                enforcement_ended=True if end_date else None,
                debt_paid=debt_paid,
                case_number=case_number,
                court_or_authority=cell(department_column) or "ФССП России",
                url=case_url,
                match_confidence=confidence,
                match_basis="Совпали ФИО и дата рождения" if confidence is MatchConfidence.MEDIUM else "Совпадение по имени",
                origin="ФССП России",
                raw_excerpt=f"Предмет исполнения: {subject}" if subject else None,
            )
        )

    if unparsed and not findings:
        raise FsspParseError("Не удалось безопасно сопоставить строки результата с входными данными")
    if not data_rows:
        raise FsspParseError("Таблица ФССП не содержит распознанных строк")
    return findings, bool(unparsed)


class FsspAdapter(SourceAdapter):
    name = SourceName.FSSP
    manual_url = MANUAL_URL
    coverage = "Официальный банк данных исполнительных производств; выбранные регионы; ручная капча"
    demo = False
    # Two 20-second connection attempts plus backoff must finish before the outer cancellation.
    start_timeout = 50.0

    def __init__(
        self,
        contact: str,
        *,
        timeout: float = 20,
        session_ttl: timedelta = timedelta(minutes=15),
        min_request_interval: float = 1.0,
        captcha_solver: ImageCaptchaSolver | None = None,
        client_factory: Callable[[], httpx.AsyncClient] | None = None,
        proxy: str | None = None,
    ) -> None:
        contact = contact.strip()
        if not contact or len(contact) > 200 or "\r" in contact or "\n" in contact:
            raise ValueError("Для реального адаптера ФССП нужен контакт проекта без переводов строк")
        proxy = proxy.strip() if proxy else None
        if proxy:
            if len(proxy) > 2048 or "\r" in proxy or "\n" in proxy:
                raise ValueError("Некорректный адрес прокси ФССП")
            parsed_proxy = urlsplit(proxy)
            if (
                parsed_proxy.scheme not in {"http", "https"}
                or not parsed_proxy.hostname
                or parsed_proxy.path not in {"", "/"}
                or parsed_proxy.query
                or parsed_proxy.fragment
            ):
                raise ValueError("SELLERCHECK_FSSP_PROXY должен быть HTTP(S)-URL без пути и параметров")
            parsed_proxy.port  # Validate the port before the application starts.
        self.user_agent = f"SellerCheck/0.2 ({contact})"
        self.timeout = timeout
        self.session_ttl = session_ttl
        self.min_request_interval = min_request_interval
        self.captcha_solver = captcha_solver
        self.proxy = proxy
        if captcha_solver:
            self.coverage = (
                "Официальный банк данных исполнительных производств; выбранные регионы; "
                f"автоматическая капча через {captcha_solver.provider}, при ошибке — ручной ввод"
            )
            # Initial FSSP retry, solver upload/polling, and the final FSSP request.
            self.start_timeout = 3 * timeout + 2 * captcha_solver.timeout + captcha_solver.max_wait + 6
        self._client_factory = client_factory or self._create_client
        self._sessions: dict[str, _CaptchaSession] = {}
        self._throttle_lock = asyncio.Lock()
        self._last_request_at = 0.0

    def _create_client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            timeout=httpx.Timeout(self.timeout),
            follow_redirects=False,
            proxy=self.proxy,
            headers={
                "User-Agent": self.user_agent,
                "Accept": "application/json, text/javascript",
                "Referer": MANUAL_URL,
            },
        )

    @staticmethod
    def query_params(query: SellerQuery) -> list[tuple[str, str]]:
        params = [
            ("system", "ip"),
            ("is[extended]", "1"),
            ("nocache", "1"),
            ("is[variant]", "1"),
        ]
        regions = query.regions if "-1" in query.regions else query.regions[:10]
        params.extend((f"is[region_id][{index}]", region) for index, region in enumerate(regions))
        params.extend(
            [
                ("is[last_name]", query.last_name),
                ("is[first_name]", query.first_name),
                ("is[patronymic]", query.patronymic or ""),
                ("is[date]", query.birth_date.strftime("%d.%m.%Y")),
                ("callback", CALLBACK),
            ]
        )
        return params

    def _state(self, status: SourceStatus, message: str, **kwargs: Any) -> SourceState:
        finished = status not in {SourceStatus.PENDING, SourceStatus.CAPTCHA_REQUIRED}
        return SourceState(
            source=self.name,
            status=status,
            message=message,
            finished_at=utcnow() if finished else None,
            manual_url=self.manual_url,
            coverage=self.coverage,
            demo=False,
            **kwargs,
        )

    async def start(self, query: SellerQuery) -> SourceState:
        await self._cleanup_expired()
        client = self._client_factory()
        try:
            response = await self._get(client, SEARCH_URL, self.query_params(query), retries=1)
            html = decode_fssp_response(response.text)
            return await self._handle_html(client, html, query)
        except asyncio.CancelledError:
            await client.aclose()
            raise
        except FsspUnavailableError as exc:
            await client.aclose()
            return self._state(SourceStatus.UNAVAILABLE, str(exc))
        except (FsspParseError, httpx.HTTPError, ValueError, TypeError):
            await client.aclose()
            return self._state(SourceStatus.ERROR, "ФССП изменила формат ответа; выполните проверку на официальном сайте")

    async def submit_captcha(self, token: str, answer: str) -> SourceState:
        await self._cleanup_expired()
        session = self._sessions.get(token)
        if session is None:
            return self._state(SourceStatus.ERROR, "Сессия капчи истекла или недействительна; начните новую проверку")
        if not answer.strip():
            return self._captcha_state(token, session.image, "Введите код с картинки вручную")
        session = self._sessions.pop(token)
        try:
            target = urlsplit(session.continuation_url)
            params = [
                (key, value)
                for key, value in parse_qsl(target.query, keep_blank_values=True)
                if key not in {"code_id", "code", "t", "callback"}
            ]
            params.extend(
                [
                    ("code_id", session.code_id),
                    ("code", answer.strip()),
                    ("t", FORM_TOKEN),
                    ("callback", CALLBACK),
                ]
            )
            url = urlunsplit((target.scheme, target.netloc, target.path, "", ""))
            response = await self._get(session.client, url, params, retries=0)
            html = decode_fssp_response(response.text)
            if "captcha-popup" in html:
                details = parse_captcha(html)
                session.continuation_url = details.continuation_url
                session.code_id = details.code_id
                session.image = details.image
                session.attempts += 1
                if session.attempts >= MAX_CAPTCHA_ATTEMPTS:
                    await session.client.aclose()
                    return self._state(SourceStatus.ERROR, "Превышено число ручных попыток; начните новую проверку")
                new_token = self._save_session(session)
                return self._captcha_state(
                    new_token,
                    details.image,
                    "ФССП снова запросила капчу. Проверьте код и введите новый вручную",
                )
            result = self._result_state(html, session.query)
            await session.client.aclose()
            return result
        except asyncio.CancelledError:
            await session.client.aclose()
            raise
        except FsspUnavailableError as exc:
            await session.client.aclose()
            return self._state(SourceStatus.UNAVAILABLE, str(exc))
        except (FsspParseError, httpx.HTTPError, ValueError, TypeError):
            await session.client.aclose()
            return self._state(SourceStatus.ERROR, "Не удалось обработать ответ ФССП после ручной капчи")

    async def _handle_html(self, client: httpx.AsyncClient, html: str, query: SellerQuery) -> SourceState:
        if "captcha-popup" in html:
            details = parse_captcha(html)
            session = _CaptchaSession(
                client=client,
                query=query,
                continuation_url=details.continuation_url,
                code_id=details.code_id,
                image=details.image,
                expires_at=utcnow() + self.session_ttl,
            )
            token = self._save_session(session)
            if self.captcha_solver is None:
                return self._captcha_state(token, details.image, "Введите код с картинки для проверки в ФССП")
            try:
                answer = await self.captcha_solver.solve(details.image)
            except CaptchaSolveError:
                return self._captcha_state(
                    token,
                    details.image,
                    "Сервис не смог распознать капчу. Введите код с картинки вручную",
                )
            return await self.submit_captcha(token, answer)
        result = self._result_state(html, query)
        await client.aclose()
        return result

    def _result_state(self, html: str, query: SellerQuery) -> SourceState:
        if is_not_found(html):
            return self._state(
                SourceStatus.NOT_FOUND,
                "ФССП сообщила об отсутствии записей по указанным данным и регионам",
            )
        findings, incomplete = _parse_fssp_rows(html, query)
        if not findings:
            return self._state(SourceStatus.NOT_FOUND, "Найденные ФССП записи относятся к другим людям")
        message = f"Получено записей: {len(findings)}. Совпадение требует ручной проверки"
        if incomplete:
            message += ". Часть строк не удалось разобрать"
        return self._state(
            SourceStatus.OK,
            message,
            findings=findings,
            incomplete=incomplete,
        )

    def _captcha_state(self, token: str, image: str, message: str) -> SourceState:
        return self._state(
            SourceStatus.CAPTCHA_REQUIRED,
            message,
            captcha_token=token,
            captcha_image=image,
        )

    def _save_session(self, session: _CaptchaSession) -> str:
        token = secrets.token_urlsafe(32)
        self._sessions[token] = session
        return token

    async def _get(
        self,
        client: httpx.AsyncClient,
        url: str,
        params: list[tuple[str, str]],
        *,
        retries: int,
    ) -> httpx.Response:
        for attempt in range(retries + 1):
            await self._throttle()
            try:
                response = await client.get(url, params=params)
            except (httpx.ConnectTimeout, httpx.ConnectError) as exc:
                if attempt < retries:
                    await asyncio.sleep(0.5 * (2**attempt))
                    continue
                raise FsspUnavailableError("Не удалось установить соединение с ФССП; проверьте сеть или повторите позже") from exc
            except (httpx.TimeoutException, httpx.TransportError) as exc:
                if attempt < retries:
                    await asyncio.sleep(0.5 * (2**attempt))
                    continue
                raise FsspUnavailableError("ФССП не ответила; результат не получен") from exc
            if response.status_code in {502, 503, 504} and attempt < retries:
                await asyncio.sleep(0.5 * (2**attempt))
                continue
            if len(response.content) > MAX_RESPONSE_BYTES:
                raise FsspParseError("Ответ ФССП превышает допустимый размер")
            if response.status_code == 429:
                raise FsspUnavailableError("ФССП ограничила частоту запросов; повторите позже")
            if response.status_code == 403:
                raise FsspUnavailableError("ФССП ограничила автоматический доступ; используйте официальный сайт")
            if response.status_code == 503:
                if self.proxy:
                    raise FsspUnavailableError("ФССП отклонила запрос через настроенный прокси (HTTP 503); проверьте прокси или используйте официальный сайт")
                raise FsspUnavailableError("ФССП недоступна (HTTP 503): возможна блокировка IP сервера; настройте доверенный российский прокси или используйте официальный сайт")
            if response.status_code != 200:
                raise FsspUnavailableError(f"ФССП недоступна (HTTP {response.status_code}); результат не получен")
            return response
        raise FsspUnavailableError("ФССП не ответила; результат не получен")

    async def _throttle(self) -> None:
        async with self._throttle_lock:
            elapsed = time.monotonic() - self._last_request_at
            delay = self.min_request_interval - elapsed
            if delay > 0:
                await asyncio.sleep(delay)
            self._last_request_at = time.monotonic()

    async def _cleanup_expired(self) -> None:
        now = datetime.now(timezone.utc)
        expired = [token for token, session in self._sessions.items() if session.expires_at <= now]
        for token in expired:
            session = self._sessions.pop(token)
            await session.client.aclose()

    async def discard_captcha(self, token: str) -> None:
        session = self._sessions.pop(token, None)
        if session:
            await session.client.aclose()

    async def cleanup_expired(self) -> None:
        await self._cleanup_expired()

    async def close(self) -> None:
        sessions = list(self._sessions.values())
        self._sessions.clear()
        for session in sessions:
            await session.client.aclose()
