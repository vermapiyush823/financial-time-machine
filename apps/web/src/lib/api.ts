export interface HealthResponse {
  status: string;
  service: string;
}

export async function fetchApiHealth(
  baseUrl: string = process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000"
): Promise<HealthResponse> {
  const res = await fetch(`${baseUrl}/health`, {
    method: "GET",
    headers: { Accept: "application/json" },
  });
  if (!res.ok) {
    throw new Error(`Health check failed with status ${res.status}`);
  }
  return (await res.json()) as HealthResponse;
}
