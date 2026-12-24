"""Throttle an agent's streamed tokens into ``agent:token`` events (live-action-hud plan D16; Task 31).

The agent runs in a worker thread and reports through its token sink (``BaseAgent.run(on_token=...)``,
Task 30): :meth:`TokenPump.sink` only puts what it hears into a thread-safe queue. The seat node
drains the pump on the event loop every few tens of milliseconds and writes the events it returns to
the LangGraph custom stream; the pump never touches the loop or the stream itself.

Per execution of a seat (one ``_run_station``):

* a text event goes out once 160 characters are waiting or 500 ms have passed since the last one,
  carrying everything waiting (500 ms, not plan D16's 100 ms: at 100 ms a real Claude answer used up
  the 40 events in about 4 s and the bubble froze on 以下省略; QA gate E F3, user decision
  2026-12-24);
* at most 40 events in all, the last slot kept for the ``final`` one: text beyond the cap is
  dropped and the final event says ``truncated`` (it then carries no text);
* a new attempt (a retry) drops whatever the failed attempt had not sent yet; the HUD clears on a
  new ``attempt`` number;
* a reset (a server-side fallback, Task 29) goes out at once as an event with ``reset: true`` and
  empty text: the HUD clears what it shows, and only the text after it makes up the answer. Past
  the cap the final event carries the reset instead, so the declined model's text never stays on
  screen (QA gate E F4);
* exactly one ``final`` event, with whatever was still waiting, once the seat has run (none when
  the agent never reached its LLM).

So, when nothing was truncated, the texts after the last reset (or new attempt) joined are the
agent's output.
"""

from __future__ import annotations

import queue
import time
from collections.abc import Callable

from agents.base_agent import TOKEN_ATTEMPT, TOKEN_RESET, TOKEN_TEXT

THROTTLE_S = 0.5
THROTTLE_CHARS = 160
MAX_EVENTS = 40


class TokenPump:
    def __init__(self, task_id: str, station: str, *, clock: Callable[[], float] = time.monotonic) -> None:
        self.task_id = task_id
        self.station = station
        self._clock = clock
        self._queue: queue.SimpleQueue = queue.SimpleQueue()
        self._attempt = 0
        self._seq = 0
        self._buffer = ""
        self._truncated = False
        self._reset_pending = False  # a reset that found no slot left: the final event carries it
        self._last_emit = clock()
        self._finished = False

    # -- the agent's thread -------------------------------------------------------------

    def sink(self, kind: str, value: object) -> None:
        """The agent's token sink: thread-safe, never blocks."""

        self._queue.put((kind, value))

    # -- the event loop -----------------------------------------------------------------

    def drain(self, *, final: bool = False) -> list[dict]:
        """The ``agent:token`` data to send now; ``final=True`` once the seat has run (then never again)."""

        if self._finished:
            return []
        events: list[dict] = []
        while True:
            try:
                kind, value = self._queue.get_nowait()
            except queue.Empty:
                break
            if kind == TOKEN_ATTEMPT:
                self._attempt = int(value)  # a retry: the failed attempt's unsent text is dropped
                self._buffer = ""
                self._truncated = False
                self._reset_pending = False
            elif kind == TOKEN_RESET:
                self._buffer = ""
                if self._room():
                    events.append(self._event("", reset=True))
                else:
                    self._reset_pending = True  # what follows has no slot either: truncated
                    self._truncated = True
            elif kind == TOKEN_TEXT:
                self._buffer += str(value)
        if final:
            self._finished = True
            if self._attempt:
                text = "" if self._truncated else self._buffer
                events.append(self._event(text, final=True, reset=self._reset_pending))
            return events
        if self._buffer and (len(self._buffer) >= THROTTLE_CHARS or self._clock() - self._last_emit >= THROTTLE_S):
            if self._room():
                events.append(self._event(self._buffer))
            else:
                self._truncated = True
            self._buffer = ""
        return events

    def _room(self) -> bool:
        """Is there a slot left for a non-final event (the last one is kept for ``final``)?"""

        return self._seq < MAX_EVENTS - 1

    def _event(self, text: str, *, final: bool = False, reset: bool = False) -> dict:
        self._seq += 1
        self._last_emit = self._clock()
        return {
            "task_id": self.task_id, "station": self.station, "attempt": self._attempt, "seq": self._seq,
            "text": text, "final": final, "truncated": self._truncated if final else False, "reset": reset,
        }
