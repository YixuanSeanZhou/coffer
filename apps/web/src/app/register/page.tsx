"use client";

import * as React from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import {
  AlertCircle,
  ArrowRight,
  Home,
  Lock,
  Mail,
  ShieldCheck,
  User,
  Wallet,
} from "lucide-react";
import { ApiRequestError, authApi } from "@/lib/api";
import { useAuth } from "@/components/AuthProvider";
import { GoogleSignInButton } from "@/components/auth/GoogleSignInButton";
import { Button } from "@/components/ui/Button";
import {
  Card,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
} from "@/components/ui/Card";
import { Input } from "@/components/ui/Input";

export default function RegisterPage() {
  const router = useRouter();
  const { setAuthSession } = useAuth();

  const [displayName, setDisplayName] = React.useState("");
  const [householdName, setHouseholdName] = React.useState("");
  const [email, setEmail] = React.useState("");
  const [password, setPassword] = React.useState("");
  const [error, setError] = React.useState<string | null>(null);
  const [isSubmitting, setIsSubmitting] = React.useState(false);

  const handleSubmit = async (event: React.FormEvent) => {
    event.preventDefault();
    setError(null);

    if (password.length < 8) {
      setError("Password must be at least 8 characters long.");
      return;
    }

    setIsSubmitting(true);
    try {
      const session = await authApi.register({
        email: email.trim(),
        password,
        display_name: displayName.trim(),
        ...(householdName.trim()
          ? { household_name: householdName.trim() }
          : {}),
      });
      setAuthSession(session);
      router.replace("/");
    } catch (err) {
      setError(
        err instanceof ApiRequestError
          ? err.detail
          : "Unable to create account. Please try again."
      );
    } finally {
      setIsSubmitting(false);
    }
  };

  return (
    <div className="relative flex min-h-screen flex-col items-center justify-center overflow-hidden bg-slate-950 px-4 py-12">
      <div className="pointer-events-none absolute -top-40 left-1/2 h-[420px] w-[720px] -translate-x-1/2 rounded-full bg-emerald-500/10 blur-[120px]" />

      <div className="relative z-10 w-full max-w-md space-y-6">
        <div className="flex flex-col items-center text-center">
          <div className="flex h-12 w-12 items-center justify-center rounded-2xl bg-gradient-to-br from-emerald-400 to-emerald-600 text-slate-950 shadow-glow">
            <Wallet className="h-6 w-6 stroke-[2.25]" />
          </div>
          <h1 className="mt-4 text-2xl font-bold tracking-tight text-white">
            Create your Coffer
          </h1>
          <p className="mt-1 text-sm text-slate-400">
            Set up your private household workspace in seconds
          </p>
        </div>

        <Card className="border-slate-800/90 bg-slate-900/85">
          <CardHeader>
            <CardTitle>Household & Account Setup</CardTitle>
            <CardDescription>
              Connect banking or test instantly with the built-in mock sandbox.
            </CardDescription>
          </CardHeader>

          <CardContent>
            <div className="space-y-4">
              <GoogleSignInButton
                label="Sign up with Google"
                dividerLabel="or register with email"
              />

              <form onSubmit={handleSubmit} className="space-y-4">
              {error && (
                <div className="flex items-start gap-2.5 rounded-xl border border-rose-500/35 bg-rose-500/10 px-3.5 py-2.5 text-xs text-rose-200">
                  <AlertCircle className="mt-0.5 h-4 w-4 shrink-0 text-rose-400" />
                  <span>{error}</span>
                </div>
              )}

              <Input
                label="Your name"
                type="text"
                autoComplete="name"
                required
                placeholder="Alex Morgan"
                value={displayName}
                onChange={(e) => setDisplayName(e.target.value)}
                leftIcon={<User className="h-4 w-4" />}
              />

              <Input
                label="Household name (optional)"
                type="text"
                placeholder="Morgan Household"
                value={householdName}
                onChange={(e) => setHouseholdName(e.target.value)}
                leftIcon={<Home className="h-4 w-4" />}
              />

              <Input
                label="Email address"
                type="email"
                autoComplete="email"
                required
                placeholder="alex@household.io"
                value={email}
                onChange={(e) => setEmail(e.target.value)}
                leftIcon={<Mail className="h-4 w-4" />}
              />

              <Input
                label="Password"
                type="password"
                autoComplete="new-password"
                required
                minLength={8}
                placeholder="Minimum 8 characters"
                value={password}
                onChange={(e) => setPassword(e.target.value)}
                leftIcon={<Lock className="h-4 w-4" />}
              />

              <Button
                type="submit"
                size="lg"
                className="w-full"
                isLoading={isSubmitting}
              >
                <span>Create Household Workspace</span>
                {!isSubmitting && <ArrowRight className="h-4 w-4" />}
              </Button>
              </form>
            </div>

            <div className="mt-6 border-t border-slate-800/80 pt-4 text-center text-xs text-slate-400">
              Already have an account?{" "}
              <Link
                href="/login"
                className="font-semibold text-emerald-400 transition-colors hover:text-emerald-300"
              >
                Sign in instead
              </Link>
            </div>
          </CardContent>
        </Card>

        <div className="flex flex-col items-center gap-2 text-center">
          <Link
            href="/setup"
            className="inline-flex items-center gap-1.5 rounded-full border border-emerald-500/30 bg-emerald-500/10 px-3.5 py-1.5 text-xs font-medium text-emerald-300 transition-colors hover:border-emerald-400/50 hover:bg-emerald-500/20"
          >
            <span>Read the Self-Hosted Setup &amp; Cost Guide</span>
            <ArrowRight className="h-3.5 w-3.5" />
          </Link>
          <div className="flex items-center justify-center gap-2 text-[11px] text-slate-500">
            <ShieldCheck className="h-3.5 w-3.5 text-emerald-500/80" />
            <span>Strict household tenant isolation · Bring your own API keys</span>
          </div>
        </div>
      </div>
    </div>
  );
}
