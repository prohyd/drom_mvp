import asyncio
from datetime import date

import httpx
import pytest
from fastapi.testclient import TestClient

from app.main import create_app
from app.models import MatchConfidence, SellerQuery, SourceStatus
from app.sources.sudrf import (
    MANUAL_URL,
    MoscowSudrfAdapter,
    SudrfParseError,
    parse_sudrf_findings,
    participant_name,
)
from test_api import wait_for

EMPTY_HTML = """
<html><body>
<form id="searchForm"><input name="participant"></form>
<div class="captcha">Техническая форма вне поиска</div>
<p>По вашему запросу найдено записей: 0</p><p>Ничего не найдено</p>
</body></html>
"""

RESULTS_HTML = """
<html><body>
<form id="searchForm"><input name="participant"></form>
<table>
  <tr>
    <th>Номер дела / материала</th><th>Стороны</th><th>Текущее состояние</th>
    <th>Категория дела</th><th>Дата и время судебного заседания</th><th>Стадия</th>
  </tr>
  <tr>
    <td>2-1234/2026</td><td>Иванов И.И. — Петров П.П.</td><td>Рассматривается</td>
    <td>Защита прав потребителей</td><td>15.12.2026 10:30</td><td>Первая инстанция</td>
  </tr>
</table>
</body></html>
"""


def seller_query(payload: dict) -> SellerQuery:
    return SellerQuery.model_validate(payload)


def make_adapter(handler, **kwargs) -> tuple[MoscowSudrfAdapter, list[httpx.AsyncClient]]:
    transport = httpx.MockTransport(handler)
    clients: list[httpx.AsyncClient] = []

    def client_factory() -> httpx.AsyncClient:
        client = httpx.AsyncClient(transport=transport)
        clients.append(client)
        return client

    return MoscowSudrfAdapter("tests@example.invalid", client_factory=client_factory, **kwargs), clients


def test_participant_uses_surname_and_initials(query_payload: dict) -> None:
    assert participant_name(seller_query(query_payload)) == "Иванов И.И."
    query_payload["patronymic"] = None
    assert participant_name(seller_query(query_payload)) == "Иванов И."


def test_live_empty_response_and_client_cleanup(query_payload: dict) -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, text=EMPTY_HTML)

    async def scenario() -> None:
        adapter, clients = make_adapter(handler)
        state = await adapter.start(seller_query(query_payload))
        assert state.status is SourceStatus.NOT_FOUND
        assert state.demo is False
        assert state.partial_coverage is True
        assert state.findings == []
        assert len(clients) == 1 and clients[0].is_closed

    asyncio.run(scenario())
    assert len(requests) == 1
    assert requests[0].method == "GET"
    assert requests[0].url.path == "/mgs/services/cases/first-civil"
    assert requests[0].url.params["formType"] == "shortForm"
    assert requests[0].url.params["participant"] == "Иванов И.И."


def test_positive_table_returns_low_confidence_finding(query_payload: dict) -> None:
    async def scenario() -> None:
        adapter, clients = make_adapter(lambda request: httpx.Response(200, text=RESULTS_HTML))
        state = await adapter.start(seller_query(query_payload))
        assert state.status is SourceStatus.OK
        assert state.partial_coverage is True
        assert len(state.findings) == 1
        finding = state.findings[0]
        assert finding.case_number == "2-1234/2026"
        assert finding.date == date(2026, 12, 15)
        assert finding.status == "Рассматривается"
        assert finding.match_confidence is MatchConfidence.LOW
        assert finding.url == MANUAL_URL
        assert "Защита прав потребителей" in finding.raw_excerpt
        assert clients[0].is_closed

    asyncio.run(scenario())


def test_unmatched_party_is_not_silently_ignored(query_payload: dict) -> None:
    html = RESULTS_HTML.replace("Иванов И.И.", "Петров П.П.")
    with pytest.raises(SudrfParseError, match="сопоставить"):
        parse_sudrf_findings(html, seller_query(query_payload))


def test_regions_without_moscow_do_not_send_http_request(query_payload: dict) -> None:
    query_payload["regions"] = ["50"]
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(200, text=EMPTY_HTML)

    async def scenario() -> None:
        adapter, clients = make_adapter(handler)
        state = await adapter.start(seller_query(query_payload))
        assert state.status is SourceStatus.INSUFFICIENT_INPUT
        assert state.partial_coverage is True
        assert clients == []

    asyncio.run(scenario())
    assert calls == 0


def test_all_regions_include_moscow_request(query_payload: dict) -> None:
    query_payload["regions"] = ["-1"]

    async def scenario() -> None:
        adapter, _ = make_adapter(lambda request: httpx.Response(200, text=EMPTY_HTML))
        state = await adapter.start(seller_query(query_payload))
        assert state.status is SourceStatus.NOT_FOUND

    asyncio.run(scenario())


@pytest.mark.parametrize("status", [403, 429, 500])
def test_http_refusal_is_unavailable_not_empty(query_payload: dict, status: int) -> None:
    async def scenario() -> None:
        adapter, clients = make_adapter(lambda request: httpx.Response(status, text="blocked"))
        state = await adapter.start(seller_query(query_payload))
        assert state.status is SourceStatus.UNAVAILABLE
        assert state.findings == []
        assert clients[0].is_closed

    asyncio.run(scenario())


def test_connect_timeout_is_retried_once(query_payload: dict) -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise httpx.ConnectTimeout("synthetic timeout", request=request)
        return httpx.Response(200, text=EMPTY_HTML)

    async def scenario() -> None:
        adapter, clients = make_adapter(handler)
        state = await adapter.start(seller_query(query_payload))
        assert state.status is SourceStatus.NOT_FOUND
        assert calls == 2
        assert clients[0].is_closed

    asyncio.run(scenario())


def test_search_form_captcha_is_not_treated_as_empty(query_payload: dict) -> None:
    html = EMPTY_HTML.replace('<form id="searchForm">', '<form id="searchForm"><div class="captcha">Проверка</div>')

    async def scenario() -> None:
        adapter, _ = make_adapter(lambda request: httpx.Response(200, text=html))
        state = await adapter.start(seller_query(query_payload))
        assert state.status is SourceStatus.UNAVAILABLE
        assert state.findings == []

    asyncio.run(scenario())


def test_full_api_flow_in_moscow_mode(query_payload: dict, monkeypatch) -> None:
    clients: list[httpx.AsyncClient] = []
    transport = httpx.MockTransport(lambda request: httpx.Response(200, text=EMPTY_HTML))

    def build_adapter(contact: str) -> MoscowSudrfAdapter:
        assert contact == "tests@example.invalid"

        def client_factory() -> httpx.AsyncClient:
            client = httpx.AsyncClient(transport=transport)
            clients.append(client)
            return client

        return MoscowSudrfAdapter(contact, client_factory=client_factory)

    monkeypatch.setenv("SELLERCHECK_SUDRF_MODE", "moscow")
    monkeypatch.setenv("SELLERCHECK_SUDRF_CONTACT", "tests@example.invalid")
    monkeypatch.setattr("app.main.MoscowSudrfAdapter", build_adapter)

    with TestClient(create_app(demo_delay=0)) as client:
        assert client.get("/api/mode").json() == {"fedresurs": "demo", "sudrf": "live", "fssp": "demo"}
        created = client.post("/api/checks", json=query_payload)
        assert created.status_code == 202
        check_id = created.json()["id"]
        result = wait_for(client, check_id, lambda item: item["sources"]["sudrf"]["status"] == "not_found")
        sudrf = result["sources"]["sudrf"]
        assert sudrf["demo"] is False
        assert sudrf["partial_coverage"] is True
        assert result["risk"]["complete"] is False
        assert any("Проверка неполна" in trigger for trigger in result["risk"]["triggers"])
        assert client.delete(f"/api/checks/{check_id}").status_code == 204

    assert len(clients) == 1 and clients[0].is_closed
