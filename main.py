from contextlib import asynccontextmanager
import json
import logging
import os
import uuid

from fastapi import BackgroundTasks, FastAPI, File, HTTPException, Request, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse

from src.config import get_settings
from src.jobs import JobStore
from src.rag import prepare
from src.schemas import AskRequest, AskResponse, JobStatus, SummarizeRequest, SummarizeResponse, TranscriptResponse
from src.transcription import Transcriber
from src.index_store import SessionIndexStore
from src.evaluation import AskRecord, AskRecordStore, evaluate_stream
from src.summarize import summarize

@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()
    os.makedirs(settings.upload_dir, exist_ok=True)
    transcriber = Transcriber(settings)
    transcriber.load()
    app.state.settings = settings
    app.state.transcriber = transcriber
    app.state.jobs = JobStore(settings.db_path)
    # Embeddings live only in memory for the life of this process; see src/index_store.py.
    app.state.indexes = SessionIndexStore(settings)
    # What each answer was based on, for live evaluation; in memory like the embeddings.
    app.state.asks = AskRecordStore(settings)
    yield
    app.state.indexes.clear()
    app.state.asks.clear()
    
    
logger = logging.getLogger(__name__)

app = FastAPI(title="Audio Transcript", lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=get_settings().cors_origins,
    allow_methods=["*"],
    allow_headers=["*"],
    expose_headers=["X-Context-Compressed", "X-Ask-Id"],
)

@app.get("/")
async def health():
    return {"status": "ok"}

def _process(job_id: str, path: str, state):
    settings, transcriber, jobs, indexes = state.settings, state.transcriber, state.jobs, state.indexes

    try:
        jobs.update(job_id, status="transcribing")
        segments, text, duration, language = transcriber.transcribe(path)
        jobs.update(
            job_id, segments=segments, text=text,
            duration_sec=duration,
            language=language,
            status="indexing" if (settings.enable_rag and segments) else "done"
        )
        
        if settings.enable_rag and segments:
            try:
                # Build eagerly so the first question is fast. If this fails, the index
                # is retried on the first question; the transcript is kept either way.
                indexes.build(job_id, segments)
            except Exception:
                logger.exception("Indexing failed for job %s; will retry on first question", job_id)
            jobs.update(job_id, status="done")
    except Exception as ex:
        jobs.update(job_id, status="error", error=str(ex))
    finally:
        _remove(path)
        
@app.post("/transcribe", response_model=JobStatus)
async def transcribe(request: Request, background: BackgroundTasks, file: UploadFile = File(...)):
    settings, transcriber, jobs = request.app.state.settings, request.app.state.transcriber, request.app.state.jobs
    # basename() stops a crafted filename like "../../x" escaping upload_dir
    filename = os.path.basename(file.filename or "upload")
    # Save and validate under a temp name first; the job is only created once the
    # audio is accepted, so rejected uploads don't leave orphan "queued" jobs behind.
    path = os.path.join(settings.upload_dir, f"{uuid.uuid4().hex}_{filename}")

    try:
        await _save_upload(file, path, settings.max_upload_mb * 1024 * 1024)
        try:
            duration = await run_in_threadpool(transcriber.probe_duration, path)
        except Exception as ex:
            raise HTTPException(400, f"Unreadable audio: {ex}")
        if duration > settings.max_audio_seconds:
            raise HTTPException(
                413, f"Audio is {duration / 60:.1f} min; limit is {settings.max_audio_seconds / 60:.0f} min",
            )
    except BaseException:
        _remove(path)
        raise

    job = jobs.create(filename=filename)
    jobs.update(job.job_id, duration_sec=duration, status="queued")
    background.add_task(_process, job.job_id, path, request.app.state)
    return JobStatus(job_id=job.job_id, status="queued", duration_sec=duration, filename=filename)


async def _save_upload(file: UploadFile, path: str, max_bytes: int):
    size = 0
    with open(path, "wb") as out:
        while chunk := await file.read(1024 * 1024):
            size += len(chunk)
            if size > max_bytes:
                raise HTTPException(413, f"File exceeds {max_bytes // (1024 * 1024)} MB limit")
            # disk writes are blocking; keep them off the event loop
            await run_in_threadpool(out.write, chunk)


def _remove(path: str):
    try:
        os.remove(path)
    except OSError:
        pass


@app.get("/jobs/{job_id}", response_model=TranscriptResponse)
async def get_job(job_id:str, request:Request):
    job = request.app.state.jobs.get(job_id)
    if job is None:
        raise HTTPException(404, "Job not found")
    done = job.status== "done"
    return TranscriptResponse(
        job_id=job_id, status=job.status, error=job.error,
        duration_sec=job.duration_sec, language=job.language,
        filename=job.filename,
        text=job.text if done else None,
        segments=job.segments if done else None
    )
    
def _require_ready(request: Request, job_id: str):
    job = request.app.state.jobs.get(job_id)
    if job is None:
        raise HTTPException(404, "Job not found")
    if job.status == "error":
        raise HTTPException(409, f"Job failed: {job.error}")
    if job.status != "done" or not job.text:
        raise HTTPException(409, f"Job not ready (status={job.status})")
    return job

@app.delete("/jobs/{job_id}/index")
async def drop_index(job_id: str, request: Request):
    """Drop this job's in-memory embeddings (the client cleared it or its session ended).

    The transcript is kept; asking about the job again rebuilds the index.
    """
    if request.app.state.jobs.get(job_id) is None:
        raise HTTPException(404, "Job not found")
    request.app.state.asks.drop_job(job_id)  # their contexts are session data too
    return {"job_id": job_id, "dropped": request.app.state.indexes.drop(job_id)}


@app.post("/summarize/{job_id}", response_model=SummarizeResponse)
def summarize_job(job_id: str, req: SummarizeRequest, request: Request):
    job = _require_ready(request, job_id)
    settings = request.app.state.settings
    summary, method = summarize(job.text, req.style, req.instructions, settings)
    return SummarizeResponse(job_id=job_id, summary=summary, method=method)
 
@app.post("/ask/{job_id}", response_model=AskResponse)
def ask_job(job_id:str, req:AskRequest, request:Request):
    job = _require_ready(request, job_id)
    settings = request.app.state.settings
    
    if req.k:
        settings = settings.model_copy(update={"retriever_top_k":req.k})
    
    p = prepare(req.question, job, settings, req.history, request.app.state.indexes)
    answer = p.chain.invoke(p.inputs).text
    ask_id = None
    if settings.enable_evaluation:
        ask_id = request.app.state.asks.add(_ask_record(job_id, req, p, answer, complete=True))
    return AskResponse(
        job_id=job_id, answer=answer, mode=p.mode, citations=p.citations,
        search_query=p.search_query, compressed=p.compressed, ask_id=ask_id,
    )


def _ask_record(job_id: str, req: AskRequest, p, answer: str = "", complete: bool = False) -> AskRecord:
    # Score against the standalone question when a follow-up was rewritten: "who owns it?"
    # alone can't be judged for relevancy.
    return AskRecord(job_id=job_id, question=p.search_query or req.question,
                     contexts=p.contexts, response=answer, complete=complete)

@app.post("/ask/{job_id}/stream")
async def ask_job_stream(job_id: str, req: AskRequest, request: Request):
    job = _require_ready(request, job_id)
    settings = request.app.state.settings
    if req.k:
        settings = settings.model_copy(update={"retriever_top_k": req.k})
    # prepare() may rewrite the question, (re)build the index, embed the question and
    # compress the context with LLM calls, all synchronously; keep it off the event loop
    p = await run_in_threadpool(
        prepare, req.question, job, settings, req.history, request.app.state.indexes,
    )

    record = _ask_record(job_id, req, p) if settings.enable_evaluation else None
    ask_id = request.app.state.asks.add(record) if record else None

    async def token_stream():
        parts: list[str] = []
        async for part in p.chain.astream(p.inputs):
            # Bedrock Converse streams content as a list of blocks; .text flattens it to str
            token = part.text
            if token:
                parts.append(token)
                # one "data:" line per line of the token, so newlines survive SSE framing
                yield "".join(f"data: {line}\n" for line in token.split("\n")) + "\n"
        if record:  # only a fully delivered answer can be evaluated
            record.response, record.complete = "".join(parts), True
        yield "data: [DONE]\n\n"

    # The body is the token stream, so compression info travels in a header.
    headers = {}
    if p.compressed:
        headers["X-Context-Compressed"] = ",".join(p.compressed)
    if ask_id:
        headers["X-Ask-Id"] = ask_id
    return StreamingResponse(token_stream(), media_type="text/event-stream", headers=headers)


@app.get("/evaluations/{ask_id}")
async def evaluate_answer(ask_id: str, request: Request):
    """Live RAGAS scores for one answer, streamed as Server-Sent Events.

    One `event: metric` per metric as soon as it is scored (in completion order),
    then `event: done`. Scores already computed for this answer are replayed.
    """
    record = request.app.state.asks.get(ask_id)
    if record is None:
        raise HTTPException(404, "Unknown or expired answer; ask the question again")
    if not record.complete:
        raise HTTPException(409, "Answer is still streaming or was interrupted")
    settings = request.app.state.settings

    async def events():
        async for event in evaluate_stream(record, settings):
            yield f"event: metric\ndata: {json.dumps(event)}\n\n"
        yield "event: done\ndata: {}\n\n"

    return StreamingResponse(events(), media_type="text/event-stream")
