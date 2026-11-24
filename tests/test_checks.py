import asyncio

from app.core.checks import CheckService
from app.core.session_store import SessionStore
from app.models import SellerQuery, SourceName, SourceState, SourceStatus, utcnow
from app.sources.base import SourceAdapter
from app.sources.mock import MockFSSPAdapter, MockSudrfAdapter


class BrokenAdapter(SourceAdapter):
    name = SourceName.FEDRESURS
    manual_url = "https://fedresurs.ru/"
    coverage = "test"

    async def start(self, query: SellerQuery) -> SourceState:
        raise RuntimeError("fixture failure; query must not appear in logs")


def test_one_failed_source_does_not_cancel_others(query_payload: dict) -> None:
    async def scenario() -> None:
        store = SessionStore()
        service = CheckService(store, {
            SourceName.FEDRESURS: BrokenAdapter(),
            SourceName.SUDRF: MockSudrfAdapter(delay=0),
            SourceName.FSSP: MockFSSPAdapter(delay=0),
        })
        try:
            created = await service.start(SellerQuery.model_validate(query_payload))
            for _ in range(100):
                result = await store.get(created.id)
                if result and result.sources[SourceName.FEDRESURS].status is SourceStatus.ERROR and result.sources[SourceName.SUDRF].status is SourceStatus.OK:
                    break
                await asyncio.sleep(0.01)
            assert result is not None
            assert result.sources[SourceName.FEDRESURS].status is SourceStatus.ERROR
            assert result.sources[SourceName.SUDRF].status is SourceStatus.OK
            assert result.sources[SourceName.FSSP].status is SourceStatus.CAPTCHA_REQUIRED
            assert result.risk.complete is False
        finally:
            await service.shutdown()

    asyncio.run(scenario())


def test_delete_during_captcha_request_cancels_and_cleans_source(query_payload: dict) -> None:
    async def scenario() -> None:
        import json
        from pathlib import Path

        import httpx

        from app.models import CaptchaAnswer
        from app.sources.fssp import FsspAdapter

        html = (Path(__file__).parent / "fixtures" / "fssp" / "captcha.html").read_text(encoding="utf-8")
        entered = asyncio.Event()

        async def handler(request: httpx.Request) -> httpx.Response:
            if "code" in request.url.params:
                entered.set()
                await asyncio.sleep(60)
            return httpx.Response(200, text=f"sellercheck({json.dumps({'data': html}, ensure_ascii=False)})")

        clients: list[httpx.AsyncClient] = []

        def client_factory() -> httpx.AsyncClient:
            client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
            clients.append(client)
            return client

        adapter = FsspAdapter("tests@example.invalid", min_request_interval=0, client_factory=client_factory)
        store = SessionStore()
        service = CheckService(store, {SourceName.FSSP: adapter})
        try:
            created = await service.start(SellerQuery.model_validate(query_payload))
            result = None
            for _ in range(100):
                result = await store.get(created.id)
                if result and result.sources[SourceName.FSSP].status is SourceStatus.CAPTCHA_REQUIRED:
                    break
                await asyncio.sleep(0.01)
            assert result is not None
            captcha = result.sources[SourceName.FSSP]
            pending = await service.submit_captcha(
                created.id,
                SourceName.FSSP,
                CaptchaAnswer(token=captcha.captcha_token, answer="Ab12"),
            )
            assert pending is not None
            pending_source = pending.sources[SourceName.FSSP]
            assert pending_source.status is SourceStatus.PENDING
            assert pending_source.captcha_token == captcha.captcha_token
            assert pending_source.captcha_image == captcha.captcha_image

            await entered.wait()
            assert await service.delete(created.id) is True
            assert await store.get(created.id) is None
            assert adapter._sessions == {}
            assert all(client.is_closed for client in clients)
            assert service._tasks.get(created.id, set()) == set()
        finally:
            await service.shutdown()

    asyncio.run(scenario())
