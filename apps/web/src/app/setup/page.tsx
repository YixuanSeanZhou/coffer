"use client";

import * as React from "react";
import Link from "next/link";
import {
  AlertTriangle,
  ArrowRight,
  Bot,
  CheckCircle2,
  Circle,
  DollarSign,
  ExternalLink,
  KeyRound,
  Landmark,
  Loader2,
  Lock,
  ShieldCheck,
  Sparkles,
  Terminal,
  Trash2,
  Upload,
  Wallet,
  XCircle,
} from "lucide-react";
import { ApiRequestError, settingsApi } from "@/lib/api";
import type {
  IntegrationSettingsOut,
  IntegrationTestResult,
  PlaidMode,
} from "@/lib/types";
import { cn } from "@/lib/utils";
import { useAuth } from "@/components/AuthProvider";
import { AppShell } from "@/components/layout/AppShell";
import { Badge } from "@/components/ui/Badge";
import { Button } from "@/components/ui/Button";
import {
  Card,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
} from "@/components/ui/Card";
import { Input } from "@/components/ui/Input";

interface CostRow {
  component: string;
  freeTier: string;
  whenItCosts: string;
  required: string;
  risk: "free" | "caution";
}

const COST_ROWS: CostRow[] = [
  {
    component: "Coffer + Postgres + Redis (Docker)",
    freeTier: "$0 forever (runs locally on your Mac/Linux/VPS)",
    whenItCosts: "Only if you rent a cloud VPS ($4–$6/mo); $0 on your own computer",
    required: "Required",
    risk: "free",
  },
  {
    component: "CSV Statement Importer (Chase, TD, Amex, BofA, etc.)",
    freeTier: "$0 forever · unlimited imports · zero external accounts",
    whenItCosts: "Never costs anything",
    required: "Optional ($0 alternative to Plaid)",
    risk: "free",
  },
  {
    component: "Plaid (Automated Bank & Brokerage Sync)",
    freeTier:
      "Mock ($0), Sandbox ($0), and Limited Production ($0 — ~200 live API calls for personal testing, requires free dashboard approval in 1–3 business days)",
    whenItCosts:
      "⚠️ Full Production beyond Limited Production is PAID (monthly minimums / per-connection fees). Do NOT upgrade to a paid Production plan unless you want to pay Plaid.",
    required: "Optional (needed for live bank sync)",
    risk: "caution",
  },
  {
    component: "Google Gemini API (Coffer AI Companion)",
    freeTier:
      "$0 Free Tier in Google AI Studio (generous daily quota on Flash-Lite; prompts may be used by Google to improve products — PII is scrubbed first)",
    whenItCosts:
      "Paid pay-as-you-go ONLY if you enable Google Cloud billing for strict Zero-Data-Retention (~$0.10–$0.50/mo for personal use; set a budget cap).",
    required: "Optional (app works 100% without AI)",
    risk: "caution",
  },
  {
    component: "HTTPS Tunnel (ngrok or Cloudflare Tunnel)",
    freeTier:
      "$0 (ngrok includes 1 permanent free static domain; Cloudflare Quick/Named Tunnels are free)",
    whenItCosts:
      "Only if you upgrade ngrok beyond 1 static domain / free bandwidth cap",
    required: "Only for Plaid OAuth banks (Chase, Citi, Fidelity, TD, Wealthfront)",
    risk: "free",
  },
  {
    component: "Google Sign-In (OAuth 2.0)",
    freeTier: "$0 (disabled by default — local email/password works out of the box)",
    whenItCosts: "Never costs anything; only requires Google Cloud redirect URI setup",
    required: "Optional (hidden behind ENABLE_GOOGLE_AUTH=true)",
    risk: "free",
  },
];

const PLAID_MODE_OPTIONS: Array<{
  value: PlaidMode;
  title: string;
  badge: string;
  desc: string;
}> = [
  {
    value: "mock",
    title: "Mock Mode",
    badge: "$0 · No Keys",
    desc: "Built-in synthetic bank & brokerage data for instant testing.",
  },
  {
    value: "sandbox",
    title: "Plaid Sandbox",
    badge: "$0 · Test Banks",
    desc: "Plaid test institutions (user_good / pass_good). Uses your Sandbox secret.",
  },
  {
    value: "production",
    title: "Plaid Production",
    badge: "Limited Prod = $0",
    desc: "Real bank & brokerage accounts. Use Plaid's free Limited Production tier.",
  },
];

const GEMINI_MODEL_SUGGESTIONS = [
  "gemini-3.5-flash-lite",
  "gemini-2.5-flash-lite",
  "gemini-2.5-flash",
];

function SetupContent({ authenticated }: { authenticated: boolean }) {
  const [config, setConfig] = React.useState<IntegrationSettingsOut | null>(
    null
  );
  const [isLoading, setIsLoading] = React.useState(authenticated);
  const [loadError, setLoadError] = React.useState<string | null>(null);

  // Step 1: Permanent HTTPS Domain helper
  const [tunnelDomainInput, setTunnelDomainInput] = React.useState("");

  // Plaid form state
  const [plaidMode, setPlaidMode] = React.useState<PlaidMode>("mock");
  const [plaidClientId, setPlaidClientId] = React.useState("");
  const [plaidSecret, setPlaidSecret] = React.useState("");
  const [plaidRedirectUri, setPlaidRedirectUri] = React.useState("");
  const [plaidWebhookUrl, setPlaidWebhookUrl] = React.useState("");
  const [plaidCountries, setPlaidCountries] = React.useState("US, CA");
  const [savingPlaid, setSavingPlaid] = React.useState(false);
  const [plaidSaveMsg, setPlaidSaveMsg] = React.useState<string | null>(null);
  const [plaidSaveErr, setPlaidSaveErr] = React.useState<string | null>(null);
  const [testingPlaid, setTestingPlaid] = React.useState(false);
  const [plaidTestResult, setPlaidTestResult] =
    React.useState<IntegrationTestResult | null>(null);

  // Gemini form state
  const [geminiApiKey, setGeminiApiKey] = React.useState("");
  const [geminiModel, setGeminiModel] = React.useState("gemini-3.5-flash-lite");
  const [savingGemini, setSavingGemini] = React.useState(false);
  const [geminiSaveMsg, setGeminiSaveMsg] = React.useState<string | null>(null);
  const [geminiSaveErr, setGeminiSaveErr] = React.useState<string | null>(null);
  const [testingGemini, setTestingGemini] = React.useState(false);
  const [geminiTestResult, setGeminiTestResult] =
    React.useState<IntegrationTestResult | null>(null);

  const hydrateForm = React.useCallback((data: IntegrationSettingsOut) => {
    setConfig(data);
    setPlaidMode(data.plaid_mode);
    setPlaidClientId(data.plaid_client_id ?? "");
    setPlaidRedirectUri(data.plaid_redirect_uri ?? "");
    setPlaidWebhookUrl(data.plaid_webhook_url ?? "");
    setPlaidCountries((data.plaid_country_codes || ["US", "CA"]).join(", "));
    setGeminiModel(data.gemini_model || "gemini-3.5-flash-lite");
  }, []);

  const normalizedTunnelDomain = React.useMemo(() => {
    const cleaned = tunnelDomainInput
      .trim()
      .replace(/^https?:\/\//i, "")
      .replace(/\/.*$/, "");
    return cleaned;
  }, [tunnelDomainInput]);

  const handleApplyTunnelDomain = () => {
    if (!normalizedTunnelDomain) return;
    setPlaidRedirectUri(`https://${normalizedTunnelDomain}/oauth-callback`);
    setPlaidWebhookUrl(
      `https://${normalizedTunnelDomain}/api/v1/webhooks/plaid`
    );
    if (plaidMode === "mock") {
      setPlaidMode("production");
    }
  };

  React.useEffect(() => {
    if (!authenticated) return;
    let active = true;
    setIsLoading(true);
    setLoadError(null);
    settingsApi
      .getIntegrations()
      .then((res) => {
        if (active) hydrateForm(res);
      })
      .catch((err) => {
        if (active) {
          setLoadError(
            err instanceof ApiRequestError
              ? err.detail
              : "Failed to load integration settings."
          );
        }
      })
      .finally(() => {
        if (active) setIsLoading(false);
      });
    return () => {
      active = false;
    };
  }, [authenticated, hydrateForm]);

  const handleSavePlaid = async (event: React.FormEvent) => {
    event.preventDefault();
    setSavingPlaid(true);
    setPlaidSaveMsg(null);
    setPlaidSaveErr(null);
    setPlaidTestResult(null);
    try {
      const codes = plaidCountries
        .split(/[,\s]+/)
        .map((c) => c.trim().toUpperCase())
        .filter((c) => c.length === 2);

      const updated = await settingsApi.updateIntegrations({
        plaid_mode: plaidMode,
        plaid_client_id: plaidClientId.trim() || null,
        ...(plaidSecret.trim() ? { plaid_secret: plaidSecret.trim() } : {}),
        plaid_redirect_uri: plaidRedirectUri.trim() || null,
        plaid_webhook_url: plaidWebhookUrl.trim() || null,
        plaid_country_codes: codes.length > 0 ? codes : ["US", "CA"],
      });
      hydrateForm(updated);
      setPlaidSecret("");
      setPlaidSaveMsg(
        "Saved and encrypted Plaid settings in your household database."
      );
    } catch (err) {
      setPlaidSaveErr(
        err instanceof ApiRequestError
          ? err.detail
          : "Unable to save Plaid settings."
      );
    } finally {
      setSavingPlaid(false);
    }
  };

  const handleClearPlaidSecret = async () => {
    setSavingPlaid(true);
    setPlaidSaveMsg(null);
    setPlaidSaveErr(null);
    setPlaidTestResult(null);
    try {
      const updated = await settingsApi.updateIntegrations({
        clear_plaid_secret: true,
      });
      hydrateForm(updated);
      setPlaidSecret("");
      setPlaidSaveMsg("Cleared stored Plaid secret from the database.");
    } catch (err) {
      setPlaidSaveErr(
        err instanceof ApiRequestError
          ? err.detail
          : "Unable to clear Plaid secret."
      );
    } finally {
      setSavingPlaid(false);
    }
  };

  const handleTestPlaid = async () => {
    setTestingPlaid(true);
    setPlaidTestResult(null);
    try {
      const result = await settingsApi.testPlaid();
      setPlaidTestResult(result);
    } catch (err) {
      setPlaidTestResult({
        ok: false,
        provider: "plaid",
        mode: plaidMode,
        message:
          err instanceof ApiRequestError
            ? err.detail
            : "Plaid connection test failed.",
      });
    } finally {
      setTestingPlaid(false);
    }
  };

  const handleSaveGemini = async (event: React.FormEvent) => {
    event.preventDefault();
    setSavingGemini(true);
    setGeminiSaveMsg(null);
    setGeminiSaveErr(null);
    setGeminiTestResult(null);
    try {
      const updated = await settingsApi.updateIntegrations({
        ...(geminiApiKey.trim() ? { gemini_api_key: geminiApiKey.trim() } : {}),
        gemini_model: geminiModel.trim() || "gemini-3.5-flash-lite",
      });
      hydrateForm(updated);
      setGeminiApiKey("");
      setGeminiSaveMsg(
        "Saved and encrypted Gemini API settings in your household database."
      );
    } catch (err) {
      setGeminiSaveErr(
        err instanceof ApiRequestError
          ? err.detail
          : "Unable to save Gemini API settings."
      );
    } finally {
      setSavingGemini(false);
    }
  };

  const handleClearGeminiKey = async () => {
    setSavingGemini(true);
    setGeminiSaveMsg(null);
    setGeminiSaveErr(null);
    setGeminiTestResult(null);
    try {
      const updated = await settingsApi.updateIntegrations({
        clear_gemini_api_key: true,
      });
      hydrateForm(updated);
      setGeminiApiKey("");
      setGeminiSaveMsg("Cleared stored Gemini API key from the database.");
    } catch (err) {
      setGeminiSaveErr(
        err instanceof ApiRequestError
          ? err.detail
          : "Unable to clear Gemini API key."
      );
    } finally {
      setSavingGemini(false);
    }
  };

  const handleTestGemini = async () => {
    setTestingGemini(true);
    setGeminiTestResult(null);
    try {
      const result = await settingsApi.testGemini();
      setGeminiTestResult(result);
    } catch (err) {
      setGeminiTestResult({
        ok: false,
        provider: "gemini",
        mode: geminiModel,
        message:
          err instanceof ApiRequestError
            ? err.detail
            : "Gemini API key verification failed.",
      });
    } finally {
      setTestingGemini(false);
    }
  };

  return (
    <div className="mx-auto max-w-5xl space-y-6 pb-12">
      {/* Hero Banner */}
      <div className="relative overflow-hidden rounded-2xl border border-slate-800/90 bg-gradient-to-br from-slate-900 via-slate-900/95 to-emerald-950/35 p-6 sm:p-8">
        <div className="flex flex-wrap items-start justify-between gap-4">
          <div className="max-w-2xl space-y-2.5">
            <div className="inline-flex items-center gap-2 rounded-full border border-emerald-500/30 bg-emerald-500/10 px-3 py-1 text-xs font-medium text-emerald-300">
              <ShieldCheck className="h-3.5 w-3.5" />
              <span>Open-Source · Self-Hosted · Bring Your Own Keys</span>
            </div>
            <h1 className="text-2xl font-bold tracking-tight text-white sm:text-3xl">
              Self-Hosted Setup &amp; API Keys Guide
            </h1>
            <p className="text-sm leading-relaxed text-slate-300">
              Coffer runs 100% on your own machine with zero SaaS fees
              or shared servers. Enter your own Plaid &amp; Google Gemini keys
              below — encrypted with{" "}
              <span className="font-mono text-emerald-300">AES-256-GCM</span> in
              your local Postgres database — or skip external APIs completely
              and use the free CSV importer.
            </p>
          </div>

          <div className="flex flex-wrap items-center gap-2.5">
            {!authenticated ? (
              <>
                <Link href="/register">
                  <Button size="md">
                    <span>Create Local Account</span>
                    <ArrowRight className="h-4 w-4" />
                  </Button>
                </Link>
                <Link href="/login">
                  <Button variant="secondary" size="md">
                    Sign in
                  </Button>
                </Link>
              </>
            ) : (
              <Link href="/imports">
                <Button variant="secondary" size="md">
                  <Upload className="h-4 w-4" />
                  <span>Use $0 CSV Importer</span>
                </Button>
              </Link>
            )}
          </div>
        </div>

        {/* AI Agent Playbook Callout */}
        <div className="mt-5 flex flex-col gap-2 rounded-xl border border-sky-500/25 bg-sky-500/10 px-4 py-3 text-xs text-sky-100 sm:flex-row sm:items-center sm:justify-between">
          <div className="flex items-start gap-2.5">
            <Terminal className="mt-0.5 h-4 w-4 shrink-0 text-sky-400" />
            <div>
              <span className="font-semibold text-white">
                Setting this up with an AI coding agent?
              </span>{" "}
              Open <code className="rounded bg-slate-950/70 px-1.5 py-0.5 font-mono text-sky-300">AGENT.md</code>{" "}
              from the repository root and send it to Claude Code, Cursor,
              Antigravity, or Gemini CLI — it walks you through Docker, keys,
              tunnels, and verification step by step.
            </div>
          </div>
        </div>
      </div>

      {/* Live Setup Progress Checklist (authenticated users) */}
      {authenticated && (
        <Card className="border-slate-800/90 bg-slate-900/75">
          <CardHeader className="pb-3">
            <CardTitle className="flex items-center justify-between text-base">
              <span>Your Workspace Checklist</span>
              {isLoading && (
                <Loader2 className="h-4 w-4 animate-spin text-emerald-400" />
              )}
            </CardTitle>
            <CardDescription>
              Every step below is optional except creating your local account.
            </CardDescription>
          </CardHeader>
          <CardContent>
            {loadError && (
              <div className="mb-3 rounded-xl border border-rose-500/30 bg-rose-500/10 px-3.5 py-2.5 text-xs text-rose-200">
                {loadError}
              </div>
            )}
            <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-4">
              {[
                {
                  done: true,
                  title: "1. Local Account",
                  detail: "Encrypted household active",
                },
                {
                  done: Boolean(config?.plaid_configured),
                  title: "2. Plaid / Bank Sync",
                  detail: config
                    ? `${config.plaid_mode.toUpperCase()} (${config.plaid_source})`
                    : "Loading...",
                },
                {
                  done: Boolean(config?.gemini_configured),
                  title: "3. Gemini AI Key",
                  detail: config?.gemini_configured
                    ? `Active (${config.gemini_source})`
                    : "Optional · Not set",
                },
                {
                  done: (config?.connected_accounts_count ?? 0) > 0,
                  title: "4. Accounts & Data",
                  detail: `${config?.connected_accounts_count ?? 0} accounts · ${
                    config?.transactions_count ?? 0
                  } txs`,
                },
              ].map((step) => (
                <div
                  key={step.title}
                  className={cn(
                    "flex items-start gap-2.5 rounded-xl border px-3.5 py-3",
                    step.done
                      ? "border-emerald-500/30 bg-emerald-500/5"
                      : "border-slate-800 bg-slate-950/50"
                  )}
                >
                  {step.done ? (
                    <CheckCircle2 className="mt-0.5 h-4 w-4 shrink-0 text-emerald-400" />
                  ) : (
                    <Circle className="mt-0.5 h-4 w-4 shrink-0 text-slate-600" />
                  )}
                  <div className="min-w-0">
                    <p className="text-xs font-semibold text-slate-100">
                      {step.title}
                    </p>
                    <p className="truncate text-[11px] text-slate-400">
                      {step.detail}
                    </p>
                  </div>
                </div>
              ))}
            </div>
          </CardContent>
        </Card>
      )}

      {/* Cost Transparency Table */}
      <Card className="border-slate-800/90 bg-slate-900/75">
        <CardHeader>
          <CardTitle className="flex items-center gap-2 text-base">
            <DollarSign className="h-4 w-4 text-amber-400" />
            <span>Transparent Cost Breakdown — What Is Free vs. Paid</span>
          </CardTitle>
          <CardDescription>
            Know upfront which services are $0 forever and which settings can
            incur third-party charges if you upgrade them.
          </CardDescription>
        </CardHeader>
        <CardContent>
          <div className="overflow-x-auto">
            <table className="w-full min-w-[680px] text-left text-xs">
              <thead>
                <tr className="border-b border-slate-800 text-[11px] uppercase tracking-wider text-slate-400">
                  <th className="pb-2.5 pr-4 font-semibold">Component</th>
                  <th className="pb-2.5 pr-4 font-semibold">Free Path ($0)</th>
                  <th className="pb-2.5 pr-4 font-semibold">
                    When It Could Cost Money
                  </th>
                  <th className="pb-2.5 font-semibold">Needed?</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-800/70">
                {COST_ROWS.map((row) => (
                  <tr key={row.component} className="align-top">
                    <td className="py-3 pr-4 font-medium text-slate-100">
                      <div className="flex items-start gap-2">
                        {row.risk === "caution" ? (
                          <AlertTriangle className="mt-0.5 h-3.5 w-3.5 shrink-0 text-amber-400" />
                        ) : (
                          <CheckCircle2 className="mt-0.5 h-3.5 w-3.5 shrink-0 text-emerald-400" />
                        )}
                        <span>{row.component}</span>
                      </div>
                    </td>
                    <td className="py-3 pr-4 leading-relaxed text-emerald-200/90">
                      {row.freeTier}
                    </td>
                    <td
                      className={cn(
                        "py-3 pr-4 leading-relaxed",
                        row.risk === "caution"
                          ? "text-amber-200/90"
                          : "text-slate-400"
                      )}
                    >
                      {row.whenItCosts}
                    </td>
                    <td className="py-3 text-slate-300">{row.required}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </CardContent>
      </Card>

      {/* Step 1: Zero-Cost CSV Path */}
      <Card className="border-slate-800/90 bg-slate-900/75">
        <CardHeader>
          <div className="flex flex-wrap items-center justify-between gap-2">
            <CardTitle className="flex items-center gap-2 text-base">
              <Upload className="h-4 w-4 text-emerald-400" />
              <span>Option A ($0 Forever): Import Bank CSV Statements</span>
            </CardTitle>
            <Badge variant="emerald">Zero External Accounts</Badge>
          </div>
          <CardDescription>
            Don&apos;t want to register for Plaid or Gemini? You can run the
            entire ledger offline using bank CSV exports.
          </CardDescription>
        </CardHeader>
        <CardContent className="space-y-3 text-xs leading-relaxed text-slate-300">
          <ol className="list-decimal space-y-1.5 pl-5">
            <li>
              Sign in or create your local household account (stored only in
              your local Postgres database).
            </li>
            <li>
              Go to{" "}
              <Link
                href="/imports"
                className="font-semibold text-emerald-400 hover:underline"
              >
                CSV Import
              </Link>{" "}
              and upload CSV statements exported from Chase, Amex, Capital One,
              Bank of America, TD Canada Trust (EasyWeb), Apple Card, or any
              generic bank CSV.
            </li>
            <li>
              All categorization, transfer pairing, multi-currency isolation,
              Sankey cash flow, and net worth charts work identically at{" "}
              <strong className="text-emerald-300">$0 cost</strong>.
            </li>
          </ol>
        </CardContent>
      </Card>

      {/* Step 1 (CRITICAL UP-FRONT): Permanent Free HTTPS Domain for Plaid OAuth */}
      <Card className="border-amber-500/35 bg-gradient-to-br from-slate-900/95 via-slate-900/85 to-amber-950/20">
        <CardHeader>
          <div className="flex flex-wrap items-center justify-between gap-2">
            <CardTitle className="flex items-center gap-2 text-base">
              <AlertTriangle className="h-4 w-4 text-amber-400" />
              <span>
                Step 1 (Do This First for Real Banks): Get a Free Permanent HTTPS
                URL
              </span>
            </CardTitle>
            <Badge variant="amber">Required for OAuth Banks · $0</Badge>
          </div>
          <CardDescription>
            Skip this step if you only use CSV Import or Plaid Sandbox. Required
            before configuring Plaid Production for real banks.
          </CardDescription>
        </CardHeader>
        <CardContent className="space-y-4 text-xs leading-relaxed text-slate-300">
          <div className="rounded-xl border border-amber-500/25 bg-amber-500/10 px-4 py-3 text-amber-100">
            <p className="font-semibold text-amber-300">
              Why you must set up a stable HTTPS domain BEFORE Plaid:
            </p>
            <ul className="mt-1.5 list-disc space-y-1 pl-4">
              <li>
                Most major banks (Chase, Citi, Fidelity, TD, Wealthfront, Bank
                of America, Capital One) use <strong>Plaid OAuth</strong>, which{" "}
                <strong>rejects</strong>{" "}
                <code className="font-mono text-amber-200">
                  http://localhost:3000
                </code>{" "}
                and strictly requires a registered{" "}
                <code className="font-mono text-emerald-300">https://</code>{" "}
                Redirect URI in Plaid Dashboard.
              </li>
              <li>
                Temporary random tunnels (like Quick Tunnels) change URL on
                every restart and break Plaid OAuth. Using a{" "}
                <strong>free permanent static domain</strong> (ngrok gives every
                free account 1 permanent{" "}
                <code className="font-mono">.ngrok-free.dev</code> domain) solves
                this once and for all.
              </li>
            </ul>
          </div>

          <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
            <div className="space-y-2 rounded-xl border border-slate-800 bg-slate-950/60 p-4">
              <p className="font-semibold text-white">
                60-Second Free Static Domain Setup (ngrok):
              </p>
              <ol className="list-decimal space-y-1.5 pl-4">
                <li>
                  Create a free account at{" "}
                  <a
                    href="https://dashboard.ngrok.com/signup"
                    target="_blank"
                    rel="noreferrer"
                    className="inline-flex items-center gap-1 font-medium text-sky-400 hover:underline"
                  >
                    dashboard.ngrok.com
                    <ExternalLink className="h-3 w-3" />
                  </a>
                  .
                </li>
                <li>
                  Go to <strong>Domains → Create Domain</strong> to claim your{" "}
                  <strong>1 free permanent static domain</strong> (e.g.{" "}
                  <code className="font-mono text-emerald-300">
                    my-ledger.ngrok-free.dev
                  </code>
                  ) and copy your <strong>Authtoken</strong> from{" "}
                  <em>Your Authtoken</em>.
                </li>
                <li>
                  Add <code className="font-mono text-slate-100">NGROK_AUTHTOKEN</code>{" "}
                  and <code className="font-mono text-slate-100">NGROK_DOMAIN</code>{" "}
                  to your local <code className="font-mono">.env</code> and start
                  the tunnel:
                </li>
              </ol>
              <pre className="overflow-x-auto rounded-lg border border-slate-800 bg-slate-900 px-3 py-2 font-mono text-[11px] text-emerald-300">
                docker compose --profile tunnel up -d
              </pre>
              <p className="text-[11px] text-slate-400">
                Alternative: if you already own a domain, point a free{" "}
                <strong>Cloudflare Tunnel</strong> at{" "}
                <code className="font-mono">http://localhost:3000</code>.
              </p>
            </div>

            <div className="space-y-3 rounded-xl border border-slate-800 bg-slate-950/60 p-4">
              <p className="font-semibold text-white">
                URL Generator (Copy into Plaid Dashboard &amp; Step 2):
              </p>
              <Input
                label="Your Permanent Domain"
                type="text"
                placeholder="e.g. my-ledger.ngrok-free.dev"
                value={tunnelDomainInput}
                onChange={(e) => setTunnelDomainInput(e.target.value)}
              />
              <div className="space-y-1.5 rounded-lg border border-slate-800/80 bg-slate-900/80 p-3 font-mono text-[11px]">
                <p className="text-slate-400">
                  Plaid Allowed Redirect URI:
                  <span className="mt-0.5 block break-all text-emerald-300">
                    https://{normalizedTunnelDomain || "your-domain.ngrok-free.dev"}
                    /oauth-callback
                  </span>
                </p>
                <p className="pt-1 text-slate-400">
                  Plaid Webhook URL:
                  <span className="mt-0.5 block break-all text-sky-300">
                    https://{normalizedTunnelDomain || "your-domain.ngrok-free.dev"}
                    /api/v1/webhooks/plaid
                  </span>
                </p>
              </div>
              {authenticated && (
                <Button
                  type="button"
                  size="sm"
                  variant="secondary"
                  disabled={!normalizedTunnelDomain}
                  onClick={handleApplyTunnelDomain}
                >
                  Auto-fill Redirect &amp; Webhook URLs into Step 2 ↓
                </Button>
              )}
              <p className="text-[11px] text-slate-400">
                Tip: Always open Coffer at{" "}
                <code className="font-mono text-slate-200">
                  https://{normalizedTunnelDomain || "your-domain.ngrok-free.dev"}
                </code>{" "}
                when linking OAuth banks so the bank redirect returns cleanly.
              </p>
            </div>
          </div>
        </CardContent>
      </Card>

      {/* Step 2: Plaid Setup + Encrypted DB Form */}
      <Card className="border-slate-800/90 bg-slate-900/75">
        <CardHeader>
          <div className="flex flex-wrap items-center justify-between gap-2">
            <CardTitle className="flex items-center gap-2 text-base">
              <Landmark className="h-4 w-4 text-sky-400" />
              <span>
                Step 2: Connect Plaid for Live Bank &amp; Brokerage Sync
              </span>
            </CardTitle>
            {authenticated && config && (
              <Badge variant={config.plaid_configured ? "emerald" : "amber"}>
                {config.plaid_mode.toUpperCase()} · {config.plaid_source}
              </Badge>
            )}
          </div>
          <CardDescription>
            Register your own free Plaid developer account, register the
            permanent HTTPS Redirect URI from Step 1, then save your keys
            encrypted in your local database below.
          </CardDescription>
        </CardHeader>
        <CardContent className="space-y-5">
          {authenticated && config?.plaid_source === "environment" && (
            <div className="flex items-start gap-2.5 rounded-xl border border-sky-500/25 bg-sky-500/10 px-3.5 py-2.5 text-xs text-sky-100">
              <ShieldCheck className="mt-0.5 h-4 w-4 shrink-0 text-sky-400" />
              <span>
                This server has host <code className="font-mono">.env</code>{" "}
                Plaid credentials configured as a fallback (kept private and
                never prefilled here). Enter your own credentials below to save
                household-specific encrypted keys in PostgreSQL.
              </span>
            </div>
          )}
          {/* Instructions */}
          <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
            <div className="space-y-2.5 rounded-xl border border-slate-800 bg-slate-950/60 p-4 text-xs leading-relaxed text-slate-300">
              <p className="font-semibold text-white">
                How to get your free Plaid keys:
              </p>
              <ol className="list-decimal space-y-1.5 pl-4">
                <li>
                  Create a free developer account at{" "}
                  <a
                    href="https://dashboard.plaid.com/signup"
                    target="_blank"
                    rel="noreferrer"
                    className="inline-flex items-center gap-1 font-medium text-sky-400 hover:underline"
                  >
                    dashboard.plaid.com
                    <ExternalLink className="h-3 w-3" />
                  </a>
                  .
                </li>
                <li>
                  Copy your <code className="font-mono text-slate-100">client_id</code>{" "}
                  and <code className="font-mono text-slate-100">Sandbox secret</code>{" "}
                  from <strong>Developers → Keys</strong> to test for free.
                </li>
                <li>
                  For <strong>real personal bank &amp; brokerage accounts</strong>
                  , request free <strong>Limited Production</strong> access in
                  Plaid Dashboard (usually approved in 1–3 business days with no
                  credit card required), then paste your{" "}
                  <code className="font-mono text-slate-100">Production secret</code>{" "}
                  here.
                </li>
                <li>
                  For OAuth banks (Chase, Citi, Fidelity, TD, Wealthfront),
                  paste your permanent Redirect URI from <strong>Step 1</strong>{" "}
                  (
                  <code className="font-mono text-emerald-300">
                    https://&lt;your-domain&gt;/oauth-callback
                  </code>
                  ) into Plaid Dashboard under{" "}
                  <strong>Team Settings → API → Allowed redirect URIs</strong>.
                </li>
              </ol>
            </div>

            <div className="space-y-2.5 rounded-xl border border-amber-500/25 bg-amber-500/5 p-4 text-xs leading-relaxed text-amber-100/90">
              <p className="flex items-center gap-1.5 font-semibold text-amber-300">
                <AlertTriangle className="h-4 w-4 shrink-0" />
                <span>Plaid Cost Guardrails</span>
              </p>
              <ul className="list-disc space-y-1.5 pl-4">
                <li>
                  <strong>Limited Production is $0</strong>, capped at a fixed
                  number of live API calls (~200 Item/sync calls) intended for
                  personal testing and small households.
                </li>
                <li>
                  <strong>Avoid Paid Full Production</strong> unless you accept
                  Plaid&apos;s commercial pricing (monthly minimums + per-Item
                  fees for Transactions &amp; Investments).
                </li>
                <li>
                  Always <strong>Disconnect</strong> unused test bank links in{" "}
                  <Link href="/accounts" className="underline">
                    Accounts &amp; Connections
                  </Link>{" "}
                  — this calls Plaid&apos;s <code className="font-mono">/item/remove</code>{" "}
                  immediately.
                </li>
              </ul>
            </div>
          </div>

          {/* Interactive Plaid Form (authenticated only) */}
          {authenticated ? (
            <form onSubmit={handleSavePlaid} className="space-y-4">
              {/* Mode Picker */}
              <div className="grid grid-cols-1 gap-2.5 sm:grid-cols-3">
                {PLAID_MODE_OPTIONS.map((opt) => {
                  const selected = plaidMode === opt.value;
                  return (
                    <button
                      key={opt.value}
                      type="button"
                      onClick={() => setPlaidMode(opt.value)}
                      className={cn(
                        "rounded-xl border p-3 text-left transition-all",
                        selected
                          ? "border-emerald-500/60 bg-emerald-500/10"
                          : "border-slate-800 bg-slate-950/50 hover:border-slate-700"
                      )}
                    >
                      <div className="flex items-center justify-between gap-2">
                        <span className="text-xs font-semibold text-white">
                          {opt.title}
                        </span>
                        <span className="rounded bg-slate-800 px-1.5 py-0.5 text-[10px] font-medium text-emerald-300">
                          {opt.badge}
                        </span>
                      </div>
                      <p className="mt-1 text-[11px] text-slate-400">
                        {opt.desc}
                      </p>
                    </button>
                  );
                })}
              </div>

              {plaidMode !== "mock" && (
                <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
                  <Input
                    label="Plaid Client ID"
                    type="text"
                    placeholder="e.g. 65f2a9c..."
                    value={plaidClientId}
                    onChange={(e) => setPlaidClientId(e.target.value)}
                    leftIcon={<KeyRound className="h-4 w-4" />}
                  />
                  <div>
                    <Input
                      label={`Plaid Secret (${plaidMode})${
                        config?.has_plaid_secret && config.plaid_secret_masked
                          ? ` — stored: ${config.plaid_secret_masked}`
                          : ""
                      }`}
                      type="password"
                      placeholder={
                        config?.has_plaid_secret
                          ? "Leave blank to keep stored secret"
                          : "Paste Plaid secret..."
                      }
                      value={plaidSecret}
                      onChange={(e) => setPlaidSecret(e.target.value)}
                      leftIcon={<Lock className="h-4 w-4" />}
                    />
                  </div>
                  <Input
                    label="Plaid OAuth Redirect URI"
                    type="url"
                    placeholder="https://your-domain.ngrok-free.dev/oauth-callback"
                    value={plaidRedirectUri}
                    onChange={(e) => setPlaidRedirectUri(e.target.value)}
                  />
                  <Input
                    label="Plaid Webhook URL (optional)"
                    type="url"
                    placeholder="https://your-domain.ngrok-free.dev/api/v1/webhooks/plaid"
                    value={plaidWebhookUrl}
                    onChange={(e) => setPlaidWebhookUrl(e.target.value)}
                  />
                  <Input
                    label="Country Codes (comma-separated ISO-2)"
                    type="text"
                    placeholder="US, CA"
                    value={plaidCountries}
                    onChange={(e) => setPlaidCountries(e.target.value)}
                  />
                </div>
              )}

              {plaidSaveMsg && (
                <div className="flex items-center gap-2 rounded-xl border border-emerald-500/30 bg-emerald-500/10 px-3.5 py-2.5 text-xs text-emerald-200">
                  <CheckCircle2 className="h-4 w-4 shrink-0 text-emerald-400" />
                  <span>{plaidSaveMsg}</span>
                </div>
              )}
              {plaidSaveErr && (
                <div className="flex items-center gap-2 rounded-xl border border-rose-500/30 bg-rose-500/10 px-3.5 py-2.5 text-xs text-rose-200">
                  <XCircle className="h-4 w-4 shrink-0 text-rose-400" />
                  <span>{plaidSaveErr}</span>
                </div>
              )}
              {plaidTestResult && (
                <div
                  className={cn(
                    "flex items-start gap-2 rounded-xl border px-3.5 py-2.5 text-xs",
                    plaidTestResult.ok
                      ? "border-emerald-500/30 bg-emerald-500/10 text-emerald-200"
                      : "border-rose-500/30 bg-rose-500/10 text-rose-200"
                  )}
                >
                  {plaidTestResult.ok ? (
                    <CheckCircle2 className="mt-0.5 h-4 w-4 shrink-0 text-emerald-400" />
                  ) : (
                    <XCircle className="mt-0.5 h-4 w-4 shrink-0 text-rose-400" />
                  )}
                  <span>{plaidTestResult.message}</span>
                </div>
              )}

              <div className="flex flex-wrap items-center gap-2.5">
                <Button type="submit" isLoading={savingPlaid}>
                  <Lock className="h-3.5 w-3.5" />
                  <span>Save Plaid Settings</span>
                </Button>
                <Button
                  type="button"
                  variant="secondary"
                  isLoading={testingPlaid}
                  onClick={handleTestPlaid}
                >
                  <span>Test Plaid Connection</span>
                </Button>
                {config?.has_plaid_secret && config.plaid_source === "database" && (
                  <Button
                    type="button"
                    variant="ghost"
                    disabled={savingPlaid}
                    onClick={handleClearPlaidSecret}
                    className="text-rose-300 hover:bg-rose-500/10 hover:text-rose-200"
                  >
                    <Trash2 className="h-3.5 w-3.5" />
                    <span>Clear Stored Secret</span>
                  </Button>
                )}
              </div>
            </form>
          ) : (
            <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-slate-800 bg-slate-950/60 px-4 py-3 text-xs text-slate-300">
              <span>
                Create your local account first to enter and encrypt your Plaid
                keys directly in the app.
              </span>
              <Link href="/register">
                <Button size="sm">Create Account</Button>
              </Link>
            </div>
          )}
        </CardContent>
      </Card>

      {/* Step 3: Google Gemini AI Companion + Encrypted DB Form */}
      <Card className="border-slate-800/90 bg-slate-900/75">
        <CardHeader>
          <div className="flex flex-wrap items-center justify-between gap-2">
            <CardTitle className="flex items-center gap-2 text-base">
              <Sparkles className="h-4 w-4 text-violet-400" />
              <span>
                Step 3 (Optional): Google Gemini API Key for Coffer AI Companion
              </span>
            </CardTitle>
            {authenticated && config && (
              <Badge variant={config.gemini_configured ? "emerald" : "slate"}>
                {config.gemini_configured
                  ? `Active · ${config.gemini_source}`
                  : "Not configured"}
              </Badge>
            )}
          </div>
          <CardDescription>
            Powers the interactive financial Q&amp;A side panel grounded in your
            live ledger. Your API key is encrypted at rest and never shared.
          </CardDescription>
        </CardHeader>
        <CardContent className="space-y-4">
          {authenticated && config?.gemini_source === "environment" && (
            <div className="flex items-start gap-2.5 rounded-xl border border-sky-500/25 bg-sky-500/10 px-3.5 py-2.5 text-xs text-sky-100">
              <ShieldCheck className="mt-0.5 h-4 w-4 shrink-0 text-sky-400" />
              <span>
                Using host <code className="font-mono">.env</code> Gemini API
                key fallback (never exposed here). Paste your own key below to
                override for this household.
              </span>
            </div>
          )}
          <div className="rounded-xl border border-slate-800 bg-slate-950/60 p-4 text-xs leading-relaxed text-slate-300">
            <ol className="list-decimal space-y-1.5 pl-4">
              <li>
                Open{" "}
                <a
                  href="https://aistudio.google.com/apikey"
                  target="_blank"
                  rel="noreferrer"
                  className="inline-flex items-center gap-1 font-medium text-violet-300 hover:underline"
                >
                  Google AI Studio (aistudio.google.com/apikey)
                  <ExternalLink className="h-3 w-3" />
                </a>{" "}
                and click <strong>Create API key</strong>.
              </li>
              <li>
                The <strong>Free Tier ($0)</strong> works out of the box with
                Flash-Lite models. Note that Google&apos;s free tier may use
                prompts to improve models — Coffer scrubs PII before
                sending, or you can attach a Google Cloud billing account with a
                low monthly cap (~$1/mo) for strict Zero-Data-Retention.
              </li>
            </ol>
          </div>

          {authenticated ? (
            <form onSubmit={handleSaveGemini} className="space-y-4">
              <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
                <Input
                  label={`Google Gemini API Key${
                    config?.has_gemini_api_key && config.gemini_api_key_masked
                      ? ` — stored: ${config.gemini_api_key_masked}`
                      : ""
                  }`}
                  type="password"
                  placeholder={
                    config?.has_gemini_api_key
                      ? "Leave blank to keep stored API key"
                      : "AIzaSy..."
                  }
                  value={geminiApiKey}
                  onChange={(e) => setGeminiApiKey(e.target.value)}
                  leftIcon={<KeyRound className="h-4 w-4" />}
                />
                <div className="space-y-1.5">
                  <Input
                    label="Gemini Model"
                    type="text"
                    value={geminiModel}
                    onChange={(e) => setGeminiModel(e.target.value)}
                    placeholder="gemini-3.5-flash-lite"
                    leftIcon={<Bot className="h-4 w-4" />}
                  />
                  <div className="flex flex-wrap gap-1.5">
                    {GEMINI_MODEL_SUGGESTIONS.map((m) => (
                      <button
                        key={m}
                        type="button"
                        onClick={() => setGeminiModel(m)}
                        className={cn(
                          "rounded-md border px-2 py-0.5 font-mono text-[10px] transition-colors",
                          geminiModel === m
                            ? "border-violet-400/50 bg-violet-500/15 text-violet-200"
                            : "border-slate-800 bg-slate-950 text-slate-400 hover:text-slate-200"
                        )}
                      >
                        {m}
                      </button>
                    ))}
                  </div>
                </div>
              </div>

              {geminiSaveMsg && (
                <div className="flex items-center gap-2 rounded-xl border border-emerald-500/30 bg-emerald-500/10 px-3.5 py-2.5 text-xs text-emerald-200">
                  <CheckCircle2 className="h-4 w-4 shrink-0 text-emerald-400" />
                  <span>{geminiSaveMsg}</span>
                </div>
              )}
              {geminiSaveErr && (
                <div className="flex items-center gap-2 rounded-xl border border-rose-500/30 bg-rose-500/10 px-3.5 py-2.5 text-xs text-rose-200">
                  <XCircle className="h-4 w-4 shrink-0 text-rose-400" />
                  <span>{geminiSaveErr}</span>
                </div>
              )}
              {geminiTestResult && (
                <div
                  className={cn(
                    "flex items-start gap-2 rounded-xl border px-3.5 py-2.5 text-xs",
                    geminiTestResult.ok
                      ? "border-emerald-500/30 bg-emerald-500/10 text-emerald-200"
                      : "border-rose-500/30 bg-rose-500/10 text-rose-200"
                  )}
                >
                  {geminiTestResult.ok ? (
                    <CheckCircle2 className="mt-0.5 h-4 w-4 shrink-0 text-emerald-400" />
                  ) : (
                    <XCircle className="mt-0.5 h-4 w-4 shrink-0 text-rose-400" />
                  )}
                  <span>{geminiTestResult.message}</span>
                </div>
              )}

              <div className="flex flex-wrap items-center gap-2.5">
                <Button type="submit" isLoading={savingGemini}>
                  <Lock className="h-3.5 w-3.5" />
                  <span>Save Gemini Key</span>
                </Button>
                <Button
                  type="button"
                  variant="secondary"
                  isLoading={testingGemini}
                  onClick={handleTestGemini}
                >
                  <span>Test Gemini Key</span>
                </Button>
                {config?.has_gemini_api_key &&
                  config.gemini_source === "database" && (
                    <Button
                      type="button"
                      variant="ghost"
                      disabled={savingGemini}
                      onClick={handleClearGeminiKey}
                      className="text-rose-300 hover:bg-rose-500/10 hover:text-rose-200"
                    >
                      <Trash2 className="h-3.5 w-3.5" />
                      <span>Clear Stored Key</span>
                    </Button>
                  )}
              </div>
            </form>
          ) : (
            <div className="rounded-xl border border-slate-800 bg-slate-950/60 px-4 py-3 text-xs text-slate-400">
              Sign in to enter and test your encrypted Gemini API key directly
              from this page.
            </div>
          )}
        </CardContent>
      </Card>

      {/* Step 4: Optional Google Sign-In Flag */}
      <Card className="border-slate-800/90 bg-slate-900/75">
        <CardHeader>
          <CardTitle className="flex items-center justify-between text-base">
            <span>Step 4 (Optional): Enable Google Sign-In</span>
            <Badge
              variant={config?.google_oauth_enabled ? "emerald" : "slate"}
            >
              {config?.google_oauth_enabled ? "Enabled" : "Hidden by default"}
            </Badge>
          </CardTitle>
          <CardDescription>
            Disabled by default so self-hosters don&apos;t have to register
            Google OAuth redirect URIs.
          </CardDescription>
        </CardHeader>
        <CardContent className="space-y-3 text-xs leading-relaxed text-slate-300">
          <p>
            Standard email + Argon2id password authentication works out of the
            box on <code className="font-mono">http://localhost:3000</code> and
            your HTTPS tunnel domain.
          </p>
          <p>
            If you prefer &ldquo;Continue with Google&rdquo;, register your
            callback URL (
            <code className="font-mono text-slate-200">
              https://&lt;your-domain&gt;/api/v1/auth/google/callback
            </code>
            ) in Google Cloud Console, set these in{" "}
            <code className="font-mono">.env</code>, and restart{" "}
            <code className="font-mono">api</code>:
          </p>
          <pre className="overflow-x-auto rounded-xl border border-slate-800 bg-slate-950 px-3.5 py-2.5 font-mono text-[11px] text-slate-200">
{`ENABLE_GOOGLE_AUTH=true
GOOGLE_CLIENT_ID=your-client-id.apps.googleusercontent.com
GOOGLE_CLIENT_SECRET=your-client-secret`}
          </pre>
        </CardContent>
      </Card>
    </div>
  );
}

export default function SetupPage() {
  const { isAuthenticated, isLoading } = useAuth();

  if (isLoading) {
    return (
      <div className="flex min-h-screen items-center justify-center bg-slate-950 text-slate-300">
        <div className="flex items-center gap-3 rounded-2xl border border-slate-800/80 bg-slate-900/70 px-6 py-4">
          <Loader2 className="h-5 w-5 animate-spin text-emerald-400" />
          <span className="text-sm font-medium">Loading Setup Guide...</span>
        </div>
      </div>
    );
  }

  if (isAuthenticated) {
    return (
      <AppShell>
        <SetupContent authenticated={true} />
      </AppShell>
    );
  }

  return (
    <div className="min-h-screen bg-slate-950 text-slate-100">
      <header className="sticky top-0 z-20 border-b border-slate-800/80 bg-slate-950/90 backdrop-blur-md">
        <div className="mx-auto flex max-w-5xl items-center justify-between px-4 py-3.5 sm:px-6">
          <Link href="/login" className="flex items-center gap-2.5">
            <div className="flex h-8 w-8 items-center justify-center rounded-xl bg-gradient-to-br from-emerald-400 to-emerald-600 text-slate-950">
              <Wallet className="h-4 w-4 stroke-[2.25]" />
            </div>
            <span className="text-sm font-bold tracking-tight text-white">
              Coffer
            </span>
          </Link>
          <div className="flex items-center gap-2">
            <Link href="/login">
              <Button variant="ghost" size="sm">
                Sign in
              </Button>
            </Link>
            <Link href="/register">
              <Button size="sm">Create Account</Button>
            </Link>
          </div>
        </div>
      </header>
      <main className="px-4 py-8 sm:px-6">
        <SetupContent authenticated={false} />
      </main>
    </div>
  );
}
