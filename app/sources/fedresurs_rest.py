from __future__ import annotations

import asyncio
import time
from collections.abc import Callable
from typing import Any

import httpx

from app.models import BankruptcyStatus, Finding, SellerQuery, SourceName, SourceState, SourceStatus, utcnow
from app.sources.base import SourceAdapter
from app.sources.fedresurs import GUID_PATTERN, MANUAL_URL, MAX_RESPONSE_BYTES, FedresursParseError, parse_fedresurs_search
from app.sources.fedresurs_procedure import FedresursEvidenceError, establish_procedures

REST_ENVIRONMENTS = {
    "demo": "https://bank-publications-demo.fedresurs.ru",
    "prod": "https://bank-publications-prod.fedresurs.ru",
}
TOKEN_TTL_SECONDS = 7 * 60 * 60
MIN_REQUEST_INTERVAL = 0.13
SEARCH_LIMIT = 100


class FedresursRestError(RuntimeError):
    """The official REST service returned an unusable response."""


class FedresursAuthError(FedresursRestError):
    """The official REST service rejected authentication."""


class FedresursRestAdapter(SourceAdapter):
    name = SourceName.FEDRESURS
    manual_url = MANUAL_URL
    coverage = "REST API ЕФРСБ; поиск должников и публикаций; до 100 записей на поиск"
    demo = False
    partial_coverage = True
    start_timeout = 45.0

    def __init__(
        self,
        login: str,
        password: str,
        *,
        environment: str = "prod",
        timeout: float = 20,
        client_factory: Callable[[], httpx.AsyncClient] | None = None,
    ) -> None:
        if environment not in REST_ENVIRONMENTS:
            raise ValueError("Контур REST API Федресурса должен быть demo или prod")
        if not login.strip() or not password.strip():
            raise ValueError("Для REST API Федресурса нужны логин и пароль")
        self.login = login.strip()
        self.password = password
        self.demo = environment == "demo"
        self.base_url = REST_ENVIRONMENTS[environment]
        self.timeout = timeout
        self._client_factory = client_factory or self._create_client
        self._client: httpx.AsyncClient | None = None
        self._token: str | None = None
        self._token_obtained_at = 0.0
        self._auth_lock = asyncio.Lock()
        self._throttle_lock = asyncio.Lock()
        self._last_request_at = 0.0

    def _create_client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            timeout=httpx.Timeout(self.timeout),
            follow_redirects=False,
            headers={"Accept": "application/json"},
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
            demo=self.demo,
            partial_coverage=self.partial_coverage,
            **kwargs,
        )

    async def start(self, query: SellerQuery) -> SourceState:
        deadline = asyncio.get_running_loop().time() + self.start_timeout - 1
        try:
            payload = await self._search(query)
            total, candidates, incomplete = parse_fedresurs_search(payload, query)
        except asyncio.CancelledError:
            raise
        except FedresursAuthError:
            return self._state(
                SourceStatus.UNAVAILABLE,
                "ЕФРСБ отклонил авторизацию REST API; проверьте учётные данные и доступ для IP VPS",
            )
        except (httpx.TimeoutException, httpx.TransportError):
            return self._state(SourceStatus.UNAVAILABLE, "Официальный REST API ЕФРСБ не ответил; результат не получен")
        except FedresursRestError as exc:
            if str(exc) == "rate_limit":
                return self._state(SourceStatus.UNAVAILABLE, "ЕФРСБ ограничил частоту запросов; повторите позже")
            if str(exc).startswith("http_"):
                return self._state(SourceStatus.UNAVAILABLE, f"REST API ЕФРСБ недоступен ({str(exc).removeprefix('http_')})")
            return self._state(SourceStatus.ERROR, "ЕФРСБ вернул неподдерживаемый ответ; проверьте результат на официальном сайте")
        except (FedresursParseError, ValueError, TypeError):
            return self._state(SourceStatus.ERROR, "Не удалось безопасно сопоставить ответ ЕФРСБ с введёнными данными")

        if total == 0:
            return self._state(SourceStatus.NOT_FOUND, "Официальный REST API ЕФРСБ сообщил об отсутствии записей")

        # A truncated by-name search can still return a valid card, but it does not
        # establish the status of an omitted debtor or an unrecognised search row.
        incomplete |= len(payload["pageData"]) < total
        findings: list[Finding] = []
        if self.demo:
            findings = candidates
        else:
            for candidate in candidates:
                try:
                    async with asyncio.timeout_at(deadline):
                        findings.extend(await self._procedures(candidate))
                except (FedresursRestError, FedresursEvidenceError, httpx.TransportError, TimeoutError):
                    incomplete = True
                    findings.append(candidate.model_copy(update={
                        "status": "Статус процедуры неизвестен: публикации ЕФРСБ получены не полностью или не распознаны",
                        "bankruptcy_status": BankruptcyStatus.UNKNOWN,
                    }))
        message = f"ЕФРСБ сообщила о записях: {total}; сопоставлено карточек: {len(candidates)}"
        if incomplete:
            message += ". Получить или разобрать удалось только часть данных"
        return self._state(
            SourceStatus.OK,
            message,
            findings=findings,
            incomplete=incomplete,
        )

    async def _procedures(self, candidate: Finding) -> list[Finding]:
        guid = candidate.url.rsplit("/", 1)[-1]
        if not GUID_PATTERN.fullmatch(guid):
            raise FedresursEvidenceError("missing_debtor_guid")
        # Only production results reach this point. A card-level label cannot
        # carry an active or closed verdict without its underlying documents.
        baseline = candidate.model_copy(update={
            "status": "По публикациям ЕФРСБ статус процедуры не установлен",
            "bankruptcy_status": BankruptcyStatus.UNKNOWN,
        })
        messages = await self._publications("/v1/messages", guid)
        reports = await self._publications("/v1/reports", guid)
        return establish_procedures(guid, baseline, messages, reports)

    async def _publications(self, path: str, debtor_guid: str) -> list[dict[str, Any]]:
        response = await self._authorized_get(path, {
            "bankruptGUID": debtor_guid,
            "includeContent": "true",
            "limit": SEARCH_LIMIT,
            "offset": 0,
        })
        payload = self._payload(response)
        if not isinstance(payload, dict):
            raise FedresursEvidenceError("unexpected_publications")
        total, data = payload.get("total"), payload.get("pageData")
        if (
            type(total) is not int
            or not isinstance(data, list)
            or total != len(data)
            or total > SEARCH_LIMIT
            or any(not isinstance(row, dict) for row in data)
        ):
            raise FedresursEvidenceError("incomplete_publications")
        return data

    async def _search(self, query: SellerQuery) -> dict[str, Any]:
        params: dict[str, str | int] = {
            "type": "Person",
            "limit": SEARCH_LIMIT,
            "offset": 0,
        }
        if query.inn:
            params["inn"] = query.inn
        else:
            params["name"] = " ".join(filter(None, [query.last_name, query.first_name, query.patronymic]))
            params["birthdate"] = query.birth_date.isoformat()

        response = await self._authorized_get("/v1/bankrupts", params)
        payload = self._payload(response)
        if not isinstance(payload, dict):
            raise FedresursRestError("unexpected_payload")
        return payload

    async def _authorized_get(self, path: str, params: dict[str, str | int]) -> httpx.Response:
        token = await self._get_token()
        response = await self._send("GET", path, params=params, token=token)
        if response.status_code == 401:
            token = await self._get_token(force=True)
            response = await self._send("GET", path, params=params, token=token)
        if response.status_code == 401:
            raise FedresursAuthError("unauthorized")
        self._raise_for_status(response)
        return response

    async def _get_token(self, *, force: bool = False) -> str:
        now = time.monotonic()
        if not force and self._token and now - self._token_obtained_at < TOKEN_TTL_SECONDS:
            return self._token
        async with self._auth_lock:
            now = time.monotonic()
            if not force and self._token and now - self._token_obtained_at < TOKEN_TTL_SECONDS:
                return self._token
            response = await self._send(
                "POST",
                "/v1/auth",
                json={"login": self.login, "password": self.password},
            )
            if response.status_code in {400, 401, 403}:
                raise FedresursAuthError("authentication_rejected")
            self._raise_for_status(response)
            payload = self._payload(response)
            token = payload.get("jwt") if isinstance(payload, dict) else None
            if not isinstance(token, str) or not token.strip() or len(token) > 8192:
                raise FedresursRestError("missing_token")
            self._token = token.strip()
            self._token_obtained_at = time.monotonic()
            return self._token

    async def _send(self, method: str, path: str, *, token: str | None = None, **kwargs: Any) -> httpx.Response:
        await self._throttle()
        headers = {"Authorization": f"Bearer {token}"} if token else None
        return await self._get_client().request(method, f"{self.base_url}{path}", headers=headers, **kwargs)

    @staticmethod
    def _raise_for_status(response: httpx.Response) -> None:
        if response.status_code == 429:
            raise FedresursRestError("rate_limit")
        if response.status_code != 200:
            raise FedresursRestError(f"http_{response.status_code}")

    @staticmethod
    def _payload(response: httpx.Response) -> Any:
        if len(response.content) > MAX_RESPONSE_BYTES:
            raise FedresursRestError("response_too_large")
        try:
            return response.json()
        except (ValueError, UnicodeDecodeError) as exc:
            raise FedresursRestError("invalid_json") from exc

    async def _throttle(self) -> None:
        async with self._throttle_lock:
            elapsed = time.monotonic() - self._last_request_at
            delay = MIN_REQUEST_INTERVAL - elapsed
            if delay > 0:
                await asyncio.sleep(delay)
            self._last_request_at = time.monotonic()

    async def close(self) -> None:
        self._token = None
        if self._client is not None:
            await self._client.aclose()
            self._client = None
