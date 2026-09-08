from __future__ import annotations

import threading
import time
from decimal import Decimal
from typing import Literal


class TokenBucketRateLimiter:
    def __init__(self, requests_per_minute: float, burst: int, clock=time.monotonic):
        self.rate_per_second = requests_per_minute / 60
        self.capacity = float(burst)
        self._tokens = float(burst)
        self._updated_at = clock()
        self._clock = clock
        self._lock = threading.Lock()

    def allow(self) -> bool:
        with self._lock:
            now = self._clock()
            self._tokens = min(
                self.capacity,
                self._tokens + max(now - self._updated_at, 0) * self.rate_per_second,
            )
            self._updated_at = now
            if self._tokens < 1:
                return False
            self._tokens -= 1
            return True


class CircuitBreaker:
    def __init__(self, failure_threshold: int, recovery_seconds: float, clock=time.monotonic):
        self.failure_threshold = failure_threshold
        self.recovery_seconds = recovery_seconds
        self._clock = clock
        self._failures = 0
        self._opened_at: float | None = None
        self._half_open_in_flight = False
        self._lock = threading.Lock()

    def allow(self) -> bool:
        with self._lock:
            if self._opened_at is None:
                return True
            if self._clock() - self._opened_at < self.recovery_seconds:
                return False
            if self._half_open_in_flight:
                return False
            self._half_open_in_flight = True
            return True

    def success(self) -> None:
        with self._lock:
            self._failures = 0
            self._opened_at = None
            self._half_open_in_flight = False

    def failure(self) -> None:
        with self._lock:
            self._half_open_in_flight = False
            self._failures += 1
            if self._failures >= self.failure_threshold:
                self._opened_at = self._clock()

    def cancel_probe(self) -> None:
        with self._lock:
            self._half_open_in_flight = False

    def state(self) -> Literal["closed", "open", "half_open"]:
        with self._lock:
            if self._opened_at is None:
                return "closed"
            if self._clock() - self._opened_at >= self.recovery_seconds:
                return "half_open"
            return "open"


class RequestBudget:
    def __init__(
        self,
        *,
        window_seconds: float,
        max_requests: int,
        max_cost: Decimal,
        reservation: Decimal,
        clock=time.monotonic,
    ):
        self._window_seconds = window_seconds
        self._max_requests = max_requests
        self._max_cost = max_cost
        self._reservation = reservation
        self._clock = clock
        self._window_started_at = clock()
        self._requests = 0
        self._spent = Decimal("0")
        self._reserved = Decimal("0")
        self._alerted = False
        self._lock = threading.Lock()

    def reserve(self) -> bool:
        with self._lock:
            self._reset_if_needed()
            if self._requests + 1 > self._max_requests:
                return False
            if self._spent + self._reserved + self._reservation > self._max_cost:
                return False
            self._requests += 1
            self._reserved += self._reservation
            return True

    def settle(self, actual_cost: Decimal | None) -> tuple[Decimal, bool]:
        with self._lock:
            self._reset_if_needed()
            self._reserved = max(self._reserved - self._reservation, Decimal("0"))
            self._spent += actual_cost if actual_cost is not None else self._reservation
            return self._spent / self._max_cost, not self._alerted

    def mark_alerted(self) -> None:
        with self._lock:
            self._alerted = True

    def snapshot(self) -> dict[str, int | float]:
        with self._lock:
            self._reset_if_needed()
            return {
                "window_seconds": self._window_seconds,
                "requests": self._requests,
                "max_requests": self._max_requests,
                "spent_usd": float(self._spent),
                "reserved_usd": float(self._reserved),
                "max_cost_usd": float(self._max_cost),
            }

    def _reset_if_needed(self) -> None:
        now = self._clock()
        if now - self._window_started_at >= self._window_seconds:
            self._window_started_at = now
            self._requests = 0
            self._spent = Decimal("0")
            self._reserved = Decimal("0")
            self._alerted = False
