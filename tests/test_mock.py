import asyncio

from app.models import SellerQuery, SourceStatus
from app.sources.mock import (
    DEMO_CAPTCHA_ANSWER,
    DEMO_CAPTCHA_TOKEN,
    MockFedresursAdapter,
    MockFSSPAdapter,
)


def test_fedresurs_mock_returns_demo_finding(query_payload: dict) -> None:
    async def scenario() -> None:
        result = await MockFedresursAdapter(delay=0).start(SellerQuery.model_validate(query_payload))
        assert result.status is SourceStatus.OK
        assert result.findings[0].title.startswith("Демо:")

    asyncio.run(scenario())


def test_fssp_captcha_flow(query_payload: dict) -> None:
    async def scenario() -> None:
        adapter = MockFSSPAdapter(delay=0)
        query = SellerQuery.model_validate(query_payload)
        started = await adapter.start(query)
        assert started.status is SourceStatus.CAPTCHA_REQUIRED
        assert started.captcha_image.startswith("data:image/svg+xml;base64,")

        wrong = await adapter.submit_captcha(DEMO_CAPTCHA_TOKEN, "0000")
        assert wrong.status is SourceStatus.CAPTCHA_REQUIRED

        solved = await adapter.submit_captcha(DEMO_CAPTCHA_TOKEN, DEMO_CAPTCHA_ANSWER)
        assert solved.status is SourceStatus.OK
        assert solved.findings[0].amount == 74_500

    asyncio.run(scenario())
