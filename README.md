<p align="center">
  <img src="docs/banner.png" alt="Reolink Talk – your voice, your camera, your Home Assistant." width="100%">
</p>

<p align="center">
  <strong>Let your Reolink camera speak – straight from Home Assistant.</strong><br>
  A maintained community fork for two-way audio (talkback) on Reolink cameras.
</p>

<p align="center">
  <a href="https://github.com/magicx78/reolink_talk/releases/latest"><img src="https://img.shields.io/github/v/release/magicx78/reolink_talk?label=RELEASE&amp;color=aaff00&amp;labelColor=060412" alt="Latest release"></a>
  <a href="https://github.com/magicx78/reolink_talk"><img src="https://img.shields.io/badge/HACS-CUSTOM-aaff00?labelColor=060412" alt="HACS custom repository"></a>
  <a href="https://github.com/magicx78/reolink_talk/actions/workflows/tests.yaml"><img src="https://img.shields.io/github/actions/workflow/status/magicx78/reolink_talk/tests.yaml?branch=main&amp;label=TESTS&amp;labelColor=060412&amp;color=00ffaa" alt="Tests"></a>
  <a href="https://github.com/magicx78/reolink_talk/issues"><img src="https://img.shields.io/badge/COMMUNITY-WELCOME-ff0088?labelColor=060412" alt="Community welcome"></a>
</p>

<p align="center">
  <a href="#01--at-a-glance">Overview</a> ·
  <a href="#03--installation">Installation</a> ·
  <a href="#04--configuration--usage">Usage</a> ·
  <a href="#06--debug-logging--troubleshooting">Troubleshooting</a> ·
  <a href="https://github.com/magicx78/reolink_talk/blob/main/CHANGELOG.md">Changelog</a>
</p>

---

> [!IMPORTANT]
> **Maintained fork** of [joeblack2k/reolink_talk](https://github.com/joeblack2k/reolink_talk).
> The upstream project is no longer maintained; this fork fixes the crash on
> current Home Assistant / Python 3.13+ installs (upstream
> [issue #6](https://github.com/joeblack2k/reolink_talk/issues/6)), repairs the
> HACS installation, merges pending community fixes, and adds tests and CI.
> All credit for the original implementation goes to
> [@joeblack2k](https://github.com/joeblack2k) (MIT license).

## `01 /` At a glance

**Reolink Talk** exposes Reolink cameras that support **two-way audio** as `media_player` entities, so you can play sound through the camera speaker. It piggybacks on the **official Reolink integration** for credentials and device selection, but it **does not depend on go2rtc, Frigate, or Docker** for talkback.

| | What you get |
| :--- | :--- |
| 🔊 **A talk player per camera** | One `media_player` per selected Reolink config entry, shown as "Reolink Talk &lt;camera title&gt;". |
| 🗣️ **TTS** | Home Assistant TTS output (anything that resolves to audio). |
| 🎵 **Audio files** | MP3/WAV files from local media or URLs, also via the media browser. |
| 🎚️ **Volume** | Software volume; some camera models may also support hardware speak volume. |
| ⏹️ **Stop** | Abort a running announcement with `media_player.media_stop` or the play/pause button. |
| 🧩 **No extra stack** | No go2rtc, Frigate or Docker needed for talkback. |

## `02 /` Fixed in this fork

| Upstream issue | Problem | Status |
| --- | --- | --- |
| [#6](https://github.com/joeblack2k/reolink_talk/issues/6) | `TypeError: Object type <class 'str'> cannot be passed to C code` — the Extension XML was passed as `str` to `reolink_aio`'s AES encryption, crashing every talk/TTS playback on Python 3.13+/3.14 (current Home Assistant) | ✅ fixed (v0.2.0) |
| [#1](https://github.com/joeblack2k/reolink_talk/issues/1) | HACS installation crashed (`zip_release` without `filename` in `hacs.json`) | ✅ fixed (v0.2.0, via upstream [PR #3](https://github.com/joeblack2k/reolink_talk/pull/3)) |
| [#5](https://github.com/joeblack2k/reolink_talk/pull/5) | RLC-811A rejects TalkConfig with rspCode 421 when a stale talk session exists | ✅ fixed (v0.2.0, via upstream [PR #5](https://github.com/joeblack2k/reolink_talk/pull/5)) |

## `03 /` Installation

**Requirements**

- Home Assistant with the **official Reolink integration** configured.
- `ffmpeg` available in your Home Assistant environment (used to decode/transcode audio before sending).

### Via HACS

[![Open the repository in HACS](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=magicx78&repository=reolink_talk&category=integration)

1. Use the button, or in HACS open **⋮ → Custom repositories** and add
   `https://github.com/magicx78/reolink_talk` with category **Integration**.
2. Install **Reolink Talk (Two-Way Audio)**.
3. Restart Home Assistant.
4. Add the integration in **Settings → Devices & Services**.

[![Add Integration](https://my.home-assistant.io/badges/config_flow_start.svg)](https://my.home-assistant.io/redirect/config_flow_start?domain=reolink_talk)

### Manual

Copy `custom_components/reolink_talk/` into your Home Assistant
`config/custom_components/` directory and restart.

## `04 /` Configuration & usage

### ⚙️ Configuration

The config flow needs no input — it piggybacks on the official Reolink
integration. Via **Configure** (options) you can select which Reolink config
entries get a talk `media_player`, which camera channel to use (default 0) and
whether the volume slider may use the camera's general speaker volume (see
[Volume](#-volume), default off). Option changes apply without a restart
on Home Assistant 2025.8 or newer.

### ▶️ Usage

After setup, you will get one `media_player` per selected Reolink config entry:

- `media_player.<something>` (shown in UI as "Reolink Talk <camera title>")

You can:

- Use the media browser to pick local files from `media/` or TTS providers.
- Call `media_player.play_media` from automations/scripts.
- Use the volume slider (camera Talk & Reply volume where available, see
  [Volume](#-volume)).
- Stream HTTP(S) music, e.g. from Music Assistant (see
  [Music playback](#-music-playback)).
- Abort a running announcement with `media_player.media_stop` (or the
  play/pause button on a media player card). A second `play_media` while one
  is running waits for it to finish instead of cutting it off.

### 🔊 Volume

On cameras with a **Talk & Reply volume**, the slider sets that hardware volume.
It starts at the camera's value and follows changes made elsewhere (Reolink app,
the official integration). Otherwise the slider lowers the audio in software
before it is sent; 0 is silent.

Some cameras have no talk volume, only a **general speaker volume**. The slider
leaves that alone unless you turn on **"Use the camera's general speaker volume
when it has no talk volume"** in the options. That volume may also change the
loudness of the siren and alarm sounds, so it is off by default.

### 🎛️ Note on media player cards

This entity supports `PLAY_MEDIA`, `VOLUME_SET`, `BROWSE_MEDIA`,
`MEDIA_ANNOUNCE`, `STOP`, `PAUSE` and `PLAY`. Stop aborts a running clip and
ends music; pause aborts a running clip and pauses music; play resumes paused
music and is a no-op otherwise. `PLAY` must be advertised because Home
Assistant only accepts `media_play_pause` when **both** `PLAY` and `PAUSE` are
supported. `TURN_ON`/`TURN_OFF` are deliberately not implemented (a camera
speaker has no power state).

If you use `custom:mini-media-player`, set `toggle_power: false`, otherwise
its power button calls `turn_on`/`turn_off`, which this entity does not
implement:

```yaml
type: custom:mini-media-player
entity: media_player.reolink_talk_<camera>
toggle_power: false
```

### 🗣️ Example: TTS to the camera speaker

```yaml
action: tts.speak
target:
  entity_id: tts.google_translate_de_de   # any configured TTS entity
data:
  media_player_entity_id: media_player.reolink_talk_haustuer
  message: "Paket bitte vor die Tür legen"
```

### 🎵 Example: play a local file

`local` is the Home Assistant media-directory ID in the URI below, so no
second `/local` is needed. Paths written for versions up to 0.3.3 (for example
`media-source://media_source/local/local/doorbell.mp3` or
`.../local/media/doorbell.mp3`) keep working: if the file is not found under
the standard reading, the old one is tried. `..` and absolute paths cannot
leave the media folder; symlinks you place inside the media folder are
followed, as in Home Assistant itself.

```yaml
action: media_player.play_media
target:
  entity_id: media_player.reolink_talk_haustuer
data:
  media_content_type: music
  media_content_id: media-source://media_source/local/doorbell.mp3
```

### 🎶 Music playback

HTTP(S) music sent with `media_content_type: music` and `enqueue: replace`
(what Music Assistant does) streams in the background through FFmpeg; the
service call returns at once. Other `play_media` calls are clips: they play to
the end, and a second one waits for the running one. Live streams (radio) must
be played as music with `enqueue: replace`; a clip is downloaded whole first and
that download is limited to 50 MB and 60 s (stop/pause abort it).

- A clip or announcement interrupts the music; the music resumes afterwards if
  it was playing.
- Pause releases the camera's talk session but keeps the stream open; play
  continues where it paused, as long as the source keeps the connection open
  (live radio may end the stream after a long pause). Stop ends the music.
- Only `http://` and `https://` URLs stream this way. Errors are logged with
  the error type only, never the URL.

```yaml
action: media_player.play_media
target:
  entity_id: media_player.reolink_talk_haustuer
data:
  media_content_type: music
  media_content_id: https://radio.example.com/stream.mp3
  enqueue: replace
```

## `05 /` Compatible cameras

This integration only works for cameras that expose Reolink **TalkAbility** with `audioType=adpcm` via the Baichuan protocol (that is what the official Reolink app uses for talkback).

### ✅ Confirmed working

- Reolink **Video Doorbell series** (tested on a doorbell in the upstream author's setup)
- Reolink **RLC-811A** (community-tested, needs the 421 fix included in this fork)

### 🧪 Expected to work (needs community confirmation)

In general, models that support **Two-Way Audio** in the official Reolink app/client are good candidates, as long as they are set up as standalone devices in Home Assistant (not behind an NVR/Home Hub limitation) and expose ADPCM TalkAbility.

Reolink maintains an official list of models that support Two-Way Audio:

- [Which Reolink Cameras Support Two-Way Audio](https://support.reolink.com/hc/en-us/articles/360003764334-Which-Reolink-Cameras-Support-Two-Way-Audio/)

Important caveats from Reolink:

- If a camera is connected to an NVR, two-way audio may not be usable in some configurations. See: [Introduction to Two-Way Audio](https://support.reolink.com/hc/en-us/articles/900000600906-Introduction-to-Two-Way-Audio/).

If you test a model successfully, please open a GitHub issue/PR and add it to the "Confirmed working" list (include your model name and whether it is PoE/WiFi/battery).

### 📌 Stability / compatibility notes

- Cameras are only usable for talkback if the device reports `TalkAbility` with `audioType=adpcm`.
- Firmware differences exist. This integration tries to pick `FDX` + `mixAudioStream` automatically when supported.
- If a camera is offline during startup, it may still show as available; the definitive check happens when you actually play media.
- All data handed to the AES/Baichuan layer is normalized to `bytes`
  (`ensure_bytes()` in `util.py`) — the root cause of upstream issue #6.
  A defensive `str`-accepting signature in `reolink_aio._aes_encrypt` would be
  a nice upstream hardening, but is not required.

## `06 /` Debug logging & troubleshooting

### 🪵 Debug logging

```yaml
logger:
  logs:
    custom_components.reolink_talk: debug
```

> [!NOTE]
> Debug logs show media/PCM/ADPCM sizes, the chosen Baichuan encryption type and
> payload types — never credentials or media URLs (TTS URLs can embed auth
> tokens).

### 🩺 Troubleshooting

This repo includes two debug scripts (optional):

- `scripts/reolink_talk_debug.py`: send a sine tone or a file to a specific camera using the same stored credentials as HA.
- `scripts/reolink_talk_e2e_capture_test.py`: capture RTSP audio while sending talk to confirm speaker output is present.

## `07 /` Development

```bash
python -m venv .venv
.venv/bin/pip install -r requirements-test.txt   # Windows: .venv/Scripts/pip
pytest -v
ruff check . && ruff format --check .
```

CI runs hassfest, HACS validation, ruff and pytest (Python 3.13/3.14) on every
push and pull request, plus the same suite inside a real Home Assistant
(`requirements-test-ha.txt` pins the exact HA release; needs Python >= 3.14).

## `08 /` Contributing

- 🐛 **Found a bug?** [Open an issue](https://github.com/magicx78/reolink_talk/issues/new) and describe what happened.
- 📷 **Tested another camera model?** Open an issue or PR so it can join the "Confirmed working" list.
- 🔧 **Want to contribute code or docs?** A [pull request](https://github.com/magicx78/reolink_talk/pulls) is welcome.

## `09 /` Links

| | |
| :--- | :--- |
| 📝 **What changed** | [CHANGELOG.md](https://github.com/magicx78/reolink_talk/blob/main/CHANGELOG.md) |
| 🐛 **Bugs & ideas** | [GitHub Issues](https://github.com/magicx78/reolink_talk/issues) |
| 📦 **Versions** | [GitHub Releases](https://github.com/magicx78/reolink_talk/releases) |
| 🧬 **Upstream project** | [joeblack2k/reolink_talk](https://github.com/joeblack2k/reolink_talk) |
| ⚖️ **License** | MIT, see [LICENSE](LICENSE). Original work © [@joeblack2k](https://github.com/joeblack2k). |

---

<p align="center"><strong>OPEN SOURCE · VIBE CODING · COMMUNITY</strong><br>Built with curiosity. Made better together. 💚</p>
