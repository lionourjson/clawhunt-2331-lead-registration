"""SQLAlchemy 2 模型：线索表、线索归属日志表、公海参数表。

所有业务表含统一字段 id(UUID)、org_id、site_id、created_at、created_by、updated_at、deleted_at（软删除）。
本单没有金额字段。
"""
from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    Uuid,
    func,
    text,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

LEAD_STAGES = ("new", "contacted", "visit_scheduled", "quoting", "contracting", "signed", "lost")
POOL_STATUSES = ("owned", "pool")
# 唯一索引名：并发报备同一 uscc 时靠它保证只有先提交者成功，service 层按这个名字识别冲突
UQ_LEAD_ORG_USCC = "uq_sales_leads_org_uscc_active"


class Base(DeclarativeBase):
    pass


class CommonColumns:
    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    org_id: Mapped[str] = mapped_column(String(64), nullable=False)
    site_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    created_by: Mapped[str | None] = mapped_column(String(64), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class SalesLead(CommonColumns, Base):
    __tablename__ = "sales_leads"

    company_name: Mapped[str] = mapped_column(String(60), nullable=False)
    # 撞单检测用：NFKC 归一 + 去空白/括号/标点 + 小写；core 再去掉「有限公司」等后缀
    company_name_norm: Mapped[str] = mapped_column(String(120), nullable=False)
    company_name_core: Mapped[str] = mapped_column(String(120), nullable=False)
    uscc: Mapped[str | None] = mapped_column(String(18), nullable=True)
    industry: Mapped[str | None] = mapped_column(String(64))
    headcount_range: Mapped[str | None] = mapped_column(String(32))
    source_channel: Mapped[str | None] = mapped_column(String(32))
    contact_name: Mapped[str | None] = mapped_column(String(32))
    contact_mobile_enc: Mapped[str | None] = mapped_column(Text)  # Fernet 密文
    contact_mobile_hash: Mapped[str | None] = mapped_column(String(64))  # HMAC-SHA256 十六进制
    intent_space_type: Mapped[str | None] = mapped_column(String(32))
    intent_seats: Mapped[int | None] = mapped_column(Integer)
    remark: Mapped[str | None] = mapped_column(String(500))
    owner_id: Mapped[str | None] = mapped_column(String(64))
    pool_status: Mapped[str] = mapped_column(String(16), nullable=False)
    stage: Mapped[str] = mapped_column(String(32), nullable=False)
    registered_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    assigned_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    duplicate_confirmed: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    duplicate_reason: Mapped[str | None] = mapped_column(String(500))
    weak_matched_lead_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)

    __table_args__ = (
        CheckConstraint("pool_status IN ('owned','pool')", name="ck_sales_leads_pool_status"),
        CheckConstraint(
            "stage IN ('new','contacted','visit_scheduled','quoting','contracting','signed','lost')",
            name="ck_sales_leads_stage",
        ),
        CheckConstraint("char_length(company_name) BETWEEN 2 AND 60", name="ck_sales_leads_company_name_len"),
        CheckConstraint("intent_seats IS NULL OR intent_seats > 0", name="ck_sales_leads_intent_seats"),
        CheckConstraint("pool_status <> 'owned' OR owner_id IS NOT NULL", name="ck_sales_leads_owned_has_owner"),
        Index(
            UQ_LEAD_ORG_USCC,
            "org_id",
            "uscc",
            unique=True,
            postgresql_where=text("uscc IS NOT NULL AND deleted_at IS NULL"),
        ),
        Index("ix_sales_leads_org_name_norm", "org_id", "company_name_norm"),
        Index("ix_sales_leads_org_mobile_hash", "org_id", "contact_mobile_hash"),
        Index("ix_sales_leads_org_owner_pool", "org_id", "owner_id", "pool_status"),
    )


class SalesLeadOwnershipLog(CommonColumns, Base):
    __tablename__ = "sales_lead_ownership_logs"

    lead_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("sales_leads.id"), nullable=False)
    action: Mapped[str] = mapped_column(String(32), nullable=False)
    from_owner_id: Mapped[str | None] = mapped_column(String(64))
    to_owner_id: Mapped[str | None] = mapped_column(String(64))
    operator_id: Mapped[str] = mapped_column(String(64), nullable=False)
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    note: Mapped[str | None] = mapped_column(String(500))

    __table_args__ = (Index("ix_sales_lead_ownership_logs_lead", "lead_id", "occurred_at"),)


class SalesPoolSetting(CommonColumns, Base):
    """公海参数（本单只读 lead_holding_limit）。site_id 为空 = 全组织默认值。"""

    __tablename__ = "sales_pool_settings"

    lead_holding_limit: Mapped[int] = mapped_column(Integer, nullable=False)

    __table_args__ = (
        CheckConstraint("lead_holding_limit > 0", name="ck_sales_pool_settings_limit_positive"),
        Index(
            "uq_sales_pool_settings_org_site_active",
            "org_id",
            text("coalesce(site_id, '')"),
            unique=True,
            postgresql_where=text("deleted_at IS NULL"),
        ),
    )
