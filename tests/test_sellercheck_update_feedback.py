import sqlite3
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from app.core.feedback import PAGE_SIZE, FeedbackSubmission
from app.main import create_app

ADMIN = ("test-owner", "test-password")
FEEDBACK_URL = "/api/feedback"
ADMIN_URL = "/admin/feedback"


@pytest.fixture
def feedback_db(monkeypatch, tmp_path):
    path = tmp_path / "feedback.sqlite3"
    monkeypatch.setenv("SELLERCHECK_FEEDBACK_DB_PATH", str(path))
    for source in ("FEDRESURS", "FSSP", "SUDRF"):
        monkeypatch.setenv(f"SELLERCHECK_{source}_MODE", "demo")
    monkeypatch.setenv("SELLERCHECK_FEEDBACK_ADMIN_USERNAME", ADMIN[0])
    monkeypatch.setenv("SELLERCHECK_FEEDBACK_ADMIN_PASSWORD", ADMIN[1])
    monkeypatch.delenv("SELLERCHECK_FEEDBACK_ADMIN_REQUIRE_HTTPS", raising=False)
    return path


def payload(**updates):
    return {"submission_id": str(uuid4()), "clarity": "partly", "operation": "ok", **updates}


def test_feedback_survives_restart_and_requires_authorization(feedback_db):
    submission = payload(comment="Разобрался <em>сам</em> & без подсказки.")
    with TestClient(create_app(demo_delay=0)) as client:
        empty = client.get(ADMIN_URL, auth=ADMIN)
        assert empty.status_code == 200 and "Отзывов пока нет" in empty.text
        response = client.post(FEEDBACK_URL, json=submission)
        assert response.status_code == 201 and response.json() == {"saved": True}
        assert client.post(FEEDBACK_URL, json=submission).status_code == 200
        assert client.post(FEEDBACK_URL, json={**submission, "clarity": "no"}).status_code == 409

    with TestClient(create_app(demo_delay=0)) as client:
        unauthorized = client.get(ADMIN_URL)
        assert unauthorized.status_code == 401
        assert unauthorized.headers["www-authenticate"] == 'Basic realm="SellerCheck"'
        assert client.get(f"{ADMIN_URL}?page=1", auth=(ADMIN[0], "invalid")).status_code == 401
        assert client.get(FEEDBACK_URL).status_code == 405

        page = client.get(ADMIN_URL, auth=ADMIN)
        assert page.status_code == 200 and page.headers["cache-control"] == "no-store"
        assert page.text.count("&lt;em&gt;сам&lt;/em&gt; &amp; без подсказки.") == 1
        assert "<em>сам</em>" not in page.text
        assert "Частично" in page.text and "Да, всё работало" in page.text
        assert "datetime=" in page.text

    with sqlite3.connect(feedback_db) as conn:
        assert [row[1] for row in conn.execute("PRAGMA table_info(feedback)")] == [
            "id", "submitted_at", "clarity", "operation", "comment"
        ]
        assert conn.execute("SELECT COUNT(*) FROM feedback").fetchone() == (1,)


def test_feedback_admin_is_closed_without_credentials(feedback_db, monkeypatch):
    monkeypatch.delenv("SELLERCHECK_FEEDBACK_ADMIN_PASSWORD")
    with TestClient(create_app(demo_delay=0)) as client:
        assert client.get(ADMIN_URL).status_code == 503
        assert client.get(ADMIN_URL, auth=ADMIN).status_code == 503
        assert client.post(FEEDBACK_URL, json=payload()).status_code == 201


def test_feedback_admin_requires_https_in_production(feedback_db, monkeypatch):
    monkeypatch.setenv("SELLERCHECK_FEEDBACK_ADMIN_REQUIRE_HTTPS", "true")
    with TestClient(create_app(demo_delay=0)) as client:
        insecure = client.get(ADMIN_URL, auth=ADMIN)
        assert insecure.status_code == 403
        assert "www-authenticate" not in insecure.headers
        assert client.get(f"https://testserver{ADMIN_URL}").status_code == 401
        assert client.get(f"https://testserver{ADMIN_URL}", auth=ADMIN).status_code == 200


@pytest.mark.parametrize(
    "updates",
    [
        {"clarity": "unknown"},
        {"operation": "other"},
        {"submission_id": "invalid"},
        {"comment": "я" * 801},
        {"report_id": "should-not-be-saved"},
    ],
)
def test_feedback_rejects_invalid_values(feedback_db, updates):
    with TestClient(create_app(demo_delay=0)) as client:
        response = client.post(FEEDBACK_URL, json=payload(**updates))
        assert response.status_code == 422
        assert not feedback_db.exists()


def test_feedback_body_limit_and_rate_limit(feedback_db):
    with TestClient(create_app(demo_delay=0)) as client:
        response = client.post(
            FEEDBACK_URL, content=b" " * (24 * 1024), headers={"Content-Type": "application/json"}
        )
        assert response.status_code == 413
        assert client.post(FEEDBACK_URL, data={"clarity": "yes"}).status_code == 415
        for _ in range(8):
            assert client.post(FEEDBACK_URL, json=payload()).status_code == 201
        assert client.post(FEEDBACK_URL, json=payload()).status_code == 429
        assert client.get(ADMIN_URL, auth=ADMIN).status_code == 200


def test_feedback_does_not_confirm_failed_write(feedback_db, monkeypatch):
    feedback_db.touch()
    monkeypatch.setenv("SELLERCHECK_FEEDBACK_DB_PATH", str(feedback_db / "new.sqlite3"))
    with TestClient(create_app(demo_delay=0)) as client:
        response = client.post(FEEDBACK_URL, json=payload())
        assert response.status_code == 503
        assert "saved" not in response.json()


def test_feedback_pagination_is_newest_first(feedback_db):
    app = create_app(demo_delay=0)
    store = app.state.feedback_store
    for index in range(PAGE_SIZE + 1):
        store.save(FeedbackSubmission.model_validate(payload(comment=f"Отзыв №{index:02}.")))

    with TestClient(app) as client:
        first = client.get(ADMIN_URL, auth=ADMIN)
        assert first.status_code == 200
        assert f"Отзыв №{PAGE_SIZE:02}." in first.text and "Отзыв №00." not in first.text
        assert 'href="?page=2" rel="next"' in first.text
        second = client.get(f"{ADMIN_URL}?page=2", auth=ADMIN)
        assert second.status_code == 200 and "Отзыв №00." in second.text
        assert 'href="?page=1" rel="prev"' in second.text and 'rel="next"' not in second.text
