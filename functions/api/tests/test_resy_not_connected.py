"""
A user without a connected Resy account must never get a snipe scheduled, and a snipe that
runs for one (e.g. they disconnected after scheduling) must fail at once, not retry for 30s.
"""
from unittest.mock import MagicMock

from werkzeug.test import EnvironBuilder
from werkzeug.wrappers import Request

from api import schedule, snipe
from api.utils import ResyNotConnectedError


def _post(body: dict) -> Request:
    return Request(EnvironBuilder(method="POST", json=body).get_environ())


def _call(handler, req):
    """Call the handler under its Cloud Functions / Sentry decorators."""
    fn = handler
    while hasattr(fn, "__wrapped__"):
        fn = fn.__wrapped__
    return fn(req)


def _status(response) -> int:
    return response[1] if isinstance(response, tuple) else 200


class TestCreateSnipe:
    def test_rejected_without_resy(self, monkeypatch):
        monkeypatch.setattr(schedule, "has_resy_credentials", lambda _uid: False)
        create_watch = MagicMock()
        monkeypatch.setattr(schedule, "_create_watch", create_watch)
        response = _call(schedule.create_snipe, _post({"userId": "u1", "watchMode": True}))
        assert _status(response) == 400
        assert "Connect your Resy account" in str(response)
        create_watch.assert_not_called()

    def test_rejected_without_user(self, monkeypatch):
        monkeypatch.setattr(schedule, "has_resy_credentials", lambda _uid: True)
        assert _status(_call(schedule.create_snipe, _post({"watchMode": True}))) == 400

    def test_allowed_with_resy(self, monkeypatch):
        monkeypatch.setattr(schedule, "has_resy_credentials", lambda _uid: True)
        monkeypatch.setattr(schedule, "_create_watch", lambda _data: ({"success": True}, 200))
        assert _status(_call(schedule.create_snipe, _post({"userId": "u1", "watchMode": True}))) == 200


class TestRunSnipeWithoutResy:
    def test_job_fails_immediately_without_retrying(self, monkeypatch):
        def not_connected(_uid):
            raise ResyNotConnectedError("not connected")

        monkeypatch.setattr(snipe, "load_credentials", not_connected)
        sleeps = []
        monkeypatch.setattr(snipe.time, "sleep", sleeps.append)
        booking = MagicMock()
        monkeypatch.setattr(snipe, "_execute_booking_with_deadline", booking)
        job_ref = MagicMock()

        credentials, response = snipe._load_credentials_or_fail(job_ref, "job1", "u1")  # pylint: disable=protected-access

        assert credentials is None
        assert _status(response) == 200  # 200 so Cloud Scheduler doesn't retry
        update = job_ref.update.call_args[0][0]
        assert update["status"] == "failed"
        assert "Resy account isn't connected" in update["errorMessage"]
        booking.assert_not_called()
        assert not sleeps

    def test_booking_loop_stops_on_missing_resy(self, monkeypatch):
        calls = []

        def make_reservation(*_args, **_kwargs):
            calls.append(1)
            raise ResyNotConnectedError("not connected")

        monkeypatch.setattr(snipe, "_make_reservation_for_job", make_reservation)
        monkeypatch.setattr(snipe.time, "sleep", lambda _s: None)
        success, token, error, auth_expired = snipe._execute_booking_with_deadline(  # pylint: disable=protected-access
            {"jobId": "job1"}, "u1", []
        )
        assert (success, token, auth_expired) == (False, None, False)
        assert "isn't connected" in error
        assert len(calls) == 1

    def test_credentials_are_loaded_once_and_passed_through(self, monkeypatch):
        seen = []
        monkeypatch.setattr(snipe, "_make_reservation_for_job",
                            lambda _job, _uid, credentials=None: seen.append(credentials) or "tok")
        success, token, _err, _exp = snipe._execute_booking_with_deadline(  # pylint: disable=protected-access
            {"jobId": "job1"}, "u1", [], credentials={"token": "x"}
        )
        assert success and token == "tok"
        assert seen == [{"token": "x"}]
