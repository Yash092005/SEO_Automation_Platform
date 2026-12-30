"use client";

/**
 * AI SEO Assistant – website-level strategic brief.
 *
 * Aggregates technical SEO, on-page, GSC, GA4, SEMrush, keywords, intent,
 * competitors, schema, and internal-linking data into a single AI-generated brief
 * that prioritises actions by business objective: traffic, leads, rankings,
 * AI citations, CRO, and competitor performance.
 */

import Link from "next/link";
import { useParams } from "next/navigation";
import { useCallback, useEffect, useRef, useState } from "react";

import { AuthGate } from "@/components/AuthGate";
import { IssueRecommendations } from "@/components/IssueRecommendations";
import { Card, EmptyState, ErrorNote, PageHeader, Spinner } from "@/components/ui";
import { ApiError, api } from "@/lib/api";
import { EFFORT_STYLES, IMPACT_STYLES, OBJECTIVE_META } from "@/lib/aiAssistantMeta";
import { formatRelative } from "@/lib/format";
import type { AiBriefPriority, WebsiteAIBrief } from "@/lib/types";

export default function AIAssistantPage() {
  return (
    <AuthGate>
      <AIAssistant />
    </AuthGate>
  );
}

// ── Helpers ──────────────────────────────────────────────────────────────────

function HealthScore({ score }: { score: number }) {
  const pct = Math.round(score);
  const color =
    pct >= 75 ? "#34d399" : pct >= 50 ? "#fbbf24" : pct >= 30 ? "#f97316" : "#f43f5e";
  const r = 52;
  const circ = 2 * Math.PI * r;
  const dash = circ * (pct / 100);

  return (
    <div className="relative flex items-center justify-center w-36 h-36">
      <svg viewBox="0 0 120 120" className="w-full h-full -rotate-90">
        <circle cx="60" cy="60" r={r} fill="none" stroke="#1e293b" strokeWidth="10" />
        <circle
          cx="60"
          cy="60"
          r={r}
          fill="none"
          stroke={color}
          strokeWidth="10"
          strokeDasharray={`${dash} ${circ}`}
          strokeLinecap="round"
          style={{ transition: "stroke-dasharray 1s ease" }}
        />
      </svg>
      <div className="absolute inset-0 flex flex-col items-center justify-center">
        <span className="text-3xl font-black" style={{ color }}>
          {pct}
        </span>
        <span className="text-[10px] font-semibold text-slate-500 uppercase tracking-widest">
          Health
        </span>
      </div>
    </div>
  );
}

function PriorityCard({
  item,
  index,
  websiteId,
  briefId,
}: {
  item: AiBriefPriority;
  index: number;
  websiteId: number;
  briefId: number;
}) {
  const [open, setOpen] = useState(index < 3);
  const meta = OBJECTIVE_META[item.objective] ?? OBJECTIVE_META.traffic;

  return (
    <div
      className={`rounded-xl border border-slate-800 bg-slate-900/60 transition-all duration-200 ${open ? "ring-1 ring-slate-700" : "hover:border-slate-700"}`}
    >
      <button
        type="button"
        onClick={() => setOpen(!open)}
        className="w-full flex items-start gap-3 p-4 text-left"
      >
        {/* Rank badge */}
        <span className="flex-shrink-0 w-7 h-7 rounded-full bg-slate-800 border border-slate-700 text-xs font-black text-slate-400 flex items-center justify-center">
          {item.rank}
        </span>

        {/* Objective + title */}
        <div className="flex-1 min-w-0">
          <div className="flex flex-wrap items-center gap-2 mb-1">
            <span
              className={`inline-flex items-center gap-1 text-xs font-semibold px-2 py-0.5 rounded-full ring-1 ${meta.bg} ${meta.color} ${meta.ring}`}
            >
              {meta.icon} {meta.label}
            </span>
            <span className={`text-xs px-2 py-0.5 rounded-full font-semibold ${IMPACT_STYLES[item.impact]}`}>
              {item.impact}
            </span>
            <span className={`text-xs font-medium ${EFFORT_STYLES[item.effort]}`}>
              {item.effort} effort
            </span>
            {item.pages_affected > 0 &&
              ((item.affected_page_ids?.length ?? 0) > 0 ? (
                <Link
                  href={`/websites/${websiteId}/ai-assistant/priorities/${item.rank}?brief=${briefId}`}
                  onClick={(e) => e.stopPropagation()}
                  className="text-xs font-medium text-sky-400 underline-offset-2 hover:underline"
                  title="View the affected pages"
                >
                  {item.pages_affected} page{item.pages_affected !== 1 ? "s" : ""} →
                </Link>
              ) : (
                <span className="text-xs text-slate-500">
                  {item.pages_affected} page{item.pages_affected !== 1 ? "s" : ""}
                </span>
              ))}
          </div>
          <p className="font-semibold text-slate-200 leading-snug">{item.title}</p>
        </div>

        {/* Chevron */}
        <span
          className={`flex-shrink-0 text-slate-600 transition-transform duration-200 ${open ? "rotate-180" : ""}`}
        >
          ▾
        </span>
      </button>

      {open && (
        <div className="px-4 pb-4 space-y-3 border-t border-slate-800/60 pt-3 ml-10">
          <p className="text-sm text-slate-300 leading-relaxed">{item.description}</p>
          {item.expected_outcome && (
            <div className="rounded-lg bg-emerald-500/8 border border-emerald-500/15 px-3 py-2">
              <span className="text-xs font-semibold text-emerald-500 uppercase tracking-wide">
                Expected outcome:{" "}
              </span>
              <span className="text-xs text-emerald-300">{item.expected_outcome}</span>
            </div>
          )}
        </div>
      )}
    </div>
  );
}

function StrategyTab({
  objectiveKey,
  text,
}: {
  objectiveKey: string;
  text: string | null | undefined;
}) {
  const meta = OBJECTIVE_META[objectiveKey];
  if (!meta || !text) return null;
  return (
    <div className={`rounded-xl border border-slate-800 p-4 ${meta.bg} ring-1 ${meta.ring}`}>
      <p className={`text-xs font-bold uppercase tracking-widest mb-2 ${meta.color}`}>
        {meta.icon} {meta.label} Strategy
      </p>
      <p className="text-sm text-slate-300 leading-relaxed">{text}</p>
    </div>
  );
}

function SectionCard({
  title,
  icon,
  children,
}: {
  title: string;
  icon: string;
  children: React.ReactNode;
}) {
  return (
    <Card
      title={
        <span className="flex items-center gap-2">
          <span>{icon}</span>
          <span>{title}</span>
        </span>
      }
    >
      {children}
    </Card>
  );
}

function QuickWinsList({ items }: { items: string[] }) {
  return (
    <ul className="space-y-2">
      {items.map((win, i) => (
        <li key={i} className="flex items-start gap-2.5 text-sm text-slate-300">
          <span className="flex-shrink-0 w-5 h-5 rounded-full bg-emerald-500/15 border border-emerald-500/25 text-emerald-400 text-[10px] font-black flex items-center justify-center mt-0.5">
            ✓
          </span>
          {win}
        </li>
      ))}
    </ul>
  );
}

function RoadmapSection({
  roadmap,
}: {
  roadmap: { week_1?: string[]; week_2_4?: string[]; month_2_3?: string[] } | null | undefined;
}) {
  if (!roadmap) return null;
  const phases = [
    { key: "week_1", label: "Week 1", color: "text-rose-300", dot: "bg-rose-400" },
    { key: "week_2_4", label: "Weeks 2–4", color: "text-amber-300", dot: "bg-amber-400" },
    { key: "month_2_3", label: "Month 2–3", color: "text-sky-300", dot: "bg-sky-400" },
  ] as const;

  return (
    <div className="grid md:grid-cols-3 gap-4">
      {phases.map(({ key, label, color, dot }) => {
        const items = roadmap[key] ?? [];
        return (
          <div key={key} className="rounded-xl bg-slate-900/60 border border-slate-800 p-4">
            <p className={`text-xs font-bold uppercase tracking-widest mb-3 ${color}`}>{label}</p>
            <ul className="space-y-2">
              {items.length === 0 && (
                <li className="text-xs text-slate-600 italic">No tasks</li>
              )}
              {items.map((task, i) => (
                <li key={i} className="flex items-start gap-2 text-xs text-slate-400">
                  <span className={`flex-shrink-0 w-1.5 h-1.5 rounded-full ${dot} mt-1.5`} />
                  {task}
                </li>
              ))}
            </ul>
          </div>
        );
      })}
    </div>
  );
}

// ── Main component ────────────────────────────────────────────────────────────

function AIAssistant() {
  const params = useParams<{ id: string }>();
  const websiteId = Number(params.id);

  const [brief, setBrief] = useState<WebsiteAIBrief | null>(null);
  const [loading, setLoading] = useState(true);
  const [generating, setGenerating] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [activeObjective, setActiveObjective] = useState<string | null>(null);
  // "goals" is the original goal-wise view and stays the default; "issues" is issue-wise.
  const [view, setView] = useState<"goals" | "issues">("goals");
  const pollRef = useRef<ReturnType<typeof setInterval> | null>(null);

  const stopPoll = () => {
    if (pollRef.current) {
      clearInterval(pollRef.current);
      pollRef.current = null;
    }
  };

  const loadBrief = useCallback(async () => {
    try {
      const data = await api.aiAssistant.getBrief(websiteId);
      setBrief(data);
      setError("");
      // Stop polling if generation is done
      if (data.status !== "pending") stopPoll();
    } catch (caught) {
      if (caught instanceof ApiError && caught.status === 404) {
        setBrief(null); // No brief yet – show empty state
      } else {
        setError(caught instanceof ApiError ? caught.message : "Could not load AI brief.");
      }
    } finally {
      setLoading(false);
    }
  }, [websiteId]);

  useEffect(() => {
    void loadBrief();
    return stopPoll;
  }, [loadBrief]);

  const generate = async (force = false) => {
    setGenerating(true);
    setError("");
    setNotice("");
    try {
      // Kick off async generation (backend queues it)
      await api.aiAssistant.generate(websiteId, { force, wait: false });
      setNotice("Analysis started — this takes 15–45 seconds. The page will update automatically.");
      // Start polling every 3s
      stopPoll();
      pollRef.current = setInterval(() => void loadBrief(), 3000);
    } catch (caught) {
      setError(caught instanceof ApiError ? caught.message : "Generation failed.");
    } finally {
      setGenerating(false);
    }
  };

  const payload = brief?.payload;
  const priorities = payload?.top_priorities ?? [];
  const strategies = payload?.objective_strategies ?? {};
  const objectiveKeys = Object.keys(OBJECTIVE_META);

  const filteredPriorities = activeObjective
    ? priorities.filter((p) => p.objective === activeObjective)
    : priorities;

  return (
    <>
      <PageHeader
        breadcrumb={[
          { href: "/", label: "Portfolio" },
          { href: `/websites/${websiteId}`, label: "Website" },
        ]}
        title="AI SEO Assistant"
        subtitle="Website-level strategic brief — data-grounded priorities across all SEO dimensions."
        actions={
          <div className="flex items-center gap-2">
            <Link href={`/websites/${websiteId}`} className="btn-secondary">
              ← Overview
            </Link>
            {brief?.status === "completed" && (
              <button
                type="button"
                onClick={() => void generate(true)}
                disabled={generating}
                className="btn-secondary text-xs"
              >
                {generating ? "Refreshing…" : "↻ Refresh"}
              </button>
            )}
            {(!brief || brief.status === "failed") && (
              <button
                type="button"
                onClick={() => void generate(false)}
                disabled={generating}
                className="btn-primary"
              >
                {generating ? "Starting…" : "✦ Generate Brief"}
              </button>
            )}
          </div>
        }
      />

      {/* Notices */}
      {error && (
        <div className="mb-4">
          <ErrorNote error={error} />
        </div>
      )}
      {notice && (
        <div className="mb-4 rounded-lg border border-sky-500/25 bg-sky-500/8 px-4 py-3 text-sm text-sky-200">
          {notice}
        </div>
      )}

      {/* Loading */}
      {loading && (
        <div className="py-20">
          <Spinner label="Loading AI brief…" />
        </div>
      )}

      {/* Pending generation */}
      {!loading && brief?.status === "pending" && (
        <div className="py-20 flex flex-col items-center gap-4 text-center">
          <div className="relative w-16 h-16">
            <div className="absolute inset-0 rounded-full border-2 border-violet-500/20 animate-ping" />
            <div className="w-16 h-16 rounded-full bg-violet-500/10 border border-violet-500/30 flex items-center justify-center text-2xl">
              🤖
            </div>
          </div>
          <p className="text-slate-300 font-medium">AI is analysing your website…</p>
          <p className="text-sm text-slate-500 max-w-xs">
            Aggregating GSC, GA4, SEMrush, keyword, competitor and SEO data. Usually takes 15–45 seconds.
          </p>
        </div>
      )}

      {/* Failed */}
      {!loading && brief?.status === "failed" && (
        <div className="mb-6 rounded-xl border border-rose-500/25 bg-rose-500/8 p-5">
          <p className="font-semibold text-rose-300 mb-1">Brief generation failed</p>
          <p className="text-sm text-slate-400">{brief.error ?? "Unknown error."}</p>
          <button
            type="button"
            onClick={() => void generate(true)}
            disabled={generating}
            className="mt-3 btn-primary text-sm"
          >
            Retry
          </button>
        </div>
      )}

      {/* Empty state – no brief yet */}
      {!loading && !brief && !generating && (
        <div className="rounded-2xl border border-slate-800 bg-gradient-to-br from-slate-900 via-slate-900 to-violet-950/20 p-10 text-center">
          <div className="mx-auto mb-5 w-16 h-16 rounded-2xl bg-violet-500/10 border border-violet-500/20 flex items-center justify-center text-3xl">
            ✦
          </div>
          <h3 className="text-xl font-bold text-slate-200 mb-2">No AI brief yet</h3>
          <p className="text-sm text-slate-400 max-w-md mx-auto mb-6">
            Generate your first AI SEO Assistant brief. The AI will analyse all available data —
            technical SEO, traffic, keywords, competitors, schema, intent, and more — and
            produce a prioritised strategic action plan.
          </p>
          <button
            type="button"
            onClick={() => void generate(false)}
            disabled={generating}
            className="btn-primary px-6 py-2.5 text-base font-semibold"
          >
            {generating ? "Starting analysis…" : "✦ Generate AI Brief"}
          </button>
          <p className="mt-4 text-xs text-slate-600">Takes 15–45 seconds • Uses your configured LLM provider</p>
        </div>
      )}

      {/* Brief content */}
      {!loading && brief?.status === "completed" && payload && (
        <div className="space-y-6">
          {/* ── Header stats row ── */}
          <div className="rounded-2xl border border-slate-800 bg-gradient-to-br from-slate-900 to-slate-900/80 p-6">
            <div className="flex flex-col md:flex-row gap-6 items-start">
              {/* Health score dial */}
              {payload.overall_health_score != null && (
                <div className="flex-shrink-0">
                  <HealthScore score={payload.overall_health_score} />
                </div>
              )}

              {/* Executive summary */}
              <div className="flex-1 min-w-0">
                <div className="flex flex-wrap items-center gap-2 mb-3">
                  <span className="text-xs font-semibold px-2 py-0.5 rounded-full bg-violet-500/15 text-violet-300 ring-1 ring-violet-500/25">
                    {brief.provider} · {brief.model}
                  </span>
                  {brief.critical_priority_count > 0 && (
                    <span className="text-xs font-semibold px-2 py-0.5 rounded-full bg-rose-500/15 text-rose-300 ring-1 ring-rose-500/25">
                      {brief.critical_priority_count} critical
                    </span>
                  )}
                  {brief.high_priority_count > 0 && (
                    <span className="text-xs font-semibold px-2 py-0.5 rounded-full bg-orange-500/15 text-orange-300 ring-1 ring-orange-500/25">
                      {brief.high_priority_count} high
                    </span>
                  )}
                  {brief.generated_at && (
                    <span className="text-xs text-slate-600">
                      Generated {formatRelative(brief.generated_at)}
                    </span>
                  )}
                </div>
                <p className="text-slate-200 leading-relaxed text-sm">
                  {payload.executive_summary ?? brief.executive_summary}
                </p>
              </div>
            </div>
          </div>

          {/* ── View toggle: goal-wise (original) / issue-wise ── */}
          <div className="flex flex-wrap gap-2" role="tablist" aria-label="Recommendation view">
            {(
              [
                ["goals", "By business goal"],
                ["issues", "By issue"],
              ] as const
            ).map(([key, label]) => (
              <button
                key={key}
                type="button"
                role="tab"
                aria-selected={view === key}
                onClick={() => setView(key)}
                className={`text-xs px-3 py-1.5 rounded-full font-semibold transition-all ${
                  view === key
                    ? "bg-slate-700 text-slate-200 ring-1 ring-slate-600"
                    : "bg-slate-900/60 text-slate-500 border border-slate-800 hover:border-slate-700"
                }`}
              >
                {label}
              </button>
            ))}
          </div>

          {view === "issues" && <IssueRecommendations websiteId={websiteId} canRun />}

          {view === "goals" && (
            <>
            {/* ── Objective filter tabs ── */}
            <div className="flex flex-wrap gap-2">
              <button
                type="button"
                onClick={() => setActiveObjective(null)}
                className={`text-xs px-3 py-1.5 rounded-full font-semibold transition-all ${
                  activeObjective === null
                    ? "bg-slate-700 text-slate-200 ring-1 ring-slate-600"
                    : "bg-slate-900/60 text-slate-500 border border-slate-800 hover:border-slate-700"
                }`}
              >
                All priorities ({priorities.length})
              </button>
              {objectiveKeys.map((key) => {
                const meta = OBJECTIVE_META[key];
                const count = priorities.filter((p) => p.objective === key).length;
                if (count === 0) return null;
                return (
                  <button
                    key={key}
                    type="button"
                    onClick={() => setActiveObjective(activeObjective === key ? null : key)}
                    className={`text-xs px-3 py-1.5 rounded-full font-semibold transition-all ring-1 ${
                      activeObjective === key
                        ? `${meta.bg} ${meta.color} ${meta.ring}`
                        : "bg-slate-900/60 text-slate-500 ring-slate-800 hover:ring-slate-700"
                    }`}
                  >
                    {meta.icon} {meta.label} ({count})
                  </button>
                );
              })}
            </div>

            {/* ── Top priorities list ── */}
            {filteredPriorities.length > 0 ? (
              <SectionCard title="Prioritised Actions" icon="🎯">
                <div className="space-y-3">
                  {filteredPriorities.map((item, i) => (
                    <PriorityCard
                      key={item.rank}
                      item={item}
                      index={i}
                      websiteId={websiteId}
                      briefId={brief.id}
                    />
                  ))}
                </div>
              </SectionCard>
            ) : (
              <EmptyState
                title="No priorities match this filter"
                description="Select a different objective or view all priorities."
              />
            )}
            </>
          )}

          {/* ── Objective strategies ── */}
          {Object.values(strategies).some(Boolean) && (
            <SectionCard title="Per-Objective Strategies" icon="🗺️">
              <div className="grid md:grid-cols-2 gap-3">
                {objectiveKeys.map((key) => (
                  <StrategyTab
                    key={key}
                    objectiveKey={key}
                    text={(strategies as Record<string, string | null>)[key]}
                  />
                ))}
              </div>
            </SectionCard>
          )}

          {/* ── Quick wins ── */}
          {(payload.quick_wins?.length ?? 0) > 0 && (
            <SectionCard title="Quick Wins" icon="⚡">
              <QuickWinsList items={payload.quick_wins!} />
            </SectionCard>
          )}

          {/* ── 2-column detail sections ── */}
          <div className="grid md:grid-cols-2 gap-6">
            {payload.technical_seo_brief && (
              <SectionCard title="Technical SEO" icon="🔧">
                <p className="text-sm text-slate-300 leading-relaxed">{payload.technical_seo_brief}</p>
              </SectionCard>
            )}
            {payload.keyword_brief && (
              <SectionCard title="Keywords & Rankings" icon="🔑">
                <p className="text-sm text-slate-300 leading-relaxed">{payload.keyword_brief}</p>
              </SectionCard>
            )}
            {payload.schema_assessment && (
              <SectionCard title="Schema & AI Citations" icon="🤖">
                <p className="text-sm text-slate-300 leading-relaxed">{payload.schema_assessment}</p>
              </SectionCard>
            )}
            {payload.internal_linking_brief && (
              <SectionCard title="Internal Linking" icon="🕸️">
                <p className="text-sm text-slate-300 leading-relaxed">{payload.internal_linking_brief}</p>
              </SectionCard>
            )}
            {payload.competitor_brief && (
              <SectionCard title="Competitor Gaps" icon="🔥">
                <p className="text-sm text-slate-300 leading-relaxed">{payload.competitor_brief}</p>
              </SectionCard>
            )}
            {(payload.content_opportunities?.length ?? 0) > 0 && (
              <SectionCard title="Content Opportunities" icon="📝">
                <ul className="space-y-2">
                  {payload.content_opportunities!.map((opp, i) => (
                    <li key={i} className="flex items-start gap-2 text-sm text-slate-300">
                      <span className="flex-shrink-0 text-violet-400 mt-0.5">◆</span>
                      {opp}
                    </li>
                  ))}
                </ul>
              </SectionCard>
            )}
          </div>

          {/* ── Implementation roadmap ── */}
          {payload.implementation_roadmap && (
            <SectionCard title="Implementation Roadmap" icon="📅">
              <RoadmapSection roadmap={payload.implementation_roadmap} />
            </SectionCard>
          )}

          {/* ── Metadata footer ── */}
          <div className="rounded-xl border border-slate-800/60 bg-slate-900/40 px-4 py-3 flex flex-wrap gap-4 text-xs text-slate-600">
            <span>ID #{brief.id}</span>
            {brief.prompt_tokens && <span>{brief.prompt_tokens.toLocaleString()} prompt tokens</span>}
            {brief.completion_tokens && (
              <span>{brief.completion_tokens.toLocaleString()} completion tokens</span>
            )}
            {brief.latency_ms && <span>{(brief.latency_ms / 1000).toFixed(1)}s latency</span>}
            <button
              type="button"
              onClick={() => void generate(true)}
              disabled={generating}
              className="ml-auto text-slate-600 hover:text-sky-400 transition-colors"
            >
              Regenerate brief →
            </button>
          </div>
        </div>
      )}
    </>
  );
}
