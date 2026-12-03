import asyncio
from datetime import date

import httpx
import pytest
from fastapi.testclient import TestClient

from app.main import create_app
from app.models import MatchConfidence, SellerQuery, SourceStatus
from app.sources.sudrf import (
    MANUAL_URL,
    REPUTATION_SEARCH_URL,
    MoscowSudrfAdapter,
    SudrfParseError,
    parse_reputation_findings,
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
    <td><a class="detailsLink" href="/mgs/services/cases/first-civil/details/e493a301-e740-11f1-b44f-7171ac021240">2-1234/2026</a></td><td>Иванов И.И. — Петров П.П.</td><td>Рассматривается</td>
    <td>Защита прав потребителей</td><td>15.12.2026 10:30</td><td>Первая инстанция</td>
  </tr>
</table>
</body></html>
"""

REPUTATION_EMPTY_HTML = """
<html><body><main>
<div class="srch-p-search__banner">По вашему запросу ничего не найдено.</div>
</main></body></html>
"""

REPUTATION_RESULTS_HTML = """
<html><body><main>
<div class="srch-p-search__list">
  <article class="srch-card__affairs">
    <h3>2-5678/2026</h3>
    <ul class="srch-card__affairs-list">
      <li><span>Категория</span><p>Защита прав потребителей</p></li>
      <li><span>Суд</span><p>Одинцовский городской суд Московской области</p></li>
      <li><span>Истцы</span><p>Петров Петр Петрович</p><p>Иванов Иван И******ч</p></li>
      <li><span>Ответчики</span><p>ООО «Пример»</p></li>
      <li><span>Другие участники</span><p>Сидоров С.С.</p></li>
      <li><span>Регистрация</span><p>20.11.2026</p></li>
      <li><span>Статус</span><p>Рассматривается</p></li>
    </ul>
    <a href="/sudrf/411975466">Посмотреть дело</a>
  </article>
</div>
</main></body></html>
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


def source_response(request: httpx.Request, moscow: str = EMPTY_HTML, reputation: str = REPUTATION_EMPTY_HTML) -> httpx.Response:
    if request.url.host == "mos-gorsud.ru":
        return httpx.Response(200, text=moscow)
    if request.url.host == "reputation.su":
        return httpx.Response(200, text=reputation)
    return httpx.Response(500, text="unexpected host")


def test_participant_uses_surname_and_initials(query_payload: dict) -> None:
    assert participant_name(seller_query(query_payload)) == "Иванов И.И."
    query_payload["patronymic"] = None
    assert participant_name(seller_query(query_payload)) == "Иванов И."


def test_live_empty_response_and_client_cleanup(query_payload: dict) -> None:
    query_payload["regions"] = ["77"]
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
    query_payload["regions"] = ["77"]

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
        assert finding.url == "https://mos-gorsud.ru/mgs/services/cases/first-civil/details/e493a301-e740-11f1-b44f-7171ac021240"
        assert "Защита прав потребителей" in finding.raw_excerpt
        assert clients[0].is_closed

    asyncio.run(scenario())


def test_unmatched_party_is_not_silently_ignored(query_payload: dict) -> None:
    html = RESULTS_HTML.replace("Иванов И.И.", "Петров П.П.")
    with pytest.raises(SudrfParseError, match="сопоставить"):
        parse_sudrf_findings(html, seller_query(query_payload))


def test_reputation_positive_card_returns_all_fields(query_payload: dict) -> None:
    query_payload["regions"] = ["50"]

    async def scenario() -> None:
        adapter, clients = make_adapter(lambda request: httpx.Response(200, text=REPUTATION_RESULTS_HTML))
        state = await adapter.start(seller_query(query_payload))
        assert state.status is SourceStatus.OK
        assert state.partial_coverage is True
        assert len(state.findings) == 1
        finding = state.findings[0]
        assert finding.case_number == "2-5678/2026"
        assert finding.date == date(2026, 11, 20)
        assert finding.status == "Рассматривается"
        assert finding.court_or_authority == "Одинцовский городской суд Московской области"
        assert finding.url == "https://reputation.su/sudrf/411975466"
        assert finding.match_confidence is MatchConfidence.LOW
        assert "Сторонний агрегатор" in finding.raw_excerpt
        assert "официальном источнике" in finding.raw_excerpt
        assert clients[0].is_closed

    asyncio.run(scenario())


def test_reputation_card_uses_case_link_instead_of_participant_link(query_payload: dict) -> None:
    html = REPUTATION_RESULTS_HTML.replace(
        '<a href="/sudrf/411975466">',
        '<a href="/sudrf/participant?fullname=Иванов&amp;region=50">Участник</a>\n    <a href="/sudrf/411975466">',
    )
    findings = parse_reputation_findings(html, seller_query(query_payload))
    assert len(findings) == 1
    assert findings[0].url == "https://reputation.su/sudrf/411975466"


def test_reputation_region_search_uses_full_name_without_moscow_request(query_payload: dict) -> None:
    query_payload["regions"] = ["50"]
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, text=REPUTATION_EMPTY_HTML)

    async def scenario() -> None:
        adapter, clients = make_adapter(handler)
        state = await adapter.start(seller_query(query_payload))
        assert state.status is SourceStatus.NOT_FOUND
        assert state.findings == []
        assert len(clients) == 1 and clients[0].is_closed

    asyncio.run(scenario())
    assert len(requests) == 1
    assert requests[0].url == httpx.URL(REPUTATION_SEARCH_URL, params={"query": "Иванов Иван Иванович", "region": "50"})
    assert requests[0].url.params["query"] == "Иванов Иван Иванович"
    assert requests[0].url.params.get_list("region") == ["50"]


def test_reputation_multiple_regions_are_repeated(query_payload: dict) -> None:
    query_payload["regions"] = ["50", "78"]
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, text=REPUTATION_EMPTY_HTML)

    async def scenario() -> None:
        adapter, _ = make_adapter(handler)
        state = await adapter.start(seller_query(query_payload))
        assert state.status is SourceStatus.NOT_FOUND

    asyncio.run(scenario())
    assert len(requests) == 1
    assert requests[0].url.params.get_list("region") == ["50", "78"]


def test_all_regions_include_moscow_and_unfiltered_reputation_requests(query_payload: dict) -> None:
    query_payload["regions"] = ["-1"]
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return source_response(request)

    async def scenario() -> None:
        adapter, clients = make_adapter(handler)
        state = await adapter.start(seller_query(query_payload))
        assert state.status is SourceStatus.NOT_FOUND
        assert len(clients) == 1 and clients[0].is_closed

    asyncio.run(scenario())
    assert {request.url.host for request in requests} == {"mos-gorsud.ru", "reputation.su"}
    reputation_request = next(request for request in requests if request.url.host == "reputation.su")
    assert reputation_request.url.params["query"] == "Иванов Иван Иванович"
    assert reputation_request.url.params.get_list("region") == []


def test_moscow_and_other_region_combine_both_sources(query_payload: dict) -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return source_response(request, moscow=RESULTS_HTML, reputation=REPUTATION_RESULTS_HTML)

    async def scenario() -> None:
        adapter, _ = make_adapter(handler)
        state = await adapter.start(seller_query(query_payload))
        assert state.status is SourceStatus.OK
        assert len(state.findings) == 2
        assert {finding.case_number for finding in state.findings} == {"2-1234/2026", "2-5678/2026"}
        assert "официальный портал" in state.message
        assert "Сторонний агрегатор" in state.message

    asyncio.run(scenario())
    assert len(requests) == 2
    reputation_request = next(request for request in requests if request.url.host == "reputation.su")
    assert reputation_request.url.params.get_list("region") == ["50"]


def test_unmatched_reputation_participant_is_an_error_not_empty(query_payload: dict) -> None:
    query_payload["regions"] = ["50"]
    html = REPUTATION_RESULTS_HTML.replace("Иванов Иван И******ч", "Сидоров Семен Семенович")
    with pytest.raises(SudrfParseError, match="сопоставить"):
        parse_reputation_findings(html, seller_query(query_payload))

    async def scenario() -> None:
        adapter, _ = make_adapter(lambda request: httpx.Response(200, text=html))
        state = await adapter.start(seller_query(query_payload))
        assert state.status is SourceStatus.ERROR
        assert state.status is not SourceStatus.NOT_FOUND
        assert state.findings == []

    asyncio.run(scenario())


@pytest.mark.parametrize("status", [403, 429, 500])
def test_http_refusal_is_unavailable_not_empty(query_payload: dict, status: int) -> None:
    query_payload["regions"] = ["77"]

    async def scenario() -> None:
        adapter, clients = make_adapter(lambda request: httpx.Response(status, text="blocked"))
        state = await adapter.start(seller_query(query_payload))
        assert state.status is SourceStatus.UNAVAILABLE
        assert state.findings == []
        assert clients[0].is_closed

    asyncio.run(scenario())


def test_connect_timeout_is_retried_once(query_payload: dict) -> None:
    query_payload["regions"] = ["77"]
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


def test_reputation_network_error_is_not_not_found(query_payload: dict) -> None:
    query_payload["regions"] = ["78"]
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        raise httpx.ConnectError("synthetic connection failure", request=request)

    async def scenario() -> None:
        adapter, clients = make_adapter(handler)
        state = await adapter.start(seller_query(query_payload))
        assert state.status is SourceStatus.UNAVAILABLE
        assert state.status is not SourceStatus.NOT_FOUND
        assert state.findings == []
        assert clients[0].is_closed

    asyncio.run(scenario())
    assert calls == 2


def test_partial_failure_does_not_turn_other_empty_response_into_not_found(query_payload: dict) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "reputation.su":
            return httpx.Response(500, text="unavailable")
        return httpx.Response(200, text=EMPTY_HTML)

    async def scenario() -> None:
        adapter, _ = make_adapter(handler)
        state = await adapter.start(seller_query(query_payload))
        assert state.status is SourceStatus.UNAVAILABLE
        assert state.status is not SourceStatus.NOT_FOUND
        assert "Москва" in state.message
        assert "Репутация" in state.message
        assert "отсутствие дел не подтверждено" in state.message

    asyncio.run(scenario())


def test_reputation_captcha_is_not_treated_as_empty(query_payload: dict) -> None:
    query_payload["regions"] = ["50"]
    html = REPUTATION_EMPTY_HTML.replace('<div class="srch-p-search__banner">', '<div class="captcha">Проверка</div><div class="srch-p-search__banner">')

    async def scenario() -> None:
        adapter, _ = make_adapter(lambda request: httpx.Response(200, text=html))
        state = await adapter.start(seller_query(query_payload))
        assert state.status is SourceStatus.UNAVAILABLE
        assert state.findings == []

    asyncio.run(scenario())


def test_search_form_captcha_is_not_treated_as_empty(query_payload: dict) -> None:
    query_payload["regions"] = ["77"]
    html = EMPTY_HTML.replace('<form id="searchForm">', '<form id="searchForm"><div class="captcha">Проверка</div>')

    async def scenario() -> None:
        adapter, _ = make_adapter(lambda request: httpx.Response(200, text=html))
        state = await adapter.start(seller_query(query_payload))
        assert state.status is SourceStatus.UNAVAILABLE
        assert state.findings == []

    asyncio.run(scenario())


@pytest.mark.parametrize("mode", ["moscow", "live"])
def test_full_api_flow_in_live_mode(query_payload: dict, monkeypatch, mode: str) -> None:
    clients: list[httpx.AsyncClient] = []
    transport = httpx.MockTransport(source_response)

    def build_adapter(contact: str) -> MoscowSudrfAdapter:
        assert contact == "tests@example.invalid"

        def client_factory() -> httpx.AsyncClient:
            client = httpx.AsyncClient(transport=transport)
            clients.append(client)
            return client

        return MoscowSudrfAdapter(contact, client_factory=client_factory)

    monkeypatch.setenv("SELLERCHECK_SUDRF_MODE", mode)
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
        assert all(trigger != "Проверка неполна: Судебные дела" for trigger in result["risk"]["triggers"])
        assert client.delete(f"/api/checks/{check_id}").status_code == 204

    assert len(clients) == 1 and clients[0].is_closed
