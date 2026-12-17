# Audio -> Insight

Upload audio (<= 40 min) -> faster-whisper transcript -> AWS Bedrock (Nova Micro)
summarization and RAG-based Q&A over in-memory, per-session embeddings from Bedrock Titan Text Embeddings V2
(`amazon.titan-embed-text-v2:0`). Transcription runs locally; every model call goes to AWS Bedrock.

## Running

Backend (needs Bedrock model access to Nova Micro and Titan Text Embeddings V2 in your region).
AWS credentials can go in `.env` (`AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY`, optional
`AWS_SESSION_TOKEN`, `AWS_DEFAULT_REGION`); if omitted, boto3's default chain is used
(environment, `~/.aws`, IAM role):

    uv sync
    uv run uvicorn main:app --reload --port 8000

Web UI (React + Vite + Tailwind, in `frontend/`):

    cd frontend
    npm install
    npm run dev        # http://localhost:5173, proxies /api -> http://localhost:8000

The UI covers the full flow: drag-and-drop upload with progress, live job status
(queued -> transcribing -> indexing -> done), searchable transcript with click-to-seek
audio playback and .txt/.srt export, summaries in three styles, and a Q&A chat with
streamed answers or cited sources. Set `BACKEND_URL` to proxy elsewhere, or
`VITE_API_URL` to call the API directly (add the UI origin to `CORS_ORIGINS`).

## Flow

### POST /transcribe

Upload an audio file to start transcription.

Request:

    curl -F "file=@meeting.mp3" http://localhost:8000/transcribe

Response:

    {
      "job_id": "...",
      "status": "pending"
    }

### GET /jobs/{job_id}

Check job status and retrieve transcript metadata.

Request:

    curl http://localhost:8000/jobs/<job_id>

Response:

    {
      "job_id": "...",
      "status": "done",
      "transcript": "...",
      "segments": [ ... ]
    }

### POST /summarize/{job_id}

Summarize a completed transcript.

Request:

    curl -X POST http://localhost:8000/summarize/<job_id> \
      -H "Content-Type: application/json" \
      -d '{"style":"action_items"}'

Response:

    {
      "summary": "...",
      "style": "action_items"
    }

### POST /ask/{job_id}

Ask a question about transcript content. For follow-ups, send the earlier turns
in `history` (oldest first); the server keeps no chat state.

Request:

    curl -X POST http://localhost:8000/ask/<job_id> \
      -H "Content-Type: application/json" \
      -d '{"question":"Who owns that?",
           "history":[{"role":"user","content":"What did they decide about the deadline?"},
                      {"role":"assistant","content":"It moved to March 15 [00:07]."}]}'

Response:

    {
      "answer": "...",
      "citations": [ ... ],
      "search_query": "Who owns the March 15 deadline?",
      "compressed": []
    }

`compressed` lists what was done to fit the model's context window, if anything:
`"history"`, `"context"`, `"truncated"` (see Design notes). The stream endpoint sends
the same list in the `X-Context-Compressed` response header.

### POST /ask/{job_id}/stream

Stream an answer using Server-Sent Events.

Request:

    curl -N -X POST http://localhost:8000/ask/<job_id>/stream \
      -H "Content-Type: application/json" \
      -d '{"question":"Summarize the risks discussed."}'

### GET /evaluations/{ask_id}

Live RAGAS scores for one answer. `/ask` returns `ask_id` (the stream endpoint sends it in
the `X-Ask-Id` header). Scores stream as Server-Sent Events, one `event: metric` per metric
as soon as it is ready, then `event: done`. Re-requesting replays cached scores.

    curl -N http://localhost:8000/evaluations/<ask_id>

    event: metric
    data: {"metric": "faithfulness", "label": "Faithfulness", "value": 1.0, "seconds": 2.4, ...}

Metrics (all reference-free, 0 to 1, higher is better):

| Metric | Measures |
|---|---|
| `faithfulness` | Share of the answer's claims supported by the context it was given |
| `answer_relevancy` | How directly the answer addresses the question |
| `context_precision` | Whether the useful context chunks were ranked first |
| `context_relevance` | How relevant the retrieved context is to the question |

### DELETE /jobs/{job_id}/index

Drop the job's in-memory embeddings (the UI calls this when you remove a job from the
list or close the tab). The transcript is kept; the next question rebuilds the index.

    curl -X DELETE http://localhost:8000/jobs/<job_id>/index

## Design notes

- **40-min cap** is gated from container metadata (`probe_duration`) *before*
  any transcription runs — a 3-hour file is rejected in milliseconds.
- **Whisper model loads once** at startup (lifespan), never per request.
- **Blocking work stays off the event loop**: transcription runs in a
  background thread; summarize/ask are sync `def` (threadpool).
- **Chunking follows Whisper segment boundaries** and keeps timestamps as
  metadata, so RAG answers can cite [mm:ss].
- **Conversation history is client-held.** With `history`, a follow-up is first
  rewritten into a standalone question (one extra small LLM call) so retrieval
  matches the right chunks; the history then goes into the answer prompt. A first
  question skips the rewrite.
- **Context compression** kicks in only when a Q&A prompt (system + history + context
  + question) would exceed the model's window minus `LLM_MAX_OUTPUT_TOKENS`. In order,
  until it fits: older turns are summarized by the LLM, keeping the last
  `HISTORY_RECENT_TURNS` (default 4) verbatim (summaries are cached in memory, so a
  conversation isn't re-summarized every question); the transcript context is reduced
  to passages relevant to the question; as a last resort the context is truncated.
  Summaries apply the same idea: map-reduce, re-summarizing partials until they fit.
- **Embeddings come from Bedrock Titan V2** (`EMBED_MODEL`, `EMBED_DIMENSIONS`: 1024 by
  default, or 512/256) and are **held in memory only, per session** — no vector DB,
  nothing on disk. A job's index is dropped when the user removes the job or closes the
  tab (`DELETE /jobs/{id}/index`), after `INDEX_IDLE_MINUTES` unused (default 60, for
  clients that vanish), or when the server stops. Asking about a job without an index
  rebuilds it from the stored segments, so Q&A keeps working after a clear or restart.
  If indexing fails after transcription, the job still completes and the index is
  retried on the first question.
- **Summary length budget follows the Bedrock model's context window**, looked up
  from `LLM_MODEL` (Nova Micro: 128K tokens) or set with `LLM_CONTEXT_TOKENS`. Transcripts
  up to 60% of the window are summarized in one call; longer ones use map-reduce. With
  Nova Micro, every transcript within the 40-minute cap fits in a single call.

- **Live evaluation uses RAGAS 0.4 metric collections, judged by Bedrock.** Small adapters
  (`src/evaluation.py`) implement RAGAS's LLM and embedding interfaces on the app's
  Bedrock clients (Nova via tool-use structured output at temperature 0, Titan
  embeddings), so no OpenAI or LiteLLM setup is needed. Each answer's question, response
  and the exact context the model saw are kept in memory under its `ask_id`, and dropped
  with the job's embeddings. Follow-ups are scored against their rewritten standalone
  question. Settings: `ENABLE_EVALUATION`, `EVAL_LLM_MODEL` (judge, default `LLM_MODEL`),
  `EVAL_TIMEOUT_SECONDS`, `EVAL_ANSWER_RELEVANCY_STRICTNESS`. Each evaluation costs about
  10 extra Bedrock calls, run in parallel; the UI can switch auto-evaluation off. RAGAS's
  usage analytics are disabled (`RAGAS_DO_NOT_TRACK=true`).

## Scaling past v1

`BackgroundTasks` and the in-memory embeddings are single-process. With several
workers, each holds its own indexes (a request hitting another worker just rebuilds
one). For retries or horizontal scale, move `_process` to an arq/Celery worker backed
by Redis and keep jobs in a shared database.
