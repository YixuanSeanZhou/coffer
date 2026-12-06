"use client";

import * as React from "react";
import {
  AlertCircle,
  Calendar,
  CheckCircle2,
  Database,
  Loader2,
  Radio,
  Sparkles,
} from "lucide-react";
import { institutionsApi } from "@/lib/api";
import { formatDate, formatRelativeTime } from "@/lib/format";
import type { SyncProgressEvent, SyncStage } from "@/lib/types";
import { cn } from "@/lib/utils";
import { Badge } from "@/components/ui/Badge";
import { Button } from "@/components/ui/Button";

interface StepConfig {
  stage: Exclude<SyncStage, "ERROR">;
  title: string;
  description: string;
}

const SYNC_STEPS: StepConfig[] = [
  {
    stage: "CONNECTING",
    title: "Establishing Secure Connection",
    description: "Activating encrypted institution channel & webhooks",
  },
  {
    stage: "INITIAL_SYNC",
    title: "Initial Activity Sync",
    description: "Pulling recent ~30 days of transactions & balances",
  },
  {
    stage: "HISTORICAL_BACKFILL",
    title: "Historical Backfill",
    description: "Fetching up to 24 months of historical ledger records",
  },
  {
    stage: "ENRICHING",
    title: "Enriching & Transfer Pairing",
    description: "Categorizing merchants and pairing internal transfers",
  },
  {
    stage: "COMPLETE",
    title: "Sync Complete",
    description: "Accounts, cash flow, and net worth snapshots are ready",
  },
];

const STAGE_ORDER: Record<SyncStage, number> = {
  CONNECTING: 0,
  INITIAL_SYNC: 1,
  HISTORICAL_BACKFILL: 2,
  ENRICHING: 3,
  COMPLETE: 4,
  ERROR: -1,
};

export interface SyncProgressStepperProps {
  connectionId: string;
  institutionName?: string;
  onComplete?: (event: SyncProgressEvent) => void;
  onClose?: () => void;
}

export function SyncProgressStepper({
  connectionId,
  institutionName,
  onComplete,
  onClose,
}: SyncProgressStepperProps) {
  const [event, setEvent] = React.useState<SyncProgressEvent>({
    connection_id: connectionId,
    stage: "CONNECTING",
    transactions_imported: 0,
    oldest_date_fetched: null,
    updated_at: new Date().toISOString(),
  });
  const [streamStatus, setStreamStatus] = React.useState<
    "connecting" | "live" | "closed" | "reconnecting"
  >("connecting");
  const [retryNonce, setRetryNonce] = React.useState(0);

  const onCompleteRef = React.useRef(onComplete);
  onCompleteRef.current = onComplete;

  React.useEffect(() => {
    let closedByTerminalState = false;
    setStreamStatus("connecting");

    const url = institutionsApi.getSyncProgressUrl(connectionId);
    const source = new EventSource(url, { withCredentials: true });

    source.onopen = () => {
      setStreamStatus("live");
    };

    source.onmessage = (msg) => {
      try {
        const parsed = JSON.parse(msg.data) as SyncProgressEvent;
        setEvent(parsed);
        setStreamStatus("live");

        if (parsed.stage === "COMPLETE") {
          closedByTerminalState = true;
          setStreamStatus("closed");
          source.close();
          onCompleteRef.current?.(parsed);
        } else if (parsed.stage === "ERROR") {
          closedByTerminalState = true;
          setStreamStatus("closed");
          source.close();
        }
      } catch {
        // Ignore non-JSON heartbeat payloads
      }
    };

    source.onerror = () => {
      if (closedByTerminalState) return;
      if (source.readyState === EventSource.CLOSED) {
        setStreamStatus("closed");
      } else {
        setStreamStatus("reconnecting");
      }
    };

    return () => {
      source.close();
    };
  }, [connectionId, retryNonce]);

  const currentIndex = STAGE_ORDER[event.stage];
  const isError = event.stage === "ERROR";
  const isComplete = event.stage === "COMPLETE";

  const handleManualRetry = async () => {
    try {
      await institutionsApi.triggerSync(connectionId);
      setEvent((prev) => ({
        ...prev,
        stage: "CONNECTING",
        error_message: null,
        updated_at: new Date().toISOString(),
      }));
      setRetryNonce((n) => n + 1);
    } catch {
      setRetryNonce((n) => n + 1);
    }
  };

  return (
    <div className="space-y-5">
      {/* Header status strip */}
      <div className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-slate-800 bg-slate-950/70 px-4 py-3">
        <div className="min-w-0">
          <p className="text-xs font-medium uppercase tracking-wider text-slate-400">
            Live Ingestion Pipeline
          </p>
          <p className="truncate text-sm font-semibold text-slate-100">
            {institutionName || "Connected Institution"}
          </p>
        </div>

        <div className="flex items-center gap-2">
          {isComplete ? (
            <Badge variant="emerald">
              <CheckCircle2 className="h-3 w-3" />
              Complete
            </Badge>
          ) : isError ? (
            <Badge variant="rose">
              <AlertCircle className="h-3 w-3" />
              Error
            </Badge>
          ) : (
            <Badge variant={streamStatus === "reconnecting" ? "amber" : "sky"}>
              <Radio
                className={cn(
                  "h-3 w-3",
                  streamStatus === "live" && "animate-pulse"
                )}
              />
              {streamStatus === "reconnecting" ? "Reconnecting" : "Live SSE"}
            </Badge>
          )}
        </div>
      </div>

      {/* Live Factual Counters */}
      <div className="grid grid-cols-2 gap-3">
        <div className="rounded-xl border border-slate-800/80 bg-slate-950/60 p-3.5">
          <div className="flex items-center gap-1.5 text-xs text-slate-400">
            <Database className="h-3.5 w-3.5 text-emerald-400" />
            <span>Transactions Imported</span>
          </div>
          <p className="mt-1.5 font-mono text-2xl font-semibold tabular-nums text-slate-100">
            {event.transactions_imported.toLocaleString()}
          </p>
        </div>

        <div className="rounded-xl border border-slate-800/80 bg-slate-950/60 p-3.5">
          <div className="flex items-center gap-1.5 text-xs text-slate-400">
            <Calendar className="h-3.5 w-3.5 text-sky-400" />
            <span>Oldest Date Fetched</span>
          </div>
          <p className="mt-1.5 font-mono text-lg font-semibold tabular-nums text-slate-100">
            {event.oldest_date_fetched
              ? formatDate(event.oldest_date_fetched, "medium")
              : "Fetching..."}
          </p>
        </div>
      </div>

      {/* Deterministic 5-Stage Stepper */}
      <ol className="space-y-2.5">
        {SYNC_STEPS.map((step, idx) => {
          const isStepCompleted =
            !isError && (isComplete || idx < currentIndex);
          const isStepActive = !isError && !isComplete && idx === currentIndex;

          return (
            <li
              key={step.stage}
              className={cn(
                "flex items-start gap-3 rounded-xl border px-3.5 py-2.5 transition-colors",
                isStepActive
                  ? "border-emerald-500/40 bg-emerald-500/10"
                  : isStepCompleted
                  ? "border-slate-800/70 bg-slate-900/50"
                  : "border-slate-800/40 bg-slate-950/30 opacity-60"
              )}
            >
              <div className="mt-0.5 shrink-0">
                {isStepCompleted ? (
                  <CheckCircle2 className="h-5 w-5 text-emerald-400" />
                ) : isStepActive ? (
                  <Loader2 className="h-5 w-5 animate-spin text-emerald-400" />
                ) : (
                  <div className="flex h-5 w-5 items-center justify-center rounded-full border border-slate-700 text-[10px] font-medium text-slate-500">
                    {idx + 1}
                  </div>
                )}
              </div>

              <div className="min-w-0 flex-1">
                <div className="flex items-center justify-between gap-2">
                  <p
                    className={cn(
                      "text-sm font-medium",
                      isStepActive || isStepCompleted
                        ? "text-slate-100"
                        : "text-slate-400"
                    )}
                  >
                    {step.title}
                  </p>
                  {isStepActive && (
                    <span className="text-[11px] font-medium text-emerald-300">
                      In Progress
                    </span>
                  )}
                </div>
                <p className="mt-0.5 text-xs text-slate-400">
                  {step.description}
                </p>
              </div>
            </li>
          );
        })}
      </ol>

      {/* Error callout */}
      {isError && (
        <div className="rounded-xl border border-rose-500/35 bg-rose-500/10 p-3.5 text-xs text-rose-200">
          <div className="flex items-start gap-2.5">
            <AlertCircle className="mt-0.5 h-4 w-4 shrink-0 text-rose-400" />
            <div className="space-y-1">
              <p className="font-semibold text-rose-200">Sync encountered an error</p>
              <p className="text-rose-300/90">
                {event.error_message ||
                  "Unable to complete institution sync. You can retry safely without creating duplicate transactions."}
              </p>
            </div>
          </div>
        </div>
      )}

      {/* Footer actions */}
      <div className="flex items-center justify-between border-t border-slate-800/80 pt-4">
        <p className="text-[11px] text-slate-500">
          Updated {formatRelativeTime(event.updated_at)}
        </p>

        <div className="flex items-center gap-2">
          {isError && (
            <Button variant="secondary" size="sm" onClick={handleManualRetry}>
              Retry Sync
            </Button>
          )}
          {onClose && (
            <Button
              variant={isComplete ? "primary" : "outline"}
              size="sm"
              onClick={onClose}
            >
              {isComplete ? (
                <>
                  <Sparkles className="h-3.5 w-3.5" />
                  View Ledger
                </>
              ) : (
                "Continue in Background"
              )}
            </Button>
          )}
        </div>
      </div>
    </div>
  );
}
