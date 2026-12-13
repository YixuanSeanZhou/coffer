"use client";

import * as React from "react";
import { usePathname, useRouter } from "next/navigation";
import {
  AlertCircle,
  ArrowRight,
  ArrowUp,
  CalendarRange,
  CheckCircle2,
  ChevronDown,
  ChevronUp,
  Compass,
  Database,
  ExternalLink,
  KeyRound,
  Landmark,
  Loader2,
  RotateCcw,
  ShieldCheck,
  Sparkles,
  Upload,
  Wand2,
  X,
} from "lucide-react";
import { analyticsApi, ApiRequestError, assistantApi } from "@/lib/api";
import { formatDate } from "@/lib/format";
import type {
  AssistantStatusOut,
  ChatMessage,
  CompanionAction,
  PageContext,
  RunEnrichmentResponse,
} from "@/lib/types";
import { cn } from "@/lib/utils";
import { getCurrencyMeta, useCurrency } from "@/components/CurrencyProvider";
import { ConnectBankButton } from "@/components/plaid/ConnectBankButton";
import { Badge } from "@/components/ui/Badge";
import { Button } from "@/components/ui/Button";
import {
  useCompanion,
  type CompanionConversationItem,
} from "./CompanionContext";

// ---------------------------------------------------------------------------
// Route-aware Starter Prompts & Labels
// ---------------------------------------------------------------------------

interface StarterPrompt {
  label: string;
  prompt: string;
  chartFocus?: string;
}

const ROUTE_META: Record<
  string,
  { title: string; subtitle: string; starters: StarterPrompt[] }
> = {
  "/": {
    title: "Overview & Cash Flow",
    subtitle: "Live Sankey flows, savings rate, burn & runway",
    starters: [
      {
        label: "Walk me through my Cash Flow Sankey",
        prompt: "Walk me through my Cash Flow Sankey",
        chartFocus: "sankey",
      },
      {
        label: "How healthy is my savings rate & runway?",
        prompt: "How healthy is my savings rate & runway?",
      },
      {
        label: "Audit my recurring subscriptions",
        prompt: "Audit my recurring subscriptions",
      },
    ],
  },
  "/transactions": {
    title: "Transactions Ledger",
    subtitle: "Merchant spend, unusual charges & category rules",
    starters: [
      {
        label: "Find my largest or unusual expenses",
        prompt: "Find my largest or unusual expenses",
      },
      {
        label: "Audit recurring charges",
        prompt: "Audit recurring charges",
      },
      {
        label: "How do manual category overrides work?",
        prompt: "How do manual category overrides work?",
      },
    ],
  },
  "/accounts": {
    title: "Accounts & Connections",
    subtitle: "Plaid links, balances & sync diagnostics",
    starters: [
      {
        label: "Walk me through connecting another bank",
        prompt: "Walk me through connecting another bank",
      },
      {
        label: "Check my connection & sync health",
        prompt: "Check my connection & sync health",
      },
      {
        label: "How are my bank credentials protected?",
        prompt: "How are my bank credentials protected?",
      },
    ],
  },
  "/net-worth": {
    title: "Net Worth",
    subtitle: "Historical balance sheet, assets & liabilities",
    starters: [
      {
        label: "Explain my Net Worth trend",
        prompt: "Explain my Net Worth trend",
        chartFocus: "net_worth",
      },
      {
        label: "Break down my assets vs. liabilities",
        prompt: "Break down my assets vs. liabilities",
      },
    ],
  },
  "/investments": {
    title: "Investments Portfolio",
    subtitle: "Asset allocation, holdings, unrealized gains & dividends",
    starters: [
      {
        label: "Explain my portfolio allocation & top holdings",
        prompt: "Explain my portfolio allocation & top holdings",
        chartFocus: "portfolio",
      },
      {
        label: "Summarize my dividend & interest income",
        prompt: "Summarize my dividend & interest income",
      },
      {
        label: "How does my 401(k) compare to my IRA?",
        prompt: "How does my 401(k) compare to my IRA?",
      },
    ],
  },
  "/imports": {
    title: "CSV Statement Import",
    subtitle: "Bank export walkthroughs, duplicate detection & offline accounts",
    starters: [
      {
        label: "Walk me through exporting my Apple Card CSV",
        prompt: "Walk me through exporting my Apple Card CSV",
      },
      {
        label: "How do I export a Fidelity statement CSV?",
        prompt: "How do I export a Fidelity statement CSV?",
      },
      {
        label: "How does CSV duplicate detection work?",
        prompt: "How does CSV duplicate detection work?",
      },
    ],
  },
};

const DEFAULT_STARTERS: StarterPrompt[] = [
  {
    label: "Walk me through my Cash Flow Sankey",
    prompt: "Walk me through my Cash Flow Sankey",
  },
  {
    label: "How healthy is my savings rate & runway?",
    prompt: "How healthy is my savings rate & runway?",
  },
  {
    label: "Audit my recurring subscriptions",
    prompt: "Audit my recurring subscriptions",
  },
];

function getRouteMeta(pathname: string) {
  const ledgerMatch = pathname.match(/^\/ledgers\/([^/]+)/i);
  if (ledgerMatch) {
    let rawCode = ledgerMatch[1];
    try {
      rawCode = decodeURIComponent(rawCode);
    } catch {
      // keep raw
    }
    const meta = getCurrencyMeta(rawCode);
    return {
      title: `${meta.flag} ${meta.code} Ledger`,
      subtitle: `Live ${meta.name} cash flow, Sankey & runway`,
      starters: [
        {
          label: `Walk me through my ${meta.code} Cash Flow Sankey`,
          prompt: `Walk me through my ${meta.code} Cash Flow Sankey`,
          chartFocus: "sankey",
        },
        {
          label: `How healthy is my ${meta.code} savings rate & runway?`,
          prompt: `How healthy is my ${meta.code} savings rate & runway?`,
        },
        {
          label: `Audit my ${meta.code} recurring subscriptions`,
          prompt: `Audit my ${meta.code} recurring subscriptions`,
        },
      ],
    };
  }
  if (ROUTE_META[pathname]) return ROUTE_META[pathname];
  const matchedKey = Object.keys(ROUTE_META).find(
    (k) => k !== "/" && pathname.startsWith(k)
  );
  if (matchedKey) return ROUTE_META[matchedKey];
  return {
    title: "Coffer",
    subtitle: "Live household analytics",
    starters: DEFAULT_STARTERS,
  };
}

const CHART_FOCUS_LABELS: Record<string, string> = {
  sankey: "Cash Flow Sankey",
  cash_flow_trend: "Monthly Cash Flow Trend",
  category_breakdown: "Category Breakdown",
  net_worth: "Net Worth Trend",
  portfolio: "Portfolio Allocation",
};

function formatChartFocusLabel(focus: string): string {
  if (CHART_FOCUS_LABELS[focus]) return CHART_FOCUS_LABELS[focus];
  return focus
    .replace(/[_-]+/g, " ")
    .replace(/\b\w/g, (char) => char.toUpperCase());
}

// ---------------------------------------------------------------------------
// Live Tool Pill Formatting
// ---------------------------------------------------------------------------

const TOOL_LABELS: Record<string, string> = {
  get_cash_flow: "Cash Flow",
  get_cash_flow_analytics: "Cash Flow",
  cash_flow: "Cash Flow",
  get_cash_flow_summary: "Cash Flow",
  get_accounts: "Accounts & Net Worth",
  get_accounts_summary: "Accounts & Net Worth",
  get_accounts_and_net_worth: "Accounts & Net Worth",
  get_net_worth: "Accounts & Net Worth",
  get_net_worth_analytics: "Accounts & Net Worth",
  accounts_net_worth: "Accounts & Net Worth",
  net_worth: "Accounts & Net Worth",
  query_transactions: "Transactions",
  search_transactions: "Transactions",
  get_transactions: "Transactions",
  list_transactions: "Transactions",
  transactions: "Transactions",
  get_onboarding_status: "Onboarding Status",
  get_connection_status: "Onboarding Status",
  get_connection_health: "Onboarding Status",
  get_institutions: "Onboarding Status",
  onboarding_status: "Onboarding Status",
  audit_recurring_charges: "Recurring Audit",
  audit_recurring_subscriptions: "Recurring Audit",
  detect_recurring: "Recurring Audit",
  get_recurring_charges: "Recurring Audit",
  recurring_audit: "Recurring Audit",
  get_categories: "Categories",
  get_csv_export_guide: "CSV Export Guide",
  get_investment_portfolio: "Investment Portfolio",
  get_investment_transactions: "Investment Activity",
};

function formatToolPillLabel(rawTool: string): string {
  const normalized = rawTool.trim().toLowerCase();
  if (TOOL_LABELS[normalized]) return TOOL_LABELS[normalized];
  return rawTool
    .replace(/^get_/, "")
    .replace(/[_-]+/g, " ")
    .replace(/\b\w/g, (c) => c.toUpperCase());
}

// ---------------------------------------------------------------------------
// Lightweight Zero-Dependency Markdown Renderer (Safe React Nodes)
// ---------------------------------------------------------------------------

function renderInlineMarkdown(text: string): React.ReactNode[] {
  // Matches: `code`, **bold**, or *italic*
  const tokenRegex = /(`[^`]+`|\*\*[^*]+\*\*|\*[^*\n]+\*)/g;
  const parts = text.split(tokenRegex);

  return parts.map((part, idx) => {
    if (!part) return null;
    if (part.startsWith("`") && part.endsWith("`") && part.length >= 2) {
      return (
        <code
          key={idx}
          className="rounded bg-slate-800/95 px-1.5 py-0.5 font-mono text-[12px] text-emerald-300 ring-1 ring-slate-700/60"
        >
          {part.slice(1, -1)}
        </code>
      );
    }
    if (part.startsWith("**") && part.endsWith("**") && part.length >= 4) {
      return (
        <strong key={idx} className="font-semibold text-white">
          {part.slice(2, -2)}
        </strong>
      );
    }
    if (part.startsWith("*") && part.endsWith("*") && part.length >= 2) {
      return (
        <em key={idx} className="italic text-slate-200">
          {part.slice(1, -1)}
        </em>
      );
    }
    return <React.Fragment key={idx}>{part}</React.Fragment>;
  });
}

function MarkdownMessage({ content }: { content: string }) {
  const lines = content.replace(/\r\n/g, "\n").split("\n");
  const blocks: React.ReactNode[] = [];
  let i = 0;

  while (i < lines.length) {
    const rawLine = lines[i];
    const trimmed = rawLine.trim();

    if (!trimmed) {
      i += 1;
      continue;
    }

    // Headings (#, ##, ###)
    const headingMatch = trimmed.match(/^(#{1,3})\s+(.+)$/);
    if (headingMatch) {
      const level = headingMatch[1].length;
      const headingText = headingMatch[2];
      blocks.push(
        <p
          key={`h-${i}`}
          className={cn(
            "font-semibold tracking-tight text-white",
            level === 1
              ? "mt-3 text-sm first:mt-0"
              : level === 2
              ? "mt-2.5 text-[13px] text-emerald-300 first:mt-0"
              : "mt-2 text-xs uppercase tracking-wider text-slate-300 first:mt-0"
          )}
        >
          {renderInlineMarkdown(headingText)}
        </p>
      );
      i += 1;
      continue;
    }

    // Unordered list (-, *, •)
    if (/^[-*•]\s+/.test(trimmed)) {
      const listItems: string[] = [];
      const startIdx = i;
      while (i < lines.length && /^[-*•]\s+/.test(lines[i].trim())) {
        listItems.push(lines[i].trim().replace(/^[-*•]\s+/, ""));
        i += 1;
      }
      blocks.push(
        <ul
          key={`ul-${startIdx}`}
          className="my-1.5 space-y-1.5 pl-4 text-[13px] leading-relaxed text-slate-200 list-disc marker:text-emerald-400/80"
        >
          {listItems.map((item, idx) => (
            <li key={idx} className="pl-0.5">
              {renderInlineMarkdown(item)}
            </li>
          ))}
        </ul>
      );
      continue;
    }

    // Numbered list (1., 2., ...)
    if (/^\d+\.\s+/.test(trimmed)) {
      const listItems: string[] = [];
      const startIdx = i;
      while (i < lines.length && /^\d+\.\s+/.test(lines[i].trim())) {
        listItems.push(lines[i].trim().replace(/^\d+\.\s+/, ""));
        i += 1;
      }
      blocks.push(
        <ol
          key={`ol-${startIdx}`}
          className="my-1.5 space-y-1.5 pl-4 text-[13px] leading-relaxed text-slate-200 list-decimal marker:font-mono marker:text-xs marker:text-emerald-400/80"
        >
          {listItems.map((item, idx) => (
            <li key={idx} className="pl-0.5">
              {renderInlineMarkdown(item)}
            </li>
          ))}
        </ol>
      );
      continue;
    }

    // Paragraph (coalesce consecutive plain lines)
    const paraLines: string[] = [];
    const startIdx = i;
    while (
      i < lines.length &&
      lines[i].trim() !== "" &&
      !/^(#{1,3})\s+/.test(lines[i].trim()) &&
      !/^[-*•]\s+/.test(lines[i].trim()) &&
      !/^\d+\.\s+/.test(lines[i].trim())
    ) {
      paraLines.push(lines[i].trim());
      i += 1;
    }
    blocks.push(
      <p
        key={`p-${startIdx}`}
        className="text-[13px] leading-relaxed text-slate-200"
      >
        {renderInlineMarkdown(paraLines.join(" "))}
      </p>
    );
  }

  return <div className="space-y-2 tabular-nums">{blocks}</div>;
}

// ---------------------------------------------------------------------------
// Interactive Coffer AI Action Card
// ---------------------------------------------------------------------------

interface CompanionActionCardProps {
  action: CompanionAction;
  onDataRefresh?: () => void;
}

function CompanionActionCard({
  action,
  onDataRefresh,
}: CompanionActionCardProps) {
  const router = useRouter();
  const [isRunningEnrichment, setIsRunningEnrichment] = React.useState(false);
  const [enrichmentResult, setEnrichmentResult] =
    React.useState<RunEnrichmentResponse | null>(null);
  const [enrichmentError, setEnrichmentError] = React.useState<string | null>(
    null
  );

  if (action.type === "OPEN_PLAID_LINK") {
    const resolvedFlow = action.flow_type ?? "banking";
    return (
      <div className="rounded-xl border border-emerald-500/25 bg-gradient-to-br from-slate-900/95 to-emerald-950/30 p-3 shadow-sm">
        <div className="mb-2.5 flex items-center gap-2 text-xs text-slate-300">
          <div className="flex h-6 w-6 shrink-0 items-center justify-center rounded-lg bg-emerald-500/15 text-emerald-400">
            <Landmark className="h-3.5 w-3.5" />
          </div>
          <div className="min-w-0">
            <p className="truncate font-medium text-slate-100">
              {resolvedFlow === "investments"
                ? "Connect Brokerage & Investments"
                : "Connect Bank or Credit Card"}
            </p>
            <p className="text-[11px] text-slate-400">
              Launch Plaid Link or Mock Sandbox directly
            </p>
          </div>
        </div>
        <ConnectBankButton
          flowType={resolvedFlow}
          label={
            action.label ||
            (resolvedFlow === "investments"
              ? "Connect Brokerage"
              : "Connect Bank")
          }
          size="sm"
          variant="primary"
          className="w-full justify-center"
          onSyncComplete={onDataRefresh}
        />
      </div>
    );
  }

  if (action.type === "OPEN_CSV_IMPORT") {
    const presetSlug = action.preset || "apple_card";
    const targetHref = `/imports?preset=${encodeURIComponent(presetSlug)}`;
    return (
      <button
        type="button"
        onClick={() => router.push(targetHref)}
        className="group flex w-full items-center justify-between gap-3 rounded-xl border border-amber-500/30 bg-gradient-to-br from-slate-900/95 to-amber-950/25 px-3.5 py-2.5 text-left transition-all hover:border-amber-400/50 hover:bg-slate-800/80"
      >
        <div className="flex min-w-0 items-center gap-2.5">
          <div className="flex h-7 w-7 shrink-0 items-center justify-center rounded-lg bg-amber-500/15 text-amber-400">
            <Upload className="h-3.5 w-3.5" />
          </div>
          <div className="min-w-0">
            <p className="truncate text-xs font-semibold text-slate-100 group-hover:text-white">
              {action.label || "Open CSV Statement Importer"}
            </p>
            <p className="truncate font-mono text-[10px] text-amber-300/80">
              Preset: {presetSlug.replace(/_/g, " ")}
            </p>
          </div>
        </div>
        <ArrowRight className="h-4 w-4 shrink-0 text-slate-500 transition-transform group-hover:translate-x-0.5 group-hover:text-amber-400" />
      </button>
    );
  }

  if (action.type === "NAVIGATE") {
    const targetHref = action.href || "/";
    return (
      <button
        type="button"
        onClick={() => router.push(targetHref)}
        className="group flex w-full items-center justify-between gap-3 rounded-xl border border-slate-800/90 bg-slate-900/90 px-3.5 py-2.5 text-left transition-all hover:border-emerald-500/40 hover:bg-slate-800/80"
      >
        <div className="flex min-w-0 items-center gap-2.5">
          <div className="flex h-7 w-7 shrink-0 items-center justify-center rounded-lg bg-sky-500/15 text-sky-400">
            <Compass className="h-3.5 w-3.5" />
          </div>
          <div className="min-w-0">
            <p className="truncate text-xs font-semibold text-slate-100 group-hover:text-white">
              {action.label}
            </p>
            <p className="truncate font-mono text-[10px] text-slate-500">
              {targetHref}
            </p>
          </div>
        </div>
        <ArrowRight className="h-4 w-4 shrink-0 text-slate-500 transition-transform group-hover:translate-x-0.5 group-hover:text-emerald-400" />
      </button>
    );
  }

  // RUN_ENRICHMENT
  const handleRunEnrichment = async () => {
    setIsRunningEnrichment(true);
    setEnrichmentError(null);
    try {
      const result = await analyticsApi.runEnrichment();
      setEnrichmentResult(result);
      onDataRefresh?.();
    } catch (err) {
      setEnrichmentError(
        err instanceof ApiRequestError
          ? err.detail
          : "Failed to run enrichment pipeline."
      );
    } finally {
      setIsRunningEnrichment(false);
    }
  };

  return (
    <div className="rounded-xl border border-slate-800/90 bg-slate-900/90 p-3">
      <div className="flex items-center justify-between gap-2.5">
        <div className="flex min-w-0 items-center gap-2.5">
          <div className="flex h-7 w-7 shrink-0 items-center justify-center rounded-lg bg-emerald-500/15 text-emerald-400">
            <Wand2 className="h-3.5 w-3.5" />
          </div>
          <div className="min-w-0">
            <p className="truncate text-xs font-semibold text-slate-100">
              {action.label || "Run Enrichment Pipeline"}
            </p>
            <p className="text-[11px] text-slate-400">
              Pair internal transfers & auto-categorize
            </p>
          </div>
        </div>
        <Button
          variant="secondary"
          size="sm"
          isLoading={isRunningEnrichment}
          onClick={() => void handleRunEnrichment()}
          className="shrink-0"
        >
          {!isRunningEnrichment && (
            <Sparkles className="h-3.5 w-3.5 text-emerald-400" />
          )}
          <span>Run</span>
        </Button>
      </div>

      {enrichmentResult && (
        <div className="mt-2.5 flex items-center gap-2 rounded-lg border border-emerald-500/30 bg-emerald-500/10 px-2.5 py-1.5 text-[11px] text-emerald-200">
          <CheckCircle2 className="h-3.5 w-3.5 shrink-0 text-emerald-400" />
          <span>
            Paired{" "}
            <strong className="font-mono text-white">
              {enrichmentResult.transfers_paired}
            </strong>{" "}
            transfers, categorized{" "}
            <strong className="font-mono text-white">
              {enrichmentResult.transactions_categorized}
            </strong>{" "}
            transactions
          </span>
        </div>
      )}

      {enrichmentError && (
        <div className="mt-2 flex items-center gap-1.5 rounded-lg border border-rose-500/30 bg-rose-500/10 px-2.5 py-1.5 text-[11px] text-rose-300">
          <AlertCircle className="h-3.5 w-3.5 shrink-0" />
          <span>{enrichmentError}</span>
        </div>
      )}
    </div>
  );
}

// ---------------------------------------------------------------------------
// Main LedgerCompanion Component
// ---------------------------------------------------------------------------

export interface LedgerCompanionProps {
  onDataRefresh?: () => void;
}

export function LedgerCompanion({ onDataRefresh }: LedgerCompanionProps) {
  const pathname = usePathname();
  const { activeCurrency } = useCurrency();
  const activeCurrencyMeta = getCurrencyMeta(activeCurrency);
  const {
    isOpen,
    openCompanion,
    closeCompanion,
    pageDateRange,
    chartFocus,
    setChartFocus,
    pendingPrompt,
    consumePendingPrompt,
    messages,
    setMessages,
    resetConversation,
  } = useCompanion();

  const [status, setStatus] = React.useState<AssistantStatusOut | null>(null);
  const [isLoadingStatus, setIsLoadingStatus] = React.useState(true);
  const [bannerExpanded, setBannerExpanded] = React.useState(true);
  const [privacyOpen, setPrivacyOpen] = React.useState(false);

  const [input, setInput] = React.useState("");
  const [isSending, setIsSending] = React.useState(false);

  const messagesEndRef = React.useRef<HTMLDivElement | null>(null);
  const textareaRef = React.useRef<HTMLTextAreaElement | null>(null);
  const messagesRef = React.useRef<CompanionConversationItem[]>(messages);
  const isSendingRef = React.useRef<boolean>(false);
  const lastHandledPromptIdRef = React.useRef<number>(0);

  React.useEffect(() => {
    messagesRef.current = messages;
  }, [messages]);

  // Fetch assistant configuration status once on mount
  React.useEffect(() => {
    let active = true;
    const fetchStatus = async () => {
      try {
        const res = await assistantApi.status();
        if (active) {
          setStatus(res);
          setBannerExpanded(!res.configured);
        }
      } catch {
        // Keep graceful fallback state if status check fails
      } finally {
        if (active) setIsLoadingStatus(false);
      }
    };
    void fetchStatus();
    return () => {
      active = false;
    };
  }, []);

  // Close drawer on Escape key
  React.useEffect(() => {
    if (!isOpen) return;
    const handleKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        closeCompanion();
      }
    };
    window.addEventListener("keydown", handleKeyDown);
    return () => window.removeEventListener("keydown", handleKeyDown);
  }, [isOpen, closeCompanion]);

  // Focus textarea when drawer opens (without stealing focus mid-send)
  React.useEffect(() => {
    if (isOpen && textareaRef.current) {
      const timer = window.setTimeout(() => {
        textareaRef.current?.focus();
      }, 60);
      return () => window.clearTimeout(timer);
    }
  }, [isOpen]);

  // Auto-scroll to newest message or loading skeleton
  React.useEffect(() => {
    if (!isOpen) return;
    messagesEndRef.current?.scrollIntoView({ behavior: "smooth" });
  }, [messages, isSending, isOpen]);

  const sendMessage = React.useCallback(
    async (
      rawText: string,
      overrides?: {
        chartFocus?: string | null;
        startDate?: string;
        endDate?: string;
      }
    ) => {
      const trimmed = rawText.trim();
      if (!trimmed || isSendingRef.current) return;

      isSendingRef.current = true;
      setIsSending(true);

      const userItem: CompanionConversationItem = {
        id: `user-${Date.now()}-${Math.random().toString(36).slice(2, 7)}`,
        role: "user",
        content: trimmed,
        createdAt: new Date().toISOString(),
      };

      const historyPayload: ChatMessage[] = [
        ...messagesRef.current
          .filter((m) => !m.isError)
          .map((m) => ({ role: m.role, content: m.content })),
        { role: "user", content: trimmed },
      ];

      setMessages((prev) => [...prev, userItem]);
      setInput("");
      if (textareaRef.current) {
        textareaRef.current.style.height = "auto";
      }

      const resolvedStart = overrides?.startDate ?? pageDateRange.startDate;
      const resolvedEnd = overrides?.endDate ?? pageDateRange.endDate;
      const resolvedFocus =
        overrides?.chartFocus !== undefined ? overrides.chartFocus : chartFocus;

      const pageContext: PageContext = {
        route: pathname || "/",
        currency: activeCurrency,
        ...(resolvedStart ? { start_date: resolvedStart } : {}),
        ...(resolvedEnd ? { end_date: resolvedEnd } : {}),
        ...(resolvedFocus ? { chart_focus: resolvedFocus } : {}),
      };

      try {
        const res = await assistantApi.chat({
          messages: historyPayload,
          page_context: pageContext,
        });

        const assistantItem: CompanionConversationItem = {
          id: `assistant-${Date.now()}-${Math.random().toString(36).slice(2, 7)}`,
          role: "assistant",
          content: res.reply,
          createdAt: new Date().toISOString(),
          modelUsed: res.model_used,
          toolsUsed: res.tools_used ?? [],
          actions: res.actions ?? [],
          suggestedPrompts: res.suggested_prompts ?? [],
        };

        setMessages((prev) => [...prev, assistantItem]);
      } catch (err) {
        const detail =
          err instanceof ApiRequestError
            ? err.detail
            : "Unable to reach Ledger Companion right now. Please try again.";
        const errorItem: CompanionConversationItem = {
          id: `error-${Date.now()}`,
          role: "assistant",
          content: detail,
          createdAt: new Date().toISOString(),
          isError: true,
        };
        setMessages((prev) => [...prev, errorItem]);
      } finally {
        isSendingRef.current = false;
        setIsSending(false);
      }
    },
    [
      activeCurrency,
      chartFocus,
      pageDateRange.endDate,
      pageDateRange.startDate,
      pathname,
      setMessages,
    ]
  );

  // Automatically execute any 1-click prompt queued via openCompanion({ prompt, ... })
  React.useEffect(() => {
    if (!pendingPrompt) return;
    if (pendingPrompt.id === lastHandledPromptIdRef.current) return;
    lastHandledPromptIdRef.current = pendingPrompt.id;
    consumePendingPrompt(pendingPrompt.id);

    void sendMessage(pendingPrompt.prompt, {
      chartFocus: pendingPrompt.chartFocus,
      startDate: pendingPrompt.startDate,
      endDate: pendingPrompt.endDate,
    });
  }, [pendingPrompt, consumePendingPrompt, sendMessage]);

  const handleTextareaChange = (e: React.ChangeEvent<HTMLTextAreaElement>) => {
    setInput(e.target.value);
    const el = e.target;
    el.style.height = "auto";
    el.style.height = `${Math.min(el.scrollHeight, 128)}px`;
  };

  const handleTextareaKeyDown = (
    e: React.KeyboardEvent<HTMLTextAreaElement>
  ) => {
    if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) {
      e.preventDefault();
      void sendMessage(input);
    }
  };

  const routeMeta = React.useMemo(() => getRouteMeta(pathname), [pathname]);

  const lastAssistantId = React.useMemo(() => {
    for (let idx = messages.length - 1; idx >= 0; idx -= 1) {
      if (messages[idx].role === "assistant" && !messages[idx].isError) {
        return messages[idx].id;
      }
    }
    return null;
  }, [messages]);

  return (
    <>
      {/* Floating Launcher Pill (bottom-right) */}
      {!isOpen && (
        <button
          type="button"
          onClick={() => openCompanion()}
          aria-label="Open Ledger AI Companion"
          className={cn(
            "group fixed bottom-5 right-5 z-40 sm:bottom-6 sm:right-6",
            "inline-flex items-center gap-2.5 rounded-full border border-emerald-500/40",
            "bg-slate-900/95 py-2.5 pl-3 pr-4 text-sm font-semibold text-slate-100",
            "shadow-2xl shadow-emerald-950/70 backdrop-blur-xl transition-all duration-200",
            "hover:-translate-y-0.5 hover:border-emerald-400/75 hover:bg-slate-900 hover:shadow-glow",
            "focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-emerald-400 focus-visible:ring-offset-2 focus-visible:ring-offset-slate-950"
          )}
        >
          <span className="relative flex h-7 w-7 items-center justify-center rounded-full bg-gradient-to-br from-emerald-400 to-teal-500 text-slate-950 shadow-sm">
            <Sparkles className="h-4 w-4 stroke-[2.25] transition-transform group-hover:scale-110" />
            <span
              className={cn(
                "absolute -right-0.5 -top-0.5 h-2.5 w-2.5 rounded-full ring-2 ring-slate-900",
                status && !status.configured
                  ? "bg-amber-400"
                  : "bg-emerald-400"
              )}
            />
          </span>
          <span className="tracking-tight">Ask Ledger AI</span>
          {messages.length > 0 && (
            <span className="rounded-full bg-emerald-500/20 px-1.5 py-0.5 font-mono text-[10px] font-semibold text-emerald-300">
              {messages.length}
            </span>
          )}
        </button>
      )}

      {/* Mobile-only Backdrop so desktop users can inspect charts side-by-side */}
      {isOpen && (
        <div
          className="fixed inset-0 z-40 bg-slate-950/65 backdrop-blur-[2px] lg:hidden"
          onClick={closeCompanion}
          aria-hidden="true"
        />
      )}

      {/* Coffer AI Slide-Over Drawer */}
      <aside
        aria-label="Ledger AI Companion"
        aria-hidden={!isOpen}
        className={cn(
          "fixed inset-y-0 right-0 z-50 flex w-full flex-col border-l border-slate-800/90",
          "bg-slate-950/95 shadow-2xl shadow-black/70 backdrop-blur-2xl sm:w-[420px]",
          "transition-transform duration-300 ease-out",
          isOpen
            ? "translate-x-0 pointer-events-auto"
            : "translate-x-full pointer-events-none"
        )}
      >
        {/* Drawer Header */}
        <div className="flex items-center justify-between gap-3 border-b border-slate-800/85 bg-slate-900/70 px-4 py-3.5">
          <div className="flex min-w-0 items-center gap-2.5">
            <div className="flex h-9 w-9 shrink-0 items-center justify-center rounded-xl bg-gradient-to-br from-emerald-400/20 to-teal-500/20 text-emerald-400 ring-1 ring-emerald-500/30">
              <Sparkles className="h-[18px] w-[18px]" />
            </div>
            <div className="min-w-0">
              <div className="flex items-center gap-2">
                <h2 className="truncate text-sm font-bold tracking-tight text-white">
                  Ledger Companion
                </h2>
                {isLoadingStatus ? (
                  <Badge variant="slate" className="px-2 py-0 text-[10px]">
                    Checking...
                  </Badge>
                ) : status?.configured ? (
                  <Badge
                    variant="emerald"
                    className="max-w-[165px] truncate px-2 py-0 font-mono text-[10px]"
                    title={`${status.provider} · ${status.model}`}
                  >
                    <span className="h-1.5 w-1.5 shrink-0 rounded-full bg-emerald-400" />
                    <span className="truncate">{status.model}</span>
                  </Badge>
                ) : (
                  <Badge variant="amber" className="px-2 py-0 text-[10px]">
                    <KeyRound className="h-2.5 w-2.5" />
                    Setup Key
                  </Badge>
                )}
              </div>
              <p className="truncate text-[11px] text-slate-400">
                Context-aware financial analyst · Live ledger tools
              </p>
            </div>
          </div>

          <div className="flex shrink-0 items-center gap-1">
            <button
              type="button"
              onClick={resetConversation}
              disabled={messages.length === 0 || isSending}
              title="Reset conversation"
              aria-label="Reset conversation"
              className="rounded-lg p-2 text-slate-400 transition-colors hover:bg-slate-800 hover:text-slate-100 disabled:opacity-40 disabled:hover:bg-transparent"
            >
              <RotateCcw className="h-4 w-4" />
            </button>
            <button
              type="button"
              onClick={closeCompanion}
              title="Close companion (Esc)"
              aria-label="Close companion"
              className="rounded-lg p-2 text-slate-400 transition-colors hover:bg-slate-800 hover:text-white"
            >
              <X className="h-4 w-4" />
            </button>
          </div>
        </div>

        {/* Collapsible Setup Banner when Gemini API Key is not configured */}
        {!isLoadingStatus && status && !status.configured && (
          <div className="border-b border-amber-500/25 bg-amber-500/10 px-4 py-2.5 text-xs text-amber-100">
            <button
              type="button"
              onClick={() => setBannerExpanded((prev) => !prev)}
              className="flex w-full items-center justify-between gap-2 text-left font-medium text-amber-200"
            >
              <span className="inline-flex items-center gap-2">
                <KeyRound className="h-3.5 w-3.5 shrink-0 text-amber-400" />
                <span>Gemini API key not configured</span>
              </span>
              {bannerExpanded ? (
                <ChevronUp className="h-3.5 w-3.5 shrink-0 text-amber-300" />
              ) : (
                <ChevronDown className="h-3.5 w-3.5 shrink-0 text-amber-300" />
              )}
            </button>
            {bannerExpanded && (
              <div className="mt-2 space-y-2 text-[11px] leading-relaxed text-amber-100/90">
                <p>
                  Add a free <code className="rounded bg-amber-950/70 px-1 py-0.5 font-mono text-amber-200">GEMINI_API_KEY</code> to your backend environment to unlock live Gemini insights.
                </p>
                <a
                  href="https://aistudio.google.com/apikey"
                  target="_blank"
                  rel="noopener noreferrer"
                  className="inline-flex items-center gap-1.5 rounded-lg border border-amber-400/35 bg-amber-500/15 px-2.5 py-1.5 font-semibold text-amber-200 transition-colors hover:bg-amber-500/25 hover:text-white"
                >
                  <span>Get a free Gemini API key</span>
                  <ExternalLink className="h-3 w-3" />
                </a>
                {status.free_tier_privacy_notice && (
                  <p className="text-[10px] text-amber-200/75">
                    {status.free_tier_privacy_notice}
                  </p>
                )}
              </div>
            )}
          </div>
        )}

        {/* Active Page Context & Subtle Privacy Strip */}
        <div className="border-b border-slate-800/70 bg-slate-900/35 px-4 py-2">
          <div className="flex flex-wrap items-center justify-between gap-1.5 text-[11px]">
            <div className="flex flex-wrap items-center gap-1.5">
              <span className="inline-flex items-center gap-1 rounded-md border border-slate-800 bg-slate-900/90 px-2 py-0.5 font-medium text-slate-300">
                <span className="h-1.5 w-1.5 rounded-full bg-emerald-400" />
                {routeMeta.title}
              </span>

              <span className="inline-flex items-center gap-1 rounded-md border border-emerald-500/25 bg-emerald-500/10 px-2 py-0.5 font-mono text-[10px] font-semibold text-emerald-300">
                <span>{activeCurrencyMeta.flag}</span>
                <span>{activeCurrency}</span>
              </span>

              {pageDateRange.startDate && pageDateRange.endDate && (
                <span className="inline-flex items-center gap-1 rounded-md border border-slate-800 bg-slate-900/80 px-2 py-0.5 font-mono text-[10px] text-slate-400">
                  <CalendarRange className="h-3 w-3 text-slate-500" />
                  {formatDate(pageDateRange.startDate, "short")} –{" "}
                  {formatDate(pageDateRange.endDate, "short")}
                </span>
              )}

              {chartFocus && (
                <span className="inline-flex items-center gap-1 rounded-md border border-emerald-500/30 bg-emerald-500/10 px-2 py-0.5 text-[10px] font-medium text-emerald-300">
                  <span>{formatChartFocusLabel(chartFocus)}</span>
                  <button
                    type="button"
                    onClick={() => setChartFocus(null)}
                    aria-label="Clear chart focus"
                    className="rounded hover:text-white"
                  >
                    <X className="h-2.5 w-2.5" />
                  </button>
                </span>
              )}
            </div>

            {status?.configured && status.free_tier_privacy_notice && (
              <button
                type="button"
                onClick={() => setPrivacyOpen((prev) => !prev)}
                className="inline-flex items-center gap-1 text-[10px] text-slate-500 transition-colors hover:text-slate-300"
              >
                <ShieldCheck className="h-3 w-3" />
                <span>Privacy</span>
              </button>
            )}
          </div>

          {privacyOpen && status?.free_tier_privacy_notice && (
            <p className="mt-2 rounded-lg border border-slate-800 bg-slate-950/80 px-2.5 py-2 text-[11px] leading-relaxed text-slate-400">
              {status.free_tier_privacy_notice}
            </p>
          )}
        </div>

        {/* Scrollable Chat Feed */}
        <div className="flex-1 overflow-y-auto px-4 py-4">
          {messages.length === 0 ? (
            <div className="flex h-full flex-col justify-between space-y-6">
              <div className="space-y-4 pt-2">
                <div className="rounded-2xl border border-slate-800/80 bg-gradient-to-br from-slate-900/90 via-slate-900/70 to-emerald-950/25 p-4">
                  <div className="flex items-center gap-2 text-xs font-semibold text-emerald-300">
                    <Sparkles className="h-3.5 w-3.5" />
                    <span>Live Financial Copilot</span>
                  </div>
                  <p className="mt-1.5 text-sm font-medium text-slate-100">
                    Ask anything about your household ledger.
                  </p>
                  <p className="mt-1 text-xs leading-relaxed text-slate-400">
                    I query your live PostgreSQL cash flow, net worth, accounts,
                    and transaction history directly—and can launch bank linking
                    or enrichment right inside this chat.
                  </p>
                </div>

                {/* Page-Aware Starter Prompts */}
                <div className="space-y-2">
                  <p className="px-1 text-[11px] font-semibold uppercase tracking-wider text-slate-500">
                    Suggested for {routeMeta.title}
                  </p>
                  <div className="space-y-2">
                    {routeMeta.starters.map((starter) => (
                      <button
                        key={starter.label}
                        type="button"
                        disabled={isSending}
                        onClick={() => {
                          if (starter.chartFocus) {
                            setChartFocus(starter.chartFocus);
                          }
                          void sendMessage(starter.prompt, {
                            chartFocus: starter.chartFocus,
                          });
                        }}
                        className="group flex w-full items-center justify-between gap-3 rounded-xl border border-slate-800/90 bg-slate-900/65 px-3.5 py-3 text-left text-xs font-medium text-slate-200 transition-all hover:border-emerald-500/40 hover:bg-slate-900 hover:text-white disabled:opacity-50"
                      >
                        <span className="leading-snug">{starter.label}</span>
                        <ArrowRight className="h-3.5 w-3.5 shrink-0 text-slate-500 transition-transform group-hover:translate-x-0.5 group-hover:text-emerald-400" />
                      </button>
                    ))}
                  </div>
                </div>
              </div>

              <div className="flex items-center justify-center gap-1.5 pb-1 text-[11px] text-slate-500">
                <Database className="h-3 w-3 text-emerald-500/70" />
                <span>Grounded in live PostgreSQL queries — zero guesswork</span>
              </div>
            </div>
          ) : (
            <div className="space-y-4">
              {messages.map((msg) => {
                const isUser = msg.role === "user";
                const uniqueTools = Array.from(
                  new Set((msg.toolsUsed ?? []).map(formatToolPillLabel))
                );
                const isLatestAssistant = msg.id === lastAssistantId;

                if (isUser) {
                  return (
                    <div key={msg.id} className="flex justify-end">
                      <div className="max-w-[85%] rounded-2xl rounded-br-md border border-emerald-500/30 bg-emerald-500/15 px-3.5 py-2.5 text-[13px] leading-relaxed text-emerald-50 shadow-sm">
                        <p className="whitespace-pre-wrap break-words">
                          {msg.content}
                        </p>
                      </div>
                    </div>
                  );
                }

                return (
                  <div key={msg.id} className="space-y-2.5">
                    {/* Live tools used pills above assistant reply */}
                    {uniqueTools.length > 0 && (
                      <div className="flex flex-wrap items-center gap-1.5 pl-1">
                        <span className="inline-flex items-center gap-1 text-[10px] font-medium uppercase tracking-wider text-slate-500">
                          <Database className="h-2.5 w-2.5 text-emerald-400/80" />
                          Live tools
                        </span>
                        {uniqueTools.map((toolLabel) => (
                          <span
                            key={toolLabel}
                            className="inline-flex items-center gap-1 rounded-full border border-emerald-500/25 bg-emerald-500/10 px-2 py-0.5 text-[10px] font-medium text-emerald-300"
                          >
                            <CheckCircle2 className="h-2.5 w-2.5 text-emerald-400" />
                            {toolLabel}
                          </span>
                        ))}
                      </div>
                    )}

                    {/* Assistant Message Bubble */}
                    <div
                      className={cn(
                        "rounded-2xl rounded-tl-md border px-4 py-3 shadow-sm",
                        msg.isError
                          ? "border-rose-500/35 bg-rose-500/10 text-rose-200"
                          : "border-slate-800/90 bg-slate-900/85 text-slate-200"
                      )}
                    >
                      {msg.isError ? (
                        <div className="flex items-start gap-2 text-xs leading-relaxed text-rose-200">
                          <AlertCircle className="mt-0.5 h-4 w-4 shrink-0 text-rose-400" />
                          <span>{msg.content}</span>
                        </div>
                      ) : (
                        <MarkdownMessage content={msg.content} />
                      )}

                      {msg.modelUsed && !msg.isError && (
                        <div className="mt-2.5 flex items-center justify-end border-t border-slate-800/70 pt-2">
                          <span className="font-mono text-[10px] text-slate-500">
                            {msg.modelUsed}
                          </span>
                        </div>
                      )}
                    </div>

                    {/* Clickable Coffer AI Action Cards */}
                    {msg.actions && msg.actions.length > 0 && (
                      <div className="space-y-2 pl-0.5">
                        {msg.actions.map((action, actionIdx) => (
                          <CompanionActionCard
                            key={`${msg.id}-action-${actionIdx}`}
                            action={action}
                            onDataRefresh={onDataRefresh}
                          />
                        ))}
                      </div>
                    )}

                    {/* Follow-up Suggested Prompt Chips (under latest assistant message) */}
                    {isLatestAssistant &&
                      !isSending &&
                      msg.suggestedPrompts &&
                      msg.suggestedPrompts.length > 0 && (
                        <div className="flex flex-wrap gap-1.5 pt-1">
                          {msg.suggestedPrompts.map((promptText, pIdx) => (
                            <button
                              key={`${msg.id}-sug-${pIdx}`}
                              type="button"
                              onClick={() => void sendMessage(promptText)}
                              className="inline-flex items-center gap-1 rounded-full border border-slate-700/80 bg-slate-900/90 px-3 py-1.5 text-left text-[11px] font-medium text-slate-300 transition-colors hover:border-emerald-500/45 hover:bg-emerald-500/10 hover:text-emerald-200"
                            >
                              <Sparkles className="h-3 w-3 shrink-0 text-emerald-400/80" />
                              <span>{promptText}</span>
                            </button>
                          ))}
                        </div>
                      )}
                  </div>
                );
              })}

              {/* Loading Skeleton Bubble */}
              {isSending && (
                <div className="space-y-2">
                  <div className="flex items-center gap-1.5 pl-1 text-[11px] font-medium text-emerald-300">
                    <Loader2 className="h-3 w-3 animate-spin text-emerald-400" />
                    <span>Analyzing your ledger...</span>
                  </div>
                  <div className="space-y-2.5 rounded-2xl rounded-tl-md border border-slate-800/90 bg-slate-900/80 p-4">
                    <div className="h-3 w-4/5 animate-pulse rounded bg-slate-800" />
                    <div className="h-3 w-full animate-pulse rounded bg-slate-800/90" />
                    <div className="h-3 w-2/3 animate-pulse rounded bg-slate-800/75" />
                  </div>
                </div>
              )}

              <div ref={messagesEndRef} />
            </div>
          )}
        </div>

        {/* Composer Footer */}
        <div className="border-t border-slate-800/85 bg-slate-900/70 p-3.5">
          <div className="relative flex items-end gap-2 rounded-xl border border-slate-700/90 bg-slate-950/90 p-2 focus-within:border-emerald-500/60 focus-within:ring-2 focus-within:ring-emerald-500/20">
            <textarea
              ref={textareaRef}
              rows={1}
              value={input}
              onChange={handleTextareaChange}
              onKeyDown={handleTextareaKeyDown}
              disabled={isSending}
              placeholder="Ask about cash flow, categories, subscriptions..."
              className="max-h-32 min-h-[36px] flex-1 resize-none bg-transparent px-2 py-1.5 text-sm text-slate-100 placeholder:text-slate-500 focus:outline-none disabled:opacity-60"
            />
            <button
              type="button"
              disabled={!input.trim() || isSending}
              onClick={() => void sendMessage(input)}
              aria-label="Send message"
              className={cn(
                "flex h-9 w-9 shrink-0 items-center justify-center rounded-lg transition-colors",
                input.trim() && !isSending
                  ? "bg-emerald-500 text-slate-950 shadow-sm hover:bg-emerald-400"
                  : "bg-slate-800 text-slate-500"
              )}
            >
              {isSending ? (
                <Loader2 className="h-4 w-4 animate-spin" />
              ) : (
                <ArrowUp className="h-4 w-4 stroke-[2.5]" />
              )}
            </button>
          </div>
          <div className="mt-2 flex items-center justify-between px-1 text-[10px] text-slate-500">
            <span>Enter to send · Shift+Enter for new line</span>
            <span className="font-mono text-slate-600">
              {status?.provider ?? "gemini"}
            </span>
          </div>
        </div>
      </aside>
    </>
  );
}
