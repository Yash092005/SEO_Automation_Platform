"""Add website_ai_briefs table for website-level AI SEO Assistant.

Revision ID: 0014_website_ai_briefs
Revises: 0013_opportunity_scores
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision: str = "0014_website_ai_briefs"
down_revision: str | None = "0013_opportunity_scores"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    op.create_table(
        "website_ai_briefs",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("website_id", sa.Integer(), sa.ForeignKey("websites.id", ondelete="CASCADE"), nullable=False, index=True),
        sa.Column("provider", sa.String(length=30), nullable=False),
        sa.Column("model", sa.String(length=100), nullable=False),
        sa.Column("status", sa.String(length=30), nullable=False, server_default="pending"),
        sa.Column("executive_summary", sa.Text(), nullable=True),
        sa.Column("overall_health_score", sa.Float(), nullable=True),
        sa.Column("traffic_strategy", sa.Text(), nullable=True),
        sa.Column("leads_strategy", sa.Text(), nullable=True),
        sa.Column("rankings_strategy", sa.Text(), nullable=True),
        sa.Column("ai_citations_strategy", sa.Text(), nullable=True),
        sa.Column("cro_strategy", sa.Text(), nullable=True),
        sa.Column("competitors_strategy", sa.Text(), nullable=True),
        sa.Column("critical_priority_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("high_priority_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("payload", sa.JSON(), nullable=True),
        sa.Column("data_snapshot", sa.JSON(), nullable=True),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("prompt_tokens", sa.Integer(), nullable=True),
        sa.Column("completion_tokens", sa.Integer(), nullable=True),
        sa.Column("latency_ms", sa.Integer(), nullable=True),
        sa.Column("generated_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP")),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP")),
    )
    op.create_index(
        "ix_ai_brief_website_created",
        "website_ai_briefs",
        ["website_id", "created_at"],
    )
    op.create_index(
        "ix_ai_brief_website_status",
        "website_ai_briefs",
        ["website_id", "status"],
    )


def downgrade() -> None:
    op.drop_index("ix_ai_brief_website_status", table_name="website_ai_briefs")
    op.drop_index("ix_ai_brief_website_created", table_name="website_ai_briefs")
    op.drop_table("website_ai_briefs")
