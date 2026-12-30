"""Issue subtypes for the "Most common issues" card: classification, reconciliation and drilldowns."""

from __future__ import annotations

import pytest

from app.models import MemberRole, Page, SEOIssue, Severity, Website, WebsiteMember
from app.services.seo.subtypes import IssueRow, OTHER, SiteContext, classify
from app.utils.url_utils import url_hash

NO_SITE = SiteContext(status_by_url={})


def row(rule_id, evidence, *, page_url="https://acme.test/a", severity=Severity.MEDIUM):
    return IssueRow(page_id=1, rule_id=rule_id, title=rule_id, severity=severity,
                    evidence=evidence, page_url=page_url)


def keys(rule_id, evidence, ctx=NO_SITE, **kwargs):
    return [s.key for s in classify(rule_id, row(rule_id, evidence, **kwargs), ctx)]


# ── classifier: one case per parent family ───────────────────────────────────


def test_title_subtypes_come_from_the_audit_thresholds():
    bounds = {"min_allowed": 30, "max_allowed": 60}
    assert keys("title", {"title": None, "length": 0, **bounds}) == ["missing"]
    assert keys("title", {"title": "Hi", "length": 2, **bounds}) == ["short"]
    assert keys("title", {"title": "x" * 75, "length": 75, **bounds}) == ["long"]
    assert keys("title", {"title": "x" * 40, "length": 40, **bounds}) == [OTHER]  # passes → no subtype


def test_meta_description_subtypes():
    bounds = {"min_allowed": 70, "max_allowed": 160}
    assert keys("meta_description", {"meta_description": None, "length": 0, **bounds}) == ["missing"]
    assert keys("meta_description", {"length": 40, **bounds}) == ["short"]
    assert keys("meta_description", {"length": 200, **bounds}) == ["long"]
    short = classify("meta_description", row("meta_description", {"length": 40, **bounds}), NO_SITE)[0]
    assert short.label == "Short meta description (under 70 characters)"


def test_h1_and_heading_subtypes():
    assert keys("h1", {"h1_count": 0, "h1": None}) == ["missing"]
    assert keys("h1", {"h1_count": 3, "headings": ["a", "b", "c"]}) == ["multiple"]
    assert keys("heading_structure", {"h2_count": 0, "h3_count": 0}) == ["none"]
    assert keys("heading_structure", {"h2_count": 0, "h3_count": 2}) == ["h3_without_h2"]
    assert keys("heading_depth", {"levels_skipped": ["H2"]}) == ["skipped_levels"]
    assert keys("empty_headings", {"empty_heading_count": 2}) == ["empty"]


def test_content_depth_splits_thin_from_limited():
    assert keys("content_length", {"characters": 120, "words": 20}) == ["thin"]
    assert keys("content_length", {"characters": 500, "words": 80}) == ["limited"]


def test_duplicates_are_grouped_by_how_many_pages_share_the_value():
    assert keys("duplicate_title", {"duplicate_count": 2}) == ["shared_2"]
    assert keys("duplicate_title", {"duplicate_count": 7}) == ["shared_3_9"]
    assert keys("duplicate_meta_description", {"duplicate_count": 12}) == ["shared_10_plus"]


def test_duplicate_content_separates_url_variants_from_real_copies():
    variants = {"examples": ["https://acme.test/a/?utm_source=x"]}
    assert keys("duplicate_content", variants, page_url="https://acme.test/a") == ["url_variant"]
    real = {"examples": ["https://acme.test/other"]}
    assert keys("duplicate_content", real, page_url="https://acme.test/a") == ["exact_copy"]


def test_http_status_subtypes_are_exact_codes():
    assert keys("http_status", {"status_code": 404}) == ["status_404"]
    assert keys("http_status", {"status_code": 500}) == ["status_500"]
    assert keys("http_status", {"status_code": 301}) == ["status_301"]
    assert keys("http_status", {"status_code": 0, "error": "timeout"}) == ["not_fetched"]
    label = classify("http_status", row("http_status", {"status_code": 404}), NO_SITE)[0].label
    assert label == "HTTP 404 – Not found"


def test_redirect_chain_subtypes():
    assert keys("redirect_chain", {"chain": ["a", "b", "a"]}) == ["loop"]        # loop: no hop count
    assert keys("redirect_chain", {"chain": ["a", "b", "c", "d"], "hops": 3}) == ["chain_3_plus"]
    assert keys("redirect_chain", {"chain": ["a", "b", "c"], "hops": 2}) == ["chain_2"]
    assert keys("redirect_chain", {"chain": ["a", "b"], "hops": 1}) == ["single"]


def test_canonical_subtypes_use_the_crawled_status_of_the_target():
    ctx = SiteContext(status_by_url={
        "https://acme.test/old": 301,
        "https://acme.test/gone": 404,
        "https://acme.test/ok": 200,
    })
    def target(url):
        return keys("canonical_target", {"canonical": url, "page_url": "https://acme.test/a"}, ctx)
    assert target("https://acme.test/old") == ["points_to_redirect"]
    assert target("https://acme.test/gone") == ["points_to_error"]
    assert target("https://acme.test/ok") == ["elsewhere"]
    assert target("https://acme.test/not-crawled") == ["elsewhere"]
    assert keys("canonical_present", {"canonical_url": None, "reason": "none"}) == ["missing"]
    assert keys("canonical_multiple", {"canonical_count": 2}) == ["multiple"]


def test_robots_directive_subtypes():
    assert keys("robots_directive", {"directives": ["none", "noindex"]}) == ["none"]
    assert keys("robots_directive", {"directives": ["noindex"]}) == ["noindex"]
    assert keys("robots_directive", {"directives": ["nofollow"]}) == ["nofollow"]


def test_image_alt_splits_by_coverage_the_same_way_the_rule_does():
    assert keys("image_alt", {"images": 10, "missing_alt": 8}) == ["most"]
    assert keys("image_alt", {"images": 10, "missing_alt": 2}) == ["some"]


def test_url_structure_can_place_one_url_under_several_subtypes():
    found = keys("url_structure", {"problems": ["contains spaces", "contains uppercase characters"]})
    assert found == ["spaces", "uppercase"]


def test_hreflang_and_social_and_viewport_subtypes():
    assert keys("hreflang", {"malformed": [{}]}) == ["malformed"]
    assert keys("hreflang", {"lang": "en", "alternates": ["fr"]}) == ["no_self"]
    assert keys("hreflang", {}) == ["no_lang"]
    assert keys("open_graph", {"has_open_graph": False}) == ["missing"]
    assert keys("viewport", {"has_viewport": False}) == ["missing"]
    assert keys("title_multiple", {"title_count": 2}) == ["multiple"]


def test_structured_data_and_links_subtypes():
    assert keys("structured_data", {"structured_data_invalid": True}) == ["invalid"]
    assert keys("structured_data", {"has_structured_data": False}) == ["none"]
    assert keys("internal_links", {"internal_links": 0}) == ["none"]
    assert keys("internal_links", {"internal_links": 2}) == ["few"]
    assert keys("broken_links", {"broken_links": 1}) == ["few"]
    assert keys("broken_links", {"broken_links": 4}) == ["many"]
    assert keys("orphan_page", {"inbound_internal_links": 0}) == ["no_inbound"]


def test_unplaceable_findings_fall_back_to_other_so_totals_reconcile():
    assert keys("some_unknown_rule", {"anything": 1}) == [OTHER]
    assert keys("http_status", {}) == [OTHER]                  # evidence missing
    assert keys("duplicate_content", {}) == [OTHER]


# ── API: reconciliation, drilldown parity, scope ─────────────────────────────


@pytest.fixture
def site(db, member_user):
    website = Website(name="Acme", url="https://acme.test", domain="acme.test", created_by_id=member_user.id)
    db.add(website)
    db.flush()
    db.add(WebsiteMember(website_id=website.id, user_id=member_user.id, role=MemberRole.OWNER))
    db.commit()
    return website


def add_page(db, website, path, *, status=200, final_url=None, active=True):
    url = f"https://acme.test{path}"
    page = Page(website_id=website.id, url=url, url_hash=url_hash(url), path=path, is_active=active,
                title=path, status_code=status, final_url=final_url)
    db.add(page)
    db.flush()
    return page


def add_issue(db, page, rule_id, evidence, *, severity=Severity.MEDIUM, resolved=False):
    db.add(SEOIssue(
        seo_audit_id=0, page_id=page.id, rule_id=rule_id, check_type=rule_id, category="content",
        severity=severity, title=rule_id.replace("_", " ").title(), description=f"{rule_id} finding",
        evidence=evidence, is_resolved=resolved,
    ))
    db.flush()


def page_ids(client, headers, site_id, **params):
    body = client.get(f"/api/websites/{site_id}/pages", params={"limit": 500, **params}, headers=headers).json()
    return {item["id"] for item in body["items"]}, body["total"]


@pytest.fixture
def seeded(db, site):
    a = add_page(db, site, "/a", status=404)
    b = add_page(db, site, "/b", status=301)
    c = add_page(db, site, "/c")
    d = add_page(db, site, "/d")
    gone = add_page(db, site, "/gone", active=False)
    # Canonical target statuses come from Page.status_code of the target URL.
    add_issue(db, a, "http_status", {"status_code": 404}, severity=Severity.CRITICAL)
    add_issue(db, b, "http_status", {"status_code": 301}, severity=Severity.MEDIUM)
    add_issue(db, c, "canonical_target", {"canonical": "https://acme.test/b", "page_url": "https://acme.test/c"}, severity=Severity.HIGH)
    add_issue(db, d, "canonical_target", {"canonical": "https://acme.test/a", "page_url": "https://acme.test/d"}, severity=Severity.HIGH)
    add_issue(db, c, "title", {"title": "Hi", "length": 2, "min_allowed": 30, "max_allowed": 60}, severity=Severity.MEDIUM)
    # One URL with two distinct url_structure problems: one parent page, two subtypes.
    add_issue(db, d, "url_structure", {"problems": ["contains spaces", "contains uppercase characters"]}, severity=Severity.LOW)
    add_issue(db, a, "title", {"title": None, "length": 0, "min_allowed": 30, "max_allowed": 60}, severity=Severity.HIGH)
    # Excluded from every count: a resolved issue and an issue on an inactive page.
    add_issue(db, b, "h1", {"h1_count": 0}, severity=Severity.HIGH, resolved=True)
    add_issue(db, gone, "h1", {"h1_count": 0}, severity=Severity.HIGH)
    db.commit()
    return site


def test_breakdown_reconciles_with_summary_and_drilldowns(db, client, member_headers, seeded):
    breakdown = client.get(f"/api/websites/{seeded.id}/issues/breakdown", headers=member_headers).json()["parents"]
    summary = client.get(f"/api/websites/{seeded.id}/issues/summary", headers=member_headers).json()["by_rule"]
    summary_counts = {r["rule_id"]: r["page_count"] for r in summary}

    assert {p["rule_id"] for p in breakdown} == set(summary_counts) == {
        "http_status", "canonical_target", "title", "url_structure",
    }
    for parent in breakdown:
        # Same parent number the existing card shows.
        assert parent["page_count"] == summary_counts[parent["rule_id"]], parent["rule_id"]

        parent_ids, parent_total = page_ids(client, member_headers, seeded.id, rule_id=parent["rule_id"])
        assert parent_total == parent["page_count"]

        union: set[int] = set()
        for sub in parent["subtypes"]:
            ids, total = page_ids(client, member_headers, seeded.id,
                                  rule_id=parent["rule_id"], issue_subtype=sub["key"])
            # Every subtype count equals the list behind it, and no URL is listed twice.
            assert total == sub["page_count"] == len(ids), (parent["rule_id"], sub["key"])
            assert ids <= parent_ids
            union |= ids
        assert union == parent_ids, parent["rule_id"]  # subtypes cover the parent exactly


def test_one_url_under_several_subtypes_is_counted_once_per_subtype(db, client, member_headers, seeded):
    parents = {p["rule_id"]: p for p in client.get(
        f"/api/websites/{seeded.id}/issues/breakdown", headers=member_headers).json()["parents"]}
    url = parents["url_structure"]
    assert url["page_count"] == 1                                # one URL
    assert {s["key"]: s["page_count"] for s in url["subtypes"]} == {"spaces": 1, "uppercase": 1}


def test_subtype_severity_and_labels_are_data_driven(db, client, member_headers, seeded):
    parents = {p["rule_id"]: p for p in client.get(
        f"/api/websites/{seeded.id}/issues/breakdown", headers=member_headers).json()["parents"]}
    canonical = {s["key"]: s for s in parents["canonical_target"]["subtypes"]}
    assert canonical["points_to_redirect"]["label"] == "Canonical points to a redirecting URL"
    assert canonical["points_to_redirect"]["page_count"] == 1
    assert canonical["points_to_redirect"]["severity"] == Severity.HIGH
    assert canonical["points_to_error"]["page_count"] == 1
    http = {s["key"]: s for s in parents["http_status"]["subtypes"]}
    assert http["status_404"]["severity"] == Severity.CRITICAL
    assert parents["http_status"]["severity"] == Severity.CRITICAL


def test_resolved_and_inactive_findings_are_excluded(db, client, member_headers, seeded):
    parents = {p["rule_id"] for p in client.get(
        f"/api/websites/{seeded.id}/issues/breakdown", headers=member_headers).json()["parents"]}
    assert "h1" not in parents   # its only active row was resolved; the other sat on an inactive page


def test_issue_subtype_requires_a_parent_rule(db, client, member_headers, seeded):
    r = client.get(f"/api/websites/{seeded.id}/pages", params={"issue_subtype": "missing"}, headers=member_headers)
    assert r.status_code == 422


def test_empty_site_has_no_parents(db, client, member_headers, site):
    add_page(db, site, "/clean")
    db.commit()
    body = client.get(f"/api/websites/{site.id}/issues/breakdown", headers=member_headers).json()
    assert body == {"parents": []}


def test_excel_export_honours_the_subtype(db, client, member_headers, seeded):
    breakdown = client.get(f"/api/websites/{seeded.id}/issues/breakdown", headers=member_headers).json()["parents"]
    sub = next(s for p in breakdown if p["rule_id"] == "http_status" for s in p["subtypes"] if s["key"] == "status_404")
    response = client.post(
        f"/api/websites/{seeded.id}/issues/http_status/export/excel",
        params={"issue_subtype": sub["key"]},
        headers=member_headers,
    )
    assert response.status_code == 200
    assert response.content[:2] == b"PK"  # xlsx is a zip container
