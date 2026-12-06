// Exact TypeScript contract matching planning/05-api-contract.md

export type DecimalString = string;

// ---------------------------------------------------------------------------
// 1. Auth (/api/v1/auth)
// ---------------------------------------------------------------------------

export interface UserOut {
  id: string;
  email: string;
  display_name: string;
  avatar_url?: string | null;
  created_at?: string;
}

export interface AuthProvidersOut {
  google_enabled: boolean;
}

export interface HouseholdOut {
  id: string;
  name: string;
  base_currency: string;
  role?: "OWNER" | "MEMBER" | "VIEWER" | string;
  created_at?: string;
}

export interface AuthResponse {
  user: UserOut;
  household: HouseholdOut;
}

export interface RegisterRequest {
  email: string;
  password: string;
  display_name: string;
  household_name?: string;
}

export interface LoginRequest {
  email: string;
  password: string;
}

// ---------------------------------------------------------------------------
// 2. Institutions & Sync (/api/v1/institutions)
// ---------------------------------------------------------------------------

export type ConnectionStatus =
  | "PENDING_INITIAL_SYNC"
  | "ACTIVE"
  | "REQUIRES_REAUTH"
  | "ERROR"
  | "DISCONNECTED";

export type FlowType = "banking" | "investments";
export type LinkMode = "sandbox" | "production" | "mock";

export interface InstitutionConnectionOut {
  id: string;
  institution_id: string | null;
  institution_name: string;
  status: ConnectionStatus;
  products_enabled: string[];
  initial_update_complete: boolean;
  historical_update_complete: boolean;
  error_code: string | null;
  error_message: string | null;
  last_successful_sync: string | null;
  account_count: number;
}

export interface InstitutionsResponse {
  items: InstitutionConnectionOut[];
}

export interface LinkTokenRequest {
  flow_type: FlowType;
  connection_id?: string;
}

export interface LinkTokenResponse {
  link_token: string;
  expiration: string;
  mode: LinkMode;
}

export interface ExchangeTokenRequest {
  public_token: string;
  institution_id?: string;
  institution_name?: string;
  flow_type?: FlowType;
}

export interface ExchangeTokenResponse {
  connection: InstitutionConnectionOut;
  sync_job_id: string;
}

export interface TriggerSyncResponse {
  sync_job_id: string;
  status: string;
}

export type SyncStage =
  | "CONNECTING"
  | "INITIAL_SYNC"
  | "HISTORICAL_BACKFILL"
  | "ENRICHING"
  | "COMPLETE"
  | "ERROR";

export interface SyncProgressEvent {
  connection_id: string;
  stage: SyncStage;
  transactions_imported: number;
  oldest_date_fetched: string | null;
  updated_at: string;
  error_message?: string | null;
}

export interface DisconnectInstitutionResponse {
  status: "DISCONNECTED";
  connection_id: string;
}

// ---------------------------------------------------------------------------
// 4. Accounts (/api/v1/accounts)
// ---------------------------------------------------------------------------

export type AccountType = "DEPOSITORY" | "CREDIT" | "INVESTMENT" | "LOAN";

export interface AccountOut {
  id: string;
  connection_id: string | null;
  institution_name: string | null;
  name: string;
  official_name: string | null;
  mask: string | null;
  type: AccountType | string;
  subtype: string | null;
  currency: string;
  current_balance: DecimalString;
  available_balance: DecimalString | null;
  credit_limit: DecimalString | null;
  is_hidden: boolean;
  updated_at: string;
}

export interface AccountsSummary {
  total_assets: DecimalString;
  total_liabilities: DecimalString;
  net_worth: DecimalString;
}

export interface AccountsResponse {
  accounts: AccountOut[];
  summary: AccountsSummary;
  available_currencies?: string[];
  active_currency?: string | null;
  summary_by_currency?: Record<string, AccountsSummary>;
}

export interface UpdateAccountRequest {
  is_hidden?: boolean;
  name?: string;
  current_balance?: string | number | null;
}

// ---------------------------------------------------------------------------
// 5. Categories (/api/v1/categories)
// ---------------------------------------------------------------------------

export type CategoryGroupType =
  | "INCOME"
  | "FIXED"
  | "VARIABLE"
  | "TRANSFER"
  | "SAVINGS";

export interface CategoryOut {
  id: string;
  household_id: string | null;
  parent_id: string | null;
  name: string;
  group_type: CategoryGroupType;
  icon: string | null;
  color: string | null;
}

export interface CategoriesResponse {
  categories: CategoryOut[];
}

export interface CreateCategoryRequest {
  name: string;
  group_type: CategoryGroupType;
  parent_id?: string;
  icon?: string;
  color?: string;
}

// ---------------------------------------------------------------------------
// 6. Transactions (/api/v1/transactions)
// ---------------------------------------------------------------------------

export type CashFlowType = "INCOME" | "EXPENSE" | "TRANSFER" | "INVESTMENT";
export type CategorySource = "PLAID" | "RULE" | "AI" | "USER";

export interface TransactionOut {
  id: string;
  account_id: string;
  account_name: string;
  institution_name: string | null;
  authorized_date: string | null;
  posted_date: string;
  merchant_name: string | null;
  raw_description: string;
  amount: DecimalString;
  currency: string;
  is_pending: boolean;
  effective_category_id: string | null;
  effective_category_name: string | null;
  effective_category_group: CategoryGroupType | string | null;
  effective_category_color: string | null;
  auto_category_id: string | null;
  user_category_id: string | null;
  category_source: CategorySource | string;
  cash_flow_type: CashFlowType;
  transfer_pair_id: string | null;
  is_excluded: boolean;
  notes: string | null;
  plaid_pfc_primary: string | null;
}

export interface TransactionsQuery {
  start_date?: string;
  end_date?: string;
  account_id?: string;
  category_id?: string;
  cash_flow_type?: CashFlowType | "";
  currency?: string;
  search?: string;
  include_pending?: boolean;
  include_excluded?: boolean;
  page?: number;
  page_size?: number;
}

export interface TransactionsResponse {
  items: TransactionOut[];
  total: number;
  page: number;
  page_size: number;
}

export interface UpdateTransactionRequest {
  user_category_id?: string | null;
  cash_flow_type?: CashFlowType;
  is_excluded?: boolean;
  notes?: string | null;
}

// ---------------------------------------------------------------------------
// 7. Analytics & Cash Flow (/api/v1/analytics)
// ---------------------------------------------------------------------------

export type CashFlowGranularity = "month" | "week";

export interface CategoryBreakdownItem {
  category_id: string | null;
  name: string;
  group_type: CategoryGroupType | string;
  color: string | null;
  amount: DecimalString;
  percent: number;
  tx_count: number;
}

export interface CashFlowTrendPoint {
  period: string;
  inflows: DecimalString;
  outflows: DecimalString;
  net: DecimalString;
  savings_rate: number;
}

export interface SankeyNodeData {
  id: string;
  name: string;
  group: string;
  color: string;
}

export interface SankeyLinkData {
  source: number;
  target: number;
  value: number;
}

export interface CashFlowSankeyData {
  nodes: SankeyNodeData[];
  links: SankeyLinkData[];
}

export interface CashFlowAnalyticsResponse {
  start_date: string;
  end_date: string;
  currency?: string;
  available_currencies?: string[];
  total_inflows: DecimalString;
  total_outflows: DecimalString;
  fixed_expenses: DecimalString;
  variable_expenses: DecimalString;
  investment_outflows?: DecimalString;
  net_cash_flow: DecimalString;
  savings_rate: number;
  monthly_burn_rate: DecimalString;
  liquid_cash: DecimalString;
  runway_months: number | null;
  by_category: CategoryBreakdownItem[];
  trend: CashFlowTrendPoint[];
  sankey: CashFlowSankeyData;
}

export interface NetWorthHistoryPoint {
  date: string;
  assets: DecimalString;
  liabilities: DecimalString;
  net_worth: DecimalString;
}

export interface NetWorthAnalyticsResponse {
  currency?: string;
  available_currencies?: string[];
  current_net_worth: DecimalString;
  total_assets: DecimalString;
  total_liabilities: DecimalString;
  change_amount: DecimalString;
  change_percent: number;
  history: NetWorthHistoryPoint[];
}

export interface RunEnrichmentResponse {
  transfers_paired: number;
  transactions_categorized: number;
}

export interface SankeyNodeTransactionOut {
  id: string;
  source: "BANKING" | "INVESTMENT" | string;
  editable: boolean;
  account_id: string;
  account_name: string;
  institution_name: string | null;
  posted_date: string;
  merchant_name: string | null;
  raw_description: string;
  amount: DecimalString;
  currency: string;
  is_pending: boolean;
  effective_category_id: string | null;
  effective_category_name: string | null;
  effective_category_group: CategoryGroupType | string | null;
  effective_category_color: string | null;
  category_source: CategorySource | string;
  cash_flow_type: CashFlowType | string;
  is_excluded: boolean;
}

export interface SankeyDerivedSummary {
  total_inflows: DecimalString;
  total_outflows: DecimalString;
  fixed_expenses: DecimalString;
  variable_expenses: DecimalString;
  investment_outflows?: DecimalString;
  net_cash_flow: DecimalString;
}

export interface SankeyNodeTransactionsResponse {
  node_id: string;
  node_name: string;
  node_group: string;
  node_color: string;
  currency: string;
  start_date: string;
  end_date: string;
  total_amount: DecimalString;
  percent_of_inflows: number | null;
  tx_count: number;
  is_derived: boolean;
  derived_summary: SankeyDerivedSummary | null;
  filter_category_id: string | null;
  filter_cash_flow_type: string | null;
  items: SankeyNodeTransactionOut[];
}

// ---------------------------------------------------------------------------
// 8. AI Financial Companion (/api/v1/assistant)
// ---------------------------------------------------------------------------

export interface AssistantStatusOut {
  configured: boolean;
  provider: string;
  model: string;
  free_tier_privacy_notice: string;
}

export type ChatRole = "user" | "assistant";

export interface ChatMessage {
  role: ChatRole;
  content: string;
}

export interface PageContext {
  route: string;
  currency?: string;
  start_date?: string;
  end_date?: string;
  chart_focus?: string | null;
}

export type CompanionActionType =
  | "OPEN_PLAID_LINK"
  | "OPEN_CSV_IMPORT"
  | "NAVIGATE"
  | "RUN_ENRICHMENT";

export interface CompanionAction {
  type: CompanionActionType;
  label: string;
  href?: string | null;
  flow_type?: FlowType | null;
  preset?: string | null;
}

export interface AssistantChatRequest {
  messages: ChatMessage[];
  page_context?: PageContext;
}

export interface AssistantChatResponse {
  reply: string;
  model_used: string;
  tools_used: string[];
  actions: CompanionAction[];
  suggested_prompts: string[];
}

// ---------------------------------------------------------------------------
// 9. Investments & Portfolio (/api/v1/investments)
// ---------------------------------------------------------------------------

export interface AssetClassAllocationOut {
  asset_class: string;
  label: string;
  market_value: DecimalString;
  weight_pct: number;
  holding_count: number;
  color: string;
}

export interface InvestmentAccountSummaryOut {
  account_id: string;
  account_name: string;
  institution_name: string | null;
  subtype: string | null;
  mask: string | null;
  is_retirement?: boolean;
  market_value: DecimalString;
  cost_basis: DecimalString | null;
  unrealized_gain: DecimalString | null;
  unrealized_gain_pct: number | null;
  trailing_12m_dividends?: DecimalString;
  holding_count: number;
}

export interface HoldingOut {
  id: string;
  account_id: string;
  account_name: string;
  institution_name: string | null;
  is_retirement?: boolean;
  security_id: string;
  ticker_symbol: string | null;
  security_name: string;
  asset_class: string;
  allocation_bucket?: string | null;
  quantity: DecimalString;
  institution_price: DecimalString | null;
  market_value: DecimalString;
  cost_basis: DecimalString | null;
  unrealized_gain: DecimalString | null;
  unrealized_gain_pct: number | null;
  weight_pct: number;
  currency: string;
}

export interface PortfolioResponse {
  currency?: string;
  available_currencies?: string[];
  total_market_value: DecimalString;
  total_cost_basis: DecimalString | null;
  total_unrealized_gain: DecimalString | null;
  total_unrealized_gain_pct: number | null;
  holdings_missing_cost_basis: number;
  trailing_12m_dividends: DecimalString;
  by_asset_class: AssetClassAllocationOut[];
  by_account: InvestmentAccountSummaryOut[];
  holdings: HoldingOut[];
}

export type InvestmentTransactionType =
  | "BUY"
  | "SELL"
  | "CASH"
  | "FEE"
  | "TRANSFER";

export interface InvestmentTransactionOut {
  id: string;
  account_id: string;
  account_name: string;
  institution_name: string | null;
  is_retirement?: boolean;
  security_id: string | null;
  ticker_symbol: string | null;
  security_name: string | null;
  asset_class?: string | null;
  date: string;
  name: string;
  inv_type: InvestmentTransactionType | string;
  inv_subtype: string | null;
  quantity: DecimalString | null;
  price: DecimalString | null;
  fees: DecimalString | null;
  amount: DecimalString;
  currency: string;
}

export interface InvestmentTransactionsQuery {
  account_id?: string;
  inv_type?: string;
  asset_class?: string;
  currency?: string;
  start_date?: string;
  end_date?: string;
  search?: string;
  page?: number;
  page_size?: number;
}

export interface InvestmentTransactionsResponse {
  currency?: string;
  available_currencies?: string[];
  items: InvestmentTransactionOut[];
  total: number;
  page: number;
  page_size: number;
}

export interface SyncInvestmentsRequest {
  connection_id?: string;
  backfill_days?: number;
}

export interface SyncInvestmentsResponse {
  connections_synced: number;
  holdings_synced: number;
  transactions_synced: number;
}

// ---------------------------------------------------------------------------
// 10. CSV Statement Importer (/api/v1/imports)
// ---------------------------------------------------------------------------

export interface CsvPresetOut {
  id: string;
  name: string;
  account_type: AccountType | string;
  export_steps: string[];
  notes: string;
  sample_headers: string[];
  default_invert_signs?: boolean;
}

export interface CsvPresetsResponse {
  presets: CsvPresetOut[];
}

export interface CsvPreviewRequest {
  csv_text: string;
  preset?: string;
  invert_signs?: boolean;
  account_id?: string;
}

export interface CsvPreviewSampleRow {
  posted_date: string;
  merchant_name: string | null;
  raw_description: string;
  amount: DecimalString;
  is_duplicate: boolean;
}

export interface CsvPreviewHolding {
  account_number?: string | null;
  plan_name?: string | null;
  security_name: string;
  ticker_symbol?: string | null;
  shares: string;
  price: DecimalString;
  total_value: DecimalString;
  cost_basis?: DecimalString | null;
  asset_class: string;
}

export interface CsvPreviewResponse {
  detected_preset: string;
  total_rows: number;
  valid_rows: number;
  duplicate_rows: number;
  skipped_rows: number;
  warnings: string[];
  date_range: {
    min_date: string | null;
    max_date: string | null;
  };
  total_inflows: DecimalString;
  total_outflows: DecimalString;
  sample_rows: CsvPreviewSampleRow[];
  holdings?: CsvPreviewHolding[];
  total_holdings_value?: DecimalString;
  suggested_account_name?: string | null;
  suggested_account_subtype?: string | null;
}

export interface CsvNewAccountInput {
  name: string;
  type: AccountType;
  currency?: string;
  subtype?: string;
  mask?: string;
  current_balance?: DecimalString;
}

export interface CsvCommitRequest {
  csv_text: string;
  preset?: string;
  invert_signs?: boolean;
  account_id?: string;
  new_account?: CsvNewAccountInput;
}

export interface CsvCommitResponse {
  account_id: string;
  account_name: string;
  preset_used: string;
  rows_imported: number;
  duplicates_skipped: number;
  invalid_rows_skipped: number;
  transfers_paired: number;
  transactions_categorized: number;
  holdings_imported?: number;
  total_holdings_value?: DecimalString;
}

// ---------------------------------------------------------------------------
// 11. Self-Hosted Setup & Encrypted Integration Settings (/api/v1/settings)
// ---------------------------------------------------------------------------

export type PlaidMode = "mock" | "sandbox" | "production";

export interface IntegrationSettingsOut {
  plaid_mode: PlaidMode;
  plaid_source: "database" | "environment" | "mock";
  plaid_client_id: string | null;
  has_plaid_secret: boolean;
  plaid_secret_masked: string | null;
  plaid_redirect_uri: string | null;
  plaid_webhook_url: string | null;
  plaid_country_codes: string[];
  plaid_configured: boolean;

  gemini_source: "database" | "environment" | "none";
  has_gemini_api_key: boolean;
  gemini_api_key_masked: string | null;
  gemini_model: string;
  gemini_configured: boolean;

  google_oauth_enabled: boolean;
  onboarding_dismissed: boolean;
  connected_accounts_count: number;
  transactions_count: number;
  updated_at: string | null;
}

export interface IntegrationSettingsUpdate {
  plaid_mode?: PlaidMode;
  plaid_client_id?: string | null;
  plaid_secret?: string | null;
  clear_plaid_secret?: boolean;
  plaid_redirect_uri?: string | null;
  plaid_webhook_url?: string | null;
  plaid_country_codes?: string[];

  gemini_api_key?: string | null;
  clear_gemini_api_key?: boolean;
  gemini_model?: string | null;

  onboarding_dismissed?: boolean;
}

export interface IntegrationTestResult {
  ok: boolean;
  provider: "plaid" | "gemini";
  mode: string | null;
  message: string;
}
