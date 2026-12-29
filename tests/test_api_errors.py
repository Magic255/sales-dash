from types import SimpleNamespace

from flask_limiter.errors import RateLimitExceeded
from werkzeug.wrappers import Response

from app import create_app


def test_rate_limit_errors_are_json_api_responses():
    application = create_app(
        {
            "TESTING": True,
            "SECRET_KEY": "api-error-test-secret",
            "SQLALCHEMY_DATABASE_URI": "sqlite://",
            "WTF_CSRF_ENABLED": False,
        }
    )

    @application.get("/_test/rate-limit")
    def trigger_rate_limit():
        raise RateLimitExceeded(
            SimpleNamespace(limit="test limit", error_message=None),
            response=Response(status=429, headers={"Retry-After": "120"}),
        )

    response = application.test_client().get("/_test/rate-limit")

    assert response.status_code == 429
    assert response.is_json
    assert "Too many verification requests" in response.json["error"]
    assert response.headers["Retry-After"] == "120"
