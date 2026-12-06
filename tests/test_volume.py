"""Volume uses the official Reolink client's camera capabilities when available."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from reolink_aio.exceptions import ReolinkError

pytest.importorskip("homeassistant.components.media_player")

from homeassistant.config_entries import ConfigEntryState  # noqa: E402

from custom_components.reolink_talk.media_player import ReolinkTalkPlayer, ReolinkTarget  # noqa: E402


def _make_player(entry, *, use_general_volume=False) -> ReolinkTalkPlayer:
    target = ReolinkTarget("camera.invalid", None, None, 9000, "u", "p", "Camera", 2)
    hass = SimpleNamespace(config_entries=SimpleNamespace(async_get_entry=lambda entry_id: entry))
    player = ReolinkTalkPlayer(hass, "camera-entry", target, "Camera", use_general_volume=use_general_volume)
    player.entity_id = "media_player.test"
    player.async_write_ha_state = lambda: None
    return player


def _make_entry(*capabilities, camera_volume=None):
    api = SimpleNamespace(
        supported=lambda channel, capability: channel == 2 and capability in capabilities,
        set_volume=AsyncMock(),
        volume_speak=Mock(return_value=camera_volume),
        volume=Mock(return_value=camera_volume),
        baichuan=SimpleNamespace(register_callback=Mock(), unregister_callback=Mock()),
    )
    host = SimpleNamespace(api=api, async_register_update_cmd=Mock(), async_unregister_update_cmd=Mock())
    coordinator = SimpleNamespace(async_add_listener=Mock(return_value=Mock()))
    entry = SimpleNamespace(
        state=ConfigEntryState.LOADED,
        runtime_data=SimpleNamespace(host=host, device_coordinator=coordinator),
        async_on_state_change=Mock(return_value=Mock()),
    )
    return entry, api


@pytest.mark.parametrize(
    ("capabilities", "field", "use_general_volume"),
    [
        (("volume", "volume_speak"), "volume_speak", False),
        (("volume", "volume_speak"), "volume_speak", True),
        (("volume",), "volume", True),
    ],
)
async def test_volume_uses_camera_with_no_additional_software_attenuation(capabilities, field, use_general_volume):
    entry, api = _make_entry(*capabilities)
    player = _make_player(entry, use_general_volume=use_general_volume)

    await player.async_set_volume_level(0.4)

    api.set_volume.assert_awaited_once_with(2, **{field: 40})
    assert player.volume_level == 0.4
    assert player._software_volume() == 1


async def test_general_volume_is_not_written_unless_the_option_is_on():
    """Without a talk volume, the general speaker volume (which may also set
    siren/alarm loudness) is left alone; software attenuation applies."""
    entry, api = _make_entry("volume", camera_volume=30)
    player = _make_player(entry)

    await player.async_set_volume_level(0.4)

    api.set_volume.assert_not_awaited()
    assert player.volume_level == 0.4
    assert player._software_volume() == 0.4


async def test_general_volume_is_not_read_into_the_slider_unless_the_option_is_on():
    entry, api = _make_entry("volume", camera_volume=30)
    player = _make_player(entry)
    player._probe_ability = AsyncMock()

    await player.async_added_to_hass()
    for update in (
        api.baichuan.register_callback.call_args.args[1],
        entry.runtime_data.device_coordinator.async_add_listener.call_args.args[0],
    ):
        update()

    api.volume.assert_not_called()
    assert player.volume_level == 1
    assert player._software_volume() == 1


@pytest.mark.parametrize("entry", [None, SimpleNamespace(state=ConfigEntryState.NOT_LOADED)])
async def test_volume_uses_software_if_camera_integration_is_unavailable(entry):
    player = _make_player(entry)

    await player.async_set_volume_level(0)

    assert player.volume_level == 0
    assert player._software_volume() == 0


async def test_volume_uses_software_if_camera_rejects_hardware_change():
    entry, api = _make_entry("volume_speak")
    player = _make_player(entry)
    await player.async_set_volume_level(0.5)
    assert player._software_volume() == 1

    api.set_volume.side_effect = ReolinkError("camera rejected the update")
    await player.async_set_volume_level(0.4)

    api.set_volume.assert_awaited_with(2, volume_speak=40)
    assert player._software_volume() == 0.4


@pytest.mark.parametrize(
    ("capabilities", "field", "initial", "use_general_volume"),
    [(("volume", "volume_speak"), "volume_speak", 32, False), (("volume",), "volume", 0, True)],
)
async def test_player_reads_camera_volume_at_startup_and_on_camera_updates(
    capabilities, field, initial, use_general_volume
):
    entry, api = _make_entry(*capabilities, camera_volume=initial)
    player = _make_player(entry, use_general_volume=use_general_volume)
    player._probe_ability = AsyncMock()

    await player.async_added_to_hass()

    assert player.volume_level == initial / 100
    assert player._software_volume() == 1
    read_volume = getattr(api, field)
    read_volume.assert_called_with(2)
    api.set_volume.assert_not_awaited()

    push_update = api.baichuan.register_callback.call_args.args[1]
    read_volume.return_value = 64
    push_update()
    assert player.volume_level == 0.64

    coordinator = entry.runtime_data.device_coordinator
    poll_update = coordinator.async_add_listener.call_args.args[0]
    read_volume.return_value = 45
    poll_update()
    assert player.volume_level == 0.45

    entry.state = ConfigEntryState.UNLOAD_IN_PROGRESS
    entry.async_on_state_change.call_args.args[0]()
    coordinator.async_add_listener.return_value.assert_called_once_with()
    entry.runtime_data.host.async_unregister_update_cmd.assert_called_once_with("GetAudioCfg", 2)
    api.baichuan.unregister_callback.assert_called_once()


async def test_camera_updates_do_not_overwrite_pending_slider_changes():
    entry, api = _make_entry("volume_speak", camera_volume=35)
    player = _make_player(entry)
    player._sync_camera_volume()
    writing = asyncio.Event()
    release = asyncio.Event()

    async def write(channel, *, volume_speak):
        writing.set()
        await release.wait()
        api.volume_speak.return_value = volume_speak

    api.set_volume.side_effect = write
    first = asyncio.create_task(player.async_set_volume_level(0.5))
    await writing.wait()
    second = asyncio.create_task(player.async_set_volume_level(0.72))
    await asyncio.sleep(0)
    player._sync_camera_volume()
    assert player.volume_level == 0.72

    release.set()
    await asyncio.gather(first, second)
    api.set_volume.assert_awaited_with(2, volume_speak=72)
    assert player.volume_level == 0.72


async def test_camera_report_after_failed_write_restores_hardware_volume():
    """One failed write must not leave software mode stuck: the next camera
    report (even with an unchanged value) restores hardware mode and shows
    the camera's real value."""
    entry, api = _make_entry("volume_speak", camera_volume=50)
    player = _make_player(entry)
    player._sync_camera_volume()
    api.set_volume.side_effect = TimeoutError()

    await player.async_set_volume_level(0.4)
    assert player.volume_level == 0.4
    assert player._software_volume() == 0.4  # until the camera reports again

    player._sync_camera_volume()  # poll/push with the unchanged value 50
    assert player.volume_level == 0.5
    assert player._software_volume() == 1

    api.volume_speak.return_value = 45
    player._sync_camera_volume()
    assert player.volume_level == 0.45
    assert player._software_volume() == 1


async def test_camera_reload_restores_authoritative_volume_even_if_it_did_not_change():
    entry, old_api = _make_entry("volume_speak", camera_volume=35)
    player = _make_player(entry)
    player._bind_camera_volume()
    assert player.volume_level == 0.35
    assert player._software_volume() == 1

    entry.state = ConfigEntryState.UNLOAD_IN_PROGRESS
    player._bind_camera_volume()
    await player.async_set_volume_level(0.2)
    old_api.set_volume.assert_not_awaited()
    assert player.volume_level == 0.2
    assert player._software_volume() == 0.2

    replacement, new_api = _make_entry("volume_speak", camera_volume=35)
    entry.runtime_data = replacement.runtime_data
    entry.state = ConfigEntryState.LOADED
    player._bind_camera_volume()
    new_api.set_volume.assert_not_awaited()
    assert player.volume_level == 0.35
    assert player._software_volume() == 1


@pytest.mark.parametrize("write_fails", [False, True])
async def test_old_camera_write_cannot_settle_volume_after_reload(write_fails):
    entry, old_api = _make_entry("volume_speak", camera_volume=35)
    player = _make_player(entry)
    player._bind_camera_volume()
    writing = asyncio.Event()
    release = asyncio.Event()

    async def write(*args, **kwargs):
        writing.set()
        await release.wait()
        if write_fails:
            raise ReolinkError("old connection stopped")

    old_api.set_volume.side_effect = write
    request = asyncio.create_task(player.async_set_volume_level(0.2))
    await writing.wait()
    entry.state = ConfigEntryState.UNLOAD_IN_PROGRESS
    player._bind_camera_volume()
    replacement, new_api = _make_entry("volume_speak", camera_volume=55)
    entry.runtime_data = replacement.runtime_data
    entry.state = ConfigEntryState.LOADED
    player._bind_camera_volume()

    release.set()
    await request

    new_api.set_volume.assert_not_awaited()
    assert player.volume_level == 0.55
    assert player._software_volume() == 1


async def test_failed_last_write_falls_back_until_the_camera_reports_again():
    entry, api = _make_entry("volume_speak", camera_volume=35)
    player = _make_player(entry)
    player._sync_camera_volume()
    writing = asyncio.Event()
    release = asyncio.Event()

    async def write(channel, *, volume_speak):
        if volume_speak == 20:
            raise ReolinkError("camera rejected the update")
        writing.set()
        await release.wait()
        api.volume_speak.return_value = volume_speak
        player._sync_camera_volume()

    api.set_volume.side_effect = write
    first = asyncio.create_task(player.async_set_volume_level(0.6))
    await writing.wait()
    last = asyncio.create_task(player.async_set_volume_level(0.2))
    await asyncio.sleep(0)
    release.set()
    await asyncio.gather(first, last)
    assert player.volume_level == 0.2
    assert player._software_volume() == 0.2

    # The next camera report shows the camera's real value in hardware mode.
    player._sync_camera_volume()
    assert api.volume_speak(2) == 60
    assert player.volume_level == 0.6
    assert player._software_volume() == 1


async def test_canceling_the_latest_slider_step_preserves_the_previous_pending_request():
    entry, api = _make_entry("volume_speak", camera_volume=35)
    player = _make_player(entry)
    player._sync_camera_volume()
    writing = asyncio.Event()
    release = asyncio.Event()

    async def write(channel, *, volume_speak):
        writing.set()
        await release.wait()
        api.volume_speak.return_value = volume_speak

    api.set_volume.side_effect = write
    first = asyncio.create_task(player.async_set_volume_level(0.35))
    await writing.wait()
    previous = asyncio.create_task(player.async_set_volume_level(0.72))
    newest = asyncio.create_task(player.async_set_volume_level(0.80))
    await asyncio.sleep(0)
    newest.cancel()
    with pytest.raises(asyncio.CancelledError):
        await newest
    assert player.volume_level == 0.72

    release.set()
    await asyncio.gather(first, previous)

    api.set_volume.assert_awaited_with(2, volume_speak=72)
    assert player.volume_level == 0.72


async def test_camera_without_cached_speaker_field_does_not_fail_volume_binding():
    entry, api = _make_entry("volume")
    api.volume.side_effect = KeyError("volume")
    player = _make_player(entry, use_general_volume=True)
    player._bind_camera_volume()

    assert player.volume_level == 1
    api.set_volume.assert_not_awaited()


async def test_unbind_does_not_turn_the_camera_level_into_software_gain():
    """While the core Reolink entry is unloaded/reloading, the camera still
    applies its own volume: the level shown (from the camera) must not be
    applied again in software (camera 30 -> 0.09 otherwise)."""
    entry, _api = _make_entry("volume_speak", camera_volume=30)
    player = _make_player(entry)
    player._bind_camera_volume()
    assert player._software_volume() == 1

    entry.state = ConfigEntryState.UNLOAD_IN_PROGRESS
    player._bind_camera_volume()  # unbinds
    assert player.volume_level == 0.3
    assert player._software_volume() == 1

    await player.async_set_volume_level(0.5)  # the user moves the slider
    assert player._software_volume() == 0.5

    replacement, _ = _make_entry("volume_speak", camera_volume=30)
    entry.runtime_data = replacement.runtime_data
    entry.state = ConfigEntryState.LOADED
    player._bind_camera_volume()
    assert player.volume_level == 0.3
    assert player._software_volume() == 1


@pytest.mark.parametrize("bad_value", ["loud", object(), float("nan")])
async def test_camera_push_callback_never_raises(bad_value, caplog):
    """reolink_aio calls push callbacks without try/except: an error here would
    skip the core integration's own callbacks for that push."""
    entry, api = _make_entry("volume_speak", camera_volume=30)
    player = _make_player(entry)
    player._bind_camera_volume()
    push_update = api.baichuan.register_callback.call_args.args[1]

    api.volume_speak.return_value = bad_value
    push_update()  # must not raise

    assert player.volume_level == 0.3
    assert "loud" not in caplog.text
