"""Create budget, usage and cache tables."""

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "01_create_budget_and_cache"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "analysis_cache",
        sa.Column("key_hash", sa.Text(), primary_key=True),
        sa.Column("prompt_version", sa.Text(), nullable=False),
        sa.Column("model", sa.Text(), nullable=False),
        sa.Column("result_json", postgresql.JSONB(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("expires_at > created_at", name="ck_cache_expiration"),
    )
    op.create_table(
        "llm_budget_day",
        sa.Column("day", sa.Date(), primary_key=True),
        sa.Column("provider", sa.Text(), primary_key=True),
        sa.Column("committed_microusd", sa.BigInteger(), nullable=False),
        sa.CheckConstraint("committed_microusd >= 0", name="ck_budget_nonnegative"),
    )
    op.create_table(
        "llm_usage",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("analysis_id", sa.Uuid(), nullable=False),
        sa.Column("attempt", sa.Integer(), nullable=False),
        sa.Column("at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("day", sa.Date(), nullable=False),
        sa.Column("provider", sa.Text(), nullable=False),
        sa.Column("model", sa.Text(), nullable=False),
        sa.Column("reserved_microusd", sa.BigInteger(), nullable=False),
        sa.Column("cost_microusd", sa.BigInteger(), nullable=True),
        sa.Column("input_tokens", sa.Integer(), nullable=True),
        sa.Column("output_tokens", sa.Integer(), nullable=True),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("latency_ms", sa.Integer(), nullable=True),
        sa.ForeignKeyConstraint(
            ["day", "provider"], ["llm_budget_day.day", "llm_budget_day.provider"]
        ),
        sa.UniqueConstraint("analysis_id", "attempt", name="uq_usage_analysis_attempt"),
        sa.CheckConstraint("attempt IN (1, 2)", name="ck_usage_attempt"),
        sa.CheckConstraint("reserved_microusd >= 0", name="ck_usage_reserved_nonnegative"),
        sa.CheckConstraint("cost_microusd >= 0", name="ck_usage_cost_nonnegative"),
        sa.CheckConstraint("input_tokens >= 0", name="ck_usage_input_nonnegative"),
        sa.CheckConstraint("output_tokens >= 0", name="ck_usage_output_nonnegative"),
        sa.CheckConstraint("latency_ms >= 0", name="ck_usage_latency_nonnegative"),
        sa.CheckConstraint(
            "(status IN ('reserved', 'unknown') AND cost_microusd IS NULL)"
            " OR (status = 'settled' AND cost_microusd IS NOT NULL)"
            " OR (status = 'refunded' AND cost_microusd IS NOT NULL AND cost_microusd = 0)",
            name="ck_usage_status_cost",
        ),
    )


def downgrade() -> None:
    op.drop_table("llm_usage")
    op.drop_table("llm_budget_day")
    op.drop_table("analysis_cache")
