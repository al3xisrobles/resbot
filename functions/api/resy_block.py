"""
Shared Resy block switch for the user-facing endpoints.

Resy's bot protection answers an empty 5xx once it trips, and keeps rejecting the caller for
a while. Every retry or new request during that time extends the block. So when any
user-facing endpoint sees a block, all of them stop calling Resy for BLOCK_BACKOFF_SECONDS
and answer "Resy is unavailable" (503) straight away. After that, the next request probes
Resy; if it is still blocked, the switch turns back on.

Snipes and the watch poller do not use this switch: a snipe at drop time must always try,
and the poller has its own block handling (watch.py, Bot-block backoff).

State lives in Firestore so every function and instance shares it, and is cached in memory
so it costs at most one read per instance every CACHE_SECONDS. Any Firestore failure fails
open: the switch reports "not blocked" rather than stopping Resy calls.
"""

import datetime as dt
import logging
import threading
import time

from firebase_admin import firestore
from google.api_core import exceptions as gcp_exceptions

from .resy_client.api_access import ResyApiAccess, build_resy_client

logger = logging.getLogger(__name__)

BLOCK_COLLECTION = "resyBlock"
BLOCK_DOC = "userFacing"
BLOCK_BACKOFF_SECONDS = 300
CACHE_SECONDS = 15


class ResyBlockSwitch:
    """Firestore-backed switch with an in-memory cache. Thread-safe."""

    def __init__(self):
        self._lock = threading.Lock()
        self._blocked_until: dt.datetime | None = None
        self._checked_at = 0.0

    def _doc(self):
        return firestore.client().collection(BLOCK_COLLECTION).document(BLOCK_DOC)

    def is_blocked(self) -> bool:
        """True while a recent block is active."""
        with self._lock:
            if time.monotonic() - self._checked_at >= CACHE_SECONDS:
                self._refresh()
            until = self._blocked_until
        return until is not None and dt.datetime.now(dt.timezone.utc) < until

    def _refresh(self) -> None:
        """Re-read the shared state. Caller holds the lock."""
        self._checked_at = time.monotonic()
        try:
            snap = self._doc().get()
            self._blocked_until = (snap.to_dict() or {}).get("blockedUntil") if snap.exists else None
        except (gcp_exceptions.GoogleAPIError, ValueError) as e:
            logger.warning("Resy block switch unreadable, failing open: %s", e)
            self._blocked_until = None

    def record_block(self, endpoint: str) -> None:
        """Turn the switch on for BLOCK_BACKOFF_SECONDS, for every instance."""
        now = dt.datetime.now(dt.timezone.utc)
        until = now + dt.timedelta(seconds=BLOCK_BACKOFF_SECONDS)
        with self._lock:
            self._blocked_until = until
            self._checked_at = time.monotonic()
        logger.warning("Resy blocked us on %s; pausing user-facing Resy calls until %s",
                       endpoint, until.isoformat())
        try:
            self._doc().set(
                {
                    "blockedUntil": until,
                    "lastBlockedAt": now,
                    "lastEndpoint": endpoint,
                    "blockCount": firestore.Increment(1),
                },
                merge=True,
            )
        except (gcp_exceptions.GoogleAPIError, ValueError) as e:
            logger.warning("Could not save Resy block switch: %s", e)


_switch = ResyBlockSwitch()


def build_user_facing_resy_client(config) -> ResyApiAccess:
    """Resy client for user-facing endpoints: obeys and updates the shared block switch."""
    return build_resy_client(config, block_switch=_switch)
