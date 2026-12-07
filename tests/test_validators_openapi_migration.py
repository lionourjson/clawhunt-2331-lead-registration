"""校验函数单测、OpenAPI 描述一致性、迁移结果（唯一索引定义）检查。"""
from __future__ import annotations

import json
from pathlib import Path

import pytest
from sqlalchemy import text

from app.db import get_engine
from app.main import app
from app.validators import (
    company_name_core,
    mask_mobile,
    normalize_company_name,
    normalize_mobile,
    uscc_check_char,
    validate_uscc,
)

ROOT = Path(__file__).resolve().parents[1]


def test_uscc_check_char_matches_gb32100_formula():
    # 手算：前 17 位 91310000MA0000001 → Σ(字符值×权重) mod 31，校验位 = 31 - 余数（31 记 0）
    chars = "0123456789ABCDEFGHJKLMNPQRTUWXY"
    weights = (1, 3, 9, 27, 19, 26, 16, 17, 20, 29, 25, 13, 8, 24, 10, 30, 28)
    first17 = "91310000MA0000001"
    total = sum(chars.index(c) * w for c, w in zip(first17, weights))
    expected = chars[(31 - total % 31) % 31]
    assert uscc_check_char(first17) == expected
    assert validate_uscc(first17 + expected) == first17 + expected


@pytest.mark.parametrize("bad", ["", "91310000MA000000", "91310000MA0000001XX", "O1310000MA00000010", "91310000MA000000I0"])
def test_validate_uscc_rejects_bad_format(bad):
    with pytest.raises(ValueError):
        validate_uscc(bad)


def test_normalize_mobile_and_mask():
    assert normalize_mobile("+86 138-0013-8000") == "13800138000"
    assert normalize_mobile("008613800138000") == "13800138000"
    assert mask_mobile("13800138000") == "138****8000"
    for bad in ("11800138000", "1380013800", "23800138000"):
        with pytest.raises(ValueError):
            normalize_mobile(bad)


def test_company_name_normalization():
    a = normalize_company_name("虚构 星辰（上海）科技有限公司")
    b = normalize_company_name("虚构星辰(上海)科技有限公司")
    assert a == b == "虚构星辰上海科技有限公司"
    assert company_name_core(a) == "虚构星辰上海科技"
    assert company_name_core(normalize_company_name("虚构星辰科技集团有限公司")) == "虚构星辰科技"
    assert company_name_core("有限公司") == "有限公司"


def test_openapi_json_is_in_sync_and_describes_errors():
    on_disk = json.loads((ROOT / "docs" / "openapi.json").read_text(encoding="utf-8"))
    assert on_disk == json.loads(json.dumps(app.openapi())), "docs/openapi.json 过期：运行 python scripts/export_openapi.py"
    create = on_disk["paths"]["/api/sales/leads"]["post"]
    assert set(create["responses"]) >= {"201", "401", "403", "409", "422"}
    check = on_disk["paths"]["/api/sales/leads/collision-check"]["post"]
    assert set(check["responses"]) >= {"200", "401", "403", "422"}
    schemas = on_disk["components"]["schemas"]
    assert {"matched_lead_id", "matched_registered_at", "matched_stage"} <= set(schemas["LeadCollisionError"]["properties"])
    assert set(schemas["CollisionCheckRequest"]["properties"]) == {"company_name", "uscc", "contact_mobile"}


def test_migration_creates_partial_unique_index_on_org_uscc():
    with get_engine().connect() as conn:
        indexdef = conn.execute(
            text("SELECT indexdef FROM pg_indexes WHERE indexname = 'uq_sales_leads_org_uscc_active'")
        ).scalar_one()
        cols = set(conn.execute(text(
            "SELECT column_name FROM information_schema.columns WHERE table_name = 'sales_leads'"
        )).scalars())
    assert indexdef.startswith("CREATE UNIQUE INDEX")
    assert "(org_id, uscc)" in indexdef
    assert "deleted_at IS NULL" in indexdef and "uscc IS NOT NULL" in indexdef
    assert {"id", "org_id", "site_id", "created_at", "created_by", "updated_at", "deleted_at"} <= cols
    assert "contact_mobile" not in cols and {"contact_mobile_enc", "contact_mobile_hash"} <= cols
