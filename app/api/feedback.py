from __future__ import annotations

import logging
import sqlite3
from datetime import datetime
from html import escape
from secrets import compare_digest
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.security import HTTPBasic
from pydantic import ValidationError

from app.core.feedback import CLARITY_LABELS, OPERATION_LABELS, FeedbackConflict, FeedbackStore, FeedbackSubmission

router = APIRouter()
basic_auth = HTTPBasic(auto_error=False, realm="SellerCheck")
logger = logging.getLogger(__name__)
MAX_BODY_SIZE = 12 * 1024


@router.post("/api/feedback", status_code=201)
async def submit_feedback(request: Request) -> JSONResponse:
    content_type = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    if content_type != "application/json":
        raise HTTPException(415, "Отправьте отзыв в формате JSON.")

    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > MAX_BODY_SIZE:
            raise HTTPException(413, "Отзыв слишком большой.")
        body.extend(chunk)
    try:
        submission = FeedbackSubmission.model_validate_json(body)
    except ValidationError as exc:
        raise HTTPException(422, "Проверьте оба ответа и длину комментария.") from exc

    store: FeedbackStore = request.app.state.feedback_store
    try:
        inserted = await run_in_threadpool(store.save, submission)
    except FeedbackConflict as exc:
        raise HTTPException(409, "Номер отправки уже использован для другого отзыва.") from exc
    except (OSError, sqlite3.Error) as exc:
        logger.exception("Could not save feedback")
        raise HTTPException(503, "Не удалось сохранить отзыв. Повторите попытку позже.") from exc
    return JSONResponse({"saved": True}, status_code=201 if inserted else 200)


async def require_admin(request: Request) -> None:
    username, password = request.app.state.feedback_admin_credentials
    if not username or not password:
        raise HTTPException(503, "Доступ к отзывам не настроен.")
    if request.app.state.feedback_admin_require_https and request.url.scheme != "https":
        raise HTTPException(403, "Просмотр отзывов доступен через HTTPS.")
    credentials = await basic_auth(request)
    if credentials is not None:
        valid_username = compare_digest(credentials.username.encode(), username.encode())
        valid_password = compare_digest(credentials.password.encode(), password.encode())
        if valid_username and valid_password:
            return
    raise HTTPException(401, "Требуется вход.", headers={"WWW-Authenticate": 'Basic realm="SellerCheck"'})


@router.get("/admin/feedback", dependencies=[Depends(require_admin)], response_class=HTMLResponse)
def admin_feedback(request: Request, page: Annotated[int, Query(ge=1, le=1_000_000)] = 1) -> str:
    store: FeedbackStore = request.app.state.feedback_store
    try:
        rows, has_next = store.page(page)
    except (OSError, sqlite3.Error) as exc:
        logger.exception("Could not read feedback")
        raise HTTPException(503, "Хранилище отзывов временно недоступно.") from exc

    if rows:
        items = []
        for row in rows:
            timestamp = datetime.fromisoformat(row["submitted_at"])
            items.append(
                f'<tr><td><time datetime="{timestamp.isoformat()}">{timestamp:%d.%m.%Y %H:%M}</time></td>'
                f'<td>{CLARITY_LABELS[row["clarity"]]}</td><td>{OPERATION_LABELS[row["operation"]]}</td>'
                f'<td class="comment">{escape(row["comment"]) or "—"}</td></tr>'
            )
        content = (
            '<div class="feedback-table"><table><thead><tr>'
            '<th scope="col">Дата (UTC)</th><th scope="col">Понятность отчёта</th>'
            '<th scope="col">Работа сайта</th><th scope="col">Комментарий</th>'
            f'</tr></thead><tbody>{"".join(items)}</tbody></table></div>'
        )
    else:
        content = "<p>Отзывов пока нет.</p>" if page == 1 else "<p>На этой странице нет отзывов.</p>"

    links = []
    if page > 1:
        links.append(f'<a href="?page={page - 1}" rel="prev">Предыдущая</a>')
    if has_next:
        links.append(f'<a href="?page={page + 1}" rel="next">Следующая</a>')
    pagination = ""
    if links:
        pagination = f'<nav aria-label="Страницы отзывов"><span>Страница {page}</span>{"".join(links)}</nav>'

    return f"""<!doctype html>
<html lang="ru">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>Отзывы о SellerCheck</title>
  <link rel="stylesheet" href="/static/feedback-admin.css">
</head>
<body>
  <main>
    <h1>Отзывы о SellerCheck</h1>
    {content}
    {pagination}
  </main>
</body>
</html>"""
