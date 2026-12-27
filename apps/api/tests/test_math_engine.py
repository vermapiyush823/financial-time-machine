from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from app.engine.math_engine import (
    BaselineProfile,
    ScenarioOverrides,
    calculate_annual_income_tax,
    calculate_ltcg_tax,
    round_rupee,
    round_two_decimals,
    simulate_scenario,
)

VECTORS_PATH = Path(__file__).resolve().parents[3] / "shared" / "math-test-vectors.json"
VECTORS: list[dict[str, Any]] = json.loads(VECTORS_PATH.read_text(encoding="utf-8"))


@pytest.mark.parametrize("vector", VECTORS, ids=[v["id"] for v in VECTORS])
def test_golden_math_vectors(vector: dict[str, Any]) -> None:
    baseline = BaselineProfile.model_validate(vector["baseline"])
    overrides = ScenarioOverrides.model_validate(vector["overrides"])
    report = simulate_scenario(baseline, overrides)

    assert len(report.monthlySeries) == 60
    assert report.model_dump() == vector["expected"]


def test_round_rupee_half_away_from_zero() -> None:
    assert round_rupee(0.5) == 1
    assert round_rupee(2.5) == 3
    assert round_rupee(3.5) == 4
    assert round_rupee(-0.5) == -1
    assert round_rupee(-2.5) == -3
    assert round_rupee(-0.1) == 0


def test_round_two_decimals_half_away_from_zero() -> None:
    assert round_two_decimals(1.005) == 1.01
    assert round_two_decimals(-1.005) == -1.01
    assert round_two_decimals(0.0) == 0.0
    assert round_two_decimals(-0.001) == 0.0


def test_fy_2026_27_income_tax_rules() -> None:
    assert calculate_annual_income_tax(1_275_000, "new") == 0.0
    assert calculate_annual_income_tax(1_285_000, "new") == pytest.approx(10_400.0)
    assert calculate_annual_income_tax(1_800_000, "new") == pytest.approx(150_800.0)

    assert calculate_annual_income_tax(550_000, "old", 0) == 0.0
    assert calculate_annual_income_tax(1_800_000, "old", 350_000) == pytest.approx(241_800.0)


def test_ltcg_tax_and_exemption_tracking() -> None:
    tax, remaining = calculate_ltcg_tax(800_000, 0.5, 125_000)
    assert tax == pytest.approx(35_750.0)
    assert remaining == 0.0

    tax_small, remaining_small = calculate_ltcg_tax(100_000, 0.5, 125_000)
    assert tax_small == 0.0
    assert remaining_small == pytest.approx(75_000.0)


def test_vector_domain_invariants() -> None:
    by_id = {v["id"]: v["expected"] for v in VECTORS}

    assert by_id["vec_01_standard_new_regime_baseline"]["deltas"] == {
        "netWorthDiff": 0,
        "taxDiff": 0,
        "runwayDiffMonths": 0.0,
    }
    assert by_id["vec_02_new_regime_87a_boundary"]["baseline"]["totalTaxPaid"] == 0
    assert by_id["vec_03_new_regime_marginal_relief"]["baseline"]["totalTaxPaid"] == 52_000
    assert by_id["vec_05_sabbatical_then_hike"]["whatIf"]["breakEvenMonth"] is not None
    assert by_id["vec_06_layoff_cash_crunch"]["whatIf"]["lowestLiquidCash"] < 0
    assert by_id["vec_06_layoff_cash_crunch"]["whatIf"]["minRunwayMonths"] == 0.0
    assert by_id["vec_08_equity_redemption_ltcg"]["deltas"]["taxDiff"] == 35_750
    assert by_id["vec_10_zero_expense_zero_equity"]["baseline"]["minRunwayMonths"] == 60.0
    assert by_id["vec_10_zero_expense_zero_equity"]["whatIf"]["minRunwayMonths"] == 60.0
