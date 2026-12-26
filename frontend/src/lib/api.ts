/**
 * API client. All calls go to same-origin /api/v1 (proxied to FastAPI by next.config rewrites)
 * and authenticate with the HttpOnly session cookie. State-changing requests carry the
 * X-Requested-With header the backend requires as CSRF protection for cookie sessions.
 */

export const API = "/api/v1";
const CSRF = { "X-Requested-With": "docintel" };

export class ApiError extends Error {
  status: number;
  detail: unknown;
  constructor(status: number, message: string, detail?: unknown) {
    super(message);
    this.status = status;
    this.detail = detail;
  }
}

function messageFrom(detail: unknown, fallback: string): string {
  if (typeof detail === "string") return detail;
  if (Array.isArray(detail)) {
    return detail
      .map((d) => {
        const loc = Array.isArray(d?.loc) ? d.loc.filter((x: unknown) => x !== "body").join(".") : "";
        return loc ? `${loc}: ${d.msg}` : d?.msg;
      })
      .join("; ");
  }
  if (detail && typeof detail === "object" && "message" in detail) return String((detail as { message: string }).message);
  return fallback;
}

export async function api<T>(path: string, init: RequestInit & { json?: unknown } = {}): Promise<T> {
  const { json, headers, ...rest } = init;
  const res = await fetch(`${API}${path}`, {
    credentials: "same-origin",
    ...rest,
    headers: {
      ...(json !== undefined ? { "Content-Type": "application/json" } : {}),
      ...(rest.method && rest.method !== "GET" ? CSRF : {}),
      ...headers,
    },
    body: json !== undefined ? JSON.stringify(json) : rest.body,
  });
  if (res.status === 204) return undefined as T;
  const text = await res.text();
  const data = text ? safeJson(text) : null;
  if (!res.ok) {
    const detail = data && typeof data === "object" && "detail" in data ? (data as { detail: unknown }).detail : data;
    if (res.status === 401 && typeof window !== "undefined" && !path.startsWith("/auth/")) {
      window.dispatchEvent(new Event("docintel:unauthorized"));
    }
    throw new ApiError(res.status, messageFrom(detail, `Request failed (${res.status})`), detail);
  }
  return data as T;
}

function safeJson(text: string): unknown {
  try {
    return JSON.parse(text);
  } catch {
    return text;
  }
}

export const fetcher = <T,>(path: string) => api<T>(path);

export function qs(params: Record<string, string | number | boolean | undefined | null>): string {
  const sp = new URLSearchParams();
  for (const [k, v] of Object.entries(params)) {
    if (v !== undefined && v !== null && v !== "") sp.set(k, String(v));
  }
  const s = sp.toString();
  return s ? `?${s}` : "";
}

/** Upload one file with progress reporting (fetch has no upload progress events). */
export function uploadFile(
  file: File,
  onProgress: (pct: number) => void,
): { promise: Promise<{ accepted: { id: string }[]; rejected: { filename: string; reason: string }[] }>; abort: () => void } {
  const xhr = new XMLHttpRequest();
  const promise = new Promise<{ accepted: { id: string }[]; rejected: { filename: string; reason: string }[] }>(
    (resolve, reject) => {
      xhr.open("POST", `${API}/documents`);
      xhr.withCredentials = true;
      xhr.setRequestHeader("X-Requested-With", "docintel");
      xhr.upload.onprogress = (e) => e.lengthComputable && onProgress(Math.round((e.loaded / e.total) * 100));
      xhr.onload = () => {
        const data = safeJson(xhr.responseText) as Record<string, unknown>;
        if (xhr.status >= 200 && xhr.status < 300) resolve(data as never);
        else {
          const detail = (data as { detail?: unknown })?.detail;
          const rejected = (detail as { rejected?: { reason: string }[] })?.rejected;
          reject(new ApiError(xhr.status, rejected?.[0]?.reason ?? messageFrom(detail, `Upload failed (${xhr.status})`), detail));
        }
      };
      xhr.onerror = () => reject(new ApiError(0, "Network error during upload"));
      xhr.onabort = () => reject(new ApiError(0, "Upload cancelled"));
      const fd = new FormData();
      fd.append("files", file);
      xhr.send(fd);
    },
  );
  return { promise, abort: () => xhr.abort() };
}
