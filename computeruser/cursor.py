"""Lightweight, UI-only pointer interpolation and click/drag feedback.

The animation never injects input and is independent of the screenshot FPS.
"""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass
import math
import time


def _point(value):
    if isinstance(value, (list, tuple)) and len(value) == 2 and all(type(v) in (float, int) and math.isfinite(v) for v in value):
        return float(value[0]), float(value[1])
    return None


def _lerp(a, b, t):
    t = max(0.0, min(1.0, t))
    t = t * t * (3 - 2 * t)
    return a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t


@dataclass(frozen=True)
class CursorFrame:
    position: tuple[float, float] | None
    scale: float = 1.0
    ripple: float | None = None
    drag_origin: tuple[float, float] | None = None
    moving: bool = False


class CursorMotion:
    def __init__(self):
        self.reset()

    def reset(self):
        self.position = None
        self.target = None
        self.session = None
        self.sequence = None
        self.queue = deque(maxlen=6)
        self.current = None

    def observe(self, point, events=None, session=None, now=None):
        """Consume only new, recent agent input events, with legacy move fallback."""
        now = time.monotonic() if now is None else now
        target = _point(point)
        if target is None:
            self.reset()
            return
        if self.session is not None and session is not None and session != self.session:
            self.reset()
        if session is not None:
            self.session = session
        valid = [e for e in events or [] if isinstance(e, dict) and type(e.get('seq')) is int and e.get('kind') in ('move', 'click', 'drag') and _point(e.get('end')) is not None]
        if self.position is None:
            self.position = self.target = target
            self.sequence = max((e['seq'] for e in valid), default=0) if events is not None else None
            return
        fresh = []
        if events is not None and not valid and self.sequence is None:
            self.sequence = 0
        if valid:
            latest = max(e['seq'] for e in valid)
            if self.sequence is not None:
                fresh = [e for e in valid if e['seq'] > self.sequence and isinstance(e.get('at'), (float, int)) and 0 <= now - e['at'] <= 2.0]
            self.sequence = latest if self.sequence is None else max(self.sequence, latest)
        for item in fresh[-5:]:
            end = _point(item['end'])
            origin = _point(item.get('start')) or end
            self._enqueue((item['kind'], origin, end))
        if target != self.target and (not fresh or _point(fresh[-1]['end']) != target):
            self._enqueue(('move', target, target))
        self.target = target
        self.sample(now)

    def _enqueue(self, event):
        if event[0] == 'move' and self.queue and self.queue[-1][0] == 'move':
            self.queue.pop()
        self.queue.append(event)

    def sample(self, now=None):
        now = time.monotonic() if now is None else now
        if self.position is None:
            return CursorFrame(None)
        if self.current is None and self.queue:
            kind, origin, end = self.queue.popleft()
            start = self.position
            travel = min(.24, max(.10, math.dist(start, origin if kind == 'drag' else end) / 2800))
            self.current = (kind, start, origin, end, now, travel)
        if self.current is None:
            return CursorFrame(self.position)
        kind, start, origin, end, begun, travel = self.current
        elapsed = max(0., now - begun)
        scale, ripple, trail = 1., None, None
        if kind == 'drag':
            drag_time = min(.42, max(.20, math.dist(origin, end) / 1700))
            if elapsed < travel:
                position = _lerp(start, origin, elapsed / travel)
            else:
                position = _lerp(origin, end, (elapsed-travel) / drag_time)
                trail = origin
                scale = .87
            duration = travel + drag_time
        elif kind == 'click':
            position = _lerp(start, end, elapsed / travel)
            progress = (elapsed - travel) / .30
            if 0 <= progress <= 1:
                ripple = progress
                if progress < .24:
                    scale = 1 - .20 * math.sin(progress / .24 * math.pi / 2)
                else:
                    scale = 1 - .20 * math.exp(-7 * (progress - .24)) * math.cos(14 * (progress - .24))
            duration = travel + .30
        else:
            position = _lerp(start, end, elapsed / travel)
            duration = travel
        self.position = position
        if elapsed >= duration:
            self.position = end
            self.current = None
            return CursorFrame(end, moving=bool(self.queue))
        return CursorFrame(position, scale, ripple, trail, True)
