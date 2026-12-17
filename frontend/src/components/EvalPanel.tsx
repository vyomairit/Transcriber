import { useEffect, useRef, useState } from "react";
import { evaluate, messageOf } from "../api";
import type { EvalMetric } from "../types";

// Shown as placeholders until each live score arrives (keys match src/evaluation.py).
const EXPECTED: [string, string][] = [
  ["faithfulness", "Faithfulness"],
  ["answer_relevancy", "Answer relevancy"],
  ["context_precision", "Context precision"],
  ["context_relevance", "Context relevance"],
];

function tone(v: number) {
  if (v >= 0.8) return { bar: "bg-emerald-500", text: "text-emerald-700" };
  if (v >= 0.5) return { bar: "bg-amber-500", text: "text-amber-700" };
  return { bar: "bg-rose-500", text: "text-rose-700" };
}

interface EvalPanelProps {
  askId: string;
  /** Start scoring immediately; otherwise show a button. */
  autoStart: boolean;
}

export default function EvalPanel({ askId, autoStart }: EvalPanelProps) {
  const [started, setStarted] = useState(autoStart);
  const [scores, setScores] = useState<Record<string, EvalMetric>>({});
  const [running, setRunning] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [attempt, setAttempt] = useState(0);
  const t0 = useRef(0);
  const [elapsed, setElapsed] = useState<number | null>(null);

  useEffect(() => {
    if (!started) return;
    const ctrl = new AbortController();
    setRunning(true);
    setError(null);
    setElapsed(null);
    t0.current = performance.now();
    // A cancelled run (unmount, retry, StrictMode's double effect) must not touch state,
    // or it would mark the run that replaced it as finished.
    evaluate(askId, (m) => setScores((s) => ({ ...s, [m.metric]: m })), ctrl.signal)
      .then(() => !ctrl.signal.aborted && setElapsed((performance.now() - t0.current) / 1000))
      .catch((e) => {
        if (!ctrl.signal.aborted) setError(messageOf(e));
      })
      .finally(() => !ctrl.signal.aborted && setRunning(false));
    return () => ctrl.abort();
  }, [askId, started, attempt]);

  if (!started) {
    return (
      <button
        type="button"
        onClick={() => setStarted(true)}
        className="mt-3 rounded-lg border border-slate-200 px-3 py-1 text-xs text-slate-600 hover:bg-slate-50"
      >
        Evaluate this answer
      </button>
    );
  }

  const failed = Object.values(scores).some((m) => m.error);
  return (
    <div className="mt-3 rounded-xl border border-slate-200 bg-slate-50/70 p-3">
      <div className="mb-2 flex items-center justify-between gap-2">
        <p className="text-xs font-semibold text-slate-600">
          Answer quality <span className="font-normal text-slate-400">· RAGAS, judged by Bedrock</span>
        </p>
        <span className="inline-flex items-center gap-1.5 text-[11px] text-slate-400">
          {running ? (
            <>
              <span className="h-3 w-3 animate-spin rounded-full border-2 border-slate-300 border-t-indigo-500" />
              Evaluating…
            </>
          ) : elapsed != null ? (
            `${elapsed.toFixed(1)}s`
          ) : null}
        </span>
      </div>
      <div className="grid gap-2 sm:grid-cols-2">
        {EXPECTED.map(([key, label]) => {
          const m = scores[key];
          return (
            <div key={key} title={m?.description} className="rounded-lg bg-white px-3 py-2 ring-1 ring-slate-200">
              <div className="flex items-baseline justify-between gap-2">
                <span className="text-xs text-slate-600">{m?.label ?? label}</span>
                {m?.value != null ? (
                  <span className={`text-sm font-semibold tabular-nums ${tone(m.value).text}`}>{m.value.toFixed(2)}</span>
                ) : m?.error ? (
                  <span className="text-xs text-rose-600">failed</span>
                ) : m ? (
                  <span className="text-xs text-slate-400">n/a</span>
                ) : (
                  <span className="h-3 w-8 animate-pulse rounded bg-slate-200" />
                )}
              </div>
              <div className="mt-1.5 h-1.5 overflow-hidden rounded-full bg-slate-100">
                {m?.value != null ? (
                  <div className={`h-full rounded-full transition-all duration-700 ${tone(m.value).bar}`} style={{ width: `${Math.round(m.value * 100)}%` }} />
                ) : !m && running ? (
                  <div className="h-full w-1/3 animate-pulse rounded-full bg-slate-200" />
                ) : null}
              </div>
              {m?.error && <p className="mt-1 truncate text-[11px] text-rose-600" title={m.error}>{m.error}</p>}
            </div>
          );
        })}
      </div>
      {(error || (failed && !running)) && (
        <div className="mt-2 flex items-center justify-between gap-2 text-xs">
          <span className="text-rose-700">{error ?? "Some metrics failed."}</span>
          <button type="button" onClick={() => setAttempt((a) => a + 1)} className="rounded border border-slate-200 bg-white px-2 py-0.5 text-slate-600 hover:bg-slate-50">
            Retry
          </button>
        </div>
      )}
    </div>
  );
}
