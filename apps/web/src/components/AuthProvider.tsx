"use client";

import * as React from "react";
import { usePathname, useRouter } from "next/navigation";
import { authApi } from "@/lib/api";
import type { AuthResponse, HouseholdOut, UserOut } from "@/lib/types";

const AUTH_ONLY_PUBLIC_ROUTES = new Set(["/login", "/register"]);
const OPEN_ROUTES = new Set(["/setup"]);

interface AuthContextValue {
  user: UserOut | null;
  household: HouseholdOut | null;
  isLoading: boolean;
  isAuthenticated: boolean;
  refreshAuth: () => Promise<void>;
  setAuthSession: (session: AuthResponse) => void;
  logout: () => Promise<void>;
}

const AuthContext = React.createContext<AuthContextValue | undefined>(
  undefined
);

export function AuthProvider({ children }: { children: React.ReactNode }) {
  const router = useRouter();
  const pathname = usePathname();

  const [user, setUser] = React.useState<UserOut | null>(null);
  const [household, setHousehold] = React.useState<HouseholdOut | null>(null);
  const [isLoading, setIsLoading] = React.useState<boolean>(true);

  const refreshAuth = React.useCallback(async () => {
    try {
      const data = await authApi.me();
      setUser(data.user);
      setHousehold(data.household);
    } catch {
      setUser(null);
      setHousehold(null);
    } finally {
      setIsLoading(false);
    }
  }, []);

  React.useEffect(() => {
    void refreshAuth();
  }, [refreshAuth]);

  const isAuthOnlyPublicRoute = AUTH_ONLY_PUBLIC_ROUTES.has(pathname);
  const isOpenRoute = OPEN_ROUTES.has(pathname);
  const isAuthenticated = Boolean(user && household);

  React.useEffect(() => {
    if (isLoading) return;
    if (!isAuthenticated && !isAuthOnlyPublicRoute && !isOpenRoute) {
      router.replace("/login");
    } else if (isAuthenticated && isAuthOnlyPublicRoute) {
      router.replace("/");
    }
  }, [isLoading, isAuthenticated, isAuthOnlyPublicRoute, isOpenRoute, router]);

  const setAuthSession = React.useCallback((session: AuthResponse) => {
    setUser(session.user);
    setHousehold(session.household);
    setIsLoading(false);
  }, []);

  const logout = React.useCallback(async () => {
    try {
      await authApi.logout();
    } finally {
      setUser(null);
      setHousehold(null);
      router.replace("/login");
    }
  }, [router]);

  const value = React.useMemo<AuthContextValue>(
    () => ({
      user,
      household,
      isLoading,
      isAuthenticated,
      refreshAuth,
      setAuthSession,
      logout,
    }),
    [
      user,
      household,
      isLoading,
      isAuthenticated,
      refreshAuth,
      setAuthSession,
      logout,
    ]
  );

  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>;
}

export function useAuth(): AuthContextValue {
  const ctx = React.useContext(AuthContext);
  if (!ctx) {
    throw new Error("useAuth must be used within an AuthProvider");
  }
  return ctx;
}
