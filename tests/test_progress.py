"""Stage-33 tests: the in-process progress hub and its SSE stream.

The hub is plain in-memory state plus asyncio queues — no app, no DB.
Unit tests build their own ProgressHub instances; the collector integration
lives in test_collect.py.
"""
from __future__ import annotations

import asyncio
import json

import pytest

from app.services import progress as prog


@pytest.fixture
def hub():
    h = prog.ProgressHub()
    yield h
    h.reset()


def _drain(queue) -> list[dict]:
    events = []
    while not queue.empty():
        events.append(queue.get_nowait())
    return events


async def test_begin_step_done_flow(hub):
    """begin → phase → source_done×N → done: snapshot and fan-out agree."""
    queue = await hub.subscribe()
    pid = hub.begin("scheduled", "2026-12-24", True, 2)
    snap = hub.snapshot()
    assert snap["type"] == "state"
    assert snap["active"] is True
    assert snap["pass_id"] == pid
    assert snap["label"] == "scheduled"
    assert snap["total"] == 2 and snap["step"] == 0
    assert snap["current"] is None
    assert snap["done"] == []

    hub.step(pid, "sportsru")
    hub.source_done(pid, "sportsru", 1240, warnings=1)
    hub.source_done(pid, "espn", 900)
    snap = hub.snapshot()
    assert snap["step"] == 2
    # source_done advances the counter but leaves ``current`` until the next
    # phase (the UI clears its own copy on source_done)
    assert snap["current"] == "sportsru"
    # ...while ``done`` accumulates so a mid-pass reconnect repaints the tiles
    assert snap["done"] == ["sportsru", "espn"]

    hub.finish(pid, summary={"games_written": 3})
    assert hub.snapshot()["active"] is False

    events = _drain(queue)
    assert [e["type"] for e in events] == [
        "begin", "phase", "source_done", "source_done", "done",
    ]
    assert events[1]["current"] == "sportsru"
    assert events[2]["ms"] == 1240 and events[2]["warnings"] == 1
    assert events[2]["step"] == 1 and events[2]["total"] == 2
    assert events[-1]["label"] == "scheduled"
    assert events[-1]["summary"] == {"games_written": 3}
    assert events[-1]["error"] is None


async def test_finish_error_releases_slot(hub):
    queue = await hub.subscribe()
    pid = hub.begin("manual", "2026-12-24", False, 1)
    hub.finish(pid, error="boom")
    assert hub.snapshot()["active"] is False
    events = _drain(queue)
    assert events[-1]["type"] == "error"
    assert events[-1]["error"] == "boom"
    assert events[-1]["label"] == "manual"


async def test_newest_pass_owns_display(hub):
    """An overlapping second pass takes the display slot; the first pass's
    events still fan out but no longer move the snapshot."""
    queue = await hub.subscribe()
    p1 = hub.begin("live", "2026-12-24", False, 2)
    p2 = hub.begin("scheduled", "2026-12-24", True, 3)
    hub.source_done(p1, "espn", 100)  # stale pass: must not advance p2's step
    snap = hub.snapshot()
    assert snap["pass_id"] == p2
    assert snap["step"] == 0
    hub.finish(p1)  # stale done: the display pass stays active
    assert hub.snapshot()["active"] is True
    hub.finish(p2, summary={})
    assert hub.snapshot()["active"] is False
    types = [e["type"] for e in _drain(queue)]
    assert types == ["begin", "begin", "source_done", "done", "done"]


async def test_parallel_provider_steps_stay_consistent(hub):
    """Stage 35: providers run concurrently — several phase events land
    before the first source_done; the step counter still advances once per
    finished source and the snapshot stays coherent for a mid-pass viewer."""
    queue = await hub.subscribe()
    pid = hub.begin("scheduled", "2026-12-24", False, 3)

    async def run(name: str, delay: float) -> None:
        hub.step(pid, name)  # the collector coroutine's opening move
        await asyncio.sleep(delay)
        hub.source_done(pid, name, int(delay * 1000))

    # completion order deliberately differs from start order
    await asyncio.gather(run("sportsru", 0.05), run("championat", 0.01),
                         run("espn", 0.03))

    snap = hub.snapshot()
    assert snap["active"] is True
    assert snap["step"] == 3 and snap["total"] == 3
    assert snap["done"] == ["championat", "espn", "sportsru"]  # completion order
    assert snap["current"] == "espn"  # the last provider to *start* owns current

    events = _drain(queue)
    assert [e["type"] for e in events] == [
        "begin", "phase", "phase", "phase",
        "source_done", "source_done", "source_done",
    ]
    assert [e["name"] for e in events if e["type"] == "source_done"] == [
        "championat", "espn", "sportsru",
    ]
    assert events[-1]["step"] == 3 and events[-1]["total"] == 3


async def test_sse_frames_and_ping(hub):
    """The stream opens with a state snapshot, then live events; an idle
    gap emits a ping comment frame."""
    stream = hub.sse(ping_s=0.05)
    first = await stream.__anext__()
    assert first.startswith("event: state\n")
    payload = json.loads(first.split("data: ", 1)[1])
    # the snapshot is self-describing: the UI switches on ev.type
    assert payload["type"] == "state"
    assert payload["active"] is False
    assert payload["recent"] == []

    pid = hub.begin("manual", "2026-12-24", False, 1)
    second = await stream.__anext__()
    assert second.startswith("event: begin\n")
    assert json.loads(second.split("data: ", 1)[1])["pass_id"] == pid

    third = await stream.__anext__()  # idle → keep-alive comment
    assert third == ": ping\n\n"
    await stream.aclose()


async def test_reconnect_replays_state(hub):
    """A subscriber that joins mid-pass gets the current state, not history."""
    pid = hub.begin("live", "2026-12-24", False, 4)
    hub.step(pid, "espn")
    hub.source_done(pid, "espn", 500)

    stream = hub.sse(ping_s=0.05)
    first = json.loads((await stream.__anext__()).split("data: ", 1)[1])
    assert first["type"] == "state"
    assert first["active"] is True
    assert first["pass_id"] == pid
    assert first["step"] == 1 and first["current"] == "espn"
    assert first["done"] == ["espn"]  # tile state survives the reconnect
    assert [e["type"] for e in first["recent"]] == ["begin", "phase", "source_done"]
    await stream.aclose()


async def test_overflow_drops_oldest(hub):
    """A stalled subscriber keeps the freshest events, not the oldest."""
    queue = await hub.subscribe()
    total = prog._QUEUE_MAX + 5
    for i in range(total):
        hub.note("p1", f"warn {i}")
    assert queue.qsize() == prog._QUEUE_MAX
    events = _drain(queue)
    assert events[0]["text"] == "warn 5"
    assert events[-1]["text"] == f"warn {total - 1}"


async def test_unsubscribe_stops_fanout(hub):
    queue = await hub.subscribe()
    hub.unsubscribe(queue)
    hub.begin("manual", "2026-12-24", False, 1)
    assert queue.empty()
    # the snapshot tail still records it for late joiners
    assert hub.snapshot()["recent"][0]["type"] == "begin"