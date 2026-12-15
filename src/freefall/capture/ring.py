"""Thread-safe ring buffer of timestamped frames with async waiting."""
from __future__ import annotations

import asyncio
import threading
from collections import deque

from ..types import Frame


class FrameRing:
    def __init__(self, size: int = 8):
        self._frames: deque[Frame] = deque(maxlen=size)
        self._lock = threading.Lock()
        self._seq = 0
        self.last_changed_t: float | None = None
        self.last_grab_t: float | None = None  # newest grab, kept or not: the ring shows the screen as of then
        self._booster = None

    def set_booster(self, fn) -> None:
        """`fn(seconds)` makes the capturer grab faster for a while."""
        self._booster = fn

    def boost(self, seconds: float) -> None:
        """Ask for frames faster for `seconds`: the agent just acted and waits
        for the screen to react. A no-op without a local capturer."""
        if self._booster is not None:
            self._booster(seconds)

    async def fresh(self, t: float, timeout: float = 0.5) -> Frame | None:
        """The newest frame once the screen was grabbed at or after `t`.
        Without a local capturer (frames pushed from outside) there is no
        grab clock: the newest frame is returned at once."""
        import asyncio

        self.boost(timeout)
        if self._booster is not None:
            loop = asyncio.get_running_loop()
            end = loop.time() + timeout
            while (self.last_grab_t is None or self.last_grab_t < t) and loop.time() < end:
                await asyncio.sleep(0.01)
        return self.newest()

    def push(self, frame: Frame, *, seq: int | None = None) -> Frame:
        with self._lock:
            self._seq = self._seq + 1 if seq is None else seq
            frame.seq = self._seq
            self._frames.append(frame)
            if frame.changed:
                self.last_changed_t = frame.t
        return frame

    def latest(self, n: int = 1) -> list[Frame]:
        with self._lock:
            return list(self._frames)[-n:] if n > 0 else []

    def newest(self) -> Frame | None:
        with self._lock:
            return self._frames[-1] if self._frames else None

    @property
    def seq(self) -> int:
        return self._seq

    def changed_after(self, t: float) -> Frame | None:
        """First kept frame marked changed with capture time > t."""
        with self._lock:
            for f in self._frames:
                if f.changed and f.t > t:
                    return f
        return None

    async def wait_for(self, predicate, timeout: float, poll: float = 0.015) -> Frame | None:
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        while True:
            with self._lock:
                for f in self._frames:
                    if predicate(f):
                        return f
            remaining = deadline - loop.time()
            if remaining <= 0:
                return None
            await asyncio.sleep(min(poll, remaining))

    async def wait_first(self, timeout: float = 5.0) -> Frame | None:
        return await self.wait_for(lambda f: True, timeout)

    async def wait_change_after(self, t: float, timeout: float) -> Frame | None:
        return await self.wait_for(lambda f: f.changed and f.t > t, timeout)
