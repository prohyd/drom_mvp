import asyncio
from datetime import timedelta
from uuid import uuid4

from app.core.risk import evaluate_risk
from app.core.session_store import SessionStore
from app.models import CheckResult, CheckStatus, SourceName, SourceState, SourceStatus, utcnow


def test_session_expires() -> None:
    async def scenario() -> None:
        store = SessionStore(ttl=timedelta(milliseconds=20))
        now = utcnow()
        state = SourceState(
            source=SourceName.FSSP,
            status=SourceStatus.NOT_FOUND,
            message="test",
            manual_url="https://fssp.gov.ru/iss/ip",
            coverage="test",
        )
        result = CheckResult(
            id=str(uuid4()),
            status=CheckStatus.DONE,
            created_at=now,
            expires_at=now + store.ttl,
            risk=evaluate_risk([state]),
            sources={SourceName.FSSP: state},
            next_steps=[],
        )
        await store.create(result)
        assert await store.get(result.id) is not None
        await asyncio.sleep(0.03)
        assert await store.get(result.id) is None

    asyncio.run(scenario())
