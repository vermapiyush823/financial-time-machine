import { describe, expect, it, vi } from "vitest";
import { fetchApiHealth } from "@/lib/api";

describe("fetchApiHealth", () => {
  it("returns health response when backend responds 200", async () => {
    const mockFetch = vi.fn().mockResolvedValue({
      ok: true,
      json: async () => ({ status: "ok", service: "ftm-api" }),
    });
    vi.stubGlobal("fetch", mockFetch);

    const result = await fetchApiHealth("http://localhost:8000");
    expect(result).toEqual({ status: "ok", service: "ftm-api" });
    expect(mockFetch).toHaveBeenCalledWith("http://localhost:8000/health", {
      method: "GET",
      headers: { Accept: "application/json" },
    });

    vi.unstubAllGlobals();
  });
});
