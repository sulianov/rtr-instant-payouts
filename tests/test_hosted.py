from datetime import timedelta

import pytest
from fastapi.testclient import TestClient

from app.ratelimit import RateLimiter
from app.server import build_app


def test_rate_limit_counts_per_key_within_the_window(clock):
    limiter = RateLimiter(clock, limit=2, window=timedelta(minutes=1))
    assert limiter.allow("a") and limiter.allow("a")
    assert not limiter.allow("a")
    assert limiter.allow("b")  # another address has its own count
    clock.advance(seconds=60)
    assert limiter.allow("a")  # the window has moved on


def test_rate_limit_needs_a_positive_limit(clock):
    with pytest.raises(ValueError):
        RateLimiter(clock, limit=0, window=timedelta(minutes=1))


def test_hosted_app_limits_posts_per_address(monkeypatch):
    monkeypatch.setenv("POSTS_PER_MIN", "2")
    client = TestClient(build_app())
    assert client.get("/healthz").json() == {"ok": True}
    headers = {"Fly-Client-IP": "203.0.113.7"}
    for _ in range(2):
        assert client.post("/api/scenarios/happy-path/run", headers=headers).status_code == 200
    assert client.post("/api/scenarios/happy-path/run", headers=headers).status_code == 429
    # Reads are never limited, and another address still gets through.
    assert client.get("/api/summary", headers=headers).status_code == 200
    other = {"Fly-Client-IP": "203.0.113.8"}
    assert client.post("/api/scenarios/happy-path/run", headers=other).status_code == 200
