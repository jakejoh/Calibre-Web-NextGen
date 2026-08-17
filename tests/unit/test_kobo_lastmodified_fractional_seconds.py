# Calibre-Web Automated – fork of Calibre-Web
# Copyright (C) 2018-2026 Calibre-Web contributors
# Copyright (C) 2024-2026 Calibre-Web-NextGen contributors
# SPDX-License-Identifier: GPL-3.0-or-later
# See CONTRIBUTORS for full list of authors.

"""A Kobo may send ``LastModified`` with a sub-second fraction.

Observed on a Libra Colour (``X-Kobo-Appversion: 5.10.226356``, device OS
4.9.77) PUTting its reading state stamped to the millisecond::

    "LastModified": "2026-08-17T17:56:53.254Z"

``HandleStateRequest`` parsed that with ``strptime(lm_str,
"%Y-%m-%dT%H:%M:%SZ")``, a format with no place for a fraction, so the parse
raised ``ValueError``. That lands in the handler's own
``except (KeyError, TypeError, ValueError, StatementError)`` and aborts 400
with the description "Malformed request data is missing 'ReadingStates' key" —
a message about a key that is present, on a payload that is well-formed. Every
sync from that device failed, and the log line pointed at the wrong thing.

Which devices or software versions send which precision is not established
here, and the fix does not depend on it: both are valid ISO 8601, so
``datetime.fromisoformat`` reads either. Both are pinned — the fractional form
must stop aborting, and the whole-second form must keep working.

Driven through the real PUT handler rather than by inspecting its source,
because the bug was in what the parse *did*, not in which call appeared.
Harness shape is borrowed from ``test_1425_kobo_to_koreader.py``.
"""

from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from flask import Flask

BOOK_ID = 42
USER_ID = 1


@pytest.fixture
def kobo_put(monkeypatch):
    """The real ``HandleStateRequest`` PUT path, stubbed down to unit scope."""
    import cps.kobo as kobo_module

    bookmark = SimpleNamespace(progress_percent=None, content_source_progress_percent=None,
                              location_value=None, location_type=None, location_source=None,
                              last_modified=None)
    reading_state = SimpleNamespace(
        current_bookmark=bookmark,
        statistics=SimpleNamespace(spent_reading_minutes=None, remaining_time_minutes=None,
                                   last_modified=None),
        book_read_link=SimpleNamespace(read_status=0, times_started_reading=0,
                                       last_time_started_reading=None, last_modified=None),
    )
    book = SimpleNamespace(id=BOOK_ID, data=[SimpleNamespace(format="KEPUB")])

    kobo_ub = MagicMock()
    kobo_ub.ReadBook = SimpleNamespace(STATUS_UNREAD=0, STATUS_IN_PROGRESS=1, STATUS_FINISHED=2)

    monkeypatch.setattr(kobo_module, "ub", kobo_ub)
    monkeypatch.setattr(kobo_module, "calibre_db",
                        SimpleNamespace(get_book_by_uuid_for_kobo=lambda *a, **k: book))
    monkeypatch.setattr(kobo_module, "get_or_create_reading_state", lambda _bid: reading_state)
    monkeypatch.setattr(kobo_module, "current_user", SimpleNamespace(id=USER_ID))
    monkeypatch.setattr(kobo_module, "push_reading_state_to_hardcover", lambda *a, **k: None)
    monkeypatch.setattr(kobo_module, "share_kobo_progress_with_koreader", lambda *a, **k: None)
    monkeypatch.setattr(kobo_module, "get_ub_read_status", lambda _s: 1)

    return kobo_module, Flask(__name__), reading_state


def _handler(kobo_module):
    """``HandleStateRequest`` without its ``requires_kobo_auth`` wrapper.

    The device's auth handshake needs a real token row and is covered
    elsewhere; what is under test is what the handler does once it has run.
    """
    return kobo_module.HandleStateRequest.__wrapped__


def _state_put_payload(last_modified):
    """A Kobo state PUT, verbatim in shape from software 5.10.226356."""
    return {"ReadingStates": [{
        "LastModified": last_modified,
        "CurrentBookmark": {
            "ProgressPercent": 48,
            "ContentSourceProgressPercent": 40,
            "Location": {"Value": "kobo.67.3", "Type": "KoboSpan",
                         "Source": "OEBPS/chapter-026.xhtml"},
            "LastModified": last_modified,
        },
        "Statistics": {"SpentReadingMinutes": 286, "RemainingTimeMinutes": 9541,
                       "LastModified": last_modified},
        "StatusInfo": {"Status": "Reading", "LastModified": last_modified},
    }]}


@pytest.mark.unit
def test_millisecond_precision_last_modified_is_accepted(kobo_put):
    """RED before the fix: ``strptime`` raised, the handler aborted 400.

    A Libra Colour on software 5.10.226356 could not sync at all — every PUT
    came back "Bad Request", so no progress from that device ever reached the
    server.
    """
    kobo_module, app, reading_state = kobo_put

    with app.test_request_context(json=_state_put_payload("2026-08-17T17:56:53.254Z"),
                                  method="PUT"):
        response = _handler(kobo_module)("uuid-under-test")

    assert response.get_json()["RequestResult"] == "Success"


@pytest.mark.unit
def test_the_devices_own_millisecond_timestamp_is_what_gets_stored(kobo_put):
    """The fraction is kept, not truncated away.

    The stored stamp is echoed back on the next GET specifically so the device
    recognises it as its own (janeczku/calibre-web#3607). Rounding it to the
    second would hand the device a timestamp it never sent, which is the
    "Sync to last page read" popup that fix exists to prevent.
    """
    kobo_module, app, reading_state = kobo_put

    with app.test_request_context(json=_state_put_payload("2026-08-17T17:56:53.254Z"),
                                  method="PUT"):
        _handler(kobo_module)("uuid-under-test")

    stored = reading_state.current_bookmark.last_modified
    assert stored == datetime(2026, 8, 17, 17, 56, 53, 254000, tzinfo=timezone.utc)
    assert stored.microsecond == 254000, "the device's own precision must survive the parse"


@pytest.mark.unit
def test_whole_second_last_modified_still_works(kobo_put):
    """The fraction-less form must not regress.

    ``%Y-%m-%dT%H:%M:%SZ`` is the format this server itself *emits*
    (``convert_to_kobo_timestamp_string``), so it is what a device echoes back,
    and it is the only shape the parse accepted for the five months this stood.
    """
    kobo_module, app, reading_state = kobo_put

    with app.test_request_context(json=_state_put_payload("2026-08-14T06:00:00Z"),
                                  method="PUT"):
        response = _handler(kobo_module)("uuid-under-test")

    assert response.get_json()["RequestResult"] == "Success"
    assert reading_state.current_bookmark.last_modified == \
        datetime(2026, 8, 14, 6, 0, 0, tzinfo=timezone.utc)


@pytest.mark.unit
def test_parsed_timestamp_is_utc_aware(kobo_put):
    """``Z`` means UTC, and the stored value must say so.

    The row is compared against server-side UTC timestamps; a naive datetime
    here would compare against them as if it were local time.
    """
    kobo_module, app, reading_state = kobo_put

    with app.test_request_context(json=_state_put_payload("2026-08-17T17:56:53.254Z"),
                                  method="PUT"):
        _handler(kobo_module)("uuid-under-test")

    stored = reading_state.current_bookmark.last_modified
    assert stored.tzinfo is not None, "a Kobo 'Z' timestamp must not be stored naive"
    assert stored.utcoffset() == timezone.utc.utcoffset(None)
