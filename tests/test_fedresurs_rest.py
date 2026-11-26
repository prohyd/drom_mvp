import asyncio
import json
import time

import httpx
from fastapi.testclient import TestClient

from app.main import create_app
from app.models import MatchConfidence, SellerQuery, SourceStatus
from app.sources.fedresurs_rest import FedresursRestAdapter


def make_adapter(monkeypatch, handler) -> tuple[FedresursRestAdapter, list[httpx.AsyncClient]]:
    monkeypatch.setattr("app.sources.fedresurs_rest.MIN_REQUEST_INTERVAL", 0)
    clients: list[httpx.AsyncClient] = []

    def client_factory() -> httpx.AsyncClient:
        client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        clients.append(client)
        return client

    return FedresursRestAdapter("test-user", "test-password", environment="demo", client_factory=client_factory), clients


def test_official_person_payload_and_token_reuse(query_payload: dict, monkeypatch) -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if request.url.path == "/v1/auth":
            return httpx.Response(200, json={"jwt": "test-token"})
        assert request.headers["Authorization"] == "Bearer test-token"
        assert request.url.params["type"] == "Person"
        assert request.url.params["name"] == "Иванов Иван Иванович"
        assert request.url.params["birthdate"] == "1990-01-01"
        return httpx.Response(200, json={
            "total": 1,
            "pageData": [{
                "guid": "official-demo-guid",
                "type": "Person",
                "data": {
                    "lastName": "Иванов",
                    "firstName": "Иван",
                    "middleName": "Иванович",
                    "birthdate": "1990-01-01T00:00:00.0",
                },
            }],
        })

    async def scenario() -> None:
        adapter, clients = make_adapter(monkeypatch, handler)
        try:
            query = SellerQuery.model_validate(query_payload)
            first = await adapter.start(query)
            second = await adapter.start(query)
            assert first.status is SourceStatus.OK
            assert first.findings[0].match_confidence is MatchConfidence.MEDIUM
            assert second.status is SourceStatus.OK
            assert len([request for request in requests if request.url.path == "/v1/auth"]) == 1
            assert len([request for request in requests if request.url.path == "/v1/bankrupts"]) == 2
        finally:
            await adapter.close()
        assert all(client.is_closed for client in clients)

    asyncio.run(scenario())


def test_inn_search_does_not_add_name_filters(query_payload: dict, monkeypatch) -> None:
    query_payload["inn"] = "123456789012"

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/auth":
            return httpx.Response(200, json={"jwt": "test-token"})
        assert request.url.params["inn"] == "123456789012"
        assert "name" not in request.url.params
        assert "birthdate" not in request.url.params
        return httpx.Response(200, json={
            "total": 1,
            "pageData": [{"type": "Person", "data": {"lastName": "Иванов", "firstName": "Иван", "middleName": "Иванович", "inn": "123456789012"}}],
        })

    async def scenario() -> None:
        adapter, _ = make_adapter(monkeypatch, handler)
        try:
            state = await adapter.start(SellerQuery.model_validate(query_payload))
            assert state.status is SourceStatus.OK
            assert state.findings[0].match_confidence is MatchConfidence.HIGH
        finally:
            await adapter.close()

    asyncio.run(scenario())


def test_expired_token_is_refreshed_once(query_payload: dict, monkeypatch) -> None:
    auth_calls = 0
    search_calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal auth_calls, search_calls
        if request.url.path == "/v1/auth":
            auth_calls += 1
            return httpx.Response(200, json={"jwt": f"token-{auth_calls}"})
        search_calls += 1
        if search_calls == 1:
            return httpx.Response(401, json={"message": "expired"})
        assert request.headers["Authorization"] == "Bearer token-2"
        return httpx.Response(200, json={"total": 0, "pageData": []})

    async def scenario() -> None:
        adapter, _ = make_adapter(monkeypatch, handler)
        try:
            state = await adapter.start(SellerQuery.model_validate(query_payload))
            assert state.status is SourceStatus.NOT_FOUND
            assert auth_calls == 2
            assert search_calls == 2
        finally:
            await adapter.close()

    asyncio.run(scenario())


def test_auth_error_does_not_become_empty_result(query_payload: dict, monkeypatch) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(400, json={"code": 2000, "message": "invalid credentials"})

    async def scenario() -> None:
        adapter, _ = make_adapter(monkeypatch, handler)
        try:
            state = await adapter.start(SellerQuery.model_validate(query_payload))
            assert state.status is SourceStatus.UNAVAILABLE
            assert "авторизацию" in state.message
        finally:
            await adapter.close()

    asyncio.run(scenario())


def test_rest_demo_api_flow(query_payload: dict, monkeypatch) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/auth":
            assert json.loads(request.content) == {"login": "test-user", "password": "test-password"}
            return httpx.Response(200, json={"jwt": "test-token"})
        return httpx.Response(200, json={"total": 0, "pageData": []})

    monkeypatch.setenv("SELLERCHECK_FEDRESURS_MODE", "rest-demo")
    monkeypatch.setenv("SELLERCHECK_FEDRESURS_REST_LOGIN", "test-user")
    monkeypatch.setenv("SELLERCHECK_FEDRESURS_REST_PASSWORD", "test-password")

    def factory(login: str, password: str, environment: str) -> FedresursRestAdapter:
        assert (login, password, environment) == ("test-user", "test-password", "demo")
        adapter, _ = make_adapter(monkeypatch, handler)
        return adapter

    monkeypatch.setattr("app.main.FedresursRestAdapter", factory)
    with TestClient(create_app(demo_delay=0)) as client:
        assert client.get("/api/mode").json()["fedresurs"] == "live"
        created = client.post("/api/checks", json=query_payload)
        assert created.status_code == 202
        check_id = created.json()["id"]
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline:
            result = client.get(f"/api/checks/{check_id}").json()
            if result["sources"]["fedresurs"]["status"] == "not_found":
                break
            time.sleep(0.01)
        else:
            raise AssertionError("REST API не завершил проверку")
        assert result["sources"]["fedresurs"]["demo"] is False


def test_rest_mode_requires_credentials(monkeypatch) -> None:
    monkeypatch.setenv("SELLERCHECK_FEDRESURS_MODE", "rest")
    monkeypatch.delenv("SELLERCHECK_FEDRESURS_REST_LOGIN", raising=False)
    monkeypatch.delenv("SELLERCHECK_FEDRESURS_REST_PASSWORD", raising=False)
    try:
        create_app(demo_delay=0)
    except ValueError as exc:
        assert "логин и пароль" in str(exc)
    else:
        raise AssertionError("REST-режим без учётных данных должен быть запрещён")
