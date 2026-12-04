"""Horloge injectable : système en production, simulée pour les scénarios et tests.
Toutes les dates sont en UTC (ISO 8601)."""
from __future__ import annotations

import datetime as _dt
import threading


class Clock:
    def now(self) -> _dt.datetime:
        return _dt.datetime.now(_dt.timezone.utc)

    def now_iso(self) -> str:
        return self.now().isoformat(timespec="microseconds")

    def today(self) -> str:
        return self.now().date().isoformat()


class SystemClock(Clock):
    pass


class SimulatedClock(Clock):
    """Horloge contrôlée (scénarios de simulation, tests de plafond quotidien)."""

    def __init__(self, start: _dt.datetime | None = None):
        self._now = start or _dt.datetime(2026, 1, 1, 9, 0, tzinfo=_dt.timezone.utc)
        self._lock = threading.Lock()

    def now(self) -> _dt.datetime:
        with self._lock:
            # avance d'une microseconde à chaque lecture pour garder un ordre strict
            self._now += _dt.timedelta(microseconds=1)
            return self._now

    def advance(self, days: int = 0, hours: int = 0, minutes: int = 0) -> None:
        with self._lock:
            self._now += _dt.timedelta(days=days, hours=hours, minutes=minutes)
