"use client";

import * as React from "react";
import { useRouter } from "next/navigation";
import {
  usePlaidLink,
  type PlaidLinkOnExit,
  type PlaidLinkOnSuccess,
} from "react-plaid-link";
import { AlertCircle, CheckCircle2, Loader2, ShieldCheck } from "lucide-react";
import { institutionsApi, ApiRequestError } from "@/lib/api";
import type { FlowType, InstitutionConnectionOut } from "@/lib/types";
import { useCurrency } from "@/components/CurrencyProvider";
import { AppShell } from "@/components/layout/AppShell";
import { Button } from "@/components/ui/Button";
import { Card } from "@/components/ui/Card";
import { SyncProgressStepper } from "@/components/plaid/SyncProgressStepper";

interface StoredOAuthState {
  link_token: string;
  flow_type: FlowType;
  connection_id: string | null;
  institution_name: string | null;
}

function OAuthPlaidResumer({
  state,
  receivedRedirectUri,
  onSuccess,
  onExit,
}: {
  state: StoredOAuthState;
  receivedRedirectUri: string;
  onSuccess: PlaidLinkOnSuccess;
  onExit: PlaidLinkOnExit;
}) {
  const openedRef = React.useRef(false);
  const { open, ready } = usePlaidLink({
    token: state.link_token,
    receivedRedirectUri,
    onSuccess,
    onExit,
  });

  React.useEffect(() => {
    if (ready && !openedRef.current) {
      openedRef.current = true;
      open();
    }
  }, [ready, open]);

  return null;
}

export default function OAuthCallbackPage() {
  const router = useRouter();
  const { refreshCurrencies } = useCurrency();
  const [oauthState, setOAuthState] = React.useState<StoredOAuthState | null>(
    null
  );
  const [receivedUri, setReceivedUri] = React.useState<string>("");
  const [status, setStatus] = React.useState<
    "loading" | "resuming" | "exchanging" | "syncing" | "error"
  >("loading");
  const [errorMsg, setErrorMsg] = React.useState<string | null>(null);
  const [syncConnection, setSyncConnection] =
    React.useState<InstitutionConnectionOut | null>(null);

  React.useEffect(() => {
    const raw = window.sessionStorage.getItem("plaid_oauth_state");
    if (!raw) {
      setStatus("error");
      setErrorMsg(
        "OAuth session expired or was started in another tab. Please restart bank connection from Accounts."
      );
      return;
    }
    try {
      const parsed = JSON.parse(raw) as StoredOAuthState;
      if (!parsed.link_token) {
        throw new Error("Missing link_token");
      }
      setOAuthState(parsed);
      setReceivedUri(window.location.href);
      setStatus("resuming");
    } catch {
      setStatus("error");
      setErrorMsg("Invalid OAuth state. Please try connecting your bank again.");
    }
  }, []);

  const handleSuccess = React.useCallback<PlaidLinkOnSuccess>(
    async (publicToken, metadata) => {
      if (!oauthState) return;
      window.sessionStorage.removeItem("plaid_oauth_state");
      setStatus("exchanging");
      try {
        if (oauthState.connection_id) {
          await institutionsApi.triggerSync(oauthState.connection_id);
          setSyncConnection({
            id: oauthState.connection_id,
            institution_id: metadata.institution?.institution_id ?? null,
            institution_name:
              metadata.institution?.name ??
              oauthState.institution_name ??
              "Institution",
            status: "ACTIVE",
            products_enabled: [oauthState.flow_type],
            initial_update_complete: true,
            historical_update_complete: true,
            error_code: null,
            error_message: null,
            last_successful_sync: null,
            account_count: 0,
          });
          setStatus("syncing");
          return;
        }

        const res = await institutionsApi.exchangeToken({
          public_token: publicToken,
          institution_id: metadata.institution?.institution_id,
          institution_name: metadata.institution?.name,
          flow_type: oauthState.flow_type,
        });
        setSyncConnection(res.connection);
        setStatus("syncing");
      } catch (err) {
        setStatus("error");
        setErrorMsg(
          err instanceof ApiRequestError
            ? err.detail
            : "Failed to complete bank authorization."
        );
      }
    },
    [oauthState]
  );

  const handleExit = React.useCallback<PlaidLinkOnExit>((err) => {
    window.sessionStorage.removeItem("plaid_oauth_state");
    if (err) {
      setStatus("error");
      setErrorMsg(
        err.display_message || err.error_message || "Bank authorization cancelled."
      );
    } else {
      router.replace("/accounts");
    }
  }, [router]);

  return (
    <AppShell>
      <div className="mx-auto max-w-lg py-16">
        {syncConnection ? (
          <SyncProgressStepper
            connectionId={syncConnection.id}
            institutionName={syncConnection.institution_name}
            onClose={() => {
              void refreshCurrencies();
              router.push("/");
            }}
            onComplete={() => {
              void refreshCurrencies();
              router.push("/");
            }}
          />
        ) : (
          <Card className="p-8 text-center">
            {status === "error" ? (
              <div className="space-y-4">
                <div className="mx-auto flex h-12 w-12 items-center justify-center rounded-full bg-rose-500/15 text-rose-400">
                  <AlertCircle className="h-6 w-6" />
                </div>
                <h2 className="text-lg font-semibold text-slate-100">
                  Authorization Incomplete
                </h2>
                <p className="text-sm text-slate-400">{errorMsg}</p>
                <div className="pt-2">
                  <Button onClick={() => router.push("/accounts")}>
                    Back to Accounts
                  </Button>
                </div>
              </div>
            ) : status === "syncing" ? (
              <div className="space-y-4">
                <div className="mx-auto flex h-12 w-12 items-center justify-center rounded-full bg-emerald-500/15 text-emerald-400">
                  <CheckCircle2 className="h-6 w-6" />
                </div>
                <h2 className="text-lg font-semibold text-slate-100">
                  Bank Connected!
                </h2>
                <p className="text-sm text-slate-400">
                  Importing your accounts and transaction history securely...
                </p>
              </div>
            ) : (
              <div className="space-y-4">
                <div className="mx-auto flex h-12 w-12 items-center justify-center rounded-full bg-emerald-500/15 text-emerald-400">
                  <Loader2 className="h-6 w-6 animate-spin" />
                </div>
                <h2 className="text-lg font-semibold text-slate-100">
                  {status === "exchanging"
                    ? "Securing Encrypted Connection..."
                    : "Completing Bank OAuth Handshake..."}
                </h2>
                <p className="flex items-center justify-center gap-1.5 text-xs text-slate-400">
                  <ShieldCheck className="h-4 w-4 text-emerald-400" />
                  Verified via Plaid Link OAuth
                </p>
              </div>
            )}
          </Card>
        )}
      </div>

      {status === "resuming" && oauthState && receivedUri && (
        <OAuthPlaidResumer
          state={oauthState}
          receivedRedirectUri={receivedUri}
          onSuccess={handleSuccess}
          onExit={handleExit}
        />
      )}
    </AppShell>
  );
}
