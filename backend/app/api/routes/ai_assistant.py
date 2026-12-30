"""AI SEO Assistant endpoints.

Website-level AI brief generation and retrieval. Unlike the page-level
``/ai/analyse`` endpoint, this produces a single strategic summary that covers all
data dimensions of a website and prioritizes actions by business objective.
"""

from __future__ import annotations

import asyncio
import copy
import logging
from typing import Any

from fastapi import APIRouter, BackgroundTasks, Depends, Query
from pydantic import BaseModel
from sqlalchemy import desc, select

from ...config import settings
from ...core.deps import DbSession, ReadableWebsite, WritableWebsite
from ...core.errors import AppError, NotFoundError
from ...core.ratelimit import default_rate_limit
from ...db import SessionLocal
from ...models import Website
from ...models.ai_brief import WebsiteAIBrief
from ...services.ai.issue_recommendations import (
    _latest_completed_brief,
    build_issue_response,
    generate_issue_recommendations,
    mark_pending,
)
from ...services.ai.website_brief import _resolve_affected_pages, generate_website_brief
from ...services.ai.providers import LLMError, get_provider

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api", tags=["ai-assistant"])


# ── Response schemas ──────────────────────────────────────────────────────────

class BriefStatusResponse(BaseModel):
    website_id: int
    has_brief: bool
    status: str | None = None
    generated_at: Any = None
    overall_health_score: float | None = None
    critical_priority_count: int = 0
    high_priority_count: int = 0
    provider: str | None = None
    model: str | None = None


class GenerateBriefRequest(BaseModel):
    force: bool = False
    window_days: int | None = None
    wait: bool = False


class PrioritiseIssuesRequest(BaseModel):
    window_days: int | None = None


class GenerateBriefQueuedResponse(BaseModel):
    website_id: int
    status: str
    message: str


class BriefResponse(BaseModel):
    id: int
    website_id: int
    provider: str
    model: str
    status: str
    executive_summary: str | None = None
    overall_health_score: float | None = None
    traffic_strategy: str | None = None
    leads_strategy: str | None = None
    rankings_strategy: str | None = None
    ai_citations_strategy: str | None = None
    cro_strategy: str | None = None
    competitors_strategy: str | None = None
    critical_priority_count: int = 0
    high_priority_count: int = 0
    payload: dict | None = None
    error: str | None = None
    generated_at: Any = None
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    latency_ms: int | None = None
    created_at: Any = None


def _brief_to_response(brief: WebsiteAIBrief) -> BriefResponse:
    return BriefResponse(
        id=brief.id,
        website_id=brief.website_id,
        provider=brief.provider,
        model=brief.model,
        status=brief.status,
        executive_summary=brief.executive_summary,
        overall_health_score=brief.overall_health_score,
        traffic_strategy=brief.traffic_strategy,
        leads_strategy=brief.leads_strategy,
        rankings_strategy=brief.rankings_strategy,
        ai_citations_strategy=brief.ai_citations_strategy,
        cro_strategy=brief.cro_strategy,
        competitors_strategy=brief.competitors_strategy,
        critical_priority_count=brief.critical_priority_count,
        high_priority_count=brief.high_priority_count,
        payload=brief.payload,
        error=brief.error,
        generated_at=brief.generated_at,
        prompt_tokens=brief.prompt_tokens,
        completion_tokens=brief.completion_tokens,
        latency_ms=brief.latency_ms,
        created_at=brief.created_at,
    )


# ── Background helper ─────────────────────────────────────────────────────────

def _run_brief_generation(website_id: int, force: bool, window_days: int | None) -> None:
    """Run brief generation synchronously in a background task."""
    db = SessionLocal()
    try:
        website = db.get(Website, website_id)
        if website is not None:
            asyncio.run(generate_website_brief(db, website, force=force, window_days=window_days))
    except Exception as exc:
        logger.exception("Background brief generation failed for website %s: %s", website_id, exc)
    finally:
        db.close()


def _run_issue_prioritisation(website_id: int, brief_id: int, window_days: int | None) -> None:
    """Background task: run the issue-wise prioritisation and cache it on the brief."""
    db = SessionLocal()
    try:
        website = db.get(Website, website_id)
        brief = db.get(WebsiteAIBrief, brief_id)
        if website is not None and brief is not None:
            asyncio.run(generate_issue_recommendations(db, website, brief, window_days=window_days))
    except Exception as exc:
        logger.exception("Background issue prioritisation failed for website %s: %s", website_id, exc)
    finally:
        db.close()


def _backfill_affected_pages(db, website: Website, brief: WebsiteAIBrief) -> None:
    """Briefs generated before drilldown support have no stored page IDs; resolve them once."""
    prios = (brief.payload or {}).get("top_priorities") or []
    if brief.status != "completed" or all("affected_page_ids" in p for p in prios):
        return
    try:
        payload = copy.deepcopy(brief.payload)  # mutate a copy so SQLAlchemy sees the JSON change
        _resolve_affected_pages(db, website, payload["top_priorities"])
        brief.payload = payload
        db.commit()
        db.refresh(brief)
    except Exception:
        logger.exception("Affected-page backfill failed for brief %s", brief.id)
        db.rollback()


# ── Routes ────────────────────────────────────────────────────────────────────

@router.get(
    "/websites/{website_id}/ai-assistant/status",
    response_model=BriefStatusResponse,
    summary="AI Assistant status for a website",
)
def get_brief_status(website: ReadableWebsite, db: DbSession) -> BriefStatusResponse:
    """Returns whether an AI brief exists for this website, and its basic metadata.

    Use this to decide whether to show the 'Generate' button or the brief contents.
    """
    latest = db.scalar(
        select(WebsiteAIBrief)
        .where(WebsiteAIBrief.website_id == website.id)
        .order_by(desc(WebsiteAIBrief.created_at))
        .limit(1)
    )
    if latest is None:
        return BriefStatusResponse(website_id=website.id, has_brief=False)

    return BriefStatusResponse(
        website_id=website.id,
        has_brief=True,
        status=latest.status,
        generated_at=latest.generated_at,
        overall_health_score=latest.overall_health_score,
        critical_priority_count=latest.critical_priority_count,
        high_priority_count=latest.high_priority_count,
        provider=latest.provider,
        model=latest.model,
    )


@router.get(
    "/websites/{website_id}/ai-assistant/brief",
    response_model=BriefResponse,
    summary="Get the latest AI SEO Assistant brief",
)
def get_brief(
    website: ReadableWebsite,
    db: DbSession,
    status: str | None = Query(None, description="Filter by status: completed | failed | pending"),
) -> BriefResponse:
    """Returns the most recent AI brief for this website.

    If none exists, raises 404 — call POST /generate to create one.
    """
    stmt = (
        select(WebsiteAIBrief)
        .where(WebsiteAIBrief.website_id == website.id)
        .order_by(desc(WebsiteAIBrief.created_at))
    )
    if status:
        stmt = stmt.where(WebsiteAIBrief.status == status)

    latest = db.scalar(stmt.limit(1))
    if latest is None:
        raise NotFoundError(
            "No AI brief found for this website. POST /ai-assistant/brief/generate to create one."
        )
    _backfill_affected_pages(db, website, latest)
    return _brief_to_response(latest)


@router.get(
    "/websites/{website_id}/ai-assistant/briefs",
    summary="List all AI briefs for a website (history)",
)
def list_briefs(
    website: ReadableWebsite,
    db: DbSession,
    limit: int = Query(10, ge=1, le=50),
) -> dict:
    """Returns the brief generation history for this website."""
    briefs = db.scalars(
        select(WebsiteAIBrief)
        .where(WebsiteAIBrief.website_id == website.id)
        .order_by(desc(WebsiteAIBrief.created_at))
        .limit(limit)
    ).all()
    return {
        "website_id": website.id,
        "total": len(briefs),
        "items": [
            {
                "id": b.id,
                "status": b.status,
                "overall_health_score": b.overall_health_score,
                "critical_priority_count": b.critical_priority_count,
                "high_priority_count": b.high_priority_count,
                "provider": b.provider,
                "model": b.model,
                "generated_at": b.generated_at,
                "latency_ms": b.latency_ms,
                "prompt_tokens": b.prompt_tokens,
                "completion_tokens": b.completion_tokens,
                "created_at": b.created_at,
            }
            for b in briefs
        ],
    }


@router.get(
    "/websites/{website_id}/ai-assistant/issues",
    summary="Issue-wise recommendations (live audit counts + AI prioritisation)",
)
def list_issue_recommendations(
    website: ReadableWebsite,
    db: DbSession,
    window_days: int | None = Query(None, ge=1, le=365),
    group: str | None = Query(None, description="Restrict to one issue group (e.g. metadata, schema)."),
) -> dict:
    """Every issue on the site, with the *actual* affected-URL count, severity, explanation, fix,
    business goal and expected impact. Counts and severities are recomputed from the audit on each
    call; the AI ordering/prose is cached from the last prioritisation run (``status`` says which).
    """
    result = build_issue_response(db, website, window_days)
    if group:
        result["items"] = [i for i in result["items"] if i["group"] == group]
    return result


@router.get(
    "/websites/{website_id}/ai-assistant/issues/{issue_key}",
    summary="One issue-wise recommendation",
)
def get_issue_recommendation(
    issue_key: str,
    website: ReadableWebsite,
    db: DbSession,
    window_days: int | None = Query(None, ge=1, le=365),
) -> dict:
    result = build_issue_response(db, website, window_days)
    item = next((i for i in result["items"] if i["key"] == issue_key), None)
    if item is None:
        raise NotFoundError(f"No outstanding issue '{issue_key}' on this website.")
    return {k: v for k, v in result.items() if k != "items"} | {"item": item}


@router.post(
    "/websites/{website_id}/ai-assistant/issues/prioritise",
    dependencies=[Depends(default_rate_limit)],
    summary="Run (or re-run) AI prioritisation of the issue-wise recommendations",
)
def prioritise_issues(
    website: WritableWebsite,
    db: DbSession,
    background_tasks: BackgroundTasks,
    payload: PrioritiseIssuesRequest | None = None,
) -> dict:
    """Queue the Groq prioritisation over the current audit + GSC/GA4/SEMrush data. It is cached on
    the latest completed brief, so one must exist. Poll ``GET /ai-assistant/issues`` — ``status`` is
    ``pending`` until the run finishes (``completed`` or ``failed``)."""
    if not settings.ai_enabled:
        raise AppError("AI analysis is disabled (AI_ENABLED=false).")
    brief = _latest_completed_brief(db, website.id)
    if brief is None:
        raise NotFoundError("Generate the AI brief first; issue prioritisation is stored with it.")
    if get_provider() is None:
        raise AppError("No LLM provider is configured. Set GROQ_API_KEY.")
    mark_pending(db, brief)
    background_tasks.add_task(_run_issue_prioritisation, website.id, brief.id, (payload.window_days if payload else None))
    return {"website_id": website.id, "brief_id": brief.id, "status": "pending"}


@router.post(
    "/websites/{website_id}/ai-assistant/brief/generate",
    response_model=BriefResponse | GenerateBriefQueuedResponse,
    dependencies=[Depends(default_rate_limit)],
    summary="Generate (or regenerate) the AI SEO Assistant brief",
)
def generate_brief(
    payload: GenerateBriefRequest,
    website: WritableWebsite,
    db: DbSession,
    background_tasks: BackgroundTasks,
) -> BriefResponse | GenerateBriefQueuedResponse:
    """Trigger generation of a new AI brief for this website.

    If a brief was generated in the last 24 hours, it is returned directly unless
    ``force=true`` is passed.  By default the generation is queued as a background
    task; pass ``wait=true`` to block until the model responds.
    """
    if not settings.ai_enabled:
        raise ValueError("AI analysis is disabled (AI_ENABLED=false).")

    if payload.wait:
        try:
            brief = asyncio.run(
                generate_website_brief(
                    db, website,
                    force=payload.force,
                    window_days=payload.window_days,
                )
            )
            return _brief_to_response(brief)
        except LLMError as exc:
            raise ValueError(str(exc)) from exc

    # Queue as background task
    background_tasks.add_task(
        _run_brief_generation,
        website.id,
        payload.force,
        payload.window_days,
    )
    return GenerateBriefQueuedResponse(
        website_id=website.id,
        status="queued",
        message="Brief generation started. Poll GET /ai-assistant/brief to retrieve the result.",
    )
