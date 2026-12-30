/** Shared styling for the AI SEO Assistant (goal-wise priorities and issue-wise recommendations). */

export const OBJECTIVE_META: Record<
  string,
  { label: string; icon: string; color: string; bg: string; ring: string }
> = {
  traffic: {
    label: "Traffic",
    icon: "📈",
    color: "text-sky-300",
    bg: "bg-sky-500/10",
    ring: "ring-sky-500/25",
  },
  leads: {
    label: "Leads",
    icon: "🎯",
    color: "text-emerald-300",
    bg: "bg-emerald-500/10",
    ring: "ring-emerald-500/25",
  },
  rankings: {
    label: "Rankings",
    icon: "🏆",
    color: "text-violet-300",
    bg: "bg-violet-500/10",
    ring: "ring-violet-500/25",
  },
  ai_citations: {
    label: "AI Citations",
    icon: "🤖",
    color: "text-amber-300",
    bg: "bg-amber-500/10",
    ring: "ring-amber-500/25",
  },
  cro: {
    label: "CRO",
    icon: "⚡",
    color: "text-pink-300",
    bg: "bg-pink-500/10",
    ring: "ring-pink-500/25",
  },
  competitors: {
    label: "Competitors",
    icon: "🔥",
    color: "text-orange-300",
    bg: "bg-orange-500/10",
    ring: "ring-orange-500/25",
  },
};

export const IMPACT_STYLES: Record<string, string> = {
  critical: "bg-rose-500/15 text-rose-300 ring-1 ring-rose-500/30",
  high: "bg-orange-500/15 text-orange-300 ring-1 ring-orange-500/30",
  medium: "bg-amber-500/15 text-amber-300 ring-1 ring-amber-500/30",
  low: "bg-slate-500/15 text-slate-400 ring-1 ring-slate-500/25",
};

export const EFFORT_STYLES: Record<string, string> = {
  trivial: "text-emerald-400",
  small: "text-sky-400",
  medium: "text-amber-400",
  large: "text-rose-400",
};
