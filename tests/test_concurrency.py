"""并发测试（验收 3）：两名顾问同时报备同一 uscc，恰好 1 个 201、1 个 409。

- natural：两个线程用 Barrier 对齐后同时发请求，重复 5 轮；
- forced：把撞单检测包一层 Barrier，强制两个请求都在对方提交前通过检测（检测阶段谁都看不到谁），
  证明最终是唯一索引 uq_sales_leads_org_uscc_active 保证只有先提交者成功；
- control（对照组）：同样的强制并发，但临时删掉唯一索引 → 两个都 201、库里出现两条同 uscc。
  说明 forced 用例里的 1×201+1×409 确实是唯一索引起的作用；
- 持有上限并发：上限 1 时同一顾问并发报备两家不同企业，恰好 1 个 201、1 个 422。
"""
from __future__ import annotations

import threading
from datetime import datetime

from fastapi.testclient import TestClient
from sqlalchemy import func, select, text

from app.collision import CollisionQuery, DbCollisionDetector, get_collision_detector
from app.db import get_engine
from app.main import app
from app.models import SalesLead, SalesLeadOwnershipLog, SalesPoolSetting
from tests.conftest import headers, make_uscc, payload, run_concurrently

URL = "/api/sales/leads"
INDEX_DDL = (
    "CREATE UNIQUE INDEX uq_sales_leads_org_uscc_active ON sales_leads (org_id, uscc) "
    "WHERE uscc IS NOT NULL AND deleted_at IS NULL"
)


class BarrierDetector(DbCollisionDetector):
    """前 parties 次 detect 在 Barrier 处会合后才返回 → 所有请求都在任何一方写库之前完成检测。"""

    def __init__(self, parties: int = 2) -> None:
        self.barrier = threading.Barrier(parties)
        self.parties = parties
        self.calls = 0
        self.lock = threading.Lock()

    def detect(self, db, query: CollisionQuery):
        result = super().detect(db, query)
        with self.lock:
            self.calls += 1
            first_round = self.calls <= self.parties
        if first_round:
            self.barrier.wait(15)
        return result


def _post(body: dict, hdrs: dict):
    def call():
        r = TestClient(app).post(URL, json=body, headers=hdrs)
        return r.status_code, r.json()

    return call


def _dt(s: str) -> datetime:
    return datetime.fromisoformat(s.replace("Z", "+00:00"))


def _count_uscc(db, uscc: str) -> int:
    return db.scalar(select(func.count()).select_from(SalesLead).where(SalesLead.uscc == uscc))


def test_acceptance_3_concurrent_same_uscc_natural_race_exactly_one_201_one_409(db):
    for n in range(5):
        uscc = make_uscc(500 + n)
        a = payload(500 + n, company_name=f"并发虚构甲{n}号公司", contact_mobile=f"1350000{n:04d}")
        b = payload(500 + n, company_name=f"并发虚构乙{n}号企业", contact_mobile=f"1360000{n:04d}")
        results = run_concurrently([_post(a, headers("consultant-a")), _post(b, headers("consultant-b"))])
        statuses = sorted(s for s, _ in results)
        assert statuses == [201, 409], results
        conflict = next(body for s, body in results if s == 409)
        assert conflict["code"] == "LEAD_COLLISION"
        db.expire_all()
        assert _count_uscc(db, uscc) == 1


def test_acceptance_3_forced_race_unique_index_lets_only_first_commit_win(db):
    detector = BarrierDetector(parties=2)
    app.dependency_overrides[get_collision_detector] = lambda: detector
    uscc = make_uscc(600)
    a = payload(600, company_name="强制并发虚构甲公司", contact_mobile="13500006001")
    b = payload(600, company_name="强制并发虚构乙企业", contact_mobile="13600006002")
    results = run_concurrently([_post(a, headers("consultant-a")), _post(b, headers("consultant-b"))])

    statuses = sorted(s for s, _ in results)
    assert statuses == [201, 409], results
    winner = next(body for s, body in results if s == 201)
    loser = next(body for s, body in results if s == 409)
    # 后提交者拿到的是先提交者的信息：对方报备时间、阶段、可用于申诉的 matched_lead_id
    assert loser["code"] == "LEAD_COLLISION"
    assert loser["matched_lead_id"] == winner["id"]
    assert _dt(loser["matched_registered_at"]) == _dt(winner["registered_at"])
    assert loser["matched_stage"] == "new"
    assert detector.calls == 3  # 2 次首轮检测 + 失败方回滚后 1 次重读
    assert _count_uscc(db, uscc) == 1
    assert db.scalar(select(func.count()).select_from(SalesLeadOwnershipLog)) == 1


def test_control_without_unique_index_both_requests_succeed(db):
    """对照组：没有唯一索引时，同样的强制并发会写进两条同 uscc 线索（这正是唯一索引要防的情况）。"""
    detector = BarrierDetector(parties=2)
    app.dependency_overrides[get_collision_detector] = lambda: detector
    uscc = make_uscc(700)
    with get_engine().begin() as conn:
        conn.execute(text("DROP INDEX uq_sales_leads_org_uscc_active"))
    try:
        a = payload(700, company_name="对照组虚构甲公司", contact_mobile="13500007001")
        b = payload(700, company_name="对照组虚构乙企业", contact_mobile="13600007002")
        results = run_concurrently([_post(a, headers("consultant-a")), _post(b, headers("consultant-b"))])
        assert sorted(s for s, _ in results) == [201, 201], results
        assert _count_uscc(db, uscc) == 2
    finally:
        db.rollback()
        with get_engine().begin() as conn:
            conn.execute(text("TRUNCATE sales_lead_ownership_logs, sales_leads"))
            conn.execute(text(INDEX_DDL))
    with get_engine().connect() as conn:
        assert conn.execute(
            text("SELECT count(*) FROM pg_indexes WHERE indexname = 'uq_sales_leads_org_uscc_active'")
        ).scalar_one() == 1


def test_concurrent_registrations_at_holding_limit_exactly_one_201_one_422(db):
    db.add(SalesPoolSetting(org_id="org-demo", site_id=None, lead_holding_limit=1))
    db.commit()
    detector = BarrierDetector(parties=2)
    app.dependency_overrides[get_collision_detector] = lambda: detector
    a = payload(800, company_name="上限并发虚构甲公司", contact_mobile="13500008001")
    b = payload(801, company_name="上限并发虚构乙企业", contact_mobile="13600008002")
    results = run_concurrently([_post(a, headers("consultant-a")), _post(b, headers("consultant-a"))])
    assert sorted(s for s, _ in results) == [201, 422], results
    rejected = next(body for s, body in results if s == 422)
    assert rejected["code"] == "LEAD_HOLDING_LIMIT"
    assert rejected["holding_count"] == 1 and rejected["holding_limit"] == 1
    assert db.scalar(select(func.count()).select_from(SalesLead).where(SalesLead.owner_id == "consultant-a")) == 1
