"""Per-job vector indexes that live only in this process's memory.

Nothing is written to disk. An index is dropped when:
  - the client clears it (DELETE /jobs/{id}/index: removing the job, closing the tab),
  - it sits unused for `index_idle_minutes` (covers clients that vanish without clearing),
  - the server process stops.
A dropped index is rebuilt from the job's stored segments the next time someone asks
about that job, so clearing never breaks Q&A; it only costs a re-embed.
"""
import logging
import threading
import time
from dataclasses import dataclass

from langchain_core.vectorstores import InMemoryVectorStore

from .config import Settings
from .embed import build_index

logger = logging.getLogger(__name__)


@dataclass
class _Entry:
    store: InMemoryVectorStore
    last_used: float


class SessionIndexStore:
    def __init__(self, settings: Settings):
        self._settings = settings
        self._lock = threading.Lock()
        self._entries: dict[str, _Entry] = {}
        # One lock per job so a background build and a first question don't both embed it.
        self._build_locks: dict[str, threading.Lock] = {}

    def build(self, job_id: str, segments) -> InMemoryVectorStore:
        with self._job_lock(job_id):
            return self._build_locked(job_id, segments)

    def get_or_build(self, job) -> InMemoryVectorStore:
        self._evict_idle()
        with self._job_lock(job.job_id):
            with self._lock:
                entry = self._entries.get(job.job_id)
                if entry is not None:
                    entry.last_used = time.monotonic()
                    return entry.store
            logger.info("No in-memory index for job %s; building it", job.job_id)
            return self._build_locked(job.job_id, job.segments)

    def drop(self, job_id: str) -> bool:
        with self._lock:
            self._build_locks.pop(job_id, None)
            return self._entries.pop(job_id, None) is not None

    def clear(self):
        with self._lock:
            self._entries.clear()
            self._build_locks.clear()

    def __len__(self):
        with self._lock:
            return len(self._entries)

    def _build_locked(self, job_id: str, segments) -> InMemoryVectorStore:
        store = build_index(segments, self._settings)
        with self._lock:
            self._entries[job_id] = _Entry(store, time.monotonic())
        return store

    def _job_lock(self, job_id: str) -> threading.Lock:
        with self._lock:
            return self._build_locks.setdefault(job_id, threading.Lock())

    def _evict_idle(self):
        ttl = self._settings.index_idle_minutes * 60
        if ttl <= 0:
            return
        cutoff = time.monotonic() - ttl
        with self._lock:
            for job_id in [j for j, e in self._entries.items() if e.last_used < cutoff]:
                del self._entries[job_id]
                logger.info("Dropped idle in-memory index for job %s", job_id)
