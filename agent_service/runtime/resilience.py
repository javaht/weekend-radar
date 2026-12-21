from __future__ import annotations

import os
import threading
import time
from typing import Any, Literal, Optional

BreakerState = Literal["closed", "open", "half_open"]


class TokenBucketRateLimiter:
    """Thread-safe per-key token bucket rate limiter."""

    def __init__(
        self,
        *,
        capacity: float = 20.0,
        refill_per_sec: float = 1.0,
        name: str = "default",
    ) -> None:
        self.name = name
        self.capacity = max(1.0, float(capacity))
        self.refill_per_sec = max(0.01, float(refill_per_sec))
        self._lock = threading.Lock()
        self._buckets: dict[str, tuple[float, float]] = {}
        self.allowed_count = 0
        self.rejected_count = 0

    def allow(self, key: str, cost: float = 1.0) -> tuple[bool, float]:
        """Consume `cost` tokens for `key`. Returns (allowed, retry_after_seconds)."""
        norm_key = (key or "default").strip() or "default"
        need = max(0.0, float(cost))
        now = time.monotonic()

        with self._lock:
            tokens, last_ts = self._buckets.get(norm_key, (self.capacity, now))
            elapsed = max(0.0, now - last_ts)
            tokens = min(self.capacity, tokens + elapsed * self.refill_per_sec)

            if tokens >= need:
                self._buckets[norm_key] = (tokens - need, now)
                self.allowed_count += 1
                return True, 0.0

            self._buckets[norm_key] = (tokens, now)
            self.rejected_count += 1
            deficit = max(0.0, need - tokens)
            retry_after = max(0.1, deficit / self.refill_per_sec)
            return False, round(retry_after, 2)

    def stats(self) -> dict[str, Any]:
        with self._lock:
            return {
                "name": self.name,
                "capacity": self.capacity,
                "refill_per_sec": round(self.refill_per_sec, 4),
                "active_keys": len(self._buckets),
                "allowed_count": self.allowed_count,
                "rejected_count": self.rejected_count,
            }

    def reset(self) -> None:
        with self._lock:
            self._buckets.clear()
            self.allowed_count = 0
            self.rejected_count = 0


class CircuitBreaker:
    """Thread-safe three-state circuit breaker (closed -> open -> half_open)."""

    def __init__(
        self,
        name: str,
        *,
        failure_threshold: int = 5,
        recovery_timeout: float = 30.0,
        half_open_max_calls: int = 1,
    ) -> None:
        self.name = name
        self.failure_threshold = max(1, int(failure_threshold))
        self.recovery_timeout = max(0.05, float(recovery_timeout))
        self.half_open_max_calls = max(1, int(half_open_max_calls))
        self._lock = threading.Lock()
        self._state: BreakerState = "closed"
        self._failure_count = 0
        self._opened_at: float = 0.0
        self._half_open_calls = 0
        self.trip_count = 0
        self.rejected_count = 0
        self.success_count = 0
        self.total_failures = 0

    @property
    def state(self) -> BreakerState:
        with self._lock:
            if (
                self._state == "open"
                and (time.monotonic() - self._opened_at) >= self.recovery_timeout
            ):
                return "half_open"
            return self._state

    def allow_request(self) -> bool:
        with self._lock:
            if self._state == "closed":
                return True
            if self._state == "open":
                if (time.monotonic() - self._opened_at) >= self.recovery_timeout:
                    self._state = "half_open"
                    self._half_open_calls = 1
                    return True
                self.rejected_count += 1
                return False
            # half_open
            if self._half_open_calls < self.half_open_max_calls:
                self._half_open_calls += 1
                return True
            self.rejected_count += 1
            return False

    def record_success(self) -> None:
        with self._lock:
            self.success_count += 1
            self._failure_count = 0
            if self._state == "half_open":
                self._state = "closed"
                self._half_open_calls = 0
                self._opened_at = 0.0

    def record_failure(self) -> None:
        with self._lock:
            self.total_failures += 1
            if self._state == "half_open":
                self._state = "open"
                self._opened_at = time.monotonic()
                self._half_open_calls = 0
                self.trip_count += 1
                return
            self._failure_count += 1
            if self._failure_count >= self.failure_threshold and self._state == "closed":
                self._state = "open"
                self._opened_at = time.monotonic()
                self._half_open_calls = 0
                self.trip_count += 1

    def stats(self) -> dict[str, Any]:
        with self._lock:
            effective: BreakerState = self._state
            if (
                self._state == "open"
                and (time.monotonic() - self._opened_at) >= self.recovery_timeout
            ):
                effective = "half_open"
            return {
                "name": self.name,
                "state": effective,
                "failure_count": self._failure_count,
                "failure_threshold": self.failure_threshold,
                "recovery_timeout": self.recovery_timeout,
                "trip_count": self.trip_count,
                "rejected_count": self.rejected_count,
                "success_count": self.success_count,
                "total_failures": self.total_failures,
            }

    def reset(self) -> None:
        with self._lock:
            self._state = "closed"
            self._failure_count = 0
            self._opened_at = 0.0
            self._half_open_calls = 0
            self.trip_count = 0
            self.rejected_count = 0
            self.success_count = 0
            self.total_failures = 0


def _env_float(name: str, default: float) -> float:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        return float(raw)
    except ValueError:
        return default


class ResilienceRegistry:
    """Central registry for per-dependency circuit breakers and API rate limiters."""

    def __init__(
        self,
        *,
        rate_limit_per_min: Optional[float] = None,
        rate_limit_burst: Optional[float] = None,
        failure_threshold: int = 5,
        recovery_timeout: float = 30.0,
    ) -> None:
        per_min = (
            float(rate_limit_per_min)
            if rate_limit_per_min is not None
            else _env_float("AGENT_RATE_LIMIT_PER_MIN", 60.0)
        )
        burst = (
            float(rate_limit_burst)
            if rate_limit_burst is not None
            else _env_float("AGENT_RATE_LIMIT_BURST", 20.0)
        )
        self.chat_limiter = TokenBucketRateLimiter(
            capacity=max(1.0, burst),
            refill_per_sec=max(0.05, per_min / 60.0),
            name="chat_api",
        )
        # Breakers for dependencies that actually pass one in: the radar HTTP API,
        # embedding and rerank calls. The LLM gateway is NOT among them — create_chat_model
        # returns a plain ChatOpenAI with no breaker hook, so registering one here would
        # show a permanently-closed breaker in /health and imply protection that does not
        # exist. Add it back only together with wiring in config.create_chat_model.
        self._breakers: dict[str, CircuitBreaker] = {
            dep: CircuitBreaker(
                dep,
                failure_threshold=failure_threshold,
                recovery_timeout=recovery_timeout,
            )
            for dep in ("radar_api", "embedding_api", "rerank_api")
        }
        self._lock = threading.Lock()

    def get_breaker(self, name: str) -> CircuitBreaker:
        with self._lock:
            if name not in self._breakers:
                self._breakers[name] = CircuitBreaker(name)
            return self._breakers[name]

    def check_chat_rate_limit(self, key: str) -> tuple[bool, float]:
        return self.chat_limiter.allow(key, cost=1.0)

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            breakers = {k: v.stats() for k, v in self._breakers.items()}
        return {
            "rate_limiters": {"chat_api": self.chat_limiter.stats()},
            "circuit_breakers": breakers,
        }

    def reset(self) -> None:
        self.chat_limiter.reset()
        with self._lock:
            for br in self._breakers.values():
                br.reset()
