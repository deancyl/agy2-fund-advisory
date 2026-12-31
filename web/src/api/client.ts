import { recognizeImageNativeOcr } from '../utils/androidNative';

export interface LedgerMeta {
  id: string;
  name: string;
  description: string;
  is_demo: boolean;
  is_protected?: boolean;
  holding_count: number;
  available_cash?: number;
  total_equity: number;
  is_active: boolean;
}

export interface OcrCandidate {
  fund_code: string;
  fund_name: string;
  score?: number;
  share_class?: string;
}

export interface OcrParsedItem {
  fund_code: string;
  fund_name: string;
  market_value?: number;
  amount?: number;
  shares?: number;
  cost_price?: number;
  current_nav?: number;
  floating_pnl?: number;
  yesterday_pnl?: number;
  share_class?: string;
  holding_days?: number;
  match_score?: number;
  is_questionable?: boolean;
  candidates?: OcrCandidate[];
  raw_line?: string;
  [key: string]: unknown;
}

export interface OcrBatchAccountGroup {
  account_name: string;
  declared_total_mv?: number | null;
  declared_cash?: number | null;
  in_transit_notes?: string[];
  items: OcrParsedItem[];
  sum_mv: number;
  sum_check_diff?: number | null;
  sum_check_warning?: string | null;
  elapsed_ms?: number;
}

export interface OcrBatchResponse {
  accounts: OcrBatchAccountGroup[];
  all_items: OcrParsedItem[];
  total_files: number;
  total_items: number;
  total_elapsed_ms: number;
}

export interface BatchAccountCommitPayload {
  account_name: string;
  ledger_id?: string;
  ledger_type?: 'live' | 'sandbox' | 'family';
  mode?: 'merge' | 'overwrite';
  available_cash?: number;
  default_holding_days?: number;
  assume_over_7d?: boolean;
  items: Array<Record<string, unknown>>;
}

export interface BatchAccountCommitResponse {
  applied: boolean;
  committed_accounts: number;
  total_committed_items: number;
  undo_snapshot_id?: string | null;
  undo_summary?: string | null;
  results: Array<{
    account_name: string;
    ledger_id: string;
    created_new: boolean;
    mode: string;
    committed_count: number;
    available_cash: number;
    undo_snapshot_id: string;
  }>;
}

export interface ConsolidatedLedgersResponse {
  readonly: boolean;
  ledger_count: number;
  unique_fund_count: number;
  total_fund_mv: number;
  total_cost_basis: number;
  total_floating_pnl: number;
  total_floating_pnl_pct: number;
  total_available_cash: number;
  total_in_transit_cash: number;
  total_equity: number;
  asset_class_breakdown: Array<{
    asset_class: string;
    market_value: number;
    weight_pct: number;
    fund_count: number;
  }>;
  duplicate_funds: Array<{
    fund_code: string;
    fund_name: string;
    share_class: string;
    asset_class: string;
    market_value: number;
    floating_pnl: number;
    account_count: number;
    accounts: Array<{
      ledger_id: string;
      ledger_name: string;
      market_value: number;
      shares: number;
      floating_pnl: number;
    }>;
  }>;
  ac_dual_pairs: Array<{
    base_name: string;
    a_codes: string[];
    c_codes: string[];
    a_market_value: number;
    c_market_value: number;
    combined_market_value: number;
  }>;
  ledger_breakdown: Array<{
    ledger_id: string;
    ledger_name: string;
    ledger_type: string;
    holding_count: number;
    fund_market_value: number;
    available_cash: number;
    in_transit_cash: number;
    floating_pnl: number;
    total_equity: number;
    weight_pct: number;
  }>;
  holdings: Array<{
    fund_code: string;
    fund_name: string;
    share_class: string;
    asset_class: string;
    market_value: number;
    cost_basis: number;
    floating_pnl: number;
    floating_pnl_pct: number;
    shares: number;
    weight_pct: number;
    account_count: number;
    accounts: Array<{
      ledger_id: string;
      ledger_name: string;
      market_value: number;
      shares: number;
      floating_pnl: number;
    }>;
  }>;
  account_diagnosis?: AccountDiagnosis | null;
}

export interface DiagnosisProfile {
  objective_role?: string;
  declared_hint?: string;
  name_reality_mismatch?: boolean;
  mismatch_explanation?: string;
  equity_pct?: number;
  bond_pct?: number;
  gold_pct?: number;
  overseas_pct?: number;
  cash_pct?: number;
}

export interface HouseholdContext {
  available?: boolean;
  account_share_of_total_pct?: number;
  household_defense_pad_pct?: number;
  household_equity_pct?: number;
  cross_layer_note?: string;
}

export interface DiagnosisRiskMetrics {
  portfolio_vol_annual?: number;
  max_risk_asset?: string;
  max_risk_pcr?: number;
  diversification_ratio?: number;
  effective_n?: number;
  vol_drag_annual_pct?: number;
  cov_coverage_pct?: number;
  is_fallback?: boolean;
}

export interface DiagnosisPillar {
  key: string;
  title: string;
  signal?: 'neutral' | 'bullish' | 'cautious' | 'degraded' | string;
  summary?: string;
  metrics?: Record<string, unknown>;
}

export interface DiagnosisConflict {
  priority?: number;
  code?: string;
  headline?: string;
  action_verdict?: string;
}

export interface CareVariant {
  tag?: string;
  empathy?: string;
  data_anchor?: string;
  micro_discipline?: string;
  life_grounding?: string;
  full_text?: string;
}

export interface BehavioralDiagnosis {
  primary_state?: string;
  primary_label?: string;
  triggered_states?: string[];
  recommended_tone?: 'rational' | 'empathic' | string;
  tone_reason?: string;
  care_variants?: {
    rational?: CareVariant;
    empathic?: CareVariant;
    [key: string]: CareVariant | undefined;
  };
}

export interface AccountDiagnosis {
  schema_version?: string;
  scope?: 'sub_account' | 'consolidated' | string;
  as_of_date?: string;
  profile?: DiagnosisProfile;
  household_context?: HouseholdContext | null;
  risk_metrics?: DiagnosisRiskMetrics;
  six_pillars?: DiagnosisPillar[];
  top_conflicts?: DiagnosisConflict[];
  behavioral_diagnosis?: BehavioralDiagnosis;
  executive_summary?: string;
  offline_degraded_items?: string[];
}

export interface IndexQuote {
  name: string;
  point: number | null;
  change_pct: number | null;
  is_fallback?: boolean;
}

export interface OverviewDataHealth {
  lakehouse_coverage_pct?: number | null;
  elite_coverage_pct?: number | null;
  user_holdings_nav_count?: number;
  missing_nav_codes?: string[];
  under_7d_count?: number;
  all_under_7d_placeholder?: boolean;
  [key: string]: unknown;
}

export interface OverviewResponse {
  ledger_id: string;
  total_equity: number;
  available_cash: number;
  in_transit_cash: number;
  holding_count: number;
  today_est_pnl: number;
  today_est_pnl_pct: number;
  cumulative_pnl: number;
  cumulative_pnl_pct: number;
  is_official_nav: boolean;
  index_feed_status?: 'live' | 'offline';
  market_verdict: {
    short_label: string;
    action_tag: string;
    regime: string;
    plan_mode: string;
    detail_explanation: string;
    vote_summary?: string;
    degraded?: boolean;
    degraded_reasons?: string[];
    data_safety_note: string;
  };
  data_freshness?: {
    snapshot_date?: string;
    lakehouse_latest_date?: string;
    latest_completed_trade_date?: string;
    lag_trade_days?: number;
    lakehouse_coverage_pct?: number | null;
    ten_dim_valid_count?: number;
  };
  data_health?: OverviewDataHealth;
  indices: Record<string, IndexQuote>;
  top_risk_alert: {
    level: string;
    dimension: string;
    title: string;
    action: string;
  } | null;
  account_diagnosis?: AccountDiagnosis | null;
}

export interface QuantModelMeta {
  id: string;
  name: string;
  tag: string;
  recommended_tiers?: string;
  scenario: string;
  principle: string;
}

export interface GoalAnalysis {
  target_return_pct: number;
  horizon_months: number;
  required_cagr_pct: number;
  current_tier: string;
  suggested_tier: string;
  has_collision: boolean;
  collision_message: string;
  recommended_model: string;
  feasibility: string;
  feasibility_level: 'high' | 'medium' | 'low';
  historical_hit_rate_pct: number;
  end_of_period_hit_rate_pct?: number;
  conditional_win_rate_pct?: number;
  monte_carlo_prob_pct?: number;
  no_loss_rate_pct?: number;
  windows_tested: number;
  median_return_pct: number;
  p05_worst_return_pct: number;
  p95_best_return_pct: number;
  avg_reach_months: number | null;
  lakehouse_weight_pct?: number;
  proxy_fallback_ratio_pct?: number;
  proxy_extrapolated_warning?: string;
}

export type UniverseMode = 'full_market' | 'index_only';

export interface SolvedPortfolioContext {
  riskLevel: string;
  modelId: string;
  fundCount: number;
  targetReturnPct: number;
  horizonMonths: number;
  universeMode: UniverseMode;
  fundCodes: string[];
  excludeCodes?: string[];
  includeCodes?: string[];
}

export interface ConstraintAudit {
  exclude_codes: string[];
  include_codes: string[];
  requested_include_codes?: string[];
  warnings: string[];
}

export interface BenchmarkHorizonSummary {
  return_pct: number;
  annualized_return_pct: number;
  max_drawdown_pct: number;
  sharpe_ratio: number;
  trading_days: number;
}

export interface FunnelAudit {
  universe_mode: UniverseMode;
  universe_label: string;
  total_market_funds: number;
  compliant_screened_funds: number;
  elite_lakehouse_funds: number;
  eligible_depth_funds: number;
  shortlisted_candidates: number;
  final_selected_funds: number;
  lakehouse_latest_date: string;
}

export interface RealBacktestInfo {
  is_real_nav: boolean;
  common_start_date: string;
  common_end_date?: string;
  common_trading_days?: number;
  has_early_proxy_reference?: boolean;
}

export interface LakehouseStatus {
  status: string;
  synced_at?: string;
  latest_date?: string;
  latest_completed_trade_date?: string;
  needs_sync?: boolean;
  start_date?: string;
  trading_days?: number;
  elite_fund_count?: number;
  active_fund_count?: number;
  index_eligible_count?: number;
  daily_sync_at?: string;
  bucket_counts?: Record<string, number>;
}

export interface QuantSolveJobResponse {
  job_id: string;
  status: 'running' | 'done' | 'error';
  progress_pct: number;
  stage_text: string;
  elapsed_ms?: number;
  error?: string | null;
  result?: {
    blueprint: BlueprintResponse;
    backtest_curves: BacktestCurvesResponse;
  };
}

export interface WalkForwardSplit {
  train_cutoff: string;
  test_start: string;
  test_end: string;
  test_days: number;
  realized_return_pct: number;
  realized_ann_return_pct: number;
  realized_mdd_pct: number;
  positive: boolean;
  hit_target: boolean;
  selected_codes?: string[];
}

export interface WalkForwardAudit {
  method: string;
  strict_70_30_oos_winrate_pct: number;
  wf_oos_winrate_pct: number;
  wf_oos_positive_rate_pct: number;
  wf_avg_return_pct: number;
  wf_worst_mdd_pct: number;
  splits: WalkForwardSplit[];
  note?: string;
}

export interface UniverseComparisonItem {
  label: string;
  tagline: string;
  pros: string;
  cons: string;
  recommended: boolean;
}

export interface SolverAudit {
  engine_version: string;
  universe_mode?: UniverseMode;
  lakehouse_enabled?: boolean;
  solver_algorithm: string;
  math_summary: string;
  candidates_screened: number;
  history_trading_days: number;
  history_range: string;
  real_nav_common_start?: string;
  is_real_nav_backtest?: boolean;
  holding_days: number;
  target_annual_return_pct: number;
  tier_max_drawdown_cap_pct: number;
  ten_dim_equity_tilt_pct: number;
  oos_method?: string;
  oos_conditional_win_rate_pct: number;
  wf_oos_positive_rate_pct?: number;
  wf_avg_return_pct?: number;
  wf_worst_mdd_pct?: number;
  survivorship_bias_disclaimer?: string;
  survivorship_bias_warning?: string;
  conservative_expected_cagr_range?: [number, number];
  selection_bias_haircut_pct?: number;
  strict_oos_cagr_pct?: number | null;
  strict_oos_mdd_pct?: number | null;
  oos_is_fallback?: boolean;
  monte_carlo_paths: number;
  monte_carlo_prob_pct: number;
  portfolio_vol_annual_pct: number;
  max_risk_pcr_pct: number;
  risk_budget_verdict: string;
  regime_detected: string;
  regime_recommended_model: string;
  compute_ms: number;
  from_cache: boolean;
}

export interface AllocationLogicSummary {
  headline: string;
  steps: string[];
  class_weights_pct: Record<string, number>;
}

export interface AllocationBreakdown {
  fund_code: string;
  bucket: string;
  solver_weight_pct: number;
  factor_tilt_delta_pct: number;
  final_weight_pct: number;
  risk_contribution_pcr_pct: number;
  tilt_reason: string;
  allocation_formula_text: string;
}

export interface BlueprintItem {
  fund_code: string;
  fund_name: string;
  role: string;
  bucket_10?: string;
  bucket_label?: string;
  style_cluster?: string;
  asset_class?: string;
  is_active_fund?: boolean;
  real_scale_yi?: number | null;
  max_star?: number;
  inception_date?: string;
  purchase_status?: string;
  why: string;
  quant_reason?: string;
  quant_score?: number;
  factor_profile?: {
    sharpe?: number;
    calmar?: number;
    max_dd_pct?: number;
    new_high_rate_pct?: number;
    total_fee_pct?: number;
  };
  allocation_breakdown?: AllocationBreakdown;
  solver_weight_pct?: number;
  factor_tilt_delta_pct?: number;
  risk_contribution_pcr_pct?: number;
  bias_20?: number | null;
  crowding_score?: number | null;
  ret_20d?: number | null;
  quadrant_tag?: string;
  c_share_code?: string | null;
  c_share_name?: string | null;
  share_class_tip?: string;
  fee_note?: string;
  quota_note?: string;
  action_guide?: string;
  weight_pct: number;
  suggested_amount: number;
  daily_limit: number;
}

export interface BlueprintResponse {
  risk_level: string;
  risk_meta: { label: string; drawdown_hint: string; desc: string };
  all_risk_levels: Record<string, { label: string; drawdown_hint: string; desc: string }>;
  model: string;
  model_meta: QuantModelMeta;
  all_models: QuantModelMeta[];
  universe_mode?: UniverseMode;
  universe_comparison?: Record<UniverseMode, UniverseComparisonItem>;
  fund_count: number;
  total_amount: number;
  market_regime: string;
  goal_analysis?: GoalAnalysis;
  solver_audit?: SolverAudit;
  walk_forward_audit?: WalkForwardAudit;
  survivorship_bias_disclaimer?: string;
  survivorship_bias_warning?: string;
  conservative_expected_cagr_range?: [number, number];
  selection_bias_haircut_pct?: number;
  constraint_audit?: ConstraintAudit;
  funnel_audit?: FunnelAudit;
  real_bt_info?: RealBacktestInfo;
  allocation_logic_summary?: AllocationLogicSummary;
  portfolio_weights?: Record<string, number>;
  count: number;
  items: BlueprintItem[];
}

export interface BacktestSummaryResponse {
  annualized_return_pct: number | null;
  live_calibrated_cagr_pct: number | null;
  max_drawdown_pct: number | null;
  sharpe_ratio: number | null;
  win_rate_pct: string | number | null;
  monthly_win_rate_pct: string | number | null;
  oos_sample_count: number;
  oos_excess_alpha_pct: number | null;
}

export interface BacktestMetrics {
  period_return_pct: number;
  theoretical_return_pct: number;
  annualized_return_pct: number | null;
  hs300_return_pct: number;
  excess_return_pct: number;
  max_drawdown_pct: number;
  hs300_mdd_pct: number;
  win_rate_label: string;
  win_rate_pct: number;
  win_rate_detail: string;
  sharpe_ratio: number;
  trading_days: number;
}

export interface GoalReconciliation {
  status: 'aligned' | 'backtest_below_goal' | 'backtest_above_goal';
  badge: string;
  headline: string;
  compare_metric_label: string;
  goal_comparable_pct: number;
  backtest_comparable_pct: number;
  gap_pct: number;
  goal_target_return_pct: number;
  goal_horizon_months: number;
  goal_required_cagr_pct: number;
  backtest_period_label: string;
  backtest_period_return_pct: number;
  reasons: Array<{ title: string; detail: string }>;
  why_still_recommend: string;
}

export interface ExtremeRecoveryEvent {
  id: string;
  name: string;
  desc: string;
  window: string;
  peak_date: string;
  trough_date: string;
  recovery_date: string;
  max_dd_pct: number;
  h300_mdd_pct: number;
  excess_defense_pct: number;
  fall_tdays: number;
  trough_to_recovery_tdays: number;
  trough_to_recovery_months: number;
  total_underwater_tdays: number;
  total_underwater_months: number;
  recovered: boolean;
  h300_total_underwater_tdays: number;
  h300_total_underwater_months: number;
  h300_recovered: boolean;
  days_faster_than_hs300: number;
  is_proxy_simulated?: boolean;
  proxy_note?: string;
}

export interface ExtremeFullCycleItem {
  cycle_id: string;
  cycle_label: string;
  peak1_date: string;
  trough_date: string;
  recovery_date: string;
  next_peak_date: string;
  recovered: boolean;
  drawdown_pct: number;
  fall_tdays: number;
  trough_to_recovery_tdays: number;
  underwater_tdays: number;
  underwater_months: number;
  expansion_tdays: number;
  full_cycle_tdays: number;
  full_cycle_months: number;
  peak_to_next_peak_return_pct: number;
  trough_to_next_peak_return_pct: number;
  cycle_cagr_pct: number;
}

export interface ExtremeCycleSummary {
  completed_cycles_count: number;
  total_cycles_count: number;
  dd_threshold_pct: number;
  avg_drawdown_pct: number;
  max_drawdown_pct: number;
  avg_underwater_tdays: number;
  avg_underwater_months: number;
  max_underwater_tdays: number;
  max_underwater_months: number;
  avg_full_cycle_tdays: number;
  avg_full_cycle_months: number;
  full_cycle_months_range: [number, number];
  avg_peak_to_next_peak_return_pct: number;
  median_peak_to_next_peak_return_pct: number;
  p75_peak_to_next_peak_return_pct: number;
  peak_to_next_peak_range_pct: [number, number];
  avg_trough_to_next_peak_return_pct: number;
  median_trough_to_next_peak_return_pct: number;
  trough_to_next_peak_range_pct: [number, number];
}

export interface ExtremeCycleAnalysis {
  status: string;
  date_range: string;
  trading_days_analyzed: number;
  plain_headline: string;
  expected_recovery: {
    n_simulations: number;
    horizon_days: number;
    extreme_shock_var95_pct: number;
    extreme_shock_cvar99_pct: number;
    tail_paths_count: number;
    recovery_prob_within_3y_pct: number;
    trough_to_recovery_tdays: {
      normal_median?: number;
      normal_median_months?: number;
      median: number;
      p75: number;
      p90: number;
      median_months: number;
    };
    peak_to_recovery_tdays: {
      normal_median?: number;
      normal_median_months?: number;
      median: number;
      p75: number;
      p90: number;
      median_months: number;
    };
    hs300_peak_to_recovery_median_tdays: number;
    hs300_peak_to_recovery_median_months: number;
    hs300_extreme_cvar99_pct: number;
    days_faster_than_hs300: number;
  };
  historical_recovery: {
    events: ExtremeRecoveryEvent[];
    avg_trough_to_recovery_tdays: number;
    avg_trough_to_recovery_months: number;
    avg_underwater_tdays: number;
    avg_underwater_months: number;
    max_underwater_tdays: number;
    max_underwater_months: number;
    hs300_avg_underwater_tdays: number;
    hs300_avg_underwater_months: number;
    days_faster_than_hs300: number;
  };
  full_cycles: {
    items: ExtremeFullCycleItem[];
    summary: ExtremeCycleSummary;
    hs300_summary: ExtremeCycleSummary;
  };
  take_profit_plan: {
    recommended_zone_pct: [number, number];
    core_cycle_zone_pct: [number, number];
    trailing_stop_drawdown_pct: number;
    current_cycle_position: {
      tag: string;
      level: 'accumulate' | 'hold_watch' | 'take_profit';
      erp_percentile: number;
      bias_20: number;
      advice: string;
    };
    anchors: Array<{
      step: number;
      code: string;
      title: string;
      trigger_label: string;
      action: string;
      rationale: string;
    }>;
  };
}

export interface WeightVsPcrItem {
  fund_code: string;
  fund_name: string;
  short_name: string;
  bucket_label: string;
  weight_pct: number;
  pcr_pct: number;
}

export interface BacktestCurvesResponse {
  status: string;
  tier: string;
  model?: string;
  universe_mode?: UniverseMode;
  fund_count?: number;
  target_return_pct?: number;
  horizon_months?: number;
  period?: string;
  period_label?: string;
  date_range?: string;
  mode: string;
  primary_name: string;
  secondary_name: string;
  portfolio_weights?: Record<string, number>;
  weight_vs_pcr?: WeightVsPcrItem[];
  solver_audit?: SolverAudit | null;
  funnel_audit?: FunnelAudit | null;
  real_bt_info?: RealBacktestInfo | null;
  goal_reconciliation?: GoalReconciliation | null;
  extreme_cycle_analysis?: ExtremeCycleAnalysis | null;
  metrics?: BacktestMetrics;
  benchmark_horizons?: {
    y1: BenchmarkHorizonSummary;
    all: BenchmarkHorizonSummary;
  };
  dates: string[];
  nav: {
    primary: number[];
    primary_otc: number[];
    secondary: number[];
    hs300: number[];
    dividend: number[];
    bond: number[];
  };
  cagr: {
    primary: number | null;
    primary_otc: number | null;
    secondary: number | null;
    hs300: number | null;
    dividend: number | null;
    bond: number | null;
  };
  drawdown: {
    primary: number[];
    secondary: number[];
    hs300: number[];
  };
  allocation: {
    ashare: number[];
    bond: number[];
    gold: number[];
    spx: number[];
  };
  slices: Array<{ start: string; end: string; label: string; color: string }>;
}

export interface CrowdingPoint {
  fund_code: string;
  fund_name: string;
  short_name: string;
  bias_20: number;
  crowding_score: number;
  ret_20d: number;
  quadrant: string;
  advisory_tip: string;
  in_holdings: boolean;
}

export interface TakeProfitSignal {
  status: 'HOLD_PENALTY' | 'LOCK_PARTIAL' | 'TARGET_REACHED' | 'DEEP_VALUE_ZONE' | 'NORMAL';
  label: string;
  tone: 'danger' | 'profit_lock' | 'profit_watch' | 'caution' | 'neutral';
  floating_pnl_pct: number;
  peak_nav: number;
  drawdown_from_peak_pct: number;
  target_profit_pct: number;
  trailing_dd_pct: number;
  suggested_redeem_ratio: number;
  action_tip: string;
}

export interface TakeProfitSummary {
  lock_count: number;
  watch_count: number;
  penalty_count: number;
  deep_value_count: number;
}

export interface StagedEntryOrder {
  fund_code: string;
  fund_name: string;
  bucket_label: string;
  amount: number;
  tranche_ratio_pct: number;
  daily_limit: number;
  split_days: number;
  is_hot_throttled: boolean;
  c_share_code?: string | null;
  execution_note: string;
}

export interface StagedEntryPlanResponse {
  mode: 'smart_3_tranche' | 'dca_4_week' | 'lump_sum';
  mode_label: string;
  total_amount: number;
  horizon_months: number;
  fund_count: number;
  hot_throttled_count: number;
  quota_split_count: number;
  tranches: Array<{
    index: number;
    title: string;
    trigger: string;
    subtotal: number;
    orders: StagedEntryOrder[];
  }>;
  copyable_checklist_text: string;
}

export interface CutoffPriorityAction {
  priority: number;
  tag: string;
  tone: string;
  fund_code: string;
  fund_name: string;
  summary: string;
}

export interface CutoffQuickBriefResponse {
  ledger_id?: string;
  window_type: string;
  window_label: string;
  message: string;
  is_trade_day: boolean;
  is_golden_window: boolean;
  is_after_market: boolean;
  current_time_str: string;
  seconds_to_close: number;
  countdown_str: string;
  effective_trade_date: string;
  market_verdict_label: string;
  profit_lock_count: number;
  penalty_lock_count: number;
  priority_actions: CutoffPriorityAction[];
}

export interface CashflowRecord {
  id: string;
  date: string;
  tx_type: 'BUY' | 'SELL' | 'DIVIDEND' | 'DEPOSIT' | 'WITHDRAW';
  amount: number;
  signed_cashflow: number;
  fund_code: string;
  fund_name: string;
  note: string;
  created_at?: string;
}

export interface CashflowSummaryResponse {
  ledger_id: string;
  xirr_pct: number | null;
  simple_return_pct: number;
  total_invested: number;
  total_withdrawn: number;
  net_invested: number;
  current_equity: number;
  net_profit: number;
  is_estimated: boolean;
  missing_opening_principal?: boolean;
  opening_principal_gap?: number;
  opening_balance_warning?: string;
  source_label: string;
  record_count: number;
  records: CashflowRecord[];
}

export interface ValuationHealth {
  fund_code: string;
  fund_name: string;
  sample_days: number;
  mae_pct: number | null;
  rmse_pct: number | null;
  mean_bias_pct: number;
  scale_factor: number;
  corr: number | null;
  stars: number;
  trust_level: 'high' | 'medium' | 'low' | 'collecting';
  attribution_code: string;
  attribution_label: string;
  self_repair_applied: boolean;
  calibrated_chg_pct: number | null;
  action_advice: string;
}

export interface ValuationCalibrationSummary {
  total_funds: number;
  calibrated_funds: number;
  self_repaired_count: number;
  portfolio_avg_mae_pct: number | null;
  drift_alert_count: number;
  drift_alerts: Array<{
    fund_code: string;
    fund_name: string;
    attribution_code: string;
    attribution_label: string;
    mae_pct: number | null;
    advice: string;
  }>;
}

export interface MacroCreditDimension {
  key: string;
  name: string;
  value_str: string;
  signal: string;
  score: number;
  is_fallback: boolean;
  note: string;
}

export interface MacroFundamentalResponse {
  ledger_id: string;
  macro_credit: {
    updated_at?: string;
    macro_date?: string;
    macro_credit_score: number;
    regime_label: string;
    equity_tilt_pct: number;
    is_fallback: boolean;
    partial_fallback?: boolean;
    dimensions: MacroCreditDimension[];
  };
  portfolio_events: {
    inspected_holdings: number;
    alert_count: number;
    high_risk_count: number;
    alerts: Array<{
      fund_code: string;
      fund_name: string;
      event_type: string;
      severity: 'high' | 'medium' | 'low';
      title: string;
      detail: string;
    }>;
  };
}

export interface PaperTradingCI {
  status: 'ok' | 'insufficient';
  n_days: number;
  ann_excess_pct: number | null;
  ci90_low_pct: number | null;
  ci90_high_pct: number | null;
  significant: boolean | null;
}

export interface PaperTradingTierSummary {
  tier: string;
  label: string;
  track_type?: string;
  survivorship_note?: string;
  inception_date: string;
  latest_date: string;
  latest_nav: number;
  latest_equity: number;
  total_return_pct: number;
  bench_hs300_return_pct: number;
  bench_5050_return_pct: number;
  excess_vs_hs300_pct: number;
  excess_vs_5050_pct: number;
  max_drawdown_pct: number;
  sharpe: number | null;
  win_day_rate_pct: number;
  total_days: number;
  live_forward_days: number;
  ci_vs_hs300?: PaperTradingCI | null;
  ci_vs_5050?: PaperTradingCI | null;
  rebalance_count: number;
  cumulative_fee_pct: number;
}

export interface PaperTradingResponse {
  schema_version?: string;
  inception_date: string;
  updated_at: string;
  initial_capital: number;
  survivorship_note?: string;
  tiers: PaperTradingTierSummary[];
  production_live?: {
    started_at: string;
    live_forward_days: number;
    tiers: PaperTradingTierSummary[];
  };
}

export interface ThreeWayAttribution {
  has_holdings: boolean;
  total_cost: number;
  total_market_value: number;
  total_return_pct: number;
  market_beta_pct: number;
  selection_alpha_pct: number;
  timing_discipline_pct: number;
  identity_residual_pct: number;
  shadow_discipline_delta_pct?: number | null;
  verdict: string;
}

export interface HoldingBatchRow {
  batch_id: string;
  buy_date: string;
  shares: number;
  cost_nav: number;
  holding_days: number;
  safety_lock: boolean;
}

export interface HoldingRow {
  fund_code: string;
  fund_name: string;
  asset_class?: string;
  share_class: string;
  shares: number;
  cost_price: number;
  current_nav: number;
  market_value: number;
  weight_pct?: number;
  holding_days: number;
  min_holding_days?: number;
  max_holding_days?: number;
  first_buy_date?: string | null;
  batches_count?: number;
  safe_shares?: number;
  locked_shares?: number;
  batches?: HoldingBatchRow[];
  est_chg_pct?: number;
  official_chg_pct?: number | null;
  floating_pnl?: number;
  floating_pnl_pct?: number;
  is_official_nav: boolean;
  redemption_fee_status?: {
    fee_rate_pct: number;
    status_code: string;
    label: string;
    rule_note?: string;
  };
  take_profit?: TakeProfitSignal;
  valuation_health?: ValuationHealth;
  risk_tags: string[];
}

export interface ReconcileHoldingInput {
  fund_code: string;
  fund_name?: string;
  mode?: 'overwrite' | 'append';
  input_mode?: 'amount' | 'shares';
  shares?: number;
  cost_price?: number;
  current_nav?: number;
  market_value?: number;
  floating_pnl?: number;
  holding_days?: number;
  confirm_date?: string;
  first_buy_date?: string;
}

export interface ExposureResponse {
  status: string;
  holdings_count: number;
  total_equity: number;
  asset_classes: Record<string, number>;
  target_classes?: Record<string, number>;
  top_industries: Record<string, number>;
}

export interface RiskCheckResponse {
  active_sentry: {
    alert_count?: number;
    alerts?: Array<{
      level?: string;
      dimension?: string;
      title?: string;
      message?: string;
      action?: string;
    }>;
  };
}

export interface HoldingsResponse {
  ledger_id: string;
  count: number;
  take_profit_summary?: Record<string, number>;
  locked_holdings_summary?: {
    locked_count?: number;
    locked_amount?: number;
    locked_weight_pct?: number;
    items?: Array<Record<string, unknown>>;
    [key: string]: unknown;
  };
  dual_ac_holdings?: Array<Record<string, unknown>>;
  items: HoldingRow[];
}

export interface RebalanceItem {
  fund_code?: string;
  code?: string;
  fund_name?: string;
  name?: string;
  action?: string;
  diff_amount?: number;
  amount?: number;
  reason?: string;
  fee_note?: string;
  est_fee?: number;
  safety_warning?: string;
  safety_blocked?: boolean;
  lock_period_days?: number;
  lock_period_label?: string;
  current_weight?: number;
  target_weight?: number;
  current_weight_pct?: number;
  target_weight_pct?: number;
}

export interface RebalanceGroup {
  title: string;
  count: number;
  summary?: string;
  recovered_cash?: number;
  c_sell_count?: number;
  items: RebalanceItem[];
}

export interface ScenarioKpi {
  days: number;
  net_return_pct: number;
  h300_return_pct: number;
  alpha_vs_h300: number;
  mdd_pct: number;
  h300_mdd_pct: number;
  verdict: string;
}

export interface ScenarioBacktestResponse {
  start_date: string;
  tier: string;
  portfolio_name?: string;
  used_proxy_early?: boolean;
  proxy_note?: string;
  portfolio_weights?: Record<string, number> | null;
  dynamic_rebalance: boolean;
  kpis: {
    m3?: ScenarioKpi | null;
    m6?: ScenarioKpi | null;
    y1?: ScenarioKpi | null;
    all?: ScenarioKpi | null;
  };
  dates: string[];
  strategy_nav: number[];
  hs300_nav: number[];
  balanced_nav: number[];
}

export interface EtfPremiumItem {
  code: string;
  name: string;
  price: number;
  iopv: number;
  premium_pct: number;
  advice: string;
  is_offline_snapshot?: boolean;
  timestamp?: string;
  source_label?: string;
}

export interface DividendAdviceResponse {
  ledger_id: string;
  erp_percentile: number;
  recommended_mode: string;
  recommended_label: string;
  summary: string;
}

export interface QuotaSplitPlan {
  fund_code: string;
  fund_name: string;
  needs_split: boolean;
  total_amount: number;
  days_needed: number;
  daily_limit?: number;
  schedule?: Array<{ day_index?: number; date?: string; amount?: number }>;
  settlement?: { confirm_date?: string; description?: string; t_plus?: string };
}

export interface HoldingAgeAdvisory {
  under_7d_count: number;
  total_holdings: number;
  all_under_7d_placeholder: boolean;
  blocked_sell_count: number;
  suggested_action: string;
}

export interface BulkHoldingDaysRequest {
  ledger_id?: string | null;
  apply_all_live?: boolean;
  fund_codes?: string[] | null;
  only_under_days?: number | null;
  holding_days?: number;
  confirm_date?: string | null;
}

export interface BulkHoldingDaysResponse {
  status: string;
  updated_ledgers: string[];
  updated_count: number;
  skipped_count: number;
  applied_holding_days: number;
  applied_confirm_date: string;
  backup_created: boolean;
}

export interface SyncHoldingsNavRequest {
  ledger_id?: string | null;
  all_live_ledgers?: boolean;
  fund_codes?: string[] | null;
  force?: boolean;
}

export interface SyncHoldingsNavResponse {
  status: string;
  requested_count: number;
  already_in_elite_count: number;
  synced_count: number;
  failed_codes: string[];
  coverage_before_pct: number;
  coverage_after_pct: number;
  elite_coverage_pct: number;
  latest_date: string;
  elapsed_sec: number;
  ledger_ids?: string[];
  message?: string;
}

export interface RebalanceNarrativePillar {
  key: string;
  title: string;
  content: string;
}

export interface RebalanceAccountProfile {
  ledger_id: string;
  ledger_name: string;
  mandate: string;
  mandate_note: string;
  current_tier: string;
  recommended_reference_tier: string;
  tier_mismatch: boolean;
  tier_tip: string;
  holding_count: number;
  equity_pct: number;
  bond_pct: number;
  gold_pct: number;
  overseas_pct: number;
  top1_weight_pct: number;
  hhi: number;
  effective_n: number;
}

export interface RebalanceHumanisticCare {
  context: string;
  tag: string;
  quote: string;
}

export interface RebalanceAdvisoryNarrative {
  executive_summary: string;
  account_profile: RebalanceAccountProfile;
  valuation_data_warning?: string;
  pillars: RebalanceNarrativePillar[];
  humanistic_care?: RebalanceHumanisticCare;
  account_diagnosis?: AccountDiagnosis | null;
}

export interface RebalanceResponse {
  ledger_id: string;
  tier?: string;
  target_source?: 'ledger_smooth' | 'full_market_solved';
  target_summary?: string;
  plan_mode: string;
  is_empty: boolean;
  holding_age_advisory?: HoldingAgeAdvisory | null;
  advisory_narrative?: RebalanceAdvisoryNarrative | null;
  account_diagnosis?: AccountDiagnosis | null;
  humanistic_care?: RebalanceHumanisticCare | null;
  operation_care_quote?: RebalanceHumanisticCare | null;
  goal_comparison?: {
    target_return_pct: number;
    horizon_months: number;
    tier?: string;
    before: GoalAnalysis;
    after: GoalAnalysis;
    hit_rate_delta_pct: number;
    worst_return_delta_pct: number;
    evaluation_basis?: 'executable_orders' | 'ideal_target';
    verdict?: 'improved' | 'maintenance_only' | 'risk_tradeoff' | 'degraded' | 'neutral';
    utility_gate?: {
      triggered: boolean;
      mode: string;
      suppressed_core_trades_count: number;
      raw_hit_rate_delta_pct: number;
      raw_worst_return_delta_pct: number;
      reason: string;
    } | null;
  } | null;
  tail_sweep: RebalanceGroup;
  c_replace: RebalanceGroup;
  core_trades: RebalanceGroup;
  buffer_hold: RebalanceGroup;
  quota_split_plans?: QuotaSplitPlan[];
  funding_summary?: {
    available_cash: number;
    sell_proceeds_est: number;
    available_funding_pool: number;
    ideal_buy_amount: number;
    executable_buy_amount: number;
    funding_gap: number;
    funding_balanced: boolean;
  };
  c_to_a_opportunities?: Array<Record<string, unknown>>;
  dual_ac_holdings?: Array<Record<string, unknown>>;
  locked_holdings_summary?: Record<string, unknown>;
  cheat_sheet_lines: string[];
  cheat_sheet_text: string;
}

export type BriefingSlot = 'pre_market' | 'midday' | 'pre_close';

export interface BriefingQuantSignal {
  key: string;
  label: string;
  value_text: string;
  tone: 'positive' | 'negative' | 'neutral';
  is_live: boolean;
  impact_note: string;
}

export interface BriefingExpectationCheck {
  status: 'aligned' | 'outperformed' | 'underperformed';
  status_label: string;
  expected_bias: string;
  expected_band_pct: [number, number];
  actual_pct: number;
  delta_vs_mid_pct: number;
  baseline_source: string;
  explanation: string;
}

export interface BriefingHoldingNotice {
  fund_code: string;
  fund_name: string;
  notice_type: string;
  notice_label: string;
  title: string;
  date: string;
}

export interface BriefingMacroSurprise {
  region: string;
  region_group?: 'domestic' | 'overseas';
  indicator: string;
  importance?: number;
  actual: string;
  forecast: string;
  surprise_dir: 'above' | 'below' | 'in_line' | 'published';
  released_at: string;
}

export interface BriefingNewsItem {
  title: string;
  time: string;
  datetime?: string;
  source: string;
  source_tier: string;
  region_group?: 'domestic' | 'overseas';
  sub_category?: string;
  sub_category_label?: string;
  lang?: 'zh' | 'en';
  cross_verified: boolean;
  tags: string[];
  matched_sectors: string[];
  related_holdings: string[];
  relevance_score: number;
  url?: string;
}

export interface BriefingGroupedNews {
  domestic: {
    label: string;
    fund_notices: BriefingHoldingNotice[];
    policy_macro: BriefingNewsItem[];
    market_sector: BriefingNewsItem[];
    macro_data: BriefingMacroSurprise[];
    count: number;
  };
  overseas: {
    label: string;
    central_bank: BriefingNewsItem[];
    market_zh: BriefingNewsItem[];
    market_en: BriefingNewsItem[];
    macro_data: BriefingMacroSurprise[];
    count: number;
  };
}

export interface DailyBriefingCard {
  schema_version: string;
  briefing_id: string;
  trade_date: string;
  slot: BriefingSlot;
  slot_label: string;
  ledger_id: string;
  scope: 'portfolio_focused' | 'market_overview';
  generated_at: string;
  data_quality: 'live_verified' | 'partial_live' | 'degraded_offline';
  is_trade_day: boolean;
  has_actionable_signal: boolean;
  action_verdict: 'INFO_ONLY' | 'RISK_WATCH' | 'ACTION_REQUIRED' | 'HOLD_STEADY' | 'OFFLINE_HOLD';
  headline: string;
  notification_preview: {
    title: string;
    body_masked: string;
    body_full: string;
  };
  quant_signals: BriefingQuantSignal[];
  expectation_check: BriefingExpectationCheck | null;
  holding_notices: BriefingHoldingNotice[];
  macro_surprises: BriefingMacroSurprise[];
  matched_news: BriefingNewsItem[];
  grouped_news?: BriefingGroupedNews;
  catalysts_found: boolean;
  rule_summary: string;
  priority_actions: CutoffPriorityAction[];
  stale_reasons: string[];
}

export type EnglishSourceMode = 'summary_fold' | 'inline' | 'zh_only';

export interface BriefingPreferences {
  enabled: boolean;
  mask_amounts_in_notification: boolean;
  empty_ledger_market_fallback: boolean;
  enable_global_intel_pack: boolean;
  browser_notification_enabled: boolean;
  english_source_mode?: EnglishSourceMode;
  auto_prepare_on_open?: boolean;
  slots: {
    pre_market: { enabled: boolean; time: string };
    midday: { enabled: boolean; time: string };
    pre_close: { enabled: boolean; time: string };
  };
}

export interface TodayBriefingsResponse {
  trade_date: string;
  is_trade_day: boolean;
  ledger_id: string;
  recommended_slot?: BriefingSlot;
  next_slot: BriefingSlot | null;
  next_slot_time?: string | null;
  unread_count: number;
  latest_unread_card?: DailyBriefingCard | null;
  slots: {
    pre_market: DailyBriefingCard | null;
    midday: DailyBriefingCard | null;
    pre_close: DailyBriefingCard | null;
  };
  latest_archive?: {
    trade_date: string;
    slots: Partial<Record<BriefingSlot, DailyBriefingCard>>;
  } | null;
  preferences: BriefingPreferences;
}

export interface BriefingDiagnosticsResponse {
  ledger_id: string;
  is_trade_day: boolean;
  recommended_slot?: BriefingSlot;
  next_slot?: BriefingSlot | null;
  next_slot_time?: string | null;
  scheduler_running: boolean;
  last_tick_at?: string | null;
  last_triggered_slot?: string | null;
  desktop_poller_connected: boolean;
  desktop_poller_last_seen_sec?: number | null;
  web_poller_connected: boolean;
  web_poller_last_seen_sec?: number | null;
}

export interface BriefingPendingItem {
  briefing_id: string;
  slot: BriefingSlot;
  slot_label: string;
  ledger_id: string;
  trade_date: string;
  title: string;
  body: string;
  action_verdict?: string;
  is_test?: boolean;
}

export interface FundDetailResponse {
  fund_code: string;
  fund_name: string;
  is_fallback: boolean;
  latest_nav: number;
  latest_ac_nav: number;
  nav_date: string;
  daily_return_pct: number;
  fund_type: string;
  risk_level: string;
  charts: {
    dates: string[];
    unit_nav: number[];
    ac_nav: number[];
    cum_return_pct: number[];
  };
  historical_performance: Array<{
    period: string;
    fund_return_pct: number;
    benchmark_return_pct: number | null;
    excess_return_pct: number | null;
  }>;
  historical_nav: Array<{
    date: string;
    unit_nav: number;
    ac_nav: number;
    daily_return_pct: number;
    dividend: string;
  }>;
  dca_monthly: number;
  dca_simulation: Array<{
    period: string;
    periods: number;
    monthly_amount: number;
    total_invested: number;
    final_value: number;
    profit: number;
    return_pct: number;
    annualized_pct: number;
  }>;
  analytics: {
    window_days?: number;
    window_label?: string;
    categories?: Array<{ key: string; name: string; score: number; grade: string; desc: string }>;
    sub_metrics?: {
      return_ability: Array<{ name: string; value: string; hint: string }>;
      risk_control: Array<{ name: string; value: string; hint: string }>;
      tracking_ability: Array<{ name: string; value: string; hint: string }>;
      cost_performance: Array<{ name: string; value: string; hint: string }>;
    };
  };
  managers: Array<{
    name: string;
    start_date: string;
    end_date: string;
    is_current: boolean;
    days: number;
    return_pct: number | null;
    work_time: string;
    fund_size: string;
  }>;
  holdings_distribution: {
    quarter_label: string;
    asset_allocation: Array<{ name: string; pct: number }>;
    industry_distribution: Array<{ industry: string; weight_pct: number }>;
    top_stocks: Array<{
      stock_code: string;
      stock_name: string;
      weight_pct: number;
      shares_wan: string;
      value_wan: string;
    }>;
  };
  profile: {
    full_name: string;
    short_name: string;
    fund_code: string;
    fund_type: string;
    establish_date: string;
    scale_yi: number | null;
    company: string;
    custodian: string;
    benchmark: string;
    tracking_target: string;
    risk_level: string;
  };
  notices: Array<{ id: string; title: string; date: string; category: string; url: string }>;
  product_summary: {
    operation_mode: string;
    risk_level: string;
    invest_scope: string;
    dividend_policy: string;
    official_summary_url: string;
  };
  trading_rules: {
    purchase_status: string;
    redemption_status: string;
    min_purchase: string;
    min_dca: string;
    source_rate: string;
    discount_rate: string;
    management_fee: string;
    custody_fee: string;
    sales_service_fee: string;
    purchase_tiers: Array<{ condition: string; rate: string }>;
    redemption_tiers: Array<{ condition: string; rate: string }>;
    settlement_note: string;
  };
}

const API_BASE = '';

type TauriInvokeFn = (cmd: string, args?: Record<string, unknown>) => Promise<unknown>;

function getTauriLocalCoreInvoke(): TauriInvokeFn | null {
  if (typeof window === 'undefined') return null;
  const host = window.location?.hostname || '';
  const proto = window.location?.protocol || '';
  // Desktop Tauri navigates to http://127.0.0.1:<port> (FastAPI sidecar),
  // whereas Android/Standalone Tauri serves web/dist from tauri://localhost or https://tauri.localhost.
  const isTauriAssetOrigin =
    proto === 'tauri:' || host === 'tauri.localhost' || host.endsWith('.tauri.localhost');
  if (!isTauriAssetOrigin) return null;
  const w = window as unknown as {
    __TAURI__?: { core?: { invoke?: TauriInvokeFn } };
    __TAURI_INTERNALS__?: { invoke?: TauriInvokeFn };
  };
  return w.__TAURI__?.core?.invoke || w.__TAURI_INTERNALS__?.invoke || null;
}

export function isMobileLocalCore(): boolean {
  return getTauriLocalCoreInvoke() !== null;
}

function getLocalSessionAuthToken(): string {
  if (typeof document === 'undefined') return '';
  const meta = document.querySelector('meta[name="agy2-session-token"]');
  return meta?.getAttribute('content')?.trim() || '';
}

async function requestJson<T>(url: string, init?: RequestInit): Promise<T> {
  const tauriInvoke = getTauriLocalCoreInvoke();
  if (tauriInvoke) {
    const method = (init?.method || 'GET').toUpperCase();
    const body = typeof init?.body === 'string' ? init.body : null;
    try {
      const data = await tauriInvoke('agy2_api', { method, url, body });
      return data as T;
    } catch (err) {
      throw new Error(typeof err === 'string' ? err : err instanceof Error ? err.message : '本地轻核调用失败');
    }
  }
  const token = getLocalSessionAuthToken();
  const baseHeaders: Record<string, string> = { 'Content-Type': 'application/json' };
  if (token) baseHeaders['X-AGY2-Token'] = token;
  const res = await fetch(`${API_BASE}${url}`, {
    ...init,
    headers: { ...baseHeaders, ...(init?.headers as Record<string, string> | undefined) },
  });
  if (!res.ok) {
    let detail = `请求失败 (${res.status})`;
    try {
      const err = await res.json();
      if (err?.detail) detail = String(err.detail);
    } catch {
      // ignore parse error
    }
    throw new Error(detail);
  }
  return res.json() as Promise<T>;
}

export const api = {
  getLedgers: () => requestJson<{ active_ledger_id: string; items: LedgerMeta[] }>('/api/v1/ledgers'),
  setActiveLedger: (ledger_id: string) =>
    requestJson<{ active_ledger_id: string; switched: boolean }>('/api/v1/ledgers/active', {
      method: 'POST',
      body: JSON.stringify({ ledger_id }),
    }),
  createLedger: (name: string, initial_cash = 0, description?: string) =>
    requestJson<{ ledger_id: string; name: string; available_cash?: number; created: boolean; undo_snapshot_id?: string | null }>('/api/v1/ledgers', {
      method: 'POST',
      body: JSON.stringify({ name, initial_cash, description }),
    }),
  updateLedger: (ledgerId: string, payload: { name?: string; description?: string; available_cash?: number }) =>
    requestJson<{ ledger_id: string; name: string; description?: string; updated: boolean; undo_snapshot_id?: string | null; undo_summary?: string | null }>(
      `/api/v1/ledgers/${encodeURIComponent(ledgerId)}`,
      {
        method: 'PATCH',
        body: JSON.stringify(payload),
      }
    ),
  deleteLedger: (ledgerId: string) =>
    requestJson<{ ledger_id: string; deleted: boolean; active_ledger_id?: string; undo_snapshot_id?: string | null; undo_summary?: string | null }>(
      `/api/v1/ledgers/${encodeURIComponent(ledgerId)}`,
      { method: 'DELETE' }
    ),
  cloneLedger: (ledgerId: string, target_name?: string) =>
    requestJson<{ ledger_id: string; name: string; cloned: boolean }>(
      `/api/v1/ledgers/${encodeURIComponent(ledgerId)}/clone`,
      {
        method: 'POST',
        body: JSON.stringify({ target_name }),
      }
    ),
  getOverview: async (ledgerId?: string, force = false) => {
    const q = new URLSearchParams();
    if (ledgerId) q.set('ledger_id', ledgerId);
    if (force) q.set('force', 'true');
    const qs = q.toString();
    const data = await requestJson<OverviewResponse>(`/api/v1/overview${qs ? `?${qs}` : ''}`);
    // On Android pure-local Rust core, optionally overlay live EastMoney A-share index quotes (fast 2.5s timeout, seamless offline fallback)
    if (isMobileLocalCore()) {
      try {
        const ctrl = new AbortController();
        const timer = window.setTimeout(() => ctrl.abort(), 2500);
        const emRes = await fetch(
          'https://push2.eastmoney.com/api/qt/ulist.np/get?fltt=2&fields=f2,f3,f12,f14&secids=1.000300,1.000688,1.000922',
          { signal: ctrl.signal }
        );
        window.clearTimeout(timer);
        if (emRes.ok) {
          const emJson = await emRes.json();
          const diff = emJson?.data?.diff;
          if (Array.isArray(diff) && diff.length > 0) {
            const merged: Record<string, IndexQuote> = { ...(data.indices || {}) };
            for (const row of diff) {
              const code = String(row?.f12 || '').trim();
              const pt = Number(row?.f2);
              const chg = Number(row?.f3);
              if (code && Number.isFinite(pt) && pt > 0) {
                merged[`sh${code}`] = {
                  name: String(row?.f14 || code),
                  point: pt,
                  change_pct: Number.isFinite(chg) ? chg : null,
                  is_fallback: false,
                };
              }
            }
            data.indices = merged;
            data.is_official_nav = false;
            if (data.market_verdict) {
              data.market_verdict.data_safety_note = '指数实时行情已联网 · 量化计算 100% 本地完成';
            }
          }
        }
      } catch {
        // Offline or network timeout -> silently retain accurate local bundle closing indices
      }
    }
    return data;
  },
  getBlueprint: (
    riskLevel: string,
    amount: number,
    fundCount = 6,
    model = 'all_weather',
    targetReturnPct = 10,
    horizonMonths = 12,
    force = false,
    universeMode: UniverseMode = 'index_only',
    excludeCodes?: string[],
    includeCodes?: string[]
  ) => {
    const q = new URLSearchParams({
      risk_level: riskLevel,
      amount: String(amount),
      fund_count: String(fundCount),
      model,
      target_return_pct: String(targetReturnPct),
      horizon_months: String(horizonMonths),
      universe_mode: universeMode,
    });
    if (force) q.set('force', 'true');
    if (excludeCodes && excludeCodes.length > 0) q.set('exclude_codes', excludeCodes.join(','));
    if (includeCodes && includeCodes.length > 0) q.set('include_codes', includeCodes.join(','));
    return requestJson<BlueprintResponse>(`/api/v1/recommend/blueprint?${q.toString()}`);
  },
  startQuantSolve: (params: {
    risk_level: string;
    amount: number;
    fund_count: number;
    model: string;
    target_return_pct: number;
    horizon_months: number;
    universe_mode: UniverseMode;
    period: string;
    force?: boolean;
    exclude_codes?: string[];
    include_codes?: string[];
  }) =>
    requestJson<QuantSolveJobResponse>('/api/v1/quant/solve', {
      method: 'POST',
      body: JSON.stringify(params),
    }),
  pollQuantSolve: (jobId: string) =>
    requestJson<QuantSolveJobResponse>(`/api/v1/quant/solve/${encodeURIComponent(jobId)}`),
  getLakehouseStatus: () => requestJson<LakehouseStatus>('/api/v1/lakehouse/status'),
  syncLakehouseDaily: (cooldownMinutes = 30, preferBundle = true) =>
    requestJson<{
      status: string;
      sync_channel?: string;
      source?: string;
      updated_dates?: number;
      latest_date?: string;
      message?: string;
      requests_used?: number;
    }>('/api/v1/lakehouse/sync_daily', {
      method: 'POST',
      body: JSON.stringify({ cooldown_minutes: cooldownMinutes, prefer_bundle: preferBundle }),
    }),
  syncHoldingsNav: (params: SyncHoldingsNavRequest = {}) =>
    requestJson<SyncHoldingsNavResponse>('/api/v1/lakehouse/sync_holdings_nav', {
      method: 'POST',
      body: JSON.stringify(params),
    }),
  getBacktestSummary: (ledgerId?: string) =>
    requestJson<BacktestSummaryResponse>(`/api/v1/backtest/summary${ledgerId ? `?ledger_id=${encodeURIComponent(ledgerId)}` : ''}`),
  getBacktestCurves: (
    tier = 'C3',
    model = 'all_weather',
    fundCount = 6,
    period = '1y',
    mode = 'model_live',
    targetReturnPct = 10,
    horizonMonths = 12,
    force = false,
    universeMode: UniverseMode = 'index_only',
    excludeCodes?: string[],
    includeCodes?: string[]
  ) => {
    const q = new URLSearchParams({
      tier,
      model,
      fund_count: String(fundCount),
      period,
      mode,
      target_return_pct: String(targetReturnPct),
      horizon_months: String(horizonMonths),
      universe_mode: universeMode,
    });
    if (force) q.set('force', 'true');
    if (excludeCodes && excludeCodes.length > 0) q.set('exclude_codes', excludeCodes.join(','));
    if (includeCodes && includeCodes.length > 0) q.set('include_codes', includeCodes.join(','));
    return requestJson<BacktestCurvesResponse>(`/api/v1/charts/backtest_curves?${q.toString()}`);
  },
  getCrowdingQuadrant: (ledgerId?: string, codes?: string[]) => {
    const q = new URLSearchParams();
    if (ledgerId) q.set('ledger_id', ledgerId);
    if (codes && codes.length > 0) q.set('codes', codes.join(','));
    const qs = q.toString();
    return requestJson<{ ledger_id: string; scope_mode?: string; count: number; points: CrowdingPoint[] }>(
      `/api/v1/charts/crowding_quadrant${qs ? `?${qs}` : ''}`
    );
  },
  getHoldings: (ledgerId?: string) =>
    requestJson<{
      ledger_id: string;
      count: number;
      take_profit_summary?: TakeProfitSummary;
      valuation_calibration_summary?: ValuationCalibrationSummary;
      items: HoldingRow[];
    }>(`/api/v1/holdings${ledgerId ? `?ledger_id=${encodeURIComponent(ledgerId)}` : ''}`),
  getValuationCalibration: (ledgerId?: string) =>
    requestJson<ValuationCalibrationSummary & { ledger_id: string; items: ValuationHealth[] }>(
      `/api/v1/valuation/calibration${ledgerId ? `?ledger_id=${encodeURIComponent(ledgerId)}` : ''}`
    ),
  getMacroFundamental: (ledgerId?: string) =>
    requestJson<MacroFundamentalResponse>(
      `/api/v1/diagnose/macro_fundamental${ledgerId ? `?ledger_id=${encodeURIComponent(ledgerId)}` : ''}`
    ),
  getPaperTrading: () => requestJson<PaperTradingResponse>('/api/v1/audit/paper_trading'),
  deleteHolding: (code: string, ledgerId?: string) =>
    requestJson<{ deleted: boolean; fund_code?: string; undo_snapshot_id?: string | null; undo_summary?: string | null }>(
      `/api/v1/holdings/${encodeURIComponent(code)}${ledgerId ? `?ledger_id=${encodeURIComponent(ledgerId)}` : ''}`,
      { method: 'DELETE' }
    ),
  batchDeleteHoldings: (fund_codes: string[], ledger_id?: string, reason?: string) =>
    requestJson<{
      deleted: boolean;
      deleted_count: number;
      deleted_codes: string[];
      undo_snapshot_id?: string | null;
      undo_summary?: string | null;
    }>('/api/v1/holdings/batch_delete', {
      method: 'POST',
      body: JSON.stringify({ ledger_id, fund_codes, reason }),
    }),
  updateCash: (available_cash: number, ledger_id?: string) =>
    requestJson<{ available_cash: number; updated: boolean; undo_snapshot_id?: string | null; undo_summary?: string | null }>('/api/v1/holdings/cash', {
      method: 'POST',
      body: JSON.stringify({ ledger_id, available_cash }),
    }),
  bulkUpdateHoldingDays: (params: BulkHoldingDaysRequest) =>
    requestJson<BulkHoldingDaysResponse>('/api/v1/holdings/bulk_holding_days', {
      method: 'POST',
      body: JSON.stringify(params),
    }),
  getDiagnoseExposure: (ledgerId?: string) =>
    requestJson<ExposureResponse>(`/api/v1/diagnose/exposure${ledgerId ? `?ledger_id=${encodeURIComponent(ledgerId)}` : ''}`),
  getDiagnoseRiskCheck: (ledgerId?: string) =>
    requestJson<RiskCheckResponse>(`/api/v1/diagnose/risk_check${ledgerId ? `?ledger_id=${encodeURIComponent(ledgerId)}` : ''}`),
  getDiagnoseOverlap: (ledgerId?: string) =>
    requestJson<Record<string, unknown>>(`/api/v1/diagnose/overlap${ledgerId ? `?ledger_id=${encodeURIComponent(ledgerId)}` : ''}`),
  getDiagnoseStress: (ledgerId?: string) =>
    requestJson<Record<string, unknown>>(`/api/v1/diagnose/stress_test${ledgerId ? `?ledger_id=${encodeURIComponent(ledgerId)}` : ''}`),
  getTenDimVotes: (ledgerId?: string) =>
    requestJson<{
      overall_regime: string;
      valid_count?: number;
      effective_vote_count?: number;
      votes: Array<Record<string, unknown>>;
    }>(
      `/api/v1/diagnose/ten_dim_votes${ledgerId ? `?ledger_id=${encodeURIComponent(ledgerId)}` : ''}`
    ),
  getWatchlist: () =>
    requestJson<{ items: Array<{ code: string; name: string; asset_type: string; change_pct: number }> }>('/api/v1/watchlist'),
  addWatchlistItem: (code: string, name: string) =>
    requestJson<{ items: Array<{ code: string; name: string; asset_type: string; change_pct: number }> }>('/api/v1/watchlist', {
      method: 'POST',
      body: JSON.stringify({ action: 'add', code, name }),
    }),
  removeWatchlistItem: (code: string) =>
    requestJson<{ items: Array<{ code: string; name: string; asset_type: string; change_pct: number }> }>(
      `/api/v1/watchlist/${encodeURIComponent(code)}`,
      { method: 'DELETE' }
    ),
  searchFunds: (q: string, limit = 8) =>
    requestJson<{ items: Array<{ code: string; name: string; asset_type: string; sector: string }> }>(
      `/api/v1/funds/search?q=${encodeURIComponent(q)}&limit=${limit}`
    ),
  getFundDetail: (fundCode: string, dcaMonthly = 1000) =>
    requestJson<FundDetailResponse>(
      `/api/v1/funds/${encodeURIComponent(fundCode)}/detail?dca_monthly=${encodeURIComponent(String(dcaMonthly))}`
    ),
  getScenarioBacktest: (
    startDate: string,
    tier = 'C3',
    dynamicRebalance = true,
    solvedOpts?: {
      model?: string;
      fundCount?: number;
      targetReturnPct?: number;
      horizonMonths?: number;
      universeMode?: UniverseMode;
      excludeCodes?: string[];
      includeCodes?: string[];
    }
  ) => {
    const q = new URLSearchParams();
    q.set('start_date', startDate);
    q.set('tier', tier);
    q.set('dynamic_rebalance', dynamicRebalance ? 'true' : 'false');
    if (solvedOpts?.model) q.set('model', solvedOpts.model);
    if (solvedOpts?.fundCount !== undefined) q.set('fund_count', String(solvedOpts.fundCount));
    if (solvedOpts?.targetReturnPct !== undefined) q.set('target_return_pct', String(solvedOpts.targetReturnPct));
    if (solvedOpts?.horizonMonths !== undefined) q.set('horizon_months', String(solvedOpts.horizonMonths));
    if (solvedOpts?.universeMode) q.set('universe_mode', solvedOpts.universeMode);
    if (solvedOpts?.excludeCodes && solvedOpts.excludeCodes.length > 0) q.set('exclude_codes', solvedOpts.excludeCodes.join(','));
    if (solvedOpts?.includeCodes && solvedOpts.includeCodes.length > 0) q.set('include_codes', solvedOpts.includeCodes.join(','));
    return requestJson<ScenarioBacktestResponse>(`/api/v1/charts/scenario_backtest?${q.toString()}`);
  },
  getEtfPremiums: () =>
    requestJson<{
      alert_count: number;
      is_offline_snapshot?: boolean;
      snapshot_timestamp?: string;
      source_label?: string;
      items: EtfPremiumItem[];
    }>('/api/v1/tools/etf_premiums'),
  getDividendAdvice: (ledgerId?: string) =>
    requestJson<DividendAdviceResponse>(
      `/api/v1/tools/dividend_advice${ledgerId ? `?ledger_id=${encodeURIComponent(ledgerId)}` : ''}`
    ),
  getAuditTrackers: (ledgerId?: string) =>
    requestJson<{
      shadow_tracker?: Record<string, unknown>;
      forward_audit?: Record<string, unknown>;
      three_way_attribution?: ThreeWayAttribution;
      public_paper_trading?: PaperTradingResponse;
      recent_logs_count?: number;
      recent_logs?: Array<Record<string, unknown>>;
    }>(`/api/v1/audit/trackers${ledgerId ? `?ledger_id=${encodeURIComponent(ledgerId)}` : ''}`),
  getPrivateFourDimAudit: async (ledgerId?: string, tier = 'C3'): Promise<PrivateFourDimAuditResponse> => {
    if (isMobileLocalCore()) {
      return {
        ledger_id: ledgerId || '',
        chain_verified: false,
        head_sha256: '',
        total_snapshots: 0,
        verified_snapshots: 0,
        degraded_snapshots: 0,
        latest_snapshot_date: '',
        maturity_stage: 'MOBILE_LOCAL_UNSUPPORTED',
        quality_gate: 'DEGRADED',
        dim_a_advice_accuracy: {
          status: 'PENDING',
          horizons: {},
          lakehouse_subset: {},
          non_lakehouse_subset: {},
          hold_or_degraded_ratio_pct: 0,
          summary: '移动端纯本地内核暂未同步私有哈希链审计账本，请在桌面端或连接后端后查看。',
        },
        dim_b_prediction_boundary: {
          latest_lag_trade_days: 0,
          lakehouse_coverage_pct: 0,
          ten_dim_valid_count: 0,
          degraded_ratio_pct: 100,
          honest_boundary_note: '当前为移动端离线只读视图，四维实证回检需连接本地桌面/Web 后端运行。',
        },
        dim_c_risk_defense: {
          live_max_drawdown_pct: 0,
          shadow_hold_max_drawdown_pct: 0,
          drawdown_saved_pct: 0,
          lock_period_warnings_count: 0,
          penalty_7d_blocks_count: 0,
          summary: '暂未接入私有快照序列。',
        },
        dim_d_money_making: {
          baseline_date: '',
          baseline_total_equity: 0,
          live_total_equity: 0,
          shadow_hold_total_equity: 0,
          live_ret_pct: 0,
          shadow_hold_ret_pct: 0,
          net_excess_ret_pct: 0,
          net_excess_yuan: 0,
          cumulative_friction_yuan: 0,
          verdict: '待连接桌面/Web 后端同步',
        },
        recent_snapshots: [],
      };
    }
    const q = new URLSearchParams();
    if (ledgerId) q.set('ledger_id', ledgerId);
    if (tier) q.set('tier', tier);
    return requestJson<PrivateFourDimAuditResponse>(`/api/v1/audit/private_verdict?${q.toString()}`);
  },
  recordPrivateAuditSnapshot: async (params: {
    ledger_id?: string;
    tier?: string;
    record_all_live?: boolean;
    force_update_same_day?: boolean;
  }): Promise<PrivateAuditSnapshotResponse> => {
    if (isMobileLocalCore()) {
      throw new Error('移动端纯本地模式暂不支持写入私有 SHA256 快照账本，请在桌面端或 Web 后端执行。');
    }
    return requestJson<PrivateAuditSnapshotResponse>('/api/v1/audit/private_snapshot', {
      method: 'POST',
      body: JSON.stringify({
        ledger_id: params.ledger_id,
        tier: params.tier || 'C3',
        record_all_live: Boolean(params.record_all_live),
        force_update_same_day: Boolean(params.force_update_same_day),
      }),
    });
  },
  freezeShadowBaseline: (ledger_id: string, baseline_name?: string) =>
    requestJson<{ frozen: boolean; baseline_name: string; frozen_date: string }>('/api/v1/shadow/freeze', {
      method: 'POST',
      body: JSON.stringify({ ledger_id, baseline_name }),
    }),
  getBackups: () =>
    requestJson<{
      count: number;
      snapshots: Array<{
        snapshot_id: string;
        timestamp?: string;
        created_at?: string;
        reason?: string;
        display_reason?: string;
        holdings_count?: number;
        total_equity?: number;
      }>;
    }>('/api/v1/backups'),
  createBackup: (reason = '手动冷备快照') =>
    requestJson<{ created: boolean; snapshot_id: string; reason: string; display_reason?: string }>('/api/v1/backups', {
      method: 'POST',
      body: JSON.stringify({ reason }),
    }),
  restoreBackup: (snapshot_id: string) =>
    requestJson<{ restored: boolean; snapshot_id?: string }>('/api/v1/backups/restore', {
      method: 'POST',
      body: JSON.stringify({ snapshot_id }),
    }),
  exportLedgerJson: (ledgerId?: string) =>
    requestJson<Record<string, unknown>>(
      `/api/v1/ledger/export${ledgerId ? `?ledger_id=${encodeURIComponent(ledgerId)}` : ''}`
    ),
  importLedgerJson: (payload: {
    ledger_id?: string;
    holdings: unknown;
    available_cash?: number;
    replace_existing?: boolean;
  }) =>
    requestJson<{
      status: string;
      ledger_id: string;
      holdings_count: number;
      imported_count?: number;
      undo_snapshot_id?: string | null;
      undo_summary?: string | null;
    }>('/api/v1/ledger/import', {
      method: 'POST',
      body: JSON.stringify(payload),
    }),
  getRebalance: (
    ledgerId?: string,
    targetReturnPct = 10,
    horizonMonths = 12,
    opts?: {
      tier?: string;
      targetSource?: 'ledger_smooth' | 'full_market_solved';
      model?: string;
      fundCount?: number;
      universeMode?: UniverseMode;
      excludeCodes?: string[];
      includeCodes?: string[];
    }
  ) => {
    const q = new URLSearchParams();
    if (ledgerId) q.set('ledger_id', ledgerId);
    q.set('target_return_pct', String(targetReturnPct));
    q.set('horizon_months', String(horizonMonths));
    if (opts?.tier) q.set('tier', opts.tier);
    if (opts?.targetSource) q.set('target_source', opts.targetSource);
    if (opts?.model) q.set('model', opts.model);
    if (opts?.fundCount !== undefined) q.set('fund_count', String(opts.fundCount));
    if (opts?.universeMode) q.set('universe_mode', opts.universeMode);
    if (opts?.excludeCodes && opts.excludeCodes.length > 0) q.set('exclude_codes', opts.excludeCodes.join(','));
    if (opts?.includeCodes && opts.includeCodes.length > 0) q.set('include_codes', opts.includeCodes.join(','));
    return requestJson<RebalanceResponse>(`/api/v1/rebalance?${q.toString()}`);
  },
  getCheckin: () =>
    requestJson<{ date?: string; checked_codes?: Record<string, { checked?: boolean; action?: string; amount?: number; ts?: string } | boolean> }>(
      '/api/v1/rebalance/checkin'
    ),
  saveCheckinItem: (fund_code: string, action: string, amount: number, checked: boolean) =>
    requestJson<{ date?: string; checked_codes?: Record<string, unknown> }>('/api/v1/rebalance/checkin', {
      method: 'POST',
      body: JSON.stringify({ fund_code, action, amount, checked }),
    }),
  planCashflow: (
    monthly_cash: number,
    ledger_id?: string,
    opts?: {
      targetSource?: 'ledger_smooth' | 'full_market_solved';
      tier?: string;
      model?: string;
      fundCount?: number;
      universeMode?: string;
      targetReturnPct?: number;
      horizonMonths?: number;
      excludeCodes?: string[];
      includeCodes?: string[];
    }
  ) => {
    const body: Record<string, unknown> = {
      ledger_id,
      monthly_new_cash: monthly_cash,
      plan_months: 1,
      emergency_reserve: 0,
    };
    if (opts?.targetSource) body.target_source = opts.targetSource;
    if (opts?.tier) body.tier = opts.tier;
    if (opts?.model) body.model = opts.model;
    if (opts?.fundCount !== undefined) body.fund_count = opts.fundCount;
    if (opts?.universeMode) body.universe_mode = opts.universeMode;
    if (opts?.targetReturnPct !== undefined) body.target_return_pct = opts.targetReturnPct;
    if (opts?.horizonMonths !== undefined) body.horizon_months = opts.horizonMonths;
    if (opts?.excludeCodes && opts.excludeCodes.length > 0) body.exclude_codes = opts.excludeCodes;
    if (opts?.includeCodes && opts.includeCodes.length > 0) body.include_codes = opts.includeCodes;
    return requestJson<{ dca_plan?: Record<string, unknown> }>('/api/v1/cashflow/plan', {
      method: 'POST',
      body: JSON.stringify(body),
    });
  },
  importText: (text: string, mode: 'preview' | 'merge' | 'overwrite', ledger_id?: string) =>
    requestJson<{ parsed_count: number; applied: boolean; items: Array<Record<string, unknown>> }>('/api/v1/import/text', {
      method: 'POST',
      body: JSON.stringify({ ledger_id, text, mode }),
    }),
  importOcr: async (file: File, mode: 'preview' | 'merge' | 'overwrite', ledger_id?: string) => {
    if (isMobileLocalCore()) {
      const base64DataUrl = await new Promise<string>((resolve, reject) => {
        const reader = new FileReader();
        reader.onload = () => resolve(String(reader.result || ''));
        reader.onerror = () => reject(new Error('读取本地截图失败，请重新选择图片'));
        reader.readAsDataURL(file);
      });
      const ocrText = await recognizeImageNativeOcr(base64DataUrl);
      if (!ocrText.trim()) {
        throw new Error('离线 OCR 未在截图中识别到文字，请上传清晰的支付宝/天天基金持仓截图');
      }
      return requestJson<{
        parsed_count: number;
        applied: boolean;
        items: Array<Record<string, unknown>>;
        account_name?: string | null;
        declared_total_mv?: number | null;
        declared_cash?: number | null;
        in_transit_notes?: string[];
        sum_mv?: number;
        sum_check_diff?: number | null;
        sum_check_warning?: string | null;
      }>('/api/v1/import/text', {
        method: 'POST',
        body: JSON.stringify({ ledger_id, text: ocrText, mode }),
      });
    }
    const fd = new FormData();
    fd.append('file', file);
    fd.append('mode', mode);
    if (ledger_id) fd.append('ledger_id', ledger_id);
    const token = getLocalSessionAuthToken();
    const res = await fetch('/api/v1/import/ocr', {
      method: 'POST',
      body: fd,
      headers: token ? { 'X-AGY2-Token': token } : undefined,
    });
    if (!res.ok) {
      const err = await res.json().catch(() => ({}));
      throw new Error(err?.detail || `OCR 请求失败 (${res.status})`);
    }
    return res.json() as Promise<{
      parsed_count: number;
      applied: boolean;
      items: Array<Record<string, unknown>>;
      account_name?: string | null;
      declared_total_mv?: number | null;
      declared_cash?: number | null;
      in_transit_notes?: string[];
      sum_mv?: number;
      sum_check_diff?: number | null;
      sum_check_warning?: string | null;
    }>;
  },
  parseOcrBatch: async (files: File[]) => {
    if (isMobileLocalCore()) {
      throw new Error('移动端本地离线内核暂不支持多图批量 OCR，请在桌面/Web 端识别后导入账本 JSON 备份。');
    }
    const fd = new FormData();
    for (const f of files) {
      fd.append('files', f);
    }
    const token = getLocalSessionAuthToken();
    const res = await fetch('/api/v1/import/ocr_batch', {
      method: 'POST',
      body: fd,
      headers: token ? { 'X-AGY2-Token': token } : undefined,
    });
    if (!res.ok) {
      const err = await res.json().catch(() => ({}));
      throw new Error(err?.detail || `批量 OCR 请求失败 (${res.status})`);
    }
    return res.json() as Promise<OcrBatchResponse>;
  },
  commitBatchAccounts: (params: {
    accounts: BatchAccountCommitPayload[];
    mode?: 'merge' | 'overwrite';
    default_holding_days?: number;
    assume_over_7d?: boolean;
  }) => {
    if (isMobileLocalCore()) {
      return Promise.reject(new Error('移动端本地离线内核暂不支持多账户批量建账，请逐个账本导入或使用桌面/Web 端。'));
    }
    return requestJson<BatchAccountCommitResponse>('/api/v1/import/commit_batch_accounts', {
      method: 'POST',
      body: JSON.stringify(params),
    });
  },
  getConsolidatedLedgers: (ledgerIds?: string[]) => {
    const q = ledgerIds && ledgerIds.length > 0 ? `?ledger_ids=${encodeURIComponent(ledgerIds.join(','))}` : '';
    return requestJson<ConsolidatedLedgersResponse>(`/api/v1/ledgers/consolidated${q}`);
  },
  commitImport: (
    items: Array<Record<string, unknown>>,
    mode: 'merge' | 'overwrite',
    ledger_id?: string,
    available_cash?: number,
    default_holding_days?: number
  ) =>
    requestJson<{ applied: boolean; committed_count: number; mode: string; undo_snapshot_id?: string | null; undo_summary?: string | null }>('/api/v1/import/commit', {
      method: 'POST',
      body: JSON.stringify({ ledger_id, mode, items, available_cash, default_holding_days }),
    }),
  reconcileManual: (updates: ReconcileHoldingInput[], ledger_id?: string) =>
    requestJson<{ applied: boolean; modified_count: number; undo_snapshot_id?: string | null; undo_summary?: string | null }>('/api/v1/holdings/reconcile', {
      method: 'POST',
      body: JSON.stringify({ ledger_id, updates, dry_run: false }),
    }),
  buildStagedEntryPlan: (params: {
    items: BlueprintItem[];
    total_amount: number;
    horizon_months: number;
    mode: 'smart_3_tranche' | 'dca_4_week' | 'lump_sum';
    market_regime?: string;
  }) =>
    requestJson<StagedEntryPlanResponse>('/api/v1/plan/staged_entry', {
      method: 'POST',
      body: JSON.stringify(params),
    }),
  getCutoffBrief: (
    ledgerId?: string,
    targetProfitPct = 15,
    opts?: {
      targetSource?: string;
      tier?: string;
      model?: string;
      fundCount?: number;
      universeMode?: string;
      horizonMonths?: number;
    }
  ) => {
    const q = new URLSearchParams();
    if (ledgerId) q.set('ledger_id', ledgerId);
    q.set('target_profit_pct', String(targetProfitPct));
    if (opts?.targetSource) q.set('target_source', opts.targetSource);
    if (opts?.tier) q.set('tier', opts.tier);
    if (opts?.model) q.set('model', opts.model);
    if (opts?.fundCount !== undefined) q.set('fund_count', String(opts.fundCount));
    if (opts?.universeMode) q.set('universe_mode', opts.universeMode);
    if (opts?.horizonMonths !== undefined) q.set('horizon_months', String(opts.horizonMonths));
    return requestJson<CutoffQuickBriefResponse>(`/api/v1/trading/cutoff_brief?${q.toString()}`);
  },
  getLedgerCashflows: (ledgerId?: string) =>
    requestJson<CashflowSummaryResponse>(
      `/api/v1/ledger/cashflows${ledgerId ? `?ledger_id=${encodeURIComponent(ledgerId)}` : ''}`
    ),
  addLedgerCashflow: (params: {
    ledger_id?: string;
    date: string;
    tx_type: 'BUY' | 'SELL' | 'DIVIDEND' | 'DEPOSIT' | 'WITHDRAW';
    amount: number;
    fund_code?: string;
    fund_name?: string;
    note?: string;
  }) =>
    requestJson<{ added: CashflowRecord; summary: CashflowSummaryResponse }>('/api/v1/ledger/cashflows', {
      method: 'POST',
      body: JSON.stringify(params),
    }),
  deleteLedgerCashflow: (recordId: string, ledgerId?: string) =>
    requestJson<{ deleted: boolean; record_id: string; summary: CashflowSummaryResponse }>(
      `/api/v1/ledger/cashflows/${encodeURIComponent(recordId)}${ledgerId ? `?ledger_id=${encodeURIComponent(ledgerId)}` : ''}`,
      { method: 'DELETE' }
    ),
  seedOpeningCashflow: (ledgerId?: string) =>
    requestJson<{ seeded: boolean; record: CashflowRecord | null; summary: CashflowSummaryResponse }>(
      `/api/v1/ledger/cashflows/seed_opening${ledgerId ? `?ledger_id=${encodeURIComponent(ledgerId)}` : ''}`,
      { method: 'POST' }
    ),
  getTodayBriefings: (ledgerId?: string) =>
    requestJson<TodayBriefingsResponse>(
      `/api/v1/briefings/today${ledgerId ? `?ledger_id=${encodeURIComponent(ledgerId)}` : ''}`
    ),
  generateBriefing: (slot: BriefingSlot, ledgerId?: string, forceRefresh = false) =>
    requestJson<DailyBriefingCard>('/api/v1/briefings/generate', {
      method: 'POST',
      body: JSON.stringify({ slot, ledger_id: ledgerId, force_refresh: forceRefresh }),
    }),
  getBriefingHistory: (ledgerId?: string, days = 7) => {
    const q = new URLSearchParams({ days: String(days) });
    if (ledgerId) q.set('ledger_id', ledgerId);
    return requestJson<{
      ledger_id: string;
      days: number;
      items: Array<{
        trade_date: string;
        slots: Partial<Record<BriefingSlot, DailyBriefingCard>>;
      }>;
    }>(`/api/v1/briefings/history?${q.toString()}`);
  },
  getBriefingPreferences: () => requestJson<BriefingPreferences>('/api/v1/briefings/preferences'),
  saveBriefingPreferences: (patch: Partial<BriefingPreferences>) =>
    requestJson<BriefingPreferences>('/api/v1/briefings/preferences', {
      method: 'POST',
      body: JSON.stringify(patch),
    }),
  getPendingBriefings: (channel: 'desktop' | 'web' = 'web', ledgerId?: string) => {
    const q = new URLSearchParams({ channel, wait_sec: '0' });
    if (ledgerId) q.set('ledger_id', ledgerId);
    return requestJson<{ channel: string; ledger_id: string; items: BriefingPendingItem[] }>(
      `/api/v1/briefings/pending?${q.toString()}`
    );
  },
  ackBriefing: (briefingId: string, channel: 'desktop' | 'web' | 'android', action: 'delivered' | 'read' = 'delivered') =>
    requestJson<{ status: string; briefing_id: string }>('/api/v1/briefings/ack', {
      method: 'POST',
      body: JSON.stringify({ briefing_id: briefingId, channel, action }),
    }),
  testBriefingNotification: (channel: 'desktop' | 'web' = 'web') =>
    requestJson<{ status: string; channel: string; item: BriefingPendingItem }>('/api/v1/briefings/test', {
      method: 'POST',
      body: JSON.stringify({ channel }),
    }),
  autoPrepareBriefing: (ledgerId?: string) =>
    requestJson<{
      prepared: boolean;
      slot: BriefingSlot;
      card: DailyBriefingCard | null;
      today: TodayBriefingsResponse;
    }>('/api/v1/briefings/auto_prepare', {
      method: 'POST',
      body: JSON.stringify({ ledger_id: ledgerId }),
    }),
  getBriefingDiagnostics: (ledgerId?: string) =>
    requestJson<BriefingDiagnosticsResponse>(
      `/api/v1/briefings/diagnostics${ledgerId ? `?ledger_id=${encodeURIComponent(ledgerId)}` : ''}`
    ),
};

export interface PrivateAuditHorizonStat {
  samples?: number;
  matured_samples?: number;
  evaluated_count?: number;
  pending_count?: number;
  hit_count?: number;
  win_count?: number;
  hit_rate_pct?: number | null;
  net_hit_rate_pct?: number | null;
  win_rate_pct?: number | null;
  avg_net_excess_pct?: number | null;
  avg_net_return_pct?: number | null;
  status?: string;
  [key: string]: unknown;
}

export interface PrivateFourDimAuditResponse {
  ledger_id: string;
  chain_verified: boolean;
  head_sha256: string;
  total_snapshots: number;
  verified_snapshots: number;
  degraded_snapshots: number;
  latest_snapshot_date: string;
  maturity_stage: string;
  quality_gate?: string;
  same_denominator_verified?: boolean;
  dim_a_advice_accuracy: {
    status: string;
    horizons: Partial<Record<'T+1' | 'T+5' | 'T+20', PrivateAuditHorizonStat>>;
    lakehouse_subset?: Record<string, unknown>;
    non_lakehouse_subset?: Record<string, unknown>;
    hold_or_degraded_ratio_pct: number;
    summary: string;
  };
  dim_b_prediction_boundary: {
    latest_lag_trade_days: number;
    lakehouse_coverage_pct?: number | null;
    elite_lakehouse_coverage_pct?: number | null;
    user_holdings_nav_coverage_count?: number;
    ten_dim_valid_count: number;
    degraded_ratio_pct: number;
    latest_quality_gate?: string;
    honest_boundary_note: string;
  };
  dim_c_risk_defense: {
    live_max_drawdown_pct: number;
    shadow_hold_max_drawdown_pct: number;
    drawdown_saved_pct: number;
    lock_period_warnings_count: number;
    penalty_7d_blocks_count: number;
    summary: string;
  };
  dim_d_money_making: {
    baseline_date: string;
    baseline_total_equity: number;
    live_total_equity: number;
    shadow_hold_total_equity: number;
    live_ret_pct: number;
    shadow_hold_ret_pct: number;
    net_excess_ret_pct: number;
    net_excess_yuan: number;
    cumulative_friction_yuan: number;
    verdict: string;
  };
  recent_snapshots: Array<{
    trade_date?: string;
    snapshot_date?: string;
    tier?: string;
    quality_gate?: string;
    orders_count?: number;
    total_equity?: number;
    lag_trade_days?: number;
    head_sha256?: string;
    record_sha256?: string;
    entry_sha256?: string;
    summary?: string;
    [key: string]: unknown;
  }>;
}

export interface PrivateAuditSnapshotResponse {
  recorded: boolean;
  record_all_live: boolean;
  tier: string;
  recorded_count: number;
  recorded_ledgers: Array<Record<string, unknown>>;
  quality_gate: string;
  head_sha256: string;
}
