import { throwIfAccessTokenRequired, withAccessToken } from "@/lib/access-token";

export const apiUrl = () => process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000";

// The backend's own explanation of a failed request when it sent one. `detail`
// is a list of objects for FastAPI's request-validation errors (422), which
// would read as "[object Object]", so only a string is shown as is.
export async function responseError(res: Response): Promise<Error> {
  const body = (await res.json().catch(() => null)) as { detail?: unknown } | null;
  return new Error(typeof body?.detail === "string" ? body.detail : `API responded with ${res.status}`);
}

// Shared by every page's plain JSON fetch (GET or PATCH) — was independently
// re-typed in 8 files. Surfaces the backend's own error `detail` when present
// (previously only the settings PATCH call did this; every other call site
// just said "API responded with 404" even when the backend sent something
// more specific) instead of dropping it on the floor.
export async function apiFetch<T>(path: string, init?: RequestInit): Promise<T> {
  const headers = new Headers(init?.headers);
  // Harmless to send on the read-only endpoints that never check it — only
  // the handful of write/cost-incurring routes actually enforce this header,
  // and only when the deployment set WRITE_ACCESS_TOKEN (see CLAUDE.md's
  // Phase 24 decision note).
  withAccessToken(headers);

  const res = await fetch(`${apiUrl()}${path}`, { ...init, headers });
  throwIfAccessTokenRequired(res);
  if (!res.ok) {
    throw await responseError(res);
  }
  return res.json() as Promise<T>;
}
