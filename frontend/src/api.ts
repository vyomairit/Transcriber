import type {
  AskResponse,
  CompressionStep,
  EvalMetric,
  StreamMeta,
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
/**
 * Drop the job's in-memory embeddings on the server. `keepalive` lets the request
 * finish while the page is closing. The transcript stays; the next question rebuilds them.
 */
export const dropIndex = (jobId: string, { keepalive = false } = {}): Promise<unknown> =>
  fetch(`${API_BASE}/jobs/${jobId}/index`, { method: "DELETE", keepalive }).catch(() => undefined);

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
 * Read a Server-Sent Events body, calling onEvent(event, data) per event.
 * Per the SSE spec: multiple data: lines join with "\n"; one leading space is dropped.
 * Stops early if onEvent returns true.
 */
async function readSSE(res: Response, onEvent: (event: string, data: string) => boolean | void): Promise<void> {
  if (!res.body) throw new Error("Empty response from the backend.");
  const reader = res.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  for (;;) {
    const { value, done } = await reader.read();
    if (done) return;
    buffer += decoder.decode(value, { stream: true });
    let idx: number;
    while ((idx = buffer.indexOf("\n\n")) !== -1) {
      const block = buffer.slice(0, idx);
      buffer = buffer.slice(idx + 2);
      let event = "message";
      const data: string[] = [];
      for (const line of block.split("\n")) {
        if (line.startsWith("event:")) event = line.slice(6).trim();
        else if (line.startsWith("data:")) data.push(line.slice(5).replace(/^ /, ""));
      }
      if (onEvent(event, data.join("\n"))) {
        await reader.cancel();
        return;
      }
    }
  }
}

/**
 * POST /ask/{id}/stream and feed tokens to onToken as they arrive.
 * EventSource only supports GET, so the SSE stream is parsed by hand.
 * Resolves to the answer's metadata, sent in response headers.
 */
export async function askStream(
  jobId: string,
  question: string,
  k: number | undefined,
  history: HistoryTurn[],
  onToken: (token: string) => void,
  signal?: AbortSignal
): Promise<StreamMeta> {
  let res: Response;
  try {
    res = await fetch(`${API_BASE}/ask/${jobId}/stream`, { ...json({ question, k: k || null, history }), signal });
  } catch (e) {
    if (e instanceof Error && e.name === "AbortError") throw e;
    throw new Error(UNREACHABLE);
  }
  if (!res.ok) throw new Error(await errorMessage(res));
  const meta: StreamMeta = {
    compressed: (res.headers.get("X-Context-Compressed") || "").split(",").filter(Boolean) as CompressionStep[],
    askId: res.headers.get("X-Ask-Id"),
  };
  let finished = false;
  await readSSE(res, (_event, data) => {
    if (data === "[DONE]") return (finished = true);
    onToken(data);
  });
  // An answer cut off mid-stream can't be evaluated; the server knows it's incomplete too.
  return finished ? meta : { ...meta, askId: null };
}

/** GET /evaluations/{askId}: live RAGAS scores, one callback per metric as it finishes. */
export async function evaluate(askId: string, onMetric: (m: EvalMetric) => void, signal?: AbortSignal): Promise<void> {
  let res: Response;
  try {
    res = await fetch(`${API_BASE}/evaluations/${askId}`, { signal });
  } catch (e) {
    if (e instanceof Error && e.name === "AbortError") throw e;
    throw new Error(UNREACHABLE);
  }
  if (!res.ok) throw new Error(await errorMessage(res));
  await readSSE(res, (event, data) => {
    if (event === "done") return true;
    if (event === "metric") onMetric(JSON.parse(data) as EvalMetric);
  });
}

/** Error message from anything thrown. */
export function messageOf(e: unknown): string {
  return e instanceof Error ? e.message : String(e);
}
