import type {
  BaselineProfile,
  BaselineSummary,
  GroundTruthReport,
  MonthlySeriesPoint,
  ScenarioEvent,
  ScenarioOverrides,
  SimulationDeltas,
  TaxRegime,
  WhatIfSummary,
} from "@/types/finance";

const HORIZON_MONTHS = 60 as const;
const ESCALATION_MONTHS = new Set([13, 25, 37, 49]);

const NEW_REGIME_STD_DEDUCTION = 75_000;
const NEW_REGIME_REBATE_LIMIT = 1_200_000;
const NEW_REGIME_SLABS: ReadonlyArray<readonly [number, number]> = [
  [400_000, 0.0],
  [800_000, 0.05],
  [1_200_000, 0.1],
  [1_600_000, 0.15],
  [2_000_000, 0.2],
  [2_400_000, 0.25],
  [Number.POSITIVE_INFINITY, 0.3],
];

const OLD_REGIME_STD_DEDUCTION = 50_000;
const OLD_REGIME_REBATE_LIMIT = 500_000;
const OLD_REGIME_SLABS: ReadonlyArray<readonly [number, number]> = [
  [250_000, 0.0],
  [500_000, 0.05],
  [1_000_000, 0.2],
  [Number.POSITIVE_INFINITY, 0.3],
];

const CESS_MULTIPLIER = 1.04;
const ANNUAL_LTCG_EXEMPTION = 125_000;
const LTCG_TAX_RATE = 0.125;

interface TrajectoryResult {
  finalNetWorth: number;
  minRunwayMonths: number;
  lowestLiquidCash: number;
  lowestCashMonth: number;
  totalTaxPaid: number;
  monthlyNetWorth: number[];
  monthlyLiquidCash: number[];
}

export function roundRupee(value: number): number {
  const rounded = Math.sign(value) * Math.floor(Math.abs(value) + 0.5);
  return rounded === 0 ? 0 : rounded;
}

export function roundTwoDecimals(value: number): number {
  if (value === 0) {
    return 0;
  }
  const absVal = Math.abs(value);
  const absStr = absVal.toString();
  const scaledAbs = absStr.includes("e") || absStr.includes("E")
    ? absVal * 100
    : Number(`${absStr}e2`);
  const rounded = Math.sign(value) * Math.floor(scaledAbs + 0.5);
  const resultStr = `${rounded}e-2`;
  const result = Number(resultStr);
  return result === 0 ? 0 : result;
}

function computeSlabTax(
  taxableIncome: number,
  slabs: ReadonlyArray<readonly [number, number]>,
): number {
  let tax = 0;
  let prevLimit = 0;
  for (const [upperLimit, rate] of slabs) {
    if (taxableIncome <= prevLimit) {
      break;
    }
    const taxableInSlab = Math.min(taxableIncome, upperLimit) - prevLimit;
    tax += taxableInSlab * rate;
    prevLimit = upperLimit;
  }
  return tax;
}

export function calculateAnnualIncomeTax(
  annualGross: number,
  taxRegime: TaxRegime,
  oldRegimeDeductions = 0,
): number {
  if (taxRegime === "new") {
    const taxable = Math.max(0, annualGross - NEW_REGIME_STD_DEDUCTION);
    let taxBeforeCess: number;
    if (taxable <= NEW_REGIME_REBATE_LIMIT) {
      taxBeforeCess = 0;
    } else {
      const slabTax = computeSlabTax(taxable, NEW_REGIME_SLABS);
      taxBeforeCess = Math.min(slabTax, taxable - NEW_REGIME_REBATE_LIMIT);
    }
    return taxBeforeCess * CESS_MULTIPLIER;
  }

  const taxable = Math.max(0, annualGross - (OLD_REGIME_STD_DEDUCTION + oldRegimeDeductions));
  const taxBeforeCess =
    taxable <= OLD_REGIME_REBATE_LIMIT ? 0 : computeSlabTax(taxable, OLD_REGIME_SLABS);
  return taxBeforeCess * CESS_MULTIPLIER;
}

export function calculateLtcgTax(
  redeemedAmount: number,
  gainRatio: number,
  remainingExemption: number,
): { ltcgTax: number; remainingExemption: number } {
  const gain = redeemedAmount * gainRatio;
  const exemptUsed = Math.min(gain, remainingExemption);
  const updatedExemption = remainingExemption - exemptUsed;
  const taxableGain = Math.max(0, gain - remainingExemption);
  const ltcgTax = taxableGain * LTCG_TAX_RATE * CESS_MULTIPLIER;
  return { ltcgTax, remainingExemption: updatedExemption };
}

function runTrajectory(
  baseline: BaselineProfile,
  events: ReadonlyArray<ScenarioEvent>,
): TrajectoryResult {
  let currentAnnualGross = baseline.income.annualGross;
  let currentFixed = baseline.expenses.monthlyFixed;
  let currentVariable = baseline.expenses.monthlyVariable;
  let liquidCash = baseline.assets.liquidCash;
  let equityPortfolio = baseline.assets.equityPortfolio;
  const monthlySip = baseline.assets.monthlySip;
  const monthlyEquityRate = baseline.assets.expectedEquityReturnPct / 100 / 12;
  const oldRegimeDeductions = baseline.income.oldRegimeDeductions ?? 0;

  let remainingLtcgExemption = ANNUAL_LTCG_EXEMPTION;
  let totalTaxPaid = 0;
  let minRunwayMonths = Number.POSITIVE_INFINITY;
  let lowestLiquidCash = Number.POSITIVE_INFINITY;
  let lowestCashMonth = 1;
  const monthlyNetWorth: number[] = [];
  const monthlyLiquidCash: number[] = [];

  for (let month = 1; month <= HORIZON_MONTHS; month += 1) {
    // 1. Annual escalation & LTCG exemption reset
    if (ESCALATION_MONTHS.has(month)) {
      currentAnnualGross *= 1 + baseline.income.expectedHikePct / 100;
      currentFixed *= 1 + baseline.expenses.inflationPct / 100;
      currentVariable *= 1 + baseline.expenses.inflationPct / 100;
      remainingLtcgExemption = ANNUAL_LTCG_EXEMPTION;
    }

    // 2. Active recurring events (startMonth <= month <= endMonth)
    let effectiveAnnualGross = currentAnnualGross;
    let effectiveExpense = currentFixed + currentVariable;

    for (const event of events) {
      if (event.startMonth <= month && month <= event.endMonth && event.type === "INCOME_CHANGE") {
        const mode = event.mode ?? "delta";
        if (mode === "absolute") {
          effectiveAnnualGross = event.value;
        } else {
          effectiveAnnualGross += event.value;
        }
      }
    }
    effectiveAnnualGross = Math.max(0, effectiveAnnualGross);

    for (const event of events) {
      if (event.startMonth <= month && month <= event.endMonth && event.type === "EXPENSE_CHANGE") {
        const mode = event.mode ?? "delta";
        if (mode === "absolute") {
          effectiveExpense = event.value;
        } else {
          effectiveExpense += event.value;
        }
      }
    }
    effectiveExpense = Math.max(0, effectiveExpense);

    for (const event of events) {
      if (event.startMonth <= month && month <= event.endMonth && event.type === "EMI_ADD") {
        effectiveExpense += event.value;
      }
    }
    effectiveExpense = Math.max(0, effectiveExpense);

    // 3. Monthly tax & in-hand income
    const monthlyTax =
      calculateAnnualIncomeTax(
        effectiveAnnualGross,
        baseline.taxRegime,
        oldRegimeDeductions,
      ) / 12;
    totalTaxPaid += monthlyTax;
    const monthlyInHand = effectiveAnnualGross / 12 - monthlyTax;

    // 4. One-time events (startMonth === month)
    for (const event of events) {
      if (event.startMonth === month) {
        if (event.type === "LUMP_SUM_OUTFLOW") {
          liquidCash -= event.value;
        } else if (event.type === "EQUITY_REDEMPTION") {
          const redeemed = Math.min(event.value, equityPortfolio);
          equityPortfolio -= redeemed;
          const gainRatio = event.gainRatio ?? 0.5;
          const ltcgResult = calculateLtcgTax(redeemed, gainRatio, remainingLtcgExemption);
          remainingLtcgExemption = ltcgResult.remainingExemption;
          totalTaxPaid += ltcgResult.ltcgTax;
          liquidCash += redeemed - ltcgResult.ltcgTax;
        }
      }
    }

    // 5. Cashflow allocation
    const netCashflow = monthlyInHand - effectiveExpense;
    if (netCashflow >= 0) {
      const sip = Math.min(monthlySip, netCashflow);
      equityPortfolio += sip;
      liquidCash += netCashflow - sip;
    } else {
      liquidCash += netCashflow;
    }

    // 6. Compounding & metrics
    equityPortfolio *= 1 + monthlyEquityRate;
    const netWorth = liquidCash + equityPortfolio;
    const runway =
      liquidCash <= 0 ? 0 : effectiveExpense > 0 ? liquidCash / effectiveExpense : 60;

    if (runway < minRunwayMonths) {
      minRunwayMonths = runway;
    }
    if (liquidCash < lowestLiquidCash) {
      lowestLiquidCash = liquidCash;
      lowestCashMonth = month;
    }

    monthlyNetWorth.push(netWorth);
    monthlyLiquidCash.push(liquidCash);
  }

  return {
    finalNetWorth: monthlyNetWorth[monthlyNetWorth.length - 1],
    minRunwayMonths,
    lowestLiquidCash,
    lowestCashMonth,
    totalTaxPaid,
    monthlyNetWorth,
    monthlyLiquidCash,
  };
}

export function simulateScenario(
  baseline: BaselineProfile,
  overrides?: ScenarioOverrides,
): GroundTruthReport {
  const events = overrides?.events ?? [];
  const baselineTraj = runTrajectory(baseline, []);
  const whatIfTraj = runTrajectory(baseline, events);

  const monthlySeries: MonthlySeriesPoint[] = [];
  for (let idx = 0; idx < HORIZON_MONTHS; idx += 1) {
    monthlySeries.push({
      month: idx + 1,
      baselineNetWorth: roundRupee(baselineTraj.monthlyNetWorth[idx]),
      whatIfNetWorth: roundRupee(whatIfTraj.monthlyNetWorth[idx]),
      liquidCash: roundRupee(whatIfTraj.monthlyLiquidCash[idx]),
    });
  }

  let sawBelow = false;
  let breakEvenMonth: number | null = null;
  for (const point of monthlySeries) {
    if (point.whatIfNetWorth < point.baselineNetWorth) {
      sawBelow = true;
    } else if (sawBelow && point.whatIfNetWorth >= point.baselineNetWorth) {
      breakEvenMonth = point.month;
      break;
    }
  }

  const baselineSummary: BaselineSummary = {
    finalNetWorth: roundRupee(baselineTraj.finalNetWorth),
    minRunwayMonths: roundTwoDecimals(baselineTraj.minRunwayMonths),
    totalTaxPaid: roundRupee(baselineTraj.totalTaxPaid),
  };

  const whatIfSummary: WhatIfSummary = {
    finalNetWorth: roundRupee(whatIfTraj.finalNetWorth),
    minRunwayMonths: roundTwoDecimals(whatIfTraj.minRunwayMonths),
    lowestLiquidCash: roundRupee(whatIfTraj.lowestLiquidCash),
    lowestCashMonth: whatIfTraj.lowestCashMonth,
    totalTaxPaid: roundRupee(whatIfTraj.totalTaxPaid),
    breakEvenMonth,
  };

  const deltas: SimulationDeltas = {
    netWorthDiff: whatIfSummary.finalNetWorth - baselineSummary.finalNetWorth,
    taxDiff: whatIfSummary.totalTaxPaid - baselineSummary.totalTaxPaid,
    runwayDiffMonths: roundTwoDecimals(
      whatIfSummary.minRunwayMonths - baselineSummary.minRunwayMonths,
    ),
  };

  return {
    horizonMonths: HORIZON_MONTHS,
    baseline: baselineSummary,
    whatIf: whatIfSummary,
    deltas,
    monthlySeries,
  };
}
