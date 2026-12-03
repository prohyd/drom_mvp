import asyncio
import json
from datetime import date, timedelta
from pathlib import Path

import httpx
import pytest

from app.models import MatchConfidence, SellerQuery, SourceStatus
from app.sources.captcha import ImageCaptchaSolver
from app.sources.fssp import (
    FsspAdapter,
    FsspParseError,
    decode_fssp_response,
    is_not_found,
    parse_captcha,
    parse_fssp_findings,
)

FIXTURES = Path(__file__).parent / "fixtures" / "fssp"


def fixture(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


def jsonp(html: str, status: int = 200) -> httpx.Response:
    payload = json.dumps({"data": html}, ensure_ascii=False)
    return httpx.Response(status, text=f"sellercheck({payload})")


def make_adapter(handler, **kwargs) -> tuple[FsspAdapter, list[httpx.AsyncClient]]:
    transport = httpx.MockTransport(handler)
    clients: list[httpx.AsyncClient] = []

    def client_factory() -> httpx.AsyncClient:
        client = httpx.AsyncClient(transport=transport)
        clients.append(client)
        return client

    adapter = FsspAdapter(
        "tests@example.invalid",
        min_request_interval=0,
        client_factory=client_factory,
        **kwargs,
    )
    return adapter, clients


def seller_query(query_payload: dict) -> SellerQuery:
    return SellerQuery.model_validate(query_payload)


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        (json.dumps({"data": "<p>Готово</p>"}), "<p>Готово</p>"),
        ('sellercheck({"data":"<p>JSONP</p>"});', "<p>JSONP</p>"),
        ('$callback_1 ( {"data":"<p>JSONP</p>"} )', "<p>JSONP</p>"),
    ],
)
def test_decode_json_and_jsonp(body: str, expected: str) -> None:
    assert decode_fssp_response(body) == expected


@pytest.mark.parametrize("body", ["", "not-jsonp", "sellercheck({bad})", '{"other":"data"}'])
def test_decode_rejects_malformed_response(body: str) -> None:
    with pytest.raises(FsspParseError):
        decode_fssp_response(body)


def test_captcha_parser_accepts_base64_whitespace() -> None:
    html = fixture("captcha.html").replace("base64,iVBOR", "base64,iVBO\nR")
    details = parse_captcha(html)
    assert details.continuation_url.startswith("https://is-go.fssp.gov.ru/ajax_search?")
    assert details.code_id == "fixture-code-1"
    assert details.image.startswith("data:image/png;base64,")
    assert "\n" not in details.image


@pytest.mark.parametrize(
    "continuation",
    [
        "https://evil.example/ajax_search?code_id=fixture",
        "http://is-go.fssp.gov.ru/ajax_search?code_id=fixture",
        "https://is-go.fssp.gov.ru:444/ajax_search?code_id=fixture",
        "https://is-go.fssp.gov.ru/other?code_id=fixture",
    ],
)
def test_captcha_parser_rejects_untrusted_continuation(continuation: str) -> None:
    html = fixture("captcha.html")
    original = "/ajax_search?system=ip&amp;code_id=fixture-session-1"
    unsafe = continuation.replace("&", "&amp;")
    with pytest.raises(FsspParseError, match="недопустимый адрес"):
        parse_captcha(html.replace(original, unsafe))


def test_full_manual_captcha_flow_and_result_parsing(query_payload: dict) -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if "code" not in request.url.params:
            return jsonp(fixture("captcha.html"))
        if request.url.params["code"] == "wrong":
            return jsonp(fixture("captcha_retry.html"))
        return jsonp(fixture("results.html"))

    async def scenario() -> None:
        adapter, clients = make_adapter(handler)
        started = await adapter.start(seller_query(query_payload))
        assert started.status is SourceStatus.CAPTCHA_REQUIRED
        assert started.demo is False
        assert started.captcha_token
        assert started.captcha_image.startswith("data:image/png;base64,")

        retry = await adapter.submit_captcha(started.captcha_token, "wrong")
        assert retry.status is SourceStatus.CAPTCHA_REQUIRED
        assert retry.captcha_token != started.captcha_token

        solved = await adapter.submit_captcha(retry.captcha_token, "Ab12")
        assert solved.status is SourceStatus.OK
        assert solved.demo is False
        assert len(solved.findings) == 1
        finding = solved.findings[0]
        assert finding.amount == 74_500
        assert finding.date == date(2024, 3, 15)
        assert finding.case_number == "12345/24/77/123-ИП"
        finding_url = httpx.URL(finding.url)
        assert finding_url.path == "/iss/ip"
        assert finding_url.params["is[variant]"] == "3"
        assert finding_url.params["is[ip_number]"] == finding.case_number
        assert finding.match_confidence is MatchConfidence.MEDIUM
        assert finding.court_or_authority == "Синтетический отдел судебных приставов"
        assert "74 500,50 руб." in finding.raw_excerpt
        assert len(clients) == 1 and clients[0].is_closed

        assert [request.method for request in requests] == ["GET", "GET", "GET"]
        continuation = requests[1].url.params
        assert continuation["code_id"] == "fixture-code-1"
        assert continuation["code"] == "wrong"
        assert continuation["t"] == "eb6237r6793v6f"
        assert continuation["callback"] == "sellercheck"
        assert requests[2].url.params["code_id"] == "fixture-code-2"

    asyncio.run(scenario())


def test_not_found_and_low_confidence_match(query_payload: dict) -> None:
    async def scenario() -> None:
        adapter, clients = make_adapter(lambda request: jsonp(fixture("not_found.html")))
        result = await adapter.start(seller_query(query_payload))
        assert result.status is SourceStatus.NOT_FOUND
        assert result.findings == []
        assert clients[0].is_closed
        await adapter.close()

    asyncio.run(scenario())
    assert is_not_found(fixture("not_found.html"))
    html = fixture("results.html").replace(", 01.01.1990", "")
    findings = parse_fssp_findings(html, seller_query(query_payload))
    assert len(findings) == 1
    assert findings[0].match_confidence is MatchConfidence.LOW


def test_rows_with_mismatched_birth_date_are_not_reported(query_payload: dict) -> None:
    html = fixture("results.html").replace("01.01.1990", "02.01.1990")
    with pytest.raises(FsspParseError, match="сопоставить"):
        parse_fssp_findings(html, seller_query(query_payload))


@pytest.mark.parametrize("status", [403, 429, 500])
def test_source_refusal_is_unavailable_not_empty_result(query_payload: dict, status: int) -> None:
    async def scenario() -> None:
        adapter, clients = make_adapter(lambda request: httpx.Response(status, text="blocked"))
        result = await adapter.start(seller_query(query_payload))
        assert result.status is SourceStatus.UNAVAILABLE
        assert result.findings == []
        assert clients[0].is_closed

    asyncio.run(scenario())


def test_start_retries_transient_503_once(query_payload: dict) -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            return httpx.Response(503, text="temporary")
        return jsonp(fixture("not_found.html"))

    async def scenario() -> None:
        adapter, _ = make_adapter(handler)
        result = await adapter.start(seller_query(query_payload))
        assert result.status is SourceStatus.NOT_FOUND
        assert calls == 2
        await adapter.close()

    asyncio.run(scenario())


def test_proxy_is_configured_on_fssp_http_client() -> None:
    from unittest.mock import patch

    with patch("app.sources.fssp.httpx.AsyncClient") as client:
        adapter = FsspAdapter("tests@example.invalid", proxy="http://user:password@proxy.example:8080")
        adapter._create_client()
        assert client.call_args.kwargs["proxy"] == "http://user:password@proxy.example:8080"


@pytest.mark.parametrize("proxy", ["proxy.example:8080", "socks5://proxy.example:1080", "http://proxy.example/path"])
def test_invalid_proxy_is_rejected(proxy: str) -> None:
    with pytest.raises(ValueError):
        FsspAdapter("tests@example.invalid", proxy=proxy)


def test_persistent_503_explains_possible_hosting_ip_block(query_payload: dict) -> None:
    async def scenario() -> None:
        adapter, _ = make_adapter(lambda request: httpx.Response(503, text="blocked"))
        result = await adapter.start(seller_query(query_payload))
        assert result.status is SourceStatus.UNAVAILABLE
        assert "блокировка IP сервера" in result.message
        assert "российский прокси" in result.message
        await adapter.close()

    asyncio.run(scenario())


def test_unknown_success_response_is_parse_error(query_payload: dict) -> None:
    async def scenario() -> None:
        adapter, clients = make_adapter(lambda request: jsonp("<div>Неизвестный ответ</div>"))
        result = await adapter.start(seller_query(query_payload))
        assert result.status is SourceStatus.ERROR
        assert result.status is not SourceStatus.NOT_FOUND
        assert clients[0].is_closed

    asyncio.run(scenario())


def test_captcha_attempt_limit_closes_session(query_payload: dict) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return jsonp(fixture("captcha_retry.html") if "code" in request.url.params else fixture("captcha.html"))

    async def scenario() -> None:
        adapter, clients = make_adapter(handler)
        state = await adapter.start(seller_query(query_payload))
        for attempt in range(5):
            state = await adapter.submit_captcha(state.captcha_token, "wrong")
            if attempt < 4:
                assert state.status is SourceStatus.CAPTCHA_REQUIRED
        assert state.status is SourceStatus.ERROR
        assert "Превышено" in state.message
        assert adapter._sessions == {}
        assert clients[0].is_closed

    asyncio.run(scenario())


def test_ttl_discard_and_close_release_http_clients(query_payload: dict) -> None:
    async def scenario() -> None:
        expiring, expiring_clients = make_adapter(
            lambda request: jsonp(fixture("captcha.html")),
            session_ttl=timedelta(milliseconds=1),
        )
        started = await expiring.start(seller_query(query_payload))
        await asyncio.sleep(0.01)
        expired = await expiring.submit_captcha(started.captcha_token, "Ab12")
        assert expired.status is SourceStatus.ERROR
        assert expiring_clients[0].is_closed

        discarded, discarded_clients = make_adapter(lambda request: jsonp(fixture("captcha.html")))
        started = await discarded.start(seller_query(query_payload))
        await discarded.discard_captcha(started.captcha_token)
        assert discarded._sessions == {}
        assert discarded_clients[0].is_closed

        closed, closed_clients = make_adapter(lambda request: jsonp(fixture("captcha.html")))
        await closed.start(seller_query(query_payload))
        await closed.start(seller_query(query_payload))
        await closed.close()
        assert closed._sessions == {}
        assert all(client.is_closed for client in closed_clients)

    asyncio.run(scenario())


def test_cancelling_start_closes_http_client(query_payload: dict) -> None:
    entered = asyncio.Event()

    async def handler(request: httpx.Request) -> httpx.Response:
        entered.set()
        await asyncio.sleep(60)
        return jsonp(fixture("not_found.html"))

    async def scenario() -> None:
        adapter, clients = make_adapter(handler)
        task = asyncio.create_task(adapter.start(seller_query(query_payload)))
        await entered.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert clients[0].is_closed

    asyncio.run(scenario())


def test_connect_timeout_is_retried_and_can_reach_captcha(query_payload: dict) -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise httpx.ConnectTimeout("synthetic timeout", request=request)
        return jsonp(fixture("captcha.html"))

    async def scenario() -> None:
        adapter, _ = make_adapter(handler)
        try:
            state = await adapter.start(seller_query(query_payload))
            assert state.status is SourceStatus.CAPTCHA_REQUIRED
            assert state.captcha_image
            assert calls == 2
        finally:
            await adapter.close()

    asyncio.run(scenario())


def test_persistent_connect_timeout_has_specific_message(query_payload: dict) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectTimeout("synthetic timeout", request=request)

    async def scenario() -> None:
        adapter, clients = make_adapter(handler)
        state = await adapter.start(seller_query(query_payload))
        assert state.status is SourceStatus.UNAVAILABLE
        assert "установить соединение" in state.message
        assert clients[0].is_closed
        assert adapter.start_timeout > adapter.timeout * 2

    asyncio.run(scenario())


def test_captcha_service_receives_image_and_returns_answer(query_payload: dict) -> None:
    from urllib.parse import parse_qs

    requests: list[httpx.Request] = []
    poll_calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal poll_calls
        requests.append(request)
        if request.url.host == "2captcha.com":
            if request.url.path == "/in.php":
                form = parse_qs(request.content.decode("utf-8"))
                expected_image = parse_captcha(fixture("captcha.html")).image.split(",", 1)[1]
                assert request.method == "POST"
                assert form["key"] == ["test-api-key"]
                assert form["method"] == ["base64"]
                assert form["body"] == [expected_image]
                assert form["json"] == ["1"]
                return httpx.Response(200, json={"status": 1, "request": "task-1"})
            assert request.url.path == "/res.php"
            assert request.url.params["id"] == "task-1"
            assert request.url.params["action"] == "get"
            poll_calls += 1
            if poll_calls == 1:
                return httpx.Response(200, json={"status": 0, "request": "CAPCHA_NOT_READY"})
            return httpx.Response(200, json={"status": 1, "request": "Ab12"})

        if "code" not in request.url.params:
            return jsonp(fixture("captcha.html"))
        assert request.url.params["code"] == "Ab12"
        assert request.url.params["code_id"] == "fixture-code-1"
        return jsonp(fixture("results.html"))

    async def scenario() -> None:
        transport = httpx.MockTransport(handler)
        clients: list[httpx.AsyncClient] = []

        def client_factory() -> httpx.AsyncClient:
            client = httpx.AsyncClient(transport=transport)
            clients.append(client)
            return client

        solver = ImageCaptchaSolver("test-api-key", poll_interval=0, client_factory=client_factory)
        adapter = FsspAdapter(
            "tests@example.invalid",
            min_request_interval=0,
            captcha_solver=solver,
            client_factory=client_factory,
        )
        try:
            result = await adapter.start(seller_query(query_payload))
            assert result.status is SourceStatus.OK
            assert result.captcha_token is None
            assert len(result.findings) == 1
            assert adapter._sessions == {}
            assert adapter.start_timeout > 50
        finally:
            await adapter.close()
        assert all(client.is_closed for client in clients)

    asyncio.run(scenario())
    assert [request.url.host for request in requests] == [
        "is-go.fssp.gov.ru",
        "2captcha.com",
        "2captcha.com",
        "2captcha.com",
        "is-go.fssp.gov.ru",
    ]
    assert poll_calls == 2


def test_captcha_service_error_falls_back_to_manual_answer(query_payload: dict) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "rucaptcha.com":
            return httpx.Response(200, json={"status": 0, "request": "ERROR_ZERO_BALANCE"})
        if "code" not in request.url.params:
            return jsonp(fixture("captcha.html"))
        assert request.url.params["code"] == "Ab12"
        return jsonp(fixture("not_found.html"))

    async def scenario() -> None:
        transport = httpx.MockTransport(handler)
        clients: list[httpx.AsyncClient] = []

        def client_factory() -> httpx.AsyncClient:
            client = httpx.AsyncClient(transport=transport)
            clients.append(client)
            return client

        solver = ImageCaptchaSolver(
            "test-api-key",
            provider="rucaptcha",
            poll_interval=0,
            client_factory=client_factory,
        )
        adapter = FsspAdapter(
            "tests@example.invalid",
            min_request_interval=0,
            captcha_solver=solver,
            client_factory=client_factory,
        )
        try:
            fallback = await adapter.start(seller_query(query_payload))
            assert fallback.status is SourceStatus.CAPTCHA_REQUIRED
            assert "вручную" in fallback.message
            assert fallback.captcha_token
            assert clients[0].is_closed is False
            assert clients[1].is_closed is True

            result = await adapter.submit_captcha(fallback.captcha_token, "Ab12")
            assert result.status is SourceStatus.NOT_FOUND
            assert adapter._sessions == {}
            assert all(client.is_closed for client in clients)
        finally:
            await adapter.close()

    asyncio.run(scenario())
