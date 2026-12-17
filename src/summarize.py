from langchain_core.prompts import ChatPromptTemplate
from langchain_text_splitters import RecursiveCharacterTextSplitter

from .config import Settings
from .llm import bedrock_llm, context_window

_STYLE = {
    "bullets": "Summarize the transcript as concise bullet points.",
    "paragraph": "Summarize the transcript in one or two tight paragraphs.",
    "action_items": "Extract concrete action items, noting the owner when one is mentioned.",
}

# Share of the model's context window a transcript may use in one call; the rest
# covers the prompt, instructions and the generated summary.
_SINGLE_SHOT_SHARE = 0.6
_MAP_CHUNK_SHARE = 0.5


def _estimate_tokens(text: str): return len(text.strip()) // 4

def summarize(text:str, style:str, instructions: str|None, settings: Settings):
    llm = bedrock_llm(settings)
    hint = _STYLE.get(style, _STYLE["bullets"])
    extra = f"\nAdditional instructions:{instructions}" if instructions else ""
    budget = int(context_window(settings) * _SINGLE_SHOT_SHARE)

    if _estimate_tokens(text) <= budget:
        prompt = ChatPromptTemplate.from_messages([
            ("system", "You summarize audio transcripts faithfully. Never invent facts."),
            ("human", "{hint}{extra}\n\nTranscript:\n{text}"),
        ])
        out = (prompt | llm).invoke({"hint": hint, "extra": extra, "text": text})
        return out.text, "single_shot"
    return _map_reduce(text, hint, extra, llm, settings), "map_reduce"

def _map_reduce(text: str, hint: str, extra:str, llm, settings: Settings):
    splitter = RecursiveCharacterTextSplitter(
        chunk_size=int(context_window(settings) * _MAP_CHUNK_SHARE) * 4,  # ~4 chars per token
        chunk_overlap=settings.chunk_overlap_chars,
    )
    chunks = splitter.split_text(text)
    
    map_chain = ChatPromptTemplate.from_messages([
        ("system", "Summarize this transcript chunk faithfully in a few sentences."),
        ("human", "{chunk}"),
    ]) | llm
    
    partials = [o.text for o in map_chain.batch([{"chunk": c} for c in chunks], config={"max_concurrency": 4})]
    # Context compression for the reduce step: if the partial summaries together still
    # exceed the budget, summarize them again until they fit.
    budget = int(context_window(settings) * _SINGLE_SHOT_SHARE)
    for _ in range(5):
        joined = "\n\n".join(f"- {p}" for p in partials)
        if _estimate_tokens(joined) <= budget:
            break
        partials = [o.text for o in map_chain.batch(
            [{"chunk": c} for c in splitter.split_text(joined)], config={"max_concurrency": 4})]
    reduce_chain = ChatPromptTemplate.from_messages([
        ("system", "Combine these partial summaries into one coherent result. Never invent facts."),
        ("human", "{hint}{extra}\n\nPartial summaries:\n{joined}"),
    ]) | llm
    
    joined = "\n\n".join(f"- {p}" for p in partials)
    return reduce_chain.invoke({"hint": hint, "extra": extra, "joined": joined}).text