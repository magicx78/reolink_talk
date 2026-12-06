"""ReolinkTalkPlayer: queueing, stop, the kept Baichuan session and local media.

Needs the real Home Assistant package (requirements-test-ha.txt); the
lightweight environment skips this file. reolink_aio's Host is replaced by a
fake, nothing talks to a camera.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

pytest.importorskip("homeassistant.components.media_player")  # needs real HA (test-ha CI job)

from homeassistant.components.media_player import MediaPlayerState  # noqa: E402

from reolink_aio.api import Host as RealHost  # noqa: E402

from custom_components.reolink_talk import media_player as mp  # noqa: E402
from custom_components.reolink_talk.media_player import ReolinkTalkPlayer, ReolinkTarget  # noqa: E402

ABILITY_XML = (
    "<body><TalkAbility>"
    "<duplexList><duplex>FDX</duplex></duplexList>"
    "<audioStreamModeList><audioStreamMode>mixAudioStream</audioStreamMode></audioStreamModeList>"
    "<audioConfigList><audioConfig><audioType>adpcm</audioType><sampleRate>16000</sampleRate>"
    "<samplePrecision>16</samplePrecision><lengthPerEncoder>1024</lengthPerEncoder>"
    "<soundTrack>mono</soundTrack></audioConfig></audioConfigList>"
    "</TalkAbility></body>"
)
TARGET = ReolinkTarget(
    host="camera.invalid",
    http_port=None,
    use_https=None,
    port=9000,
    username="u",
    password="p",
    title="t",
    channel=0,
)
LOCAL = "media-source://media_source/local/"


class FakeLoginError(Exception):
    pass


class FakeSocket:
    def __init__(self) -> None:
        self.closed = False

    def close(self) -> None:
        self.closed = True


class FakeBaichuan:
    """Login fails as scripted; a second attempt on the same instance is refused
    like reolink_aio does within 15 s of the previous attempt. A login attempt
    opens a socket (like reolink_aio's _connect_if_needed); only a logout of a
    logged-in session closes it."""

    def __init__(self, fail_login: bool) -> None:
        self.fail_login = fail_login
        self.logged_in = False
        self.login_attempts = 0
        self.probe_gate = FakeHost.probe_gate
        self._connection = None

    async def login(self) -> None:
        if self.logged_in:
            return
        if self._connection is None or self._connection._transport is None:
            self._connection = SimpleNamespace(_transport=FakeSocket())
            FakeHost.sockets.append(self._connection._transport)
        self.login_attempts += 1
        if self.login_attempts > 1:
            raise FakeLoginError("Last login attempt was only 0.1 sec ago, not allowing another attempt")
        if self.fail_login:
            raise FakeLoginError("camera offline")
        if FakeHost.login_gate is not None:
            await FakeHost.login_gate.wait()
        self.logged_in = True

    async def send(self, cmd_id, channel=None, **kwargs):
        assert cmd_id == 10
        if self.probe_gate is not None:
            await self.probe_gate.wait()
        return ABILITY_XML


class FakeHost:
    instances: list[FakeHost] = []
    login_failures: list[bool] = []  # one entry per new Host, default: login works
    hang_logout = False
    probe_gate: asyncio.Event | None = None  # makes the capability probe wait
    login_gate: asyncio.Event | None = None  # makes a login wait
    logout_gate: asyncio.Event | None = None  # makes a logout wait
    sockets: list[FakeSocket] = []

    def __init__(self, **kwargs) -> None:
        fail = FakeHost.login_failures.pop(0) if FakeHost.login_failures else False
        self.baichuan = FakeBaichuan(fail)
        self.logout_calls = 0
        FakeHost.instances.append(self)

    async def logout(self) -> None:
        self.logout_calls += 1
        if FakeHost.hang_logout:
            await asyncio.Event().wait()
        if FakeHost.logout_gate is not None:
            await FakeHost.logout_gate.wait()
        bc = self.baichuan
        # Like reolink_aio: the connection is closed only for a logged-in
        # session; the 15 s login guard is reset either way.
        if bc.logged_in and bc._connection is not None and bc._connection._transport is not None:
            bc._connection._transport.close()
            bc._connection._transport = None
        bc.logged_in = False
        bc.login_attempts = 0


def open_sockets() -> list[FakeSocket]:
    return [sock for sock in FakeHost.sockets if not sock.closed]


@pytest.fixture(autouse=True)
def fake_host(monkeypatch):
    FakeHost.instances = []
    FakeHost.login_failures = []
    FakeHost.hang_logout = False
    FakeHost.probe_gate = None
    FakeHost.login_gate = None
    FakeHost.logout_gate = None
    FakeHost.sockets = []
    monkeypatch.setattr("reolink_aio.api.Host", FakeHost)
    return FakeHost


@pytest.fixture
def talk_calls(monkeypatch):
    """Replace ffmpeg and the Baichuan stream; record each talk_playback call."""
    calls: list[asyncio.Event | None] = []

    async def fake_ffmpeg(media_bytes, *, sample_rate, volume):
        return b"\x00\x00" * 1024

    async def fake_talk_playback(bc, channel, adpcm_bytes, ability, *, block_align=None, cancel=None):
        calls.append(cancel)

    monkeypatch.setattr(mp, "ffmpeg_to_pcm_s16le", fake_ffmpeg)
    monkeypatch.setattr(mp, "talk_playback", fake_talk_playback)
    return calls


def _make_player(media_dirs=None) -> ReolinkTalkPlayer:
    async def run_in_executor(func, *args):
        return func(*args)

    hass = SimpleNamespace(
        config=SimpleNamespace(media_dirs=media_dirs or {}),
        async_add_executor_job=run_in_executor,
        config_entries=SimpleNamespace(async_get_entry=lambda entry_id: None),
    )
    player = ReolinkTalkPlayer(hass, "entry", TARGET, "Reolink Talk Test")
    player.entity_id = "media_player.reolink_talk_test"
    player.async_write_ha_state = lambda: None
    return player


async def _until_async(condition, *, timeout: float) -> None:
    async with asyncio.timeout(timeout):
        while not condition():
            await asyncio.sleep(0.01)


async def _until(condition) -> None:
    for _ in range(200):
        if condition():
            return
        await asyncio.sleep(0)
    raise AssertionError("condition not reached")


def _stub_resolve(player) -> None:
    async def resolve(media_type, media_id):
        return b"audio"

    player._resolve_media_bytes = resolve


# --- b) a second play_media waits; media_stop aborts the running one -------


def _gated_play_bytes(player, log):
    """Fake _play_bytes: each call runs until released or cancelled."""
    gates: list[asyncio.Event] = []

    async def play_bytes(media_bytes, *, cancel=None):
        number = len(gates) + 1
        gate = asyncio.Event()
        gates.append(gate)
        log.append(("start", number))
        stop = asyncio.ensure_future(cancel.wait())
        release = asyncio.ensure_future(gate.wait())
        await asyncio.wait({stop, release}, return_when=asyncio.FIRST_COMPLETED)
        stop.cancel()
        release.cancel()
        log.append(("end", number, cancel.is_set()))

    player._play_bytes = play_bytes
    return gates


@pytest.mark.parametrize("media_id", ["file", "https://example.test/chime.mp3"])
async def test_second_play_waits_for_running_announcement(media_id):
    player = _make_player()
    _stub_resolve(player)
    log: list[tuple] = []
    gates = _gated_play_bytes(player, log)

    first = asyncio.create_task(player.async_play_media("music", media_id))
    await _until(lambda: log == [("start", 1)])
    second = asyncio.create_task(player.async_play_media("music", media_id))
    for _ in range(20):
        await asyncio.sleep(0)

    # The second request neither interrupted the first nor started yet.
    assert log == [("start", 1)]
    assert not player._cancel_playback.is_set()

    gates[0].set()
    await _until(lambda: len(gates) == 2)
    gates[1].set()
    await asyncio.gather(first, second)

    assert log == [("start", 1), ("end", 1, False), ("start", 2), ("end", 2, False)]
    assert player.state == MediaPlayerState.IDLE


async def test_media_stop_aborts_running_announcement():
    player = _make_player()
    _stub_resolve(player)
    log: list[tuple] = []
    _gated_play_bytes(player, log)

    play = asyncio.create_task(player.async_play_media("music", "first"))
    await _until(lambda: log == [("start", 1)])
    assert player.state == MediaPlayerState.PLAYING

    await player.async_media_stop()
    await asyncio.wait_for(play, timeout=1)

    assert log == [("start", 1), ("end", 1, True)]
    assert player.state == MediaPlayerState.IDLE
    assert player._cancel_playback is None


async def test_media_stop_aborts_only_the_running_one_queued_one_plays():
    player = _make_player()
    _stub_resolve(player)
    log: list[tuple] = []
    gates = _gated_play_bytes(player, log)

    first = asyncio.create_task(player.async_play_media("music", "first"))
    await _until(lambda: log == [("start", 1)])
    second = asyncio.create_task(player.async_play_media("music", "second"))
    await asyncio.sleep(0)

    await player.async_media_stop()
    await _until(lambda: len(gates) == 2)
    gates[1].set()
    await asyncio.gather(first, second)

    assert log == [("start", 1), ("end", 1, True), ("start", 2), ("end", 2, False)]


# --- c) the kept Baichuan host --------------------------------------------


async def test_successful_play_keeps_host_for_next_play(talk_calls):
    player = _make_player()
    _stub_resolve(player)

    await player.async_play_media("music", "one")
    await player.async_play_media("music", "two")

    assert len(FakeHost.instances) == 1
    assert FakeHost.instances[0].logout_calls == 0
    assert player._talk_host is FakeHost.instances[0]
    assert len(talk_calls) == 2


@pytest.mark.parametrize("error", [RuntimeError("ffmpeg failed"), OSError("connection reset")])
async def test_play_error_drops_and_logs_out_host(monkeypatch, talk_calls, error):
    player = _make_player()
    _stub_resolve(player)

    async def broken_ffmpeg(media_bytes, *, sample_rate, volume):
        raise error

    monkeypatch.setattr(mp, "ffmpeg_to_pcm_s16le", broken_ffmpeg)

    with pytest.raises(type(error)):
        await player.async_play_media("music", "one")

    assert player._talk_host is None
    assert FakeHost.instances[0].logout_calls == 1
    assert player.state == MediaPlayerState.IDLE
    assert player._cancel_playback is None


async def test_cancelled_play_drops_and_logs_out_host(monkeypatch):
    player = _make_player()
    _stub_resolve(player)
    started = asyncio.Event()

    async def endless_talk(bc, channel, adpcm_bytes, ability, *, block_align=None, cancel=None):
        started.set()
        await asyncio.Event().wait()

    async def fake_ffmpeg(media_bytes, *, sample_rate, volume):
        return b"\x00\x00" * 1024

    monkeypatch.setattr(mp, "ffmpeg_to_pcm_s16le", fake_ffmpeg)
    monkeypatch.setattr(mp, "talk_playback", endless_talk)

    play = asyncio.create_task(player.async_play_media("music", "one"))
    await started.wait()
    play.cancel()
    with pytest.raises(asyncio.CancelledError):
        await play

    assert player._talk_host is None
    assert FakeHost.instances[0].logout_calls == 1


async def test_failed_login_does_not_block_next_play(talk_calls):
    """reolink_aio refuses a new login on the same Host within 15 s; the next
    play must use a fresh Host instead of failing for 15 s."""
    FakeHost.login_failures = [True]
    player = _make_player()
    _stub_resolve(player)

    with pytest.raises(FakeLoginError, match="camera offline"):
        await player.async_play_media("music", "one")
    await player.async_play_media("music", "two")

    assert len(FakeHost.instances) == 2
    assert FakeHost.instances[0].logout_calls == 1
    assert player._talk_host is FakeHost.instances[1]
    assert len(talk_calls) == 1


async def test_kept_host_login_refused_retries_once_with_fresh_host(talk_calls):
    """Camera closed the idle kept connection, reolink_aio refuses the
    re-login (15 s guard): the announcement still plays on a fresh Host."""
    player = _make_player()
    _stub_resolve(player)
    kept = player._talk_host = FakeHost()
    kept.baichuan.login_attempts = 1  # a login attempt just happened, guard active

    await player.async_play_media("music", "one")

    assert len(FakeHost.instances) == 2
    assert kept.logout_calls == 1
    assert player._talk_host is FakeHost.instances[1]
    assert len(talk_calls) == 1


async def test_fresh_host_login_failure_is_not_retried(talk_calls):
    FakeHost.login_failures = [True]
    player = _make_player()
    _stub_resolve(player)

    with pytest.raises(FakeLoginError, match="camera offline"):
        await player.async_play_media("music", "one")

    assert len(FakeHost.instances) == 1
    assert talk_calls == []


async def test_failure_after_streaming_started_is_not_retried(monkeypatch):
    player = _make_player()
    _stub_resolve(player)
    player._talk_host = FakeHost()
    streams = []

    async def failing_talk(bc, channel, adpcm_bytes, ability, *, block_align=None, cancel=None):
        streams.append(bc)
        raise OSError("connection reset")

    async def fake_ffmpeg(media_bytes, *, sample_rate, volume):
        return b"\x00\x00" * 1024

    monkeypatch.setattr(mp, "ffmpeg_to_pcm_s16le", fake_ffmpeg)
    monkeypatch.setattr(mp, "talk_playback", failing_talk)

    with pytest.raises(OSError):
        await player.async_play_media("music", "one")

    assert len(streams) == 1
    assert len(FakeHost.instances) == 1
    assert player._talk_host is None


async def test_hanging_logout_does_not_hold_the_entity(monkeypatch, talk_calls):
    monkeypatch.setattr(mp, "TALK_HOST_LOGOUT_TIMEOUT", 0.05)
    FakeHost.login_failures = [True]
    FakeHost.hang_logout = True
    player = _make_player()
    _stub_resolve(player)

    async with asyncio.timeout(2):
        with pytest.raises(FakeLoginError):
            await player.async_play_media("music", "one")
        await player.async_play_media("music", "two")

    assert player._talk_host is FakeHost.instances[1]
    assert len(talk_calls) == 1


class FakeTransport:
    def __init__(self, fail: bool = False) -> None:
        self.closed = False
        self.fail = fail

    def close(self) -> None:
        if self.fail:
            raise OSError("already closed")
        self.closed = True


async def test_timed_out_logout_closes_the_socket(monkeypatch):
    """reolink_aio closes its connection only at the end of logout(); when
    the timeout cuts logout short, the socket must still be closed."""
    monkeypatch.setattr(mp, "TALK_HOST_LOGOUT_TIMEOUT", 0.05)
    FakeHost.hang_logout = True
    player = _make_player()
    host = player._talk_host = FakeHost()
    transport = FakeTransport()
    host.baichuan._connection = SimpleNamespace(_transport=transport)

    async with asyncio.timeout(2):
        await player._drop_talk_host()

    assert transport.closed
    assert player._talk_host is None


@pytest.mark.parametrize(
    "connection", [None, SimpleNamespace(_transport=None), SimpleNamespace(_transport=FakeTransport(fail=True))]
)
async def test_timed_out_logout_socket_close_is_best_effort(monkeypatch, connection):
    monkeypatch.setattr(mp, "TALK_HOST_LOGOUT_TIMEOUT", 0.05)
    FakeHost.hang_logout = True
    player = _make_player()
    host = player._talk_host = FakeHost()
    if connection is not None:
        host.baichuan._connection = connection

    async with asyncio.timeout(2):
        await player._drop_talk_host()  # must not raise

    assert player._talk_host is None


async def test_removal_cancels_playback_and_logs_out_host(monkeypatch):
    player = _make_player()
    _stub_resolve(player)
    started = asyncio.Event()

    async def talk_until_cancelled(bc, channel, adpcm_bytes, ability, *, block_align=None, cancel=None):
        started.set()
        await cancel.wait()

    async def fake_ffmpeg(media_bytes, *, sample_rate, volume):
        return b"\x00\x00" * 1024

    monkeypatch.setattr(mp, "ffmpeg_to_pcm_s16le", fake_ffmpeg)
    monkeypatch.setattr(mp, "talk_playback", talk_until_cancelled)

    play = asyncio.create_task(player.async_play_media("music", "one"))
    await started.wait()
    await player.async_will_remove_from_hass()
    await asyncio.wait_for(play, timeout=1)

    assert player._talk_host is None
    assert FakeHost.instances[0].logout_calls == 1


async def test_queued_play_at_removal_does_not_play_or_build_a_host(monkeypatch):
    """A play waiting on the lock at removal returns without a new Host."""
    player = _make_player()
    _stub_resolve(player)
    started = asyncio.Event()
    streams = []

    async def talk_until_cancelled(bc, channel, adpcm_bytes, ability, *, block_align=None, cancel=None):
        streams.append(bc)
        started.set()
        await cancel.wait()

    async def fake_ffmpeg(media_bytes, *, sample_rate, volume):
        return b"\x00\x00" * 1024

    monkeypatch.setattr(mp, "ffmpeg_to_pcm_s16le", fake_ffmpeg)
    monkeypatch.setattr(mp, "talk_playback", talk_until_cancelled)

    first = asyncio.create_task(player.async_play_media("music", "one"))
    await started.wait()
    queued = asyncio.create_task(player.async_play_media("music", "two"))
    await asyncio.sleep(0)

    await player.async_will_remove_from_hass()
    await asyncio.wait_for(asyncio.gather(first, queued), timeout=1)
    await player.async_play_media("music", "after removal")

    assert len(streams) == 1
    assert [host.logout_calls for host in FakeHost.instances] == [1]
    assert player._talk_host is None


async def test_removal_waits_for_stream_to_close_before_logout(monkeypatch):
    """talk_playback's closing cmd 11 must not log the session in again
    after removal logged it out (reolink_aio's send() re-logs in)."""
    player = _make_player()
    _stub_resolve(player)
    started = asyncio.Event()

    async def talk_with_closing_command(bc, channel, adpcm_bytes, ability, *, block_align=None, cancel=None):
        started.set()
        try:
            await cancel.wait()
        finally:
            await asyncio.sleep(0)
            await bc.login()  # what reolink_aio does when sending cmd 11 logged out

    async def fake_ffmpeg(media_bytes, *, sample_rate, volume):
        return b"\x00\x00" * 1024

    monkeypatch.setattr(mp, "ffmpeg_to_pcm_s16le", fake_ffmpeg)
    monkeypatch.setattr(mp, "talk_playback", talk_with_closing_command)

    play = asyncio.create_task(player.async_play_media("music", "one"))
    await started.wait()
    await player.async_will_remove_from_hass()
    await asyncio.wait_for(play, timeout=1)

    host = FakeHost.instances[0]
    assert host.logout_calls == 1
    assert not host.baichuan.logged_in  # no session left that nobody owns
    assert player._talk_host is None


async def test_removal_lock_wait_is_bounded(monkeypatch):
    """A play stuck outside the cancel check must not block removal forever."""
    monkeypatch.setattr(mp, "REMOVAL_LOCK_TIMEOUT", 0.05)
    player = _make_player()
    stuck = asyncio.Event()

    async def play_ignoring_cancel(media_bytes, *, cancel=None):
        stuck.set()
        await asyncio.Event().wait()

    _stub_resolve(player)
    player._play_bytes = play_ignoring_cancel
    player._talk_host = FakeHost()
    play = asyncio.create_task(player.async_play_media("music", "one"))
    await stuck.wait()

    async with asyncio.timeout(2):
        await player.async_will_remove_from_hass()

    assert FakeHost.instances[0].logout_calls == 1
    assert player._talk_host is None
    play.cancel()
    with pytest.raises(asyncio.CancelledError):
        await play
    assert FakeHost.instances == [FakeHost.instances[0]]  # no new Host after removal


async def test_removal_without_host_is_a_no_op():
    player = _make_player()
    await player.async_will_remove_from_hass()
    assert FakeHost.instances == []


async def test_setup_probe_holds_lock_so_early_play_waits(talk_calls):
    player = _make_player()
    _stub_resolve(player)
    gate = FakeHost.probe_gate = asyncio.Event()

    setup = asyncio.create_task(player.async_added_to_hass())
    await _until(lambda: FakeHost.instances)
    assert player._lock.locked()

    play = asyncio.create_task(player.async_play_media("music", "early"))
    for _ in range(20):
        await asyncio.sleep(0)
    assert talk_calls == []  # the play waits for the probe

    gate.set()
    await asyncio.gather(setup, play)
    assert len(talk_calls) == 1
    assert len(FakeHost.instances) == 1  # the probe's warm host is reused


async def test_setup_probe_failure_drops_host():
    FakeHost.login_failures = [True]
    player = _make_player()

    await player.async_added_to_hass()

    assert player._talk_host is None
    assert FakeHost.instances[0].logout_calls == 1
    assert not player._lock.locked()


async def test_play_media_streams_200_ms_of_silence_before_audio(monkeypatch):
    player = _make_player()
    _stub_resolve(player)
    pcm = b"\x34\x12" * 1024
    payloads = []

    async def fake_ffmpeg(media_bytes, *, sample_rate, volume):
        return pcm

    async def fake_talk_playback(bc, channel, adpcm_bytes, ability, *, block_align=None, cancel=None):
        payloads.append(adpcm_bytes)

    monkeypatch.setattr(mp, "ffmpeg_to_pcm_s16le", fake_ffmpeg)
    monkeypatch.setattr(mp, "talk_playback", fake_talk_playback)

    await player.async_play_media("music", "chime")

    assert payloads == [mp.ima_adpcm_encode_dvi_blocks(bytes(6400) + pcm, full_block_size=516)]


# --- volume ----------------------------------------------------------------


@pytest.mark.parametrize(("level", "expected"), [(0.0, 0.0), (0.4, 0.4), (None, 1.0)])
async def test_play_uses_slider_volume_including_zero(monkeypatch, level, expected):
    player = _make_player()
    _stub_resolve(player)
    player._attr_volume_level = level
    volumes = []

    async def fake_ffmpeg(media_bytes, *, sample_rate, volume):
        volumes.append(volume)
        return b"\x00\x00" * 1024

    async def fake_talk_playback(bc, channel, adpcm_bytes, ability, *, block_align=None, cancel=None):
        return None

    monkeypatch.setattr(mp, "ffmpeg_to_pcm_s16le", fake_ffmpeg)
    monkeypatch.setattr(mp, "talk_playback", fake_talk_playback)

    await player.async_play_media("music", "one")

    assert volumes == [pytest.approx(expected)]


# --- never log the media URL ------------------------------------------------


async def test_play_failure_log_does_not_contain_media_id(caplog):
    player = _make_player()

    async def resolve(media_type, media_id):
        raise RuntimeError("download failed")

    player._resolve_media_bytes = resolve
    with pytest.raises(RuntimeError):
        await player.async_play_media("music", "https://ha.invalid/api/tts_proxy/x.mp3?authSig=SECRET123")

    assert "play_media failed" in caplog.text
    assert "SECRET123" not in caplog.text


# --- a) local media paths, wired into the player ----------------------------


async def test_resolve_reads_old_and_new_local_media_paths(tmp_path):
    (tmp_path / "door.mp3").write_bytes(b"DOOR")
    player = _make_player({"local": str(tmp_path)})

    assert await player._resolve_media_bytes("music", LOCAL + "door.mp3") == b"DOOR"
    assert await player._resolve_media_bytes("music", LOCAL + "local/door.mp3") == b"DOOR"
    with pytest.raises(ValueError, match="Invalid media path"):
        await player._resolve_media_bytes("music", LOCAL + "../door.mp3")


# --- core Reolink internals missing or shaped differently -------------------


def _odd_camera_entries():
    from unittest.mock import Mock

    from homeassistant.config_entries import ConfigEntryState

    def entry(runtime_data, **extra):
        values = {"state": ConfigEntryState.LOADED, "runtime_data": runtime_data}
        values.setdefault("async_on_state_change", Mock(return_value=Mock()))
        values.update(extra)
        return SimpleNamespace(**values)

    def api(**overrides):
        values = {
            "supported": lambda channel, setting: True,
            "volume_speak": lambda channel: 40,
            "set_volume": Mock(side_effect=AttributeError("set_volume")),
            "baichuan": SimpleNamespace(register_callback=Mock(), unregister_callback=Mock()),
        }
        values.update(overrides)
        return SimpleNamespace(**values)

    def host(api_value, **overrides):
        values = {"api": api_value, "async_register_update_cmd": Mock(), "async_unregister_update_cmd": Mock()}
        values.update(overrides)
        return SimpleNamespace(**values)

    coordinator = SimpleNamespace(async_add_listener=Mock(return_value=Mock()))
    return {
        "runtime_data without host": entry(object()),
        "host without api": entry(SimpleNamespace(host=SimpleNamespace(), device_coordinator=coordinator)),
        "no device_coordinator": entry(SimpleNamespace(host=host(api()))),
        "supported() has another signature": entry(
            SimpleNamespace(host=host(api(supported=lambda channel: True)), device_coordinator=coordinator)
        ),
        "baichuan without register_callback": entry(
            SimpleNamespace(host=host(api(baichuan=SimpleNamespace())), device_coordinator=coordinator)
        ),
        "volume reader raises TypeError": entry(
            SimpleNamespace(
                host=host(api(volume_speak=Mock(side_effect=TypeError("x")))), device_coordinator=coordinator
            )
        ),
        "config entry without async_on_state_change": SimpleNamespace(state=entry(None).state, runtime_data=None),
    }


@pytest.mark.parametrize("case", list(_odd_camera_entries()))
async def test_odd_core_reolink_internals_fall_back_to_software_volume(case, talk_calls):
    camera_entry = _odd_camera_entries()[case]
    player = _make_player()
    player.hass.config_entries = SimpleNamespace(async_get_entry=lambda entry_id: camera_entry)
    _stub_resolve(player)

    await player.async_added_to_hass()  # entity is added, no exception
    await player.async_set_volume_level(0.3)
    await player.async_play_media("music", "clip")

    assert player.volume_level == pytest.approx(0.3)
    assert player._software_volume() == pytest.approx(0.3)
    assert len(talk_calls) == 1
    player._unbind_camera_volume()  # unbind is safe as well


async def test_partial_bind_is_undone_and_unbind_errors_are_swallowed():
    from unittest.mock import Mock

    from homeassistant.config_entries import ConfigEntryState

    unregister_update_cmd = Mock()
    host = SimpleNamespace(
        api=SimpleNamespace(baichuan=SimpleNamespace()),  # register_callback missing
        async_register_update_cmd=Mock(),
        async_unregister_update_cmd=unregister_update_cmd,
    )
    camera_entry = SimpleNamespace(
        state=ConfigEntryState.LOADED,
        runtime_data=SimpleNamespace(host=host, device_coordinator=SimpleNamespace()),
    )
    player = _make_player()
    player.hass.config_entries = SimpleNamespace(async_get_entry=lambda entry_id: camera_entry)

    player._bind_camera_volume()
    unregister_update_cmd.assert_called_once_with("GetAudioCfg", 0)

    player._unsubscribe_camera_volume = Mock(side_effect=AttributeError("gone"))
    player._unbind_camera_volume()
    assert player._unsubscribe_camera_volume is None


# --- music (PR 13) together with clips, pause, stop and removal -------------

MUSIC_URL = "http://music.invalid/flow.mp3?token=SECRET123"


class MusicRig:
    """Fake HTTP stream + fake camera stream for one player."""

    def __init__(self, monkeypatch) -> None:
        from contextlib import asynccontextmanager

        self.player = player = _make_player()
        player.hass.async_create_background_task = lambda coro, name, eager_start=False: asyncio.create_task(coro)
        _stub_resolve(player)
        self.pcm = asyncio.StreamReader()
        self.pcm.feed_data(bytes(64000))  # 2 s of audio, then the source waits
        self.closed = asyncio.Event()
        self.music_sent = asyncio.Event()
        self.clip_started = asyncio.Event()
        self.clip_release = asyncio.Event()
        self.clips: list[bool] = []  # per finished clip: was it aborted?
        self.stream_error: BaseException | None = None

        @asynccontextmanager
        async def stream(hass, url, *, sample_rate):
            if self.stream_error is not None:
                raise self.stream_error
            try:
                yield self.pcm
            finally:
                self.closed.set()

        async def fake_ffmpeg(media_bytes, *, sample_rate, volume):
            return b"\x00\x00" * 1024

        async def fake_talk(bc, channel, adpcm, ability, *, block_align=None, cancel=None, on_block_sent=None):
            if isinstance(adpcm, bytes):
                self.clip_started.set()
                stop = asyncio.ensure_future(cancel.wait())
                done = asyncio.ensure_future(self.clip_release.wait())
                try:
                    await asyncio.wait({stop, done}, return_when=asyncio.FIRST_COMPLETED)
                finally:
                    stop.cancel()
                    done.cancel()
                self.clips.append(cancel.is_set())
                return
            async for _block in adpcm:
                on_block_sent()
                self.music_sent.set()
                await asyncio.sleep(0.001)

        monkeypatch.setattr(mp, "stream_pcm", stream)
        monkeypatch.setattr("homeassistant.components.media_player.async_process_play_media_url", lambda hass, url: url)
        monkeypatch.setattr(mp, "ffmpeg_to_pcm_s16le", fake_ffmpeg)
        monkeypatch.setattr(mp, "talk_playback", fake_talk)

    async def start_music(self) -> None:
        await self.player.async_play_media("music", MUSIC_URL, enqueue="replace")
        await asyncio.wait_for(self.music_sent.wait(), timeout=2)

    def unowned_logged_in_hosts(self):
        return [h for h in FakeHost.instances if h.baichuan.logged_in and h is not self.player._talk_host]


async def test_pause_aborts_a_running_clip_even_while_music_exists(monkeypatch):
    rig = MusicRig(monkeypatch)
    await rig.start_music()
    clip = asyncio.create_task(rig.player.async_play_media("music", "clip"))
    await asyncio.wait_for(rig.clip_started.wait(), timeout=2)

    await asyncio.wait_for(rig.player.async_media_pause(), timeout=2)
    await asyncio.wait_for(clip, timeout=2)

    assert rig.clips == [True]  # the clip was aborted, as on main
    assert rig.player.state == MediaPlayerState.PAUSED
    await rig.player.async_media_stop()


async def test_media_stop_aborts_clip_ends_music_and_queued_clip_still_plays(monkeypatch):
    rig = MusicRig(monkeypatch)
    await rig.start_music()
    first = asyncio.create_task(rig.player.async_play_media("music", "clip one"))
    await asyncio.wait_for(rig.clip_started.wait(), timeout=2)
    second = asyncio.create_task(rig.player.async_play_media("music", "clip two"))
    await asyncio.sleep(0)

    rig.clip_started.clear()
    await asyncio.wait_for(rig.player.async_media_stop(), timeout=2)
    await asyncio.wait_for(rig.clip_started.wait(), timeout=2)
    rig.clip_release.set()
    await asyncio.wait_for(asyncio.gather(first, second), timeout=2)

    assert rig.clips == [True, False]
    assert rig.closed.is_set()  # music source and FFmpeg closed
    assert rig.player._music is None
    assert rig.player.state == MediaPlayerState.IDLE


async def test_clip_interrupting_music_keeps_the_warm_host(monkeypatch):
    """A clip cancels the music segment while it logs in; that is not an
    error, so the warm Host is kept (not logged out)."""
    rig = MusicRig(monkeypatch)
    player = rig.player
    await rig.start_music()
    host = player._talk_host
    original_login = player._logged_in_talk_host
    gate = asyncio.Event()
    waiting = asyncio.Event()

    async def segment_login_waits():
        if player._cancel_playback is None:  # the music segment, not a clip
            waiting.set()
            await gate.wait()
        return await original_login()

    player._logged_in_talk_host = segment_login_waits
    rig.clip_release.set()  # clip one ends at once; music restarts its segment
    await asyncio.wait_for(player.async_play_media("music", "clip one"), timeout=2)
    await asyncio.wait_for(waiting.wait(), timeout=2)

    rig.clip_release = asyncio.Event()
    rig.clip_started.clear()
    clip = asyncio.create_task(player.async_play_media("music", "clip two"))
    await asyncio.wait_for(rig.clip_started.wait(), timeout=2)

    assert host.logout_calls == 0
    assert player._talk_host is host
    gate.set()
    rig.clip_release.set()
    await asyncio.wait_for(clip, timeout=2)
    await player.async_will_remove_from_hass()
    assert rig.unowned_logged_in_hosts() == []
    assert all(not h.baichuan.logged_in for h in FakeHost.instances)
    assert open_sockets() == []


async def test_cancelled_music_task_leaves_no_unowned_session(monkeypatch):
    """A genuine cancellation (e.g. Home Assistant stopping) mid-login."""
    rig = MusicRig(monkeypatch)
    rig.player._talk_host = FakeHost()  # warm Host, but the login will wait
    FakeHost.login_gate = asyncio.Event()
    await rig.player.async_play_media("music", MUSIC_URL, enqueue="replace")
    await asyncio.sleep(0.05)

    music = rig.player._music
    music.task.cancel()
    await asyncio.gather(music.task, return_exceptions=True)

    assert rig.unowned_logged_in_hosts() == []
    await rig.player.async_will_remove_from_hass()
    assert all(not h.baichuan.logged_in for h in FakeHost.instances)
    assert open_sockets() == []  # the cut-short login's socket is closed too


async def test_removal_during_music_closes_stream_and_logs_out(monkeypatch):
    rig = MusicRig(monkeypatch)
    await rig.start_music()

    await asyncio.wait_for(rig.player.async_will_remove_from_hass(), timeout=2)
    await rig.player.async_play_media("music", MUSIC_URL, enqueue="replace")  # ignored after removal

    assert rig.closed.is_set()
    assert rig.player._music is None
    assert [h.logout_calls for h in FakeHost.instances] == [1]
    assert all(not h.baichuan.logged_in for h in FakeHost.instances)


async def test_cancelling_a_drop_mid_logout_still_logs_out():
    """Otherwise the dropped Host would stay logged in with nobody owning it."""
    player = _make_player()
    host = player._talk_host = FakeHost()
    host.baichuan.logged_in = True
    FakeHost.logout_gate = asyncio.Event()

    drop = asyncio.create_task(player._drop_talk_host())
    await asyncio.sleep(0)
    drop.cancel()
    await asyncio.sleep(0)
    FakeHost.logout_gate.set()
    with pytest.raises(asyncio.CancelledError):
        await drop

    assert player._talk_host is None
    assert not host.baichuan.logged_in


async def test_music_failure_logs_error_class_only(monkeypatch, caplog):
    rig = MusicRig(monkeypatch)
    rig.stream_error = RuntimeError(f"cannot open {MUSIC_URL}")
    await rig.player.async_play_media("music", MUSIC_URL, enqueue="replace")
    await asyncio.wait_for(asyncio.gather(*rig.player._music_tasks), timeout=2)

    assert "Music stream failed" in caplog.text
    assert "SECRET123" not in caplog.text
    assert "music.invalid" not in caplog.text


async def test_drop_after_cut_short_login_closes_real_reolink_socket(socket_enabled):
    """Real reolink_aio: logout() does nothing for a session that never
    finished logging in, so the socket must be closed by us."""
    connections = []
    client_gone = asyncio.Event()

    async def never_answer(reader, writer):
        connections.append(writer)
        try:
            await reader.read()  # returns at EOF: the client closed the socket
        except Exception:
            pass
        client_gone.set()

    server = await asyncio.start_server(never_answer, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    try:
        player = _make_player()
        host = player._talk_host = RealHost("127.0.0.1", "u", "p", port=1, bc_port=port)
        login = asyncio.create_task(host.baichuan.login())
        await _until_async(lambda: connections, timeout=3)
        login.cancel()
        await asyncio.gather(login, return_exceptions=True)
        assert not host.baichuan._logged_in

        async with asyncio.timeout(10):
            await player._drop_talk_host()

        transport = getattr(host.baichuan._connection, "_transport", None)
        assert transport is None or transport.is_closing()
        await asyncio.wait_for(client_gone.wait(), timeout=3)
    finally:
        for writer in connections:
            writer.close()
        server.close()
        await server.wait_closed()


# --- a clip download (possibly a live stream) can be aborted ---------------

RADIO_URL = "https://radio.invalid/live.mp3?token=SECRET123"


def _endless_radio(monkeypatch):
    """Real fetch_bytes against a never-ending HTTP body."""
    from contextlib import asynccontextmanager

    from custom_components.reolink_talk import talk

    downloading = asyncio.Event()
    finished = asyncio.Event()

    async def chunks(size):
        downloading.set()
        try:
            while True:
                yield b"x"
                await asyncio.sleep(0.001)
        finally:
            finished.set()

    @asynccontextmanager
    async def get(url, allow_redirects=True):
        yield SimpleNamespace(
            status=200, content_length=None, raise_for_status=lambda: None, content=SimpleNamespace(iter_chunked=chunks)
        )

    monkeypatch.setattr(talk, "async_get_clientsession", lambda hass: SimpleNamespace(get=get))
    monkeypatch.setattr("homeassistant.components.media_player.async_process_play_media_url", lambda hass, url: url)
    return downloading, finished


@pytest.mark.parametrize("abort", ["media_stop", "media_pause", "removal"])
async def test_abort_during_clip_download_releases_the_entity(monkeypatch, talk_calls, abort):
    downloading, finished = _endless_radio(monkeypatch)
    player = _make_player()

    play = asyncio.create_task(player.async_play_media("music", RADIO_URL))
    await asyncio.wait_for(downloading.wait(), timeout=2)
    assert player._lock.locked()

    if abort == "removal":
        await asyncio.wait_for(player.async_will_remove_from_hass(), timeout=2)
    else:
        await getattr(player, f"async_{abort}")()
    await asyncio.wait_for(play, timeout=2)

    assert finished.is_set()  # the download itself was stopped
    assert not player._lock.locked()
    assert talk_calls == []
    assert player.state == MediaPlayerState.IDLE


async def test_clip_download_time_limit_logs_no_url(monkeypatch, talk_calls, caplog):
    from custom_components.reolink_talk import talk

    _endless_radio(monkeypatch)
    monkeypatch.setattr(talk, "CLIP_DOWNLOAD_TIMEOUT", 0.05)
    player = _make_player()

    with pytest.raises(talk.MediaFetchError, match="timed out"):
        await asyncio.wait_for(player.async_play_media("music", RADIO_URL), timeout=2)

    assert "play_media failed" in caplog.text
    assert "SECRET123" not in caplog.text
    assert "radio.invalid" not in caplog.text
    assert not player._lock.locked()
