"""POST /api/sales/leads 接口测试（真实 PostgreSQL 16）。"""
from __future__ import annotations

import hashlib
import hmac
import os
from datetime import datetime, timedelta, timezone

from sqlalchemy import func, select, text

from app.crypto import decrypt_mobile
from app.main import app, get_clock
from app.models import SalesLead, SalesLeadOwnershipLog, SalesPoolSetting
from tests.conftest import headers, insert_lead, make_uscc, payload

URL = "/api/sales/leads"


def _dt(s: str) -> datetime:
    return datetime.fromisoformat(s.replace("Z", "+00:00"))


def _lead_count(db) -> int:
    return db.scalar(select(func.count()).select_from(SalesLead))


# ---------------------------------------------------------------- 验收 1：201 + 服务端时间
def test_acceptance_1_register_returns_201_with_server_time_ignoring_client_values(client, db):
    forged = "2000-01-01T00:00:00+00:00"
    body = payload(1, registered_at=forged, assigned_at=forged, owner_id="someone-else", pool_status="pool", stage="signed")
    before = datetime.now(timezone.utc)
    r = client.post(URL, json=body, headers=headers("consultant-a"))
    after = datetime.now(timezone.utc)
    assert r.status_code == 201, r.text
    data = r.json()
    registered_at = _dt(data["registered_at"])
    assert registered_at != _dt(forged)
    assert before - timedelta(seconds=1) <= registered_at <= after + timedelta(seconds=1)
    assert _dt(data["assigned_at"]) == registered_at
    assert data["owner_id"] == "consultant-a"
    assert data["pool_status"] == "owned"
    assert data["stage"] == "new"

    lead = db.scalars(select(SalesLead)).one()
    assert lead.registered_at == registered_at and lead.assigned_at == registered_at
    assert (lead.owner_id, lead.pool_status, lead.stage) == ("consultant-a", "owned", "new")
    log = db.scalars(select(SalesLeadOwnershipLog)).one()
    assert (log.lead_id, log.action, log.to_owner_id, log.operator_id) == (lead.id, "register", "consultant-a", "consultant-a")
    assert log.from_owner_id is None
    assert log.occurred_at == registered_at


def test_acceptance_1_registered_at_comes_from_server_clock(client):
    fixed = datetime(2026, 12, 8, 8, 0, 0, tzinfo=timezone.utc)
    app.dependency_overrides[get_clock] = lambda: (lambda: fixed)
    r = client.post(URL, json=payload(2, registered_at="2030-05-05T05:05:05Z"), headers=headers())
    assert r.status_code == 201, r.text
    assert _dt(r.json()["registered_at"]) == fixed
    assert _dt(r.json()["assigned_at"]) == fixed


def test_contact_mobile_is_encrypted_and_hashed(client, db):
    r = client.post(URL, json=payload(3, contact_mobile="+86 139-0000-0003"), headers=headers())
    assert r.status_code == 201, r.text
    assert r.json()["contact_mobile_masked"] == "139****0003"
    lead = db.scalars(select(SalesLead)).one()
    assert "13900000003" not in (lead.contact_mobile_enc or "")
    assert decrypt_mobile(lead.contact_mobile_enc) == "13900000003"
    expected = hmac.new(os.environ["LEAD_MOBILE_HASH_KEY"].encode(), b"13900000003", hashlib.sha256).hexdigest()
    assert lead.contact_mobile_hash == expected
    row_text = db.execute(text("SELECT row_to_json(l)::text FROM sales_leads l")).scalar_one()
    assert "13900000003" not in row_text


def test_optional_fields_can_be_omitted(client):
    r = client.post(URL, json={"company_name": "仅名称虚构公司"}, headers=headers())
    assert r.status_code == 201, r.text
    assert r.json()["uscc"] is None and r.json()["contact_mobile_masked"] is None


def test_lowercase_uscc_is_normalized(client):
    uscc = make_uscc(4)
    r = client.post(URL, json=payload(4, uscc=" " + uscc.lower() + " "), headers=headers())
    assert r.status_code == 201, r.text
    assert r.json()["uscc"] == uscc


# ---------------------------------------------------------------- 验收 2：strong 撞单 409
def test_acceptance_2_strong_collision_by_uscc_returns_409_with_counterpart_time(client, db):
    first = client.post(URL, json=payload(10), headers=headers("consultant-a"))
    assert first.status_code == 201
    r = client.post(URL, json=payload(10, company_name="完全不同的虚构名称公司", contact_mobile="13711112222"),
                    headers=headers("consultant-b"))
    assert r.status_code == 409, r.text
    body = r.json()
    assert body["code"] == "LEAD_COLLISION"
    assert _dt(body["matched_registered_at"]) == _dt(first.json()["registered_at"])
    assert body["matched_stage"] == "new"
    assert body["matched_lead_id"] == first.json()["id"]
    assert body["matched_by"] == ["uscc"]
    assert _lead_count(db) == 1
    assert db.scalar(select(func.count()).select_from(SalesLeadOwnershipLog)) == 1


def test_strong_collision_reports_counterpart_current_stage(client, db):
    lead = insert_lead(db, company_name="阶段已推进虚构公司", uscc=make_uscc(11), stage="quoting", owner_id="consultant-a")
    db.commit()
    r = client.post(URL, json=payload(11, company_name="另一个虚构名称"), headers=headers("consultant-b"))
    assert r.status_code == 409
    assert r.json()["matched_stage"] == "quoting"
    assert r.json()["matched_lead_id"] == str(lead.id)


def test_strong_collision_by_mobile_returns_409(client):
    assert client.post(URL, json=payload(12, contact_mobile="13600001234"), headers=headers("consultant-a")).status_code == 201
    r = client.post(URL, json=payload(13, contact_mobile="136 0000 1234"), headers=headers("consultant-b"))
    assert r.status_code == 409 and r.json()["code"] == "LEAD_COLLISION"
    assert r.json()["matched_by"] == ["contact_mobile"]


def test_strong_collision_by_normalized_company_name_returns_409(client):
    assert client.post(URL, json=payload(14, company_name="虚构 星辰（上海）科技有限公司"), headers=headers("consultant-a")).status_code == 201
    r = client.post(URL, json=payload(15, company_name="虚构星辰(上海)科技有限公司"), headers=headers("consultant-b"))
    assert r.status_code == 409 and r.json()["code"] == "LEAD_COLLISION"
    assert r.json()["matched_by"] == ["company_name"]


def test_same_consultant_registering_twice_is_also_blocked(client):
    assert client.post(URL, json=payload(16), headers=headers("consultant-a")).status_code == 201
    r = client.post(URL, json=payload(16), headers=headers("consultant-a"))
    assert r.status_code == 409 and r.json()["code"] == "LEAD_COLLISION"


def test_lead_in_pool_returns_409_lead_in_pool(client, db):
    pool = insert_lead(db, company_name="公海虚构公司", uscc=make_uscc(17), owner_id=None, pool_status="pool", assigned_at=None)
    db.commit()
    r = client.post(URL, json=payload(17), headers=headers("consultant-b"))
    assert r.status_code == 409, r.text
    assert r.json()["code"] == "LEAD_IN_POOL"
    assert r.json()["matched_lead_id"] == str(pool.id)
    assert "公海" in r.json()["message"]
    assert _lead_count(db) == 1


def test_owned_match_takes_priority_over_pool_match(client, db):
    insert_lead(db, company_name="公海虚构甲公司", uscc=make_uscc(18), owner_id=None, pool_status="pool", assigned_at=None)
    owned = insert_lead(db, company_name="持有虚构乙公司", contact_mobile_hash=None, owner_id="consultant-a")
    db.commit()
    r = client.post(URL, json=payload(18, company_name="持有虚构乙公司"), headers=headers("consultant-b"))
    assert r.status_code == 409 and r.json()["code"] == "LEAD_COLLISION"
    assert r.json()["matched_lead_id"] == str(owned.id)


# ---------------------------------------------------------------- weak 撞单
def test_weak_collision_requires_confirm_and_reason(client, db):
    first = client.post(URL, json=payload(20, company_name="虚构云杉数据科技有限公司"), headers=headers("consultant-a"))
    assert first.status_code == 201
    similar = payload(21, company_name="虚构云杉数据科技（杭州）有限公司")

    r = client.post(URL, json=similar, headers=headers("consultant-b"))
    assert r.status_code == 422 and r.json()["code"] == "LEAD_DUPLICATE_CONFIRM_REQUIRED"
    assert r.json()["matches"][0]["lead_id"] == first.json()["id"]
    assert r.json()["matches"][0]["matched_by"] == ["company_name_similar"]

    r = client.post(URL, json={**similar, "confirm_not_duplicate": True}, headers=headers("consultant-b"))
    assert r.status_code == 422 and r.json()["code"] == "LEAD_DUPLICATE_CONFIRM_REQUIRED"
    r = client.post(URL, json={**similar, "confirm_not_duplicate": True, "duplicate_reason": "   "}, headers=headers("consultant-b"))
    assert r.status_code == 422 and r.json()["code"] == "LEAD_DUPLICATE_CONFIRM_REQUIRED"
    r = client.post(URL, json={**similar, "duplicate_reason": "杭州分公司独立签约"}, headers=headers("consultant-b"))
    assert r.status_code == 422 and r.json()["code"] == "LEAD_DUPLICATE_CONFIRM_REQUIRED"
    assert _lead_count(db) == 1

    r = client.post(URL, json={**similar, "confirm_not_duplicate": True, "duplicate_reason": "杭州分公司独立签约"},
                    headers=headers("consultant-b"))
    assert r.status_code == 201, r.text
    assert r.json()["duplicate_confirmed"] is True
    assert r.json()["duplicate_reason"] == "杭州分公司独立签约"
    assert r.json()["weak_matched_lead_id"] == first.json()["id"]


def test_no_collision_ignores_confirm_flags(client):
    r = client.post(URL, json=payload(22, confirm_not_duplicate=True, duplicate_reason="无需"), headers=headers())
    assert r.status_code == 201
    assert r.json()["duplicate_confirmed"] is False and r.json()["duplicate_reason"] is None


# ---------------------------------------------------------------- 数据范围 / 软删除
def test_same_uscc_in_another_org_is_not_a_collision(client):
    assert client.post(URL, json=payload(30), headers=headers("consultant-a", org="org-demo")).status_code == 201
    r = client.post(URL, json=payload(30), headers=headers("consultant-x", org="org-other"))
    assert r.status_code == 201, r.text


def test_soft_deleted_lead_does_not_block(client, db):
    insert_lead(db, company_name=payload(31)["company_name"], uscc=make_uscc(31), deleted_at=datetime.now(timezone.utc))
    db.commit()
    r = client.post(URL, json=payload(31), headers=headers("consultant-b"))
    assert r.status_code == 201, r.text


# ---------------------------------------------------------------- 验收 4：持有上限 422
def _fill_holding(db, owner: str, n: int, **kw) -> None:
    for i in range(n):
        insert_lead(db, company_name=f"持有量虚构{owner}{i:04d}", owner_id=owner, **kw)
    db.commit()


def test_acceptance_4_default_limit_150_returns_422_lead_holding_limit(client, db):
    _fill_holding(db, "consultant-a", 150)
    r = client.post(URL, json=payload(40), headers=headers("consultant-a"))
    assert r.status_code == 422, r.text
    body = r.json()
    assert body["code"] == "LEAD_HOLDING_LIMIT"
    assert body["holding_count"] == 150 and body["holding_limit"] == 150
    assert db.scalar(select(func.count()).select_from(SalesLead).where(SalesLead.uscc == make_uscc(40))) == 0
    assert db.scalar(select(func.count()).select_from(SalesLeadOwnershipLog)) == 0


def test_holding_149_still_allows_one_more(client, db):
    _fill_holding(db, "consultant-a", 149)
    r = client.post(URL, json=payload(41), headers=headers("consultant-a"))
    assert r.status_code == 201, r.text
    r = client.post(URL, json=payload(42), headers=headers("consultant-a"))
    assert r.status_code == 422 and r.json()["code"] == "LEAD_HOLDING_LIMIT"


def test_limit_is_read_from_pool_settings_org_and_site(client, db):
    db.add(SalesPoolSetting(org_id="org-demo", site_id=None, lead_holding_limit=3))
    db.commit()
    for n in (50, 51, 52):
        assert client.post(URL, json=payload(n), headers=headers("consultant-a")).status_code == 201
    r = client.post(URL, json=payload(53), headers=headers("consultant-a"))
    assert r.status_code == 422 and r.json()["holding_limit"] == 3
    # 站点级配置优先于组织默认
    db.add(SalesPoolSetting(org_id="org-demo", site_id="site-01", lead_holding_limit=4))
    db.commit()
    assert client.post(URL, json=payload(53), headers=headers("consultant-a")).status_code == 201
    r = client.post(URL, json=payload(54), headers=headers("consultant-a"))
    assert r.status_code == 422 and r.json()["holding_limit"] == 4


def test_limit_is_per_consultant(client, db):
    db.add(SalesPoolSetting(org_id="org-demo", site_id=None, lead_holding_limit=1))
    db.commit()
    assert client.post(URL, json=payload(60), headers=headers("consultant-a")).status_code == 201
    assert client.post(URL, json=payload(61), headers=headers("consultant-b")).status_code == 201


def test_signed_lost_pool_and_deleted_leads_do_not_count(client, db):
    db.add(SalesPoolSetting(org_id="org-demo", site_id=None, lead_holding_limit=2))
    _fill_holding(db, "consultant-a", 1, stage="signed")
    _fill_holding(db, "consultant-a", 1, stage="lost")
    _fill_holding(db, "consultant-a", 1, deleted_at=datetime.now(timezone.utc))
    insert_lead(db, company_name="公海虚构计数", owner_id="consultant-a", pool_status="pool")
    _fill_holding(db, "consultant-a", 1)  # 唯一计入的一条
    r = client.post(URL, json=payload(62), headers=headers("consultant-a"))
    assert r.status_code == 201, r.text
    r = client.post(URL, json=payload(63), headers=headers("consultant-a"))
    assert r.status_code == 422 and r.json()["holding_count"] == 2


def test_collision_is_checked_before_holding_limit(client, db):
    db.add(SalesPoolSetting(org_id="org-demo", site_id=None, lead_holding_limit=1))
    db.commit()
    assert client.post(URL, json=payload(64), headers=headers("consultant-a")).status_code == 201
    r = client.post(URL, json=payload(64), headers=headers("consultant-a"))
    assert r.status_code == 409 and r.json()["code"] == "LEAD_COLLISION"


# ---------------------------------------------------------------- 字段校验
def test_company_name_length_boundaries(client):
    assert client.post(URL, json=payload(70, company_name="甲乙"), headers=headers()).status_code == 201
    assert client.post(URL, json=payload(71, company_name="虚" * 60), headers=headers()).status_code == 201
    for bad in ("甲", "  甲  ", "虚" * 61, ""):
        r = client.post(URL, json=payload(72, company_name=bad), headers=headers())
        assert r.status_code == 422 and r.json()["code"] == "VALIDATION_ERROR", bad
        assert r.json()["errors"][0]["field"] == "company_name"
    r = client.post(URL, json={"uscc": make_uscc(73)}, headers=headers())
    assert r.status_code == 422 and r.json()["errors"][0]["field"] == "company_name"


def test_uscc_format_and_check_digit(client, db):
    good = make_uscc(80)
    wrong_check = good[:17] + ("0" if good[17] != "0" else "1")
    cases = {
        good[:17]: "18 位",
        good + "1": "18 位",
        "I" + good[1:]: "格式",
        good[:2] + "A" + good[3:]: "格式",
        wrong_check: "校验位",
    }
    for bad, hint in cases.items():
        r = client.post(URL, json=payload(80, uscc=bad), headers=headers())
        assert r.status_code == 422, bad
        err = r.json()["errors"][0]
        assert err["field"] == "uscc" and hint in err["message"], (bad, err)
    assert _lead_count(db) == 0


def test_mobile_format(client):
    for bad in ("1390000000", "139000000001", "12900000000", "abcdefghijk", "+1 4155550000"):
        r = client.post(URL, json=payload(90, contact_mobile=bad), headers=headers())
        assert r.status_code == 422, bad
        assert r.json()["errors"][0]["field"] == "contact_mobile"
        assert "手机号" in r.json()["errors"][0]["message"]


def test_intent_seats_and_length_limits(client):
    assert client.post(URL, json=payload(91, intent_seats=0), headers=headers()).status_code == 422
    assert client.post(URL, json=payload(92, remark="x" * 501), headers=headers()).status_code == 422
    assert client.post(URL, json=payload(93, remark="x" * 500, intent_seats=1), headers=headers()).status_code == 201


# ---------------------------------------------------------------- 身份与角色（S2-IAM 桩）
def test_missing_identity_returns_401_and_writes_nothing(client, db):
    r = client.post(URL, json=payload(100))
    assert r.status_code == 401 and r.json()["code"] == "UNAUTHENTICATED"
    assert _lead_count(db) == 0


def test_non_consultant_role_returns_403_and_writes_nothing(client, db):
    r = client.post(URL, json=payload(101), headers=headers(roles="finance_viewer"))
    assert r.status_code == 403 and r.json()["code"] == "FORBIDDEN"
    assert _lead_count(db) == 0
