from __future__ import annotations

from fastapi import APIRouter, HTTPException, Request, Response, status

from app.core.checks import CheckService
from app.core.regions import region_options
from app.models import BrowserAction, CaptchaAnswer, CheckResult, SellerQuery, SourceName

router = APIRouter(prefix="/api")


def service_from(request: Request) -> CheckService:
    return request.app.state.check_service


@router.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok"}


@router.get("/regions")
async def regions() -> list[dict[str, str]]:
    return region_options()


@router.get("/mode")
async def mode(request: Request) -> dict[str, str]:
    adapters = service_from(request).adapters
    return {source.value: "demo" if adapter.demo else "live" for source, adapter in adapters.items()}


@router.post("/checks", response_model=CheckResult, status_code=status.HTTP_202_ACCEPTED)
async def create_check(query: SellerQuery, request: Request) -> CheckResult:
    return await service_from(request).start(query)


@router.get("/checks/{check_id}", response_model=CheckResult)
async def get_check(check_id: str, request: Request) -> CheckResult:
    result = await service_from(request).store.get(check_id)
    if result is None:
        raise HTTPException(status_code=404, detail="Проверка не найдена или срок её хранения истёк")
    return result


@router.post("/checks/{check_id}/sources/{source}/captcha", response_model=CheckResult)
async def submit_captcha(check_id: str, source: SourceName, answer: CaptchaAnswer, request: Request) -> CheckResult:
    try:
        result = await service_from(request).submit_captcha(check_id, source, answer)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    if result is None:
        raise HTTPException(status_code=404, detail="Проверка не найдена или срок её хранения истёк")
    return result


@router.post("/checks/{check_id}/sources/{source}/manual", response_model=CheckResult)
async def collect_manual(check_id: str, source: SourceName, action: BrowserAction, request: Request) -> CheckResult:
    try:
        result = await service_from(request).collect_manual(check_id, source, action)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    if result is None:
        raise HTTPException(status_code=404, detail="Проверка не найдена или срок её хранения истёк")
    return result


@router.delete("/checks/{check_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_check(check_id: str, request: Request) -> Response:
    await service_from(request).delete(check_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
