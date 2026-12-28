export type FinancialYear = "2026-27";

export type TaxRegime = "new" | "old";

export type ScenarioEventType =
  | "INCOME_CHANGE"
  | "EXPENSE_CHANGE"
  | "LUMP_SUM_OUTFLOW"
  | "EMI_ADD"
  | "EQUITY_REDEMPTION";

export type ScenarioEventMode = "delta" | "absolute";

export type AgentName = "tax" | "risk" | "career";

export type AgentStatus = "GREEN" | "YELLOW" | "RED";

export type OverallVerdict = "GO" | "CONDITIONAL_GO" | "NO_GO";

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

export interface BaselineProfileOut extends BaselineProfile {
  id: string;
  userId: string;
  updatedAt: string;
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

export interface Citation {
  sourceDoc: string;
  sectionRef: string;
  snippet: string;
}

export interface AgentVerdict {
  agent: AgentName;
  status: AgentStatus;
  headline: string;
  reasoning: string;
  actionItems: string[];
  citations: Citation[];
}

export interface SynthesizerVerdict {
  overallVerdict: OverallVerdict;
  conflictSummary: string;
  safeCondition: string;
}

export interface AgentVerdicts {
  tax?: AgentVerdict | null;
  risk?: AgentVerdict | null;
  career?: AgentVerdict | null;
  synthesizer?: SynthesizerVerdict | null;
}

export interface ScenarioBranchCreate {
  title: string;
  overrides: ScenarioOverrides;
  parentBranchId?: string | null;
}

export interface ScenarioBranchFork {
  title?: string | null;
  overrides?: ScenarioOverrides | null;
}

export interface ScenarioBranch {
  id: string;
  userId: string;
  baselineId: string;
  parentBranchId: string | null;
  title: string;
  scenarioHash: string;
  overrides: ScenarioOverrides;
  groundTruth: GroundTruthReport;
  agentVerdicts: AgentVerdicts;
  createdAt: string;
}
