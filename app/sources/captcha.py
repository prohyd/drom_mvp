from __future__ import annotations

import asyncio
import time
from collections.abc import Callable
from typing import Any

import httpx

CAPTCHA_PROVIDERS = {
    "2captcha": "https://2captcha.com",
    "rucaptcha": "https://rucaptcha.com",
}
MAX_SERVICE_RESPONSE_BYTES = 64 * 1024


class CaptchaSolveError(RuntimeError):
    """The captcha service could not return a usable answer."""


class ImageCaptchaSolver:
    """Solve a base64 image through the API shared by 2Captcha and RuCaptcha."""

    def __init__(
        self,
        api_key: str,
        *,
        provider: str = "2captcha",
        timeout: float = 10,
        max_wait: float = 60,
        poll_interval: float = 5,
        client_factory: Callable[[], httpx.AsyncClient] | None = None,
    ) -> None:
        api_key = api_key.strip()
        provider = provider.strip().lower()
        if not api_key:
            raise ValueError("Для сервиса распознавания капчи нужен API-ключ")
        if provider not in CAPTCHA_PROVIDERS:
            raise ValueError("Сервис капчи должен быть 2captcha или rucaptcha")
        if timeout <= 0 or max_wait <= 0 or poll_interval < 0:
            raise ValueError("Таймауты сервиса капчи должны быть положительными")
        self.provider = provider
        self.timeout = timeout
        self.max_wait = max_wait
        self.poll_interval = poll_interval
        self._api_key = api_key
        self._base_url = CAPTCHA_PROVIDERS[provider]
        self._client_factory = client_factory or self._create_client

    def _create_client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(timeout=httpx.Timeout(self.timeout), follow_redirects=False)

    async def solve(self, image: str) -> str:
        try:
            encoded_image = image.split(",", 1)[1]
        except IndexError as exc:
            raise CaptchaSolveError("Некорректное изображение капчи") from exc
        if not encoded_image:
            raise CaptchaSolveError("Пустое изображение капчи")

        client = self._client_factory()
        try:
            created = await self._request(
                client,
                "POST",
                "/in.php",
                data={
                    "key": self._api_key,
                    "method": "base64",
                    "body": encoded_image,
                    "json": "1",
                },
            )
            task_id = self._successful_value(created)
            if not task_id or len(task_id) > 128:
                raise CaptchaSolveError("Сервис капчи вернул некорректный идентификатор задачи")

            deadline = time.monotonic() + self.max_wait
            await self._sleep_before_poll(deadline)
            while time.monotonic() < deadline:
                result = await self._request(
                    client,
                    "GET",
                    "/res.php",
                    params={
                        "key": self._api_key,
                        "action": "get",
                        "id": task_id,
                        "json": "1",
                    },
                )
                request_value = result.get("request")
                if result.get("status") == 0 and request_value == "CAPCHA_NOT_READY":
                    await self._sleep_before_poll(deadline)
                    continue
                answer = self._successful_value(result)
                if not answer or len(answer) > 64:
                    raise CaptchaSolveError("Сервис капчи вернул некорректный ответ")
                return answer
            raise CaptchaSolveError("Сервис капчи не вернул ответ вовремя")
        finally:
            await client.aclose()

    async def _sleep_before_poll(self, deadline: float) -> None:
        remaining = deadline - time.monotonic()
        if remaining > 0:
            await asyncio.sleep(min(self.poll_interval, remaining))

    async def _request(
        self,
        client: httpx.AsyncClient,
        method: str,
        path: str,
        **kwargs: Any,
    ) -> dict[str, Any]:
        try:
            response = await client.request(method, f"{self._base_url}{path}", **kwargs)
        except (httpx.HTTPError, ValueError) as exc:
            raise CaptchaSolveError("Не удалось связаться с сервисом капчи") from exc
        if response.status_code != 200:
            raise CaptchaSolveError(f"Сервис капчи недоступен (HTTP {response.status_code})")
        if len(response.content) > MAX_SERVICE_RESPONSE_BYTES:
            raise CaptchaSolveError("Сервис капчи вернул слишком большой ответ")
        try:
            payload = response.json()
        except (ValueError, UnicodeDecodeError) as exc:
            raise CaptchaSolveError("Сервис капчи вернул не JSON") from exc
        if not isinstance(payload, dict):
            raise CaptchaSolveError("Сервис капчи вернул неожиданный ответ")
        return payload

    @staticmethod
    def _successful_value(payload: dict[str, Any]) -> str:
        if payload.get("status") != 1:
            error = payload.get("request")
            code = error if isinstance(error, str) and error.startswith("ERROR_") else "неизвестная ошибка"
            raise CaptchaSolveError(f"Сервис капчи отклонил задачу: {code}")
        value = payload.get("request")
        if not isinstance(value, (str, int)):
            raise CaptchaSolveError("Сервис капчи вернул неожиданный ответ")
        return str(value).strip()
