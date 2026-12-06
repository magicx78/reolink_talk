"""fetch_bytes must never let the media URL reach the log.

aiohttp puts the full URL (for HA media/TTS: a signed path with an authSig
token) into its error messages. play_media logs failures with a traceback,
so fetch_bytes raises a plain error instead: no URL, no chained cause.
"""

from __future__ import annotations

import traceback
from types import SimpleNamespace

import aiohttp
import pytest

from custom_components.reolink_talk import talk
from custom_components.reolink_talk.talk import MediaFetchError, fetch_bytes

URL = "https://ha.invalid/api/tts_proxy/x.mp3?authSig=SECRET123"


class FakeResponse:
    def __init__(self, status: int) -> None:
        self.status = status

    def raise_for_status(self) -> None:
        if self.status >= 400:
            raise aiohttp.ClientResponseError(
                request_info=SimpleNamespace(real_url=URL), history=(), status=self.status, message="Not Found"
            )

    async def read(self) -> bytes:
        return b"AUDIO"


class FakeGet:
    def __init__(self, outcome) -> None:
        self.outcome = outcome

    async def __aenter__(self):
        if isinstance(self.outcome, BaseException):
            raise self.outcome
        return self.outcome

    async def __aexit__(self, *exc_info) -> None:
        return None


def _use_session(monkeypatch, outcome) -> None:
    session = SimpleNamespace(get=lambda url, allow_redirects=True: FakeGet(outcome))
    monkeypatch.setattr(talk, "async_get_clientsession", lambda hass: session)


def _logged_text(err: BaseException) -> str:
    return "".join(traceback.format_exception(err))


async def test_fetch_bytes_returns_body(monkeypatch):
    _use_session(monkeypatch, FakeResponse(200))
    assert await fetch_bytes(object(), URL) == b"AUDIO"


async def test_http_error_reports_status_without_url(monkeypatch):
    _use_session(monkeypatch, FakeResponse(404))

    with pytest.raises(MediaFetchError) as err:
        await fetch_bytes(object(), URL)

    assert "HTTP 404" in str(err.value)
    assert "SECRET123" not in _logged_text(err.value)
    assert "ha.invalid" not in _logged_text(err.value)


@pytest.mark.parametrize("error", [aiohttp.InvalidURL(URL), aiohttp.ClientPayloadError(URL), TimeoutError(URL)])
async def test_other_download_errors_report_class_without_url(monkeypatch, error):
    _use_session(monkeypatch, error)

    with pytest.raises(MediaFetchError) as err:
        await fetch_bytes(object(), URL)

    assert type(error).__name__ in str(err.value)
    assert "SECRET123" not in _logged_text(err.value)
