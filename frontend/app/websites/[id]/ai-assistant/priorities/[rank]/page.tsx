"use client";

/**
 * Affected-pages drilldown for one AI SEO Assistant recommendation.
 *
 * Reuses the dashboard's ``PriorityPagesTable`` scoped to the page IDs stored on the brief's
 * priority (``brief`` query param + ``rank`` route param), with a "View Details" action per row
 * that opens the existing page-details screen.
 */

import Link from "next/link";
import { useParams } from "next/navigation";
import { useCallback, useEffect, useState } from "react";

import { AuthGate } from "@/components/AuthGate";
import { PriorityPagesTable } from "@/components/PriorityPagesTable";
import { EmptyState, ErrorNote, PageHeader, Spinner } from "@/components/ui";
import { ApiError, api } from "@/lib/api";
import type { AiBriefPriority, WebsiteAIBrief } from "@/lib/types";

export default function PriorityPagesRoute() {
  return (
    <AuthGate>
      <PriorityPages />
    </AuthGate>
  );
}

function PriorityPages() {
  const params = useParams<{ id: string; rank: string }>();
  const websiteId = Number(params.id);
  const rank = Number(params.rank);

  const [brief, setBrief] = useState<WebsiteAIBrief | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");

  const load = useCallback(async () => {
    setLoading(true);
    try {
      setBrief(await api.aiAssistant.getBrief(websiteId));
      setError("");
    } catch (caught) {
      setError(caught instanceof ApiError ? caught.message : "Could not load the recommendation.");
    } finally {
      setLoading(false);
    }
  }, [websiteId]);

  useEffect(() => {
    void load();
  }, [load]);

  // Always the latest brief, so the page IDs shown match what the AI Assistant page displays.
  const priority: AiBriefPriority | undefined = brief?.payload?.top_priorities?.find(
    (p) => p.rank === rank,
  );

  return (
    <>
      <PageHeader
        breadcrumb={[
          { href: "/", label: "Portfolio" },
          { href: `/websites/${websiteId}`, label: "Website" },
          { href: `/websites/${websiteId}/ai-assistant`, label: "AI SEO Assistant" },
        ]}
        title={priority?.title ?? "Affected pages"}
        subtitle={priority?.description ?? "Pages affected by this AI SEO Assistant recommendation."}
        actions={
          <Link href={`/websites/${websiteId}/ai-assistant`} className="btn-secondary">
            ← Back to AI Assistant
          </Link>
        }
      />

      {loading && <Spinner label="Loading recommendation…" />}
      {error && <ErrorNote error={error} onRetry={() => void load()} />}

      {!loading && !error && !priority && (
        <EmptyState
          title="Recommendation not found"
          description="The brief may have been regenerated. Go back to the AI Assistant and pick it again."
        />
      )}

      {!loading && priority && brief && (
        <PriorityPagesTable
          websiteId={websiteId}
          briefId={brief.id}
          priorityRank={priority.rank}
          showViewDetails
          title={`Affected pages (${priority.pages_affected})`}
        />
      )}
    </>
  );
}
