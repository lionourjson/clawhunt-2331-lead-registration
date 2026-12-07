"""Pydantic v2 请求与响应模型。"""
from __future__ import annotations

import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.validators import normalize_mobile, validate_uscc

CollisionDecision = Literal["pass", "weak", "block", "claim_from_pool"]
MatchField = Literal["uscc", "contact_mobile", "company_name", "company_name_similar"]


def _clean_optional(v: object) -> object:
    if isinstance(v, str):
        v = v.strip()
        return v or None
    return v


def _check_company_name(v: str) -> str:
    v = v.strip()
    if not 2 <= len(v) <= 60:
        raise ValueError("企业名称长度需为 2–60 个字")
    return v


class LeadCreateRequest(BaseModel):
    """报备请求。owner_id / pool_status / stage / registered_at / assigned_at 等由服务端决定：
    客户端即使传了也会被忽略（extra="ignore"），不会报错也不会生效。"""

    model_config = ConfigDict(extra="ignore", str_strip_whitespace=False)

    company_name: str = Field(..., description="企业名称，必填，去首尾空白后 2–60 字")
    uscc: str | None = Field(None, description="统一社会信用代码，可选；填写时校验 18 位格式与 GB 32100 校验位")
    industry: str | None = Field(None, max_length=64)
    headcount_range: str | None = Field(None, max_length=32)
    source_channel: str | None = Field(None, max_length=32)
    contact_name: str | None = Field(None, max_length=32)
    contact_mobile: str | None = Field(None, description="大陆手机号；入库加密（Fernet）并写 HMAC-SHA256 哈希")
    intent_space_type: str | None = Field(None, max_length=32)
    intent_seats: int | None = Field(None, ge=1, le=10000)
    remark: str | None = Field(None, max_length=500)
    confirm_not_duplicate: bool = Field(False, description="weak 撞单时必须为 true")
    duplicate_reason: str | None = Field(None, max_length=500, description="weak 撞单时必填")

    @field_validator(
        "uscc", "industry", "headcount_range", "source_channel", "contact_name", "contact_mobile",
        "intent_space_type", "remark", "duplicate_reason", mode="before",
    )
    @classmethod
    def _blank_to_none(cls, v: object) -> object:
        return _clean_optional(v)

    @field_validator("company_name")
    @classmethod
    def _company_name(cls, v: str) -> str:
        return _check_company_name(v)

    @field_validator("uscc")
    @classmethod
    def _uscc(cls, v: str | None) -> str | None:
        return None if v is None else validate_uscc(v)

    @field_validator("contact_mobile")
    @classmethod
    def _mobile(cls, v: str | None) -> str | None:
        return None if v is None else normalize_mobile(v)


class CollisionCheckRequest(BaseModel):
    """失焦预检：只接收企业名、信用代码、手机号三个字段，传别的字段直接 422。"""

    model_config = ConfigDict(extra="forbid")

    company_name: str | None = None
    uscc: str | None = None
    contact_mobile: str | None = None

    @field_validator("company_name", "uscc", "contact_mobile", mode="before")
    @classmethod
    def _blank_to_none(cls, v: object) -> object:
        return _clean_optional(v)

    @field_validator("company_name")
    @classmethod
    def _company_name(cls, v: str | None) -> str | None:
        return None if v is None else _check_company_name(v)

    @field_validator("uscc")
    @classmethod
    def _uscc(cls, v: str | None) -> str | None:
        return None if v is None else validate_uscc(v)

    @field_validator("contact_mobile")
    @classmethod
    def _mobile(cls, v: str | None) -> str | None:
        return None if v is None else normalize_mobile(v)

    @model_validator(mode="after")
    def _at_least_one(self) -> "CollisionCheckRequest":
        if not (self.company_name or self.uscc or self.contact_mobile):
            raise ValueError("企业名称、统一社会信用代码、手机号至少填写一项")
        return self


class CollisionMatch(BaseModel):
    lead_id: uuid.UUID
    registered_at: datetime
    stage: str
    pool_status: str
    matched_by: list[MatchField]
    level: Literal["strong", "weak"]


class CollisionResult(BaseModel):
    decision: CollisionDecision = Field(description="pass=可报备；weak=需确认非重复；block=已被他人持有；claim_from_pool=在公海")
    level: Literal["none", "weak", "strong"]
    matched_lead_id: uuid.UUID | None = None
    matched_registered_at: datetime | None = Field(None, description="对方报备时间")
    matched_stage: str | None = Field(None, description="对方阶段")
    matched_by: list[MatchField] = Field(default_factory=list)
    matches: list[CollisionMatch] = Field(default_factory=list)


class LeadResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    org_id: str
    site_id: str | None
    company_name: str
    uscc: str | None
    industry: str | None
    headcount_range: str | None
    source_channel: str | None
    contact_name: str | None
    contact_mobile_masked: str | None
    intent_space_type: str | None
    intent_seats: int | None
    remark: str | None
    owner_id: str | None
    pool_status: str
    stage: str
    registered_at: datetime
    assigned_at: datetime | None
    duplicate_confirmed: bool
    duplicate_reason: str | None
    weak_matched_lead_id: uuid.UUID | None
    created_by: str | None
    created_at: datetime


class ErrorResponse(BaseModel):
    code: str
    message: str


class LeadCollisionError(ErrorResponse):
    """409：code=LEAD_COLLISION（已被他人报备持有）或 LEAD_IN_POOL（在公海，请去公海领取）。"""

    matched_lead_id: uuid.UUID
    matched_registered_at: datetime = Field(description="对方报备时间")
    matched_stage: str = Field(description="对方阶段")
    matched_by: list[MatchField]


class LeadBusinessRuleError(ErrorResponse):
    """422 业务规则错误：LEAD_HOLDING_LIMIT（holding_count/holding_limit）、
    LEAD_DUPLICATE_CONFIRM_REQUIRED（matches）、VALIDATION_ERROR（errors）。"""

    holding_count: int | None = None
    holding_limit: int | None = None
    matches: list[CollisionMatch] | None = None
    errors: list[dict] | None = None
