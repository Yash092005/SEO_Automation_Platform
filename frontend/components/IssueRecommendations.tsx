"use client";

/**
 * Issue-wise recommendations for the AI SEO Assistant.
 *
 * Complements the goal-wise priorities: one card per concrete problem (missing/duplicate metadata,
 * H1s, broken links, orphan pages, schema, indexability, content, CRO), each with its real
 * affected-URL count, severity, explanation, fix, business goal and expected impact. The title and
 * the URL count open the filtered affected-URL list, whose rows link to the existing page detail.
 *
 * Counts and severities are live from the audit; the ranking and prose come from the last AI
 * prioritisation run (or the rule engine's own text when none has run) — the API says which.
 */

import Link from "next/link";
import { useCallback, useEffect, useRef, useState } from "react";

import { Card, EmptyState, ErrorNote, Spinner } from "@/components/ui";
import { ApiError, api } from "@/lib/api";
import { EFFORT_STYLES, IMPACT_STYLES, OBJECTIVE_META } from "@/lib/aiAssistantMeta";
import { formatNumber, formatRelative } from "@/lib/format";
import type { AiIssueRecommendation, AiIssueRecommendationsResponse } from "@/lib/types";

const POLL_MS = 3000;
const POLL_MAX_MS = 3 * 60 * 1000;

export function issueHref(websiteId: number, key: string): string {
  return `/websites/${websiteId}/ai-assistant/issues/${encodeURIComponent(key)}`;
}

export function GoalChip({ goal }: { goal: AiIssueRecommendation["business_goal"] }) {
  const meta = OBJECTIVE_META[goal] ?? OBJECTIVE_META.traffic;
  return (
    <span
      className={`inline-flex items-center gap-1 text-xs font-semibold px-2 py-0.5 rounded-full ring-1 ${meta.bg} ${meta.color} ${meta.ring}`}
    >
      {meta.icon} {meta.label}
    </span>
  );
}

export function SeverityPill({ severity }: { severity: string }) {
  const key = severity.toLowerCase();
  return (
    <span className={`text-xs px-2 py-0.5 rounded-full font-semibold ${IMPACT_STYLES[key] ?? IMPACT_STYLES.low}`}>
      {key}
    </span>
  );
}

/** Real totals over the affected pages. A source with no data is absent, so it is simply not shown. */
export function SignalStrip({ item }: { item: AiIssueRecommendation }) {
  const s = item.signals;
  const cells: { label: string; value: string }[] = [];
  if (s.clicks !== undefined) cells.push({ label: "Clicks", value: formatNumber(s.clicks) });
  if (s.impressions !== undefined) cells.push({ label: "Impressions", value: formatNumber(s.impressions) });
  if (s.avg_position != null) cells.push({ label: "Avg. position", value: s.avg_position.toFixed(1) });
  if (s.sessions !== undefined) cells.push({ label: "Sessions", value: formatNumber(s.sessions) });
  if (s.conversions !== undefined) cells.push({ label: "Conversions", value: formatNumber(s.conversions) });
  if (s.opportunity_volume) cells.push({ label: "Keyword opportunity", value: formatNumber(s.opportunity_volume) });
  if (item.share_of_pages_pct != null) cells.push({ label: "Of site pages", value: `${item.share_of_pages_pct}%` });
  if (cells.length === 0) return null;
  return (
    <div className="flex flex-wrap gap-x-5 gap-y-1 text-xs text-slate-500">
      {cells.map((c) => (
        <span key={c.label}>
          {c.label} <span className="font-semibold text-slate-300">{c.value}</span>
        </span>
      ))}
    </div>
  );
}

function IssueCard({
  item,
  websiteId,
  defaultOpen,
}: {
  item: AiIssueRecommendation;
  websiteId: number;
  defaultOpen: boolean;
}) {
  const [open, setOpen] = useState(defaultOpen);
  const href = issueHref(websiteId, item.key);

  return (
    <div
      className={`rounded-xl border border-slate-800 bg-slate-900/60 transition-all duration-200 ${open ? "ring-1 ring-slate-700" : "hover:border-slate-700"}`}
    >
      <div
        role="button"
        tabIndex={0}
        onClick={() => setOpen(!open)}
        onKeyDown={(e) => {
          if (e.key === "Enter" || e.key === " ") {
            e.preventDefault();
            setOpen(!open);
          }
        }}
        className="w-full flex items-start gap-3 p-4 text-left cursor-pointer"
      >
        <span className="flex-shrink-0 w-7 h-7 rounded-full bg-slate-800 border border-slate-700 text-xs font-black text-slate-400 flex items-center justify-center">
          {item.priority_rank}
        </span>

        <div className="flex-1 min-w-0">
          <div className="flex flex-wrap items-center gap-2 mb-1">
            <span className="inline-flex items-center text-xs font-semibold px-2 py-0.5 rounded-full ring-1 bg-slate-800/60 text-slate-300 ring-slate-700">
              {item.group_label}
            </span>
            <SeverityPill severity={item.severity} />
            <GoalChip goal={item.business_goal} />
            {item.effort && (
              <span className={`text-xs font-medium ${EFFORT_STYLES[item.effort]}`}>{item.effort} effort</span>
            )}
            <Link
              href={href}
              onClick={(e) => e.stopPropagation()}
              className="text-xs font-medium text-sky-400 underline-offset-2 hover:underline"
              title="View the affected URLs"
            >
              {formatNumber(item.affected_pages)} page{item.affected_pages !== 1 ? "s" : ""} →
            </Link>
          </div>
          <Link
            href={href}
            onClick={(e) => e.stopPropagation()}
            className="font-semibold text-slate-200 leading-snug hover:text-sky-300 hover:underline underline-offset-2"
          >
            {item.headline}
          </Link>
          {item.headline !== item.title && <p className="text-xs text-slate-600 mt-0.5">{item.title}</p>}
        </div>

        <span
          className={`flex-shrink-0 text-slate-600 transition-transform duration-200 ${open ? "rotate-180" : ""}`}
        >
          ▾
        </span>
      </div>

      {open && (
        <div className="px-4 pb-4 space-y-3 border-t border-slate-800/60 pt-3 ml-10">
          {item.explanation && <p className="text-sm text-slate-300 leading-relaxed">{item.explanation}</p>}

          {item.recommended_fix ? (
            <div className="rounded-lg bg-sky-500/8 border border-sky-500/15 px-3 py-2">
              <span className="text-xs font-semibold text-sky-400 uppercase tracking-wide">Recommended fix: </span>
              <span className="text-xs text-sky-200">{item.recommended_fix}</span>
            </div>
          ) : (
            <p className="text-xs text-slate-500 italic">
              Run AI prioritisation to get a tailored fix for this issue.
            </p>
          )}

          {item.expected_impact && (
            <div className="rounded-lg bg-emerald-500/8 border border-emerald-500/15 px-3 py-2">
              <span className="text-xs font-semibold text-emerald-500 uppercase tracking-wide">
                Expected impact:{" "}
              </span>
              <span className="text-xs text-emerald-300">{item.expected_impact}</span>
            </div>
          )}

          {item.blocked_pages > 0 && (
            <p className="text-xs text-amber-400/90">
              {formatNumber(item.blocked_pages)} of these pages cannot be indexed — resolve their indexability
              issues first.
            </p>
          )}

          <SignalStrip item={item} />

          <div className="flex flex-wrap items-center gap-3 text-xs text-slate-600">
            {item.rationale && <span>{item.rationale}</span>}
            <span className="ml-auto">{item.ai_generated ? "AI-prioritised" : "Rule-engine guidance"}</span>
          </div>
        </div>
      )}
    </div>
  );
}

export function IssueRecommendations({ websiteId, canRun }: { websiteId: number; canRun: boolean }) {
  const [data, setData] = useState<AiIssueRecommendationsResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [running, setRunning] = useState(false);
  const [group, setGroup] = useState<string | null>(null);
  const pollRef = useRef<ReturnType<typeof setInterval> | null>(null);
  const startedRef = useRef(0);

  const stopPoll = () => {
    if (pollRef.current) {
      clearInterval(pollRef.current);
      pollRef.current = null;
    }
  };

  const load = useCallback(async () => {
    try {
      const result = await api.aiAssistant.issues(websiteId);
      setData(result);
      setError("");
      if (result.status !== "pending") {
        stopPoll();
        setRunning(false);
      } else if (Date.now() - startedRef.current > POLL_MAX_MS && startedRef.current > 0) {
        stopPoll();
        setRunning(false);
      }
    } catch (caught) {
      stopPoll();
      setRunning(false);
      setError(caught instanceof ApiError ? caught.message : "Could not load issue recommendations.");
    } finally {
      setLoading(false);
    }
  }, [websiteId]);

  useEffect(() => {
    void load();
    return stopPoll;
  }, [load]);

  // A run kicked off from another tab (or before a reload) is still shown as pending: keep polling.
  useEffect(() => {
    if (data?.status === "pending" && !pollRef.current) {
      startedRef.current = Date.now();
      setRunning(true);
      pollRef.current = setInterval(() => void load(), POLL_MS);
    }
  }, [data?.status, load]);

  const prioritise = async () => {
    setRunning(true);
    setError("");
    try {
      await api.aiAssistant.prioritiseIssues(websiteId);
      startedRef.current = Date.now();
      stopPoll();
      pollRef.current = setInterval(() => void load(), POLL_MS);
      void load();
    } catch (caught) {
      setRunning(false);
      setError(caught instanceof ApiError ? caught.message : "Could not start AI prioritisation.");
    }
  };

  if (loading) return <Spinner label="Loading issue recommendations…" />;
  if (error && !data) return <ErrorNote error={error} onRetry={() => void load()} />;
  if (!data) return null;

  const items = group ? data.items.filter((i) => i.group === group) : data.items;
  const src = data.data_sources;
  const missing = [
    !src.gsc.has_data && "Search Console",
    !src.ga4.has_data && "GA4",
    !src.semrush.has_data && "SEMrush",
  ].filter(Boolean) as string[];

  return (
    <div className="space-y-4">
      {error && <ErrorNote error={error} />}

      <div className="flex flex-wrap items-center gap-2 text-xs">
        <span
          className={`font-semibold px-2 py-0.5 rounded-full ring-1 ${
            data.ai_prioritized
              ? "bg-violet-500/15 text-violet-300 ring-violet-500/25"
              : "bg-slate-800/60 text-slate-400 ring-slate-700"
          }`}
        >
          {data.ai_prioritized
            ? `AI-prioritised · ${data.provider} · ${data.model}`
            : data.status === "pending"
              ? "AI prioritisation running…"
              : "Ranked by severity, coverage and traffic"}
        </span>
        {data.generated_at && data.ai_prioritized && (
          <span className="text-slate-600">Prioritised {formatRelative(data.generated_at)}</span>
        )}
        {data.ai_prioritized && data.issues_without_ai > 0 && (
          <span className="text-amber-400/90">
            {data.issues_without_ai} issue{data.issues_without_ai !== 1 ? "s" : ""} found since the last run — re-run
            to include {data.issues_without_ai !== 1 ? "them" : "it"}.
          </span>
        )}
        {canRun && (
          <button
            type="button"
            onClick={() => void prioritise()}
            disabled={running}
            className="btn-secondary text-xs ml-auto"
          >
            {running ? "Prioritising…" : data.ai_prioritized ? "↻ Re-prioritise with AI" : "✦ Prioritise with AI"}
          </button>
        )}
      </div>

      {data.status === "failed" && (
        <p className="text-xs text-rose-300/90">
          AI prioritisation failed{data.error ? ` (${data.error})` : ""}. Showing audit-based ordering and the rule
          engine&apos;s guidance.
        </p>
      )}
      {missing.length > 0 && (
        <p className="text-xs text-slate-500">
          No {missing.join(", ")} data for the last {data.window_days} days — ranking uses the audit
          {missing.length < 3 ? " and the connected sources" : " only"}. Connect {missing.length > 1 ? "them" : "it"}{" "}
          to weight issues by real traffic.
        </p>
      )}

      {data.groups.length > 0 && (
        <div className="flex flex-wrap gap-2">
          <button
            type="button"
            onClick={() => setGroup(null)}
            className={`text-xs px-3 py-1.5 rounded-full font-semibold transition-all ${
              group === null
                ? "bg-slate-700 text-slate-200 ring-1 ring-slate-600"
                : "bg-slate-900/60 text-slate-500 border border-slate-800 hover:border-slate-700"
            }`}
          >
            All issues ({data.items.length})
          </button>
          {data.groups.map((g) => (
            <button
              key={g.key}
              type="button"
              onClick={() => setGroup(group === g.key ? null : g.key)}
              className={`text-xs px-3 py-1.5 rounded-full font-semibold transition-all ring-1 ${
                group === g.key
                  ? "bg-slate-700 text-slate-200 ring-slate-600"
                  : "bg-slate-900/60 text-slate-500 ring-slate-800 hover:ring-slate-700"
              }`}
            >
              {g.label} ({g.count})
            </button>
          ))}
        </div>
      )}

      {items.length > 0 ? (
        <Card title="Issue-wise Recommendations">
          <div className="space-y-3">
            {items.map((item, i) => (
              <IssueCard key={item.key} item={item} websiteId={websiteId} defaultOpen={i < 3 && !group} />
            ))}
          </div>
        </Card>
      ) : (
        <EmptyState
          title={data.items.length === 0 ? "No outstanding issues" : "No issues in this area"}
          description={
            data.items.length === 0
              ? "The latest audit found no unresolved issues across the active pages."
              : "Pick a different area or view all issues."
          }
        />
      )}
    </div>
  );
}
