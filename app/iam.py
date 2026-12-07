"""S2-IAM（身份、角色与数据范围）接口桩。

对接点：真实上线时把 `get_current_user` 换成 S2-IAM 提供的依赖（解析登录态 → 用户 id、org_id、site_id、角色），
路由代码不用改。桩从请求头取身份，仅供开发与测试：
  X-User-Id、X-Org-Id、X-Site-Id、X-Roles（逗号分隔）
"""
from __future__ import annotations

from dataclasses import dataclass

from fastapi import Header

from app.errors import ApiError

ROLE_SALES_CONSULTANT = "sales_consultant"


@dataclass(frozen=True)
class CurrentUser:
    user_id: str
    org_id: str
    site_id: str | None
    roles: frozenset[str]


def get_current_user(
    x_user_id: str | None = Header(default=None),
    x_org_id: str | None = Header(default=None),
    x_site_id: str | None = Header(default=None),
    x_roles: str | None = Header(default=None),
) -> CurrentUser:
    if not x_user_id or not x_org_id:
        raise ApiError(401, "UNAUTHENTICATED", "未登录或身份信息缺失")
    roles = frozenset(r.strip() for r in (x_roles or "").split(",") if r.strip())
    return CurrentUser(user_id=x_user_id, org_id=x_org_id, site_id=x_site_id or None, roles=roles)


def require_sales_consultant(user: CurrentUser) -> CurrentUser:
    """报备与撞单预检只开放给招商顾问；其他角色 403。"""
    if ROLE_SALES_CONSULTANT not in user.roles:
        raise ApiError(403, "FORBIDDEN", "仅招商顾问可以报备线索")
    return user
