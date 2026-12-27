declare global {
  interface Window {
    __JOBHUNTER_CONFIG__?: { apiBase?: string; uiToken?: string };
  }
}

function runtimeConfig() {
  return typeof window !== "undefined" ? window.__JOBHUNTER_CONFIG__ : undefined;
}

export function apiBase(): string {
  const configured = runtimeConfig()?.apiBase || process.env.NEXT_PUBLIC_API_BASE || "http://localhost:8000";
  return configured.replace(/\/$/, "");
}

export function uiToken(): string {
  return runtimeConfig()?.uiToken || process.env.NEXT_PUBLIC_UI_TOKEN || "";
}

export function wsBase(): string {
  if (process.env.NEXT_PUBLIC_WS_BASE) return process.env.NEXT_PUBLIC_WS_BASE.replace(/\/$/, "");
  return apiBase().replace(/^https:/, "wss:").replace(/^http:/, "ws:");
}

export async function apiFetch(path: string, init: RequestInit = {}): Promise<Response> {
  const headers: Record<string, string> = { ...(init.headers as Record<string, string> | undefined) };
  const token = uiToken();
  if (token) headers["X-UI-Token"] = token;
  return fetch(apiBase() + path, { ...init, headers });
}

export async function apiJson<T = any>(path: string, init: RequestInit = {}): Promise<T> {
  const headers: Record<string, string> = { ...(init.headers as Record<string, string> | undefined) };
  if (init.body && !(init.body instanceof FormData)) headers["Content-Type"] = "application/json";
  const res = await apiFetch(path, { ...init, headers });
  const text = await res.text();
  let data: any = null;
  try {
    data = text ? JSON.parse(text) : null;
  } catch {
    data = text;
  }
  if (!res.ok) {
    const detail = data && typeof data === "object" && "detail" in data ? data.detail : data || res.statusText;
    throw new Error(typeof detail === "string" ? detail : JSON.stringify(detail));
  }
  return data as T;
}
