"""FastAPI 应用：POST /api/sales/leads 与 POST /api/sales/leads/collision-check。"""
from __future__ import annotations

from fastapi import APIRouter, Depends, FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

from app.collision import CollisionDetector, CollisionQuery, get_collision_detector
from app.db import get_db
from app.errors import ApiError
from app.iam import CurrentUser, get_current_user, require_sales_consultant
from app.pool_settings import PoolSettingsProvider, get_pool_settings_provider
from app.schemas import (
    CollisionCheckRequest,
    CollisionResult,
    ErrorResponse,
    LeadBusinessRuleError,
    LeadCollisionError,
    LeadCreateRequest,
    LeadResponse,
)
from app.service import Clock, register_lead, utc_now


def get_clock() -> Clock:
    return utc_now


router = APIRouter(prefix="/api/sales/leads", tags=["sales-leads"])

_AUTH_ERRORS = {
    401: {"model": ErrorResponse, "description": "未登录（UNAUTHENTICATED）"},
    403: {"model": ErrorResponse, "description": "非招商顾问（FORBIDDEN）"},
}


@router.post(
    "",
    status_code=201,
    response_model=LeadResponse,
    summary="顾问报备线索",
    description=(
        "顾问手工录入线索即视为报备。先调用防撞单检测：block → 409 LEAD_COLLISION（含对方报备时间、对方阶段、"
        "matched_lead_id）；claim_from_pool → 409 LEAD_IN_POOL；weak 需 confirm_not_duplicate=true 且填写 duplicate_reason。"
        "通过后创建线索：owner_id=当前顾问、pool_status=owned、stage=new，registered_at/assigned_at 取服务端时间，"
        "写归属日志 action=register。同一 uscc 并发报备由唯一索引保证只有先提交者成功。"
        "持有量达到公海参数上限（默认 150）→ 422 LEAD_HOLDING_LIMIT。"
    ),
    responses={
        **_AUTH_ERRORS,
        409: {"model": LeadCollisionError, "description": "LEAD_COLLISION 或 LEAD_IN_POOL"},
        422: {"model": LeadBusinessRuleError, "description": "LEAD_HOLDING_LIMIT / LEAD_DUPLICATE_CONFIRM_REQUIRED / VALIDATION_ERROR"},
    },
)
def create_lead(
    body: LeadCreateRequest,
    user: CurrentUser = Depends(get_current_user),
    db: Session = Depends(get_db),
    detector: CollisionDetector = Depends(get_collision_detector),
    pool_settings: PoolSettingsProvider = Depends(get_pool_settings_provider),
    clock: Clock = Depends(get_clock),
) -> LeadResponse:
    require_sales_consultant(user)
    return register_lead(db, user, body, detector, pool_settings, clock)


@router.post(
    "/collision-check",
    response_model=CollisionResult,
    summary="撞单预检（不写库）",
    description="只接收企业名、信用代码、手机号，调用撞单检测并返回结果，不写库，供表单失焦预检。",
    responses={**_AUTH_ERRORS, 422: {"model": LeadBusinessRuleError, "description": "VALIDATION_ERROR"}},
)
def collision_check(
    body: CollisionCheckRequest,
    user: CurrentUser = Depends(get_current_user),
    db: Session = Depends(get_db),
    detector: CollisionDetector = Depends(get_collision_detector),
) -> CollisionResult:
    require_sales_consultant(user)
    try:
        return detector.detect(
            db, CollisionQuery(org_id=user.org_id, company_name=body.company_name, uscc=body.uscc, contact_mobile=body.contact_mobile)
        )
    finally:
        db.rollback()  # 只读：确保不留下任何写入


def create_app() -> FastAPI:
    app = FastAPI(title="会员空间平台 · 线索录入与报备接口", version="1.0.0")
    app.include_router(router)

    @app.exception_handler(ApiError)
    async def _api_error(_: Request, exc: ApiError) -> JSONResponse:
        return JSONResponse(status_code=exc.status_code, content=exc.body())

    @app.exception_handler(RequestValidationError)
    async def _validation_error(_: Request, exc: RequestValidationError) -> JSONResponse:
        errors = [
            {"field": ".".join(str(p) for p in e.get("loc", ())[1:]) or "body", "message": _msg(e)}
            for e in exc.errors()
        ]
        return JSONResponse(status_code=422, content={"code": "VALIDATION_ERROR", "message": "请求参数校验失败", "errors": errors})

    return app


def _msg(e: dict) -> str:
    msg = str(e.get("msg", ""))
    return msg.removeprefix("Value error, ")


app = create_app()
