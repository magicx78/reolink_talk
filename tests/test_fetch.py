"""fetch_bytes must never let the media URL reach the log.

aiohttp puts the full URL (for HA media/TTS: a signed path with an authSig
token) into its error messages. play_media logs failures with a traceback,
so fetch_bytes raises a plain error instead: no URL, no chained cause.
"""

from __future__ import annotations

import asyncio
import traceback
from types import SimpleNamespace

import aiohttp
import pytest

from custom_components.reolink_talk import talk
from custom_components.reolink_talk.talk import MediaFetchError, fetch_bytes

URL = "https://ha.invalid/api/tts_proxy/x.mp3?authSig=SECRET123"


class FakeResponse:
    def __init__(self, status: int, chunks=(b"AUDIO",), content_length=None) -> None:
        self.status = status
        self.content_length = content_length
        self._chunks = chunks
        self.content = SimpleNamespace(iter_chunked=self._iter_chunked)

    async def _iter_chunked(self, size):
        if callable(self._chunks):
            async for chunk in self._chunks():
                yield chunk
            return
        for chunk in self._chunks:
            yield chunk

    def raise_for_status(self) -> None:
        if self.status >= 400:
            raise aiohttp.ClientResponseError(
                request_info=SimpleNamespace(real_url=URL), history=(), status=self.status, message="Not Found"
            )

    async def read(self) -> bytes:
        raise AssertionError("the body must be read in capped chunks")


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


@pytest.mark.parametrize("error", [aiohttp.InvalidURL(URL), aiohttp.ClientPayloadError(URL)])
async def test_other_download_errors_report_class_without_url(monkeypatch, error):
    _use_session(monkeypatch, error)

    with pytest.raises(MediaFetchError) as err:
        await fetch_bytes(object(), URL)

    assert type(error).__name__ in str(err.value)
    assert "SECRET123" not in _logged_text(err.value)


async def test_body_over_the_size_cap_is_refused(monkeypatch):
    monkeypatch.setattr(talk, "CLIP_DOWNLOAD_MAX_BYTES", 10)
    _use_session(monkeypatch, FakeResponse(200, chunks=(b"x" * 8, b"x" * 8, b"x" * 8)))

    with pytest.raises(MediaFetchError, match="Media download failed: too large") as err:
        await fetch_bytes(object(), URL)
    assert "SECRET123" not in _logged_text(err.value)


async def test_declared_length_over_the_cap_is_refused_before_reading(monkeypatch):
    monkeypatch.setattr(talk, "CLIP_DOWNLOAD_MAX_BYTES", 10)

    async def must_not_read():
        raise AssertionError("body read despite Content-Length over the cap")
        yield b""

    _use_session(monkeypatch, FakeResponse(200, chunks=must_not_read, content_length=11))
    with pytest.raises(MediaFetchError, match="too large"):
        await fetch_bytes(object(), URL)


async def test_body_exactly_at_the_cap_is_accepted(monkeypatch):
    monkeypatch.setattr(talk, "CLIP_DOWNLOAD_MAX_BYTES", 10)
    _use_session(monkeypatch, FakeResponse(200, chunks=(b"x" * 6, b"x" * 4)))
    assert await fetch_bytes(object(), URL) == b"x" * 10


async def test_never_ending_body_hits_the_time_limit(monkeypatch):
    monkeypatch.setattr(talk, "CLIP_DOWNLOAD_TIMEOUT", 0.05)

    async def radio():
        while True:  # a live stream: small chunks forever
            yield b"x"
            await asyncio.sleep(0.001)

    _use_session(monkeypatch, FakeResponse(200, chunks=radio))
    with pytest.raises(MediaFetchError, match="Media download failed: timed out") as err:
        async with asyncio.timeout(2):
            await fetch_bytes(object(), URL)
    assert "SECRET123" not in _logged_text(err.value)


async def test_transport_timeout_reports_timed_out(monkeypatch):
    _use_session(monkeypatch, TimeoutError(URL))
    with pytest.raises(MediaFetchError, match="timed out") as err:
        await fetch_bytes(object(), URL)
    assert "SECRET123" not in _logged_text(err.value)


def test_clip_download_limits():
    assert talk.CLIP_DOWNLOAD_MAX_BYTES == 50 * 1024 * 1024
    assert talk.CLIP_DOWNLOAD_TIMEOUT == 60
