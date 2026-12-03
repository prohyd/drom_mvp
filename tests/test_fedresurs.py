from __future__ import annotations

import asyncio
import json
import time
from datetime import timedelta
from urllib.parse import urlencode

import pytest
from fastapi.testclient import TestClient

from app.core.checks import CheckService
from app.core.session_store import SessionStore
from app.main import create_app
from app.models import BrowserAction, MatchConfidence, SellerQuery, SourceName, SourceStatus
from app.sources.fedresurs import (
    MANUAL_URL,
    FedresursBrowserAdapter,
    FedresursParseError,
    parse_fedresurs_cookie,
    parse_fedresurs_payload,
)


class FakeField:
    def __init__(self) -> None:
        self.value = ""

    async def wait_for(self, **kwargs) -> None:
        return None

    async def input_value(self) -> str:
        return self.value

    async def fill(self, value: str) -> None:
        self.value = value


class FakeNavigationResponse:
    def __init__(self, status: int = 200) -> None:
        self.status = status


class FakeNetworkResponse:
    def __init__(self, url: str, payload: dict, status: int = 200) -> None:
        self.url = url
        self.status = status
        self._body = json.dumps(payload, ensure_ascii=False).encode()

    async def body(self) -> bytes:
        return self._body


class FakeButton:
    def __init__(self, page: FakePage) -> None:
        self.page = page

    async def is_visible(self) -> bool:
        return True

    async def click(self, **kwargs) -> None:
        self.page.click_count += 1
        if self.page.click_error:
            raise RuntimeError("synthetic click error")
        if self.page.auto_response:
            url = f"https://bankrot.fedresurs.ru/backend/prsnbankrupts?{urlencode({'searchString': self.page.field.value})}"
            self.page.emit(FakeNetworkResponse(url, {"total": 0, "pageData": []}))


class FakeLocatorList:
    def __init__(self, items: list) -> None:
        self.items = items

    async def count(self) -> int:
        return len(self.items)

    def nth(self, index: int):
        return self.items[index]


class FakeForm:
    def __init__(self, page: FakePage) -> None:
        self.page = page

    async def wait_for(self, **kwargs) -> None:
        return None

    def locator(self, selector: str) -> FakeLocatorList:
        assert selector == 'button[type="submit"]'
        return FakeLocatorList([self.page.button])

    def get_by_role(self, role: str, **kwargs) -> FakeLocatorList:
        assert role == "button"
        return FakeLocatorList([])


class FakePage:
    def __init__(self, status: int, auto_response: bool = False, click_error: bool = False) -> None:
        self.status = status
        self.field = FakeField()
        self.handlers = []
        self.closed = False
        self.auto_response = auto_response
        self.click_error = click_error
        self.click_count = 0
        self.button = FakeButton(self)
        self.form = FakeForm(self)

    async def goto(self, *args, **kwargs) -> FakeNavigationResponse:
        return FakeNavigationResponse(self.status)

    def locator(self, selector: str):
        if selector == 'input[formcontrolname="searchString"]':
            return self.field
        assert selector == 'form:has(input[formcontrolname="searchString"])'
        return self.form

    def on(self, event: str, handler) -> None:
        assert event == "response"
        self.handlers.append(handler)

    def emit(self, response: FakeNetworkResponse) -> None:
        for handler in self.handlers:
            handler(response)

    def is_closed(self) -> bool:
        return self.closed


class FakeContext:
    def __init__(self, status: int, auto_response: bool = False, click_error: bool = False) -> None:
        self.page = FakePage(status, auto_response=auto_response, click_error=click_error)
        self.closed = False
        self.cookies: list[dict[str, str]] = []

    async def add_cookies(self, cookies: list[dict[str, str]]) -> None:
        self.cookies.extend(cookies)

    async def new_page(self) -> FakePage:
        return self.page

    async def close(self) -> None:
        self.closed = True
        self.page.closed = True


class FakeBrowser:
    def __init__(self, status: int = 200, auto_response: bool = False, click_error: bool = False) -> None:
        self.status = status
        self.auto_response = auto_response
        self.click_error = click_error
        self.contexts: list[FakeContext] = []
        self.connected = True

    async def new_context(self, **kwargs) -> FakeContext:
        context = FakeContext(self.status, auto_response=self.auto_response, click_error=self.click_error)
        self.contexts.append(context)
        return context

    def is_connected(self) -> bool:
        return self.connected

    async def close(self) -> None:
        self.connected = False


def make_adapter(
    monkeypatch,
    status: int = 200,
    *,
    automatic: bool = False,
    session_cookie: str = "",
    auto_response: bool = False,
    click_error: bool = False,
) -> tuple[FedresursBrowserAdapter, FakeBrowser]:
    adapter = FedresursBrowserAdapter(automatic=automatic, session_cookie=session_cookie)
    browser = FakeBrowser(status, auto_response=auto_response, click_error=click_error)

    async def ensure_browser() -> FakeBrowser:
        return browser

    monkeypatch.setattr(adapter, "_ensure_browser", ensure_browser)
    return adapter, browser


def search_response(query: SellerQuery, payload: dict, status: int = 200) -> FakeNetworkResponse:
    term = query.inn or " ".join(filter(None, [query.last_name, query.first_name, query.patronymic]))
    url = f"https://bankrot.fedresurs.ru/backend/prsnbankrupts?{urlencode({'searchString': term, 'offset': 0, 'limit': 15})}"
    return FakeNetworkResponse(url, payload, status)


def test_empty_payload_is_not_found(query_payload: dict) -> None:
    query = SellerQuery.model_validate(query_payload)
    total, findings = parse_fedresurs_payload({"total": 0, "pageData": []}, query)
    assert total == 0
    assert findings == []


def test_fio_and_birth_date_match(query_payload: dict) -> None:
    query = SellerQuery.model_validate(query_payload)
    payload = {
        "total": 1,
        "pageData": [{
            "guid": "00000000-0000-4000-8000-000000000001",
            "fio": "Иванов Иван Иванович",
            "birthDate": "1990-01-01",
            "dateLastModif": "2026-11-20T10:30:00Z",
            "lastLegalCase": {"number": "А40-ДЕМО/26", "status": "Синтетический статус"},
        }],
    }
    total, findings = parse_fedresurs_payload(payload, query)
    assert total == 1
    assert findings[0].match_confidence is MatchConfidence.MEDIUM
    assert findings[0].case_number == "А40-ДЕМО/26"
    assert findings[0].date.isoformat() == "2026-11-20"
    assert findings[0].url == "https://fedresurs.ru/persons/00000000-0000-4000-8000-000000000001"


def test_exact_inn_in_nested_data_is_high_confidence(query_payload: dict) -> None:
    query_payload["inn"] = "123456789012"
    query = SellerQuery.model_validate(query_payload)
    payload = {"total": 1, "pageData": [{"data": {"fio": "Иванов Иван Иванович", "inn": "123456789012"}}]}
    _, findings = parse_fedresurs_payload(payload, query)
    assert findings[0].match_confidence is MatchConfidence.HIGH


@pytest.mark.parametrize("payload", [
    None,
    {"total": "0", "pageData": []},
    {"total": 1, "pageData": []},
    {"total": 1, "pageData": [{"fio": "Петров Пётр Петрович"}]},
])
def test_unknown_or_unmatched_payload_is_rejected(query_payload: dict, payload) -> None:
    with pytest.raises(FedresursParseError):
        parse_fedresurs_payload(payload, SellerQuery.model_validate(query_payload))


def test_browser_adapter_collects_matching_network_response(query_payload: dict, monkeypatch) -> None:
    async def scenario() -> None:
        adapter, browser = make_adapter(monkeypatch)
        query = SellerQuery.model_validate(query_payload)
        try:
            state = await adapter.start(query)
            assert state.status is SourceStatus.MANUAL_REQUIRED
            assert state.action_token
            context = browser.contexts[0]
            assert context.page.field.value == "Иванов Иван Иванович"
            session = adapter._sessions[state.action_token]
            context.page.emit(search_response(query, {"total": 0, "pageData": []}))
            result = await adapter.collect_manual(state.action_token)
            assert result.status is SourceStatus.NOT_FOUND
            assert result.demo is False
            assert context.closed
            assert adapter._sessions == {}
        finally:
            await adapter.close()

    asyncio.run(scenario())


def test_collect_waits_until_user_searches_and_discard_closes_window(query_payload: dict, monkeypatch) -> None:
    async def scenario() -> None:
        adapter, browser = make_adapter(monkeypatch)
        query = SellerQuery.model_validate(query_payload)
        try:
            state = await adapter.start(query)
            result = await adapter.collect_manual(state.action_token)
            assert result.status is SourceStatus.MANUAL_REQUIRED
            assert result.action_token == state.action_token
            assert not browser.contexts[0].closed
            await adapter.discard_manual(state.action_token)
            assert browser.contexts[0].closed
            assert adapter._sessions == {}
        finally:
            await adapter.close()

    asyncio.run(scenario())


def test_automatic_browser_click_collects_response(query_payload: dict, monkeypatch) -> None:
    async def scenario() -> None:
        adapter, browser = make_adapter(monkeypatch, automatic=True, auto_response=True)
        try:
            state = await adapter.start(SellerQuery.model_validate(query_payload))
            context = browser.contexts[0]
            assert state.status is SourceStatus.NOT_FOUND
            assert context.page.click_count == 1
            assert context.closed
            assert adapter._sessions == {}
        finally:
            await adapter.close()

    asyncio.run(scenario())


def test_automatic_browser_without_response_keeps_manual_session(query_payload: dict, monkeypatch) -> None:
    async def scenario() -> None:
        adapter, browser = make_adapter(monkeypatch, automatic=True)
        adapter.automatic_result_timeout = 0.01
        try:
            state = await adapter.start(SellerQuery.model_validate(query_payload))
            context = browser.contexts[0]
            assert state.status is SourceStatus.MANUAL_REQUIRED
            assert state.action_token in adapter._sessions
            assert context.page.click_count == 1
            assert not context.closed
            assert "ответ пока не получен" in state.message
        finally:
            await adapter.close()

    asyncio.run(scenario())


def test_automatic_browser_click_error_keeps_manual_session(query_payload: dict, monkeypatch) -> None:
    async def scenario() -> None:
        adapter, browser = make_adapter(monkeypatch, automatic=True, click_error=True)
        try:
            state = await adapter.start(SellerQuery.model_validate(query_payload))
            context = browser.contexts[0]
            assert state.status is SourceStatus.MANUAL_REQUIRED
            assert state.action_token in adapter._sessions
            assert context.page.click_count == 1
            assert not context.closed
            assert "Не удалось автоматически нажать поиск" in state.message
        finally:
            await adapter.close()

    asyncio.run(scenario())


@pytest.mark.parametrize("automatic", [False, True])
def test_browser_403_is_unavailable_not_empty(query_payload: dict, monkeypatch, automatic: bool) -> None:
    async def scenario() -> None:
        adapter, browser = make_adapter(monkeypatch, status=403, automatic=automatic)
        try:
            state = await adapter.start(SellerQuery.model_validate(query_payload))
            assert state.status is SourceStatus.UNAVAILABLE
            assert "403" in state.message
            assert browser.contexts[0].closed
            assert adapter._sessions == {}
        finally:
            await adapter.close()

    asyncio.run(scenario())


def test_expired_browser_session_is_closed(query_payload: dict, monkeypatch) -> None:
    async def scenario() -> None:
        adapter, browser = make_adapter(monkeypatch)
        adapter.session_ttl = timedelta(milliseconds=-1)
        try:
            state = await adapter.start(SellerQuery.model_validate(query_payload))
            await adapter.cleanup_expired()
            assert browser.contexts[0].closed
            assert adapter._sessions == {}
            result = await adapter.collect_manual(state.action_token)
            assert result.status is SourceStatus.ERROR
        finally:
            await adapter.close()

    asyncio.run(scenario())


def wait_for(client: TestClient, check_id: str, predicate, timeout: float = 2.0) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        result = client.get(f"/api/checks/{check_id}").json()
        if predicate(result):
            return result
        time.sleep(0.01)
    raise AssertionError("Проверка не достигла ожидаемого состояния")


def test_manual_fedresurs_api_flow(query_payload: dict, monkeypatch) -> None:
    monkeypatch.setenv("SELLERCHECK_FEDRESURS_MODE", "browser")
    monkeypatch.setenv("SELLERCHECK_FEDRESURS_COOKIE", "session=synthetic-cookie")
    holder = {}

    def factory(channel: str, automatic: bool, session_cookie: str) -> FedresursBrowserAdapter:
        assert channel == "msedge"
        assert automatic is False
        assert session_cookie == "session=synthetic-cookie"
        adapter, _ = make_adapter(monkeypatch, session_cookie=session_cookie)
        holder["adapter"] = adapter
        return adapter

    monkeypatch.setattr("app.main.FedresursBrowserAdapter", factory)
    with TestClient(create_app(demo_delay=0)) as client:
        assert client.get("/api/mode").json() == {"fedresurs": "live", "sudrf": "demo", "fssp": "demo"}
        created = client.post("/api/checks", json=query_payload)
        assert created.status_code == 202
        assert created.json()["demo"] is False
        check_id = created.json()["id"]
        waiting = wait_for(client, check_id, lambda item: item["sources"]["fedresurs"]["status"] == "manual_required")
        state = waiting["sources"]["fedresurs"]
        assert state["demo"] is False
        adapter = holder["adapter"]
        browser_session = adapter._sessions[state["action_token"]]
        assert browser_session.context.cookies == [{
            "name": "session",
            "value": "synthetic-cookie",
            "url": "https://bankrot.fedresurs.ru",
        }]
        browser_session.payload = {"total": 0, "pageData": []}
        continued = client.post(
            f"/api/checks/{check_id}/sources/fedresurs/manual",
            json={"token": state["action_token"]},
        )
        assert continued.status_code == 200
        result = wait_for(client, check_id, lambda item: item["sources"]["fedresurs"]["status"] == "not_found")
        assert result["sources"]["fedresurs"]["findings"] == []
        assert result["risk"]["complete"] is False
        assert adapter._sessions == {}


def test_delete_during_manual_collection_cleans_browser(query_payload: dict, monkeypatch) -> None:
    async def scenario() -> None:
        adapter, browser = make_adapter(monkeypatch)
        query = SellerQuery.model_validate(query_payload)
        store = SessionStore()
        service = CheckService(store, {SourceName.FEDRESURS: adapter})
        try:
            created = await service.start(query)
            for _ in range(100):
                current = await store.get(created.id)
                if current and current.sources[SourceName.FEDRESURS].status is SourceStatus.MANUAL_REQUIRED:
                    break
                await asyncio.sleep(0.01)
            state = current.sources[SourceName.FEDRESURS]

            async def blocked_collect(token: str):
                await asyncio.sleep(60)
                raise AssertionError("unreachable")

            monkeypatch.setattr(adapter, "collect_manual", blocked_collect)
            pending = await service.collect_manual(created.id, SourceName.FEDRESURS, BrowserAction(token=state.action_token))
            assert pending is not None
            assert pending.sources[SourceName.FEDRESURS].action_token == state.action_token
            assert await service.delete(created.id)
            assert adapter._sessions == {}
            assert browser.contexts[0].closed
        finally:
            await service.shutdown()

    asyncio.run(scenario())



def test_cookie_header_is_parsed_for_fedresurs_host() -> None:
    assert parse_fedresurs_cookie("Cookie: session=abc==; theme=dark") == [
        {"name": "session", "value": "abc==", "url": "https://bankrot.fedresurs.ru"},
        {"name": "theme", "value": "dark", "url": "https://bankrot.fedresurs.ru"},
    ]


@pytest.mark.parametrize("cookie", ["session", "=value", "bad name=value", "session=value\nother=x"])
def test_invalid_session_cookie_is_rejected_without_echoing_value(cookie: str) -> None:
    with pytest.raises(ValueError) as exc_info:
        FedresursBrowserAdapter(session_cookie=cookie)
    assert cookie not in str(exc_info.value)


def test_automatic_browser_uses_session_cookie(query_payload: dict, monkeypatch) -> None:
    async def scenario() -> None:
        adapter, browser = make_adapter(
            monkeypatch,
            automatic=True,
            session_cookie="session=synthetic-cookie",
            auto_response=True,
        )
        try:
            state = await adapter.start(SellerQuery.model_validate(query_payload))
            assert state.status is SourceStatus.NOT_FOUND
            assert browser.contexts[0].cookies == [{
                "name": "session",
                "value": "synthetic-cookie",
                "url": "https://bankrot.fedresurs.ru",
            }]
        finally:
            await adapter.close()

    asyncio.run(scenario())
