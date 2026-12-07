from __future__ import annotations

import asyncio
import logging
import math
from collections.abc import Callable
from contextlib import aclosing
from dataclasses import dataclass, field
from urllib.parse import urlsplit

from homeassistant.components.media_player import (
    MediaPlayerDeviceClass,
    MediaPlayerEntity,
    MediaPlayerEntityFeature,
    MediaPlayerState,
)
from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import (
    CONF_CHANNEL,
    CONF_REOLINK_ENTRY_IDS,
    CONF_USE_GENERAL_VOLUME,
    DEFAULT_CHANNEL,
    DEFAULT_USE_GENERAL_VOLUME,
    DOMAIN,
)
from .talk import (
    ffmpeg_to_pcm_s16le,
    fetch_bytes,
    ima_adpcm_encode_dvi_blocks,
    parse_talk_ability,
    stream_adpcm,
    stream_pcm,
    talk_playback,
)
from .util import local_media_candidates, read_first_file

_LOGGER = logging.getLogger(__name__)

# Upper bound for logging out a dropped talk Host. The entity lock is held
# meanwhile; a dead camera must not block the next announcement for long.
TALK_HOST_LOGOUT_TIMEOUT = 5.0
# Upper bound for entity removal waiting on a running announcement to close
# its talk session (which may itself drop the Host, see above).
REMOVAL_LOCK_TIMEOUT = TALK_HOST_LOGOUT_TIMEOUT + 5.0
# What reaching into the core Reolink integration's internals (runtime_data,
# its host/coordinator and reolink_aio client) raises when they change shape.
# Hardware volume is then skipped and the software volume used instead.
_INTERNAL_ERRORS = (AttributeError, KeyError, TypeError)


@dataclass(frozen=True)
class ReolinkTarget:
    host: str
    http_port: int | None
    use_https: bool | None
    port: int
    username: str
    password: str
    title: str
    channel: int


@dataclass
class _MusicPlayback:
    ready: asyncio.Event = field(default_factory=asyncio.Event)
    task: asyncio.Task[None] | None = None
    segment: asyncio.Task[None] | None = None
    paused: bool = False
    started: bool = False


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    reolink_entry_ids: list[str] = entry.options.get(CONF_REOLINK_ENTRY_IDS, [])
    if not reolink_entry_ids:
        # Be resilient: on first install or after entry migrations, options can
        # be empty. Default to all loaded Reolink config entries.
        reolink_entry_ids = [e.entry_id for e in hass.config_entries.async_entries("reolink")]
    channel: int = int(entry.options.get(CONF_CHANNEL, DEFAULT_CHANNEL))
    use_general_volume = bool(entry.options.get(CONF_USE_GENERAL_VOLUME, DEFAULT_USE_GENERAL_VOLUME))

    reolink_entries = {e.entry_id: e for e in hass.config_entries.async_entries("reolink")}

    entities: list[ReolinkTalkPlayer] = []
    for reolink_entry_id in reolink_entry_ids:
        re_entry = reolink_entries.get(reolink_entry_id)
        if re_entry is None:
            continue
        # Human-friendly name. The entity_id is controlled by the entity registry
        # (unique_id), so changing the name will not break existing installs.
        title = re_entry.title or reolink_entry_id
        mp_name = f"Reolink Talk {title}"
        data = re_entry.data
        try:
            target = ReolinkTarget(
                host=data["host"],
                http_port=data.get("port"),
                use_https=data.get("use_https"),
                port=int(data.get("baichuan_port", 9000)),
                username=data["username"],
                password=data["password"],
                title=re_entry.title,
                channel=channel,
            )
        except KeyError:
            continue
        entities.append(
            ReolinkTalkPlayer(hass, reolink_entry_id, target, mp_name, use_general_volume=use_general_volume)
        )

    async_add_entities(entities, update_before_add=False)


class ReolinkTalkPlayer(MediaPlayerEntity):
    # Add BROWSE_MEDIA because some frontend pickers filter to "browsable"
    # players even though we only need PLAY_MEDIA for TTS/MP3 playback.
    _attr_supported_features = (
        MediaPlayerEntityFeature.PLAY_MEDIA
        | MediaPlayerEntityFeature.VOLUME_SET
        | MediaPlayerEntityFeature.BROWSE_MEDIA
        | MediaPlayerEntityFeature.STOP
        | MediaPlayerEntityFeature.PLAY
        | MediaPlayerEntityFeature.PAUSE
        | MediaPlayerEntityFeature.MEDIA_ANNOUNCE
    )
    _attr_media_content_type = None
    _attr_icon = "mdi:cctv"
    _attr_state = MediaPlayerState.IDLE
    # Some UI target pickers filter media_players to "speaker"-like devices.
    _attr_device_class = MediaPlayerDeviceClass.SPEAKER

    def __init__(
        self,
        hass: HomeAssistant,
        reolink_entry_id: str,
        target: ReolinkTarget,
        mp_name: str,
        *,
        use_general_volume: bool = DEFAULT_USE_GENERAL_VOLUME,
    ) -> None:
        self.hass = hass
        # Off: only the camera's talk volume (volume_speak) is used, never its
        # general speaker volume, which may also set siren/alarm loudness.
        self._volume_settings = ("volume_speak", "volume") if use_general_volume else ("volume_speak",)
        self._reolink_entry_id = reolink_entry_id
        self._target = target
        # Keep entity_id stable and automation-friendly by controlling the base name.
        # This is intentionally aligned to the user's previous YAML media_player names.
        self._attr_name = mp_name
        self._attr_unique_id = f"{DOMAIN}:{reolink_entry_id}:{target.channel}"
        self._attr_volume_level = 1.0
        self._lock = asyncio.Lock()
        self._volume_lock = asyncio.Lock()
        self._hardware_volume_active = False
        # True while the shown level was reported by the camera (not set by the
        # user): the camera applies it, so software gain must stay 1.0 even
        # when hardware mode is off (core Reolink entry unloaded/reloading).
        self._level_from_camera = False
        self._last_camera_volume: int | None = None
        self._settled_volume = 1.0
        self._volume_requests: dict[object, float] = {}
        self._unsubscribe_camera_volume: Callable[[], None] | None = None
        self._last_ability = None
        # Set while an announcement is streaming; setting it aborts playback.
        self._cancel_playback: asyncio.Event | None = None
        self._music: _MusicPlayback | None = None
        self._music_tasks: set[asyncio.Task[None]] = set()
        self._pending_clips = 0
        # Keep the Baichuan connection warm after the startup capability probe.
        # Creating and logging into a new Host for every short announcement was
        # a significant part of the audible start delay.
        self._talk_host = None
        # Set on removal: queued and later play_media calls do nothing.
        self._removed = False

    async def async_added_to_hass(self) -> None:
        if (entry := self.hass.config_entries.async_get_entry(self._reolink_entry_id)) is not None:
            self.async_on_remove(self._unbind_camera_volume)
            try:
                self.async_on_remove(entry.async_on_state_change(self._bind_camera_volume))
            except _INTERNAL_ERRORS as err:
                _LOGGER.debug("Camera volume sync unavailable on %s (%s)", self.entity_id, type(err).__name__)
            self._bind_camera_volume()

        # Lightweight, best-effort probe to decide if the camera supports talk.
        # We keep the entity available even if the probe fails (camera offline),
        # but if the camera explicitly reports a non-ADPCM talk type, we mark it
        # unavailable to avoid confusion.
        # Held under the entity lock so an early play_media cannot share the
        # half-set-up Host with the probe; it waits until the probe is done.
        async with self._lock:
            try:
                await self._probe_ability(timeout_s=3.0)
            except Exception:
                # Offline or transient failure; do not mark unavailable.
                await self._drop_talk_host()

    async def async_will_remove_from_hass(self) -> None:
        """Cancel playback and release the warm Baichuan session on unload.

        Waits (bounded) for the running announcement to close its talk session
        first: logging out underneath it would let its closing cmd 11 log in
        again on a new connection that nobody owns.
        """
        self._removed = True
        self._stop_music()
        if self._cancel_playback is not None:
            self._cancel_playback.set()
        locked = False
        try:
            async with asyncio.timeout(REMOVAL_LOCK_TIMEOUT):
                await self._wait_for_music_stop()
                await self._lock.acquire()
            locked = True
        except TimeoutError:
            _LOGGER.debug("Removal of %s: announcement did not stop in time, logging out anyway", self.entity_id)
        try:
            await self._drop_talk_host()
        finally:
            if locked:
                self._lock.release()

    async def _drop_talk_host(self) -> None:
        """Forget the kept Host and log it out (best effort, time-bounded).

        reolink_aio refuses a new login on the same Host within 15 s of the
        last attempt. Dropping the Host means the next play builds a fresh one
        and logs in at once instead of failing for those 15 s.
        """
        host, self._talk_host = self._talk_host, None
        if host is None:
            return

        async def logout() -> None:
            try:
                async with asyncio.timeout(TALK_HOST_LOGOUT_TIMEOUT):
                    await host.logout()
            except Exception as err:  # best-effort cleanup, also covers the timeout
                _LOGGER.debug("Logout of dropped talk session on %s failed: %s", self.entity_id, type(err).__name__)
            finally:
                # reolink_aio closes the connection only at the end of a logout
                # of a logged-in session: a cut-short logout, or a login that
                # never finished (logout() is then a no-op), would leave the
                # socket open. Closing an already closed transport is harmless.
                self._close_talk_socket(host)

        # The Host is no longer referenced: if the caller is cancelled now
        # (a clip interrupting music, removal), the logout must still finish,
        # or the session would stay logged in with nobody owning it.
        task = asyncio.create_task(logout())
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError:
            await task
            raise

    def _close_talk_socket(self, host) -> None:
        """Close the Baichuan transport of a dropped Host (best effort, no wait)."""
        connection = getattr(getattr(host, "baichuan", None), "_connection", None)
        transport = getattr(connection, "_transport", None)
        if transport is None:
            return
        try:
            transport.close()
        except Exception as err:
            _LOGGER.debug("Closing talk socket on %s failed: %s", self.entity_id, type(err).__name__)

    async def async_browse_media(self, media_content_type=None, media_content_id=None):
        """Expose the standard HA media-source tree (includes TTS providers)."""
        from homeassistant.components import media_source

        # No custom filter here: we explicitly want to keep TTS providers visible
        # in the media browser for this player.
        return await media_source.async_browse_media(self.hass, media_content_id)

    @callback
    def _unbind_camera_volume(self) -> None:
        unsubscribe, self._unsubscribe_camera_volume = self._unsubscribe_camera_volume, None
        self._last_camera_volume = None
        self._hardware_volume_active = False
        if unsubscribe is not None:
            try:
                unsubscribe()
            except _INTERNAL_ERRORS as err:
                _LOGGER.debug("Camera volume unbind on %s failed (%s)", self.entity_id, type(err).__name__)

    def _undo_all(self, undo: list[Callable[[], object]]) -> None:
        """Run registration undos newest first; one failing does not stop the rest."""
        for step in reversed(undo):
            try:
                step()
            except _INTERNAL_ERRORS as err:
                _LOGGER.debug("Camera volume unbind on %s failed (%s)", self.entity_id, type(err).__name__)

    @callback
    def _bind_camera_volume(self) -> None:
        self._unbind_camera_volume()
        entry = self.hass.config_entries.async_get_entry(self._reolink_entry_id)
        if entry is None or entry.state is not ConfigEntryState.LOADED:
            return
        if (data := getattr(entry, "runtime_data", None)) is None:
            return
        channel = self._target.channel
        callback_id = f"{self._attr_unique_id}:volume"
        undo: list[Callable[[], object]] = []
        try:
            host = data.host
            host.async_register_update_cmd("GetAudioCfg", channel)
            undo.append(lambda: host.async_unregister_update_cmd("GetAudioCfg", channel))
            baichuan = host.api.baichuan
            baichuan.register_callback(callback_id, self._sync_camera_volume, 264, channel)
            undo.append(lambda: baichuan.unregister_callback(callback_id))
            undo.append(data.device_coordinator.async_add_listener(self._sync_camera_volume))
        except _INTERNAL_ERRORS as err:
            # Core Reolink internals changed: no two-way sync, the rest works.
            _LOGGER.debug("Camera volume sync unavailable on %s (%s)", self.entity_id, type(err).__name__)
            self._undo_all(undo)
            return

        @callback
        def unsubscribe() -> None:
            self._undo_all(undo)

        self._unsubscribe_camera_volume = unsubscribe
        self._sync_camera_volume()

    def _camera_volume_control(self):
        entry = self.hass.config_entries.async_get_entry(self._reolink_entry_id)
        if entry is None or entry.state is not ConfigEntryState.LOADED:
            return None
        if (data := getattr(entry, "runtime_data", None)) is None:
            return None
        try:
            api = data.host.api
            for setting in self._volume_settings:
                if api.supported(self._target.channel, setting):
                    return api, setting
        except _INTERNAL_ERRORS as err:
            _LOGGER.debug("Camera volume control unavailable on %s (%s)", self.entity_id, type(err).__name__)
        return None

    @callback
    def _publish_volume(self) -> None:
        # Show the latest pending request without losing the settled value.
        volume = next(reversed(self._volume_requests.values()), self._settled_volume)
        if self._attr_volume_level != volume:
            self._attr_volume_level = volume
            self.async_write_ha_state()

    @callback
    def _sync_camera_volume(self, *, confirmed_write: bool = False) -> None:
        """Read the camera's volume into the slider; never raises.

        Also registered as a reolink_aio push callback, which reolink_aio calls
        without try/except: an error here would skip the core integration's own
        callbacks for that push.
        """
        try:
            self._sync_camera_volume_unguarded(confirmed_write=confirmed_write)
        except Exception as err:
            _LOGGER.debug("Camera volume sync on %s failed (%s)", self.entity_id, type(err).__name__)

    def _sync_camera_volume_unguarded(self, *, confirmed_write: bool) -> None:
        if (control := self._camera_volume_control()) is None:
            return
        api, setting = control
        try:
            camera_volume = getattr(api, setting)(self._target.channel)
        except _INTERNAL_ERRORS:
            # Some firmware advertises an audio config without a speaker volume
            # (KeyError); other errors mean the client changed shape.
            return
        if camera_volume is None or (not confirmed_write and camera_volume == self._last_camera_volume):
            return
        if isinstance(camera_volume, bool) or not isinstance(camera_volume, (int, float)):
            raise TypeError("camera volume is not a number")
        if not math.isfinite(camera_volume):
            raise ValueError("camera volume is not finite")
        camera_volume = max(0, min(100, camera_volume))
        self._last_camera_volume = camera_volume
        self._hardware_volume_active = True
        self._level_from_camera = True
        self._settled_volume = camera_volume / 100
        self._publish_volume()

    async def async_set_volume_level(self, volume: float) -> None:
        from reolink_aio.exceptions import ReolinkError

        volume = max(0.0, min(1.0, float(volume)))
        self._level_from_camera = False
        request = object()
        self._volume_requests[request] = volume
        self._publish_volume()

        try:
            async with self._volume_lock:
                # Skip slider steps superseded by a still-pending request.
                if next(reversed(self._volume_requests)) is not request:
                    return
                if (control := self._camera_volume_control()) is None:
                    self._hardware_volume_active = False
                    self._settled_volume = volume
                    return

                api, setting = control
                error = None
                try:
                    await api.set_volume(self._target.channel, **{setting: round(volume * 100)})
                except (ReolinkError, TimeoutError, *_INTERNAL_ERRORS) as err:
                    error = err

                # A reload can replace the native client during the write.
                if self._camera_volume_control() != control:
                    return
                self._settled_volume = volume
                self._hardware_volume_active = error is None
                if error is None:
                    self._sync_camera_volume(confirmed_write=True)
                else:
                    # Forget the last camera value so the next camera report,
                    # even an unchanged one, restores hardware mode and the
                    # camera's real value instead of leaving software mode stuck.
                    self._last_camera_volume = None
                    # The settled level is the user's: apply it in software.
                    self._level_from_camera = False
                    _LOGGER.debug(
                        "Camera volume update failed on %s (%s); using software volume",
                        self.entity_id,
                        type(error).__name__,
                    )
        finally:
            del self._volume_requests[request]
            self._publish_volume()

    async def async_play_media(self, media_type: str, media_id: str, **kwargs) -> None:
        """Replace streaming music explicitly, or queue a finite clip."""
        if self._removed:
            return
        if (
            media_type == "music"
            and kwargs.get("enqueue") == "replace"
            and not kwargs.get("announce")
            and urlsplit(media_id).scheme in ("http", "https")
        ):
            self._stop_music()
            music = self._music = _MusicPlayback()
            self._update_music()
            task = music.task = self.hass.async_create_background_task(
                self._play_http_stream(media_id, music), f"{self.entity_id} stream", eager_start=False
            )
            self._music_tasks.add(task)
            task.add_done_callback(self._music_tasks.discard)
            return

        self._pending_clips += 1
        self._update_music()
        try:
            async with self._lock:
                if self._removed:
                    return
                cancel = self._cancel_playback = asyncio.Event()
                self._publish_playback_state()
                try:
                    # Abortable: a clip download (maybe a live stream sent as a
                    # clip) must not hold the lock until its size/time limit.
                    media_bytes = await self._unless_cancelled(self._resolve_media_bytes(media_type, media_id), cancel)
                    if media_bytes is not None and not cancel.is_set():
                        await self._play_bytes_or_drop_host(media_bytes, cancel=cancel)
                except Exception:
                    # Media IDs can carry auth tokens.
                    _LOGGER.exception("play_media failed for %s", self.entity_id)
                    raise
                finally:
                    self._cancel_playback = None
        finally:
            self._pending_clips -= 1
            self._update_music()

    @staticmethod
    async def _unless_cancelled(coro, cancel: asyncio.Event):
        """Await coro, or stop it and return None once cancel is set."""
        work = asyncio.ensure_future(coro)
        stop = asyncio.ensure_future(cancel.wait())
        try:
            await asyncio.wait({work, stop}, return_when=asyncio.FIRST_COMPLETED)
        except BaseException:
            work.cancel()
            await asyncio.gather(work, return_exceptions=True)
            raise
        finally:
            stop.cancel()
        if not work.done():
            work.cancel()
            await asyncio.gather(work, return_exceptions=True)
            return None
        return work.result()

    def _update_music(self) -> None:
        if (music := self._music) is not None:
            if music.paused or self._pending_clips:
                music.ready.clear()
                self._interrupt_segment(music)
            else:
                music.ready.set()
        self._publish_playback_state()

    @staticmethod
    def _interrupt_segment(music: _MusicPlayback) -> None:
        if (segment := music.segment) is not None and not segment.done() and not segment.cancelling():
            segment.cancel()

    def _stop_music(self) -> None:
        music, self._music = self._music, None
        if music is None:
            return
        if music.segment is not None:
            self._interrupt_segment(music)
        elif music.task is not None and not music.task.done():
            music.task.cancel()

    def _publish_playback_state(self) -> None:
        music = self._music
        if music is not None and music.paused:
            state = MediaPlayerState.PAUSED
        elif self._cancel_playback is not None:
            state = MediaPlayerState.PLAYING
        elif music is None:
            state = MediaPlayerState.IDLE
        elif music.started:
            state = MediaPlayerState.PLAYING
        else:
            state = MediaPlayerState.BUFFERING
        if state != self._attr_state:
            self._attr_state = state
            self.async_write_ha_state()

    async def _play_http_stream(self, url: str, music: _MusicPlayback) -> None:
        from homeassistant.components.media_player import async_process_play_media_url

        try:
            await music.ready.wait()
            async with self._lock:
                try:
                    ability = await self._probe_ability()
                except Exception:
                    # Only real errors retire the Host. On cancellation it stays
                    # owned by self._talk_host (logged out on removal), and a
                    # refused re-login later gets one retry with a fresh Host.
                    await self._drop_talk_host()
                    raise
            if ability.audio_type.lower() != "adpcm":
                raise RuntimeError(f"Unsupported Reolink talk audioType={ability.audio_type}")
            block_size = (ability.length_per_encoder // 2) + 4
            async with (
                stream_pcm(
                    self.hass,
                    async_process_play_media_url(self.hass, url),
                    sample_rate=ability.sample_rate,
                ) as pcm,
                aclosing(
                    stream_adpcm(
                        pcm,
                        full_block_size=block_size,
                        sample_rate=ability.sample_rate,
                        get_volume=self._software_volume,
                    )
                ) as blocks,
            ):
                # Shield the one in-flight read so a camera interruption preserves
                # the decoder and the next unsent block.
                pending: asyncio.Task[bytes | None] | None = None
                sent_audio = False
                sending_audio = False

                async def peek():
                    nonlocal pending
                    if pending is None:
                        pending = asyncio.create_task(anext(blocks, None))
                    return await asyncio.shield(pending)

                async def audio_blocks():
                    nonlocal sending_audio
                    sending_audio = False
                    if sent_audio:
                        warmup_blocks = (ability.sample_rate + 5 * ability.length_per_encoder - 1) // (
                            5 * ability.length_per_encoder
                        )
                        for _ in range(warmup_blocks):
                            yield bytes(block_size)
                    sending_audio = True
                    while (block := await peek()) is not None:
                        yield block

                def block_sent():
                    nonlocal pending, sent_audio
                    if sending_audio:
                        sent_audio = True
                        pending = None
                    music.started = True
                    self._publish_playback_state()

                async def play_segment():
                    if await peek() is None:
                        return
                    async with self._lock:
                        try:
                            # A finite announcement may have retired the previous Host.
                            bc = (await self._logged_in_talk_host()).baichuan
                        except Exception:
                            # A clip interrupting this segment is no error: keep
                            # the warm Host (see the probe above).
                            await self._drop_talk_host()
                            raise
                        try:
                            await talk_playback(
                                bc,
                                self._target.channel,
                                audio_blocks(),
                                ability,
                                block_align=block_size,
                                on_block_sent=block_sent,
                            )
                        except Exception:
                            await self._drop_talk_host()
                            raise

                try:
                    while self._music is music:
                        await music.ready.wait()
                        if self._music is not music:
                            break
                        if not music.ready.is_set():
                            continue
                        music.segment = asyncio.create_task(play_segment())
                        try:
                            await music.segment
                            break
                        except asyncio.CancelledError:
                            if self._music is not music or asyncio.current_task().cancelling():
                                raise
                        finally:
                            music.segment = None
                    if self._music is not music:
                        raise asyncio.CancelledError
                finally:
                    if pending is not None:
                        pending.cancel()
                        await asyncio.gather(pending, return_exceptions=True)
        except Exception as err:
            # Request exceptions can include the stream URL and its credentials.
            _LOGGER.warning("Music stream failed on %s (%s)", self.entity_id, type(err).__name__)
        finally:
            if self._music is music:
                self._music = None
                self._publish_playback_state()

    async def async_media_stop(self) -> None:
        """Forget the music session and abort any currently playing clip."""
        self._stop_music()
        if self._cancel_playback is not None:
            self._cancel_playback.set()
        self._publish_playback_state()
        await self._wait_for_music_stop()

    async def _wait_for_music_stop(self) -> None:
        if self._music_tasks:
            await asyncio.shield(asyncio.gather(*self._music_tasks, return_exceptions=True))

    async def async_media_pause(self) -> None:
        """Release the camera while retaining the music decoder.

        A running clip is aborted, as before music support (pause = stop for
        clips); queued clips still play afterwards.
        """
        if (music := self._music) is None:
            await self.async_media_stop()
            return
        if self._cancel_playback is not None:
            self._cancel_playback.set()
        segment = music.segment
        music.paused = True
        music.started = False
        self._update_music()
        if segment is not None:
            await asyncio.shield(asyncio.gather(segment, return_exceptions=True))

    async def async_media_play(self) -> None:
        """Continue a paused music session, if any."""
        if (music := self._music) is not None and music.paused:
            music.paused = False
            self._update_music()

    async def async_media_play_pause(self) -> None:
        if (music := self._music) is not None and not music.paused:
            await self.async_media_pause()
        else:
            await super().async_media_play_pause()

    async def _resolve_media_bytes(self, media_type: str, media_id: str) -> bytes:
        """Return media bytes for play_media.

        We handle local media-source items ourselves because HA's local_source
        identifier parsing can vary per version/config, and we want this
        integration to be resilient.
        """
        from homeassistant.components.media_player import async_process_play_media_url
        from homeassistant.components.media_source import async_resolve_media

        # 1) Local media source (Home Assistant `media_dirs`). A URI such as
        # `media-source://media_source/local/doorbell.mp3` means directory ID
        # `local`, relative path `doorbell.mp3`. The older reading of this
        # integration (`.../local/<dir_id>/<path>`) is tried second, so
        # automations written for it keep working. Both refuse path traversal.
        media_dirs = getattr(self.hass.config, "media_dirs", None) or {}
        candidates = local_media_candidates(media_id, media_dirs)
        if candidates is not None:
            return await self.hass.async_add_executor_job(read_first_file, candidates)

        # 2) Other media sources: ask HA to resolve to a URL.
        if media_id.startswith("media-source://"):
            resolved = await async_resolve_media(self.hass, media_id, media_type)
            media_url = resolved.url
        else:
            media_url = media_id

        media_url = async_process_play_media_url(self.hass, media_url)
        return await fetch_bytes(self.hass, media_url)

    def _get_talk_host(self):
        """Return the persistent Host used for all talk sessions."""
        if self._removed:
            # Never open a session nobody will log out.
            raise RuntimeError("Reolink Talk entity was removed")
        if self._talk_host is None:
            from homeassistant.helpers.aiohttp_client import async_get_clientsession
            from reolink_aio.api import Host

            self._talk_host = Host(
                host=self._target.host,
                username=self._target.username,
                password=self._target.password,
                port=self._target.http_port,
                use_https=self._target.use_https,
                bc_port=self._target.port,
                aiohttp_get_session_callback=lambda: async_get_clientsession(self.hass),
            )
        return self._talk_host

    async def _play_bytes_or_drop_host(self, media_bytes: bytes, *, cancel: asyncio.Event) -> None:
        """Run _play_bytes; on any error (or cancellation) drop the kept Host.

        A Host left half logged in or with a broken connection would fail the
        next announcement too; the next play starts with a fresh one instead.
        """
        try:
            await self._play_bytes(media_bytes, cancel=cancel)
        except BaseException:
            await self._drop_talk_host()
            raise

    async def _logged_in_talk_host(self):
        """Return a logged-in Host, retrying once with a fresh one.

        If the camera closed the kept idle connection, reolink_aio may refuse
        the re-login on that Host for 15 s. A fresh Host has its own guard, so
        one retry with it lets the announcement play. A fresh Host failing is
        not retried. This runs before any audio is sent, so a play that already
        started streaming is never repeated.
        """
        kept = self._talk_host is not None
        host = self._get_talk_host()
        try:
            await host.baichuan.login()
        except Exception as err:
            if not kept:
                raise
            _LOGGER.debug(
                "Kept talk session on %s could not log in (%s); retrying with a fresh one",
                self.entity_id,
                type(err).__name__,
            )
            await self._drop_talk_host()
            host = self._get_talk_host()
            await host.baichuan.login()
        return host

    def _software_volume(self) -> float:
        if self._hardware_volume_active or self._level_from_camera or self._attr_volume_level is None:
            return 1.0
        return float(self._attr_volume_level)

    async def _play_bytes(
        self,
        media_bytes: bytes,
        *,
        cancel: asyncio.Event | None = None,
    ) -> None:
        # Size only — media URLs can embed auth tokens, never log them.
        _LOGGER.debug("Media resolved: %d bytes", len(media_bytes))

        # The Host is pre-warmed by _probe_ability() during entity setup and
        # deliberately stays connected between announcements. A short local
        # sound must not pay a full Baichuan login/connection round-trip.
        bc = (await self._logged_in_talk_host()).baichuan
        ability = await self._probe_ability()
        if ability.audio_type.lower() != "adpcm":
            raise RuntimeError(f"Unsupported Reolink talk audioType={ability.audio_type}")

        # 2) Transcode input -> PCM -> DVI-4 ADPCM blocks.
        #
        # Neolink expects ADPCM in "DVI-4" block layout with:
        # full_block_size = (lengthPerEncoder / 2) + 4
        #
        # This is NOT the same as WAV ADPCM block_align.
        full_block_size = (int(ability.length_per_encoder) // 2) + 4
        pcm = await ffmpeg_to_pcm_s16le(
            media_bytes,
            sample_rate=ability.sample_rate,
            # 0 is a valid slider position (silence), only None means unset.
            volume=self._software_volume(),
        )
        _LOGGER.debug(
            "ffmpeg -> PCM s16le ok: %d bytes (sample_rate=%d)",
            len(pcm),
            ability.sample_rate,
        )
        if pcm:
            # The first audio packets warm up the speaker before audible samples arrive.
            silence_samples = ability.sample_rate * 200 // 1000
            pcm = bytes(silence_samples * 2) + pcm
        adpcm_bytes = ima_adpcm_encode_dvi_blocks(pcm, full_block_size=full_block_size)
        _LOGGER.debug(
            "ADPCM encode ok: %d bytes, full_block_size=%d, %d blocks",
            len(adpcm_bytes),
            full_block_size,
            len(adpcm_bytes) // full_block_size if full_block_size else 0,
        )

        if cancel is not None and cancel.is_set():
            return

        # 3) Send over Baichuan talk (cmd 201/202/11)
        await talk_playback(
            bc,
            self._target.channel,
            adpcm_bytes,
            ability,
            block_align=full_block_size,
            cancel=cancel,
        )

    async def _probe_ability(self, *, timeout_s: float = 5.0):
        # Cache within the entity instance to avoid extra round-trips.
        if self._last_ability is not None:
            return self._last_ability

        bc = self._get_talk_host().baichuan
        async with asyncio.timeout(timeout_s):
            await bc.login()
            ability_xml = await bc.send(cmd_id=10, channel=self._target.channel)
        ability = parse_talk_ability(ability_xml)
        self._last_ability = ability

        if ability.audio_type.lower() != "adpcm":
            # Explicitly unsupported.
            self._attr_available = False
            self.async_write_ha_state()
        return ability
