"""Per-job vector indexes that live only in this process's memory."""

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
    last_access: float
    
class SessionIndexStore:
    """In-memory vector indexes for each job, keyed by job_id."""
    def __init__(self, settings: Settings):
        self._settings = settings
        self._lock = threading.Lock()
        self._entried: dict[str, _Entry] = {}
        
        #one lock per job 
        self._build_locks: dict[str, threading.Lock] = {}
        
    def build(self, job_id: str, segments) -> InMemoryVectorStore:
        with self._job_locks(job_id):
            return self._build_locked(job_id, segments)
        
    def get_or_build(self, job) -> InMemoryVectorStore:
        self._evict_idle()
        with self._job_locks(job.job_id):
            with self._lock:
                entry = self._entried.get(job.job_id)
                if entry:
                    entry.last_access = time.monotonic()
                    return entry.store
            logger.info("Building vector index for job %s", job.job_id)
            return self._build_locked(job.job_id, job.segments)
        
    def drop(self, job_id: str):
        with self._lock:
            self._build_locks.pop(job_id, None)
            return self._entried.pop(job_id, None) is not None
        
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
