"""Set the integration up inside a real Home Assistant instance.

Runs only when pytest-homeassistant-custom-component is installed
(requirements-test-ha.txt); the lightweight unit-test environments skip it.
Guards against HA API drift (entity platform callbacks, options flow,
service registration/validation) that pure mocks cannot see.
"""

from __future__ import annotations

import asyncio
import logging
import shutil
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

pytest.importorskip("pytest_homeassistant_custom_component")

from homeassistant.components.media_player import (  # noqa: E402
    DOMAIN as MP_DOMAIN,
    MediaPlayerEntityFeature,
)
from homeassistant.core import HomeAssistant, callback  # noqa: E402
from homeassistant.helpers.event import async_track_state_change_event  # noqa: E402
from homeassistant.data_entry_flow import FlowResultType  # noqa: E402
from pytest_homeassistant_custom_component.common import MockConfigEntry  # noqa: E402

from custom_components.reolink_talk.const import (  # noqa: E402
    CONF_CHANNEL,
    CONF_REOLINK_ENTRY_IDS,
    CONF_USE_GENERAL_VOLUME,
    DOMAIN,
)
from custom_components.reolink_talk.talk import TalkAbility  # noqa: E402

ENTITY_ID = "media_player.reolink_talk_ausfahrt"
ABILITY = TalkAbility(
    duplex="FDX",
    audio_stream_mode="mixAudioStream",
    audio_type="adpcm",
    priority=None,
    sample_rate=16000,
    sample_precision=16,
    length_per_encoder=1024,
    sound_track="mono",
)
EXPECTED_FEATURES = (
    MediaPlayerEntityFeature.PLAY_MEDIA
    | MediaPlayerEntityFeature.VOLUME_SET
    | MediaPlayerEntityFeature.BROWSE_MEDIA
    | MediaPlayerEntityFeature.STOP
    | MediaPlayerEntityFeature.PLAY
    | MediaPlayerEntityFeature.PAUSE
    | MediaPlayerEntityFeature.MEDIA_ANNOUNCE
)


@pytest.fixture
async def setup_integration(hass: HomeAssistant, enable_custom_integrations: None):
    """Set up reolink_talk against a (mocked) official reolink config entry."""
    reolink_entry = MockConfigEntry(
        domain="reolink",
        title="Ausfahrt",
        data={
            "host": "127.0.0.1",
            "username": "user",
            "password": "pass",
            "port": 443,
            "use_https": True,
            "baichuan_port": 9000,
        },
    )
    reolink_entry.add_to_hass(hass)

    entry = MockConfigEntry(domain=DOMAIN, title="Reolink Talk", data={}, options={})
    entry.add_to_hass(hass)

    # reolink_talk depends on the core "reolink" integration; keep it offline.
    with (
        patch("homeassistant.components.reolink.async_setup_entry", AsyncMock(return_value=True)),
        patch("homeassistant.components.reolink.async_unload_entry", AsyncMock(return_value=True)),
        patch("homeassistant.components.reolink.async_migrate_entry", AsyncMock(return_value=True), create=True),
        patch(
            "custom_components.reolink_talk.media_player.ReolinkTalkPlayer._probe_ability",
            AsyncMock(return_value=ABILITY),
        ),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        yield entry
        # Unload while the reolink patches are still active, otherwise the
        # harness teardown runs the real reolink unload against the mock entry.
        assert await hass.config_entries.async_unload(entry.entry_id)
        await hass.config_entries.async_unload(reolink_entry.entry_id)
        await hass.async_block_till_done()


async def test_entity_created_with_expected_features(hass: HomeAssistant, setup_integration):
    state = hass.states.get(ENTITY_ID)
    assert state is not None, "media_player entity was not created"
    assert state.state == "idle"
    assert state.attributes["supported_features"] == EXPECTED_FEATURES
    assert state.attributes["device_class"] == "speaker"


async def test_card_controls_are_accepted_by_ha(hass: HomeAssistant, setup_integration):
    """Cards call media_play_pause unconditionally; HA accepts it only with PLAY and PAUSE."""
    for service in ("media_play_pause", "media_play", "media_stop", "media_pause"):
        await hass.services.async_call(MP_DOMAIN, service, {"entity_id": ENTITY_ID}, blocking=True)
    assert hass.states.get(ENTITY_ID).state == "idle"


async def test_options_flow_opens(hass: HomeAssistant, setup_integration):
    """OptionsFlow without a config_entry constructor argument (HA >= 2024.11 pattern)."""
    result = await hass.config_entries.options.async_init(setup_integration.entry_id)
    assert result["type"] == FlowResultType.FORM
    assert result["step_id"] == "init"


async def test_options_flow_general_volume_switch_defaults_off_and_is_saved(hass: HomeAssistant, setup_integration):
    result = await hass.config_entries.options.async_init(setup_integration.entry_id)
    schema = result["data_schema"].schema
    [key] = [k for k in schema if k == CONF_USE_GENERAL_VOLUME]
    assert key.default() is False

    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {CONF_REOLINK_ENTRY_IDS: [], CONF_CHANNEL: 0, CONF_USE_GENERAL_VOLUME: True},
    )
    assert result["type"] == FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    assert setup_integration.options[CONF_USE_GENERAL_VOLUME] is True


async def test_no_ha_deprecation_warnings(hass: HomeAssistant, setup_integration, caplog):
    """HA reports deprecated API usage through warnings naming the integration."""
    markers = ("deprecat", "will stop working", "detected that custom integration")
    offenders = [
        rec.getMessage()
        for rec in (*caplog.get_records("setup"), *caplog.records)
        if rec.levelno >= logging.WARNING
        and "reolink_talk" in rec.getMessage()
        and any(m in rec.getMessage().lower() for m in markers)
    ]
    assert not offenders, "\n".join(offenders)


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="requires FFmpeg")
@pytest.mark.parametrize("stop_case", ["music", "announcement", "replacement"])
async def test_http_music_can_pause_announce_resume_and_stop(hass: HomeAssistant, setup_integration, stop_case):
    ffmpeg = await asyncio.create_subprocess_exec(
        "ffmpeg",
        "-loglevel",
        "error",
        "-f",
        "lavfi",
        "-i",
        "sine=d=10",
        "-f",
        "mp3",
        "pipe:1",
        stdout=asyncio.subprocess.PIPE,
    )
    mp3, _ = await ffmpeg.communicate()
    assert ffmpeg.returncode == 0
    close_http = asyncio.Event()

    async def chunks(size):
        for offset in range(0, len(mp3), size):
            yield mp3[offset : offset + size]
        await close_http.wait()

    requests = 0
    closed = asyncio.Event()

    @asynccontextmanager
    async def get_stream(*args, **kwargs):
        nonlocal requests
        requests += 1
        try:
            yield SimpleNamespace(
                content=SimpleNamespace(iter_chunked=chunks),
                raise_for_status=lambda: None,
            )
        finally:
            closed.set()

    first_frame = asyncio.Event()
    stopped = asyncio.Event()
    idle = asyncio.Event()
    closing = asyncio.Event()
    finish_stop = asyncio.Event()
    finish_stop.set()

    @callback
    def state_changed(event):
        if (new_state := event.data["new_state"]) is not None and new_state.state == "idle":
            idle.set()

    unsubscribe = async_track_state_change_event(hass, [ENTITY_ID], state_changed)

    async def send_command(*, cmd_id, **kwargs):
        if cmd_id == 11:
            closing.set()
            await finish_stop.wait()
            stopped.set()

    bc = SimpleNamespace(send=send_command)
    camera_api = SimpleNamespace(
        supported=lambda ch, capability: capability == "volume_speak",
        set_volume=AsyncMock(),
        volume_speak=lambda channel: 50,
    )
    [camera_entry] = hass.config_entries.async_entries("reolink")
    camera_entry.runtime_data = SimpleNamespace(host=SimpleNamespace(api=camera_api))
    clip_started = asyncio.Event()
    clip_states = []

    async def play_announcement(_media, *, cancel):
        clip_states.append(hass.states.get(ENTITY_ID).state)
        if play_clip.await_count == 3:
            clip_started.set()
            await cancel.wait()

    try:
        with (
            patch(
                "custom_components.reolink_talk.media_player.ReolinkTalkPlayer._resolve_media_bytes",
                AsyncMock(return_value=b"announcement"),
            ),
            patch(
                "custom_components.reolink_talk.media_player.ReolinkTalkPlayer._play_bytes",
                AsyncMock(side_effect=play_announcement),
            ) as play_clip,
            patch(
                "custom_components.reolink_talk.talk.async_get_clientsession",
                return_value=SimpleNamespace(get=get_stream),
            ),
            patch(
                "custom_components.reolink_talk.media_player.ReolinkTalkPlayer._logged_in_talk_host",
                AsyncMock(return_value=SimpleNamespace(baichuan=bc)),
            ),
            patch(
                "custom_components.reolink_talk.talk.send_talk_binary",
                AsyncMock(side_effect=lambda *args, **kwargs: first_frame.set()),
            ),
        ):

            async def start_music():
                await asyncio.wait_for(
                    hass.services.async_call(
                        MP_DOMAIN,
                        "play_media",
                        {
                            "entity_id": ENTITY_ID,
                            "media_content_id": "http://ma.example.test/flow.mp3",
                            "media_content_type": "music",
                            "enqueue": "replace",
                        },
                        blocking=True,
                    ),
                    timeout=1,
                )

            await start_music()
            await asyncio.wait_for(first_frame.wait(), timeout=3)
            assert hass.states.get(ENTITY_ID).state == "playing"
            await asyncio.wait_for(
                hass.services.async_call(
                    MP_DOMAIN,
                    "volume_set",
                    {"entity_id": ENTITY_ID, "volume_level": 0.5},
                    blocking=True,
                ),
                timeout=1,
            )
            camera_api.set_volume.assert_awaited_once_with(0, volume_speak=50)
            assert hass.states.get(ENTITY_ID).attributes["volume_level"] == 0.5
            assert hass.states.get(ENTITY_ID).state == "playing"
            assert not close_http.is_set()

            async def control(service):
                await asyncio.wait_for(
                    hass.services.async_call(
                        MP_DOMAIN,
                        service,
                        {"entity_id": ENTITY_ID},
                        blocking=True,
                    ),
                    timeout=2,
                )

            async def announce():
                await asyncio.wait_for(
                    hass.services.async_call(
                        MP_DOMAIN,
                        "play_media",
                        {
                            "entity_id": ENTITY_ID,
                            "media_content_id": "http://ma.example.test/announcement.mp3",
                            "media_content_type": "music",
                            "announce": True,
                        },
                        blocking=True,
                    ),
                    timeout=2,
                )

            await control("media_pause")
            await asyncio.wait_for(stopped.wait(), timeout=1)
            assert hass.states.get(ENTITY_ID).state == "paused"
            assert not closed.is_set()

            first_frame.clear()
            await announce()
            assert hass.states.get(ENTITY_ID).state == "paused"
            assert not first_frame.is_set()

            await control("media_play")
            await asyncio.wait_for(first_frame.wait(), timeout=2)
            assert hass.states.get(ENTITY_ID).state == "playing"

            stopped.clear()
            first_frame.clear()
            await announce()
            await asyncio.wait_for(stopped.wait(), timeout=1)
            await asyncio.wait_for(first_frame.wait(), timeout=2)
            assert play_clip.await_count == 2
            assert hass.states.get(ENTITY_ID).state == "playing"
            assert requests == 1

            stopped.clear()
            first_frame.clear()
            if stop_case == "announcement":
                announcement = asyncio.create_task(announce())
                try:
                    await asyncio.wait_for(clip_started.wait(), timeout=1)
                    await control("media_stop")
                finally:
                    await announcement
            elif stop_case == "replacement":
                closing.clear()
                finish_stop.clear()
                await start_music()
                await asyncio.wait_for(closing.wait(), timeout=1)
                stop = asyncio.create_task(control("media_stop"))
                try:
                    await asyncio.wait_for(idle.wait(), timeout=1)
                    assert not stop.done()
                finally:
                    finish_stop.set()
                    await stop
            else:
                await control("media_stop")
            await asyncio.wait_for(stopped.wait(), timeout=1)
            await asyncio.wait_for(idle.wait(), timeout=1)
            assert closed.is_set()
            assert clip_states == (
                ["paused", "playing", "playing"] if stop_case == "announcement" else ["paused", "playing"]
            )

            first_frame.clear()
            await control("media_play")
            assert hass.states.get(ENTITY_ID).state == "idle"
            assert not first_frame.is_set()
            assert requests == 1
    finally:
        finish_stop.set()
        unsubscribe()
        close_http.set()


async def test_http_pause_before_first_audio_can_resume_without_reopening_source(
    hass: HomeAssistant, setup_integration
):
    pcm = asyncio.StreamReader()
    reading = asyncio.Event()
    source_closed = asyncio.Event()
    sent = asyncio.Event()
    read = pcm.read

    async def tracked_read(size):
        reading.set()
        return await read(size)

    pcm.read = tracked_read

    @asynccontextmanager
    async def stream(*args, **kwargs):
        try:
            yield pcm
        finally:
            source_closed.set()

    camera = SimpleNamespace(send=AsyncMock())

    async def control(service, **data):
        await asyncio.wait_for(
            hass.services.async_call(MP_DOMAIN, service, {"entity_id": ENTITY_ID, **data}, blocking=True),
            timeout=2,
        )

    with (
        patch("custom_components.reolink_talk.media_player.stream_pcm", side_effect=stream) as open_stream,
        patch(
            "custom_components.reolink_talk.media_player.ReolinkTalkPlayer._logged_in_talk_host",
            AsyncMock(return_value=SimpleNamespace(baichuan=camera)),
        ),
        patch(
            "custom_components.reolink_talk.talk.send_talk_binary",
            AsyncMock(side_effect=lambda *args, **kwargs: sent.set()),
        ),
    ):
        try:
            await control(
                "play_media",
                media_content_id="http://ma.example.test/flow.mp3",
                media_content_type="music",
                enqueue="replace",
            )
            await asyncio.wait_for(reading.wait(), timeout=1)
            await control("media_pause")
            assert hass.states.get(ENTITY_ID).state == "paused"
            camera.send.assert_not_awaited()

            pcm.feed_data(bytes(2048))
            await asyncio.sleep(0)
            assert not sent.is_set()
            assert not source_closed.is_set()

            await control("media_play")
            await asyncio.wait_for(sent.wait(), timeout=1)
            assert hass.states.get(ENTITY_ID).state == "playing"
            open_stream.assert_called_once()
        finally:
            await control("media_stop")
        assert source_closed.is_set()
        assert hass.states.get(ENTITY_ID).state == "idle"
