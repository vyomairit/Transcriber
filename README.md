# Audio -> Insight

Upload audio (<= 60 min) -> faster-whisper transcript -> AWS Bedrock (Nova Micro)
summaries and RAG-based Q&A over in-memory, per-session embeddings from Bedrock Titan
Text Embeddings V2 (`amazon.titan-embed-text-v2:0`), with live RAGAS scores for every
answer. Transcription runs locally; every model call goes to AWS Bedrock.

![End-to-end flow: upload, background transcription and indexing, summaries, Q&A with context compression, live evaluation](docs/flow.png)

## How it works

1. **Upload.** The browser posts the file to `POST /transcribe`. The server streams it
   to a temp file, rejects anything over 100 MB or 60 minutes (the length is read from
   container metadata, so this takes milliseconds), and only then creates a job
   (`queued`) and returns its `job_id`.
2. **Transcribe and index** (background task). faster-whisper, loaded once at startup,
   produces timestamped segments (`transcribing`). The segments are chunked along their
   boundaries, embedded with Titan V2 and held in an in-memory vector store for this job
   (`indexing`). The job then becomes `done` and the upload is deleted. If indexing
   fails, the job still completes and the index is built on the first question.
3. **Poll.** The UI polls `GET /jobs/{id}` every 2 s until the job is `done` or `error`,
   then shows the transcript with search, click-to-seek playback and .txt/.srt export.
4. **Summarize.** `POST /summarize/{id}` summarizes in one call when the transcript fits
   in 60% of the model's context window, otherwise with map-reduce.
5. **Ask.** `POST /ask/{id}` (or `/ask/{id}/stream` for tokens over SSE):
   - a follow-up is rewritten into a standalone search query using the chat history;
   - the job's index is rebuilt from stored segments if it was dropped;
   - the top 4 passages are retrieved and become `[mm:ss]` citations;
   - if the prompt would overflow the context window, it is compressed (older turns
     summarized, then context reduced to relevant passages, then truncated);
   - Nova Micro answers, and the question, exact contexts and answer are kept under an
     `ask_id`.
6. **Evaluate.** `GET /evaluations/{ask_id}` scores the answer with four RAGAS metrics,
   judged by Bedrock, streaming each score as soon as it is ready.
7. **Clear.** Removing a job in the UI or closing the tab calls
   `DELETE /jobs/{id}/index`, which drops its embeddings and ask records. They are also
   dropped after 60 idle minutes and on shutdown. The transcript stays in SQLite.

## Running

Backend (Python 3.13+, [uv](https://docs.astral.sh/uv/)). Needs Bedrock model access to
Nova Micro and Titan Text Embeddings V2 in your region. `.env.dev` lists every setting
with development defaults and no secrets; load it with `--env-file`:

    uv sync
    uv run uvicorn main:app --reload --port 8000 --env-file .env.dev

AWS credentials are taken from boto3's default chain (environment, `~/.aws`, SSO, IAM
role, or an `aws login` session; `botocore[crt]` is included for that). If calls fail
with `LoginRefreshRequired`, run `aws login` again. To keep keys with the project instead, copy `.env.dev` to `.env` (git-ignored),
fill in `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY` and optionally `AWS_SESSION_TOKEN`,
and start uvicorn without `--env-file`; `.env` is read automatically.

Web UI (React 19 + TypeScript + Vite + Tailwind v4, in `frontend/`):

    cd frontend
    npm install
    npm run dev        # http://localhost:5173, proxies /api -> http://localhost:8000

The UI covers the whole flow: drag-and-drop upload with progress, live job status, a
searchable transcript with click-to-seek audio and .txt/.srt export, summaries in three
styles, and a Q&A chat with history, streamed or non-streamed answers, a collapsible
Sources list per answer, compression notes, and a live evaluation panel (auto-evaluate
can be switched off). Set `BACKEND_URL` to proxy elsewhere, or `VITE_API_URL` to call
the API directly (then add the UI origin to `CORS_ORIGINS`).

## Project layout

    main.py                 FastAPI app: lifespan, endpoints, background _process()
    src/
      config.py             Settings (env / .env)
      logging_setup.py      Daily log files in logs/
      transcription.py      faster-whisper wrapper + probe_duration()
      jobs.py               SQLite job store
      embed.py              Titan V2 embeddings, segment chunking, build_index()
      index_store.py        SessionIndexStore: per-job in-memory indexes, idle eviction
      llm.py                Bedrock clients, context-window lookup, prompt budget
      context.py            History and context compression
      rag.py                prepare(): query rewrite, retrieval, prompt assembly
      summarize.py          Single-shot or map-reduce summaries
      evaluation.py         RAGAS adapters for Bedrock, AskRecordStore, evaluate_stream()
      schemas.py            Request / response models
    frontend/               React + TypeScript UI
    docs/                   flow.png (flowchart); ui-*.png (UI screenshots)
    logs/                   One log file per day, YYYY-MM-DD.log (git-ignored)

## Configuration

All settings come from environment variables or `.env` (names are case-insensitive);
`.env.dev` has them all with comments.

| Variable | Default | Purpose |
|---|---|---|
| `LLM_MODEL` | `us.amazon.nova-micro-v1:0` | Bedrock chat model |
| `EMBED_MODEL` | `amazon.titan-embed-text-v2:0` | Bedrock embedding model |
| `EMBED_DIMENSIONS` | model default (1024) | 1024, 512 or 256 for Titan V2 |
| `AWS_DEFAULT_REGION` | `us-east-1` | Bedrock region (`REGION_NAME` also works) |
| `LLM_CONTEXT_TOKENS` | looked up from the model | Override the context window |
| `LLM_MAX_OUTPUT_TOKENS` | `4096` | Reply cap, reserved out of the window |
| `TEMPERATURE` | `0.2` | Answer and summary temperature |
| `WHISPER_MODEL_SIZE` | `base` | faster-whisper model |
| `WHISPER_DEVICE` / `WHISPER_COMPUTE_TYPE` | `cpu` / `int8` | Whisper runtime |
| `MAX_AUDIO_SECONDS` / `MAX_UPLOAD_MB` | `3600` / `100` | Upload limits |
| `ENABLE_RAG` | `true` | `false` sends the whole transcript instead of retrieving |
| `CHUNK_TARGET_CHARS` / `CHUNK_OVERLAP_CHARS` | `1200` / `150` | Chunking |
| `RETRIEVER_TOP_K` | `4` | Passages retrieved per question |
| `HISTORY_RECENT_TURNS` | `10` (`4` in `.env.dev`) | Turns kept verbatim when history is compressed |
| `INDEX_IDLE_MINUTES` | `60` | Drop unused indexes after this (0 = never) |
| `ENABLE_EVALUATION` | `true` | Keep ask records and serve `/evaluations` |
| `EVAL_LLM_MODEL` | `LLM_MODEL` | RAGAS judge model |
| `EVAL_TIMEOUT_SECONDS` | `90` | Per-metric timeout |
| `EVAL_ANSWER_RELEVANCY_STRICTNESS` | `3` | Questions generated for answer relevancy |
| `CORS_ORIGINS` | Vite dev origins | Allowed browser origins (JSON list) |
| `UPLOAD_DIR` / `DB_PATH` | `./tmp/uploads` / `./tmp/jobs.db` | Local storage |
| `LOG_DIR` / `LOG_LEVEL` | `logs` / `INFO` | Daily log files (`YYYY-MM-DD.log`) and level |

## API

### POST /transcribe

Upload an audio file to start transcription. Returns `413` if the file is over the
size or length limit and `400` if it can't be read; no job is created in either case.

    curl -F "file=@meeting.mp3" http://localhost:8000/transcribe

    {
      "job_id": "...",
      "status": "queued",
      "duration_sec": 1832.4,
      "filename": "meeting.mp3"
    }

### GET /jobs/{job_id}

Job status: `queued`, `transcribing`, `indexing`, `done` or `error`. `text` and
`segments` are filled in once the job is `done`.

    curl http://localhost:8000/jobs/<job_id>

    {
      "job_id": "...",
      "status": "done",
      "duration_sec": 1832.4,
      "language": "en",
      "filename": "meeting.mp3",
      "text": "...",
      "segments": [{"start": 0.0, "end": 4.2, "text": "..."}]
    }

### POST /summarize/{job_id}

`style` is `bullets` (default), `paragraph` or `action_items`; `instructions` is
optional free text. `method` says whether it ran in one call or as map-reduce.
Returns `409` if the job isn't done yet.

    curl -X POST http://localhost:8000/summarize/<job_id> \
      -H "Content-Type: application/json" \
      -d '{"style":"action_items"}'

    {
      "job_id": "...",
      "summary": "...",
      "method": "single_shot"
    }

### POST /ask/{job_id}

Ask a question about the transcript. For follow-ups, send the earlier turns in
`history` (oldest first); the server keeps no chat state.

    curl -X POST http://localhost:8000/ask/<job_id> \
      -H "Content-Type: application/json" \
      -d '{"question":"Who owns that?",
           "history":[{"role":"user","content":"What did they decide about the deadline?"},
                      {"role":"assistant","content":"It moved to March 15 [00:07]."}]}'

    {
      "job_id": "...",
      "answer": "...",
      "mode": "rag",
      "citations": [{"start": 7.0, "end": 29.4, "text": "..."}],
      "search_query": "Who owns the March 15 deadline?",
      "compressed": [],
      "ask_id": "..."
    }

- `mode` is `rag` (retrieved passages) or `stuffed` (whole transcript, when RAG is off).
- `search_query` is the query actually used for retrieval.
- `compressed` lists what was done to fit the context window, if anything: `"history"`,
  `"context"`, `"truncated"` (see Design notes).
- `ask_id` is for `GET /evaluations/{ask_id}`; it is `null` when evaluation is off.

### POST /ask/{job_id}/stream

Same request; the answer streams as Server-Sent Events (`data:` lines, ending with
`data: [DONE]`). `compressed` and `ask_id` arrive in the `X-Context-Compressed` and
`X-Ask-Id` response headers.

    curl -N -X POST http://localhost:8000/ask/<job_id>/stream \
      -H "Content-Type: application/json" \
      -d '{"question":"Summarize the risks discussed."}'

### GET /evaluations/{ask_id}

Live RAGAS scores for one answer, as Server-Sent Events: one `event: metric` per metric
as soon as it is ready, then `event: done`. Requesting again replays cached scores.
Returns `404` for an unknown or expired `ask_id` and `409` while a streamed answer is
still being generated.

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

Drop the job's in-memory embeddings and ask records (the UI calls this when you remove
a job from the list or close the tab). The transcript is kept; the next question
rebuilds the index.

    curl -X DELETE http://localhost:8000/jobs/<job_id>/index

    {"job_id": "...", "dropped": true}

## Design notes

- **60-min cap** is checked from container metadata (`probe_duration`) *before*
  any transcription runs, so a 3-hour file is rejected in milliseconds. Rejected
  uploads leave no job and no file behind, and filenames are reduced to their basename.
- **Whisper model loads once** at startup (lifespan), never per request.
- **Logs go to one file per day** (`logs/YYYY-MM-DD.log`), switching at midnight. App,
  uvicorn error and access logs share the file, so a 500's traceback sits next to the
  request that caused it.
- **Blocking work stays off the event loop**: transcription runs in a
  background thread; upload writes, summarize and ask run in the threadpool.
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
  default, or 512/256) and are **held in memory only, per session**: no vector DB,
  nothing on disk. A job's index is dropped when the user removes the job or closes the
  tab (`DELETE /jobs/{id}/index`), after `INDEX_IDLE_MINUTES` unused (default 60, for
  clients that vanish), or when the server stops. Asking about a job without an index
  rebuilds it from the stored segments, so Q&A keeps working after a clear or restart.
  If indexing fails after transcription, the job still completes and the index is
  retried on the first question.
- **Summary length budget follows the Bedrock model's context window**, looked up
  from `LLM_MODEL` (Nova Micro: 128K tokens) or set with `LLM_CONTEXT_TOKENS`. Transcripts
  up to 60% of the window are summarized in one call; longer ones use map-reduce. With
  Nova Micro, every transcript within the 60-minute cap fits in a single call.
- **Live evaluation uses RAGAS 0.4 metric collections, judged by Bedrock.** Small adapters
  (`src/evaluation.py`) implement RAGAS's LLM and embedding interfaces on the app's
  Bedrock clients (Nova via tool-use structured output at temperature 0, Titan
  embeddings), so no OpenAI or LiteLLM setup is needed. Each answer's question, response
  and the exact context the model saw are kept in memory under its `ask_id`, and dropped
  with the job's embeddings. Follow-ups are scored against their rewritten standalone
  question. Each evaluation costs about 10 extra Bedrock calls, run in parallel; the UI
  can switch auto-evaluation off. RAGAS's usage analytics are disabled
  (`RAGAS_DO_NOT_TRACK=true`).

## Scaling past v1

`BackgroundTasks` and the in-memory embeddings are single-process. With several
workers, each holds its own indexes (a request hitting another worker just rebuilds
one), and ask records live on the worker that answered, so evaluation needs sticky
sessions. For retries or horizontal scale, move `_process` to an arq/Celery worker
backed by Redis and keep jobs in a shared database.