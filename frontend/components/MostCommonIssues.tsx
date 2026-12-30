"use client";

/**
 * "Most common issues" card body on the website dashboard.
 *
 * Each parent issue (e.g. "Canonical URL") expands to show the exact problems the audit recorded
 * under it ("Non-self-referencing canonical", "Missing canonical", …), each with its own severity and
 * distinct URL count. Both the parent and each subtype link to the affected-URL list, which reuses
 * the same priority table and filters as the rest of the dashboard.
 *
 * If the breakdown cannot be loaded, the card falls back to the flat per-issue list the dashboard
 * already returns, so nothing disappears.
 */

import Link from "next/link";
import { useEffect, useState } from "react";

import { SeverityBadge } from "@/components/ui";
import { api } from "@/lib/api";
import { formatNumber } from "@/lib/format";
import type { IssueBreakdownParent, Severity } from "@/lib/types";

export interface FlatIssue {
  rule_id: string;
  title: string;
  severity: Severity;
  page_count: number;
}

function issuePath(websiteId: number, ruleId: string): string {
  return `/websites/${websiteId}/issues/${encodeURIComponent(ruleId)}`;
}

export function MostCommonIssues({
  websiteId,
  fallback,
}: {
  websiteId: number;
  fallback: FlatIssue[];
}) {
  const [parents, setParents] = useState<IssueBreakdownParent[] | null>(null);
  const [failed, setFailed] = useState(false);
  const [expanded, setExpanded] = useState<Record<string, boolean>>({});

  useEffect(() => {
    let cancelled = false;
    api.issues
      .breakdown(websiteId)
      .then((result) => {
        if (!cancelled) setParents(result.parents);
      })
      .catch(() => {
        if (!cancelled) setFailed(true);
      });
    return () => {
      cancelled = true;
    };
  }, [websiteId]);

  const toggle = (ruleId: string) => setExpanded((current) => ({ ...current, [ruleId]: !current[ruleId] }));

  if (failed) {
    return fallback.length === 0 ? (
      <p className="text-sm text-slate-500">No outstanding issues.</p>
    ) : (
      <ul className="max-h-80 space-y-1 overflow-y-auto pr-1">
        {fallback.map((issue) => (
          <li key={issue.rule_id}>
            <Link
              href={{
                pathname: issuePath(websiteId, issue.rule_id),
                query: { title: issue.title, severity: issue.severity },
              }}
              className="flex items-center justify-between gap-3 rounded-md px-2 py-1.5 -mx-2 transition-colors hover:bg-slate-800/60"
              title={`View all ${issue.page_count} pages affected by "${issue.title}"`}
            >
              <span className="flex min-w-0 items-center gap-2">
                <SeverityBadge severity={issue.severity} />
                <span className="truncate text-sm text-slate-300">{issue.title}</span>
              </span>
              <span className="tnum shrink-0 text-sm text-sky-400">{formatNumber(issue.page_count)} pages</span>
            </Link>
          </li>
        ))}
      </ul>
    );
  }

  if (parents === null) {
    return <p className="text-sm text-slate-500">Loading issues…</p>;
  }

  if (parents.length === 0) {
    return <p className="text-sm text-slate-500">No outstanding issues.</p>;
  }

  return (
    <div className="space-y-2">
      <p className="text-xs text-slate-500">
        Expand an issue to see its exact subtypes. Counts are distinct URLs; a URL with two problems appears under
        both, so subtypes can add up to more than the issue total.
      </p>
      <ul className="max-h-80 space-y-1 overflow-y-auto pr-1">
        {parents.map((parent) => {
          const isOpen = Boolean(expanded[parent.rule_id]);
          return (
            <li key={parent.rule_id}>
              <div className="flex items-center gap-1">
                <button
                  type="button"
                  onClick={() => toggle(parent.rule_id)}
                  aria-expanded={isOpen}
                  aria-label={`${isOpen ? "Hide" : "Show"} subtypes for ${parent.title}`}
                  className="flex h-6 w-6 shrink-0 items-center justify-center rounded text-slate-500 transition-colors hover:bg-slate-800/60 hover:text-slate-300"
                >
                  <span className={`text-xs transition-transform duration-200 ${isOpen ? "rotate-90" : ""}`}>▸</span>
                </button>
                <Link
                  href={{
                    pathname: issuePath(websiteId, parent.rule_id),
                    query: { title: parent.title, severity: parent.severity },
                  }}
                  className="flex min-w-0 flex-1 items-center justify-between gap-3 rounded-md px-2 py-1.5 transition-colors hover:bg-slate-800/60"
                  title={`View all ${formatNumber(parent.page_count)} pages affected by "${parent.title}"`}
                >
                  <span className="flex min-w-0 items-center gap-2">
                    <SeverityBadge severity={parent.severity} />
                    <span className="truncate text-sm text-slate-300">{parent.title}</span>
                  </span>
                  <span className="tnum shrink-0 text-sm text-sky-400">{formatNumber(parent.page_count)} pages</span>
                </Link>
              </div>

              {isOpen && (
                <ul className="ml-7 mb-2 mt-1 space-y-0.5 border-l border-slate-800 pl-3">
                  {parent.subtypes.map((subtype) => (
                    <li key={subtype.key}>
                      <Link
                        href={{
                          pathname: issuePath(websiteId, parent.rule_id),
                          query: {
                            title: parent.title,
                            severity: subtype.severity,
                            subtype: subtype.key,
                            subtype_label: subtype.label,
                          },
                        }}
                        className="flex items-center justify-between gap-3 rounded-md px-2 py-1 transition-colors hover:bg-slate-800/60"
                        title={subtype.description}
                      >
                        <span className="flex min-w-0 items-start gap-2">
                          <span className="mt-0.5 shrink-0">
                            <SeverityBadge severity={subtype.severity} />
                          </span>
                          <span className="text-xs leading-snug text-slate-400">{subtype.label}</span>
                        </span>
                        <span className="tnum shrink-0 text-xs text-sky-400">
                          {formatNumber(subtype.page_count)} pages
                        </span>
                      </Link>
                    </li>
                  ))}
                </ul>
              )}
            </li>
          );
        })}
      </ul>
    </div>
  );
}
