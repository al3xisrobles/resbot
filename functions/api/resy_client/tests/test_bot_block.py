"""
Tests for Resy bot-block handling and the calendar cache.

Resy's bot protection answers an empty 5xx. Those must not be retried (retrying extends the
block), must turn on an attached block switch, and while the switch is on, requests must be
skipped without calling Resy. Calendar responses are cached briefly per request params.
"""
import pytest
import responses

from resy_client.api_access import ResyApiAccess, build_resy_client, clear_calendar_cache
from resy_client.errors import ResyBlockedError, ResyTransientError
from resy_client.http_client import ResyHttpClient
from resy_client.models import CalendarRequestParams, ResyConfig

CALENDAR_URL = "https://api.resy.com/4/venue/calendar"


class FakeSwitch:
    """In-memory stand-in for the Firestore-backed block switch."""

    def __init__(self, blocked=False):
        self.blocked = blocked
        self.recorded = []

    def is_blocked(self):
        return self.blocked

    def record_block(self, endpoint):
        self.recorded.append(endpoint)
        self.blocked = True


@pytest.fixture(autouse=True)
def _isolate(monkeypatch):
    monkeypatch.setattr("resy_client.http_client.time.sleep", lambda _s: None)
    clear_calendar_cache()
    yield
    clear_calendar_cache()


@pytest.fixture
def config():
    return ResyConfig(api_key="test_api_key", token="test_token", payment_method_id=1)


def _calendar_params(venue_id="1"):
    return CalendarRequestParams(
        venue_id=venue_id, num_seats=2, start_date="2026-12-08", end_date="2027-03-08"
    )


@responses.activate
def test_empty_500_raises_blocked_and_is_not_retried(config):
    responses.add(responses.GET, CALENDAR_URL, body="", status=500)
    client = ResyHttpClient.build(config)
    with pytest.raises(ResyBlockedError) as exc_info:
        client.get("/4/venue/calendar", params={"venue_id": "1"})
    assert len(responses.calls) == 1
    assert exc_info.value.status_code == 500
    # Still a transient error, so the watch poller and the API's 503 handling keep working
    assert isinstance(exc_info.value, ResyTransientError)


@responses.activate
def test_500_with_body_is_still_retried(config):
    responses.add(responses.GET, CALENDAR_URL, body="Internal Server Error", status=500)
    responses.add(responses.GET, CALENDAR_URL, json={"scheduled": []}, status=200)
    client = ResyHttpClient.build(config)
    assert client.get("/4/venue/calendar", params={"venue_id": "1"}).status_code == 200
    assert len(responses.calls) == 2


@responses.activate
def test_block_turns_switch_on_and_later_calls_skip_resy(config):
    responses.add(responses.GET, CALENDAR_URL, body="", status=500)
    switch = FakeSwitch()
    client = ResyHttpClient.build(config)
    client.block_switch = switch

    with pytest.raises(ResyBlockedError):
        client.get("/4/venue/calendar", params={"venue_id": "1"})
    assert switch.recorded == ["/4/venue/calendar"]

    with pytest.raises(ResyBlockedError):
        client.get("/4/venue/calendar", params={"venue_id": "1"})
    assert len(responses.calls) == 1  # second call never reached Resy


@responses.activate
def test_client_without_switch_always_calls_resy(config):
    """Snipes and the watch poller build clients without a switch: they always try."""
    responses.add(responses.GET, CALENDAR_URL, json={"scheduled": []}, status=200)
    access = build_resy_client(config)
    assert access.client.block_switch is None
    access.get_calendar(_calendar_params())
    assert len(responses.calls) == 1


@responses.activate
def test_calendar_is_cached_per_params(config):
    responses.add(responses.GET, CALENDAR_URL,
                  json={"scheduled": [{"date": "2026-12-09", "inventory": {"reservation": "available"}}]},
                  status=200)
    access = ResyApiAccess.build(config)

    first = access.get_calendar(_calendar_params("1"))
    second = access.get_calendar(_calendar_params("1"))
    assert len(responses.calls) == 1
    assert first.scheduled[0].date == second.scheduled[0].date == "2026-12-09"

    access.get_calendar(_calendar_params("2"))  # different venue: not cached
    assert len(responses.calls) == 2


@responses.activate
def test_failed_calendar_call_is_not_cached(config):
    responses.add(responses.GET, CALENDAR_URL, body="", status=500)
    responses.add(responses.GET, CALENDAR_URL, json={"scheduled": []}, status=200)
    access = ResyApiAccess.build(config)
    with pytest.raises(ResyBlockedError):
        access.get_calendar(_calendar_params())
    access.get_calendar(_calendar_params())
    assert len(responses.calls) == 2
