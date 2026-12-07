"""公海参数配置读取：顾问持有线索上限。

优先级：sales_pool_settings 中 (org_id, site_id) 行 → (org_id, site_id 为空) 的组织默认行 → 环境变量
LEAD_HOLDING_LIMIT_DEFAULT（缺省 150）。
对接点：若公海参数由其他工单管理，替换依赖 `get_pool_settings_provider` 即可。
"""
from __future__ import annotations

from typing import Protocol

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.models import SalesPoolSetting


class PoolSettingsProvider(Protocol):
    def lead_holding_limit(self, db: Session, org_id: str, site_id: str | None) -> int: ...


class DbPoolSettingsProvider:
    def lead_holding_limit(self, db: Session, org_id: str, site_id: str | None) -> int:
        site_cond = SalesPoolSetting.site_id.is_(None)
        if site_id is not None:
            site_cond = or_(SalesPoolSetting.site_id == site_id, site_cond)
        row = db.scalars(
            select(SalesPoolSetting)
            .where(SalesPoolSetting.org_id == org_id, SalesPoolSetting.deleted_at.is_(None), site_cond)
            .order_by(SalesPoolSetting.site_id.is_(None))  # 站点行（False）排在组织默认行（True）前面
            .limit(1)
        ).first()
        return row.lead_holding_limit if row else get_settings().lead_holding_limit_default


_provider = DbPoolSettingsProvider()


def get_pool_settings_provider() -> PoolSettingsProvider:
    return _provider
