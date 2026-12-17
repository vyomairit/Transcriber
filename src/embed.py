from langchain_aws import BedrockEmbeddings
from langchain_core.documents import Document
from langchain_core.vectorstores import InMemoryVectorStore

from .config import Settings
from .llm import aws_client_kwargs
from .schemas import Segment

def bedrock_embeddings(settings: Settings) -> BedrockEmbeddings:
    return BedrockEmbeddings(
        model_id=settings.embed_model,
        dimensions=settings.embed_dimensions,
        normalize=True,
        **aws_client_kwargs(settings),
    )

def build_index(segments: list[Segment], settings: Settings) -> InMemoryVectorStore:
    """Embed the transcript chunks into an in-memory store (nothing touches disk)."""
    return InMemoryVectorStore.from_documents(_segment_chunks(segments, settings), bedrock_embeddings(settings))

def _segment_chunks(segments: list[Segment], settings: Settings) -> list[Document]:
    docs: list[Document] = []
    buf: list[Segment] = []
    buf_len = 0
    for seg in segments:
        buf.append(seg)
        buf_len += len(seg.text)
        if buf_len >= settings.chunk_target_chars:
            docs.append(_flush(buf))
            buf, buf_len = _overlap_tail(buf, settings.chunk_overlap_chars)
    if buf:
        docs.append(_flush(buf))
    return docs

def _flush(buf: list[Segment]) -> Document:
    return Document(
        page_content=" ".join(s.text for s in buf),
        metadata={"start": buf[0].start, "end": buf[-1].end},
    )
 
def _overlap_tail(buf: list[Segment], overlap_chars: int) -> tuple[list[Segment], int]:
    tail: list[Segment] = []
    total = 0
    for seg in reversed(buf):
        tail.insert(0, seg)
        total += len(seg.text)
        if total >= overlap_chars:
            break
    return tail, total
