"""Issue subtypes for the dashboard's "Most common issues" card.

Each parent issue (a rule such as ``canonical_present``) is split into the exact problems the audit
recorded for its pages, e.g. a missing canonical versus a non-self-referencing one. Subtypes are
derived from the unresolved ``SEOIssue`` rows themselves: their stored ``evidence`` (lengths, status
codes, hop counts, the reason the rule fired) and, for canonical targets, the crawled status of the
page the canonical points at. Nothing is hardcoded per site, and nothing is inferred for a page that
has no evidence for it.

Counting rules:

* A subtype's ``page_count`` is the number of distinct URLs carrying that subtype.
* A parent's ``page_count`` is the number of distinct URLs carrying the parent rule. It equals the
  size of the union of its subtypes' URL sets.
* One URL can carry several subtypes of the same parent (``url_structure`` can be both too long and
  contain uppercase characters), so subtype counts may add up to more than the parent count.
* Anything the classifier cannot place is reported as ``other`` so the totals still reconcile.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from ...models import Page, SEOIssue
from ...models.enums import severity_rank
from ...utils.url_utils import normalize_url

OTHER = "other"


@dataclass(frozen=True)
class Subtype:
    key: str
    label: str
    description: str


OTHER_SUBTYPE = Subtype(
    OTHER,
    "Other finding",
    "Recorded by the audit, but not split into a more specific subtype.",
)

#: Human meanings for status codes the audit commonly sees. Unlisted codes are labelled by number.
STATUS_MEANINGS: dict[int, str] = {
    301: "Moved permanently",
    302: "Found (temporary redirect)",
    303: "See other",
    307: "Temporary redirect",
    308: "Permanent redirect",
    400: "Bad request",
    401: "Unauthorized",
    403: "Forbidden",
    404: "Not found",
    405: "Method not allowed",
    408: "Request timeout",
    410: "Gone",
    429: "Too many requests",
    500: "Internal server error",
    502: "Bad gateway",
    503: "Service unavailable",
    504: "Gateway timeout",
}


@dataclass(frozen=True)
class IssueRow:
    """One unresolved audit finding on an active page."""

    page_id: int
    rule_id: str
    title: str
    severity: str
    evidence: dict[str, Any]
    #: Normalised URL the audit keys the page by (its final URL when it redirected).
    page_url: str


@dataclass(frozen=True)
class SiteContext:
    """Crawled status of every active page, keyed by normalised URL (for canonical targets)."""

    status_by_url: dict[str, int | None]


Classifier = Callable[[IssueRow, SiteContext], list[Subtype]]


# ── Per-rule classifiers ─────────────────────────────────────────────────────


def _length_classifier(noun: str) -> Classifier:
    """Title and meta description: the audit stores the measured length and its own bounds."""

    def classify(row: IssueRow, ctx: SiteContext) -> list[Subtype]:
        ev = row.evidence
        length = ev.get("length")
        if length is None:
            return []
        if length == 0:
            return [Subtype("missing", f"Missing {noun}", f"No {noun} is present in the rendered HTML.")]
        low, high = ev.get("min_allowed"), ev.get("max_allowed")
        if low is not None and length < low:
            return [Subtype(
                "short", f"Short {noun} (under {low} characters)",
                f"The {noun} is {length} characters; the audit minimum is {low}.",
            )]
        if high is not None and length > high:
            return [Subtype(
                "long", f"Long {noun} (over {high} characters)",
                f"The {noun} is {length} characters; the audit maximum is {high}.",
            )]
        return []

    return classify


def _h1(row: IssueRow, ctx: SiteContext) -> list[Subtype]:
    count = row.evidence.get("h1_count")
    if count is None:
        return []
    if count == 0:
        return [Subtype("missing", "Missing H1", "No <h1> element in the final HTML.")]
    if count > 1:
        return [Subtype("multiple", "Multiple H1 headings", f"{count} <h1> elements on the page.")]
    return []


def _heading_structure(row: IssueRow, ctx: SiteContext) -> list[Subtype]:
    ev = row.evidence
    if "h2_count" not in ev and "h3_count" not in ev:
        return []
    h2, h3 = ev.get("h2_count", 0) or 0, ev.get("h3_count", 0) or 0
    if h2 == 0 and h3 == 0:
        return [Subtype("none", "No H2 or H3 subheadings", "The page has no subheadings to structure its sections.")]
    if h2 == 0 and h3 > 0:
        return [Subtype("h3_without_h2", "H3 used without any H2", f"{h3} H3 heading(s) and no H2.")]
    return []


def _heading_depth(row: IssueRow, ctx: SiteContext) -> list[Subtype]:
    skipped = row.evidence.get("levels_skipped")
    if not skipped:
        return []
    return [Subtype("skipped_levels", "Skipped heading levels", f"The outline skips {', '.join(skipped)}.")]


def _empty_headings(row: IssueRow, ctx: SiteContext) -> list[Subtype]:
    if row.evidence.get("empty_heading_count"):
        return [Subtype("empty", "Empty heading elements", "Heading tags contain no text.")]
    return []


def _content_length(row: IssueRow, ctx: SiteContext) -> list[Subtype]:
    chars = row.evidence.get("characters")
    if chars is None:
        return []
    if chars < 300:
        return [Subtype("thin", "Thin content (under 300 characters)", f"Only {chars} characters of readable text.")]
    return [Subtype("limited", "Limited content (300–799 characters)", f"{chars} characters of readable text.")]


def _duplicate_size(row: IssueRow, ctx: SiteContext) -> list[Subtype]:
    """Duplicate title / meta description: grouped by how many pages share the same value."""
    n = row.evidence.get("duplicate_count")
    if not n:
        return []
    if n <= 2:
        return [Subtype("shared_2", "Shared by 2 pages", "The same value is used on 2 pages.")]
    if n < 10:
        return [Subtype("shared_3_9", f"Shared by {n} pages", f"The same value is used on {n} pages.")]
    return [Subtype("shared_10_plus", f"Shared by {n} pages", f"The same value is used on {n} pages.")]


def _duplicate_content(row: IssueRow, ctx: SiteContext) -> list[Subtype]:
    examples = row.evidence.get("examples") or []
    if not examples:
        return []
    if all(normalize_url(str(e)) == row.page_url for e in examples):
        return [Subtype(
            "url_variant", "URL variants of the same page",
            "Identical content is served at URLs that differ only by query string, trailing slash, "
            "scheme or host case.",
        )]
    return [Subtype(
        "exact_copy", "Exact copy on other pages",
        "Identical body text appears on different pages, not just on URL variants of this one.",
    )]


def _http_status(row: IssueRow, ctx: SiteContext) -> list[Subtype]:
    code = row.evidence.get("status_code")
    if code is None:
        return []
    code = int(code)
    if code == 0:
        return [Subtype(
            "not_fetched", "Not fetched (no response)",
            "The crawler received no HTTP response: DNS, TLS or server failure.",
        )]
    if 300 <= code < 400:
        group = "Redirect"
    elif 400 <= code < 500:
        group = "Client error"
    elif 500 <= code < 600:
        group = "Server error"
    else:
        group = "Unexpected response"
    meaning = STATUS_MEANINGS.get(code)
    label = f"HTTP {code}" + (f" – {meaning}" if meaning else "")
    return [Subtype(f"status_{code}", label, f"{group}: the URL returned HTTP {code}.")]


def _robots(row: IssueRow, ctx: SiteContext) -> list[Subtype]:
    directives = set(row.evidence.get("directives") or [])
    if "none" in directives:
        return [Subtype("none", 'Robots "none" (noindex + nofollow)', "The page is excluded from search and passes no link signal.")]
    if "noindex" in directives:
        return [Subtype("noindex", "Noindex directive", "The page is excluded from search results.")]
    if "nofollow" in directives:
        return [Subtype("nofollow", "Nofollow directive", "Links on the page pass no signal.")]
    return []


def _canonical_multiple(row: IssueRow, ctx: SiteContext) -> list[Subtype]:
    count = row.evidence.get("canonical_count") or 0
    if count > 1:
        return [Subtype("multiple", "Multiple canonical tags", f"{count} canonical tags; search engines pick one arbitrarily.")]
    return []


def _canonical_present(row: IssueRow, ctx: SiteContext) -> list[Subtype]:
    if "canonical_url" in row.evidence and row.evidence.get("canonical_url") is None:
        return [Subtype("missing", "No canonical link element", "No <link rel=\"canonical\"> in the final HTML.")]
    return []


def _canonical_target(row: IssueRow, ctx: SiteContext) -> list[Subtype]:
    target = row.evidence.get("canonical")
    if not target:
        return []
    status = ctx.status_by_url.get(target)
    if status is not None and 300 <= status < 400:
        return [Subtype(
            "points_to_redirect", "Canonical points to a redirecting URL",
            f"The canonical target answers HTTP {status}, so search engines are sent through a redirect.",
        )]
    if status is not None and (status == 0 or status >= 400):
        return [Subtype(
            "points_to_error", "Canonical points to an error page",
            f"The canonical target answers HTTP {status} (or could not be fetched).",
        )]
    return [Subtype(
        "elsewhere", "Non-self-referencing canonical",
        "The canonical names a different URL, so this page defers to it.",
    )]


def _redirect_chain(row: IssueRow, ctx: SiteContext) -> list[Subtype]:
    ev = row.evidence
    if "chain" not in ev:
        return []
    if "hops" not in ev:  # the loop finding carries the chain but no hop count
        return [Subtype("loop", "Redirect loop", "The redirect chain returns to a URL it already visited.")]
    hops = int(ev["hops"])
    if hops >= 3:
        return [Subtype("chain_3_plus", f"Redirect chain of {hops} hops", "Each hop costs crawl budget and link equity.")]
    if hops == 2:
        return [Subtype("chain_2", "Two-hop redirect chain", "Link straight to the final URL to remove one hop.")]
    return [Subtype("single", "Single redirect to a different URL", "The URL redirects once; link to the destination.")]


def _image_alt(row: IssueRow, ctx: SiteContext) -> list[Subtype]:
    images, missing = row.evidence.get("images"), row.evidence.get("missing_alt")
    if not missing:
        return []
    if images and missing / images > 0.5:
        return [Subtype("most", "Most images lack alt text", f"{missing} of {images} images have no alt attribute.")]
    return [Subtype("some", "Some images lack alt text", f"{missing} of {images} images have no alt attribute.")]


def _image_dimensions(row: IssueRow, ctx: SiteContext) -> list[Subtype]:
    if row.evidence.get("without_dimensions"):
        return [Subtype("missing_dimensions", "Images without declared width/height", "Layout shifts while images load.")]
    return []


def _internal_links(row: IssueRow, ctx: SiteContext) -> list[Subtype]:
    if "internal_links" not in row.evidence:
        return []
    if row.evidence["internal_links"] == 0:
        return [Subtype("none", "No outgoing internal links", "Crawlers and readers have nowhere to go from this page.")]
    return [Subtype("few", "Few outgoing internal links (1–2)", "Only one or two internal links leave this page.")]


def _broken_links(row: IssueRow, ctx: SiteContext) -> list[Subtype]:
    n = row.evidence.get("broken_links")
    if not n:
        return []
    if n > 2:
        return [Subtype("many", f"{n} broken internal links", "Internal links point at URLs returning 4xx/5xx.")]
    return [Subtype("few", f"{n} broken internal link{'s' if n > 1 else ''}", "Internal links point at URLs returning 4xx/5xx.")]


def _orphan_page(row: IssueRow, ctx: SiteContext) -> list[Subtype]:
    if row.evidence.get("inbound_internal_links") == 0:
        return [Subtype("no_inbound", "No inbound internal links", "No other crawled page links to this URL.")]
    return []


def _external_links(row: IssueRow, ctx: SiteContext) -> list[Subtype]:
    if "external_links" in row.evidence:
        return [Subtype("excessive", "Over 100 outbound external links", "Unusually many external links for one page.")]
    return []


def _structured_data(row: IssueRow, ctx: SiteContext) -> list[Subtype]:
    ev = row.evidence
    if ev.get("structured_data_invalid"):
        return [Subtype("invalid", "Invalid JSON-LD syntax", "A JSON-LD block is not valid JSON and is ignored.")]
    if ev.get("has_structured_data") is False:
        return [Subtype("none", "No structured data", "No Schema.org JSON-LD or Microdata was found.")]
    return []


_URL_PROBLEMS: tuple[tuple[str, str, str], ...] = (
    ("characters long", "too_long", "URL longer than 100 characters"),
    ("contains spaces", "spaces", "URL contains spaces"),
    ("uppercase", "uppercase", "URL contains uppercase characters"),
    ("levels deep", "too_deep", "More than 5 path levels"),
    ("underscores", "underscores", "URL uses underscores instead of hyphens"),
)


def _url_structure(row: IssueRow, ctx: SiteContext) -> list[Subtype]:
    found: list[Subtype] = []
    for problem in row.evidence.get("problems") or []:
        for needle, key, label in _URL_PROBLEMS:
            if needle in problem:
                found.append(Subtype(key, label, f"Audit finding: {problem}."))
                break
    return found


def _hreflang(row: IssueRow, ctx: SiteContext) -> list[Subtype]:
    ev = row.evidence
    if "malformed" in ev:
        return [Subtype("malformed", "Malformed hreflang alternates", "Alternates are missing a language or href.")]
    if "lang" in ev:
        return [Subtype("no_self", "Missing self-referencing hreflang", f"No alternate for this page's language ({ev['lang']}).")]
    if "alternates" in ev:
        return [Subtype("no_lang_attr", "hreflang declared without a lang attribute", "<html> has no lang attribute.")]
    if not ev:
        return [Subtype("no_lang", "No lang attribute and no hreflang", "Neither a language nor alternates are declared.")]
    return []


def _title_multiple(row: IssueRow, ctx: SiteContext) -> list[Subtype]:
    n = row.evidence.get("title_count") or 0
    if n > 1:
        return [Subtype("multiple", "Multiple title tags", f"{n} <title> tags in the document.")]
    return []


def _meta_multiple(row: IssueRow, ctx: SiteContext) -> list[Subtype]:
    n = row.evidence.get("meta_description_count") or 0
    if n > 1:
        return [Subtype("multiple", "Multiple meta description tags", f"{n} meta description tags in the document.")]
    return []


def _open_graph(row: IssueRow, ctx: SiteContext) -> list[Subtype]:
    if row.evidence.get("has_open_graph") is False:
        return [Subtype("missing", "Missing Open Graph tags", "og:title or og:description is absent.")]
    return []


def _viewport(row: IssueRow, ctx: SiteContext) -> list[Subtype]:
    if row.evidence.get("has_viewport") is False:
        return [Subtype("missing", "Missing mobile viewport tag", "No meta viewport tag in the document.")]
    return []


CLASSIFIERS: dict[str, Classifier] = {
    "title": _length_classifier("title"),
    "meta_description": _length_classifier("meta description"),
    "title_multiple": _title_multiple,
    "meta_description_multiple": _meta_multiple,
    "h1": _h1,
    "heading_structure": _heading_structure,
    "heading_depth": _heading_depth,
    "empty_headings": _empty_headings,
    "content_length": _content_length,
    "duplicate_title": _duplicate_size,
    "duplicate_meta_description": _duplicate_size,
    "duplicate_content": _duplicate_content,
    "http_status": _http_status,
    "robots_directive": _robots,
    "canonical_multiple": _canonical_multiple,
    "canonical_present": _canonical_present,
    "canonical_target": _canonical_target,
    "redirect_chain": _redirect_chain,
    "image_alt": _image_alt,
    "image_dimensions": _image_dimensions,
    "internal_links": _internal_links,
    "broken_links": _broken_links,
    "orphan_page": _orphan_page,
    "external_links": _external_links,
    "structured_data": _structured_data,
    "url_structure": _url_structure,
    "hreflang": _hreflang,
    "open_graph": _open_graph,
    "viewport": _viewport,
}


# ── Public API ───────────────────────────────────────────────────────────────


def classify(rule_id: str, row: IssueRow, ctx: SiteContext) -> list[Subtype]:
    """The distinct subtypes one finding belongs to. Never empty: unplaceable findings are ``other``."""
    classifier = CLASSIFIERS.get(rule_id)
    found = classifier(row, ctx) if classifier else []
    seen: set[str] = set()
    unique: list[Subtype] = []
    for subtype in found:
        if subtype.key not in seen:
            seen.add(subtype.key)
            unique.append(subtype)
    return unique or [OTHER_SUBTYPE]


def load_findings(
    db: Session, website_id: int, rule_id: str | None = None
) -> tuple[list[IssueRow], SiteContext]:
    """Unresolved findings on active pages, plus the crawled status map canonical checks need."""
    stmt = (
        select(
            SEOIssue.page_id, SEOIssue.rule_id, SEOIssue.title, SEOIssue.severity, SEOIssue.evidence,
            Page.url, Page.final_url,
        )
        .join(Page, SEOIssue.page_id == Page.id)
        .where(Page.website_id == website_id, Page.is_active.is_(True), SEOIssue.is_resolved.is_(False))
    )
    if rule_id is not None:
        stmt = stmt.where(SEOIssue.rule_id == rule_id)
    rows = [
        IssueRow(
            page_id=page_id,
            rule_id=rid,
            title=title,
            severity=severity,
            evidence=evidence or {},
            page_url=normalize_url(final_url or url),
        )
        for page_id, rid, title, severity, evidence, url, final_url in db.execute(stmt).all()
    ]
    status_by_url = {
        normalize_url(final_url or url): status
        for url, final_url, status in db.execute(
            select(Page.url, Page.final_url, Page.status_code).where(
                Page.website_id == website_id, Page.is_active.is_(True)
            )
        ).all()
    }
    return rows, SiteContext(status_by_url=status_by_url)


def build_breakdown(db: Session, website_id: int) -> list[dict[str, Any]]:
    """Every parent issue with its subtypes, ordered like the "Most common issues" card."""
    rows, ctx = load_findings(db, website_id)
    parents: dict[str, dict[str, Any]] = {}

    for row in rows:
        parent = parents.get(row.rule_id)
        if parent is None:
            parent = parents[row.rule_id] = {
                "rule_id": row.rule_id,
                "title": row.title,
                "severity": row.severity,
                "pages": set(),
                "issue_count": 0,
                "subtypes": {},
            }
        elif severity_rank(row.severity) > severity_rank(parent["severity"]):
            parent["severity"] = row.severity
        parent["pages"].add(row.page_id)
        parent["issue_count"] += 1

        for subtype in classify(row.rule_id, row, ctx):
            bucket = parent["subtypes"].get(subtype.key)
            if bucket is None:
                bucket = parent["subtypes"][subtype.key] = {
                    "key": subtype.key,
                    "label": subtype.label,
                    "description": subtype.description,
                    "severity": row.severity,
                    "pages": set(),
                }
            elif severity_rank(row.severity) > severity_rank(bucket["severity"]):
                bucket["severity"] = row.severity
            bucket["pages"].add(row.page_id)

    result: list[dict[str, Any]] = []
    ordered = sorted(
        parents.values(),
        key=lambda p: (-severity_rank(p["severity"]), -len(p["pages"]), p["rule_id"]),
    )
    for parent in ordered:
        subtypes = sorted(
            parent["subtypes"].values(),
            key=lambda s: (-severity_rank(s["severity"]), -len(s["pages"]), s["label"]),
        )
        result.append({
            "rule_id": parent["rule_id"],
            "title": parent["title"],
            "severity": parent["severity"],
            "page_count": len(parent["pages"]),
            "issue_count": parent["issue_count"],
            "subtypes": [
                {
                    "key": s["key"],
                    "label": s["label"],
                    "description": s["description"],
                    "severity": s["severity"],
                    "page_count": len(s["pages"]),
                }
                for s in subtypes
            ],
        })
    return result


def subtype_page_ids(db: Session, website_id: int, rule_id: str, subtype_key: str) -> set[int]:
    """Distinct pages carrying one subtype of one parent issue — the list behind a clicked count."""
    rows, ctx = load_findings(db, website_id, rule_id)
    return {
        row.page_id
        for row in rows
        if any(subtype.key == subtype_key for subtype in classify(rule_id, row, ctx))
    }
