from __future__ import annotations

import asyncio
import time
from collections.abc import Callable
from typing import Any

import httpx

from app.models import SellerQuery, SourceName, SourceState, SourceStatus, utcnow
from app.sources.base import SourceAdapter
from app.sources.fedresurs import (
    ALLOWED_HOST,
    MANUAL_URL,
    MAX_RESPONSE_BYTES,
    SEARCH_PATH,
    FedresursParseError,
    parse_fedresurs_cookie,
    parse_fedresurs_search,
)

SEARCH_URL = f"https://{ALLOWED_HOST}{SEARCH_PATH}"
SEARCH_LIMIT = 15


class FedresursCookieError(RuntimeError):
    """The cookie-based request did not produce a usable JSON response."""


class FedresursCookieAdapter(SourceAdapter):
    name = SourceName.FEDRESURS
    manual_url = MANUAL_URL
    coverage = "Текущая страница результатов ЕФРСБ, до 15 записей."
    demo = False
    partial_coverage = True
    start_timeout = 30.0

    def __init__(
        self,
        session_cookie: str,
        *,
        timeout: float = 20,
        min_request_interval: float = 1.0,
        client_factory: Callable[[], httpx.AsyncClient] | None = None,
    ) -> None:
        cookies = parse_fedresurs_cookie(session_cookie)
        if not cookies:
            raise ValueError("Для cookie-режима Федресурса нужна SELLERCHECK_FEDRESURS_COOKIE")
        self._cookie_header = "; ".join(f"{cookie['name']}={cookie['value']}" for cookie in cookies)
        self.timeout = timeout
        self.min_request_interval = min_request_interval
        self._client_factory = client_factory or self._create_client
        self._client: httpx.AsyncClient | None = None
        self._throttle_lock = asyncio.Lock()
        self._last_request_at = 0.0

    def _create_client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            timeout=httpx.Timeout(self.timeout),
            follow_redirects=False,
            headers={
                "Accept": "application/json, text/plain, */*",
                "Referer": MANUAL_URL,
                "User-Agent": "SellerCheck/0.1",
            },
        )

    def _get_client(self) -> httpx.AsyncClient:
        if self._client is None or self._client.is_closed:
            self._client = self._client_factory()
        return self._client

    def _state(self, status: SourceStatus, message: str, **kwargs: Any) -> SourceState:
        return SourceState(
            source=self.name,
            status=status,
            message=message,
            finished_at=utcnow(),
            manual_url=self.manual_url,
            coverage=self.coverage,
            demo=False,
            partial_coverage=self.partial_coverage,
            **kwargs,
        )

    async def start(self, query: SellerQuery) -> SourceState:
        try:
            payload = await self._search(query)
            total, findings, incomplete = parse_fedresurs_search(payload, query)
        except asyncio.CancelledError:
            raise
        except (httpx.TimeoutException, httpx.TransportError):
            return self._state(SourceStatus.UNAVAILABLE, "Федресурс не ответил на прямой запрос; результат не получен")
        except FedresursCookieError as exc:
            reason = str(exc)
            if reason == "http_401":
                return self._state(
                    SourceStatus.UNAVAILABLE,
                    "Сессия Федресурса недействительна (HTTP 401). Проверьте сведения на официальном сайте.",
                )
            if reason == "http_403":
                return self._state(
                    SourceStatus.UNAVAILABLE,
                    "Федресурс отклонил запрос (HTTP 403). Проверьте сведения на официальном сайте.",
                )
            if reason == "http_429":
                return self._state(SourceStatus.UNAVAILABLE, "Федресурс ограничил частоту запросов; повторите позже")
            if reason == "invalid_json":
                return self._state(
                    SourceStatus.UNAVAILABLE,
                    "Федресурс вернул не JSON; возможно, потребовалась авторизация или проверка сайта; используйте браузерный режим",
                )
            if reason == "response_too_large":
                return self._state(SourceStatus.ERROR, "Ответ Федресурса превышает допустимый размер")
            if reason.startswith("http_"):
                return self._state(
                    SourceStatus.UNAVAILABLE,
                    f"Прямой поиск ЕФРСБ недоступен (HTTP {reason.removeprefix('http_')}); результат не получен",
                )
            return self._state(SourceStatus.ERROR, "ЕФРСБ вернул неподдерживаемый ответ")
        except (FedresursParseError, ValueError, TypeError):
            return self._state(SourceStatus.ERROR, "Не удалось безопасно сопоставить ответ ЕФРСБ с введёнными данными")

        if total == 0:
            return self._state(SourceStatus.NOT_FOUND, "По введённым данным ЕФРСБ не нашла записей.")
        return self._state(
            SourceStatus.OK,
            f"ЕФРСБ сообщила о записях: {total}; безопасно сопоставлено на текущей странице: {len(findings)}",
            findings=findings,
            incomplete=incomplete,
        )

    async def _search(self, query: SellerQuery) -> dict[str, Any]:
        search_term = query.inn or " ".join(filter(None, [query.last_name, query.first_name, query.patronymic]))
        await self._throttle()
        response = await self._get_client().get(
            SEARCH_URL,
            params={"searchString": search_term, "offset": 0, "limit": SEARCH_LIMIT},
            headers={"Cookie": self._cookie_header},
        )
        if response.status_code != 200:
            raise FedresursCookieError(f"http_{response.status_code}")
        if len(response.content) > MAX_RESPONSE_BYTES:
            raise FedresursCookieError("response_too_large")
        try:
            payload = response.json()
        except (ValueError, UnicodeDecodeError) as exc:
            raise FedresursCookieError("invalid_json") from exc
        if not isinstance(payload, dict):
            raise FedresursCookieError("unexpected_payload")
        return payload

    async def _throttle(self) -> None:
        async with self._throttle_lock:
            elapsed = time.monotonic() - self._last_request_at
            delay = self.min_request_interval - elapsed
            if delay > 0:
                await asyncio.sleep(delay)
            self._last_request_at = time.monotonic()

    async def close(self) -> None:
        self._cookie_header = ""
        if self._client is not None:
            await self._client.aclose()
            self._client = None
