"""Issue-wise recommendations: live counts, drilldown parity, AI-output validation, degradation."""

from __future__ import annotations

import asyncio
from datetime import date, timedelta

import pytest

from app.models import (
    GA4Metric,
    GSCMetric,
    MemberRole,
    Page,
    SEOIssue,
    Severity,
    Website,
    WebsiteMember,
)
from app.models.ai_brief import WebsiteAIBrief
from app.services.ai import issue_recommendations as ir
from app.services.ai.providers import LLMError, LLMResponse
from app.utils.url_utils import url_hash


@pytest.fixture
def site(db, member_user):
    website = Website(name="Acme", url="https://acme.test", domain="acme.test", created_by_id=member_user.id)
    db.add(website)
    db.flush()
    db.add(WebsiteMember(website_id=website.id, user_id=member_user.id, role=MemberRole.OWNER))
    db.commit()
    return website


def add_page(db, website, path, *, active=True):
    url = f"https://acme.test{path}"
    page = Page(website_id=website.id, url=url, url_hash=url_hash(url), path=path, is_active=active, title=path)
    db.add(page)
    db.flush()
    return page


def add_issue(db, page, rule_id, *, severity=Severity.HIGH, resolved=False, category="metadata"):
    db.add(SEOIssue(
        seo_audit_id=0, page_id=page.id, rule_id=rule_id, check_type=rule_id, category=category,
        severity=severity, title=rule_id.replace("_", " ").title(), description=f"{rule_id} detail",
        recommendation="stored fix", is_resolved=resolved,
    ))
    db.flush()


def add_brief(db, site, payload=None):
    brief = WebsiteAIBrief(website_id=site.id, provider="groq", model="m", status="completed", payload=payload or {"top_priorities": []})
    db.add(brief)
    db.commit()
    return brief


def gsc(db, site, page, *, clicks, impressions, position):
    db.add(GSCMetric(website_id=site.id, page_id=page.id, date=date.today() - timedelta(days=2),
                     clicks=clicks, impressions=impressions, ctr=0.0, position=position))


def ga4(db, site, page, *, sessions, conversions):
    db.add(GA4Metric(website_id=site.id, page_id=page.id, date=date.today() - timedelta(days=2),
                     users=sessions, sessions=sessions, conversions=conversions))


class FakeProvider:
    name = "groq"
    model = "fake-model"

    def __init__(self, payload=None, error=None):
        self.payload, self.error, self.calls = payload, error, 0

    async def complete(self, system, user, **kwargs):
        self.calls += 1
        self.last_prompt = user
        if self.error:
            raise self.error
        import json
        return LLMResponse(content=json.dumps(self.payload), model=self.model, provider=self.name,
                           prompt_tokens=10, completion_tokens=20)


# ── facts layer ──────────────────────────────────────────────────────────────


def test_counts_come_from_audit_records_and_match_drilldown(db, client, member_headers, site):
    pages = [add_page(db, site, f"/p{i}") for i in range(5)]
    gone = add_page(db, site, "/gone", active=False)
    for p in pages[:3]:
        add_issue(db, p, "meta_description", severity=Severity.HIGH)
    add_issue(db, pages[3], "meta_description", severity=Severity.MEDIUM)
    add_issue(db, gone, "meta_description")                      # inactive page: not counted
    add_issue(db, pages[4], "meta_description", resolved=True)   # resolved: not counted
    add_issue(db, pages[0], "orphan_page", severity=Severity.MEDIUM, category="links")
    db.commit()

    body = client.get(f"/api/websites/{site.id}/ai-assistant/issues", headers=member_headers).json()
    by_key = {i["key"]: i for i in body["items"]}
    assert by_key["meta_description"]["affected_pages"] == 4
    assert by_key["meta_description"]["severity"] == "HIGH"
    assert by_key["meta_description"]["group"] == "metadata"
    assert by_key["orphan_page"]["group"] == "orphan_pages"

    # The list behind the clicked count has exactly that many rows, for every issue.
    for key, item in by_key.items():
        pages_resp = client.get(f"/api/websites/{site.id}/pages", params={"issue_key": key}, headers=member_headers).json()
        assert pages_resp["total"] == item["affected_pages"], key


def test_no_issues_gives_empty_list_not_zero_cards(db, client, member_headers, site):
    add_page(db, site, "/clean")
    db.commit()
    body = client.get(f"/api/websites/{site.id}/ai-assistant/issues", headers=member_headers).json()
    assert body["items"] == []
    assert body["status"] == "not_run" and body["ai_prioritized"] is False


def test_unknown_signal_key_is_rejected(db, client, member_headers, site):
    add_page(db, site, "/a")
    db.commit()
    r = client.get(f"/api/websites/{site.id}/pages", params={"issue_key": "signal:nope"}, headers=member_headers)
    assert r.status_code == 422


def test_signals_only_appear_when_their_data_exists(db, site):
    a, b = add_page(db, site, "/a"), add_page(db, site, "/b")
    db.commit()
    assert [f["key"] for f in ir.collect_issue_facts(db, site)["facts"]] == []

    # GSC data → striking-distance signal, no fabricated GA4/SEMrush figures.
    gsc(db, site, a, clicks=10, impressions=500, position=8.0)
    gsc(db, site, b, clicks=90, impressions=900, position=2.0)   # already top-3, not striking
    db.commit()
    bundle = ir.collect_issue_facts(db, site)
    keys = {f["key"]: f for f in bundle["facts"]}
    assert set(keys) == {"signal:striking_distance"}
    assert keys["signal:striking_distance"]["affected_pages"] == 1
    assert "sessions" not in keys["signal:striking_distance"]["signals"]
    assert "striking_distance_keywords" not in keys["signal:striking_distance"]["signals"]
    assert bundle["data_sources"]["ga4"]["has_data"] is False


def test_no_conversion_signal_requires_conversion_tracking(db, site):
    a, b = add_page(db, site, "/a"), add_page(db, site, "/b")
    ga4(db, site, a, sessions=400, conversions=0)
    ga4(db, site, b, sessions=400, conversions=0)
    db.commit()
    # Nothing converts anywhere → tracking is probably not configured; do not call every page a failure.
    assert ir.collect_issue_facts(db, site)["facts"] == []

    ga4(db, site, add_page(db, site, "/c"), sessions=10, conversions=5)
    db.commit()
    facts = ir.collect_issue_facts(db, site)["facts"]
    assert [f["key"] for f in facts] == ["signal:no_conversions"]
    assert facts[0]["affected_pages"] == 2


def test_blocked_pages_overlap_is_reported(db, site):
    a, b = add_page(db, site, "/a"), add_page(db, site, "/b")
    add_issue(db, a, "robots_directive", severity=Severity.CRITICAL, category="indexability")
    add_issue(db, a, "title", severity=Severity.HIGH)
    add_issue(db, b, "title", severity=Severity.HIGH)
    db.commit()
    facts = {f["key"]: f for f in ir.collect_issue_facts(db, site)["facts"]}
    assert facts["title"]["blocked_pages"] == 1
    assert facts["robots_directive"]["blocked_pages"] == 0


# ── model output validation ──────────────────────────────────────────────────


def _bundle(db, site):
    return ir.collect_issue_facts(db, site)


def test_validation_drops_unknown_duplicate_and_invalid_values(db, site):
    for i in range(12):
        p = add_page(db, site, f"/p{i}")
        add_issue(db, p, "title")
        add_issue(db, p, "h1", category="headings")
    db.commit()
    bundle = _bundle(db, site)
    raw = {"issues": [
        {"key": "title", "rank": 1, "headline": "Fix titles", "business_goal": "traffic", "effort": "small",
         "explanation": "Titles are weak.", "recommended_fix": "Write unique titles per page.", "expected_impact": "Better CTR."},
        {"key": "title", "rank": 2, "explanation": "second copy"},                      # duplicate key
        {"key": "invented_rule", "rank": 3, "explanation": "nope"},                    # unknown key
        {"key": "h1", "rank": 2, "business_goal": "world-domination", "effort": "huge",
         "explanation": "Missing on 12 pages.",                                         # quotes the page count
         "expected_impact": "Traffic up 340%.",                                         # invented number
         "recommended_fix": "Write unique titles per page!"},                           # duplicate fix
    ]}
    out = ir.validate_model_output(raw, bundle["facts"], bundle)
    assert set(out) == {"title", "h1"}
    assert out["title"]["effort"] == "small"
    assert "business_goal" not in out["h1"] and "effort" not in out["h1"]
    assert "explanation" not in out["h1"] and "expected_impact" not in out["h1"]
    assert "recommended_fix" not in out["h1"]


def test_validation_rejects_uplift_claims_and_quoted_page_counts(db, site):
    for i in range(7):
        add_issue(db, add_page(db, site, f"/p{i}"), "title")
    gsc(db, site, db.query(Page).first(), clicks=100, impressions=1000, position=9.0)
    db.commit()
    bundle = _bundle(db, site)
    for text in ("Restore 80% of lost clicks.", "Expect a 20% increase in traffic.", "Fixes 7 critical pages.",
                 "Affects all 7 affected URLs."):
        raw = {"issues": [{"key": "title", "rank": 1, "expected_impact": text, "explanation": "Fine."}]}
        out = ir.validate_model_output(raw, bundle["facts"], bundle)
        assert "expected_impact" not in out["title"], text
    ok = ir.validate_model_output({"issues": [{"key": "title", "rank": 1, "expected_impact": "Clearer snippets for the 100 clicks they earn."}]}, bundle["facts"], bundle)
    assert "expected_impact" in ok["title"]


def test_top_up_ranks_skipped_issues_after_the_rest(db, site):
    p = add_page(db, site, "/a")
    add_issue(db, p, "title")
    add_issue(db, p, "h1", category="headings")
    add_issue(db, p, "orphan_page", severity=Severity.MEDIUM, category="links")
    brief = add_brief(db, site)

    class TwoStep(FakeProvider):
        async def complete(self, system, user, **kwargs):
            self.calls += 1
            import json
            if self.calls == 1:
                payload = {"issues": [{"key": "title", "rank": 1, "headline": "T"}, {"key": "h1", "rank": 2, "headline": "H"}]}
            else:
                payload = {"issues": [{"key": "orphan_page", "rank": 1, "headline": "O"}]}
            return LLMResponse(content=json.dumps(payload), model="m", provider="groq")

    provider = TwoStep()
    state = asyncio.run(ir.generate_issue_recommendations(db, site, brief, provider=provider))
    assert provider.calls == 2 and set(state["items"]) == {"title", "h1", "orphan_page"}
    assert state["items"]["orphan_page"]["rank"] > state["items"]["h1"]["rank"]


def test_provider_rejection_retries_with_fewer_issues(db, site):
    p = add_page(db, site, "/a")
    for rule in ("title", "h1", "image_alt", "canonical_present", "heading_depth", "url_structure", "open_graph",
                 "external_links", "heading_structure", "empty_headings", "internal_links", "viewport"):
        add_issue(db, p, rule)
    brief = add_brief(db, site)

    class Picky(FakeProvider):
        async def complete(self, system, user, **kwargs):
            self.calls += 1
            if self.calls == 1:
                raise LLMError("Groq request failed: APIStatusError")     # e.g. 413 request too large
            import json
            n = user.count('"key":')
            return LLMResponse(content=json.dumps({"issues": [{"key": f["key"], "rank": i + 1} for i, f in
                               enumerate(ir.collect_issue_facts(db, site)["facts"][:n])]}), model="m", provider="groq")

    provider = Picky()
    state = asyncio.run(ir.generate_issue_recommendations(db, site, brief, provider=provider))
    assert provider.calls == 2 and state["status"] == "completed"
    assert 0 < len(state["items"]) < 12


def test_validation_accepts_numbers_that_were_supplied(db, site):
    a = add_page(db, site, "/a")
    add_issue(db, a, "title")
    gsc(db, site, a, clicks=1234, impressions=56789, position=7.5)
    db.commit()
    bundle = _bundle(db, site)
    raw = {"issues": [{"key": "title", "rank": 1, "explanation": "These pages earn 1,234 clicks from 56,789 impressions."}]}
    out = ir.validate_model_output(raw, bundle["facts"], bundle)
    assert "explanation" in out["title"]


def test_validation_rejects_response_without_issues(db, site):
    add_issue(db, add_page(db, site, "/a"), "title")
    db.commit()
    bundle = _bundle(db, site)
    with pytest.raises(LLMError):
        ir.validate_model_output({"nope": []}, bundle["facts"], bundle)
    with pytest.raises(LLMError):
        ir.validate_model_output({"issues": [{"key": "ghost"}]}, bundle["facts"], bundle)


# ── generation + merge ───────────────────────────────────────────────────────


def test_generate_caches_and_merge_keeps_live_counts(db, client, member_headers, site):
    pages = [add_page(db, site, f"/p{i}") for i in range(4)]
    for p in pages:
        add_issue(db, p, "title")
    for p in pages[:2]:
        add_issue(db, p, "h1", category="headings")
    brief = add_brief(db, site)
    provider = FakeProvider({"issues": [
        {"key": "h1", "rank": 1, "headline": "Add one H1 per page", "business_goal": "rankings", "effort": "trivial",
         "explanation": "Pages lack a clear H1.", "recommended_fix": "Add a single topical H1.", "expected_impact": "Clearer topical signal."},
        {"key": "title", "rank": 2, "headline": "Rewrite titles", "business_goal": "traffic", "effort": "small",
         "explanation": "Titles are generic.", "recommended_fix": "Lead with the primary keyword.", "expected_impact": "Higher CTR."},
    ]})
    state = asyncio.run(ir.generate_issue_recommendations(db, site, brief, provider=provider))
    assert state["status"] == "completed" and provider.calls == 1

    body = client.get(f"/api/websites/{site.id}/ai-assistant/issues", headers=member_headers).json()
    assert body["ai_prioritized"] is True and body["provider"] == "groq"
    assert [i["key"] for i in body["items"]] == ["h1", "title"]            # the model's order
    assert [i["priority_rank"] for i in body["items"]] == [1, 2]
    assert body["items"][0]["affected_pages"] == 2 and body["items"][1]["affected_pages"] == 4

    # An audit change after the AI run: counts follow the database, cached prose stays.
    for p in pages[2:]:
        for issue in db.query(SEOIssue).filter_by(page_id=p.id, rule_id="title"):
            issue.is_resolved = True
    add_issue(db, pages[0], "orphan_page", severity=Severity.MEDIUM, category="links")  # brand-new issue
    db.commit()
    body = client.get(f"/api/websites/{site.id}/ai-assistant/issues", headers=member_headers).json()
    by_key = {i["key"]: i for i in body["items"]}
    assert by_key["title"]["affected_pages"] == 2
    assert by_key["title"]["headline"] == "Rewrite titles"
    assert by_key["orphan_page"]["ai_generated"] is False and body["issues_without_ai"] == 1
    assert body["items"][0]["key"] == "h1"                                  # AI's #1 still leads
    assert sorted(i["priority_rank"] for i in body["items"]) == [1, 2, 3]  # unique, contiguous

    detail = client.get(f"/api/websites/{site.id}/ai-assistant/issues/orphan_page", headers=member_headers)
    assert detail.status_code == 200 and detail.json()["item"]["affected_pages"] == 1
    assert client.get(f"/api/websites/{site.id}/ai-assistant/issues/ghost", headers=member_headers).status_code == 404


def test_prompt_contains_real_data_and_no_ai_provider_degrades_gracefully(db, client, member_headers, site):
    a = add_page(db, site, "/a")
    add_issue(db, a, "title")
    gsc(db, site, a, clicks=42, impressions=1000, position=9.0)
    brief = add_brief(db, site)
    db.commit()

    provider = FakeProvider({"issues": [{"key": "title", "rank": 1}]})
    asyncio.run(ir.generate_issue_recommendations(db, site, brief, provider=provider))
    assert '"clicks":42' in provider.last_prompt
    assert '"sessions"' not in provider.last_prompt and '"conversions"' not in provider.last_prompt  # GA4 absent → not invented


def test_model_failure_is_recorded_and_list_still_works(db, client, member_headers, site):
    a = add_page(db, site, "/a")
    add_issue(db, a, "title", severity=Severity.HIGH)
    brief = add_brief(db, site)
    state = asyncio.run(ir.generate_issue_recommendations(db, site, brief, provider=FakeProvider(error=LLMError("boom"))))
    assert state["status"] == "failed"

    body = client.get(f"/api/websites/{site.id}/ai-assistant/issues", headers=member_headers).json()
    assert body["status"] == "failed" and body["ai_prioritized"] is False and "boom" in body["error"]
    item = body["items"][0]
    assert item["affected_pages"] == 1 and item["explanation"] and item["recommended_fix"] == "Write a unique 30-60 character title that states the page topic, keyword first."
    assert item["ai_generated"] is False and item["expected_impact"] is None


def test_fallback_ranking_weighs_severity_and_traffic(db, site):
    hi, lo = add_page(db, site, "/hi"), add_page(db, site, "/lo")
    add_issue(db, hi, "title", severity=Severity.MEDIUM)
    add_issue(db, lo, "image_alt", severity=Severity.MEDIUM, category="images")
    gsc(db, site, hi, clicks=900, impressions=9000, position=5.0)
    gsc(db, site, lo, clicks=1, impressions=10, position=30.0)
    db.commit()
    facts = [f for f in ir.collect_issue_facts(db, site)["facts"] if f["kind"] == "rule"]
    assert [f["key"] for f in facts] == ["title", "image_alt"]
    assert facts[0]["traffic_share_pct"] > facts[1]["traffic_share_pct"]


def test_prioritise_endpoint_requires_a_brief_and_a_provider(db, client, member_headers, site, monkeypatch):
    add_issue(db, add_page(db, site, "/a"), "title")
    db.commit()
    monkeypatch.setattr("app.api.routes.ai_assistant.settings.ai_enabled", True)
    r = client.post(f"/api/websites/{site.id}/ai-assistant/issues/prioritise", headers=member_headers)
    assert r.status_code == 404                                              # no brief yet

    add_brief(db, site)
    r = client.post(f"/api/websites/{site.id}/ai-assistant/issues/prioritise", headers=member_headers)
    assert r.status_code == 400                                              # no provider key in tests


def test_stale_pending_state_does_not_spin_forever(db, client, member_headers, site):
    add_issue(db, add_page(db, site, "/a"), "title")
    add_brief(db, site, {"top_priorities": [], ir.PAYLOAD_KEY: {"status": "pending", "started_at": "2020-01-01T00:00:00+00:00"}})
    body = client.get(f"/api/websites/{site.id}/ai-assistant/issues", headers=member_headers).json()
    assert body["status"] == "failed"


def test_blend_stops_one_odd_model_placement_burying_a_severe_widespread_issue(db, client, member_headers, site):
    pages = [add_page(db, site, f"/p{i}") for i in range(10)]
    for p in pages:
        add_issue(db, p, "title", severity=Severity.CRITICAL)                         # severe + on every page
    add_issue(db, pages[0], "open_graph", severity=Severity.LOW)                      # trivial + one page
    brief = add_brief(db, site)
    # The model (wrongly) puts the trivial issue first.
    provider = FakeProvider({"issues": [{"key": "open_graph", "rank": 1}, {"key": "title", "rank": 2}]})
    asyncio.run(ir.generate_issue_recommendations(db, site, brief, provider=provider))
    body = client.get(f"/api/websites/{site.id}/ai-assistant/issues", headers=member_headers).json()
    assert [i["key"] for i in body["items"]] == ["title", "open_graph"]
