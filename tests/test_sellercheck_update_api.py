from datetime import timedelta
from time import monotonic, sleep
from uuid import uuid4

from fastapi.testclient import TestClient

from app.main import create_app
from app.models import BankruptcyStatus, Finding, FindingKind, MatchConfidence, SourceName, SourceStatus
from app.sources.base import SourceAdapter


QUERY = {
    "last_name": "Селлерчек",
    "first_name": "Тест",
    "birth_date": "01.01.1990",
    "regions": ["77"],
}


def demo_app(monkeypatch):
    for source in ("FEDRESURS", "FSSP", "SUDRF"):
        monkeypatch.setenv(f"SELLERCHECK_{source}_MODE", "demo")
    return create_app(demo_delay=0)


def wait_for_status(client, report_url, status):
    deadline = monotonic() + 2
    while monotonic() < deadline:
        response = client.get(report_url)
        assert response.status_code == 200
        result = response.json()
        if result["status"] == status:
            return result
        sleep(0.01)
    raise AssertionError(f"Отчёт не достиг состояния {status}")


def test_linked_demo_report_keeps_demo_recommendation_through_captcha(monkeypatch):
    with TestClient(demo_app(monkeypatch)) as client:
        created = client.post("/api/checks", json=QUERY)
        assert created.status_code == 202
        report_id = created.json()["id"]
        report_url = f"/api/checks/{report_id}"
        assert client.get(f"/?report={report_id}").status_code == 200

        pending = wait_for_status(client, report_url, "waiting_captcha")
        assert pending["risk"]["recommendation"] == "demo"
        captcha = pending["sources"]["fssp"]
        answer = client.post(
            f"{report_url}/sources/fssp/captcha",
            json={"token": captcha["captcha_token"], "answer": "1234"},
        )
        assert answer.status_code == 200

        done = wait_for_status(client, report_url, "done")
        assert done["risk"]["recommendation"] == "demo"
        assert done["risk"]["basis"] is None
        assert done["sources"]["fssp"]["findings"]
        assert client.delete(report_url).status_code == 204
        assert client.get(report_url).status_code == 404


def test_expired_report_keeps_the_landing_route_available(monkeypatch):
    with TestClient(demo_app(monkeypatch)) as client:
        client.app.state.check_service.store.ttl = timedelta(0)
        created = client.post("/api/checks", json=QUERY)
        assert created.status_code == 202
        report_id = created.json()["id"]
        assert client.get(f"/?report={report_id}").status_code == 200
        assert client.get(f"/api/checks/{report_id}").status_code == 404


def test_report_recommendation_basis_and_feedback_api(monkeypatch, tmp_path):
    class SyntheticSource(SourceAdapter):
        demo = False
        manual_url = "https://example.test/"
        coverage = "Синтетический ответ"

        def __init__(self, name, status, findings=()):
            self.name = name
            self.status = status
            self.findings = list(findings)

        async def start(self, query):
            return self.pending_state().model_copy(update={
                "status": self.status,
                "findings": self.findings,
            })

    bankruptcy = Finding(
        source=SourceName.FEDRESURS,
        kind=FindingKind.BANKRUPTCY_NOTICE,
        title="Процедура банкротства",
        case_number="А00-101/2026",
        url="https://example.test/record/101",
        status="Действующая процедура: реализация имущества гражданина",
        bankruptcy_status=BankruptcyStatus.ACTIVE,
        bankruptcy_status_verified=True,
        match_confidence=MatchConfidence.HIGH,
        match_basis="Совпал ИНН",
    )
    adapters = {
        SourceName.FEDRESURS: SyntheticSource(SourceName.FEDRESURS, SourceStatus.OK, [bankruptcy]),
        SourceName.FSSP: SyntheticSource(SourceName.FSSP, SourceStatus.UNAVAILABLE),
        SourceName.SUDRF: SyntheticSource(SourceName.SUDRF, SourceStatus.NOT_FOUND),
    }
    monkeypatch.setattr("app.main.demo_adapters", lambda delay: adapters)
    monkeypatch.setenv("SELLERCHECK_FEEDBACK_DB_PATH", str(tmp_path / "feedback.sqlite3"))
    monkeypatch.setenv("SELLERCHECK_FEEDBACK_ADMIN_USERNAME", "owner")
    monkeypatch.setenv("SELLERCHECK_FEEDBACK_ADMIN_PASSWORD", "test-password")
    monkeypatch.delenv("SELLERCHECK_FEEDBACK_ADMIN_REQUIRE_HTTPS", raising=False)

    with TestClient(demo_app(monkeypatch)) as client:
        created = client.post("/api/checks", json=QUERY)
        assert created.status_code == 202
        report_id = created.json()["id"]
        done = wait_for_status(client, f"/api/checks/{report_id}", "done")
        risk = done["risk"]
        assert risk["recommendation"] == "avoid"
        assert "ФССП" in risk["incomplete_reason"]
        source = done["sources"][risk["basis"]["source"]]
        basis = source["findings"][risk["basis"]["finding_index"]]
        assert basis["case_number"] == "А00-101/2026"

        saved = client.post("/api/feedback", json={
            "submission_id": str(uuid4()),
            "clarity": "yes",
            "operation": "ok",
            "comment": "Основание нашлось в карточке источника.",
        })
        assert saved.status_code == 201
        assert saved.json() == {"saved": True}

        assert client.get("/admin/feedback").status_code == 401
        admin = client.get("/admin/feedback", auth=("owner", "test-password"))
        assert admin.status_code == 200
        assert "Основание нашлось в карточке источника." in admin.text
        assert report_id not in admin.text
