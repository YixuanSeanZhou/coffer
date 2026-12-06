"use client";

import * as React from "react";
import { Loader2 } from "lucide-react";
import { authApi } from "@/lib/api";

function GoogleLogo({ className }: { className?: string }) {
  return (
    <svg
      className={className}
      viewBox="0 0 24 24"
      aria-hidden="true"
      focusable="false"
    >
      <path
        fill="#4285F4"
        d="M23.49 12.27c0-.79-.07-1.54-.2-2.27H12v4.51h6.47a5.54 5.54 0 0 1-2.4 3.63v3.02h3.88c2.27-2.09 3.54-5.17 3.54-8.89z"
      />
      <path
        fill="#34A853"
        d="M12 24c3.24 0 5.95-1.07 7.94-2.91l-3.88-3.02c-1.07.72-2.45 1.15-4.06 1.15-3.12 0-5.77-2.11-6.72-4.96H1.28v3.12A12 12 0 0 0 12 24z"
      />
      <path
        fill="#FBBC05"
        d="M5.28 14.26A7.2 7.2 0 0 1 4.9 12c0-.79.14-1.56.38-2.26V6.62H1.28A12 12 0 0 0 0 12c0 1.94.46 3.77 1.28 5.38l4-3.12z"
      />
      <path
        fill="#EA4335"
        d="M12 4.78c1.76 0 3.34.61 4.58 1.8l3.43-3.43C17.95 1.19 15.24 0 12 0A12 12 0 0 0 1.28 6.62l4 3.12C6.23 6.89 8.88 4.78 12 4.78z"
      />
    </svg>
  );
}

export interface GoogleSignInButtonProps {
  label?: string;
  dividerLabel?: string;
}

/**
 * Renders Google OAuth 2.0 sign-in ONLY when the server explicitly enables it
 * (`ENABLE_GOOGLE_AUTH=true` + Google OAuth client keys configured).
 * Hidden by default for frictionless self-hosted email/password setups.
 */
export function GoogleSignInButton({
  label = "Continue with Google",
  dividerLabel,
}: GoogleSignInButtonProps) {
  const [googleEnabled, setGoogleEnabled] = React.useState<boolean>(false);
  const [isRedirecting, setIsRedirecting] = React.useState(false);

  React.useEffect(() => {
    let active = true;
    authApi
      .providers()
      .then((res) => {
        if (active) setGoogleEnabled(Boolean(res.google_enabled));
      })
      .catch(() => {
        if (active) setGoogleEnabled(false);
      });
    return () => {
      active = false;
    };
  }, []);

  if (!googleEnabled) {
    return null;
  }

  const handleClick = () => {
    setIsRedirecting(true);
    window.location.href = authApi.googleLoginUrl;
  };

  return (
    <div className="space-y-4">
      <button
        type="button"
        onClick={handleClick}
        disabled={isRedirecting}
        className="flex w-full items-center justify-center gap-3 rounded-xl border border-slate-700/90 bg-slate-800/80 px-4 py-2.5 text-sm font-medium text-slate-100 transition-all hover:border-slate-600 hover:bg-slate-800 focus:outline-none focus:ring-2 focus:ring-emerald-500/50 disabled:cursor-not-allowed disabled:opacity-60"
      >
        {isRedirecting ? (
          <Loader2 className="h-4 w-4 animate-spin text-emerald-400" />
        ) : (
          <GoogleLogo className="h-4 w-4 shrink-0" />
        )}
        <span>{isRedirecting ? "Redirecting to Google..." : label}</span>
      </button>

      {dividerLabel && (
        <div className="relative flex items-center py-1">
          <div className="flex-grow border-t border-slate-800" />
          <span className="mx-3 shrink text-[11px] font-medium uppercase tracking-wider text-slate-500">
            {dividerLabel}
          </span>
          <div className="flex-grow border-t border-slate-800" />
        </div>
      )}
    </div>
  );
}
