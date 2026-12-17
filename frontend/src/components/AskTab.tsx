import { useEffect, useRef, useState } from "react";
import { ask, askStream, messageOf } from "../api";
import { ts } from "../utils";
import Markdownish from "./Markdownish";
import EvalPanel from "./EvalPanel";
import type { Citation, CompressionStep, HistoryTurn, SeekFn, TranscriptResponse } from "../types";

interface Message {
  role: "user" | "assistant";
  text: string;
  pending?: boolean;
  error?: string;
  citations?: Citation[];
  mode?: "rag" | "stuffed";
  searchQuery?: string | null;
  compressed?: CompressionStep[];
  askId?: string | null;
}

// The server keeps no chat state and compresses long histories to fit the model;
// this only bounds the request size.
const MAX_HISTORY = 50;

const COMPRESSION_NOTES: Record<CompressionStep, string> = {
  history: "Earlier conversation was summarized to fit the model's context window.",
  context: "The transcript was condensed to the passages relevant to this question.",
  truncated: "Some context was cut to fit the model's context window.",
};

/** Completed turns as the API expects them: [{role, content}], oldest first. */
function toHistory(messages: Message[]): HistoryTurn[] {
  const turns: HistoryTurn[] = [];
  for (let i = 0; i + 1 < messages.length; i += 2) {
    const [q, a] = [messages[i], messages[i + 1]];
    // Skip failed exchanges so the model doesn't build on an error or an empty answer.
    if (a.error || a.pending || !a.text.trim()) continue;
    turns.push({ role: "user", content: q.text }, { role: "assistant", content: a.text });
  }
  return turns.slice(-MAX_HISTORY);
}

const SUGGESTIONS = ["What were the main topics discussed?", "What decisions were made?", "Were any deadlines mentioned?"];

interface AskTabProps {
  job: TranscriptResponse;
  onSeek: SeekFn | null;
}

export default function AskTab({ job, onSeek }: AskTabProps) {
  const [messages, setMessages] = useState<Message[]>([]);
  const [question, setQuestion] = useState("");
  const [stream, setStream] = useState(true);
  const [autoEval, setAutoEval] = useState(true);
  const [busy, setBusy] = useState(false);
  const abort = useRef<AbortController | null>(null);
  const bottom = useRef<HTMLDivElement>(null);

  useEffect(() => {
    bottom.current?.scrollIntoView({ behavior: "smooth", block: "nearest" });
  }, [messages]);
  useEffect(() => () => abort.current?.abort(), []);

  const patchLast = (fn: (msg: Message) => Message) => setMessages((m) => [...m.slice(0, -1), fn(m[m.length - 1])]);

  async function send(q: string) {
    q = q.trim();
    if (!q || busy) return;
    const history = toHistory(messages);
    setQuestion("");
    setBusy(true);
    setMessages((m) => [...m, { role: "user", text: q }, { role: "assistant", text: "", pending: true }]);
    try {
      if (stream) {
        abort.current = new AbortController();
        const meta = await askStream(
          job.job_id, q, undefined, history,
          (tok) => patchLast((msg) => ({ ...msg, text: msg.text + tok })),
          abort.current.signal
        );
        patchLast((msg) => ({ ...msg, pending: false, compressed: meta.compressed, askId: meta.askId }));
      } else {
        const r = await ask(job.job_id, q, undefined, history);
        patchLast((): Message => ({
          role: "assistant",
          text: r.answer,
          citations: r.citations,
          mode: r.mode,
          searchQuery: r.search_query && r.search_query !== q ? r.search_query : null,
          compressed: r.compressed,
          askId: r.ask_id,
        }));
      }
    } catch (e) {
      if (e instanceof Error && e.name === "AbortError") patchLast((msg) => ({ ...msg, pending: false, text: msg.text + " …(stopped)" }));
      else patchLast((msg) => ({ ...msg, pending: false, error: messageOf(e) }));
    } finally {
      setBusy(false);
      abort.current = null;
    }
  }

  return (
    <div className="flex flex-col">
      <div className="mb-3 flex flex-wrap items-center gap-4 text-sm text-slate-600">
        <label className="inline-flex cursor-pointer items-center gap-2">
          <input type="checkbox" checked={stream} onChange={(e) => setStream(e.target.checked)} className="accent-indigo-600" />
          Stream answer
        </label>
        <label className="inline-flex cursor-pointer items-center gap-2" title="Score each answer live with RAGAS (extra Bedrock calls per answer)">
          <input type="checkbox" checked={autoEval} onChange={(e) => setAutoEval(e.target.checked)} className="accent-indigo-600" />
          Evaluate answers
        </label>
        {stream && <span className="text-xs text-slate-400">Turn off streaming to see source citations.</span>}
        {messages.length > 0 && (
          <button
            type="button"
            disabled={busy}
            onClick={() => setMessages([])}
            title="Start over; earlier questions won't be used as context"
            className="ml-auto rounded-lg border border-slate-200 px-3 py-1 text-xs text-slate-600 hover:bg-slate-50 disabled:opacity-50"
          >
            New chat
          </button>
        )}
      </div>

      <div className="min-h-48 max-h-[55vh] space-y-4 overflow-y-auto rounded-xl bg-slate-50 p-4">
        {messages.length === 0 && (
          <div className="py-6 text-center">
            <p className="text-sm text-slate-500">Ask anything about this recording. Follow-up questions remember the conversation.</p>
            <div className="mt-3 flex flex-wrap justify-center gap-2">
              {SUGGESTIONS.map((s) => (
                <button key={s} onClick={() => send(s)} className="rounded-full bg-white px-3 py-1.5 text-xs text-slate-700 ring-1 ring-slate-200 hover:ring-indigo-300">
                  {s}
                </button>
              ))}
            </div>
          </div>
        )}
        {messages.map((m, i) =>
          m.role === "user" ? (
            <div key={i} className="flex justify-end">
              <p className="max-w-[85%] rounded-2xl rounded-br-sm bg-indigo-600 px-4 py-2 text-sm text-white">{m.text}</p>
            </div>
          ) : (
            <div key={i} className="max-w-[90%] rounded-2xl rounded-bl-sm bg-white px-4 py-3 shadow-sm ring-1 ring-slate-200">
              {m.error ? (
                <p className="text-sm text-rose-700">{m.error}</p>
              ) : m.text ? (
                <Markdownish text={m.text} onSeek={onSeek} />
              ) : (
                <span className="inline-flex gap-1">
                  {[0, 150, 300].map((d) => (
                    <span key={d} className="h-2 w-2 animate-bounce rounded-full bg-slate-400" style={{ animationDelay: `${d}ms` }} />
                  ))}
                </span>
              )}
              {m.citations && m.citations.length > 0 && <Sources citations={m.citations} onSeek={onSeek} />}
              {m.compressed && m.compressed.length > 0 && (
                <ul className="mt-2 space-y-0.5 rounded-lg bg-amber-50 px-3 py-2 text-xs text-amber-800">
                  {m.compressed.map((c) => (
                    <li key={c}>{COMPRESSION_NOTES[c] ?? c}</li>
                  ))}
                </ul>
              )}
              {m.searchQuery && (
                <p className="mt-2 text-xs text-slate-500">
                  Searched for: <span className="italic">“{m.searchQuery}”</span>
                </p>
              )}
              {m.mode && (
                <p className="mt-2 text-[11px] uppercase tracking-wide text-slate-400">
                  {m.mode === "rag" ? "Retrieved context" : "Full transcript"}
                </p>
              )}
              {m.askId && !m.pending && <EvalPanel key={m.askId} askId={m.askId} autoStart={autoEval} />}
            </div>
          )
        )}
        <div ref={bottom} />
      </div>

      <form
        className="mt-3 flex gap-2"
        onSubmit={(e) => {
          e.preventDefault();
          send(question);
        }}
      >
        <input
          value={question}
          onChange={(e) => setQuestion(e.target.value)}
          placeholder="Ask a question about the transcript…"
          className="min-w-0 flex-1 rounded-lg border border-slate-300 px-3 py-2 text-sm focus:border-indigo-500 focus:outline-none focus:ring-1 focus:ring-indigo-500"
        />
        {busy && stream ? (
          <button type="button" onClick={() => abort.current?.abort()} className="rounded-lg bg-slate-700 px-4 py-2 text-sm font-medium text-white">
            Stop
          </button>
        ) : (
          <button disabled={busy || !question.trim()} className="rounded-lg bg-indigo-600 px-4 py-2 text-sm font-medium text-white hover:bg-indigo-500 disabled:opacity-50">
            Ask
          </button>
        )}
      </form>
    </div>
  );
}

/** The transcript passages an answer was based on, collapsed until opened. */
function Sources({ citations, onSeek }: { citations: Citation[]; onSeek: SeekFn | null }) {
  return (
    <details className="group mt-3 rounded-lg border border-slate-200 bg-slate-50/60 open:bg-white">
      <summary className="flex cursor-pointer select-none list-none items-center justify-between gap-2 rounded-lg px-3 py-2 text-xs font-medium text-slate-600 hover:bg-slate-100 group-open:rounded-b-none group-open:border-b group-open:border-slate-200 [&::-webkit-details-marker]:hidden">
        <span>
          Sources <span className="font-normal text-slate-400">· {citations.length} transcript passage{citations.length === 1 ? "" : "s"}</span>
        </span>
        <svg viewBox="0 0 20 20" fill="currentColor" aria-hidden="true" className="h-4 w-4 text-slate-400 transition-transform group-open:rotate-180">
          <path fillRule="evenodd" d="M5.23 7.21a.75.75 0 0 1 1.06.02L10 11.17l3.71-3.94a.75.75 0 1 1 1.08 1.04l-4.25 4.5a.75.75 0 0 1-1.08 0l-4.25-4.5a.75.75 0 0 1 .02-1.06Z" clipRule="evenodd" />
        </svg>
      </summary>
      <ul className="space-y-1.5 px-3 py-2">
        {citations.map((c, j) => (
          <li key={j} className="text-xs leading-relaxed text-slate-600">
            <button
              type="button"
              disabled={!onSeek}
              onClick={() => onSeek?.(c.start)}
              title={onSeek ? "Play from here" : undefined}
              className="mr-1 font-mono text-indigo-600 enabled:hover:underline disabled:text-slate-500"
            >
              [{ts(c.start)}–{ts(c.end)}]
            </button>
            {c.text}…
          </li>
        ))}
      </ul>
    </details>
  );
}
