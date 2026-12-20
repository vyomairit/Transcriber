"""Write application and uvicorn logs to one file per day: <log_dir>/YYYY-MM-DD.log."""

import logging
import os
import threading
from datetime import date

_FORMAT = "%(asctime)s %(levelname)-8s %(name)s [%(process)d] %(message)s"


class DailyFileHandler(logging.FileHandler):
    """A FileHandler that switches to a new dated file when the day changes."""

    def __init__(self, log_dir: str, encoding: str = "utf-8"):
        self._log_dir = log_dir
        self._day = date.today()
        self._switch_lock = threading.Lock()
        os.makedirs(log_dir, exist_ok=True)
        super().__init__(self._path_for(self._day), encoding=encoding, delay=True)

    def _path_for(self, day: date) -> str:
        return os.path.join(self._log_dir, f"{day.isoformat()}.log")

    def emit(self, record: logging.LogRecord) -> None:
        today = date.today()
        if today != self._day:
            with self._switch_lock:
                if today != self._day:
                    self.close()
                    self._day = today
                    self.baseFilename = os.path.abspath(self._path_for(today))
        super().emit(record)


def setup_logging(log_dir: str = "logs", level: str = "INFO") -> None:
    """Attach the daily file handler to the root logger and uvicorn's loggers. Safe to call twice."""
    root = logging.getLogger()
    if any(isinstance(h, DailyFileHandler) for h in root.handlers):
        return

    handler = DailyFileHandler(log_dir)
    handler.setFormatter(logging.Formatter(_FORMAT))

    root.setLevel(level.upper())
    root.addHandler(handler)
    if not any(isinstance(h, logging.StreamHandler) and not isinstance(h, logging.FileHandler)
               for h in root.handlers):
        console = logging.StreamHandler()
        console.setFormatter(logging.Formatter(_FORMAT))
        root.addHandler(console)

    # uvicorn's loggers don't propagate to root, so give them the file handler directly.
    for name in ("uvicorn", "uvicorn.access"):
        lg = logging.getLogger(name)
        if not lg.propagate:
            lg.addHandler(handler)
