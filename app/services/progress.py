"""Collection progress hub (stage 33).

The collector feeds this hub while a pass runs; the admin UI watches it
live over SSE (``GET /admin/collect/stream``). Scheduler passes and manual
triggers share the hub, so the console shows whatever *this* process is
collecting — the tracker is in-process memory only (single uvicorn worker).

Multiple passes may overlap (a manual trigger during a scheduler tick).
The hub keeps a set of active pass ids; the *newest* pass owns the display
state (step counter, current source), while every event still carries its
own ``pass_id`` so clients can ignore a stale pass. Late joiners get a
snapshot plus the recent event tail and replay it, so a reconnect repaints
without a gap.
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import time
import uuid
from collections import deque
from collections.abc import AsyncIterator
from typing import Any

#: how many recent events a fresh subscriber replays on connect
_TAIL = 20

#: per-subscriber queue depth; a stalled client drops its oldest events
_QUEUE_MAX = 128


def _sse(event: str, data: dict) -> str:
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


class ProgressHub:
    """Single-slot pass tracker + SSE fan-out."""

    def __init__(self) -> None:
        self._state: dict[str, Any] = {}
        self._active: set[str] = set()
        self._labels: dict[str, str] = {}
        self._subs: set[asyncio.Queue] = set()
        self.recent: deque[dict] = deque(maxlen=_TAIL)

    # -- snapshot ---------------------------------------------------------

    def snapshot(self) -> dict:
        """Current display state, whether anything is active, and the tail.

        Carries its own ``type`` so the SSE ``state`` frame is self-describing:
        the UI reducer switches on ``ev.type`` and must repaint the panel from
        a fresh snapshot alone (returning to the view mid-pass).
        """
        return {
            "type": "state",
            "active": bool(self._active),
            "recent": list(self.recent),
            **self._state,
        }

    # -- producer side (the collector calls these) -------------------------

    def begin(self, label: str, day: str, standings: bool, total: int) -> str:
        """Open a pass; the newest pass owns the display state."""
        pass_id = uuid.uuid4().hex[:12]
        self._active.add(pass_id)
        self._labels[pass_id] = label
        self._state = {
            "pass_id": pass_id, "label": label, "day": day,
            "standings": standings, "total": total, "step": 0,
            "current": None, "done": [],
            "started_ms": int(time.time() * 1000),
        }
        self._publish({"type": "begin", **self._state})
        return pass_id

    def step(self, pass_id: str, current: str | None) -> None:
        """A source (or the transfers step) is starting now."""
        if pass_id == self._state.get("pass_id"):
            self._state["current"] = current
        self._publish({"type": "phase", "pass_id": pass_id, "current": current})

    def source_done(self, pass_id: str, name: str, ms: int,
                    warnings: int = 0) -> None:
        """One source finished; advances the current pass's step counter."""
        current = pass_id == self._state.get("pass_id")
        if current:
            self._state["step"] = self._state.get("step", 0) + 1
            self._state.setdefault("done", []).append(name)
        self._publish({
            "type": "source_done", "pass_id": pass_id, "name": name,
            "ms": ms, "warnings": warnings,
            "step": self._state.get("step", 0) if current else None,
            "total": self._state.get("total", 0) if current else None,
        })

    def note(self, pass_id: str, text: str) -> None:
        """A warning worth showing while the pass runs."""
        self._publish({"type": "warning", "pass_id": pass_id, "text": text})

    def finish(self, pass_id: str | None, summary: dict | None = None,
               error: str | None = None) -> None:
        """Close a pass (or report a crash); frees the display slot."""
        kind = "error" if error is not None else "done"
        label = self._labels.pop(pass_id, None)
        self._active.discard(pass_id)
        self._publish({
            "type": kind, "pass_id": pass_id, "label": label,
            "summary": summary, "error": error,
        })

    def reset(self) -> None:
        """Drop all state and subscribers — tests only."""
        self._state = {}
        self._active.clear()
        self._labels.clear()
        self._subs.clear()
        self.recent.clear()

    # -- subscriber side (the SSE endpoint) ---------------------------------

    def _publish(self, event: dict) -> None:
        self.recent.append(event)
        for queue in list(self._subs):
            try:
                queue.put_nowait(event)
            except asyncio.QueueFull:
                # a stalled client keeps the freshest events, not the oldest
                with contextlib.suppress(asyncio.QueueEmpty):
                    queue.get_nowait()
                with contextlib.suppress(asyncio.QueueFull):
                    queue.put_nowait(event)

    async def subscribe(self) -> asyncio.Queue:
        queue: asyncio.Queue = asyncio.Queue(maxsize=_QUEUE_MAX)
        self._subs.add(queue)
        return queue

    def unsubscribe(self, queue: asyncio.Queue) -> None:
        self._subs.discard(queue)

    async def sse(self, ping_s: float = 15.0) -> AsyncIterator[str]:
        """SSE frames: a state snapshot, then live events until the client
        disconnects. Idle gaps emit ``: ping`` comments so proxies do not
        time the stream out. The stream outlives a single pass — the next
        scheduler pass shows up on the same connection."""
        queue = await self.subscribe()
        try:
            yield _sse("state", self.snapshot())
            while True:
                try:
                    event = await asyncio.wait_for(queue.get(), timeout=ping_s)
                except TimeoutError:
                    yield ": ping\n\n"
                    continue
                yield _sse(event["type"], event)
        finally:
            self.unsubscribe(queue)


#: the process-wide hub; collector and admin endpoints share it
progress = ProgressHub()