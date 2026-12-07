"""防撞单检测服务。

对接点：防撞单检测规则若由其他工单提供，实现 `CollisionDetector` 协议并替换依赖 `get_collision_detector` 即可；
报备接口只依赖 `detect()` 的返回值（decision / matched_* 字段）。本仓库自带一份基于数据库的默认实现：

强匹配（strong）——同组织内未删除线索满足任一：
  uscc 相同；手机号哈希相同；企业名归一后完全相同。
弱匹配（weak）——企业名去掉「有限公司 / 集团」等后缀后的核心名相同，或一方包含另一方（核心名 ≥ 4 字）。

判定：有强匹配且其中有 owned 线索 → block；强匹配全部在公海 → claim_from_pool；
只有弱匹配 → weak；否则 pass。多个候选时取报备时间最早的那条作为 matched_*。
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.crypto import hash_mobile
from app.models import SalesLead
from app.schemas import CollisionMatch, CollisionResult
from app.validators import company_name_core, normalize_company_name

MIN_CORE_LEN_FOR_CONTAINS = 4


@dataclass(frozen=True)
class CollisionQuery:
    org_id: str
    company_name: str | None = None
    uscc: str | None = None
    contact_mobile: str | None = None


class CollisionDetector(Protocol):
    def detect(self, db: Session, query: CollisionQuery) -> CollisionResult: ...


class DbCollisionDetector:
    def detect(self, db: Session, query: CollisionQuery) -> CollisionResult:
        norm = normalize_company_name(query.company_name) if query.company_name else None
        core = company_name_core(norm) if norm else None
        mobile_hash = hash_mobile(query.contact_mobile) if query.contact_mobile else None

        conds = []
        if query.uscc:
            conds.append(SalesLead.uscc == query.uscc)
        if mobile_hash:
            conds.append(SalesLead.contact_mobile_hash == mobile_hash)
        if norm:
            conds.append(SalesLead.company_name_norm == norm)
            conds.append(SalesLead.company_name_core == core)
            if len(core) >= MIN_CORE_LEN_FOR_CONTAINS:
                conds.append(func.strpos(SalesLead.company_name_core, core) > 0)
                conds.append(
                    (func.char_length(SalesLead.company_name_core) >= MIN_CORE_LEN_FOR_CONTAINS)
                    & (func.strpos(core, SalesLead.company_name_core) > 0)
                )
        if not conds:
            return CollisionResult(decision="pass", level="none")

        rows = db.scalars(
            select(SalesLead)
            .where(SalesLead.org_id == query.org_id, SalesLead.deleted_at.is_(None), or_(*conds))
            .order_by(SalesLead.registered_at, SalesLead.id)
        ).all()

        matches: list[CollisionMatch] = []
        for lead in rows:
            strong: list[str] = []
            if query.uscc and lead.uscc == query.uscc:
                strong.append("uscc")
            if mobile_hash and lead.contact_mobile_hash == mobile_hash:
                strong.append("contact_mobile")
            if norm and lead.company_name_norm == norm:
                strong.append("company_name")
            if strong:
                matches.append(_match(lead, strong, "strong"))
            elif norm:
                matches.append(_match(lead, ["company_name_similar"], "weak"))

        strong_matches = [m for m in matches if m.level == "strong"]
        if strong_matches:
            owned = [m for m in strong_matches if m.pool_status == "owned"]
            primary = owned[0] if owned else strong_matches[0]
            decision = "block" if owned else "claim_from_pool"
            return _result(decision, "strong", primary, matches)
        if matches:
            return _result("weak", "weak", matches[0], matches)
        return CollisionResult(decision="pass", level="none")


def _match(lead: SalesLead, matched_by: list[str], level: str) -> CollisionMatch:
    return CollisionMatch(
        lead_id=lead.id,
        registered_at=lead.registered_at,
        stage=lead.stage,
        pool_status=lead.pool_status,
        matched_by=matched_by,
        level=level,
    )


def _result(decision: str, level: str, primary: CollisionMatch, matches: list[CollisionMatch]) -> CollisionResult:
    return CollisionResult(
        decision=decision,
        level=level,
        matched_lead_id=primary.lead_id,
        matched_registered_at=primary.registered_at,
        matched_stage=primary.stage,
        matched_by=primary.matched_by,
        matches=matches,
    )


_default_detector = DbCollisionDetector()


def get_collision_detector() -> CollisionDetector:
    return _default_detector
