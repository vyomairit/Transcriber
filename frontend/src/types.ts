// Mirrors the FastAPI models in src/schemas.py.

export type JobStatusValue = "queued" | "transcribing" | "indexing" | "done" | "error";

export interface Segment {
  start: number;
  end: number;
  text: string;
}

export interface JobStatus {
  job_id: string;
  status: JobStatusValue;
  error?: string | null;
  duration_sec?: number | null;
  language?: string | null;
  filename?: string | null;
}

export interface TranscriptResponse extends JobStatus {
  text?: string | null;
  segments?: Segment[] | null;
}

export type SummaryStyle = "bullets" | "paragraph" | "action_items";

export interface SummarizeResponse {
  job_id: string;
  summary: string;
  method: "single_shot" | "map_reduce";
}

export interface Citation {
  start: number;
  end: number;
  text: string;
}

export interface AskResponse {
  job_id: string;
  answer: string;
  mode: "rag" | "stuffed";
  citations: Citation[];
  search_query?: string | null;
}

export interface HistoryTurn {
  role: "user" | "assistant";
  content: string;
}

/** A job as remembered in localStorage. */
export interface HistoryEntry {
  job_id: string;
  filename?: string | null;
  status: JobStatusValue;
  duration_sec?: number | null;
  created: number;
}

/** The fields upsertJob needs: a server response, or a stub when opening a job by ID. */
export type JobUpdate = Pick<JobStatus, "job_id" | "status"> & Partial<JobStatus>;

export type SeekFn = (seconds: number) => void;
