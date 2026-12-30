"use client";

/**
 * Affected-URLs drilldown for one issue-wise recommendation.
 *
 * Reuses the dashboard's ``PriorityPagesTable`` scoped by ``issue_key`` — the same query that
 * produced the issue's affected-page count — so the list always has exactly that many URLs, and
 * every row's "View Details" opens the existing page-details screen.
 */

import Link from "next/link";
import { useParams } from "next/navigation";
import { useCallback, useEffect, useState } from "react";

import { AuthGate } from "@/components/AuthGate";
import { GoalChip, SeverityPill, SignalStrip } from "@/components/IssueRecommendations";
import { PriorityPagesTable } from "@/components/PriorityPagesTable";
import { Card, EmptyState, ErrorNote, PageHeader, Spinner } from "@/components/ui";
import { ApiError, api } from "@/lib/api";
import { EFFORT_STYLES } from "@/lib/aiAssistantMeta";
import type { AiIssueRecommendation } from "@/lib/types";

export default function IssueUrlsRoute() {
  return (
    <AuthGate>
      <IssueUrls />
    </AuthGate>
  );
}

function IssueUrls() {
  const params = useParams<{ id: string; issueKey: string }>();
  const websiteId = Number(params.id);
  const issueKey = decodeURIComponent(params.issueKey);

  const [item, setItem] = useState<AiIssueRecommendation | null>(null);
  const [loading, setLoading] = useState(true);
  const [missing, setMissing] = useState(false);
  const [error, setError] = useState("");

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const result = await api.aiAssistant.issue(websiteId, issueKey);
      setItem(result.item);
      setMissing(false);
      setError("");
    } catch (caught) {
      if (caught instanceof ApiError && caught.status === 404) {
        setMissing(true); // resolved by a newer crawl
        setError("");
      } else {
        setError(caught instanceof ApiError ? caught.message : "Could not load this issue.");
      }
    } finally {
      setLoading(false);
    }
  }, [websiteId, issueKey]);

  useEffect(() => {
    void load();
  }, [load]);

  return (
    <>
      <PageHeader
        breadcrumb={[
          { href: "/", label: "Portfolio" },
          { href: `/websites/${websiteId}`, label: "Website" },
          { href: `/websites/${websiteId}/ai-assistant`, label: "AI SEO Assistant" },
        ]}
        title={
          <span className="flex flex-wrap items-center gap-2">
            {item && <SeverityPill severity={item.severity} />}
            <span>{item?.headline ?? "Affected URLs"}</span>
          </span>
        }
        subtitle={item?.explanation ?? "URLs affected by this AI SEO Assistant issue recommendation."}
        actions={
          <Link href={`/websites/${websiteId}/ai-assistant`} className="btn-secondary">
            ← Back to AI Assistant
          </Link>
        }
      />

      {loading && <Spinner label="Loading issue…" />}
      {error && <ErrorNote error={error} onRetry={() => void load()} />}

      {!loading && missing && (
        <EmptyState
          title="This issue no longer has affected pages"
          description="It was probably resolved by a more recent crawl. Go back to the AI Assistant for the current list."
        />
      )}

      {!loading && item && (
        <div className="space-y-6">
          <Card title="Recommendation">
            <div className="space-y-3">
              <div className="flex flex-wrap items-center gap-2 text-xs">
                <span className="inline-flex items-center font-semibold px-2 py-0.5 rounded-full ring-1 bg-slate-800/60 text-slate-300 ring-slate-700">
                  {item.group_label}
                </span>
                <GoalChip goal={item.business_goal} />
                {item.effort && (
                  <span className={`font-medium ${EFFORT_STYLES[item.effort]}`}>{item.effort} effort</span>
                )}
                <span className="text-slate-500">{item.title}</span>
              </div>
              {item.recommended_fix && (
                <div className="rounded-lg bg-sky-500/8 border border-sky-500/15 px-3 py-2">
                  <span className="text-xs font-semibold text-sky-400 uppercase tracking-wide">
                    Recommended fix:{" "}
                  </span>
                  <span className="text-sm text-sky-200">{item.recommended_fix}</span>
                </div>
              )}
              {item.expected_impact && (
                <div className="rounded-lg bg-emerald-500/8 border border-emerald-500/15 px-3 py-2">
                  <span className="text-xs font-semibold text-emerald-500 uppercase tracking-wide">
                    Expected impact:{" "}
                  </span>
                  <span className="text-sm text-emerald-300">{item.expected_impact}</span>
                </div>
              )}
              <SignalStrip item={item} />
            </div>
          </Card>

          <PriorityPagesTable
            websiteId={websiteId}
            issueKey={issueKey}
            showViewDetails
            title={`Affected pages (${item.affected_pages})`}
          />
        </div>
      )}
    </>
  );
}
