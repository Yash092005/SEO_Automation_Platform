"""Website-level AI SEO Assistant brief.

Stores the aggregated AI-generated analysis for an entire website — a strategic summary
covering technical SEO, on-page SEO, traffic, leads, rankings, AI citations, CRO, and
competitor performance. One row per generation run; the latest completed one is surfaced
in the UI.
"""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING, Any

from sqlalchemy import Float, ForeignKey, Index, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .base import Base, JSONColumn, TimestampMixin, UTCDateTime

if TYPE_CHECKING:
    from .website import Website


class WebsiteAIBrief(TimestampMixin, Base):
    """One AI-generated strategic brief for a website.

    The full JSON payload (top_priorities, per-objective strategies, data snapshot) is
    kept in ``payload`` so the UI can render any structure the model returns. Commonly-
    queried fields are promoted to columns for fast filtering without deserialising every
    row.
    """

    __tablename__ = "website_ai_briefs"
    __table_args__ = (
        Index("ix_ai_brief_website_created", "website_id", "created_at"),
        Index("ix_ai_brief_website_status", "website_id", "status"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    website_id: Mapped[int] = mapped_column(
        ForeignKey("websites.id", ondelete="CASCADE"), index=True, nullable=False
    )

    provider: Mapped[str] = mapped_column(String(30), nullable=False)
    model: Mapped[str] = mapped_column(String(100), nullable=False)
    status: Mapped[str] = mapped_column(String(30), default="pending", nullable=False)

    # ── High-level summary fields ───────────────────────────────────────────
    executive_summary: Mapped[str | None] = mapped_column(Text)
    overall_health_score: Mapped[float | None] = mapped_column(Float)

    # ── Per-objective strategy snippets (promoted for quick display) ─────────
    traffic_strategy: Mapped[str | None] = mapped_column(Text)
    leads_strategy: Mapped[str | None] = mapped_column(Text)
    rankings_strategy: Mapped[str | None] = mapped_column(Text)
    ai_citations_strategy: Mapped[str | None] = mapped_column(Text)
    cro_strategy: Mapped[str | None] = mapped_column(Text)
    competitors_strategy: Mapped[str | None] = mapped_column(Text)

    # ── Top priorities count (for quick stats card) ──────────────────────────
    critical_priority_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    high_priority_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)

    # ── Full payload ─────────────────────────────────────────────────────────
    #: The complete validated response — top_priorities, objective_strategies,
    #: data_snapshot, implementation_roadmap, etc.
    payload: Mapped[dict[str, Any] | None] = mapped_column(JSONColumn)

    #: The aggregated context snapshot sent to the model — kept for audit/debugging.
    data_snapshot: Mapped[dict[str, Any] | None] = mapped_column(JSONColumn)

    # ── Error tracking ───────────────────────────────────────────────────────
    error: Mapped[str | None] = mapped_column(Text)

    # ── Token usage and timing ───────────────────────────────────────────────
    prompt_tokens: Mapped[int | None] = mapped_column(Integer)
    completion_tokens: Mapped[int | None] = mapped_column(Integer)
    latency_ms: Mapped[int | None] = mapped_column(Integer)
    generated_at: Mapped[datetime | None] = mapped_column(UTCDateTime)

    # ── Relationship ─────────────────────────────────────────────────────────
    website: Mapped["Website"] = relationship(back_populates="ai_briefs")
