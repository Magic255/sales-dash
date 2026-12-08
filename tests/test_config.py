from app.config import resolve_rate_limit_storage_uri


def test_rate_limit_storage_uri_resolves_environment_alias(monkeypatch):
    monkeypatch.setenv("RATELIMIT_STORAGE_URI", "$SALES_DASH_REDIS_URL")
    monkeypatch.setenv("SALES_DASH_REDIS_URL", "rediss://redis.example.test:6379")

    assert resolve_rate_limit_storage_uri() == "rediss://redis.example.test:6379"


def test_rate_limit_storage_uri_preserves_direct_value(monkeypatch):
    monkeypatch.setenv("RATELIMIT_STORAGE_URI", "redis://localhost:6379")
    monkeypatch.setenv("SALES_DASH_REDIS_URL", "rediss://unused.example.test:6379")

    assert resolve_rate_limit_storage_uri() == "redis://localhost:6379"


def test_rate_limit_storage_uri_uses_safe_default_for_missing_alias(monkeypatch):
    monkeypatch.setenv("RATELIMIT_STORAGE_URI", "$MISSING_REDIS_URL")
    monkeypatch.delenv("MISSING_REDIS_URL", raising=False)

    assert resolve_rate_limit_storage_uri() == "memory://"
