from __future__ import annotations

import asyncio
import logging
import secrets
import time
from uuid import uuid4

from app.core.risk import evaluate_risk, overall_status
from app.core.session_store import SessionStore
from app.models import (
    BrowserAction,
    CaptchaAnswer,
    CheckResult,
    CheckStatus,
    SellerQuery,
    SourceName,
    SourceState,
    SourceStatus,
    utcnow,
)
from app.sources.base import SourceAdapter
from app.sources.mock import demo_adapters

logger = logging.getLogger(__name__)
NEXT_STEPS = [
    "Проверьте автомобиль по VIN и сопоставьте данные с ПТС и СТС.",
    "Проверьте залог в реестре уведомлений о залоге движимого имущества.",
    "Уточните ограничения на регистрационные действия в ГИБДД.",
    "Сверьте паспорт продавца и данные в договоре купли-продажи.",
    "Используйте безопасную схему оплаты после завершения проверок.",
]


class CheckService:
    def __init__(self, store: SessionStore, adapters: dict[SourceName, SourceAdapter] | None = None) -> None:
        self.store = store
        self.adapters = adapters or demo_adapters()
        self._tasks: dict[str, set[asyncio.Task[None]]] = {}

    async def start(self, query: SellerQuery) -> CheckResult:
        created = utcnow()
        states = {name: adapter.pending_state() for name, adapter in self.adapters.items()}
        result = CheckResult(
            id=str(uuid4()),
            status=CheckStatus.RUNNING,
            demo=all(adapter.demo for adapter in self.adapters.values()),
            created_at=created,
            expires_at=created + self.store.ttl,
            risk=evaluate_risk(states.values()),
            sources=states,
            next_steps=NEXT_STEPS,
        )
        await self.store.create(result)
        self._track(result.id, self._run_all(result.id, query))
        return result

    async def _run_all(self, check_id: str, query: SellerQuery) -> None:
        await asyncio.gather(*(self._run_source(check_id, adapter, query) for adapter in self.adapters.values()))

    async def _run_source(self, check_id: str, adapter: SourceAdapter, query: SellerQuery) -> None:
        started = time.monotonic()
        try:
            state = await asyncio.wait_for(adapter.start(query), timeout=adapter.start_timeout)
        except TimeoutError:
            state = self._error_state(adapter, SourceStatus.UNAVAILABLE, "Источник не ответил вовремя")
        except asyncio.CancelledError:
            raise
        except Exception:
            state = self._error_state(adapter, SourceStatus.ERROR, "Не удалось обработать ответ источника")
        await self._save_state(check_id, state)
        logger.info("source=%s status=%s duration_ms=%d", adapter.name.value, state.status.value, int((time.monotonic() - started) * 1000))

    async def submit_captcha(self, check_id: str, source: SourceName, answer: CaptchaAnswer) -> CheckResult | None:
        current = await self.store.get(check_id)
        if current is None or source not in current.sources:
            return None
        state = current.sources[source]
        if state.status is not SourceStatus.CAPTCHA_REQUIRED or not state.captcha_token:
            raise ValueError("Для этого источника сейчас не требуется капча")
        if not secrets.compare_digest(answer.token, state.captcha_token):
            raise ValueError("Сессия капчи недействительна; обновите отчёт")
        pending = self.adapters[source].pending_state()
        pending.message = "Проверяем введённый код"
        # Сохраняем токен, чтобы удаление во время запроса очистило сессию источника.
        pending.captcha_token = state.captcha_token
        pending.captcha_image = state.captcha_image
        await self._save_state(check_id, pending)
        self._track(check_id, self._run_captcha(check_id, source, answer.token, answer.answer))
        return await self.store.get(check_id)

    async def _run_captcha(self, check_id: str, source: SourceName, token: str, answer: str) -> None:
        adapter = self.adapters[source]
        started = time.monotonic()
        try:
            state = await asyncio.wait_for(adapter.submit_captcha(token, answer), timeout=30)
        except TimeoutError:
            state = self._error_state(adapter, SourceStatus.UNAVAILABLE, "Источник не ответил вовремя")
        except asyncio.CancelledError:
            raise
        except Exception:
            state = self._error_state(adapter, SourceStatus.ERROR, "Не удалось продолжить проверку после капчи")
        await self._save_state(check_id, state)
        logger.info("source=%s captcha_status=%s duration_ms=%d", source.value, state.status.value, int((time.monotonic() - started) * 1000))

    async def collect_manual(self, check_id: str, source: SourceName, action: BrowserAction) -> CheckResult | None:
        current = await self.store.get(check_id)
        if current is None or source not in current.sources:
            return None
        state = current.sources[source]
        if state.status is not SourceStatus.MANUAL_REQUIRED or not state.action_token:
            raise ValueError("Для этого источника сейчас не требуется ручной браузерный запрос")
        if not secrets.compare_digest(action.token, state.action_token):
            raise ValueError("Браузерная сессия недействительна; начните новую проверку")
        pending = self.adapters[source].pending_state()
        pending.message = "Считываем ответ, полученный официальным сайтом в открытом окне"
        # Сохраняем токен, чтобы удаление во время чтения закрыло браузерный контекст.
        pending.action_token = state.action_token
        await self._save_state(check_id, pending)
        self._track(check_id, self._run_manual(check_id, source, action.token))
        return await self.store.get(check_id)

    async def _run_manual(self, check_id: str, source: SourceName, token: str) -> None:
        adapter = self.adapters[source]
        started = time.monotonic()
        try:
            state = await asyncio.wait_for(adapter.collect_manual(token), timeout=30)
        except TimeoutError:
            state = self._error_state(adapter, SourceStatus.UNAVAILABLE, "Не удалось своевременно считать результат браузерного поиска")
        except asyncio.CancelledError:
            raise
        except Exception:
            state = self._error_state(adapter, SourceStatus.ERROR, "Не удалось обработать результат браузерного поиска")
        await self._save_state(check_id, state)
        logger.info("source=%s manual_status=%s duration_ms=%d", source.value, state.status.value, int((time.monotonic() - started) * 1000))

    async def _save_state(self, check_id: str, state: SourceState) -> None:
        current = await self.store.get(check_id)
        if current is None:
            return
        current.sources[state.source] = state
        await self.store.update_source(
            check_id,
            state.source,
            state,
            evaluate_risk(current.sources.values()),
            overall_status(current.sources.values()),
        )

    @staticmethod
    def _error_state(adapter: SourceAdapter, status: SourceStatus, message: str) -> SourceState:
        return SourceState(
            source=adapter.name,
            status=status,
            message=message,
            finished_at=utcnow(),
            manual_url=adapter.manual_url,
            coverage=adapter.coverage,
            demo=adapter.demo,
        )

    def _track(self, check_id: str, coroutine: object) -> None:
        task = asyncio.create_task(coroutine)  # type: ignore[arg-type]
        self._tasks.setdefault(check_id, set()).add(task)
        task.add_done_callback(lambda done: self._tasks.get(check_id, set()).discard(done))

    async def delete(self, check_id: str) -> bool:
        tasks = list(self._tasks.pop(check_id, set()))
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        current = await self.store.get(check_id)
        if current:
            for source, state in current.sources.items():
                if state.captcha_token:
                    await self.adapters[source].discard_captcha(state.captcha_token)
                if state.action_token:
                    await self.adapters[source].discard_manual(state.action_token)
        return await self.store.delete(check_id)

    async def shutdown(self) -> None:
        tasks = [task for group in self._tasks.values() for task in group]
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self._tasks.clear()
        for adapter in self.adapters.values():
            await adapter.close()
