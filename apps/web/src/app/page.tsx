"use client";

import { useEffect, useState } from "react";
import { fetchApiHealth, type HealthResponse } from "@/lib/api";

type HealthState =
  | { kind: "loading" }
  | { kind: "ok"; data: HealthResponse }
  | { kind: "error"; message: string };

export default function HomePage() {
  const [health, setHealth] = useState<HealthState>({ kind: "loading" });
  const apiUrl = process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000";

  useEffect(() => {
    let active = true;
    fetchApiHealth(apiUrl)
      .then((data) => {
        if (active) setHealth({ kind: "ok", data });
      })
      .catch((err: unknown) => {
        if (!active) return;
        const message = err instanceof Error ? err.message : "Failed to reach API";
        setHealth({ kind: "error", message });
      });
    return () => {
      active = false;
    };
  }, [apiUrl]);

  return (
    <main className="mx-auto flex min-h-screen max-w-2xl flex-col justify-center px-6 py-16">
      <div className="rounded-xl border border-zinc-800 bg-zinc-900/60 p-8">
        <p className="text-xs font-medium uppercase tracking-widest text-zinc-400">
          What-If Financial Time Machine
        </p>
        <h1 className="mt-2 text-2xl font-semibold tracking-tight text-zinc-100">
          Monorepo Health Check
        </h1>

        <div className="mt-6 rounded-lg border border-zinc-800 bg-zinc-950 p-4">
          <div className="flex items-center justify-between text-sm">
            <span className="text-zinc-400">Backend Endpoint</span>
            <code className="text-xs text-zinc-300">{apiUrl}/health</code>
          </div>

          <div className="mt-3 flex items-center justify-between text-sm">
            <span className="text-zinc-400">Status</span>
            {health.kind === "loading" && (
              <span className="text-zinc-400">Checking...</span>
            )}
            {health.kind === "ok" && (
              <span className="inline-flex items-center gap-2 font-medium text-emerald-400">
                <span className="h-2 w-2 rounded-full bg-emerald-400" />
                {health.data.status} ({health.data.service})
              </span>
            )}
            {health.kind === "error" && (
              <span className="inline-flex items-center gap-2 font-medium text-rose-400">
                <span className="h-2 w-2 rounded-full bg-rose-400" />
                {health.message}
              </span>
            )}
          </div>
        </div>
      </div>
    </main>
  );
}
