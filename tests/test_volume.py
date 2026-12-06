"""Volume uses the official Reolink client's camera capabilities when available."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from reolink_aio.exceptions import ReolinkError

pytest.importorskip("homeassistant.components.media_player")

from custom_components.reolink_talk.media_player import ReolinkTalkPlayer, ReolinkTarget  # noqa: E402


def _make_player(entry) -> ReolinkTalkPlayer:
    target = ReolinkTarget("camera.invalid", None, None, 9000, "u", "p", "Camera", 2)
    hass = SimpleNamespace(config_entries=SimpleNamespace(async_get_entry=lambda entry_id: entry))
    player = ReolinkTalkPlayer(hass, "camera-entry", target, "Camera")
    player.entity_id = "media_player.test"
    player.async_write_ha_state = lambda: None
    return player


def _make_entry(*capabilities, error=None):
    api = SimpleNamespace(
        supported=lambda channel, capability: channel == 2 and capability in capabilities,
        set_volume=AsyncMock(side_effect=error),
    )
    return SimpleNamespace(runtime_data=SimpleNamespace(host=SimpleNamespace(api=api))), api


@pytest.mark.parametrize(
    ("capabilities", "field"),
    [(("volume", "volume_speak"), "volume_speak"), (("volume",), "volume")],
)
async def test_volume_uses_camera_with_no_additional_software_attenuation(capabilities, field):
    entry, api = _make_entry(*capabilities)
    player = _make_player(entry)

    await player.async_set_volume_level(0.4)

    api.set_volume.assert_awaited_once_with(2, **{field: 40})
    assert player.volume_level == 0.4
    assert player._software_volume() == 1


@pytest.mark.parametrize("entry", [None, SimpleNamespace()])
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
