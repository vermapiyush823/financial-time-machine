export type FinancialYear = "2026-27";

export type TaxRegime = "new" | "old";

export type ScenarioEventType =
  | "INCOME_CHANGE"
  | "EXPENSE_CHANGE"
  | "LUMP_SUM_OUTFLOW"
  | "EMI_ADD"
  | "EQUITY_REDEMPTION";

export type ScenarioEventMode = "delta" | "absolute";

export interface IncomeProfile {
  annualGross: number;
  expectedHikePct: number;
  oldRegimeDeductions?: number;
}

export interface ExpenseProfile {
  monthlyFixed: number;
  monthlyVariable: number;
  inflationPct: number;
}

export interface AssetProfile {
  liquidCash: number;
  equityPortfolio: number;
  monthlySip: number;
  expectedEquityReturnPct: number;
}

export interface BaselineProfile {
  financialYear: FinancialYear;
  taxRegime: TaxRegime;
  income: IncomeProfile;
  expenses: ExpenseProfile;
  assets: AssetProfile;
}

export interface ScenarioEvent {
  startMonth: number;
  endMonth: number;
  type: ScenarioEventType;
  mode?: ScenarioEventMode;
  value: number;
  gainRatio?: number;
}

export interface ScenarioOverrides {
  events: ScenarioEvent[];
}

export interface BaselineSummary {
  finalNetWorth: number;
  minRunwayMonths: number;
  totalTaxPaid: number;
}

export interface WhatIfSummary {
  finalNetWorth: number;
  minRunwayMonths: number;
  lowestLiquidCash: number;
  lowestCashMonth: number;
  totalTaxPaid: number;
  breakEvenMonth: number | null;
}

export interface SimulationDeltas {
  netWorthDiff: number;
  taxDiff: number;
  runwayDiffMonths: number;
}

export interface MonthlySeriesPoint {
  month: number;
  baselineNetWorth: number;
  whatIfNetWorth: number;
  liquidCash: number;
}

export interface GroundTruthReport {
  horizonMonths: 60;
  baseline: BaselineSummary;
  whatIf: WhatIfSummary;
  deltas: SimulationDeltas;
  monthlySeries: MonthlySeriesPoint[];
}
