from dataclasses import dataclass, field

from langchain_core.prompts import ChatPromptTemplate, MessagesPlaceholder

from .config import Settings
from .context import (
    HISTORY, compress_context, compress_history, estimate_messages, render_history, to_messages,
)
from .llm import bedrock_llm, estimate_tokens, prompt_budget
from .schemas import ChatTurn, Citation

_SYS = (
    "Answer the question using ONLY the transcript context provided. "
    "Cite timestamps in [mm:ss] form when relevant. "
    "If the answer is not in the transcript, say so plainly. "
    "Earlier turns of the conversation are included so you can resolve follow-ups "
    "(\"who owns that?\", \"what about the second one?\"); ground every answer in the transcript context."
)

_CONDENSE_SYS = (
    "Rewrite the user's follow-up question as a single standalone question that can be understood "
    "without the conversation, filling in names, topics and references from the conversation. "
    "If it is already standalone, return it unchanged. Return only the question."
)

# Share of the prompt budget the conversation history may take before the transcript
# context is even known; beyond it, older turns are summarized up front.
_HISTORY_SHARE = 0.5


@dataclass
class PreparedAsk:
    chain: object
    inputs: dict
    citations: list[Citation]
    mode: str
    search_query: str | None = None
    compressed: list[str] = field(default_factory=list)
    contexts: list[str] = field(default_factory=list)  # what the model sees, for evaluation


def _ts(seconds: float):
    m, s = divmod(int(seconds), 60)
    return f"{m:02d}:{s:02d}"


def _standalone_question(question: str, history, llm) -> str:
    """Turn a follow-up like "who owns it?" into a query that retrieval can actually match."""
    prompt = ChatPromptTemplate.from_messages([
        ("system", _CONDENSE_SYS),
        ("human", "Conversation:\n{chat}\n\nFollow-up question: {q}"),
    ])
    rewritten = (prompt | llm).invoke({"chat": render_history(history), "q": question}).text.strip()
    return rewritten or question


def prepare(question: str, job, settings: Settings, history: list[ChatTurn] | None, indexes) -> PreparedAsk:
    llm = bedrock_llm(settings)
    budget = prompt_budget(settings)
    turns = [t for t in (history or []) if t.content.strip()]
    messages = to_messages(turns)
    compressed: list[str] = []

    # 1. History so long it would crowd out the transcript: summarize older turns now,
    #    so the standalone-question rewrite below also gets a prompt that fits.
    fixed = estimate_tokens(_SYS) + estimate_tokens(question)
    if turns and estimate_messages(messages) > budget * _HISTORY_SHARE - fixed:
        messages = compress_history(turns, llm, settings, int(budget * _HISTORY_SHARE) - fixed)
        compressed.append(HISTORY)

    # 2. Context: retrieved chunks from this session's in-memory index, or the full transcript.
    search_query = None
    if settings.enable_rag and job.segments:
        search_query = _standalone_question(question, messages, llm) if messages else question
        docs = indexes.get_or_build(job).similarity_search(search_query, k=settings.retriever_top_k)
        chunks = [f"[{_ts(d.metadata['start'])}-{_ts(d.metadata['end'])}] {d.page_content}" for d in docs]
        context = "\n\n".join(chunks)
        citations = [
            Citation(start=d.metadata["start"], end=d.metadata["end"], text=d.page_content[:160])
            for d in docs
        ]
        mode = "rag"
    else:
        context = job.text
        chunks = [context]
        citations = []
        mode = "stuffed"

    # 3. Whole prompt over the limit: compress history first (if not done yet), then context.
    def total():
        return fixed + estimate_messages(messages) + estimate_tokens(context)

    if total() > budget and HISTORY not in compressed and len(turns) > settings.history_recent_turns:
        messages = compress_history(turns, llm, settings, int(budget * _HISTORY_SHARE) - fixed)
        compressed.append(HISTORY)
    if total() > budget:
        room = budget - fixed - estimate_messages(messages)
        context, steps = compress_context(context, search_query or question, llm, settings, max(room, 500))
        compressed += steps
        chunks = [context]

    prompt = ChatPromptTemplate.from_messages([
        ("system", _SYS),
        MessagesPlaceholder("history"),
        ("human", "Context:\n{context}\n\nQuestion: {q}"),
    ])
    return PreparedAsk(
        chain=prompt | llm,
        inputs={"context": context, "q": question, "history": messages},
        citations=citations, mode=mode, search_query=search_query, compressed=compressed,
        contexts=chunks,
    )
