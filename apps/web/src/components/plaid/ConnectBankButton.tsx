"use client";

import * as React from "react";
import Link from "next/link";
import {
  usePlaidLink,
  type PlaidLinkOnExit,
  type PlaidLinkOnSuccess,
} from "react-plaid-link";
import {
  AlertCircle,
  ArrowRight,
  Building2,
  CheckCircle2,
  KeyRound,
  Landmark,
  Lock,
  Plus,
  Search,
  ShieldCheck,
  TrendingUp,
  Upload,
} from "lucide-react";
import { institutionsApi, settingsApi, ApiRequestError } from "@/lib/api";
import type {
  FlowType,
  InstitutionConnectionOut,
  IntegrationSettingsOut,
  LinkMode,
} from "@/lib/types";
import { cn } from "@/lib/utils";
import { Badge } from "@/components/ui/Badge";
import { Button, type ButtonProps } from "@/components/ui/Button";
import { Input } from "@/components/ui/Input";
import { Modal } from "@/components/ui/Modal";
import { SyncProgressStepper } from "./SyncProgressStepper";

interface MockInstitution {
  institution_id: string;
  institution_name: string;
  shortCode: string;
  accentBg: string;
  accentText: string;
  flowTypes: FlowType[];
  accountsPreview: string;
}

const MOCK_INSTITUTIONS: MockInstitution[] = [
  {
    institution_id: "ins_56",
    institution_name: "Chase",
    shortCode: "CH",
    accentBg: "bg-sky-500/20 border-sky-500/40",
    accentText: "text-sky-300",
    flowTypes: ["banking", "investments"],
    accountsPreview: "Total Checking •••• 4821, Sapphire Preferred •••• 9014",
  },
  {
    institution_id: "ins_10",
    institution_name: "American Express",
    shortCode: "AX",
    accentBg: "bg-indigo-500/20 border-indigo-500/40",
    accentText: "text-indigo-300",
    flowTypes: ["banking"],
    accountsPreview: "Gold Card •••• 1008, High Yield Savings •••• 7732",
  },
  {
    institution_id: "ins_127989",
    institution_name: "Bank of America",
    shortCode: "BA",
    accentBg: "bg-rose-500/20 border-rose-500/40",
    accentText: "text-rose-300",
    flowTypes: ["banking"],
    accountsPreview: "Advantage Plus Checking •••• 3319, Cash Rewards •••• 6120",
  },
  {
    institution_id: "ins_115616",
    institution_name: "Vanguard",
    shortCode: "VG",
    accentBg: "bg-emerald-500/20 border-emerald-500/40",
    accentText: "text-emerald-300",
    flowTypes: ["investments", "banking"],
    accountsPreview: "Individual Brokerage •••• 8840, Roth IRA •••• 2291",
  },
];

// Dedicated inner launcher so usePlaidLink mounts only when a real Plaid token exists
function PlaidLinkAutoLauncher({
  token,
  onSuccess,
  onExit,
}: {
  token: string;
  onSuccess: PlaidLinkOnSuccess;
  onExit: PlaidLinkOnExit;
}) {
  const hasOpenedRef = React.useRef(false);
  const { open, ready } = usePlaidLink({
    token,
    onSuccess,
    onExit,
  });

  React.useEffect(() => {
    if (ready && !hasOpenedRef.current) {
      hasOpenedRef.current = true;
      open();
    }
  }, [ready, open]);

  return null;
}

export interface ConnectBankButtonProps {
  flowType?: FlowType;
  connectionId?: string;
  institutionNameForUpdate?: string;
  label?: string;
  subtitle?: string | null;
  variant?: ButtonProps["variant"];
  size?: ButtonProps["size"];
  className?: string;
  showIcon?: boolean;
  onConnected?: (connection: InstitutionConnectionOut) => void;
  onSyncComplete?: () => void;
}

export function ConnectBankButton({
  flowType = "banking",
  connectionId,
  institutionNameForUpdate,
  label,
  subtitle,
  variant = "primary",
  size = "md",
  className,
  showIcon = true,
  onConnected,
  onSyncComplete,
}: ConnectBankButtonProps) {
  const isUpdateMode = Boolean(connectionId);

  const [selectedFlow, setSelectedFlow] = React.useState<FlowType>(flowType);
  const [isCreatingToken, setIsCreatingToken] = React.useState(false);
  const [errorMessage, setErrorMessage] = React.useState<string | null>(null);

  // Pre-flight setup prompt when household hasn't configured Plaid keys yet
  const [setupPromptOpen, setSetupPromptOpen] = React.useState(false);
  const [setupConfig, setSetupConfig] =
    React.useState<IntegrationSettingsOut | null>(null);

  // Real Plaid Link state
  const [plaidToken, setPlaidToken] = React.useState<string | null>(null);
  const [linkMode, setLinkMode] = React.useState<LinkMode | null>(null);

  // Mock Plaid Simulator state
  const [mockModalOpen, setMockModalOpen] = React.useState(false);
  const [mockSearch, setMockSearch] = React.useState("");
  const [exchangingInstId, setExchangingInstId] = React.useState<string | null>(
    null
  );

  // Active SSE Sync Stepper modal
  const [syncConnection, setSyncConnection] =
    React.useState<InstitutionConnectionOut | null>(null);

  const launchPlaidLinkToken = async (overrideFlow?: FlowType) => {
    const activeFlow = overrideFlow ?? selectedFlow;
    setErrorMessage(null);
    setIsCreatingToken(true);
    try {
      const res = await institutionsApi.createLinkToken({
        flow_type: activeFlow,
        ...(connectionId ? { connection_id: connectionId } : {}),
      });
      setLinkMode(res.mode);
      if (res.mode === "mock") {
        setMockModalOpen(true);
      } else {
        // Persist link session in sessionStorage so OAuth bank redirects (/oauth-callback) can resume Link
        if (typeof window !== "undefined") {
          window.sessionStorage.setItem(
            "plaid_oauth_state",
            JSON.stringify({
              link_token: res.link_token,
              flow_type: activeFlow,
              connection_id: connectionId ?? null,
              institution_name: institutionNameForUpdate ?? null,
            })
          );
        }
        setPlaidToken(res.link_token);
      }
    } catch (err) {
      const msg =
        err instanceof ApiRequestError
          ? err.detail
          : "Could not initialize bank connection. Please try again.";
      setErrorMessage(msg);
    } finally {
      setIsCreatingToken(false);
    }
  };

  const startLinkFlow = async (overrideFlow?: FlowType) => {
    // In update mode, re-authenticate the existing connection directly
    if (isUpdateMode) {
      await launchPlaidLinkToken(overrideFlow);
      return;
    }

    setErrorMessage(null);
    setIsCreatingToken(true);
    try {
      const cfg = await settingsApi.getIntegrations();
      setSetupConfig(cfg);

      const householdConfiguredDb =
        cfg.plaid_source === "database" && cfg.plaid_configured;
      const existingHostEnvWorkspace =
        cfg.plaid_source === "environment" &&
        cfg.plaid_configured &&
        cfg.connected_accounts_count > 0;

      if (!householdConfiguredDb && !existingHostEnvWorkspace) {
        // Prompt new users to set up their HTTPS domain & Plaid API keys (or CSV) before opening Plaid
        setSetupPromptOpen(true);
        return;
      }
    } catch {
      // If settings endpoint fails transiently, fall through to createLinkToken
    } finally {
      setIsCreatingToken(false);
    }

    await launchPlaidLinkToken(overrideFlow);
  };

  const handlePlaidSuccess = React.useCallback<PlaidLinkOnSuccess>(
    async (publicToken, metadata) => {
      setPlaidToken(null);
      setErrorMessage(null);
      try {
        if (isUpdateMode && connectionId) {
          // Update mode re-authorized existing item; trigger sync to refresh status
          await institutionsApi.triggerSync(connectionId);
          setSyncConnection({
            id: connectionId,
            institution_id: metadata.institution?.institution_id ?? null,
            institution_name:
              metadata.institution?.name ??
              institutionNameForUpdate ??
              "Institution",
            status: "ACTIVE",
            products_enabled: [selectedFlow],
            initial_update_complete: true,
            historical_update_complete: true,
            error_code: null,
            error_message: null,
            last_successful_sync: null,
            account_count: 0,
          });
          return;
        }

        const res = await institutionsApi.exchangeToken({
          public_token: publicToken,
          institution_id: metadata.institution?.institution_id,
          institution_name: metadata.institution?.name,
          flow_type: selectedFlow,
        });
        onConnected?.(res.connection);
        setSyncConnection(res.connection);
      } catch (err) {
        setErrorMessage(
          err instanceof ApiRequestError
            ? err.detail
            : "Failed to exchange Plaid token."
        );
      }
    },
    [
      connectionId,
      institutionNameForUpdate,
      isUpdateMode,
      onConnected,
      selectedFlow,
    ]
  );

  const handlePlaidExit = React.useCallback<PlaidLinkOnExit>(() => {
    setPlaidToken(null);
  }, []);

  const handleMockConnect = async (inst: MockInstitution) => {
    setExchangingInstId(inst.institution_id);
    setErrorMessage(null);
    try {
      if (isUpdateMode && connectionId) {
        await institutionsApi.triggerSync(connectionId);
        setMockModalOpen(false);
        setSyncConnection({
          id: connectionId,
          institution_id: inst.institution_id,
          institution_name: institutionNameForUpdate ?? inst.institution_name,
          status: "ACTIVE",
          products_enabled: [selectedFlow],
          initial_update_complete: true,
          historical_update_complete: true,
          error_code: null,
          error_message: null,
          last_successful_sync: null,
          account_count: 0,
        });
        return;
      }

      const mockPublicToken = `public-mock-${inst.institution_id}-${Date.now()}`;
      const res = await institutionsApi.exchangeToken({
        public_token: mockPublicToken,
        institution_id: inst.institution_id,
        institution_name: inst.institution_name,
        flow_type: selectedFlow,
      });
      setMockModalOpen(false);
      onConnected?.(res.connection);
      setSyncConnection(res.connection);
    } catch (err) {
      setErrorMessage(
        err instanceof ApiRequestError
          ? err.detail
          : "Mock connection exchange failed."
      );
    } finally {
      setExchangingInstId(null);
    }
  };

  const filteredMockInstitutions = React.useMemo(() => {
    const q = mockSearch.trim().toLowerCase();
    return MOCK_INSTITUTIONS.filter((inst) => {
      if (q && !inst.institution_name.toLowerCase().includes(q)) return false;
      return true;
    });
  }, [mockSearch]);

  const defaultLabel = isUpdateMode
    ? "Fix Connection"
    : flowType === "investments"
    ? "Connect Brokerage"
    : "Connect Bank";

  const resolvedSubtitle =
    subtitle !== undefined
      ? subtitle
      : isUpdateMode
      ? null
      : "with Plaid";

  return (
    <>
      <Button
        variant={variant}
        size={size}
        className={cn(
          resolvedSubtitle && size !== "sm" ? "h-auto py-2" : undefined,
          className
        )}
        isLoading={isCreatingToken}
        onClick={() => void startLinkFlow()}
      >
        {showIcon && !isCreatingToken && (
          <Plus className="h-4 w-4 shrink-0" />
        )}
        {resolvedSubtitle ? (
          size === "sm" ? (
            <span className="inline-flex items-baseline gap-1.5">
              <span>{label ?? defaultLabel}</span>
              <span className="text-[10px] font-medium opacity-75">
                ({resolvedSubtitle})
              </span>
            </span>
          ) : (
            <span className="flex flex-col items-start leading-tight text-left">
              <span>{label ?? defaultLabel}</span>
              <span className="text-[10px] font-medium opacity-75">
                {resolvedSubtitle}
              </span>
            </span>
          )
        ) : (
          <span>{label ?? defaultLabel}</span>
        )}
      </Button>

      {/* Pre-flight Setup Modal when Plaid keys haven't been configured for this household yet */}
      <Modal
        open={setupPromptOpen}
        onClose={() => setSetupPromptOpen(false)}
        title="Set Up Plaid API Keys First"
        description="Connect your own Plaid credentials before linking a live bank or brokerage account."
        maxWidthClass="max-w-lg"
      >
        <div className="space-y-4">
          <div className="flex items-start gap-3 rounded-xl border border-amber-500/30 bg-amber-500/10 p-4 text-xs leading-relaxed text-amber-100">
            <KeyRound className="mt-0.5 h-5 w-5 shrink-0 text-amber-400" />
            <div className="space-y-1.5">
              <p className="font-semibold text-amber-200">
                Plaid credentials are not configured for this household yet.
              </p>
              <p>
                Because Coffer is self-hosted, each household brings
                its own free <strong>Plaid Limited Production</strong> (or
                Sandbox) keys and a permanent HTTPS domain (for OAuth banks like
                Chase, Citi, Fidelity, TD, and Wealthfront).
              </p>
            </div>
          </div>

          <div className="flex flex-col gap-2.5 sm:flex-row sm:flex-wrap sm:items-center sm:justify-between">
            <div className="flex flex-wrap items-center gap-2">
              <Link href="/setup" onClick={() => setSetupPromptOpen(false)}>
                <Button size="md">
                  <KeyRound className="h-4 w-4" />
                  <span>Open Setup &amp; API Keys</span>
                  <ArrowRight className="h-4 w-4" />
                </Button>
              </Link>
              <Link href="/imports" onClick={() => setSetupPromptOpen(false)}>
                <Button variant="secondary" size="md">
                  <Upload className="h-4 w-4" />
                  <span>Import CSV ($0)</span>
                </Button>
              </Link>
            </div>

            {setupConfig?.plaid_mode === "mock" && (
              <Button
                variant="ghost"
                size="sm"
                onClick={() => {
                  setSetupPromptOpen(false);
                  void launchPlaidLinkToken();
                }}
                className="text-slate-400 hover:text-emerald-300"
              >
                Try Mock Demo
              </Button>
            )}
          </div>
        </div>
      </Modal>

      {/* Clean dismissible error modal (never distorts button or header layout) */}
      <Modal
        open={Boolean(errorMessage && !mockModalOpen)}
        onClose={() => setErrorMessage(null)}
        title="Unable to Launch Bank Connection"
        description="Plaid returned an error while initializing Link."
      >
        <div className="space-y-4">
          <div className="flex items-start gap-3 rounded-xl border border-rose-500/35 bg-rose-500/10 p-4 text-sm text-rose-200">
            <AlertCircle className="mt-0.5 h-5 w-5 shrink-0 text-rose-400" />
            <p className="min-w-0 break-words leading-relaxed">{errorMessage}</p>
          </div>
          <div className="flex flex-wrap items-center justify-between gap-2">
            <Link href="/setup" onClick={() => setErrorMessage(null)}>
              <Button variant="ghost" size="sm" className="text-emerald-300">
                <KeyRound className="h-3.5 w-3.5" />
                <span>Check Plaid Keys in Setup</span>
              </Button>
            </Link>
            <div className="flex items-center gap-2">
              <Button variant="secondary" onClick={() => setErrorMessage(null)}>
                Close
              </Button>
              <Button
                onClick={() => {
                  setErrorMessage(null);
                  void startLinkFlow();
                }}
              >
                Try Again
              </Button>
            </div>
          </div>
        </div>
      </Modal>

      {/* Real Plaid Link Launcher (sandbox / production) */}
      {plaidToken && linkMode !== "mock" && (
        <PlaidLinkAutoLauncher
          token={plaidToken}
          onSuccess={handlePlaidSuccess}
          onExit={handlePlaidExit}
        />
      )}

      {/* Built-in Plaid Link Simulator Modal (mode === "mock") */}
      <Modal
        open={mockModalOpen}
        onClose={() => {
          if (!exchangingInstId) setMockModalOpen(false);
        }}
        title={
          isUpdateMode
            ? `Re-authenticate ${institutionNameForUpdate ?? "Institution"}`
            : "Connect Financial Institution"
        }
        description="Local Mock Sandbox Mode — instant zero-API-key bank simulation with realistic 6-month ledger data."
        maxWidthClass="max-w-lg"
      >
        <div className="space-y-4">
          {/* Security Banner */}
          <div className="flex items-center justify-between rounded-xl border border-emerald-500/25 bg-emerald-500/10 px-3.5 py-2.5 text-xs">
            <div className="flex items-center gap-2 text-emerald-200">
              <ShieldCheck className="h-4 w-4 shrink-0 text-emerald-400" />
              <span>Plaid Link Simulator · AES-256-GCM encrypted token</span>
            </div>
            <Badge variant="emerald">MOCK MODE</Badge>
          </div>

          {/* Product Flow Selector (hidden in update mode) */}
          {!isUpdateMode && (
            <div className="grid grid-cols-2 gap-2 rounded-xl border border-slate-800 bg-slate-950/70 p-1">
              <button
                type="button"
                onClick={() => setSelectedFlow("banking")}
                className={cn(
                  "flex items-center justify-center gap-2 rounded-lg px-3 py-2 text-xs font-medium transition-colors",
                  selectedFlow === "banking"
                    ? "bg-slate-800 text-white shadow-sm"
                    : "text-slate-400 hover:text-slate-200"
                )}
              >
                <Landmark className="h-3.5 w-3.5 text-emerald-400" />
                <span>Bank & Credit Cards</span>
              </button>
              <button
                type="button"
                onClick={() => setSelectedFlow("investments")}
                className={cn(
                  "flex items-center justify-center gap-2 rounded-lg px-3 py-2 text-xs font-medium transition-colors",
                  selectedFlow === "investments"
                    ? "bg-slate-800 text-white shadow-sm"
                    : "text-slate-400 hover:text-slate-200"
                )}
              >
                <TrendingUp className="h-3.5 w-3.5 text-sky-400" />
                <span>Brokerage & 401(k)</span>
              </button>
            </div>
          )}

          {/* Search box */}
          <Input
            placeholder="Search institutions (Chase, Amex, BofA, Vanguard)..."
            value={mockSearch}
            onChange={(e) => setMockSearch(e.target.value)}
            leftIcon={<Search className="h-4 w-4" />}
          />

          {errorMessage && (
            <div className="rounded-lg border border-rose-500/35 bg-rose-500/10 px-3 py-2 text-xs text-rose-300">
              {errorMessage}
            </div>
          )}

          {/* Mock Institution Cards */}
          <div className="space-y-2">
            {filteredMockInstitutions.map((inst) => {
              const isSubmitting = exchangingInstId === inst.institution_id;
              return (
                <button
                  key={inst.institution_id}
                  type="button"
                  disabled={Boolean(exchangingInstId)}
                  onClick={() => void handleMockConnect(inst)}
                  className={cn(
                    "group flex w-full items-center justify-between gap-3 rounded-xl border border-slate-800 bg-slate-950/60 p-3.5 text-left transition-all",
                    "hover:border-emerald-500/50 hover:bg-slate-900 disabled:opacity-50"
                  )}
                >
                  <div className="flex min-w-0 items-center gap-3">
                    <div
                      className={cn(
                        "flex h-10 w-10 shrink-0 items-center justify-center rounded-xl border font-mono text-xs font-bold",
                        inst.accentBg,
                        inst.accentText
                      )}
                    >
                      {inst.shortCode}
                    </div>
                    <div className="min-w-0">
                      <div className="flex items-center gap-2">
                        <p className="text-sm font-semibold text-slate-100">
                          {inst.institution_name}
                        </p>
                        {inst.flowTypes.includes("investments") && (
                          <span className="rounded bg-slate-800 px-1.5 py-0.5 text-[10px] text-slate-400">
                            Investments
                          </span>
                        )}
                      </div>
                      <p className="truncate text-xs text-slate-400">
                        {inst.accountsPreview}
                      </p>
                    </div>
                  </div>

                  <div className="shrink-0">
                    {isSubmitting ? (
                      <Badge variant="emerald">Linking...</Badge>
                    ) : (
                      <ArrowRight className="h-4 w-4 text-slate-500 transition-transform group-hover:translate-x-0.5 group-hover:text-emerald-400" />
                    )}
                  </div>
                </button>
              );
            })}

            {filteredMockInstitutions.length === 0 && (
              <div className="flex flex-col items-center justify-center rounded-xl border border-dashed border-slate-800 py-8 text-center">
                <Building2 className="h-6 w-6 text-slate-500" />
                <p className="mt-2 text-xs text-slate-400">
                  No mock institutions matched &ldquo;{mockSearch}&rdquo;
                </p>
              </div>
            )}
          </div>

          <div className="flex items-center justify-between pt-1 text-[11px] text-slate-500">
            <span className="inline-flex items-center gap-1">
              <Lock className="h-3 w-3" /> Credentials never touch Coffer
            </span>
            <span className="inline-flex items-center gap-1 text-emerald-400/90">
              <CheckCircle2 className="h-3 w-3" /> Instant backfill via SSE
            </span>
          </div>
        </div>
      </Modal>

      {/* Live SSE Backfill Stepper Modal */}
      <Modal
        open={Boolean(syncConnection)}
        onClose={() => {
          setSyncConnection(null);
          onSyncComplete?.();
        }}
        title="Syncing Financial Records"
        description="Streaming live backfill progress from the background worker via Server-Sent Events."
        maxWidthClass="max-w-lg"
      >
        {syncConnection && (
          <SyncProgressStepper
            connectionId={syncConnection.id}
            institutionName={syncConnection.institution_name}
            onComplete={() => {
              onSyncComplete?.();
            }}
            onClose={() => {
              setSyncConnection(null);
              onSyncComplete?.();
            }}
          />
        )}
      </Modal>
    </>
  );
}
