import time

from fastapi.testclient import TestClient

from app.main import create_app


def wait_for(client: TestClient, check_id: str, predicate, timeout: float = 2.0) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        response = client.get(f"/api/checks/{check_id}")
        assert response.status_code == 200
        result = response.json()
        if predicate(result):
            return result
        time.sleep(0.01)
    raise AssertionError("Проверка не достигла ожидаемого состояния")


def test_full_demo_flow(query_payload: dict) -> None:
    with TestClient(create_app(demo_delay=0)) as client:
        created = client.post("/api/checks", json=query_payload)
        assert created.status_code == 202
        check_id = created.json()["id"]

        waiting = wait_for(client, check_id, lambda item: item["status"] == "waiting_captcha")
        assert waiting["demo"] is True
        assert waiting["sources"]["fedresurs"]["status"] == "ok"
        assert waiting["sources"]["sudrf"]["status"] == "ok"
        captcha = waiting["sources"]["fssp"]

        wrong = client.post(
            f"/api/checks/{check_id}/sources/fssp/captcha",
            json={"token": captcha["captcha_token"], "answer": "0000"},
        )
        assert wrong.status_code == 200
        captcha = wait_for(client, check_id, lambda item: item["sources"]["fssp"]["status"] == "captcha_required")["sources"]["fssp"]

        solved = client.post(
            f"/api/checks/{check_id}/sources/fssp/captcha",
            json={"token": captcha["captcha_token"], "answer": "1234"},
        )
        assert solved.status_code == 200
        done = wait_for(client, check_id, lambda item: item["status"] == "done")
        assert done["sources"]["fssp"]["status"] == "ok"
        assert done["risk"]["level"] == "red"
        assert done["risk"]["complete"] is True

        assert client.delete(f"/api/checks/{check_id}").status_code == 204
        assert client.get(f"/api/checks/{check_id}").status_code == 404


def test_validation_and_security_headers(query_payload: dict) -> None:
    with TestClient(create_app(demo_delay=0)) as client:
        query_payload["birth_date"] = "1990"
        assert client.post("/api/checks", json=query_payload).status_code == 422
        response = client.get("/")
        assert response.status_code == 200
        assert "SellerCheck" in response.text
        assert response.headers["x-content-type-options"] == "nosniff"
        assert response.headers["cache-control"] == "no-store"
        assert "default-src 'self'" in response.headers["content-security-policy"]
        assert "'sha256-s0V95TlNdPQqOnGD+HSOy3m7cCPAGuVnwD+3eC7igA8='" in response.headers["content-security-policy"]
        assert "access-control-allow-origin" not in response.headers
        static_response = client.get("/static/styles.css")
        assert static_response.status_code == 200
        assert static_response.headers["cache-control"] == "public, max-age=300"


def test_demo_mode_endpoint() -> None:
    with TestClient(create_app(demo_delay=0)) as client:
        response = client.get("/api/mode")
        assert response.status_code == 200
        assert response.json() == {"fedresurs": "demo", "sudrf": "demo", "fssp": "demo"}


def test_live_mode_requires_contact(monkeypatch) -> None:
    monkeypatch.setenv("SELLERCHECK_FSSP_MODE", "live")
    monkeypatch.delenv("SELLERCHECK_FSSP_CONTACT", raising=False)
    try:
        create_app(demo_delay=0)
    except ValueError as exc:
        assert "контакт" in str(exc)
    else:
        raise AssertionError("Live-режим без контакта проекта должен быть запрещён")


def test_mixed_mode_with_fixture_backed_live_fssp(query_payload: dict, monkeypatch) -> None:
    import json
    from pathlib import Path

    import httpx

    from app.sources.fssp import FsspAdapter

    fixtures = Path(__file__).parent / "fixtures" / "fssp"

    def response(name: str) -> httpx.Response:
        html = (fixtures / name).read_text(encoding="utf-8")
        return httpx.Response(200, text=f"sellercheck({json.dumps({'data': html}, ensure_ascii=False)})")

    def handler(request: httpx.Request) -> httpx.Response:
        if "code" not in request.url.params:
            return response("captcha.html")
        if request.url.params["code"] == "wrong":
            return response("captcha_retry.html")
        return response("results.html")

    transport = httpx.MockTransport(handler)
    clients: list[httpx.AsyncClient] = []

    def client_factory() -> httpx.AsyncClient:
        client = httpx.AsyncClient(transport=transport)
        clients.append(client)
        return client

    def build_adapter(contact: str) -> FsspAdapter:
        assert contact == "tests@example.invalid"
        return FsspAdapter(contact, min_request_interval=0, client_factory=client_factory)

    monkeypatch.setenv("SELLERCHECK_FSSP_MODE", "live")
    monkeypatch.setenv("SELLERCHECK_FSSP_CONTACT", "tests@example.invalid")
    monkeypatch.setattr("app.main.FsspAdapter", build_adapter)

    with TestClient(create_app(demo_delay=0)) as client:
        assert client.get("/api/mode").json() == {"fedresurs": "demo", "sudrf": "demo", "fssp": "live"}
        created = client.post("/api/checks", json=query_payload)
        assert created.status_code == 202
        assert created.json()["demo"] is False
        check_id = created.json()["id"]

        waiting = wait_for(client, check_id, lambda item: item["status"] == "waiting_captcha")
        assert waiting["sources"]["fedresurs"]["demo"] is True
        assert waiting["sources"]["sudrf"]["demo"] is True
        captcha = waiting["sources"]["fssp"]
        assert captcha["demo"] is False

        wrong = client.post(
            f"/api/checks/{check_id}/sources/fssp/captcha",
            json={"token": captcha["captcha_token"], "answer": "wrong"},
        )
        assert wrong.status_code == 200
        retried = wait_for(
            client,
            check_id,
            lambda item: item["sources"]["fssp"]["status"] == "captcha_required"
            and item["sources"]["fssp"]["captcha_token"] != captcha["captcha_token"],
        )
        new_captcha = retried["sources"]["fssp"]

        solved = client.post(
            f"/api/checks/{check_id}/sources/fssp/captcha",
            json={"token": new_captcha["captcha_token"], "answer": "Ab12"},
        )
        assert solved.status_code == 200
        done = wait_for(client, check_id, lambda item: item["status"] == "done")
        assert done["sources"]["fssp"]["status"] == "ok"
        assert done["sources"]["fssp"]["demo"] is False
        assert done["sources"]["fssp"]["findings"][0]["amount"] == 74_500
        assert done["risk"]["complete"] is True
        assert client.delete(f"/api/checks/{check_id}").status_code == 204

    assert all(source_client.is_closed for source_client in clients)


def test_check_creation_limit_does_not_count_page_requests(query_payload: dict) -> None:
    with TestClient(create_app(demo_delay=0)) as client:
        for _ in range(12):
            assert client.get("/api/health").status_code == 200
        created = client.post("/api/checks", json=query_payload)
        assert created.status_code == 202


def test_live_fssp_configures_selected_captcha_provider(monkeypatch) -> None:
    from app.models import SourceName

    monkeypatch.setenv("SELLERCHECK_FSSP_MODE", "live")
    monkeypatch.setenv("SELLERCHECK_FSSP_CONTACT", "tests@example.invalid")
    monkeypatch.setenv("SELLERCHECK_FSSP_CAPTCHA_PROVIDER", "rucaptcha")
    monkeypatch.setenv("SELLERCHECK_FSSP_CAPTCHA_API_KEY", "test-api-key")

    with TestClient(create_app(demo_delay=0)) as client:
        adapter = client.app.state.check_service.adapters[SourceName.FSSP]
        assert adapter.captcha_solver is not None
        assert adapter.captcha_solver.provider == "rucaptcha"
        assert "автоматическая капча" in adapter.coverage


def test_live_fssp_configures_optional_proxy(monkeypatch) -> None:
    from app.models import SourceName

    monkeypatch.setenv("SELLERCHECK_FSSP_MODE", "live")
    monkeypatch.setenv("SELLERCHECK_FSSP_CONTACT", "tests@example.invalid")
    monkeypatch.setenv("SELLERCHECK_FSSP_PROXY", "http://proxy.example:8080")
    monkeypatch.delenv("SELLERCHECK_FSSP_CAPTCHA_API_KEY", raising=False)

    with TestClient(create_app(demo_delay=0)) as client:
        adapter = client.app.state.check_service.adapters[SourceName.FSSP]
        assert adapter.proxy == "http://proxy.example:8080"
