"""Live RAGAS evaluation of Q&A answers, scored by Bedrock models.

Every answer is recorded (question, answer, the exact context the model saw) under an
`ask_id`. GET /evaluations/{ask_id} then scores it with reference-free RAGAS metrics and
streams each score as soon as it is ready.

RAGAS 0.4's metric collections expect an "instructor"-style LLM and its own embedding
interface; the small adapters below implement those on top of this app's Bedrock clients,
so evaluation uses the same AWS models and credentials and needs no OpenAI/LiteLLM setup.
"""
import asyncio
import os
import threading
import time
import uuid
from collections import OrderedDict
from dataclasses import dataclass, field

# RAGAS sends anonymous usage analytics unless told not to; must be set before import.
os.environ.setdefault("RAGAS_DO_NOT_TRACK", "true")

from ragas.embeddings.base import BaseRagasEmbedding  # noqa: E402
from ragas.llms.base import InstructorBaseRagasLLM  # noqa: E402
from ragas.metrics.collections import (  # noqa: E402
    AnswerRelevancy, ContextPrecisionWithoutReference, ContextRelevance, Faithfulness,
)

from .config import Settings  # noqa: E402
from .embed import bedrock_embeddings  # noqa: E402
from .llm import bedrock_llm  # noqa: E402


class BedrockRagasLLM(InstructorBaseRagasLLM):
    """RAGAS structured-output LLM backed by ChatBedrockConverse (Bedrock tool use)."""

    def __init__(self, chat):
        self._chat = chat

    def generate(self, prompt, response_model):
        return self._chat.with_structured_output(response_model).invoke(prompt)

    async def agenerate(self, prompt, response_model):
        return await self._chat.with_structured_output(response_model).ainvoke(prompt)


class BedrockRagasEmbeddings(BaseRagasEmbedding):
    """RAGAS embedding interface backed by BedrockEmbeddings (Titan)."""

    def __init__(self, embeddings):
        super().__init__()
        self._emb = embeddings

    def embed_text(self, text, **kwargs):
        return self._emb.embed_query(text)

    async def aembed_text(self, text, **kwargs):
        return await self._emb.aembed_query(text)

    def embed_texts(self, texts, **kwargs):
        return self._emb.embed_documents(list(texts))

    async def aembed_texts(self, texts, **kwargs):
        return await self._emb.aembed_documents(list(texts))


# key -> (label, what it measures). Shown in the UI; all are 0..1, higher is better.
METRICS = {
    "faithfulness": ("Faithfulness", "Share of the answer's claims supported by the context it was given"),
    "answer_relevancy": ("Answer relevancy", "How directly the answer addresses the question"),
    "context_precision": ("Context precision", "Whether the useful context chunks were ranked first"),
    "context_relevance": ("Context relevance", "How relevant the retrieved context is to the question"),
}


@dataclass
class AskRecord:
    job_id: str
    question: str          # standalone form when a follow-up was rewritten
    contexts: list[str]    # exactly what the answering model saw
    response: str = ""
    complete: bool = False  # False until the (streamed) answer has fully arrived
    results: dict = field(default_factory=dict)  # metric key -> event, once scored
    last_used: float = field(default_factory=time.monotonic)


class AskRecordStore:
    """In-memory, session-scoped like the embeddings: bounded, idle-expiring, droppable."""

    def __init__(self, settings: Settings, max_records: int = 500):
        self._settings = settings
        self._max = max_records
        self._lock = threading.Lock()
        self._records: "OrderedDict[str, AskRecord]" = OrderedDict()

    def add(self, record: AskRecord) -> str:
        ask_id = uuid.uuid4().hex
        with self._lock:
            self._expire()
            self._records[ask_id] = record
            while len(self._records) > self._max:
                self._records.popitem(last=False)
        return ask_id

    def get(self, ask_id: str) -> AskRecord | None:
        with self._lock:
            self._expire()
            rec = self._records.get(ask_id)
            if rec:
                rec.last_used = time.monotonic()
            return rec

    def drop_job(self, job_id: str) -> int:
        with self._lock:
            ids = [a for a, r in self._records.items() if r.job_id == job_id]
            for a in ids:
                del self._records[a]
            return len(ids)

    def clear(self):
        with self._lock:
            self._records.clear()

    def _expire(self):
        ttl = self._settings.index_idle_minutes * 60
        if ttl > 0:
            cutoff = time.monotonic() - ttl
            for a in [a for a, r in self._records.items() if r.last_used < cutoff]:
                del self._records[a]


def _build_metrics(settings: Settings):
    model = settings.eval_llm_model or settings.llm_model
    chat = bedrock_llm(settings.model_copy(update={"llm_model": model, "temperature": 0.0}))
    llm = BedrockRagasLLM(chat)
    emb = BedrockRagasEmbeddings(bedrock_embeddings(settings))
    return {
        "faithfulness": (Faithfulness(llm=llm), lambda r: dict(
            user_input=r.question, response=r.response, retrieved_contexts=r.contexts)),
        "answer_relevancy": (AnswerRelevancy(llm=llm, embeddings=emb, strictness=settings.eval_answer_relevancy_strictness),
                             lambda r: dict(user_input=r.question, response=r.response)),
        "context_precision": (ContextPrecisionWithoutReference(llm=llm), lambda r: dict(
            user_input=r.question, response=r.response, retrieved_contexts=r.contexts)),
        "context_relevance": (ContextRelevance(llm=llm), lambda r: dict(
            user_input=r.question, retrieved_contexts=r.contexts)),
    }


async def evaluate_stream(record: AskRecord, settings: Settings):
    """Yield one event per metric, in the order they finish; replays cached scores."""
    pending = [k for k in METRICS if k not in record.results]
    for key in METRICS:
        if key in record.results:
            yield record.results[key]
    if not pending:
        return

    metrics = _build_metrics(settings)

    async def run(key):
        metric, args = metrics[key]
        label, desc = METRICS[key]
        started = time.monotonic()
        try:
            res = await asyncio.wait_for(metric.ascore(**args(record)), settings.eval_timeout_seconds)
            value = None if res.value is None else float(res.value)
            event = {"metric": key, "label": label, "description": desc, "value": value,
                     "reason": getattr(res, "reason", None)}
        except Exception as ex:  # one metric failing must not hide the others
            event = {"metric": key, "label": label, "description": desc, "value": None,
                     "error": f"{type(ex).__name__}: {ex}"[:300]}
        event["seconds"] = round(time.monotonic() - started, 2)
        return key, event

    for task in asyncio.as_completed([run(k) for k in pending]):
        key, event = await task
        if "error" not in event:
            record.results[key] = event  # cache only successes; errors can be retried
        yield event
