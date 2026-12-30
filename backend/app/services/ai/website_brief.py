"""Website-level AI SEO Assistant brief generation service.

Aggregates all available data for a website — technical SEO, on-page SEO, GSC/GA4/SEMrush
metrics, keywords, intent profiles, competitors, AI recommendations, internal linking, and
Schema usage — then sends it to the configured LLM provider to produce a strategic brief
covering traffic, leads, rankings, AI citations, CRO, and competitor performance.

The brief is stored in ``WebsiteAIBrief`` and surfaced in the UI. Generating a new brief
does not alter any existing page-level data.
"""

from __future__ import annotations

import json
import re
import logging
import time
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ...config import settings
from ...models import (
    AIRecommendation,
    CompetitorAnalysis,
    GA4Metric,
    GSCMetric,
    Integration,
    Page,
    RecommendationScore,
    SEOIssue,
    SemrushMetric,
    Severity,
    Website,
)
from ...models.ai_brief import WebsiteAIBrief
from ...models.intent import KeywordOpportunity, PageIntentProfile
from ..ai.providers import LLMError, get_provider
from ..metrics import window_start

logger = logging.getLogger(__name__)

# ── System prompt ────────────────────────────────────────────────────────────

BRIEF_SYSTEM_PROMPT = """You are a senior SEO strategist conducting a comprehensive audit of an entire website.

You are given aggregated data covering: technical SEO issues, on-page SEO health, Google Search Console performance,
Google Analytics 4 traffic and conversions, SEMrush keyword/backlink data, search intent profiles, competitor gaps,
existing AI recommendations, Schema usage, internal linking health, and content opportunities.

Your role is to produce a strategic brief that prioritizes what matters most for business outcomes, not just SEO scores.

OBJECTIVES you must address (every recommendation must serve at least one):
1. traffic       — increase organic traffic (impressions, clicks, CTR, striking-distance keywords)
2. leads         — increase conversions/leads (CRO, intent alignment, conversion page quality, GA4 conversion data)
3. rankings      — improve search rankings (technical fixes, content depth, keyword targeting, canonicalization)
4. ai_citations  — improve AI citation chances (answer-first content, FAQ/HowTo/Article schema, clear entities, direct definitions)
5. cro           — improve conversion rate optimization (landing page experience, friction removal, CTA clarity, trust signals)
6. competitors   — close gaps vs competitors (content depth, topic coverage, structural improvements)

RULES:
- Ground every recommendation in the supplied data. Never invent traffic numbers, rankings, or competitor facts not present.
- Prioritize by business consequence: fixes on high-traffic/high-conversion pages matter more than the same fix on a dead page.
- Be specific: name the actual page URLs, rule IDs, keyword terms, or metric values from the data.
- Write "top_priorities" as developer-ready action items, not vague advice.
- Each priority item must name the objective(s) it serves.
- If data is missing for a section, say so briefly rather than guessing.
- Cover schema, CRO, internal linking, and AI citations even if data is thin — recommend what to do next.

Respond with a single JSON object. It must have exactly these keys:
  executive_summary          string (3-5 sentences: overall health, biggest opportunity, most urgent fix)
  overall_health_score       number 0-100 (holistic score across all dimensions)
  top_priorities             array of objects, ordered by urgency × impact:
                               {
                                 "rank": number,
                                 "objective": "traffic|leads|rankings|ai_citations|cro|competitors",
                                 "title": string (short, action-oriented),
                                 "description": string (what to do and why, citing actual data),
                                 "pages_affected": number,
                                 "rule_ids": array of strings (the exact rule_id values from the "Top failing
                                             rules" list that this action fixes; [] if none apply — never invent ids),
                                 "impact": "critical|high|medium|low",
                                 "effort": "trivial|small|medium|large",
                                 "expected_outcome": string
                               }
  objective_strategies       object with keys: traffic, leads, rankings, ai_citations, cro, competitors
                               (each a 2-4 sentence strategy for this website specifically, with data citations)
  technical_seo_brief        string (summary of technical issues, what's urgent, what can wait)
  content_opportunities      array of strings (top 5-8 specific content gaps or pages to improve)
  schema_assessment          string (current schema usage, what's missing, what to add for AI citations)
  internal_linking_brief     string (orphan pages, link equity distribution, quick wins)
  keyword_brief              string (top opportunities, striking-distance keywords, intent mismatches)
  competitor_brief           string (gaps identified from competitor analyses, or recommendation to run one)
  quick_wins                 array of strings (5-10 changes that take <1 hour each with outsized impact)
  implementation_roadmap     object:
                               {
                                 "week_1": array of strings,
                                 "week_2_4": array of strings,
                                 "month_2_3": array of strings
                               }
"""


# ── Data aggregation ─────────────────────────────────────────────────────────

def _gather_website_context(db: Session, website: Website, window_days: int) -> dict[str, Any]:
    """Aggregate all available data for the website into a structured context dict."""
    since = window_start(window_days)
    active = Page.is_active.is_(True)
    wid = website.id

    # ── Pages overview ──────────────────────────────────────────────────────
    page_stats = db.execute(
        select(
            func.count(Page.id),
            func.avg(Page.seo_score),
            func.avg(Page.priority_score),
            func.sum(Page.inbound_internal_links),
            func.avg(Page.word_count),
            func.sum(Page.image_count),
            func.sum(Page.missing_alt_count),
        ).where(Page.website_id == wid, active)
    ).one()

    # ── SEO issues by severity ──────────────────────────────────────────────
    issue_counts = dict(
        db.execute(
            select(SEOIssue.severity, func.count(SEOIssue.id))
            .join(Page, SEOIssue.page_id == Page.id)
            .where(Page.website_id == wid, active, SEOIssue.is_resolved.is_(False))
            .group_by(SEOIssue.severity)
        ).all()
    )

    # ── Top failing rules ───────────────────────────────────────────────────
    top_rules = db.execute(
        select(
            SEOIssue.rule_id,
            SEOIssue.title,
            SEOIssue.severity,
            func.count(func.distinct(SEOIssue.page_id)).label("page_count"),
        )
        .join(Page, SEOIssue.page_id == Page.id)
        .where(Page.website_id == wid, active, SEOIssue.is_resolved.is_(False))
        .group_by(SEOIssue.rule_id, SEOIssue.title, SEOIssue.severity)
        .order_by(func.count(func.distinct(SEOIssue.page_id)).desc())
        .limit(15)
    ).all()

    # ── Priority band distribution ──────────────────────────────────────────
    priority_bands = dict(
        db.execute(
            select(Page.priority_band, func.count(Page.id))
            .where(Page.website_id == wid, active, Page.priority_band.isnot(None))
            .group_by(Page.priority_band)
        ).all()
    )

    # ── Schema usage ────────────────────────────────────────────────────────
    pages_with_schema = db.scalar(
        select(func.count(Page.id)).where(
            Page.website_id == wid, active, Page.has_structured_data.is_(True)
        )
    ) or 0
    total_pages = int(page_stats[0] or 0)

    # Get schema types from Page.structured_data_types
    schema_type_rows = db.execute(
        select(Page.structured_data_types)
        .where(
            Page.website_id == wid, active,
            Page.has_structured_data.is_(True),
            Page.structured_data_types.isnot(None),
        )
        .limit(500)
    ).all()
    schema_types: dict[str, int] = {}
    for (types_list,) in schema_type_rows:
        if isinstance(types_list, list):
            for t in types_list:
                schema_types[t] = schema_types.get(t, 0) + 1

    # ── Orphan pages (no inbound internal links) ────────────────────────────
    # Use the audit's own orphan rule (it exempts the homepage etc.) so this number matches the
    # affected-page list and the issue-wise recommendations; fall back to the raw link count only
    # when the site has never been audited.
    audited = db.scalar(select(func.count(SEOIssue.id)).join(Page, SEOIssue.page_id == Page.id).where(Page.website_id == wid)) or 0
    if audited:
        orphan_count = db.scalar(
            select(func.count(func.distinct(SEOIssue.page_id)))
            .join(Page, SEOIssue.page_id == Page.id)
            .where(Page.website_id == wid, active, SEOIssue.rule_id == "orphan_page", SEOIssue.is_resolved.is_(False))
        ) or 0
    else:
        orphan_count = db.scalar(
            select(func.count(Page.id)).where(
                Page.website_id == wid, active,
                (Page.inbound_internal_links == 0) | Page.inbound_internal_links.is_(None)
            )
        ) or 0

    # ── GSC metrics ─────────────────────────────────────────────────────────
    gsc_totals = db.execute(
        select(
            func.sum(GSCMetric.clicks),
            func.sum(GSCMetric.impressions),
            func.avg(GSCMetric.position),
        ).where(GSCMetric.website_id == wid, GSCMetric.date >= since)
    ).one()

    # Top GSC queries: extract from the per-page queries JSON stored on each metric row
    gsc_rows = db.execute(
        select(GSCMetric.queries, GSCMetric.clicks, GSCMetric.position)
        .where(
            GSCMetric.website_id == wid,
            GSCMetric.date >= since,
            GSCMetric.queries.isnot(None),
        )
        .order_by(GSCMetric.clicks.desc())
        .limit(200)
    ).all()

    # Aggregate queries from all rows
    query_agg: dict[str, dict] = {}
    for queries_json, _, _ in gsc_rows:
        if not isinstance(queries_json, list):
            continue
        for q in queries_json:
            if not isinstance(q, dict) or not q.get("query"):
                continue
            qterm = q["query"]
            if qterm not in query_agg:
                query_agg[qterm] = {"clicks": 0, "impressions": 0, "positions": []}
            query_agg[qterm]["clicks"] += int(q.get("clicks", 0))
            query_agg[qterm]["impressions"] += int(q.get("impressions", 0))
            if q.get("position"):
                query_agg[qterm]["positions"].append(float(q["position"]))

    top_queries = sorted(
        [
            {
                "query": k,
                "clicks": v["clicks"],
                "impressions": v["impressions"],
                "position": round(sum(v["positions"]) / len(v["positions"]), 1) if v["positions"] else None,
            }
            for k, v in query_agg.items()
        ],
        key=lambda x: x["clicks"],
        reverse=True,
    )[:20]

    # Striking-distance queries (avg position 4-20)
    striking_queries = sorted(
        [
            q for q in top_queries
            if q["position"] is not None and 4 <= q["position"] <= 20
        ],
        key=lambda x: x["impressions"],
        reverse=True,
    )[:15]



    # ── GA4 metrics ─────────────────────────────────────────────────────────
    ga4_totals = db.execute(
        select(
            func.sum(GA4Metric.users),
            func.sum(GA4Metric.sessions),
            func.sum(GA4Metric.conversions),
            func.sum(GA4Metric.revenue),
        ).where(GA4Metric.website_id == wid, GA4Metric.date >= since)
    ).one()

    # ── SEMrush metrics ─────────────────────────────────────────────────────
    semrush_latest = db.scalar(
        select(SemrushMetric)
        .where(SemrushMetric.website_id == wid)
        .order_by(SemrushMetric.date.desc())
        .limit(1)
    )

    # ── Keyword opportunities ────────────────────────────────────────────────
    kw_stats = db.execute(
        select(
            KeywordOpportunity.keyword_tier,
            func.count(KeywordOpportunity.id),
            func.avg(KeywordOpportunity.keyword_opportunity_score),
        )
        .where(KeywordOpportunity.website_id == wid)
        .group_by(KeywordOpportunity.keyword_tier)
    ).all()

    top_keywords = db.execute(
        select(
            KeywordOpportunity.keyword,
            KeywordOpportunity.keyword_tier,
            KeywordOpportunity.keyword_opportunity_score,
            KeywordOpportunity.current_position,
            KeywordOpportunity.current_impressions,
        )
        .where(KeywordOpportunity.website_id == wid)
        .order_by(KeywordOpportunity.keyword_opportunity_score.desc().nullslast())
        .limit(20)
    ).all()

    # ── Intent mismatches ───────────────────────────────────────────────────
    mismatch_count = db.scalar(
        select(func.count(PageIntentProfile.id)).where(
            PageIntentProfile.website_id == wid,
            PageIntentProfile.intent_mismatch.is_(True),
        )
    ) or 0

    intent_profiles_count = db.scalar(
        select(func.count(PageIntentProfile.id)).where(
            PageIntentProfile.website_id == wid
        )
    ) or 0

    # Top mismatched pages
    top_mismatches = db.execute(
        select(PageIntentProfile.mismatch_severity, PageIntentProfile.mismatch_explanation, Page.url)
        .join(Page, PageIntentProfile.page_id == Page.id)
        .where(
            PageIntentProfile.website_id == wid,
            PageIntentProfile.intent_mismatch.is_(True),
        )
        .order_by(PageIntentProfile.keyword_opportunity_score.desc().nullslast())
        .limit(10)
    ).all()

    # ── Competitor analyses ─────────────────────────────────────────────────
    competitor_analyses = db.execute(
        select(
            CompetitorAnalysis.keyword,
            CompetitorAnalysis.this_page_word_count,
            CompetitorAnalysis.competitor_median_word_count,
            CompetitorAnalysis.missing_subtopics,
            CompetitorAnalysis.paa_questions,
            Page.url,
        )
        .join(Page, CompetitorAnalysis.page_id == Page.id)
        .where(Page.website_id == wid)
        .order_by(CompetitorAnalysis.id.desc())
        .limit(10)
    ).all()

    # ── Existing AI recommendations summary ─────────────────────────────────
    rec_by_priority = dict(
        db.execute(
            select(AIRecommendation.priority, func.count(AIRecommendation.id))
            .where(AIRecommendation.website_id == wid, AIRecommendation.status == "completed")
            .group_by(AIRecommendation.priority)
        ).all()
    )

    rec_by_objective = {}
    for rec_row in db.execute(
        select(AIRecommendation.payload)
        .where(AIRecommendation.website_id == wid, AIRecommendation.status == "completed")
        .limit(50)
    ).all():
        payload = rec_row[0] or {}
        findings = payload.get("findings", [])
        for f in findings:
            obj = f.get("objective", "unknown")
            rec_by_objective[obj] = rec_by_objective.get(obj, 0) + 1

    avg_impact = db.scalar(
        select(func.avg(AIRecommendation.impact_score)).where(
            AIRecommendation.website_id == wid,
            AIRecommendation.status == "completed",
            AIRecommendation.impact_score.isnot(None),
        )
    )

    # ── Opportunity scores ───────────────────────────────────────────────────
    opp_by_priority = dict(
        db.execute(
            select(RecommendationScore.priority_level, func.count(RecommendationScore.id))
            .where(RecommendationScore.website_id == wid)
            .group_by(RecommendationScore.priority_level)
        ).all()
    )

    # ── Integration statuses ─────────────────────────────────────────────────
    integration_statuses = {
        row[0]: row[1]
        for row in db.execute(
            select(Integration.provider, Integration.status).where(
                Integration.website_id == wid
            )
        ).all()
    }

    # ── Pages missing critical on-page elements ──────────────────────────────
    missing_title = db.scalar(
        select(func.count(Page.id)).where(
            Page.website_id == wid, active,
            (Page.title.is_(None)) | (Page.title == "")
        )
    ) or 0
    missing_desc = db.scalar(
        select(func.count(Page.id)).where(
            Page.website_id == wid, active,
            (Page.meta_description.is_(None)) | (Page.meta_description == "")
        )
    ) or 0
    missing_h1 = db.scalar(
        select(func.count(Page.id)).where(
            Page.website_id == wid, active,
            (Page.h1.is_(None)) | (Page.h1 == "")
        )
    ) or 0
    low_word_count = db.scalar(
        select(func.count(Page.id)).where(
            Page.website_id == wid, active, Page.word_count < 300
        )
    ) or 0

    # ── Assemble the context dict ────────────────────────────────────────────
    context: dict[str, Any] = {
        "website": {
            "id": website.id,
            "name": website.name,
            "url": website.url,
            "domain": website.domain,
        },
        "data_window_days": window_days,
        "integrations": dict(integration_statuses),
        "pages": {
            "total": total_pages,
            "avg_seo_score": round(float(page_stats[1] or 0), 1),
            "avg_priority_score": round(float(page_stats[2] or 0), 1),
            "avg_word_count": round(float(page_stats[4] or 0)),
            "missing_title": missing_title,
            "missing_meta_description": missing_desc,
            "missing_h1": missing_h1,
            "low_word_count_pages": low_word_count,
            "orphan_pages": orphan_count,
            "images_missing_alt": int(page_stats[6] or 0),
            "priority_bands": priority_bands,
        },
        "seo_issues": {
            "by_severity": issue_counts,
            "total": sum(issue_counts.values()),
            "critical": issue_counts.get(Severity.CRITICAL, 0),
            "high": issue_counts.get(Severity.HIGH, 0),
            "top_rules": [
                {"rule_id": r, "title": t, "severity": s, "pages_affected": p}
                for r, t, s, p in top_rules
            ],
        },
        "schema": {
            "pages_with_schema": pages_with_schema,
            "pages_without_schema": total_pages - pages_with_schema,
            "schema_coverage_pct": round(100 * pages_with_schema / total_pages, 1) if total_pages else 0,
            "schema_types": schema_types,
        },
        "gsc": {
            "total_clicks": int(gsc_totals[0] or 0),
            "total_impressions": int(gsc_totals[1] or 0),
            "avg_position": round(float(gsc_totals[2] or 0), 1) if gsc_totals[2] else None,
            "ctr": round(int(gsc_totals[0] or 0) / int(gsc_totals[1] or 1), 4) if gsc_totals[1] else None,
            "top_queries": top_queries,
            "striking_distance_queries": [
                {"query": q["query"], "avg_position": q["position"], "impressions": q["impressions"]}
                for q in striking_queries
            ],
        },
        "ga4": {
            "total_users": int(ga4_totals[0] or 0),
            "total_sessions": int(ga4_totals[1] or 0),
            "total_conversions": float(ga4_totals[2] or 0),
            "total_revenue": float(ga4_totals[3] or 0),
        },
        "semrush": {
            "organic_keywords": semrush_latest.organic_keywords if semrush_latest else None,
            "organic_traffic": semrush_latest.organic_traffic if semrush_latest else None,
            "backlinks": semrush_latest.backlinks if semrush_latest else None,
            "domain_authority": semrush_latest.domain_authority if semrush_latest else None,
        } if semrush_latest else {"note": "No SEMrush data available"},
        "keywords": {
            "by_tier": [
                {"tier": t, "count": c, "avg_opportunity_score": round(float(a or 0), 1)}
                for t, c, a in kw_stats
            ],
            "top_opportunities": [
                {
                    "keyword": k, "tier": t,
                    "opportunity_score": round(float(s or 0), 1) if s else None,
                    "current_position": round(float(p or 0), 1) if p else None,
                    "impressions": int(i or 0) if i else None,
                }
                for k, t, s, p, i in top_keywords
            ],
        },
        "intent": {
            "pages_analysed": intent_profiles_count,
            "pages_with_mismatch": mismatch_count,
            "top_mismatches": [
                {"severity": sev, "explanation": exp, "url": url}
                for sev, exp, url in top_mismatches
            ],
        },
        "competitors": {
            "analyses_available": len(competitor_analyses),
            "analyses": [
                {
                    "keyword": kw,
                    "page_url": url,
                    "this_page_word_count": twc,
                    "competitor_median_word_count": cmwc,
                    "missing_subtopics": (mst or [])[:8],
                    "paa_questions": [(q.get("question", "") if isinstance(q, dict) else str(q)) for q in (paa or [])[:6]],
                }
                for kw, twc, cmwc, mst, paa, url in competitor_analyses
            ],
        },
        "ai_recommendations": {
            "total_completed": sum(rec_by_priority.values()),
            "by_priority": rec_by_priority,
            "findings_by_objective": rec_by_objective,
            "avg_impact_score": round(float(avg_impact or 0), 1) if avg_impact else None,
        },
        "opportunity_scores": {
            "by_priority_level": opp_by_priority,
            "total": sum(opp_by_priority.values()),
        },
    }
    return context


# ── Prompt construction ──────────────────────────────────────────────────────

def _build_brief_prompt(context: dict[str, Any]) -> str:
    """Build the user prompt from the aggregated website context."""
    site = context["website"]
    pages = context["pages"]
    issues = context["seo_issues"]
    gsc = context["gsc"]
    ga4 = context["ga4"]
    sem = context.get("semrush", {})
    kw = context["keywords"]
    intent = context["intent"]
    comp = context["competitors"]
    recs = context["ai_recommendations"]
    schema = context["schema"]
    window = context["data_window_days"]
    integrations = context.get("integrations", {})

    sections = [
        f"WEBSITE: {site['name']} ({site['url']})",
        f"Domain: {site['domain']}",
        f"Data window: {window} days",
        f"Connected integrations: {', '.join(k + '=' + v for k, v in integrations.items()) or 'none'}",
        "",
        "=== PAGES OVERVIEW ===",
        f"Total pages: {pages['total']}",
        f"Average SEO score: {pages['avg_seo_score']}/100",
        f"Average priority score: {pages['avg_priority_score']}/100",
        f"Average word count: {pages['avg_word_count']} words",
        f"Missing title: {pages['missing_title']} pages",
        f"Missing meta description: {pages['missing_meta_description']} pages",
        f"Missing H1: {pages['missing_h1']} pages",
        f"Under 300 words: {pages['low_word_count_pages']} pages",
        f"Orphan pages (no inbound links): {pages['orphan_pages']}",
        f"Images without alt text: {pages['images_missing_alt']}",
        f"Priority bands: {json.dumps(pages['priority_bands'])}",
        "",
        "=== SEO ISSUES ===",
        f"Total outstanding issues: {issues['total']} ({issues['critical']} CRITICAL, {issues['high']} HIGH)",
        "Top failing rules (by pages affected):",
    ]
    for rule in issues["top_rules"][:10]:
        sections.append(
            f"  [{rule['severity']}] {rule['rule_id']} — {rule['title']}: {rule['pages_affected']} pages"
        )

    sections += [
        "",
        "=== SCHEMA / STRUCTURED DATA ===",
        f"Pages with schema: {schema['pages_with_schema']} of {pages['total']} ({schema['schema_coverage_pct']}%)",
        f"Schema types present: {json.dumps(schema['schema_types'])}",
        "(Low schema coverage = missed AI citation opportunities — FAQ, HowTo, Article, Organization schema drive AI Overviews)",
        "",
        "=== SEARCH CONSOLE (GSC) ===",
        f"Total clicks: {gsc['total_clicks']:,}",
        f"Total impressions: {gsc['total_impressions']:,}",
        f"Average position: {gsc['avg_position']}",
        f"CTR: {gsc['ctr']:.2%}" if gsc["ctr"] else "CTR: not available",
        f"Striking-distance queries (pos 4-20): {len(gsc['striking_distance_queries'])} captured",
    ]
    if gsc["striking_distance_queries"]:
        sections.append("Top striking-distance queries:")
        for q in gsc["striking_distance_queries"][:8]:
            sections.append(f"  \"{q['query']}\" — pos {q['avg_position']}, {q['impressions']:,} impressions")
    if gsc["top_queries"]:
        sections.append("Top queries by clicks:")
        for q in gsc["top_queries"][:10]:
            sections.append(f"  \"{q['query']}\" — {q['clicks']} clicks, pos {q['position']}")

    sections += [
        "",
        "=== GA4 ANALYTICS ===",
        f"Users: {ga4['total_users']:,}",
        f"Sessions: {ga4['total_sessions']:,}",
        f"Conversions: {ga4['total_conversions']:,.0f}",
        f"Revenue: ${ga4['total_revenue']:,.2f}",
        "",
        "=== SEMRUSH DATA ===",
    ]
    if sem.get("note"):
        sections.append(f"  {sem['note']}")
    else:
        sections += [
            f"  Organic keywords: {sem.get('organic_keywords', 'n/a')}",
            f"  Organic traffic: {sem.get('organic_traffic', 'n/a')}",
            f"  Backlinks: {sem.get('backlinks', 'n/a')}",
            f"  Domain authority: {sem.get('domain_authority', 'n/a')}",
        ]

    sections += [
        "",
        "=== KEYWORD OPPORTUNITIES ===",
        f"Keywords tracked by tier: {json.dumps({t['tier']: t['count'] for t in kw['by_tier']})}",
        "Top keyword opportunities:",
    ]
    for kw_item in kw["top_opportunities"][:12]:
        sections.append(
            f"  \"{kw_item['keyword']}\" ({kw_item['tier']}) — score {kw_item['opportunity_score']}, "
            f"pos {kw_item['current_position']}, {kw_item['impressions']} impressions"
        )

    sections += [
        "",
        "=== SEARCH INTENT ANALYSIS ===",
        f"Pages with intent profile: {intent['pages_analysed']}",
        f"Pages with intent mismatch: {intent['pages_with_mismatch']}",
    ]
    if intent["top_mismatches"]:
        sections.append("Top intent mismatches:")
        for m in intent["top_mismatches"][:5]:
            sections.append(f"  [{m['severity']}] {m['url']}: {m['explanation']}")

    sections += [
        "",
        "=== COMPETITOR ANALYSIS ===",
        f"Competitor analyses available: {comp['analyses_available']}",
    ]
    for ca in comp["analyses"][:5]:
        sections.append(
            f"  Keyword: \"{ca['keyword']}\" | URL: {ca['page_url']}"
        )
        if ca.get("this_page_word_count") and ca.get("competitor_median_word_count"):
            sections.append(
                f"    This page: {ca['this_page_word_count']} words vs competitor median: {ca['competitor_median_word_count']} words"
            )
        if ca.get("missing_subtopics"):
            sections.append(f"    Missing subtopics: {', '.join(ca['missing_subtopics'][:6])}")
        if ca.get("paa_questions"):
            sections.append(f"    PAA questions: {' | '.join(ca['paa_questions'][:4])}")

    sections += [
        "",
        "=== EXISTING AI RECOMMENDATIONS ===",
        f"Total completed recommendations: {recs['total_completed']}",
        f"By priority: {json.dumps(recs['by_priority'])}",
        f"Findings by objective: {json.dumps(recs['findings_by_objective'])}",
        f"Average impact score: {recs['avg_impact_score']}",
        "",
        "Now generate the strategic brief JSON as instructed.",
    ]

    return "\n".join(sections)


# ── Affected-page resolution ─────────────────────────────────────────────────

MAX_AFFECTED_PAGE_IDS = 5000


def _named_pages(text: str, pages: list[Any]) -> list[int]:
    """Pages whose URL matches a page name/slug the recommendation text mentions."""
    phrases: set[str] = set()
    for chunk in re.split(r"[,;:()\[\]/]|\band\b|\betc\b", text):
        words = re.findall(r"[a-z0-9]+(?:-[a-z0-9]+)*", chunk)
        for size in (1, 2, 3, 4):
            for k in range(len(words) - size + 1):
                phrase = words[k:k + size]
                if size == 1 and "-" not in phrase[0]:
                    continue
                phrases.add("-".join(phrase))
                phrases.add("".join(phrase).replace("-", ""))
    phrases = {p for p in phrases if len(p) >= 7}
    if not phrases:
        return []
    return [
        pg.id for pg in pages
        if any(ph in pg.url.lower().replace("-", "").replace("_", "") or ph in pg.url.lower() for ph in phrases)
    ]


def _resolve_affected_pages(db: Session, website: Website, priorities: list[Any]) -> None:
    """Attach the real affected page IDs to each priority, in place.

    The model cannot be trusted to list URLs, so pages are resolved server-side, most specific
    first: (1) pages the text names, (2) pages carrying the rule IDs the model cited or the text
    mentions, (3) pages matching the topic (orphans, intent mismatch, missing schema/alt text),
    (4) last resort, the top ``pages_affected`` pages by priority score. ``pages_affected`` is
    overwritten with the real count so the number always matches the list behind it.
    """
    pages = db.execute(
        select(
            Page.id, Page.url, Page.priority_score, Page.inbound_internal_links,
            Page.has_structured_data, Page.missing_alt_count,
        )
        .where(Page.website_id == website.id, Page.is_active.is_(True))
        .order_by(Page.priority_score.desc().nullslast(), Page.id)
    ).all()
    if not pages:
        return
    known_rules = {
        rule_id: (title or "")
        for rule_id, title in db.execute(
            select(SEOIssue.rule_id, func.max(SEOIssue.title))
            .join(Page, SEOIssue.page_id == Page.id)
            .where(Page.website_id == website.id, SEOIssue.is_resolved.is_(False))
            .group_by(SEOIssue.rule_id)
        ).all()
    }
    mismatch_ids = None  # loaded lazily

    for item in priorities:
        if not isinstance(item, dict):
            continue
        text = f"{item.get('title', '')} {item.get('description', '')}".lower()
        raw = item.get("rule_ids")
        rule_ids = [r for r in raw if isinstance(r, str) and r] if isinstance(raw, list) else []
        if not rule_ids:
            rule_ids = [
                rid for rid, rtitle in known_rules.items()
                if ("_" in rid and rid.lower() in text) or (len(rtitle) > 12 and rtitle.lower() in text)
            ]
        item["rule_ids"] = rule_ids

        ids = _named_pages(text, pages)
        if not ids and rule_ids:
            ids = list(db.scalars(
                select(Page.id)
                .join(SEOIssue, SEOIssue.page_id == Page.id)
                .where(
                    Page.website_id == website.id, Page.is_active.is_(True),
                    SEOIssue.rule_id.in_(rule_ids), SEOIssue.is_resolved.is_(False),
                )
                .group_by(Page.id)
                .order_by(func.max(Page.priority_score).desc().nullslast(), Page.id)
            ).all())
        if not ids:
            if "orphan" in text:
                ids = list(db.scalars(
                    select(SEOIssue.page_id)
                    .join(Page, SEOIssue.page_id == Page.id)
                    .where(
                        Page.website_id == website.id, Page.is_active.is_(True),
                        SEOIssue.rule_id == "orphan_page", SEOIssue.is_resolved.is_(False),
                    )
                    .group_by(SEOIssue.page_id)
                ).all()) or [p.id for p in pages if not p.inbound_internal_links]
            elif "intent" in text and "mismatch" in text:
                if mismatch_ids is None:
                    mismatch_ids = set(db.scalars(
                        select(PageIntentProfile.page_id).where(
                            PageIntentProfile.website_id == website.id,
                            PageIntentProfile.intent_mismatch.is_(True),
                        )
                    ).all())
                ids = [p.id for p in pages if p.id in mismatch_ids]
            elif "schema" in text or "structured data" in text or "faq" in text:
                ids = [p.id for p in pages if not p.has_structured_data]
            elif "alt text" in text or "alt attribute" in text:
                ids = [p.id for p in pages if p.missing_alt_count]
        if not ids:
            try:
                n = max(1, int(item.get("pages_affected") or 0))
            except (TypeError, ValueError):
                n = 1
            ids = [p.id for p in pages[:n]]

        item["pages_affected"] = len(ids)
        item["affected_page_ids"] = ids[:MAX_AFFECTED_PAGE_IDS]


# ── Brief generation ─────────────────────────────────────────────────────────

async def generate_website_brief(
    db: Session,
    website: Website,
    *,
    window_days: int | None = None,
    force: bool = False,
) -> WebsiteAIBrief:
    """Generate (or retrieve cached) AI brief for a website.

    If a recent completed brief exists and ``force`` is False, the existing brief
    is returned without another model call.
    """
    window = window_days or settings.priority_metric_window_days

    # Check for a recent brief (within 24h) unless force=True
    if not force:
        from sqlalchemy import desc as _desc
        existing = db.scalar(
            select(WebsiteAIBrief)
            .where(
                WebsiteAIBrief.website_id == website.id,
                WebsiteAIBrief.status == "completed",
            )
            .order_by(_desc(WebsiteAIBrief.created_at))
            .limit(1)
        )
        if existing is not None:
            from datetime import timedelta
            age = datetime.now(timezone.utc) - (
                existing.created_at.replace(tzinfo=timezone.utc)
                if existing.created_at and existing.created_at.tzinfo is None
                else (existing.created_at or datetime.min.replace(tzinfo=timezone.utc))
            )
            if age.total_seconds() < 86400:  # 24 hours
                return existing

    provider = get_provider()
    if provider is None:
        raise LLMError("No LLM provider is configured. Set GEMINI_API_KEY, GROQ_API_KEY, ANTHROPIC_API_KEY, or OPENAI_API_KEY.")

    # Gather context
    context = _gather_website_context(db, website, window)
    user_prompt = _build_brief_prompt(context)

    # Create a pending row immediately so the UI can show progress
    brief_row = WebsiteAIBrief(
        website_id=website.id,
        provider=provider.name,
        model=provider.model,
        status="pending",
        data_snapshot=context,
    )
    db.add(brief_row)
    db.commit()
    db.refresh(brief_row)

    t0 = time.monotonic()
    try:
        response = await provider.complete(BRIEF_SYSTEM_PROMPT, user_prompt)
        payload = response.json()
        latency = int((time.monotonic() - t0) * 1000)

        # Extract and populate promoted fields
        top_prios = payload.get("top_priorities", [])
        _resolve_affected_pages(db, website, top_prios)
        critical_count = sum(1 for p in top_prios if p.get("impact") == "critical")
        high_count = sum(1 for p in top_prios if p.get("impact") == "high")

        obj_strats = payload.get("objective_strategies", {})

        brief_row.status = "completed"
        brief_row.executive_summary = payload.get("executive_summary")
        brief_row.overall_health_score = payload.get("overall_health_score")
        brief_row.traffic_strategy = obj_strats.get("traffic")
        brief_row.leads_strategy = obj_strats.get("leads")
        brief_row.rankings_strategy = obj_strats.get("rankings")
        brief_row.ai_citations_strategy = obj_strats.get("ai_citations")
        brief_row.cro_strategy = obj_strats.get("cro")
        brief_row.competitors_strategy = obj_strats.get("competitors")
        brief_row.critical_priority_count = critical_count
        brief_row.high_priority_count = high_count
        brief_row.payload = payload
        brief_row.prompt_tokens = response.prompt_tokens
        brief_row.completion_tokens = response.completion_tokens
        brief_row.latency_ms = latency
        brief_row.generated_at = datetime.now(timezone.utc)

        db.commit()
        db.refresh(brief_row)
        logger.info(
            "Website AI brief generated for %s (website %s): %d priorities, %dms latency.",
            website.domain, website.id, len(top_prios), latency,
        )
        # Issue-wise prioritisation rides along with the brief. It records its own failure in the
        # brief payload and never raises, so a model hiccup here cannot fail the goal-wise brief.
        from .issue_recommendations import generate_issue_recommendations

        await generate_issue_recommendations(db, website, brief_row, provider=provider, window_days=window)
        db.refresh(brief_row)
        return brief_row

    except Exception as exc:
        brief_row.status = "failed"
        brief_row.error = f"{type(exc).__name__}: {str(exc)[:1000]}"
        brief_row.latency_ms = int((time.monotonic() - t0) * 1000)
        db.commit()
        logger.exception("Website AI brief generation failed for %s: %s", website.id, exc)
        raise
