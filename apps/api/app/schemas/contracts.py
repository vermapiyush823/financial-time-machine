from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field, field_validator, model_validator

HORIZON_MONTHS = 60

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

AgentName = Literal["tax", "risk", "career"]
AgentStatus = Literal["GREEN", "YELLOW", "RED"]
OverallVerdict = Literal["GO", "CONDITIONAL_GO", "NO_GO"]
ConnectionStatus = Literal["connected", "disconnected"]

ChunkRegime = Literal["new", "old", "both"]
FinanceTopic = Literal["income_tax", "capital_gains", "freelance", "retirement", "loans"]
RagSearchStatus = Literal["OK", "NO_VERIFIED_DOC_FOUND"]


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


class BaselineProfileIn(BaselineProfile):
    """Request payload for creating or updating the user's baseline profile."""


class BaselineProfileOut(BaselineProfile):
    """Persisted baseline profile returned by the API."""

    id: str
    userId: str
    updatedAt: datetime

    def to_baseline_profile(self) -> BaselineProfile:
        """Return pure simulation parameters without persistence metadata."""
        return BaselineProfile(
            financialYear=self.financialYear,
            taxRegime=self.taxRegime,
            income=self.income,
            expenses=self.expenses,
            assets=self.assets,
        )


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


class Citation(BaseModel):
    """Verifiable source citation retrieved from finance documentation."""

    sourceDoc: str
    sectionRef: str
    snippet: str


class AgentVerdict(BaseModel):
    """Structured strategic output produced by a specialist agent."""

    agent: AgentName
    status: AgentStatus
    headline: str
    reasoning: str
    actionItems: list[str] = Field(default_factory=list)
    citations: list[Citation] = Field(default_factory=list)


class SynthesizerVerdict(BaseModel):
    """Final conflict-resolved recommendation produced by the synthesizer."""

    overallVerdict: OverallVerdict
    conflictSummary: str
    safeCondition: str


class AgentVerdicts(BaseModel):
    """Container holding specialist and synthesizer verdicts for a branch."""

    tax: AgentVerdict | None = None
    risk: AgentVerdict | None = None
    career: AgentVerdict | None = None
    synthesizer: SynthesizerVerdict | None = None


def _normalize_title(value: str) -> str:
    stripped = value.strip()
    if not stripped:
        raise ValueError("title must not be blank")
    return stripped


class ScenarioBranchCreate(BaseModel):
    """Request payload for creating a Git-style scenario branch."""

    title: str = Field(min_length=1, max_length=200)
    overrides: ScenarioOverrides = Field(default_factory=ScenarioOverrides)
    parentBranchId: str | None = None

    @field_validator("title")
    @classmethod
    def _validate_title(cls, value: str) -> str:
        return _normalize_title(value)


class ScenarioBranchFork(BaseModel):
    """Request payload for forking an existing scenario branch."""

    title: str | None = Field(default=None, min_length=1, max_length=200)
    overrides: ScenarioOverrides | None = None

    @field_validator("title")
    @classmethod
    def _validate_optional_title(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return _normalize_title(value)


class ScenarioBranchOut(BaseModel):
    """Persisted Git-style scenario branch returned by the API."""

    id: str
    userId: str
    baselineId: str
    parentBranchId: str | None = None
    title: str
    scenarioHash: str
    overrides: ScenarioOverrides
    groundTruth: GroundTruthReport
    agentVerdicts: AgentVerdicts = Field(default_factory=AgentVerdicts)
    createdAt: datetime


class DeleteBranchResponse(BaseModel):
    """Response payload confirming branch deletion."""

    deleted: bool
    id: str


class HealthResponse(BaseModel):
    """Health check response schema reporting service and dependency status."""

    status: str
    service: str
    mongo: ConnectionStatus
    redis: ConnectionStatus


class FinanceDocChunk(BaseModel):
    """Chunked FY 2026-27 finance document record with strict retrieval metadata."""

    chunkId: str = Field(min_length=1)
    financialYear: FinancialYear = "2026-27"
    regime: ChunkRegime
    topic: FinanceTopic
    sourceDoc: str = Field(min_length=1)
    sectionRef: str = Field(min_length=1)
    content: str = Field(min_length=1)


class SearchFinanceDocsInput(BaseModel):
    """Tool input contract for Hybrid RAG search over FY 2026-27 finance docs."""

    query: str = Field(min_length=1)
    topic: str | None = None
    regime: str | None = None

    @field_validator("query")
    @classmethod
    def _validate_query(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("query must not be blank")
        return stripped

    @field_validator("topic", "regime", mode="before")
    @classmethod
    def _normalize_optional_filter(cls, value: str | None) -> str | None:
        if value is None:
            return None
        stripped = str(value).strip()
        return stripped or None


class RetrievedChunk(BaseModel):
    """Single retrieved and RRF-scored finance documentation chunk."""

    sourceDoc: str
    sectionRef: str
    content: str
    score: float


class SearchFinanceDocsOutput(BaseModel):
    """Tool output contract for Hybrid RAG search with explicit empty fallback."""

    status: RagSearchStatus
    chunks: list[RetrievedChunk] = Field(default_factory=list)
