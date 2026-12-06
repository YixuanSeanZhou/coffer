"use client";

import * as React from "react";
import { useAuth } from "@/components/AuthProvider";
import type { ChatRole, CompanionAction } from "@/lib/types";

export interface CompanionDateRange {
  startDate?: string;
  endDate?: string;
}

export interface OpenCompanionOptions {
  prompt?: string;
  chartFocus?: string;
  startDate?: string;
  endDate?: string;
}

export interface PendingCompanionPrompt {
  id: number;
  prompt: string;
  chartFocus?: string | null;
  startDate?: string;
  endDate?: string;
}

export interface CompanionConversationItem {
  id: string;
  role: ChatRole;
  content: string;
  createdAt: string;
  modelUsed?: string;
  toolsUsed?: string[];
  actions?: CompanionAction[];
  suggestedPrompts?: string[];
  isError?: boolean;
}

export interface CompanionContextValue {
  isOpen: boolean;
  openCompanion: (options?: OpenCompanionOptions) => void;
  closeCompanion: () => void;
  toggleCompanion: () => void;
  pageDateRange: CompanionDateRange;
  setPageDateRange: (startDate?: string, endDate?: string) => void;
  chartFocus: string | null;
  setChartFocus: (focus: string | null) => void;
  pendingPrompt: PendingCompanionPrompt | null;
  consumePendingPrompt: (id: number) => void;
  messages: CompanionConversationItem[];
  setMessages: React.Dispatch<React.SetStateAction<CompanionConversationItem[]>>;
  resetConversation: () => void;
}

const CompanionContext = React.createContext<CompanionContextValue | undefined>(
  undefined
);

function CompanionProviderInner({ children }: { children: React.ReactNode }) {
  const { user } = useAuth();
  const [isOpen, setIsOpen] = React.useState(false);
  const [pageDateRange, setPageDateRangeState] =
    React.useState<CompanionDateRange>({});
  const [chartFocus, setChartFocus] = React.useState<string | null>(null);
  const [pendingPrompt, setPendingPrompt] =
    React.useState<PendingCompanionPrompt | null>(null);
  const [messages, setMessages] = React.useState<CompanionConversationItem[]>(
    []
  );

  const promptSeqRef = React.useRef(0);
  const previousUserIdRef = React.useRef<string | null>(user?.id ?? null);

  // Reset conversation & close drawer if the authenticated user changes or signs out
  React.useEffect(() => {
    const currentUserId = user?.id ?? null;
    if (previousUserIdRef.current !== currentUserId) {
      previousUserIdRef.current = currentUserId;
      setMessages([]);
      setPendingPrompt(null);
      setChartFocus(null);
      setIsOpen(false);
    }
  }, [user?.id]);

  const setPageDateRange = React.useCallback(
    (startDate?: string, endDate?: string) => {
      setPageDateRangeState((prev) => {
        if (prev.startDate === startDate && prev.endDate === endDate) {
          return prev;
        }
        return { startDate, endDate };
      });
    },
    []
  );

  const openCompanion = React.useCallback((options?: OpenCompanionOptions) => {
    setIsOpen(true);

    if (options?.startDate !== undefined || options?.endDate !== undefined) {
      setPageDateRangeState((prev) => {
        const nextStart = options.startDate ?? prev.startDate;
        const nextEnd = options.endDate ?? prev.endDate;
        if (prev.startDate === nextStart && prev.endDate === nextEnd) {
          return prev;
        }
        return { startDate: nextStart, endDate: nextEnd };
      });
    }

    if (options?.chartFocus !== undefined) {
      setChartFocus(options.chartFocus);
    }

    const trimmedPrompt = options?.prompt?.trim();
    if (trimmedPrompt) {
      promptSeqRef.current += 1;
      setPendingPrompt({
        id: promptSeqRef.current,
        prompt: trimmedPrompt,
        chartFocus: options?.chartFocus ?? null,
        startDate: options?.startDate,
        endDate: options?.endDate,
      });
    }
  }, []);

  const closeCompanion = React.useCallback(() => {
    setIsOpen(false);
  }, []);

  const toggleCompanion = React.useCallback(() => {
    setIsOpen((prev) => !prev);
  }, []);

  const consumePendingPrompt = React.useCallback((id: number) => {
    setPendingPrompt((prev) => (prev?.id === id ? null : prev));
  }, []);

  const resetConversation = React.useCallback(() => {
    setMessages([]);
    setPendingPrompt(null);
    setChartFocus(null);
  }, []);

  const value = React.useMemo<CompanionContextValue>(
    () => ({
      isOpen,
      openCompanion,
      closeCompanion,
      toggleCompanion,
      pageDateRange,
      setPageDateRange,
      chartFocus,
      setChartFocus,
      pendingPrompt,
      consumePendingPrompt,
      messages,
      setMessages,
      resetConversation,
    }),
    [
      isOpen,
      openCompanion,
      closeCompanion,
      toggleCompanion,
      pageDateRange,
      setPageDateRange,
      chartFocus,
      pendingPrompt,
      consumePendingPrompt,
      messages,
      resetConversation,
    ]
  );

  return (
    <CompanionContext.Provider value={value}>
      {children}
    </CompanionContext.Provider>
  );
}

/**
 * Provides global AI Companion state. Safe to nest: if an ancestor provider
 * already exists (e.g. in RootLayout), inner mounts reuse the shared state
 * so conversations stay intact across route changes.
 */
export function CompanionProvider({ children }: { children: React.ReactNode }) {
  const existing = React.useContext(CompanionContext);
  if (existing) {
    return <>{children}</>;
  }
  return <CompanionProviderInner>{children}</CompanionProviderInner>;
}

export function useCompanion(): CompanionContextValue {
  const ctx = React.useContext(CompanionContext);
  if (!ctx) {
    throw new Error("useCompanion must be used within a CompanionProvider");
  }
  return ctx;
}
