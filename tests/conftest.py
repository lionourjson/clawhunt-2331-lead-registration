"""测试夹具：连真实 PostgreSQL 16（环境变量 DATABASE_URL），启动时跑 alembic upgrade head 并核对迁移版本。

- 不用 SQLite，不用事务回滚包裹：并发测试需要两个真实事务各自提交，唯一索引才会起作用；
  因此每个用例前 TRUNCATE 三张业务表做隔离。
- 手机号加密/哈希密钥在测试进程内随机生成（仅测试用），不写死在代码里。
"""
from __future__ import annotations

import os
import secrets
import threading
import uuid
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path

import pytest
from cryptography.fernet import Fernet

os.environ.setdefault("LEAD_MOBILE_ENC_KEY", Fernet.generate_key().decode())
os.environ.setdefault("LEAD_MOBILE_HASH_KEY", secrets.token_hex(32))
if not os.environ.get("DATABASE_URL") and os.environ.get("TEST_DATABASE_URL"):
    os.environ["DATABASE_URL"] = os.environ["TEST_DATABASE_URL"]

from alembic import command  # noqa: E402
from alembic.config import Config  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import text  # noqa: E402
from sqlalchemy.orm import Session  # noqa: E402

from app.db import get_engine, get_sessionmaker  # noqa: E402
from app.main import app  # noqa: E402
from app.models import SalesLead  # noqa: E402
from app.validators import (  # noqa: E402
    company_name_core,
    normalize_company_name,
    uscc_check_char,
)

ROOT = Path(__file__).resolve().parents[1]
HEAD_REVISION = "0001_sales_leads"


@pytest.fixture(scope="session", autouse=True)
def migrated_db():
    url = os.environ.get("DATABASE_URL", "")
    if not url.startswith("postgresql"):
        pytest.exit("需要环境变量 DATABASE_URL 指向一个 PostgreSQL 16 测试库（见 README）", returncode=2)
    cfg = Config(str(ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(ROOT / "alembic"))
    command.upgrade(cfg, "head")
    with get_engine().connect() as conn:
        version = conn.execute(text("SELECT version_num FROM alembic_version")).scalar_one()
        server_major = int(conn.execute(text("SHOW server_version_num")).scalar_one()) // 10000
    assert version == HEAD_REVISION, f"迁移版本不是 head：{version}"
    assert server_major == 16, f"需要 PostgreSQL 16，当前 {server_major}"
    yield


@pytest.fixture(autouse=True)
def clean_tables(migrated_db):
    with get_engine().begin() as conn:
        conn.execute(text("TRUNCATE sales_lead_ownership_logs, sales_leads, sales_pool_settings"))
    app.dependency_overrides.clear()
    yield
    app.dependency_overrides.clear()


@pytest.fixture()
def client() -> TestClient:
    return TestClient(app)


@pytest.fixture()
def db() -> Session:
    s = get_sessionmaker()()
    try:
        yield s
    finally:
        s.rollback()
        s.close()


def make_uscc(n: int, prefix: str = "91310000MA") -> str:
    """生成虚构但校验位正确的统一社会信用代码（仅测试用）。"""
    first17 = f"{prefix}{n:07d}"
    assert len(first17) == 17
    return first17 + uscc_check_char(first17)


def headers(user: str = "consultant-a", org: str = "org-demo", site: str = "site-01", roles: str = "sales_consultant") -> dict:
    return {"X-User-Id": user, "X-Org-Id": org, "X-Site-Id": site, "X-Roles": roles}


def payload(n: int = 1, **over) -> dict:
    body = {
        "company_name": f"虚构示例{n:04d}号科技有限公司",
        "uscc": make_uscc(n),
        "industry": "软件和信息技术服务",
        "headcount_range": "50-99",
        "source_channel": "陌拜",
        "contact_name": "测试联系人",
        "contact_mobile": f"139{n:08d}",
        "intent_space_type": "独立办公室",
        "intent_seats": 12,
        "remark": "虚构测试数据",
    }
    body.update(over)
    return {k: v for k, v in body.items() if v is not None}


def insert_lead(session: Session, **kw) -> SalesLead:
    """直接写库造数据（绕过接口），用于构造持有量、公海线索、软删除线索等前置状态。"""
    name = kw.pop("company_name", f"直插线索{uuid.uuid4().hex[:8]}")
    norm = normalize_company_name(name)
    now = datetime.now(timezone.utc)
    lead = SalesLead(
        org_id=kw.pop("org_id", "org-demo"),
        site_id=kw.pop("site_id", "site-01"),
        company_name=name,
        company_name_norm=norm,
        company_name_core=company_name_core(norm),
        owner_id=kw.pop("owner_id", "consultant-a"),
        pool_status=kw.pop("pool_status", "owned"),
        stage=kw.pop("stage", "new"),
        registered_at=kw.pop("registered_at", now),
        assigned_at=kw.pop("assigned_at", now),
        **kw,
    )
    session.add(lead)
    return lead


def run_concurrently(fns: list[Callable[[], object]], timeout: float = 30) -> list[object]:
    """多线程同时起跑（Barrier 对齐），返回各自结果。"""
    start = threading.Barrier(len(fns))
    results: list[object] = [None] * len(fns)
    errors: list[BaseException] = []

    def runner(i: int, fn: Callable[[], object]) -> None:
        try:
            start.wait(timeout)
            results[i] = fn()
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=runner, args=(i, fn)) for i, fn in enumerate(fns)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout)
    assert not errors, errors
    assert all(not t.is_alive() for t in threads), "并发请求超时"
    return results
