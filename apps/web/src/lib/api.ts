import type {
  AccountOut,
  AccountsResponse,
  AssistantChatRequest,
  AssistantChatResponse,
  AssistantStatusOut,
  AuthProvidersOut,
  AuthResponse,
  CashFlowAnalyticsResponse,
  CashFlowGranularity,
  CategoriesResponse,
  CategoryOut,
  CreateCategoryRequest,
  CsvCommitRequest,
  CsvCommitResponse,
  CsvPresetsResponse,
  CsvPreviewRequest,
  CsvPreviewResponse,
  DisconnectInstitutionResponse,
  ExchangeTokenRequest,
  ExchangeTokenResponse,
  InstitutionsResponse,
  IntegrationSettingsOut,
  IntegrationSettingsUpdate,
  IntegrationTestResult,
  InvestmentTransactionsQuery,
  InvestmentTransactionsResponse,
  LinkTokenRequest,
  LinkTokenResponse,
  LoginRequest,
  NetWorthAnalyticsResponse,
  PortfolioResponse,
  RegisterRequest,
  RunEnrichmentResponse,
  SankeyNodeTransactionsResponse,
  SyncInvestmentsRequest,
  SyncInvestmentsResponse,
  TransactionOut,
  TransactionsQuery,
  TransactionsResponse,
  TriggerSyncResponse,
  UpdateAccountRequest,
  UpdateTransactionRequest,
} from "./types";

const API_BASE = "/api/v1";

export class ApiRequestError extends Error {
  status: number;
  detail: string;

  constructor(status: number, detail: string) {
    super(detail);
    this.name = "ApiRequestError";
    this.status = status;
    this.detail = detail;
  }
}

function buildQueryString(
  params: Record<string, string | number | boolean | undefined | null>
): string {
  const search = new URLSearchParams();
  for (const [key, value] of Object.entries(params)) {
    if (value === undefined || value === null || value === "") continue;
    search.set(key, String(value));
  }
  const serialized = search.toString();
  return serialized ? `?${serialized}` : "";
}

async function parseErrorDetail(res: Response): Promise<string> {
  try {
    const body = await res.json();
    if (typeof body?.detail === "string") {
      return body.detail;
    }
    if (Array.isArray(body?.detail)) {
      return body.detail
        .map((item: { msg?: string; loc?: string[] }) =>
          item?.msg ? `${item.loc?.slice(-1)[0] ?? "Field"}: ${item.msg}` : JSON.stringify(item)
        )
        .join("; ");
    }
    if (typeof body?.message === "string") {
      return body.message;
    }
  } catch {
    // Non-JSON response body
  }
  return res.statusText || `Request failed (${res.status})`;
}

export async function apiFetch<T>(
  path: string,
  options: RequestInit = {}
): Promise<T> {
  const headers = new Headers(options.headers);
  if (
    options.body !== undefined &&
    !(options.body instanceof FormData) &&
    !headers.has("Content-Type")
  ) {
    headers.set("Content-Type", "application/json");
  }

  const response = await fetch(`${API_BASE}${path}`, {
    ...options,
    headers,
    credentials: "include",
  });

  if (!response.ok) {
    const detail = await parseErrorDetail(response);
    throw new ApiRequestError(response.status, detail);
  }

  if (response.status === 204) {
    return undefined as T;
  }

  return (await response.json()) as T;
}

// ---------------------------------------------------------------------------
// Auth API
// ---------------------------------------------------------------------------

export const authApi = {
  register(payload: RegisterRequest): Promise<AuthResponse> {
    return apiFetch<AuthResponse>("/auth/register", {
      method: "POST",
      body: JSON.stringify(payload),
    });
  },
  login(payload: LoginRequest): Promise<AuthResponse> {
    return apiFetch<AuthResponse>("/auth/login", {
      method: "POST",
      body: JSON.stringify(payload),
    });
  },
  logout(): Promise<void> {
    return apiFetch<void>("/auth/logout", {
      method: "POST",
    });
  },
  me(): Promise<AuthResponse> {
    return apiFetch<AuthResponse>("/auth/me", {
      method: "GET",
      cache: "no-store",
    });
  },
  providers(): Promise<AuthProvidersOut> {
    return apiFetch<AuthProvidersOut>("/auth/providers", {
      method: "GET",
      cache: "no-store",
    });
  },
  googleLoginUrl: `${API_BASE}/auth/google/login`,
};

// ---------------------------------------------------------------------------
// Institutions & Sync API
// ---------------------------------------------------------------------------

export const institutionsApi = {
  list(): Promise<InstitutionsResponse> {
    return apiFetch<InstitutionsResponse>("/institutions", {
      method: "GET",
      cache: "no-store",
    });
  },
  createLinkToken(payload: LinkTokenRequest): Promise<LinkTokenResponse> {
    return apiFetch<LinkTokenResponse>("/institutions/link-token", {
      method: "POST",
      body: JSON.stringify(payload),
    });
  },
  exchangeToken(payload: ExchangeTokenRequest): Promise<ExchangeTokenResponse> {
    return apiFetch<ExchangeTokenResponse>("/institutions/exchange-token", {
      method: "POST",
      body: JSON.stringify(payload),
    });
  },
  triggerSync(connectionId: string): Promise<TriggerSyncResponse> {
    return apiFetch<TriggerSyncResponse>(`/institutions/${connectionId}/sync`, {
      method: "POST",
    });
  },
  disconnect(connectionId: string): Promise<DisconnectInstitutionResponse> {
    return apiFetch<DisconnectInstitutionResponse>(
      `/institutions/${connectionId}`,
      {
        method: "DELETE",
      }
    );
  },
  getSyncProgressUrl(connectionId: string): string {
    return `${API_BASE}/institutions/${connectionId}/sync-progress`;
  },
};

// ---------------------------------------------------------------------------
// Accounts API
// ---------------------------------------------------------------------------

export const accountsApi = {
  list(currency?: string): Promise<AccountsResponse> {
    const qs = buildQueryString({ currency });
    return apiFetch<AccountsResponse>(`/accounts${qs}`, {
      method: "GET",
      cache: "no-store",
    });
  },
  update(accountId: string, payload: UpdateAccountRequest): Promise<AccountOut> {
    return apiFetch<AccountOut>(`/accounts/${accountId}`, {
      method: "PATCH",
      body: JSON.stringify(payload),
    });
  },
};

// ---------------------------------------------------------------------------
// Categories API
// ---------------------------------------------------------------------------

export const categoriesApi = {
  list(): Promise<CategoriesResponse> {
    return apiFetch<CategoriesResponse>("/categories", {
      method: "GET",
      cache: "no-store",
    });
  },
  create(payload: CreateCategoryRequest): Promise<CategoryOut> {
    return apiFetch<CategoryOut>("/categories", {
      method: "POST",
      body: JSON.stringify(payload),
    });
  },
};

// ---------------------------------------------------------------------------
// Transactions API
// ---------------------------------------------------------------------------

export const transactionsApi = {
  list(query: TransactionsQuery = {}): Promise<TransactionsResponse> {
    const qs = buildQueryString({
      start_date: query.start_date,
      end_date: query.end_date,
      account_id: query.account_id,
      category_id: query.category_id,
      cash_flow_type: query.cash_flow_type,
      currency: query.currency,
      search: query.search,
      include_pending: query.include_pending,
      include_excluded: query.include_excluded,
      page: query.page,
      page_size: query.page_size,
    });
    return apiFetch<TransactionsResponse>(`/transactions${qs}`, {
      method: "GET",
      cache: "no-store",
    });
  },
  update(
    transactionId: string,
    payload: UpdateTransactionRequest
  ): Promise<TransactionOut> {
    return apiFetch<TransactionOut>(`/transactions/${transactionId}`, {
      method: "PATCH",
      body: JSON.stringify(payload),
    });
  },
};

// ---------------------------------------------------------------------------
// Analytics API
// ---------------------------------------------------------------------------

export const analyticsApi = {
  getCashFlow(params: {
    start_date?: string;
    end_date?: string;
    granularity?: CashFlowGranularity;
    currency?: string;
  }): Promise<CashFlowAnalyticsResponse> {
    const qs = buildQueryString(params);
    return apiFetch<CashFlowAnalyticsResponse>(`/analytics/cash-flow${qs}`, {
      method: "GET",
      cache: "no-store",
    });
  },
  getSankeyNodeTransactions(params: {
    node_id: string;
    start_date?: string;
    end_date?: string;
    currency?: string;
  }): Promise<SankeyNodeTransactionsResponse> {
    const qs = buildQueryString(params);
    return apiFetch<SankeyNodeTransactionsResponse>(
      `/analytics/cash-flow/sankey-node${qs}`,
      {
        method: "GET",
        cache: "no-store",
      }
    );
  },
  getNetWorth(params: {
    start_date?: string;
    end_date?: string;
    currency?: string;
  }): Promise<NetWorthAnalyticsResponse> {
    const qs = buildQueryString(params);
    return apiFetch<NetWorthAnalyticsResponse>(`/analytics/net-worth${qs}`, {
      method: "GET",
      cache: "no-store",
    });
  },
  runEnrichment(): Promise<RunEnrichmentResponse> {
    return apiFetch<RunEnrichmentResponse>("/analytics/run-enrichment", {
      method: "POST",
    });
  },
};

// ---------------------------------------------------------------------------
// AI Financial Companion API
// ---------------------------------------------------------------------------

export const assistantApi = {
  status(): Promise<AssistantStatusOut> {
    return apiFetch<AssistantStatusOut>("/assistant/status", {
      method: "GET",
      cache: "no-store",
    });
  },
  chat(payload: AssistantChatRequest): Promise<AssistantChatResponse> {
    return apiFetch<AssistantChatResponse>("/assistant/chat", {
      method: "POST",
      body: JSON.stringify(payload),
    });
  },
};

// ---------------------------------------------------------------------------
// Investments API (/api/v1/investments)
// ---------------------------------------------------------------------------

export const investmentsApi = {
  getPortfolio(currency?: string): Promise<PortfolioResponse> {
    const qs = buildQueryString({ currency });
    return apiFetch<PortfolioResponse>(`/investments/portfolio${qs}`, {
      method: "GET",
      cache: "no-store",
    });
  },
  listTransactions(
    query: InvestmentTransactionsQuery = {}
  ): Promise<InvestmentTransactionsResponse> {
    const qs = buildQueryString({
      account_id: query.account_id,
      inv_type: query.inv_type,
      asset_class: query.asset_class,
      currency: query.currency,
      start_date: query.start_date,
      end_date: query.end_date,
      search: query.search,
      page: query.page,
      page_size: query.page_size,
    });
    return apiFetch<InvestmentTransactionsResponse>(
      `/investments/transactions${qs}`,
      {
        method: "GET",
        cache: "no-store",
      }
    );
  },
  sync(payload: SyncInvestmentsRequest = {}): Promise<SyncInvestmentsResponse> {
    return apiFetch<SyncInvestmentsResponse>("/investments/sync", {
      method: "POST",
      body: JSON.stringify(payload),
    });
  },
};

// ---------------------------------------------------------------------------
// CSV Statement Importer API (/api/v1/imports)
// ---------------------------------------------------------------------------

export const importsApi = {
  listPresets(): Promise<CsvPresetsResponse> {
    return apiFetch<CsvPresetsResponse>("/imports/presets", {
      method: "GET",
      cache: "no-store",
    });
  },
  preview(payload: CsvPreviewRequest): Promise<CsvPreviewResponse> {
    return apiFetch<CsvPreviewResponse>("/imports/csv/preview", {
      method: "POST",
      body: JSON.stringify(payload),
    });
  },
  commit(payload: CsvCommitRequest): Promise<CsvCommitResponse> {
    return apiFetch<CsvCommitResponse>("/imports/csv/commit", {
      method: "POST",
      body: JSON.stringify(payload),
    });
  },
};

// ---------------------------------------------------------------------------
// Self-Hosted Setup & Encrypted Integration Settings API (/api/v1/settings)
// ---------------------------------------------------------------------------

export const settingsApi = {
  getIntegrations(): Promise<IntegrationSettingsOut> {
    return apiFetch<IntegrationSettingsOut>("/settings/integrations", {
      method: "GET",
      cache: "no-store",
    });
  },
  updateIntegrations(
    payload: IntegrationSettingsUpdate
  ): Promise<IntegrationSettingsOut> {
    return apiFetch<IntegrationSettingsOut>("/settings/integrations", {
      method: "PUT",
      body: JSON.stringify(payload),
    });
  },
  testPlaid(): Promise<IntegrationTestResult> {
    return apiFetch<IntegrationTestResult>("/settings/integrations/test-plaid", {
      method: "POST",
    });
  },
  testGemini(): Promise<IntegrationTestResult> {
    return apiFetch<IntegrationTestResult>(
      "/settings/integrations/test-gemini",
      {
        method: "POST",
      }
    );
  },
};
