from __future__ import annotations

import asyncio
import os
from collections import defaultdict, deque
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from time import monotonic

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from app.api.feedback import router as feedback_router
from app.api.routes import router
from app.core.checks import CheckService
from app.core.feedback import FeedbackStore
from app.core.session_store import SessionStore
from app.models import SourceName
from app.sources.captcha import CAPTCHA_PROVIDERS, ImageCaptchaSolver
from app.sources.fedresurs import FedresursBrowserAdapter
from app.sources.fedresurs_cookie import FedresursCookieAdapter
from app.sources.fedresurs_rest import FedresursRestAdapter
from app.sources.fssp import FsspAdapter
from app.sources.mock import demo_adapters
from app.sources.sudrf import MoscowSudrfAdapter

STATIC_DIR = Path(__file__).resolve().parent / "static"


class RateLimitMiddleware:
    """Small per-process limiter; use a shared limiter for multi-worker deployment."""

    POST_LIMITS = {"/api/checks": 10, "/api/feedback": 10}

    def __init__(self, app: FastAPI) -> None:
        self.app = app
        self.requests: dict[str, deque[float]] = defaultdict(deque)

    async def __call__(self, scope: dict, receive: object, send: object) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)  # type: ignore[arg-type]
            return
        client = scope.get("client")
        ip = client[0] if client else "unknown"
        route = scope.get("path") if scope.get("method") == "POST" else None
        bucket_key = f"{ip}:{route}" if route in self.POST_LIMITS else f"{ip}:general"
        now = monotonic()
        bucket = self.requests[bucket_key]
        while bucket and bucket[0] <= now - 60:
            bucket.popleft()
        limit = self.POST_LIMITS.get(route, 120)
        if len(bucket) >= limit:
            response = JSONResponse(status_code=429, content={"detail": "Слишком много запросов. Повторите через минуту."})
            await response(scope, receive, send)  # type: ignore[arg-type]
            return
        bucket.append(now)
        if len(self.requests) > 1000:
            self.requests = defaultdict(
                deque, {key: value for key, value in self.requests.items() if value and value[-1] > now - 60}
            )
        await self.app(scope, receive, send)  # type: ignore[arg-type]


class SecurityHeadersMiddleware:
    def __init__(self, app: FastAPI) -> None:
        self.app = app

    async def __call__(self, scope: dict, receive: object, send: object) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)  # type: ignore[arg-type]
            return

        async def send_with_headers(message: dict) -> None:
            if message["type"] == "http.response.start":
                headers = message.setdefault("headers", [])
                cache_control = b"public, max-age=300" if scope.get("path", "").startswith("/static/") else b"no-store"
                values = {
                    b"x-content-type-options": b"nosniff",
                    b"x-frame-options": b"DENY",
                    b"referrer-policy": b"no-referrer",
                    b"permissions-policy": b"camera=(), microphone=(), geolocation=()",
                    b"content-security-policy": b"default-src 'self'; img-src 'self' data:; style-src 'self' 'sha256-s0V95TlNdPQqOnGD+HSOy3m7cCPAGuVnwD+3eC7igA8='; script-src 'self'; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'",
                    b"cache-control": cache_control,
                }
                headers.extend((key, value) for key, value in values.items())
            await send(message)  # type: ignore[arg-type]

        await self.app(scope, receive, send_with_headers)  # type: ignore[arg-type]


def create_app(demo_delay: float | None = None) -> FastAPI:
    if demo_delay is None:
        demo_delay = float(os.getenv("SELLERCHECK_DEMO_DELAY", "0.35"))
    adapters = demo_adapters(demo_delay)
    fedresurs_mode = os.getenv("SELLERCHECK_FEDRESURS_MODE", "demo").strip().lower()
    if fedresurs_mode not in {"demo", "cookie", "browser", "browser-auto", "rest", "rest-demo"}:
        raise ValueError("SELLERCHECK_FEDRESURS_MODE должен быть demo, cookie, browser, browser-auto, rest-demo или rest")
    if fedresurs_mode == "cookie":
        adapters[SourceName.FEDRESURS] = FedresursCookieAdapter(
            session_cookie=os.getenv("SELLERCHECK_FEDRESURS_COOKIE", ""),
        )
    if fedresurs_mode in {"browser", "browser-auto"}:
        channel = os.getenv("SELLERCHECK_FEDRESURS_BROWSER_CHANNEL", "msedge").strip().lower()
        adapters[SourceName.FEDRESURS] = FedresursBrowserAdapter(
            channel=channel,
            automatic=fedresurs_mode == "browser-auto",
            session_cookie=os.getenv("SELLERCHECK_FEDRESURS_COOKIE", ""),
        )
    if fedresurs_mode in {"rest", "rest-demo"}:
        adapters[SourceName.FEDRESURS] = FedresursRestAdapter(
            login=os.getenv("SELLERCHECK_FEDRESURS_REST_LOGIN", ""),
            password=os.getenv("SELLERCHECK_FEDRESURS_REST_PASSWORD", ""),
            environment="demo" if fedresurs_mode == "rest-demo" else "prod",
        )

    fssp_mode = os.getenv("SELLERCHECK_FSSP_MODE", "demo").strip().lower()
    if fssp_mode not in {"demo", "live"}:
        raise ValueError("SELLERCHECK_FSSP_MODE должен быть demo или live")
    if fssp_mode == "live":
        contact = os.getenv("SELLERCHECK_FSSP_CONTACT", "")
        fssp_proxy = os.getenv("SELLERCHECK_FSSP_PROXY", "").strip()
        fssp_options = {"proxy": fssp_proxy} if fssp_proxy else {}
        captcha_provider = os.getenv("SELLERCHECK_FSSP_CAPTCHA_PROVIDER", "2captcha").strip().lower()
        if captcha_provider not in CAPTCHA_PROVIDERS:
            raise ValueError("SELLERCHECK_FSSP_CAPTCHA_PROVIDER должен быть 2captcha или rucaptcha")
        captcha_key = os.getenv("SELLERCHECK_FSSP_CAPTCHA_API_KEY", "")
        if captcha_key.strip():
            solver = ImageCaptchaSolver(captcha_key, provider=captcha_provider)
            adapters[SourceName.FSSP] = FsspAdapter(contact, captcha_solver=solver, **fssp_options)
        else:
            adapters[SourceName.FSSP] = FsspAdapter(contact, **fssp_options)

    sudrf_mode = os.getenv("SELLERCHECK_SUDRF_MODE", "demo").strip().lower()
    if sudrf_mode not in {"demo", "live", "moscow"}:
        raise ValueError("SELLERCHECK_SUDRF_MODE должен быть demo или live; moscow поддерживается для совместимости")
    if sudrf_mode in {"live", "moscow"}:
        contact = os.getenv("SELLERCHECK_SUDRF_CONTACT") or os.getenv("SELLERCHECK_FSSP_CONTACT", "")
        adapters[SourceName.SUDRF] = MoscowSudrfAdapter(contact)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        store = SessionStore()
        app.state.check_service = CheckService(store, adapters)

        async def cleanup() -> None:
            while True:
                await asyncio.sleep(60)
                await store.cleanup_expired()
                for adapter in adapters.values():
                    await adapter.cleanup_expired()

        cleanup_task = asyncio.create_task(cleanup())
        try:
            yield
        finally:
            cleanup_task.cancel()
            await asyncio.gather(cleanup_task, return_exceptions=True)
            await app.state.check_service.shutdown()

    app = FastAPI(title="SellerCheck", version="0.1.0", docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
    app.state.feedback_store = FeedbackStore(Path(os.getenv("SELLERCHECK_FEEDBACK_DB_PATH") or "local/feedback.sqlite3"))
    app.state.feedback_admin_credentials = (
        os.getenv("SELLERCHECK_FEEDBACK_ADMIN_USERNAME", ""),
        os.getenv("SELLERCHECK_FEEDBACK_ADMIN_PASSWORD", ""),
    )
    app.state.feedback_admin_require_https = os.getenv("SELLERCHECK_FEEDBACK_ADMIN_REQUIRE_HTTPS") == "true"
    app.add_middleware(RateLimitMiddleware)
    app.add_middleware(SecurityHeadersMiddleware)
    app.include_router(router)
    app.include_router(feedback_router)
    app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")

    @app.get("/", include_in_schema=False)
    async def index() -> FileResponse:
        return FileResponse(STATIC_DIR / "index.html")

    return app


app = create_app()
