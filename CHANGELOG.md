# Changelog

All notable changes to this project will be documented in this file.
The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

## [Unreleased]

## [0.5.0] - 2026-12-21

Tested on real cameras by @inventor7777 as pre-release 0.5.0-beta.1: music
streaming with pause and resume, a clip interrupting music, camera volume
with two-way sync and the software fallback.

### Added

- **HTTP(S) music streaming.** `play_media` with `media_content_type: music`
  and `enqueue: replace` (as sent by Music Assistant) streams through FFmpeg in
  the background with pause/resume. ([#13](https://github.com/magicx78/reolink_talk/pull/13)
  by @inventor7777)
- **Camera volume with two-way sync.** The volume slider sets the camera's
  Talk & Reply volume and follows changes made elsewhere; without it, software
  volume as before. (#13 by @inventor7777)
- Option **"Use the camera's general speaker volume when it has no talk
  volume"** (off by default): only then does the slider use the general
  speaker volume, which may also change siren and alarm loudness. Option
  changes now apply without a restart (Home Assistant 2025.8+).

### Changed

- `media_stop` also ends music; `media_pause` aborts a running clip and pauses
  music. A clip interrupts music, which resumes afterwards. (#13 by
  @inventor7777)
- Music gets the same 0.8 s tail before the talk session closes as clips
  (0.4.1).

### Fixed

- If the core Reolink integration's internals change shape, the volume falls
  back to software instead of breaking the entity.
- A clip interrupting music no longer logs out the kept camera session. A
  dropped session is always logged out and its connection closed, even when
  the logout or a login was cut short, so no session or socket is left open.
- A clip download is limited to 50 MB and 60 s and can be aborted with
  stop/pause. Before, a live stream played as a clip (e.g. a radio station
  picked in the media browser) downloaded until Home Assistant's 5-minute
  timeout and blocked the player meanwhile.

## [0.4.1] - 2026-12-06

### Fixed
- Short clips (a chime, a one-word announcement) could be cut off or stay
  silent since 0.4.0. The camera plays what it receives with a delay and drops
  what it has not played yet when the talk session closes. Playback now sends
  200 ms of silence first and keeps the session open for 0.8 s after the last
  block; stop and pause still interrupt at once. Tested by the author on
  RLC-840A, RLC-1240A, Duo 2V, Duo 3V and Video Doorbell PoE. Every
  announcement therefore starts 0.2 s later and frees the camera 0.8 s later.
  Thanks to @inventor7777 (#12).

## [0.4.0] - 2026-12-06

Takes in the outside pull requests #8 and #9, plus a maintenance pass
(2026-12-06) checked against Home Assistant 2026.12.0 and reolink-aio 0.23.2.

### Fixed

- **Standard local-media IDs work.** `media-source://media_source/local/doorbell.mp3`
  now reads `local` as Home Assistant's media-directory ID; no duplicated
  `/local` is needed. ([#8](https://github.com/magicx78/reolink_talk/pull/8)
  by @XHyperDEVX)
- **Short announcements start without per-frame acknowledgement delays.**
  Binary Baichuan talk packets (cmd 202) are written through
  `send_without_wait()` and paced locally instead of waiting for an often
  delayed or absent camera response for every frame. (#8 by @XHyperDEVX)
- The Baichuan talk session is kept open after the setup probe, so an
  announcement no longer pays a connection and login round-trip first.
  (#8 by @XHyperDEVX)
- **Talk audio matches the official Reolink format.** New IMA ADPCM encoder
  (high nibble first, decoder state carried across blocks), the BcMedia
  frame header used by the official Reolink gateway, one ADPCM block per talk
  frame, and pacing against a monotonic deadline so transport delays do not
  add up. ([#9](https://github.com/magicx78/reolink_talk/pull/9) by
  @inventor7777)
- Local media paths written for the earlier reading of this integration
  (`.../local/local/x.mp3`, `.../local/media/x.mp3`, `.../local/x.mp3` meaning
  the `media` folder) keep working: if the file is not found under the
  standard reading, the old reading is tried. A reading that would leave its
  media folder through `..` or an absolute path is skipped, and no such path
  is ever read. Symlinks placed inside a media folder (e.g. a NAS share) are
  followed, as in Home Assistant's own media source.
- A failed or cancelled announcement drops and logs out the kept talk session,
  so the next one starts with a fresh login instead of hitting reolink-aio's
  15-second guard against repeated logins. The setup probe now runs under the
  entity lock, so an early `play_media` waits for it.
- If the kept talk session cannot log in again (for example the camera closed
  the idle connection and reolink-aio refuses a new login within 15 s), the
  announcement retries once with a fresh session instead of failing.
- With the volume slider at 0, announcements are now silent; before, 0 was
  treated like "not set" and played at full volume.
- Removing the entity (unload, reload, Home Assistant shutdown) leaves no
  camera talk session open: it stops the running announcement, waits (at most
  10 s) for it to close its talk session, then logs out. Announcements still
  queued at that moment are dropped instead of opening a new session.
- The `play_media` error log no longer contains the media ID (TTS and media
  URLs can carry auth tokens).
- A failed media download no longer logs the download URL: aiohttp's error
  text (which contains the signed Home Assistant URL with its auth token) is
  replaced by a plain `Media download failed: HTTP <status>` or the error
  class name.

### Verified

- Imports and APIs used by `talk.py`, `media_player.py` and `util.py` (including
  the private `Baichuan._aes_encrypt`, `_connect_if_needed`,
  `_connection.send_without_wait`, `_mess_id` and `util.EncType` /
  `encrypt_baichuan` / `HEADER_MAGIC`) are unchanged between reolink-aio 0.21.15 and 0.23.2. The suite passes with
  reolink-aio 0.21.18 + Home Assistant 2026.10.4 (full harness) and with
  reolink-aio 0.23.2 + Home Assistant 2026.12.0 (plain `pytest`; the harness
  plugin cannot load 2026.12.0 yet). No Home Assistant deprecation warnings
  originate from this integration. Not tested against a real camera.

### Added

- `.github/workflows/ha-compat.yaml`: weekly check against the newest Home
  Assistant and reolink-aio (lint, API presence check including the private
  reolink-aio attributes, tests); opens an issue labelled `ha-compat` when it
  breaks.
- `.github/workflows/release.yaml`: creates the GitHub release (and tag) from
  `manifest.json` and the matching `CHANGELOG.md` section when that version has
  no tag yet, after lint and the Home Assistant test suite pass.

### Changed

- A second `play_media` while an announcement is running waits for it again
  (as in 0.3.3) instead of interrupting it, which an intermediate version of
  #8 did. `media_stop` / `media_pause` still abort the running announcement.
- CI: `actions/checkout` v4 -> v7, `actions/setup-python` v5 -> v7.
- Test pins: `pytest-homeassistant-custom-component` 0.13.364 -> 0.13.375
  (Home Assistant 2026.10.4), HA-job `reolink-aio` 0.21.15 -> 0.21.18 (what that
  Home Assistant pins), lightweight-job `reolink-aio` 0.21.15 -> 0.23.2 (newest),
  `ruff` pinned to 0.17.6 instead of `>=0.8` so CI does not break on a new
  ruff release.
- `pyproject.toml`: set `asyncio_default_fixture_loop_scope` to silence the
  pytest-asyncio deprecation warning.
- `.gitignore`: also ignore `.env`, `venv/`, `.claude/`, `*.pyo`.

## [0.3.3] - 2026-11-10

### Fixed

- `media_player.volume_set` no longer raises on a Baichuan-only camera (HTTP
  disabled): a failed HTTP login is now handled like an unsupported hardware
  volume, the software volume is still applied. Regression test added.

## [0.3.2] - 2026-10-02

### Fixed

- Compatibility with reolink-aio 0.21.17, which removed `baichuan.xmls`: the
  talk extension XML header is now written inline.

## [0.3.1] - 2026-09-06

Compatibility pass for Home Assistant 2026.9.1 (Python 3.14, reolink-aio 0.21.15).

### Fixed

- **`media_play_pause` was still rejected after 0.3.0.** Home Assistant checks
  `features & (PLAY | PAUSE) == PLAY | PAUSE`, i.e. it requires *both* bits;
  0.3.0 only advertised `PAUSE`. `PLAY` is now advertised as well (the
  existing no-op `async_media_play()` handles it). Caught by the new
  in-Home-Assistant test — the 0.3.0 changelog claim was wrong.

### Changed

- `device_class` uses `MediaPlayerDeviceClass.SPEAKER` instead of a string.
- Platform setup typed with `AddConfigEntryEntitiesCallback`; media player
  enums imported from the `media_player` package instead of `.const`.
- Options flow follows the HA >= 2024.11 pattern (no `config_entry`
  constructor argument; uses the framework-provided `self.config_entry`).
- `manifest.json` declares `single_config_entry`.
- Test pins bumped to `reolink-aio==0.21.15` (the version bundled with HA
  2026.9.1); the private Baichuan API used by `send_talk_binary` is unchanged
  between 0.21.3 and 0.21.15 (verified by the real-class test).

### Added

- `tests/test_setup_ha.py`: sets the integration up inside a real Home
  Assistant (config entry, entity/features, card services, options flow, and
  a guard against HA deprecation warnings). Runs via
  `requirements-test-ha.txt` and a dedicated CI job on Python 3.14.

## [0.3.0] - 2026-08-23

### Added

- **Stop / pause support**: a running announcement can now be aborted
  (`media_player.media_stop`, `media_player.media_pause`, or the play/pause
  button on a media player card). The streaming loop reacts immediately and
  still closes the talk session cleanly (Baichuan cmd 11).

### Fixed

- **`Entity ... does not support action media_player.media_play_pause`**:
  media player cards (e.g. `custom:mini-media-player`) call
  `media_play_pause` unconditionally, which failed because the entity
  advertised neither `PLAY` nor `PAUSE`. The entity now advertises
  `STOP | PAUSE`, and `async_media_play()` is implemented as an explicit
  no-op so pressing play while idle does nothing instead of raising.
  `PLAY` itself is deliberately **not** advertised — this player has nothing
  to resume; it only speaks what `play_media`/TTS hands it.

## [0.2.1] - 2026-07-02

### Fixed

- **`'Baichuan' object has no attribute '_mutex'`** when sending talk audio
  on current Home Assistant. `reolink_aio` 0.21 moved the TCP/UDP plumbing
  from the `Baichuan` object (`_mutex`/`_transport`/`_protocol`) into a
  dedicated connection object; `send_talk_binary()` now uses
  `bc._connection.send()` (which writes under the connection's lock and
  awaits the camera ack) and keeps the old transport path as a fallback for
  older `reolink_aio` versions. Found during a real TTS hardware test.

### Added

- Integration-style regression test that drives the **real**
  `reolink_aio.Baichuan` class (only the network layer replaced), so future
  changes to reolink_aio's private attribute layout fail in CI instead of on
  the camera.

## [0.2.0] - 2026-07-02

First release of the maintained fork ([magicx78/reolink_talk](https://github.com/magicx78/reolink_talk)).

### Fixed

- **Upstream [#6](https://github.com/joeblack2k/reolink_talk/issues/6)**:
  `TypeError: Object type <class 'str'> cannot be passed to C code`.
  The Extension XML for talk binary frames (cmd 202) was built as `str` and
  passed directly to `reolink_aio`'s `Baichuan._aes_encrypt(body: bytes)`,
  which hands it straight to Cryptodome C code. Every talk/TTS playback with
  AES encryption crashed on Python 3.13+/3.14 (current Home Assistant).
  The extension is now UTF-8 encoded via a new `ensure_bytes()` helper and the
  whole payload chain is normalized to `bytes` before packet assembly.
  (The bug is in this integration, not in `reolink_aio`; a defensive
  `str`-accepting `_aes_encrypt` upstream would merely be a nice-to-have.)
- **Upstream [#1](https://github.com/joeblack2k/reolink_talk/issues/1)**:
  HACS installation crashed due to `zip_release: true` without `filename` in
  `hacs.json`. Cherry-picked from upstream
  [PR #3](https://github.com/joeblack2k/reolink_talk/pull/3) by @ineedjet.
- **RLC-811A talk start**: rspCode 421 is now treated like 422
  (stop stale talk session, then retry). Cherry-picked from upstream
  [PR #5](https://github.com/joeblack2k/reolink_talk/pull/5) by @kucau0901.

### Added

- `ensure_bytes()` helper (`custom_components/reolink_talk/util.py`).
- Regression test suite (pytest) with a strict Baichuan mock whose
  `_aes_encrypt` rejects `str` exactly like Cryptodome — the issue #6
  regression fails loudly if the bug ever returns.
- Debug logging across the pipeline (media/PCM/ADPCM sizes, encryption type,
  payload types) — no credentials or URLs are logged.
- CI: hassfest, HACS validation, ruff and pytest (Python 3.13/3.14).

### Changed

- `manifest.json`: version 0.2.0, documentation/issue tracker point to this
  fork.
- README/info documented as maintained fork with HACS custom-repository
  install instructions.
- Code formatted with ruff (mechanical, no functional changes).

## [0.1.0] - 2026-02-09

Initial upstream release by [@joeblack2k](https://github.com/joeblack2k):
[joeblack2k/reolink_talk v0.1.0](https://github.com/joeblack2k/reolink_talk/releases/tag/v0.1.0).
