import asyncio
import time

import httpx
import pytest
from fastapi.testclient import TestClient

from app.main import create_app
from app.models import MatchConfidence, SellerQuery, SourceStatus
from app.sources.fedresurs_cookie import FedresursCookieAdapter


def make_adapter(monkeypatch, handler, cookie="session=synthetic-cookie"):
    clients: list[httpx.AsyncClient] = []

    def client_factory() -> httpx.AsyncClient:
        client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        clients.append(client)
        return client

    adapter = FedresursCookieAdapter(cookie, min_request_interval=0, client_factory=client_factory)
    return adapter, clients


def test_direct_cookie_search_and_payload_parsing(query_payload: dict, monkeypatch) -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        assert request.url.scheme == "https"
        assert request.url.host == "bankrot.fedresurs.ru"
        assert request.url.path == "/backend/prsnbankrupts"
        assert request.url.params["searchString"] == "Иванов Иван Иванович"
        assert request.url.params["offset"] == "0"
        assert request.url.params["limit"] == "15"
        assert request.headers["Cookie"] == "session=abc==; theme=dark"
        return httpx.Response(200, json={
            "total": 1,
            "pageData": [{
                "fio": "Иванов Иван Иванович",
                "birthDate": "1990-01-01",
            }],
        })

    async def scenario() -> None:
        adapter, clients = make_adapter(monkeypatch, handler, "Cookie: session=abc==; theme=dark")
        try:
            state = await adapter.start(SellerQuery.model_validate(query_payload))
            assert state.status is SourceStatus.OK
            assert state.findings[0].match_confidence is MatchConfidence.MEDIUM
            assert state.action_token is None
        finally:
            await adapter.close()
        assert all(client.is_closed for client in clients)

    asyncio.run(scenario())
    assert len(requests) == 1


@pytest.mark.parametrize(
    ("response", "message"),
    [
        (httpx.Response(401, text="unauthorized"), "HTTP 401"),
        (httpx.Response(403, text="forbidden"), "HTTP 403"),
        (httpx.Response(429, text="limited"), "частоту"),
        (httpx.Response(500, text="error"), "HTTP 500"),
        (httpx.Response(200, text="<html>check</html>"), "не JSON"),
    ],
)
def test_failed_direct_request_is_not_empty_result(query_payload: dict, monkeypatch, response, message) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return response

    async def scenario() -> None:
        adapter, _ = make_adapter(monkeypatch, handler)
        try:
            state = await adapter.start(SellerQuery.model_validate(query_payload))
            assert state.status is SourceStatus.UNAVAILABLE
            assert message in state.message
            assert "synthetic-cookie" not in state.message
            assert state.findings == []
        finally:
            await adapter.close()

    asyncio.run(scenario())


def test_cookie_mode_api_flow(query_payload: dict, monkeypatch) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["Cookie"] == "session=synthetic-cookie"
        return httpx.Response(200, json={"total": 0, "pageData": []})

    monkeypatch.setenv("SELLERCHECK_FEDRESURS_MODE", "cookie")
    monkeypatch.setenv("SELLERCHECK_FEDRESURS_COOKIE", "session=synthetic-cookie")

    def factory(session_cookie: str) -> FedresursCookieAdapter:
        assert session_cookie == "session=synthetic-cookie"
        adapter, _ = make_adapter(monkeypatch, handler, session_cookie)
        return adapter

    monkeypatch.setattr("app.main.FedresursCookieAdapter", factory)
    with TestClient(create_app(demo_delay=0)) as client:
        assert client.get("/api/mode").json()["fedresurs"] == "live"
        created = client.post("/api/checks", json=query_payload)
        assert created.status_code == 202
        check_id = created.json()["id"]
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline:
            result = client.get(f"/api/checks/{check_id}").json()
            state = result["sources"]["fedresurs"]
            if state["status"] == "not_found":
                break
            time.sleep(0.01)
        else:
            raise AssertionError("Cookie-режим не завершил проверку")
        assert state["demo"] is False
        assert state["action_token"] is None
        assert state["findings"] == []


def test_cookie_mode_requires_cookie(monkeypatch) -> None:
    monkeypatch.setenv("SELLERCHECK_FEDRESURS_MODE", "cookie")
    monkeypatch.delenv("SELLERCHECK_FEDRESURS_COOKIE", raising=False)
    with pytest.raises(ValueError, match="SELLERCHECK_FEDRESURS_COOKIE"):
        create_app(demo_delay=0)
