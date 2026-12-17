import type {
  AskResponse,
  HistoryTurn,
  JobStatus,
  SummarizeResponse,
  SummaryStyle,
  TranscriptResponse,
} from "./types";

export const API_BASE = (import.meta.env.VITE_API_URL || "/api").replace(/\/$/, "");

const UNREACHABLE = "Cannot reach the backend. Is the FastAPI server running?";

async function errorMessage(res: Response): Promise<string> {
  try {
    const body = await res.json();
    if (typeof body.detail === "string") return body.detail;
    if (Array.isArray(body.detail)) return body.detail.map((d: { msg: string }) => d.msg).join("; ");
    return JSON.stringify(body);
  } catch {
    return `${res.status} ${res.statusText}`;
  }
}

async function request<T>(path: string, options: RequestInit = {}): Promise<T> {
  let res: Response;
  try {
    res = await fetch(`${API_BASE}${path}`, options);
  } catch {
    throw new Error(UNREACHABLE);
  }
  if (!res.ok) throw new Error(await errorMessage(res));
  return res.json() as Promise<T>;
}

const json = (body: unknown): RequestInit => ({
  method: "POST",
  headers: { "Content-Type": "application/json" },
  body: JSON.stringify(body),
});

export const health = () => request<unknown>("/");
export const getJob = (jobId: string) => request<TranscriptResponse>(`/jobs/${jobId}`);
export const summarize = (jobId: string, style: SummaryStyle, instructions?: string) =>
  request<SummarizeResponse>(`/summarize/${jobId}`, json({ style, instructions: instructions || null }));
export const ask = (jobId: string, question: string, k?: number, history: HistoryTurn[] = []) =>
  request<AskResponse>(`/ask/${jobId}`, json({ question, k: k || null, history }));

/** POST /transcribe with upload progress (fetch has no upload progress, so XHR). */
export function uploadAudio(file: File, onProgress?: (fraction: number) => void): Promise<JobStatus> {
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    xhr.open("POST", `${API_BASE}/transcribe`);
    xhr.upload.onprogress = (e) => {
      if (e.lengthComputable) onProgress?.(e.loaded / e.total);
    };
    xhr.onload = () => {
      let body: (JobStatus & { detail?: string }) | null = null;
      try {
        body = JSON.parse(xhr.responseText);
      } catch {
        /* non-JSON error page */
      }
      if (xhr.status >= 200 && xhr.status < 300 && body) resolve(body);
      else reject(new Error(body?.detail || `Upload failed (${xhr.status})`));
    };
    xhr.onerror = () => reject(new Error(UNREACHABLE));
    const form = new FormData();
    form.append("file", file);
    xhr.send(form);
  });
}

/**
 * POST /ask/{id}/stream and feed tokens to onToken as they arrive.
 * EventSource only supports GET, so the SSE stream is parsed by hand.
 */
export async function askStream(
  jobId: string,
  question: string,
  k: number | undefined,
  history: HistoryTurn[],
  onToken: (token: string) => void,
  signal?: AbortSignal
): Promise<void> {
  let res: Response;
  try {
    res = await fetch(`${API_BASE}/ask/${jobId}/stream`, { ...json({ question, k: k || null, history }), signal });
  } catch (e) {
    if (e instanceof Error && e.name === "AbortError") throw e;
    throw new Error(UNREACHABLE);
  }
  if (!res.ok) throw new Error(await errorMessage(res));
  if (!res.body) throw new Error("Empty response from the backend.");

  const reader = res.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  for (;;) {
    const { value, done } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true });
    let idx: number;
    while ((idx = buffer.indexOf("\n\n")) !== -1) {
      const event = buffer.slice(0, idx);
      buffer = buffer.slice(idx + 2);
      // Per the SSE spec: multiple data: lines join with "\n"; one leading space is dropped.
      const data = event
        .split("\n")
        .filter((l) => l.startsWith("data:"))
        .map((l) => l.slice(5).replace(/^ /, ""))
        .join("\n");
      if (data === "[DONE]") return;
      onToken(data);
    }
  }
}

/** Error message from anything thrown. */
export function messageOf(e: unknown): string {
  return e instanceof Error ? e.message : String(e);
}
