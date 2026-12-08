"""Tests for mapping Resy failures to API responses: never a 500."""
import requests

from api.response_schemas import resy_error_response
from api.resy_client.errors import (
    RateLimitError,
    ResyApiError,
    ResyBlockedError,
    ResySessionExpiredError,
    ResyTransientError,
)


def test_blocked_is_503_unavailable():
    body, status = resy_error_response(ResyBlockedError("blocked", 500, "", "/4/venue/calendar"), "test")
    assert status == 503
    assert body["code"] == "RESY_UNAVAILABLE"
    assert "Resy" in body["error"]


def test_transient_and_connection_errors_are_503():
    assert resy_error_response(ResyTransientError("x", 502, "bad gateway"), "t")[1] == 503
    assert resy_error_response(requests.exceptions.ConnectionError("down"), "t")[1] == 503
    assert resy_error_response(requests.exceptions.ReadTimeout("slow"), "t")[1] == 503


def test_rate_limit_is_429():
    body, status = resy_error_response(RateLimitError("slow down", retry_after=2), "t")
    assert status == 429
    assert body["code"] == "RESY_RATE_LIMITED"


def test_session_expired_is_419():
    assert resy_error_response(ResySessionExpiredError("expired", 419), "t")[1] == 419


def test_not_found_is_404():
    assert resy_error_response(ResyApiError("nope", 404), "t")[1] == 404


def test_unexpected_resy_status_is_never_500():
    assert resy_error_response(ResyApiError("odd", 418), "t")[1] == 503
