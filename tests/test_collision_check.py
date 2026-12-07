"""POST /api/sales/leads/collision-check：只接收企业名、信用代码、手机号，返回检测结果，不写库。"""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import func, select, text

from app.models import SalesLead, SalesLeadOwnershipLog
from tests.conftest import headers, insert_lead, make_uscc, payload

URL = "/api/sales/leads/collision-check"


def _snapshot(db):
    db.expire_all()
    return (
        db.scalar(select(func.count()).select_from(SalesLead)),
        db.scalar(select(func.count()).select_from(SalesLeadOwnershipLog)),
        db.execute(text("SELECT coalesce(max(updated_at)::text, '') FROM sales_leads")).scalar_one(),
    )


def test_pass_when_nothing_matches(client, db):
    before = _snapshot(db)
    r = client.post(URL, json={"company_name": "全新虚构公司", "uscc": make_uscc(1), "contact_mobile": "13900000001"},
                    headers=headers())
    assert r.status_code == 200, r.text
    assert r.json()["decision"] == "pass" and r.json()["level"] == "none"
    assert r.json()["matched_lead_id"] is None
    assert _snapshot(db) == before == (0, 0, "")


def test_block_returns_counterpart_time_stage_and_id_without_writing(client, db):
    created = client.post("/api/sales/leads", json=payload(2), headers=headers("consultant-a")).json()
    before = _snapshot(db)
    r = client.post(URL, json={"uscc": make_uscc(2)}, headers=headers("consultant-b"))
    assert r.status_code == 200
    body = r.json()
    assert body["decision"] == "block" and body["level"] == "strong"
    assert body["matched_lead_id"] == created["id"]
    assert datetime.fromisoformat(body["matched_registered_at"]) == datetime.fromisoformat(created["registered_at"])
    assert body["matched_stage"] == "new"
    assert _snapshot(db) == before


def test_mobile_only_and_name_only_checks(client):
    client.post("/api/sales/leads", json=payload(3, company_name="预检虚构名称公司", contact_mobile="13800003333"),
                headers=headers("consultant-a"))
    r = client.post(URL, json={"contact_mobile": "138 0000 3333"}, headers=headers("consultant-b"))
    assert r.json()["decision"] == "block" and r.json()["matched_by"] == ["contact_mobile"]
    r = client.post(URL, json={"company_name": "预检虚构名称公司"}, headers=headers("consultant-b"))
    assert r.json()["decision"] == "block" and r.json()["matched_by"] == ["company_name"]


def test_claim_from_pool(client, db):
    insert_lead(db, company_name="预检公海虚构公司", uscc=make_uscc(4), owner_id=None, pool_status="pool", assigned_at=None)
    db.commit()
    r = client.post(URL, json={"uscc": make_uscc(4)}, headers=headers("consultant-b"))
    assert r.json()["decision"] == "claim_from_pool"


def test_weak(client):
    client.post("/api/sales/leads", json=payload(5, company_name="虚构松柏智能装备有限公司"), headers=headers("consultant-a"))
    r = client.post(URL, json={"company_name": "虚构松柏智能装备集团有限公司"}, headers=headers("consultant-b"))
    assert r.json()["decision"] == "weak" and r.json()["level"] == "weak"
    assert r.json()["matched_by"] == ["company_name_similar"]


def test_only_three_fields_are_accepted(client):
    r = client.post(URL, json={"company_name": "虚构公司名", "remark": "不该接收"}, headers=headers())
    assert r.status_code == 422 and r.json()["code"] == "VALIDATION_ERROR"
    assert r.json()["errors"][0]["field"] == "remark"


def test_requires_at_least_one_field_and_validates_formats(client):
    r = client.post(URL, json={}, headers=headers())
    assert r.status_code == 422 and "至少填写一项" in r.json()["errors"][0]["message"]
    r = client.post(URL, json={"company_name": " ", "uscc": "", "contact_mobile": None}, headers=headers())
    assert r.status_code == 422
    r = client.post(URL, json={"uscc": make_uscc(6)[:17] + "Z"}, headers=headers())
    assert r.status_code == 422 and r.json()["errors"][0]["field"] == "uscc"
    r = client.post(URL, json={"contact_mobile": "1234"}, headers=headers())
    assert r.status_code == 422 and r.json()["errors"][0]["field"] == "contact_mobile"


def test_requires_consultant_identity(client):
    assert client.post(URL, json={"company_name": "虚构公司名"}).status_code == 401
    assert client.post(URL, json={"company_name": "虚构公司名"}, headers=headers(roles="viewer")).status_code == 403


def test_scoped_to_callers_org(client):
    client.post("/api/sales/leads", json=payload(7), headers=headers("consultant-a", org="org-demo"))
    r = client.post(URL, json={"uscc": make_uscc(7)}, headers=headers("consultant-x", org="org-other"))
    assert r.json()["decision"] == "pass"
