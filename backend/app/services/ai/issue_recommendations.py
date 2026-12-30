"""Issue-wise recommendations for the AI SEO Assistant.

The goal-wise brief (traffic / leads / rankings / AI citations / competitors) answers "what should we
do for this objective?". This module answers the complementary question: "for each concrete problem
on the site, how bad is it, how many URLs does it touch, and what should we fix first?".

Design rules:

* **Counts come from the database, never from the model.** Every issue is identified by an
  ``issue_key``. The same ``issue_page_query`` that produces an issue's affected-page count also
  filters the page list behind it (``GET /pages?issue_key=``), so the number on the card and the
  number of URLs behind the click can never disagree.
* **Issues are discovered, not hardcoded.** Rule-based issues are whatever unresolved ``SEOIssue``
  rules exist on the site's active pages (so a newly registered rule flows through automatically).
  Data-derived issues (CRO / content opportunities) only appear when the underlying GA4 / GSC /
  intent data actually exists.
* **The model only writes prose and a ranking.** Groq receives the real audit counts and the real
  GSC / GA4 / SEMrush totals for each issue's affected pages and returns an ordering plus an
  explanation / fix / impact per issue. Its output is validated: unknown or duplicate keys are
  dropped, enums are checked, near-duplicate fixes are collapsed, and prose that quotes a number
  that was not in the supplied data is rejected in favour of the deterministic text.
* **Graceful degradation.** With no LLM, a failed call, or no integrations connected, the list is
  still complete and ordered by a deterministic severity × coverage × traffic score, using the rule
  engine's own description and fix hint, and is labelled as not AI-prioritised.

The AI layer is cached in the latest completed ``WebsiteAIBrief.payload["issue_recommendations"]``
(no schema change); the facts layer is recomputed live on every request.
"""

from __future__ import annotations

import asyncio
import copy
import difflib
import logging
import math
import re
import time
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ...config import settings
from ...models import (
    GA4Metric,
    GSCMetric,
    Integration,
    Page,
    SemrushMetric,
    SEOIssue,
    Website,
    severity_rank,
)
from ...models.ai_brief import WebsiteAIBrief
from ...models.enums import Severity
from ...models.intent import PageIntentProfile
from ..metrics import aggregate_page_metrics, window_start
from ..seo.registry import registry
from .providers import LLMError, LLMProvider, LLMRateLimitError, get_provider

logger = logging.getLogger(__name__)

PAYLOAD_KEY = "issue_recommendations"

#: Business goals an issue can serve — the same vocabulary the goal-wise priorities use.
GOALS: dict[str, str] = {
    "traffic": "Traffic",
    "leads": "Leads",
    "rankings": "Rankings",
    "ai_citations": "AI Citations",
    "cro": "CRO",
    "competitors": "Competitors",
}
EFFORTS = ("trivial", "small", "medium", "large")

#: Issue groups shown as filter chips: the eight areas the assistant covers.
GROUP_LABELS: dict[str, str] = {
    "metadata": "Metadata",
    "headings": "H1 & Headings",
    "broken_links": "Broken Links",
    "orphan_pages": "Orphan Pages & Linking",
    "schema": "Schema",
    "indexability": "Indexability & Technical",
    "content": "Content Optimization",
    "cro": "CRO",
}
#: Default business goal per group when the model does not (validly) choose one.
GROUP_DEFAULT_GOAL: dict[str, str] = {
    "metadata": "traffic",
    "headings": "rankings",
    "broken_links": "rankings",
    "orphan_pages": "rankings",
    "schema": "ai_citations",
    "indexability": "rankings",
    "content": "traffic",
    "cro": "leads",
}

#: Rule → group overrides; anything not listed falls back to its stored ``category``.
RULE_GROUP: dict[str, str] = {
    "title": "metadata", "meta_description": "metadata", "title_multiple": "metadata",
    "meta_description_multiple": "metadata", "duplicate_title": "metadata",
    "duplicate_meta_description": "metadata", "open_graph": "metadata",
    "h1": "headings", "heading_structure": "headings", "empty_headings": "headings",
    "heading_depth": "headings",
    "broken_links": "broken_links",
    "orphan_page": "orphan_pages", "internal_links": "orphan_pages",
    "structured_data": "schema",
    "content_length": "content", "duplicate_content": "content", "image_alt": "content",
    "image_dimensions": "content", "external_links": "content",
}
CATEGORY_GROUP: dict[str, str] = {
    "metadata": "metadata", "headings": "headings", "content": "content", "images": "content",
    "links": "orphan_pages", "structured_data": "schema", "indexability": "indexability",
    "performance": "indexability", "international": "indexability",
}

#: Rules whose failure means a page cannot be indexed — fixing anything else on those pages first
#: is wasted effort, so overlap with these is surfaced (and told to the model).
BLOCKER_RULES = ("robots_directive", "http_status")

# ── Data-derived ("signal") issues ────────────────────────────────────────────

#: Minimum GA4 sessions in the window for a zero-conversion page to count as a CRO problem.
MIN_SESSIONS_FOR_CRO = 50
#: Striking-distance window (average GSC position) and minimum impressions to be worth acting on.
STRIKING_MIN_POSITION, STRIKING_MAX_POSITION = 4.0, 20.0
MIN_IMPRESSIONS_FOR_STRIKING = 100

SIGNALS: dict[str, dict[str, str]] = {
    "no_conversions": {
        "title": "High-traffic pages with no conversions",
        "group": "cro",
        "goal": "leads",
        "definition": (
            f"Pages with at least {MIN_SESSIONS_FOR_CRO} GA4 sessions in the data window and zero "
            "recorded conversions, on a site where conversions are being tracked."
        ),
    },
    "striking_distance": {
        "title": "Pages ranking just off page one",
        "group": "content",
        "goal": "rankings",
        "definition": (
            f"Pages whose average Search Console position is between {STRIKING_MIN_POSITION:g} and "
            f"{STRIKING_MAX_POSITION:g} with at least {MIN_IMPRESSIONS_FOR_STRIKING} impressions in "
            "the data window."
        ),
    },
    "intent_mismatch": {
        "title": "Pages mismatched with search intent",
        "group": "cro",
        "goal": "leads",
        "definition": (
            "Pages where the intent of the queries they attract differs from what the page is "
            "built to do (from the search-intent analysis)."
        ),
    },
}
_MISMATCH_SEVERITY = {"P0": Severity.CRITICAL, "P1": Severity.HIGH, "P2": Severity.MEDIUM, "P3": Severity.LOW}

#: At most this many issues go to the model per run (keeps the prompt inside provider token limits);
#: the rest keep the deterministic text and are ranked after them.
MAX_ISSUES_TO_AI = 25
MIN_ISSUES_ON_RETRY = 8
#: Completion budget. Kept modest because some provider tiers cap prompt + completion tokens per
#: minute (Groq on-demand gpt-oss: 8k), and the goal-wise brief call has just spent part of it.
OUTPUT_TOKEN_BUDGET = 4200
RATE_LIMIT_WAIT_SECONDS = 20
#: Share of the final priority score taken from the model's ranking (the rest is the audit/traffic baseline).
AI_RANK_WEIGHT = 0.4
_PENDING_TIMEOUT_SECONDS = 300


# ── Issue → page set (single source of truth for counts AND drilldown lists) ──


def is_signal_key(issue_key: str) -> bool:
    return issue_key.startswith("signal:")


def issue_page_query(website_id: int, issue_key: str, window_days: int | None = None):
    """A ``SELECT page_id`` subquery of the pages affected by ``issue_key``.

    Used by both the facts layer (to count) and ``GET /pages?issue_key=`` (to list), so they cannot
    drift. Returns ``None`` for a malformed/unknown signal key; any other key is a rule id.
    """
    if is_signal_key(issue_key):
        signal = issue_key.split(":", 1)[1]
        since = window_start(window_days)
        if signal == "no_conversions":
            return (
                select(GA4Metric.page_id)
                .where(GA4Metric.website_id == website_id, GA4Metric.date >= since)
                .group_by(GA4Metric.page_id)
                .having(
                    func.sum(GA4Metric.sessions) >= MIN_SESSIONS_FOR_CRO,
                    func.coalesce(func.sum(GA4Metric.conversions), 0.0) <= 0,
                )
            )
        if signal == "striking_distance":
            return (
                select(GSCMetric.page_id)
                .where(GSCMetric.website_id == website_id, GSCMetric.date >= since)
                .group_by(GSCMetric.page_id)
                .having(
                    func.avg(GSCMetric.position).between(STRIKING_MIN_POSITION, STRIKING_MAX_POSITION),
                    func.sum(GSCMetric.impressions) >= MIN_IMPRESSIONS_FOR_STRIKING,
                )
            )
        if signal == "intent_mismatch":
            return select(PageIntentProfile.page_id).where(
                PageIntentProfile.website_id == website_id,
                PageIntentProfile.intent_mismatch.is_(True),
            )
        return None
    return select(SEOIssue.page_id).where(SEOIssue.rule_id == issue_key, SEOIssue.is_resolved.is_(False))


def _affected_page_ids(db: Session, website_id: int, issue_key: str, window_days: int) -> set[int]:
    sub = issue_page_query(website_id, issue_key, window_days)
    if sub is None:
        return set()
    return set(
        db.scalars(
            select(Page.id).where(
                Page.website_id == website_id, Page.is_active.is_(True), Page.id.in_(sub)
            )
        ).all()
    )


# ── Facts layer (live, from the database) ─────────────────────────────────────


def _group_for_rule(rule_id: str, category: str | None) -> str:
    return RULE_GROUP.get(rule_id) or CATEGORY_GROUP.get((category or "").lower(), "indexability")


def _data_sources(db: Session, website: Website, window_days: int) -> dict[str, Any]:
    """Which integrations actually have data in the window (rows, not just a connected flag)."""
    since = window_start(window_days)
    wid = website.id

    def has_rows(model) -> bool:
        return bool(db.scalar(select(func.count(model.id)).where(model.website_id == wid, model.date >= since)))

    status = {
        row[0]: row[1]
        for row in db.execute(select(Integration.provider, Integration.status).where(Integration.website_id == wid)).all()
    }
    ga4_conversions = db.scalar(
        select(func.coalesce(func.sum(GA4Metric.conversions), 0.0)).where(
            GA4Metric.website_id == wid, GA4Metric.date >= since
        )
    ) or 0.0
    intent_rows = db.scalar(select(func.count(PageIntentProfile.id)).where(PageIntentProfile.website_id == wid)) or 0
    return {
        "gsc": {"has_data": has_rows(GSCMetric), "integration_status": status.get("gsc")},
        "ga4": {
            "has_data": has_rows(GA4Metric),
            "conversions_tracked": float(ga4_conversions) > 0,
            "integration_status": status.get("ga4"),
        },
        "semrush": {"has_data": has_rows(SemrushMetric), "integration_status": status.get("semrush")},
        "intent_analysis": {"has_data": intent_rows > 0},
        "window_days": window_days,
    }


def _sum_metrics(page_ids: set[int], metrics: dict[int, dict[str, Any]], sources: dict[str, Any]) -> dict[str, Any]:
    """Totals over the affected pages, ``None`` for any source with no data (never a fake zero)."""
    out: dict[str, Any] = {}
    rows = [metrics[i] for i in page_ids if i in metrics]
    if sources["gsc"]["has_data"]:
        impressions = sum(r["impressions"] for r in rows)
        positions = [r["position"] for r in rows if r["position"] is not None]
        out["clicks"] = sum(r["clicks"] for r in rows)
        out["impressions"] = impressions
        out["avg_position"] = round(sum(positions) / len(positions), 1) if positions else None
    if sources["ga4"]["has_data"]:
        out["sessions"] = sum(r["sessions"] for r in rows)
        out["users"] = sum(r["users"] for r in rows)
        out["conversions"] = round(sum(r["conversions"] for r in rows), 1)
        out["revenue"] = round(sum(r["revenue"] for r in rows), 2)
    if sources["semrush"]["has_data"]:
        out["striking_distance_keywords"] = sum(r["striking_distance_keywords"] for r in rows)
        out["opportunity_volume"] = sum(r["opportunity_volume"] for r in rows)
    return out


def _share(part: float | None, whole: float | None) -> float | None:
    if part is None or not whole:
        return None
    return round(100.0 * part / whole, 1)


def _fallback_score(fact: dict[str, Any]) -> float:
    """Deterministic 0-100 priority: severity × coverage × traffic share (weights renormalised over
    whatever data exists, so a site with no integrations is ranked on severity and coverage alone)."""
    parts = [(0.45, severity_rank(fact["severity"]) / 4.0), (0.25, min(1.0, (fact["share_of_pages_pct"] or 0) / 100.0))]
    traffic = fact.get("traffic_share_pct")
    if traffic is not None:
        parts.append((0.30, min(1.0, traffic / 100.0)))
    total_weight = sum(w for w, _ in parts)
    return round(100.0 * sum(w * v for w, v in parts) / total_weight, 1)


def collect_issue_facts(db: Session, website: Website, window_days: int | None = None) -> dict[str, Any]:
    """Every issue on the site with its real affected-page count, severity and traffic signals."""
    window = window_days or settings.priority_metric_window_days
    wid = website.id
    sources = _data_sources(db, website, window)

    active_ids = list(db.scalars(select(Page.id).where(Page.website_id == wid, Page.is_active.is_(True))).all())
    total_pages = len(active_ids)
    metrics = aggregate_page_metrics(db, active_ids, window_days=window) if active_ids else {}
    site_totals = _sum_metrics(set(active_ids), metrics, sources)
    site_traffic = (site_totals.get("clicks") or 0) + (site_totals.get("sessions") or 0)

    blockers: set[int] = set()
    if total_pages:
        blockers = set(
            db.scalars(
                select(SEOIssue.page_id)
                .join(Page, SEOIssue.page_id == Page.id)
                .where(
                    Page.website_id == wid, Page.is_active.is_(True), SEOIssue.is_resolved.is_(False),
                    SEOIssue.rule_id.in_(BLOCKER_RULES), SEOIssue.severity == Severity.CRITICAL,
                )
            ).all()
        )

    # Per-rule, per-severity distinct-page counts in one query.
    breakdown: dict[str, dict[str, int]] = {}
    categories: dict[str, str | None] = {}
    titles: dict[str, str] = {}
    for rule_id, category, title, severity, pages in db.execute(
        select(
            SEOIssue.rule_id, func.max(SEOIssue.category), func.max(SEOIssue.title),
            SEOIssue.severity, func.count(func.distinct(SEOIssue.page_id)),
        )
        .join(Page, SEOIssue.page_id == Page.id)
        .where(Page.website_id == wid, Page.is_active.is_(True), SEOIssue.is_resolved.is_(False))
        .group_by(SEOIssue.rule_id, SEOIssue.severity)
    ).all():
        breakdown.setdefault(rule_id, {})[str(severity)] = int(pages)
        categories.setdefault(rule_id, category)
        titles.setdefault(rule_id, title)

    facts: list[dict[str, Any]] = []

    def add(key: str, *, title: str, group: str, goal: str, severity: str, sev_breakdown: dict[str, int],
            explanation: str, fix: str | None, samples: list[str], definition: str | None, kind: str) -> None:
        page_ids = _affected_page_ids(db, wid, key, window)
        if not page_ids:
            return  # an issue with no URLs is not an issue — never show a zero-count card
        sums = _sum_metrics(page_ids, metrics, sources)
        traffic = (sums.get("clicks") or 0) + (sums.get("sessions") or 0) if ("clicks" in sums or "sessions" in sums) else None
        fact = {
            "key": key,
            "kind": kind,
            "rule_id": key if kind == "rule" else None,
            "title": title,
            "group": group,
            "group_label": GROUP_LABELS[group],
            "default_goal": goal,
            "severity": severity,
            "severity_breakdown": sev_breakdown,
            "affected_pages": len(page_ids),
            "share_of_pages_pct": _share(len(page_ids), total_pages),
            "traffic_share_pct": _share(traffic, site_traffic) if traffic is not None else None,
            "blocked_pages": 0 if group == "indexability" else len(page_ids & blockers),
            "signals": sums,
            "fallback_explanation": explanation,
            "fallback_fix": fix,
            "sample_details": samples,
            "definition": definition,
        }
        fact["fallback_score"] = _fallback_score(fact)
        facts.append(fact)

    # Rule-based issues — whatever the audit currently reports as unresolved on active pages.
    for rule_id, sev_map in breakdown.items():
        rule_obj = registry.get(rule_id)
        severity = max(sev_map, key=severity_rank)
        stored = db.execute(
            select(SEOIssue.recommendation, SEOIssue.description)
            .join(Page, SEOIssue.page_id == Page.id)
            .where(Page.website_id == wid, Page.is_active.is_(True), SEOIssue.rule_id == rule_id, SEOIssue.is_resolved.is_(False))
            .limit(1)
        ).first()
        samples = [
            d for d, _ in db.execute(
                select(SEOIssue.description, func.count(SEOIssue.id).label("n"))
                .join(Page, SEOIssue.page_id == Page.id)
                .where(Page.website_id == wid, Page.is_active.is_(True), SEOIssue.rule_id == rule_id, SEOIssue.is_resolved.is_(False))
                .group_by(SEOIssue.description)
                .order_by(func.count(SEOIssue.id).desc())
                .limit(3)
            ).all()
        ]
        group = _group_for_rule(rule_id, categories.get(rule_id))
        add(
            rule_id,
            title=titles.get(rule_id) or (rule_obj.title if rule_obj else rule_id.replace("_", " ").title()),
            group=group,
            goal=GROUP_DEFAULT_GOAL[group],
            severity=severity,
            sev_breakdown=sev_map,
            explanation=(rule_obj.description if rule_obj and rule_obj.description else (stored[1] if stored else "")),
            fix=(rule_obj.fix_hint if rule_obj and rule_obj.fix_hint else (stored[0] if stored else None)) or None,
            samples=samples,
            definition=None,
            kind="rule",
        )

    # Data-derived issues — only when the data behind them exists.
    for name, meta in SIGNALS.items():
        if name == "no_conversions" and not (sources["ga4"]["has_data"] and sources["ga4"]["conversions_tracked"]):
            continue
        if name == "striking_distance" and not sources["gsc"]["has_data"]:
            continue
        if name == "intent_mismatch" and not sources["intent_analysis"]["has_data"]:
            continue
        key = f"signal:{name}"
        page_ids = _affected_page_ids(db, wid, key, window)
        if not page_ids:
            continue
        if name == "intent_mismatch":
            sev_counts: dict[str, int] = {}
            for sev, n in db.execute(
                select(PageIntentProfile.mismatch_severity, func.count(PageIntentProfile.id))
                .where(PageIntentProfile.page_id.in_(page_ids), PageIntentProfile.intent_mismatch.is_(True))
                .group_by(PageIntentProfile.mismatch_severity)
            ).all():
                label = str(_MISMATCH_SEVERITY.get(sev or "", Severity.MEDIUM))
                sev_counts[label] = sev_counts.get(label, 0) + int(n)
            severity = max(sev_counts, key=severity_rank) if sev_counts else str(Severity.MEDIUM)
        else:
            share = 100.0 * len(page_ids) / total_pages if total_pages else 0.0
            severity = str(Severity.HIGH if share >= 30 else Severity.MEDIUM if share >= 10 else Severity.LOW)
            sev_counts = {severity: len(page_ids)}
        add(
            key, title=meta["title"], group=meta["group"], goal=meta["goal"], severity=severity,
            sev_breakdown=sev_counts, explanation=meta["definition"], fix=None, samples=[],
            definition=meta["definition"], kind="signal",
        )

    facts.sort(key=lambda f: (-f["fallback_score"], f["key"]))
    return {
        "website_id": wid,
        "window_days": window,
        "total_active_pages": total_pages,
        "site_totals": site_totals,
        "data_sources": sources,
        "facts": facts,
    }


# ── Model layer ───────────────────────────────────────────────────────────────

ISSUE_SYSTEM_PROMPT = """You are a senior SEO strategist prioritising the concrete fixes for one website.

You receive ISSUES. Each has a key, the real number of affected URLs from the site audit, a severity, and - when the
integration is connected - the Search Console / GA4 / SEMrush totals for exactly those URLs, plus site-wide totals.

Order the issues by what to fix first, combining: severity, number of affected pages, real traffic / conversions /
keyword opportunity on the affected pages, business impact, and implementation effort (cheap + high impact first).
If an issue has "blocked_pages" (affected pages that cannot be indexed), indexability on those comes first.

HARD RULES
- Use ONLY numbers present in the data. Never invent or estimate traffic, rankings, conversions or revenue, and never
  forecast a percentage uplift. If a source is absent for an issue, do not mention it.
- Do not state the affected-page count in prose; the product shows it.
- Expected impact is qualitative. Never quantify a gain, recovery or uplift (no "restore 80% of clicks", "+20% traffic").
- Every key given must appear exactly once; never invent or repeat a key.
- Give each issue a distinct fix; recommendations must not repeat or contradict each other.
- business_goal: one of traffic, leads, rankings, ai_citations, cro, competitors. effort: one of trivial, small, medium, large.
- Describe only what the issue's "checks" and "example" fields say is wrong; do not assume a specific defect
  (such as "too long") that is not shown.
- Use each issue's goal_hint as business_goal unless its data clearly points to a different goal.
- "baseline" is a 0-100 score from severity, coverage and traffic. Follow it unless effort or business impact
  clearly justify moving an issue.
- Be specific and developer-ready. One short sentence per text field.

Respond with ONLY this JSON object:
{"issues":[{"key":string,"rank":number (1 = first, unique),"headline":string (max 8 words, action-oriented),
"business_goal":string,"explanation":string,"recommended_fix":string,"expected_impact":string,"effort":string}]}"""


def _issue_prompt(bundle: dict[str, Any], facts: list[dict[str, Any]]) -> str:
    import json

    src = bundle["data_sources"]
    lines = [
        f"Window {bundle['window_days']}d. Active pages {bundle['total_active_pages']}. "
        "Sources with data: "
        + (", ".join(k for k in ("gsc", "ga4", "semrush") if src[k]["has_data"]) or "none (audit only)")
        + f". GA4 conversions tracked: {src['ga4']['conversions_tracked']}.",
        f"Site totals: {json.dumps(bundle['site_totals'], separators=(',', ':'))}",
        "ISSUES (one JSON per line):",
    ]
    for f in facts:
        severities = f["severity_breakdown"]
        item = {
            "key": f["key"],
            "issue": f["title"],
            "area": f["group_label"],
            "severity": f["severity"],
            "by_severity": severities if len(severities) > 1 else None,
            "affected_pages": f["affected_pages"],
            "pct_of_pages": f["share_of_pages_pct"],
            "metrics": f["signals"] or None,
            "pct_of_traffic": f["traffic_share_pct"],
            "blocked_pages": f["blocked_pages"] or None,
            "baseline": f["fallback_score"],
            "goal_hint": f["default_goal"],
            "checks": (f["definition"] or f["fallback_explanation"] or "")[:140] or None,
            "example": (f["sample_details"][0][:140] if f["sample_details"] else None),
        }
        lines.append(json.dumps({k: v for k, v in item.items() if v is not None}, ensure_ascii=False, separators=(",", ":")))
    return "\n".join(lines)


_NUMBER = re.compile(r"\d[\d,]*(?:\.\d+)?")


def _allowed_numbers(fact: dict[str, Any], bundle: dict[str, Any]) -> set[str]:
    """Every number the model legitimately saw for this issue, in the forms it might quote."""
    allowed: set[str] = set()

    def collect(value: Any) -> None:
        if isinstance(value, bool):
            return
        if isinstance(value, (int, float)):
            for fmt in ("{:g}", "{:,.0f}", "{:.0f}", "{:.1f}", "{:,.1f}", "{:.2f}", "{:,.2f}"):
                allowed.add(fmt.format(value))
            allowed.add(str(int(value)) if float(value).is_integer() else str(value))
        elif isinstance(value, dict):
            for v in value.values():
                collect(v)
        elif isinstance(value, (list, tuple)):
            for v in value:
                collect(v)
        elif isinstance(value, str):
            allowed.update(m.replace(",", "") for m in _NUMBER.findall(value))

    for value in (fact["signals"], fact["severity_breakdown"], fact["share_of_pages_pct"], fact["traffic_share_pct"],
                  fact["sample_details"], fact["fallback_explanation"], fact["fallback_fix"],
                  bundle["site_totals"], bundle["total_active_pages"], bundle["window_days"]):
        collect(value)
    allowed |= {a.replace(",", "") for a in allowed}
    return allowed


_UPLIFT_CLAIM = re.compile(
    r"(?:restor|recover|captur|gain|boost|increas|lift|improv|rais|grow|add|win|regain|reclaim)\w*\s+"
    r"(?:up to\s+|about\s+|around\s+|roughly\s+)?\d[\d,.]*\s*%"
    r"|\d[\d,.]*\s*%\s+(?:more|increase|uplift|lift|boost|gain|growth|improvement|higher|extra)",
    re.IGNORECASE,
)


def _page_count_quoted(text: str, affected_pages: int) -> bool:
    for match in re.finditer(r"(\d[\d,]*)\s+(?:[A-Za-z-]+\s+){0,2}(?:pages?|urls?)\b", text, re.IGNORECASE):
        if match.group(1).replace(",", "") == str(affected_pages):
            return True
    return False


def _numbers_ok(text: str, allowed: set[str], affected_pages: int) -> bool:
    """False when ``text`` quotes a number the model was never given, states the affected-page count
    (the product renders it), or claims a quantified gain — the model may not predict uplift."""
    if _UPLIFT_CLAIM.search(text or "") or _page_count_quoted(text or "", affected_pages):
        return False
    for raw in _NUMBER.findall(text or ""):
        token = raw.replace(",", "")
        try:
            value = float(token)
        except ValueError:
            continue
        if value < 10:
            continue
        if value == affected_pages:
            return False  # the count is rendered by the product, never by the model
        if token not in allowed and f"{value:g}" not in allowed:
            return False
    return True


def _norm(text: str) -> str:
    return re.sub(r"[^a-z0-9 ]+", "", (text or "").lower()).strip()


def validate_model_output(raw: dict[str, Any], facts: list[dict[str, Any]], bundle: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Turn the model's JSON into ``{issue_key: enrichment}``, dropping anything untrustworthy.

    * unknown keys are ignored; the first occurrence of a repeated key wins
    * ``business_goal`` / ``effort`` must be in their enums (else omitted → deterministic default)
    * explanation / impact quoting a number that was not supplied, or the page count, are dropped
    * a recommended fix that near-duplicates an earlier one is dropped (no repeated advice)
    """
    by_key = {f["key"]: f for f in facts}
    items = raw.get("issues") if isinstance(raw, dict) else None
    if not isinstance(items, list):
        raise LLMError("The model response had no 'issues' list.")

    out: dict[str, dict[str, Any]] = {}
    seen_fixes: list[str] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        key = item.get("key")
        if key not in by_key or key in out:
            continue
        fact = by_key[key]
        allowed = _allowed_numbers(fact, bundle)
        entry: dict[str, Any] = {}

        try:
            entry["rank"] = float(item["rank"])
        except (KeyError, TypeError, ValueError):
            entry["rank"] = None

        goal = str(item.get("business_goal") or "").strip().lower()
        if goal in GOALS:
            entry["business_goal"] = goal
        effort = str(item.get("effort") or "").strip().lower()
        if effort in EFFORTS:
            entry["effort"] = effort

        for field in ("headline", "explanation", "expected_impact", "rationale"):
            text = str(item.get(field) or "").strip()
            if not text:
                continue
            if field in ("explanation", "expected_impact", "rationale") and not _numbers_ok(text, allowed, fact["affected_pages"]):
                logger.info("Dropped AI %s for %s: quotes a number not in the supplied data.", field, key)
                continue
            entry[field] = text[:600]

        fix = str(item.get("recommended_fix") or "").strip()
        if fix:
            normalised = _norm(fix)
            if any(difflib.SequenceMatcher(None, normalised, prev).ratio() >= 0.9 for prev in seen_fixes):
                logger.info("Dropped AI recommended_fix for %s: duplicates an earlier recommendation.", key)
            else:
                seen_fixes.append(normalised)
                entry["recommended_fix"] = fix[:600]
        out[key] = entry
    if not out:
        raise LLMError("The model returned no usable issue recommendations.")
    return out


async def _complete(provider: LLMProvider, bundle: dict[str, Any], facts: list[dict[str, Any]]):
    kwargs = dict(temperature=0.2, max_tokens=OUTPUT_TOKEN_BUDGET, reasoning_effort="low")
    prompt = _issue_prompt(bundle, facts)
    try:
        return await provider.complete(ISSUE_SYSTEM_PROMPT, prompt, **kwargs)
    except LLMRateLimitError:
        # The goal-wise brief call usually runs just before this one; one patient retry clears a
        # per-minute token limit without failing the whole run.
        await asyncio.sleep(RATE_LIMIT_WAIT_SECONDS)
        return await provider.complete(ISSUE_SYSTEM_PROMPT, prompt, **kwargs)


async def _call_model(provider: LLMProvider, bundle: dict[str, Any], facts: list[dict[str, Any]]):
    """Ask for all issues; if the provider rejects the request (typically a token-per-minute or
    output-budget limit on a small tier), retry once with the highest-ranked half. Returns the
    response and the facts it covered — issues left out simply keep the deterministic text."""
    try:
        return await _complete(provider, bundle, facts), facts
    except LLMError as first:
        smaller = facts[: max(MIN_ISSUES_ON_RETRY, len(facts) // 2)]
        if len(smaller) >= len(facts):
            raise
        logger.info("Issue prioritisation retrying with %d of %d issues after: %s", len(smaller), len(facts), first)
        return await _complete(provider, bundle, smaller), smaller


async def _top_up_missing(
    provider: LLMProvider, bundle: dict[str, Any], covered: list[dict[str, Any]], items: dict[str, dict[str, Any]]
) -> None:
    """Small models sometimes skip issues. Ask once more for just those, ranking them after the rest.
    Best effort: any failure leaves them on the deterministic text."""
    missing = [f for f in covered if f["key"] not in items]
    if not missing or len(missing) == len(covered):
        return
    try:
        response = await _complete(provider, bundle, missing)
        extra = validate_model_output(response.json(), missing, bundle)
    except Exception as exc:  # noqa: BLE001
        logger.info("Top-up pass for %d skipped issues failed: %s", len(missing), exc)
        return
    base = max((float(v["rank"]) for v in items.values() if v.get("rank") is not None), default=0.0)
    for key, entry in extra.items():
        entry["rank"] = base + (float(entry["rank"]) if entry.get("rank") is not None else len(items) + 1)
        items[key] = entry


# ── Merge (live facts + cached enrichment) ───────────────────────────────────


def _latest_completed_brief(db: Session, website_id: int) -> WebsiteAIBrief | None:
    return db.scalar(
        select(WebsiteAIBrief)
        .where(WebsiteAIBrief.website_id == website_id, WebsiteAIBrief.status == "completed")
        .order_by(WebsiteAIBrief.created_at.desc(), WebsiteAIBrief.id.desc())
        .limit(1)
    )


def _cache_state(brief: WebsiteAIBrief | None) -> dict[str, Any]:
    cache = ((brief.payload or {}).get(PAYLOAD_KEY) if brief else None) or {}
    if cache.get("status") == "pending":
        started = cache.get("started_at")
        try:
            age = (datetime.now(timezone.utc) - datetime.fromisoformat(started)).total_seconds()
        except (TypeError, ValueError):
            age = _PENDING_TIMEOUT_SECONDS + 1
        if age > _PENDING_TIMEOUT_SECONDS:  # the worker died; do not spin forever
            cache = {**cache, "status": "failed", "error": "The prioritisation run did not finish."}
    return cache


def build_issue_response(db: Session, website: Website, window_days: int | None = None) -> dict[str, Any]:
    """The API payload: live facts merged with the cached AI enrichment, validated against the facts."""
    bundle = collect_issue_facts(db, website, window_days)
    brief = _latest_completed_brief(db, website.id)
    cache = _cache_state(brief)
    enrichment: dict[str, dict[str, Any]] = cache.get("items") or {}
    ai_status = cache.get("status") or "not_run"

    items: list[dict[str, Any]] = []
    for fact in bundle["facts"]:
        ai = enrichment.get(fact["key"]) or {}
        goal = ai.get("business_goal") if ai.get("business_goal") in GOALS else fact["default_goal"]
        effort = ai.get("effort") if ai.get("effort") in EFFORTS else None
        items.append({
            "key": fact["key"],
            "kind": fact["kind"],
            "rule_id": fact["rule_id"],
            "title": fact["title"],
            "headline": ai.get("headline") or fact["title"],
            "group": fact["group"],
            "group_label": fact["group_label"],
            "severity": fact["severity"],
            "severity_breakdown": fact["severity_breakdown"],
            "affected_pages": fact["affected_pages"],
            "share_of_pages_pct": fact["share_of_pages_pct"],
            "business_goal": goal,
            "business_goal_label": GOALS[goal],
            "explanation": ai.get("explanation") or fact["fallback_explanation"],
            "recommended_fix": ai.get("recommended_fix") or fact["fallback_fix"],
            "expected_impact": ai.get("expected_impact"),
            "effort": effort,
            "rationale": ai.get("rationale"),
            "signals": fact["signals"],
            "traffic_share_pct": fact["traffic_share_pct"],
            "blocked_pages": fact["blocked_pages"],
            "priority_score": fact["fallback_score"],
            "ai_generated": bool(ai),
            "_ai_rank": ai.get("rank"),
        })

    # Final order blends the model's ranking with the deterministic severity/coverage/traffic score,
    # so one odd model placement cannot bury a severe, widespread issue (and an issue that appeared
    # after the last AI run is still placed by its baseline rather than dumped at the bottom).
    ai_order = sorted((i for i in items if i["_ai_rank"] is not None), key=lambda i: i["_ai_rank"])
    for position, item in enumerate(ai_order):
        item["_ai_score"] = 100.0 * (1.0 - position / max(len(ai_order) - 1, 1))
    for item in items:
        baseline = item["priority_score"]
        item["priority_score"] = round(
            AI_RANK_WEIGHT * item["_ai_score"] + (1 - AI_RANK_WEIGHT) * baseline, 1
        ) if "_ai_score" in item else baseline
    items.sort(key=lambda i: (-i["priority_score"], i["key"]))
    for position, item in enumerate(items, start=1):
        item["priority_rank"] = position
        item.pop("_ai_rank", None)
        item.pop("_ai_score", None)

    unranked = sum(1 for i in items if not i["ai_generated"])
    return {
        "website_id": website.id,
        "brief_id": brief.id if brief else None,
        "status": ai_status,
        "ai_prioritized": ai_status == "completed" and unranked < len(items),
        "provider": cache.get("provider"),
        "model": cache.get("model"),
        "generated_at": cache.get("generated_at"),
        "error": cache.get("error"),
        "issues_without_ai": unranked,
        "window_days": bundle["window_days"],
        "total_active_pages": bundle["total_active_pages"],
        "data_sources": bundle["data_sources"],
        "groups": [
            {"key": g, "label": GROUP_LABELS[g], "count": sum(1 for i in items if i["group"] == g)}
            for g in GROUP_LABELS if any(i["group"] == g for i in items)
        ],
        "items": items,
    }


# ── Generation / persistence ─────────────────────────────────────────────────


def _store(db: Session, brief: WebsiteAIBrief, state: dict[str, Any]) -> None:
    payload = copy.deepcopy(brief.payload or {})  # mutate a copy so SQLAlchemy sees the JSON change
    payload[PAYLOAD_KEY] = state
    brief.payload = payload
    db.commit()


def mark_pending(db: Session, brief: WebsiteAIBrief) -> None:
    _store(db, brief, {"status": "pending", "started_at": datetime.now(timezone.utc).isoformat()})


async def generate_issue_recommendations(
    db: Session,
    website: Website,
    brief: WebsiteAIBrief,
    *,
    provider: LLMProvider | None = None,
    window_days: int | None = None,
) -> dict[str, Any]:
    """Run the prioritisation model and cache its validated output on ``brief``. Never raises:
    failure is recorded in the cache so the facts-only list keeps working."""
    started = time.monotonic()
    provider = provider or get_provider()
    try:
        if provider is None:
            raise LLMError("No LLM provider is configured (set GROQ_API_KEY).")
        bundle = collect_issue_facts(db, website, window_days)
        facts = bundle["facts"][:MAX_ISSUES_TO_AI]
        if not facts:
            state = {"status": "completed", "items": {}, "provider": provider.name, "model": provider.model,
                     "generated_at": datetime.now(timezone.utc).isoformat()}
        else:
            response, covered = await _call_model(provider, bundle, facts)
            items = validate_model_output(response.json(), covered, bundle)
            await _top_up_missing(provider, bundle, covered, items)
            state = {
                "status": "completed",
                "items": items,
                "provider": provider.name,
                "model": provider.model,
                "generated_at": datetime.now(timezone.utc).isoformat(),
                "prompt_tokens": response.prompt_tokens,
                "completion_tokens": response.completion_tokens,
                "latency_ms": int((time.monotonic() - started) * 1000),
            }
    except Exception as exc:  # noqa: BLE001 — recorded, never propagated
        logger.warning("Issue prioritisation failed for website %s: %s", website.id, exc)
        state = {"status": "failed", "error": f"{type(exc).__name__}: {str(exc)[:300]}"}
    try:
        _store(db, brief, state)
    except Exception:
        logger.exception("Could not store issue recommendations for brief %s", brief.id)
        db.rollback()
    return state
