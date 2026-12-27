from __future__ import annotations

from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal
from typing import Literal

from pydantic import BaseModel, Field, field_validator, model_validator

FinancialYear = Literal["2026-27"]
TaxRegime = Literal["new", "old"]
ScenarioEventType = Literal[
    "INCOME_CHANGE",
    "EXPENSE_CHANGE",
    "LUMP_SUM_OUTFLOW",
    "EMI_ADD",
    "EQUITY_REDEMPTION",
]
ScenarioEventMode = Literal["delta", "absolute"]

HORIZON_MONTHS = 60
ESCALATION_MONTHS = frozenset({13, 25, 37, 49})

NEW_REGIME_STD_DEDUCTION = 75_000.0
NEW_REGIME_REBATE_LIMIT = 1_200_000.0
NEW_REGIME_SLABS: tuple[tuple[float, float], ...] = (
    (400_000.0, 0.0),
    (800_000.0, 0.05),
    (1_200_000.0, 0.10),
    (1_600_000.0, 0.15),
    (2_000_000.0, 0.20),
    (2_400_000.0, 0.25),
    (float("inf"), 0.30),
)

OLD_REGIME_STD_DEDUCTION = 50_000.0
OLD_REGIME_REBATE_LIMIT = 500_000.0
OLD_REGIME_SLABS: tuple[tuple[float, float], ...] = (
    (250_000.0, 0.0),
    (500_000.0, 0.05),
    (1_000_000.0, 0.20),
    (float("inf"), 0.30),
)

CESS_MULTIPLIER = 1.04
ANNUAL_LTCG_EXEMPTION = 125_000.0
LTCG_TAX_RATE = 0.125


class IncomeProfile(BaseModel):
    """User income and deduction configuration."""

    annualGross: float = Field(ge=0.0)
    expectedHikePct: float
    oldRegimeDeductions: float = Field(default=0.0, ge=0.0)

    @field_validator("oldRegimeDeductions", mode="before")
    @classmethod
    def _default_deductions(cls, value: float | None) -> float:
        return 0.0 if value is None else value


class ExpenseProfile(BaseModel):
    """Monthly recurring expenses and inflation assumption."""

    monthlyFixed: float = Field(ge=0.0)
    monthlyVariable: float = Field(ge=0.0)
    inflationPct: float


class AssetProfile(BaseModel):
    """Starting balances, monthly SIP, and equity return expectation."""

    liquidCash: float
    equityPortfolio: float = Field(ge=0.0)
    monthlySip: float = Field(ge=0.0)
    expectedEquityReturnPct: float


class BaselineProfile(BaseModel):
    """Base 60-month financial profile for simulation."""

    financialYear: FinancialYear = "2026-27"
    taxRegime: TaxRegime
    income: IncomeProfile
    expenses: ExpenseProfile
    assets: AssetProfile


class ScenarioEvent(BaseModel):
    """Single deterministic What-If event applied over a month range."""

    startMonth: int = Field(ge=1, le=HORIZON_MONTHS)
    endMonth: int = Field(ge=1, le=HORIZON_MONTHS)
    type: ScenarioEventType
    mode: ScenarioEventMode = "delta"
    value: float
    gainRatio: float = Field(default=0.5, ge=0.0, le=1.0)

    @field_validator("mode", mode="before")
    @classmethod
    def _default_mode(cls, value: ScenarioEventMode | None) -> ScenarioEventMode:
        return "delta" if value is None else value

    @field_validator("gainRatio", mode="before")
    @classmethod
    def _default_gain_ratio(cls, value: float | None) -> float:
        return 0.5 if value is None else value

    @model_validator(mode="after")
    def _validate_month_range(self) -> ScenarioEvent:
        if self.endMonth < self.startMonth:
            raise ValueError("endMonth must be greater than or equal to startMonth")
        return self


class ScenarioOverrides(BaseModel):
    """Patch container holding scenario events."""

    events: list[ScenarioEvent] = Field(default_factory=list)


class BaselineSummary(BaseModel):
    """Rounded baseline trajectory summary."""

    finalNetWorth: int
    minRunwayMonths: float
    totalTaxPaid: int


class WhatIfSummary(BaseModel):
    """Rounded what-if trajectory summary with liquidity risk markers."""

    finalNetWorth: int
    minRunwayMonths: float
    lowestLiquidCash: int
    lowestCashMonth: int
    totalTaxPaid: int
    breakEvenMonth: int | None


class SimulationDeltas(BaseModel):
    """Differences between What-If and Baseline summaries."""

    netWorthDiff: int
    taxDiff: int
    runwayDiffMonths: float


class MonthlySeriesPoint(BaseModel):
    """Single monthly trajectory point for Baseline vs What-If comparison."""

    month: int
    baselineNetWorth: int
    whatIfNetWorth: int
    liquidCash: int


class GroundTruthReport(BaseModel):
    """Authoritative deterministic 60-month simulation report."""

    horizonMonths: Literal[60] = HORIZON_MONTHS
    baseline: BaselineSummary
    whatIf: WhatIfSummary
    deltas: SimulationDeltas
    monthlySeries: list[MonthlySeriesPoint]


@dataclass
class _TrajectoryResult:
    final_net_worth: float
    min_runway_months: float
    lowest_liquid_cash: float
    lowest_cash_month: int
    total_tax_paid: float
    monthly_net_worth: list[float]
    monthly_liquid_cash: list[float]


def round_rupee(value: float) -> int:
    """Round to nearest whole rupee using half-away-from-zero."""
    return int(Decimal(str(value)).quantize(Decimal(1), rounding=ROUND_HALF_UP))


def round_two_decimals(value: float) -> float:
    """Round to 2 decimal places using half-away-from-zero."""
    rounded = float(Decimal(str(value)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))
    return 0.0 if rounded == 0.0 else rounded


def _compute_slab_tax(taxable_income: float, slabs: tuple[tuple[float, float], ...]) -> float:
    tax = 0.0
    prev_limit = 0.0
    for upper_limit, rate in slabs:
        if taxable_income <= prev_limit:
            break
        taxable_in_slab = min(taxable_income, upper_limit) - prev_limit
        tax += taxable_in_slab * rate
        prev_limit = upper_limit
    return tax


def calculate_annual_income_tax(
    annual_gross: float,
    tax_regime: TaxRegime,
    old_regime_deductions: float = 0.0,
) -> float:
    """Compute FY 2026-27 annual income tax including 4% Health & Education Cess."""
    if tax_regime == "new":
        taxable = max(0.0, annual_gross - NEW_REGIME_STD_DEDUCTION)
        if taxable <= NEW_REGIME_REBATE_LIMIT:
            tax_before_cess = 0.0
        else:
            slab_tax = _compute_slab_tax(taxable, NEW_REGIME_SLABS)
            tax_before_cess = min(slab_tax, taxable - NEW_REGIME_REBATE_LIMIT)
        return tax_before_cess * CESS_MULTIPLIER

    taxable = max(0.0, annual_gross - (OLD_REGIME_STD_DEDUCTION + old_regime_deductions))
    if taxable <= OLD_REGIME_REBATE_LIMIT:
        tax_before_cess = 0.0
    else:
        tax_before_cess = _compute_slab_tax(taxable, OLD_REGIME_SLABS)
    return tax_before_cess * CESS_MULTIPLIER


def calculate_ltcg_tax(
    redeemed_amount: float,
    gain_ratio: float,
    remaining_exemption: float,
) -> tuple[float, float]:
    """Compute equity LTCG tax (12.5% + 4% cess) and updated annual exemption."""
    gain = redeemed_amount * gain_ratio
    exempt_used = min(gain, remaining_exemption)
    updated_exemption = remaining_exemption - exempt_used
    taxable_gain = max(0.0, gain - remaining_exemption)
    ltcg_tax = taxable_gain * LTCG_TAX_RATE * CESS_MULTIPLIER
    return ltcg_tax, updated_exemption


def _run_trajectory(baseline: BaselineProfile, events: list[ScenarioEvent]) -> _TrajectoryResult:
    current_annual_gross = float(baseline.income.annualGross)
    current_fixed = float(baseline.expenses.monthlyFixed)
    current_variable = float(baseline.expenses.monthlyVariable)
    liquid_cash = float(baseline.assets.liquidCash)
    equity_portfolio = float(baseline.assets.equityPortfolio)
    monthly_sip = float(baseline.assets.monthlySip)
    monthly_equity_rate = baseline.assets.expectedEquityReturnPct / 100.0 / 12.0

    remaining_ltcg_exemption = ANNUAL_LTCG_EXEMPTION
    total_tax_paid = 0.0
    min_runway_months = float("inf")
    lowest_liquid_cash = float("inf")
    lowest_cash_month = 1
    monthly_net_worth: list[float] = []
    monthly_liquid_cash: list[float] = []

    for month in range(1, HORIZON_MONTHS + 1):
        # 1. Annual escalation & LTCG exemption reset
        if month in ESCALATION_MONTHS:
            current_annual_gross *= 1.0 + baseline.income.expectedHikePct / 100.0
            current_fixed *= 1.0 + baseline.expenses.inflationPct / 100.0
            current_variable *= 1.0 + baseline.expenses.inflationPct / 100.0
            remaining_ltcg_exemption = ANNUAL_LTCG_EXEMPTION

        # 2. Active recurring events (startMonth <= month <= endMonth)
        effective_annual_gross = current_annual_gross
        effective_expense = current_fixed + current_variable

        for event in events:
            if event.startMonth <= month <= event.endMonth and event.type == "INCOME_CHANGE":
                if event.mode == "absolute":
                    effective_annual_gross = event.value
                else:
                    effective_annual_gross += event.value
        effective_annual_gross = max(0.0, effective_annual_gross)

        for event in events:
            if event.startMonth <= month <= event.endMonth and event.type == "EXPENSE_CHANGE":
                if event.mode == "absolute":
                    effective_expense = event.value
                else:
                    effective_expense += event.value
        effective_expense = max(0.0, effective_expense)

        for event in events:
            if event.startMonth <= month <= event.endMonth and event.type == "EMI_ADD":
                effective_expense += event.value
        effective_expense = max(0.0, effective_expense)

        # 3. Monthly tax & in-hand income
        monthly_tax = (
            calculate_annual_income_tax(
                effective_annual_gross,
                baseline.taxRegime,
                baseline.income.oldRegimeDeductions,
            )
            / 12.0
        )
        total_tax_paid += monthly_tax
        monthly_in_hand = (effective_annual_gross / 12.0) - monthly_tax

        # 4. One-time events (startMonth == month)
        for event in events:
            if event.startMonth == month:
                if event.type == "LUMP_SUM_OUTFLOW":
                    liquid_cash -= event.value
                elif event.type == "EQUITY_REDEMPTION":
                    redeemed = min(event.value, equity_portfolio)
                    equity_portfolio -= redeemed
                    ltcg_tax, remaining_ltcg_exemption = calculate_ltcg_tax(
                        redeemed,
                        event.gainRatio,
                        remaining_ltcg_exemption,
                    )
                    total_tax_paid += ltcg_tax
                    liquid_cash += redeemed - ltcg_tax

        # 5. Cashflow allocation
        net_cashflow = monthly_in_hand - effective_expense
        if net_cashflow >= 0.0:
            sip = min(monthly_sip, net_cashflow)
            equity_portfolio += sip
            liquid_cash += net_cashflow - sip
        else:
            liquid_cash += net_cashflow

        # 6. Compounding & metrics
        equity_portfolio *= 1.0 + monthly_equity_rate
        net_worth = liquid_cash + equity_portfolio
        runway = (
            0.0
            if liquid_cash <= 0.0
            else (liquid_cash / effective_expense if effective_expense > 0.0 else 60.0)
        )

        min_runway_months = min(min_runway_months, runway)
        if liquid_cash < lowest_liquid_cash:
            lowest_liquid_cash = liquid_cash
            lowest_cash_month = month

        monthly_net_worth.append(net_worth)
        monthly_liquid_cash.append(liquid_cash)

    return _TrajectoryResult(
        final_net_worth=monthly_net_worth[-1],
        min_runway_months=min_runway_months,
        lowest_liquid_cash=lowest_liquid_cash,
        lowest_cash_month=lowest_cash_month,
        total_tax_paid=total_tax_paid,
        monthly_net_worth=monthly_net_worth,
        monthly_liquid_cash=monthly_liquid_cash,
    )


def simulate_scenario(
    baseline: BaselineProfile,
    overrides: ScenarioOverrides | None = None,
) -> GroundTruthReport:
    """Run deterministic 60-month Baseline vs What-If financial simulation."""
    events = overrides.events if overrides is not None else []
    baseline_traj = _run_trajectory(baseline, [])
    what_if_traj = _run_trajectory(baseline, events)

    monthly_series: list[MonthlySeriesPoint] = []
    for idx in range(HORIZON_MONTHS):
        monthly_series.append(
            MonthlySeriesPoint(
                month=idx + 1,
                baselineNetWorth=round_rupee(baseline_traj.monthly_net_worth[idx]),
                whatIfNetWorth=round_rupee(what_if_traj.monthly_net_worth[idx]),
                liquidCash=round_rupee(what_if_traj.monthly_liquid_cash[idx]),
            )
        )

    saw_below = False
    break_even_month: int | None = None
    for point in monthly_series:
        if point.whatIfNetWorth < point.baselineNetWorth:
            saw_below = True
        elif saw_below and point.whatIfNetWorth >= point.baselineNetWorth:
            break_even_month = point.month
            break

    baseline_summary = BaselineSummary(
        finalNetWorth=round_rupee(baseline_traj.final_net_worth),
        minRunwayMonths=round_two_decimals(baseline_traj.min_runway_months),
        totalTaxPaid=round_rupee(baseline_traj.total_tax_paid),
    )

    what_if_summary = WhatIfSummary(
        finalNetWorth=round_rupee(what_if_traj.final_net_worth),
        minRunwayMonths=round_two_decimals(what_if_traj.min_runway_months),
        lowestLiquidCash=round_rupee(what_if_traj.lowest_liquid_cash),
        lowestCashMonth=what_if_traj.lowest_cash_month,
        totalTaxPaid=round_rupee(what_if_traj.total_tax_paid),
        breakEvenMonth=break_even_month,
    )

    deltas = SimulationDeltas(
        netWorthDiff=what_if_summary.finalNetWorth - baseline_summary.finalNetWorth,
        taxDiff=what_if_summary.totalTaxPaid - baseline_summary.totalTaxPaid,
        runwayDiffMonths=round_two_decimals(
            what_if_summary.minRunwayMonths - baseline_summary.minRunwayMonths
        ),
    )

    return GroundTruthReport(
        horizonMonths=HORIZON_MONTHS,
        baseline=baseline_summary,
        whatIf=what_if_summary,
        deltas=deltas,
        monthlySeries=monthly_series,
    )
