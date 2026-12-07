"""create sales_leads, sales_lead_ownership_logs, sales_pool_settings

Revision ID: 0001_sales_leads
Revises:
Create Date: 2026-12-08
"""
import sqlalchemy as sa
from alembic import op

revision = "0001_sales_leads"
down_revision = None
branch_labels = None
depends_on = None


def _common() -> list[sa.Column]:
    return [
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("org_id", sa.String(64), nullable=False),
        sa.Column("site_id", sa.String(64), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("created_by", sa.String(64), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
    ]


def upgrade() -> None:
    op.create_table(
        "sales_leads",
        *_common(),
        sa.Column("company_name", sa.String(60), nullable=False),
        sa.Column("company_name_norm", sa.String(120), nullable=False),
        sa.Column("company_name_core", sa.String(120), nullable=False),
        sa.Column("uscc", sa.String(18), nullable=True),
        sa.Column("industry", sa.String(64)),
        sa.Column("headcount_range", sa.String(32)),
        sa.Column("source_channel", sa.String(32)),
        sa.Column("contact_name", sa.String(32)),
        sa.Column("contact_mobile_enc", sa.Text()),
        sa.Column("contact_mobile_hash", sa.String(64)),
        sa.Column("intent_space_type", sa.String(32)),
        sa.Column("intent_seats", sa.Integer()),
        sa.Column("remark", sa.String(500)),
        sa.Column("owner_id", sa.String(64)),
        sa.Column("pool_status", sa.String(16), nullable=False),
        sa.Column("stage", sa.String(32), nullable=False),
        sa.Column("registered_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("assigned_at", sa.DateTime(timezone=True)),
        sa.Column("duplicate_confirmed", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("duplicate_reason", sa.String(500)),
        sa.Column("weak_matched_lead_id", sa.Uuid()),
        sa.CheckConstraint("pool_status IN ('owned','pool')", name="ck_sales_leads_pool_status"),
        sa.CheckConstraint(
            "stage IN ('new','contacted','visit_scheduled','quoting','contracting','signed','lost')",
            name="ck_sales_leads_stage",
        ),
        sa.CheckConstraint("char_length(company_name) BETWEEN 2 AND 60", name="ck_sales_leads_company_name_len"),
        sa.CheckConstraint("intent_seats IS NULL OR intent_seats > 0", name="ck_sales_leads_intent_seats"),
        sa.CheckConstraint("pool_status <> 'owned' OR owner_id IS NOT NULL", name="ck_sales_leads_owned_has_owner"),
    )
    # 并发报备同一 uscc 的最终防线：同组织、未软删除的线索中 uscc 唯一
    op.create_index(
        "uq_sales_leads_org_uscc_active",
        "sales_leads",
        ["org_id", "uscc"],
        unique=True,
        postgresql_where=sa.text("uscc IS NOT NULL AND deleted_at IS NULL"),
    )
    op.create_index("ix_sales_leads_org_name_norm", "sales_leads", ["org_id", "company_name_norm"])
    op.create_index("ix_sales_leads_org_mobile_hash", "sales_leads", ["org_id", "contact_mobile_hash"])
    op.create_index("ix_sales_leads_org_owner_pool", "sales_leads", ["org_id", "owner_id", "pool_status"])

    op.create_table(
        "sales_lead_ownership_logs",
        *_common(),
        sa.Column("lead_id", sa.Uuid(), sa.ForeignKey("sales_leads.id"), nullable=False),
        sa.Column("action", sa.String(32), nullable=False),
        sa.Column("from_owner_id", sa.String(64)),
        sa.Column("to_owner_id", sa.String(64)),
        sa.Column("operator_id", sa.String(64), nullable=False),
        sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("note", sa.String(500)),
    )
    op.create_index("ix_sales_lead_ownership_logs_lead", "sales_lead_ownership_logs", ["lead_id", "occurred_at"])

    op.create_table(
        "sales_pool_settings",
        *_common(),
        sa.Column("lead_holding_limit", sa.Integer(), nullable=False),
        sa.CheckConstraint("lead_holding_limit > 0", name="ck_sales_pool_settings_limit_positive"),
    )
    op.create_index(
        "uq_sales_pool_settings_org_site_active",
        "sales_pool_settings",
        ["org_id", sa.text("coalesce(site_id, '')")],
        unique=True,
        postgresql_where=sa.text("deleted_at IS NULL"),
    )


def downgrade() -> None:
    op.drop_index("uq_sales_pool_settings_org_site_active", table_name="sales_pool_settings")
    op.drop_table("sales_pool_settings")
    op.drop_index("ix_sales_lead_ownership_logs_lead", table_name="sales_lead_ownership_logs")
    op.drop_table("sales_lead_ownership_logs")
    op.drop_index("ix_sales_leads_org_owner_pool", table_name="sales_leads")
    op.drop_index("ix_sales_leads_org_mobile_hash", table_name="sales_leads")
    op.drop_index("ix_sales_leads_org_name_norm", table_name="sales_leads")
    op.drop_index("uq_sales_leads_org_uscc_active", table_name="sales_leads")
    op.drop_table("sales_leads")
