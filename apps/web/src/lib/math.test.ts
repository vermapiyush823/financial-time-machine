import { describe, expect, it } from "vitest";
import vectors from "../../../../shared/math-test-vectors.json";
import {
  calculateAnnualIncomeTax,
  calculateLtcgTax,
  roundRupee,
  roundTwoDecimals,
  simulateScenario,
} from "@/lib/math";
import type {
  BaselineProfile,
  GroundTruthReport,
  ScenarioOverrides,
} from "@/types/finance";

interface MathTestVector {
  id: string;
  description: string;
  baseline: BaselineProfile;
  overrides: ScenarioOverrides;
  expected: GroundTruthReport;
}

const typedVectors = vectors as MathTestVector[];

describe("Deterministic Indian Financial Math Engine", () => {
  it.each(typedVectors)("$id: matches golden vector exactly", (vector) => {
    const report = simulateScenario(vector.baseline, vector.overrides);
    expect(report.monthlySeries).toHaveLength(60);
    expect(report).toEqual(vector.expected);
  });

  it("rounds rupees half-away-from-zero without -0", () => {
    expect(roundRupee(0.5)).toBe(1);
    expect(roundRupee(2.5)).toBe(3);
    expect(roundRupee(3.5)).toBe(4);
    expect(roundRupee(-0.5)).toBe(-1);
    expect(roundRupee(-2.5)).toBe(-3);
    expect(Object.is(roundRupee(-0.1), 0)).toBe(true);
  });

  it("rounds two decimals half-away-from-zero without -0", () => {
    expect(roundTwoDecimals(1.005)).toBe(1.01);
    expect(roundTwoDecimals(-1.005)).toBe(-1.01);
    expect(roundTwoDecimals(0)).toBe(0);
    expect(Object.is(roundTwoDecimals(-0.001), 0)).toBe(true);
  });

  it("computes FY 2026-27 New and Old regime taxes accurately", () => {
    expect(calculateAnnualIncomeTax(1_275_000, "new")).toBe(0);
    expect(calculateAnnualIncomeTax(1_285_000, "new")).toBeCloseTo(10_400, 6);
    expect(calculateAnnualIncomeTax(1_800_000, "new")).toBeCloseTo(150_800, 6);

    expect(calculateAnnualIncomeTax(550_000, "old", 0)).toBe(0);
    expect(calculateAnnualIncomeTax(1_800_000, "old", 350_000)).toBeCloseTo(241_800, 6);
  });

  it("computes equity LTCG tax and tracks annual exemption", () => {
    const full = calculateLtcgTax(800_000, 0.5, 125_000);
    expect(full.ltcgTax).toBeCloseTo(35_750, 6);
    expect(full.remainingExemption).toBe(0);

    const partial = calculateLtcgTax(100_000, 0.5, 125_000);
    expect(partial.ltcgTax).toBe(0);
    expect(partial.remainingExemption).toBeCloseTo(75_000, 6);
  });
});
