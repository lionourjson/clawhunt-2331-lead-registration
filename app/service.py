"""线索报备业务流程。

顺序：撞单检测 → 持有上限（同一顾问的事务级 advisory lock 内计数）→ 写线索 + 归属日志 → 提交。
并发同一 uscc：检测阶段可能双方都看不到对方，最终靠部分唯一索引 uq_sales_leads_org_uscc_active，
后提交者 INSERT/COMMIT 触发唯一冲突 → 回滚 → 重新读取先提交者 → 409 LEAD_COLLISION。
"""
from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timezone

from sqlalchemy import func, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.collision import CollisionDetector, CollisionQuery
from app.crypto import encrypt_mobile, hash_mobile
from app.errors import ApiError
from app.iam import CurrentUser
from app.models import UQ_LEAD_ORG_USCC, SalesLead, SalesLeadOwnershipLog
from app.pool_settings import PoolSettingsProvider
from app.schemas import CollisionResult, LeadCreateRequest, LeadResponse
from app.validators import company_name_core, mask_mobile, normalize_company_name

Clock = Callable[[], datetime]
# 不计入持有量的阶段：已签约、已流失（只统计仍在跟进中的 owned 线索）
NOT_HOLDING_STAGES = ("signed", "lost")


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def collision_error(result: CollisionResult) -> ApiError | None:
    common = dict(
        matched_lead_id=str(result.matched_lead_id),
        matched_registered_at=result.matched_registered_at.isoformat() if result.matched_registered_at else None,
        matched_stage=result.matched_stage,
        matched_by=list(result.matched_by),
    )
    if result.decision == "block":
        return ApiError(409, "LEAD_COLLISION", "该企业已被其他顾问报备并持有，如有异议请凭 matched_lead_id 发起申诉", **common)
    if result.decision == "claim_from_pool":
        return ApiError(409, "LEAD_IN_POOL", "该企业线索在公海中，请到公海领取", **common)
    return None


def count_holding(db: Session, org_id: str, owner_id: str) -> int:
    return db.scalar(
        select(func.count())
        .select_from(SalesLead)
        .where(
            SalesLead.org_id == org_id,
            SalesLead.owner_id == owner_id,
            SalesLead.pool_status == "owned",
            SalesLead.deleted_at.is_(None),
            SalesLead.stage.not_in(NOT_HOLDING_STAGES),
        )
    ) or 0


def register_lead(
    db: Session,
    user: CurrentUser,
    req: LeadCreateRequest,
    detector: CollisionDetector,
    pool_settings: PoolSettingsProvider,
    clock: Clock = utc_now,
) -> LeadResponse:
    # 1. 撞单检测
    result = detector.detect(
        db, CollisionQuery(org_id=user.org_id, company_name=req.company_name, uscc=req.uscc, contact_mobile=req.contact_mobile)
    )
    err = collision_error(result)
    if err:
        raise err
    weak_matched_id = None
    if result.decision == "weak":
        if not req.confirm_not_duplicate or not req.duplicate_reason:
            raise ApiError(
                422,
                "LEAD_DUPLICATE_CONFIRM_REQUIRED",
                "存在名称相近的线索，请勾选 confirm_not_duplicate 并填写 duplicate_reason 后再提交",
                matches=[m.model_dump(mode="json") for m in result.matches],
            )
        weak_matched_id = result.matched_lead_id

    # 2. 持有上限：同一顾问串行化（事务级 advisory lock，提交或回滚时自动释放）
    db.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:k, 0))"),
        {"k": f"lead_holding:{user.org_id}:{user.user_id}"},
    )
    limit = pool_settings.lead_holding_limit(db, user.org_id, user.site_id)
    holding = count_holding(db, user.org_id, user.user_id)
    if holding >= limit:
        db.rollback()
        raise ApiError(
            422,
            "LEAD_HOLDING_LIMIT",
            f"持有线索数已达上限 {limit}，请先释放或推进现有线索",
            holding_count=holding,
            holding_limit=limit,
        )

    # 3. 写线索 + 归属日志（时间一律取服务端时钟，忽略客户端传值）
    now = clock()
    norm = normalize_company_name(req.company_name)
    lead = SalesLead(
        org_id=user.org_id,
        site_id=user.site_id,
        created_by=user.user_id,
        company_name=req.company_name,
        company_name_norm=norm,
        company_name_core=company_name_core(norm),
        uscc=req.uscc,
        industry=req.industry,
        headcount_range=req.headcount_range,
        source_channel=req.source_channel,
        contact_name=req.contact_name,
        contact_mobile_enc=encrypt_mobile(req.contact_mobile) if req.contact_mobile else None,
        contact_mobile_hash=hash_mobile(req.contact_mobile) if req.contact_mobile else None,
        intent_space_type=req.intent_space_type,
        intent_seats=req.intent_seats,
        remark=req.remark,
        owner_id=user.user_id,
        pool_status="owned",
        stage="new",
        registered_at=now,
        assigned_at=now,
        duplicate_confirmed=weak_matched_id is not None,
        duplicate_reason=req.duplicate_reason if weak_matched_id is not None else None,
        weak_matched_lead_id=weak_matched_id,
    )
    try:
        db.add(lead)
        db.flush()
        db.add(
            SalesLeadOwnershipLog(
                org_id=user.org_id,
                site_id=user.site_id,
                created_by=user.user_id,
                lead_id=lead.id,
                action="register",
                from_owner_id=None,
                to_owner_id=user.user_id,
                operator_id=user.user_id,
                occurred_at=now,
                note=f"weak_confirmed:{weak_matched_id}" if weak_matched_id else None,
            )
        )
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        if _constraint_name(exc) != UQ_LEAD_ORG_USCC:
            raise
        # 后提交者：读取已提交的先报备线索，返回 409
        winner = detector.detect(db, CollisionQuery(org_id=user.org_id, uscc=req.uscc))
        db.rollback()
        raise collision_error(winner) or ApiError(409, "LEAD_COLLISION", "该统一社会信用代码已被报备") from exc

    return to_response(lead, req.contact_mobile)


def _constraint_name(exc: IntegrityError) -> str | None:
    diag = getattr(exc.orig, "diag", None)
    return getattr(diag, "constraint_name", None)


def to_response(lead: SalesLead, plain_mobile: str | None) -> LeadResponse:
    return LeadResponse(
        id=lead.id,
        org_id=lead.org_id,
        site_id=lead.site_id,
        company_name=lead.company_name,
        uscc=lead.uscc,
        industry=lead.industry,
        headcount_range=lead.headcount_range,
        source_channel=lead.source_channel,
        contact_name=lead.contact_name,
        contact_mobile_masked=mask_mobile(plain_mobile) if plain_mobile else None,
        intent_space_type=lead.intent_space_type,
        intent_seats=lead.intent_seats,
        remark=lead.remark,
        owner_id=lead.owner_id,
        pool_status=lead.pool_status,
        stage=lead.stage,
        registered_at=lead.registered_at,
        assigned_at=lead.assigned_at,
        duplicate_confirmed=lead.duplicate_confirmed,
        duplicate_reason=lead.duplicate_reason,
        weak_matched_lead_id=lead.weak_matched_lead_id,
        created_by=lead.created_by,
        created_at=lead.created_at,
    )
