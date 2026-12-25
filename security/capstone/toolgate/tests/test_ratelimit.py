from __future__ import annotations

from app.ratelimit import TokenBucketLimiter


class FakeClock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


def test_token_bucket_allows_burst_then_limits_with_retry_after():
    clock = FakeClock()
    limiter = TokenBucketLimiter(per_minute=60, burst=3, clock=clock)
    decisions = [limiter.consume("agent-a") for _ in range(5)]

    assert [d.allowed for d in decisions] == [True, True, True, False, False]
    blocked = decisions[-1]
    assert blocked.remaining == 0
    assert blocked.retry_after >= 1

    clock.now += 1.0
    # 60 rpm = 1 token per second; after one second exactly one token is back.
    assert limiter.consume("agent-a").allowed is True
    assert limiter.consume("agent-a").allowed is False


def test_token_bucket_is_isolated_per_identity():
    limiter = TokenBucketLimiter(per_minute=60, burst=1)
    assert limiter.consume("agent-a").allowed is True
    assert limiter.consume("agent-a").allowed is False
    assert limiter.consume("agent-b").allowed is True


def test_zero_rate_disables_limiting():
    limiter = TokenBucketLimiter(per_minute=0, burst=1)
    assert all(limiter.consume("agent-a").allowed for _ in range(100))
