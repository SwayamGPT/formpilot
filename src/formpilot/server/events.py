"""In-process publish/subscribe for the live UI (delivered to browsers as Server-Sent Events)."""

from __future__ import annotations

import itertools
import queue
import threading
import time
from typing import Any


class EventBus:
    def __init__(self, keep: int = 300) -> None:
        self._lock = threading.Lock()
        self._subscribers: list[queue.Queue[dict[str, Any]]] = []
        self._ids = itertools.count(1)
        self._recent: list[dict[str, Any]] = []
        self._keep = keep

    def publish(self, event: dict[str, Any]) -> None:
        with self._lock:
            event = {"id": next(self._ids), "at": time.time(), **event}
            self._recent = [*self._recent[-(self._keep - 1):], event]
            for q in self._subscribers:
                q.put(event)

    def subscribe(self) -> queue.Queue[dict[str, Any]]:
        q: queue.Queue[dict[str, Any]] = queue.Queue()
        with self._lock:
            self._subscribers.append(q)
        return q

    def unsubscribe(self, q: queue.Queue[dict[str, Any]]) -> None:
        with self._lock:
            if q in self._subscribers:
                self._subscribers.remove(q)

    def recent(self) -> list[dict[str, Any]]:
        with self._lock:
            return list(self._recent)
