"""Context compression for Q&A prompts.

A prompt is: system message + conversation history + transcript context + question.
While it fits the model's window (see llm.prompt_budget) it is sent unchanged. When it
doesn't, it is compressed in this order, stopping as soon as it fits:

  1. history: older turns are replaced by an LLM summary; the most recent
     `history_recent_turns` messages stay verbatim.
  2. context: the transcript text is reduced to the passages relevant to the
     question (extracted verbatim by the LLM, in parallel over pieces).
  3. truncation of the context, as a last resort.
"""
import hashlib
import logging
import threading
from collections import OrderedDict

from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, SystemMessage
from langchain_core.prompts import ChatPromptTemplate
from langchain_text_splitters import RecursiveCharacterTextSplitter

from .config import Settings
from .llm import estimate_tokens, prompt_budget
from .schemas import ChatTurn

logger = logging.getLogger(__name__)

HISTORY = "history"
CONTEXT = "context"
TRUNCATED = "truncated"

_HISTORY_SYS = (
    "Summarize this conversation about an audio transcript so it can be continued. Keep every "
    "question asked and the substance of each answer: names, decisions, dates, numbers and "
    "[mm:ss] timestamps. Be concise; do not add anything new."
)
_EXTRACT_SYS = (
    "From the transcript excerpt, copy out word for word only the passages that help answer the "
    "question, keeping any [mm:ss] timestamps. Do not paraphrase or answer the question. "
    "If nothing is relevant, reply with exactly: NONE"
)


def estimate_messages(messages: list[BaseMessage]) -> int:
    return sum(estimate_tokens(m.text) + 4 for m in messages)


def to_messages(turns: list[ChatTurn]) -> list[BaseMessage]:
    # Real message objects (not ("human", text) tuples) so braces in old answers
    # aren't parsed as prompt-template variables.
    return [(HumanMessage if t.role == "user" else AIMessage)(content=t.content) for t in turns]


def render_history(messages: list[BaseMessage]) -> str:
    label = {"human": "USER", "ai": "ASSISTANT", "system": "EARLIER CONVERSATION (summary)"}
    return "\n".join(f"{label.get(m.type, m.type.upper())}: {m.text}" for m in messages)


# Summaries of older turns, kept in memory for this process only. A conversation
# re-sends the same older turns with every question, so this avoids re-summarizing.
_summary_cache: "OrderedDict[str, str]" = OrderedDict()
_summary_lock = threading.Lock()
_SUMMARY_CACHE_SIZE = 256


def compress_history(turns: list[ChatTurn], llm, settings: Settings, budget: int) -> list[BaseMessage]:
    """Summary of the older turns + the most recent turns verbatim, within `budget` tokens."""
    keep = max(settings.history_recent_turns, 0)
    older, recent = (turns[:-keep], turns[-keep:]) if keep else (turns, [])
    if not older:  # only recent turns, but they're too big: fold all but the last exchange
        older, recent = turns[:-2], turns[-2:]

    messages: list[BaseMessage] = []
    if older:
        text = render_history(to_messages(older))
        summary = _cached_summary(text, llm, settings, max(budget // 2, 500))
        messages.append(SystemMessage(content=f"Summary of the earlier conversation:\n{summary}"))
    recent_msgs = to_messages(recent)

    # Recent turns can still be huge (e.g. a pasted wall of text): trim them evenly.
    room = budget - estimate_messages(messages)
    if recent_msgs and estimate_messages(recent_msgs) > room:
        per_msg_chars = max(room // len(recent_msgs), 50) * 4
        recent_msgs = [type(m)(content=_truncate(m.text, per_msg_chars)) for m in recent_msgs]
    return messages + recent_msgs


def compress_context(context: str, question: str, llm, settings: Settings, budget: int) -> tuple[str, list[str]]:
    """Reduce `context` to the passages relevant to `question`, fitting `budget` tokens."""
    steps = [CONTEXT]
    piece_tokens = max(prompt_budget(settings) // 2, 1_000)
    pieces = _split(context, piece_tokens)
    chain = ChatPromptTemplate.from_messages([
        ("system", _EXTRACT_SYS),
        ("human", "Question: {q}\n\nTranscript excerpt:\n{piece}"),
    ]) | llm
    outputs = chain.batch([{"q": question, "piece": p} for p in pieces], config={"max_concurrency": 4})
    extracted = [o.text.strip() for o in outputs]
    kept = [e for e in extracted if e and e.upper() != "NONE"]
    compressed = "\n\n".join(kept) if kept else "(No passages in the transcript relate to this question.)"
    logger.info("Compressed context %d -> %d est. tokens over %d pieces",
                estimate_tokens(context), estimate_tokens(compressed), len(pieces))

    if estimate_tokens(compressed) > budget:
        compressed = _truncate(compressed, budget * 4)
        steps.append(TRUNCATED)
    return compressed, steps


def _cached_summary(text: str, llm, settings: Settings, max_tokens: int) -> str:
    key = hashlib.sha256(f"{settings.llm_model}\n{text}".encode()).hexdigest()
    with _summary_lock:
        if key in _summary_cache:
            _summary_cache.move_to_end(key)
            return _summary_cache[key]
    summary = _summarize(text, llm, settings)
    if estimate_tokens(summary) > max_tokens:
        summary = _truncate(summary, max_tokens * 4)
    with _summary_lock:
        _summary_cache[key] = summary
        while len(_summary_cache) > _SUMMARY_CACHE_SIZE:
            _summary_cache.popitem(last=False)
    return summary


def _summarize(text: str, llm, settings: Settings) -> str:
    """Summarize text of any length: summarize pieces, then summarize the summaries."""
    chain = ChatPromptTemplate.from_messages([("system", _HISTORY_SYS), ("human", "{text}")]) | llm
    piece_tokens = max(prompt_budget(settings) // 2, 1_000)
    for _ in range(5):  # each round shrinks the text a lot; this bounds pathological cases
        if estimate_tokens(text) <= piece_tokens:
            return chain.invoke({"text": text}).text
        parts = chain.batch([{"text": p} for p in _split(text, piece_tokens)], config={"max_concurrency": 4})
        text = "\n\n".join(p.text for p in parts)
    return _truncate(text, piece_tokens * 4)


def _split(text: str, piece_tokens: int) -> list[str]:
    return RecursiveCharacterTextSplitter(chunk_size=piece_tokens * 4, chunk_overlap=200).split_text(text)


def _truncate(text: str, max_chars: int) -> str:
    if len(text) <= max_chars:
        return text
    return text[: max(max_chars - 60, 0)].rstrip() + "\n[...truncated to fit the model's context window]"
