from app.ratelimit import RateLimiter


class FakeClock:
    def __init__(self) -> None:
        self.now = 100.0

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


def test_burst_then_refill():
    clock = FakeClock()
    limiter = RateLimiter(2, clock=clock)
    assert limiter.allow("k") == (True, 0.0)
    assert limiter.allow("k") == (True, 0.0)
    allowed, retry_after = limiter.allow("k")
    assert allowed is False
    assert round(retry_after, 3) == 30.0
    clock.advance(30.0)
    assert limiter.allow("k")[0] is True


def test_buckets_are_per_key():
    clock = FakeClock()
    limiter = RateLimiter(1, clock=clock)
    assert limiter.allow("a")[0] is True
    assert limiter.allow("a")[0] is False
    assert limiter.allow("b")[0] is True


def test_partial_refill_reports_remaining_wait():
    clock = FakeClock()
    limiter = RateLimiter(1, clock=clock)
    assert limiter.allow("k")[0] is True
    clock.advance(30.0)
    allowed, retry_after = limiter.allow("k")
    assert allowed is False
    assert round(retry_after, 3) == 30.0
