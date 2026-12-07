from __future__ import annotations

import asyncio
import logging
import shutil
import struct
import xml.etree.ElementTree as ET
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Final
from urllib.parse import urlparse

import aiohttp
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.network import get_url

from .util import ensure_bytes

_LOGGER = logging.getLogger(__name__)


BC_MESSAGE_CLASS_1464: Final[bytes] = bytes.fromhex("00001464")  # status_code=0, class=1464


@dataclass(frozen=True)
class TalkAbility:
    duplex: str
    audio_stream_mode: str
    audio_type: str
    priority: int | None
    sample_rate: int
    sample_precision: int
    length_per_encoder: int
    sound_track: str


def _first_text(root: ET.Element, path: str) -> str | None:
    el = root.find(path)
    if el is None or el.text is None:
        return None
    return el.text.strip()


def _all_texts(root: ET.Element, path: str) -> list[str]:
    out: list[str] = []
    for el in root.findall(path):
        if el is None or el.text is None:
            continue
        t = el.text.strip()
        if t:
            out.append(t)
    return out


def parse_talk_ability(xml: str) -> TalkAbility:
    root = ET.fromstring(xml)
    ta = root.find(".//TalkAbility")
    if ta is None:
        raise ValueError("TalkAbility not found in response")

    # Prefer "best" settings when lists are present:
    # - FDX: full duplex is typically what we want for talkback
    # - mixAudioStream: avoids dependency on the live video stream audio mode
    duplex_list = _all_texts(ta, ".//duplexList/duplex")
    stream_mode_list = _all_texts(ta, ".//audioStreamModeList/audioStreamMode")

    duplex = _first_text(ta, ".//duplex") or ""
    if "FDX" in duplex_list:
        duplex = "FDX"
    if not duplex:
        duplex = duplex_list[0] if duplex_list else "FDX"

    audio_stream_mode = _first_text(ta, ".//audioStreamMode") or ""
    if "mixAudioStream" in stream_mode_list:
        audio_stream_mode = "mixAudioStream"
    if not audio_stream_mode:
        audio_stream_mode = stream_mode_list[0] if stream_mode_list else "followVideoStream"

    ac = ta.find(".//audioConfig")
    if ac is None:
        raise ValueError("audioConfig not found in TalkAbility")

    audio_type = _first_text(ac, ".//audioType") or "adpcm"
    prio_txt = _first_text(ac, ".//priority")
    priority = int(prio_txt) if prio_txt and prio_txt.isdigit() else None
    sample_rate = int(_first_text(ac, ".//sampleRate") or "16000")
    sample_precision = int(_first_text(ac, ".//samplePrecision") or "16")
    length_per_encoder = int(_first_text(ac, ".//lengthPerEncoder") or "1024")
    sound_track = _first_text(ac, ".//soundTrack") or "mono"

    return TalkAbility(
        duplex=duplex,
        audio_stream_mode=audio_stream_mode,
        audio_type=audio_type,
        priority=priority,
        sample_rate=sample_rate,
        sample_precision=sample_precision,
        length_per_encoder=length_per_encoder,
        sound_track=sound_track,
    )


def build_talk_config_xml(channel: int, ability: TalkAbility) -> str:
    # Match the XML shapes documented by neolink.
    prio = f"<priority>{ability.priority}</priority>\n" if ability.priority is not None else ""
    return (
        '<?xml version="1.0" encoding="UTF-8" ?>\n'
        "<body>\n"
        '<TalkConfig version="1.1">\n'
        f"<channelId>{channel}</channelId>\n"
        f"<duplex>{ability.duplex}</duplex>\n"
        f"<audioStreamMode>{ability.audio_stream_mode}</audioStreamMode>\n"
        "<audioConfig>\n"
        + prio
        + f"<audioType>{ability.audio_type}</audioType>\n"
        + f"<sampleRate>{ability.sample_rate}</sampleRate>\n"
        + f"<samplePrecision>{ability.sample_precision}</samplePrecision>\n"
        + f"<lengthPerEncoder>{ability.length_per_encoder}</lengthPerEncoder>\n"
        + f"<soundTrack>{ability.sound_track}</soundTrack>\n"
        + "</audioConfig>\n"
        + "</TalkConfig>\n"
        + "</body>\n"
    )


def build_talk_config_variants(channel: int, ability: TalkAbility) -> list[str]:
    """Return a small set of TalkConfig XML variants for firmware quirks."""
    full = build_talk_config_xml(channel, ability)
    variants: list[str] = [full]

    # Some firmwares appear picky about the XML header.
    if full.lstrip().startswith("<?xml"):
        try:
            _, rest = full.split("\n", 1)
            variants.append(rest)
        except ValueError:
            pass

    # Some firmwares expect just the TalkConfig element (no <body> wrapper).
    start = full.find("<TalkConfig")
    end = full.rfind("</TalkConfig>")
    if start != -1 and end != -1:
        tc = full[start : end + len("</TalkConfig>")] + "\n"
        if tc not in variants:
            variants.append(tc)

    return variants


def _riff_chunks(wav: bytes):
    if len(wav) < 12 or wav[0:4] != b"RIFF" or wav[8:12] != b"WAVE":
        raise ValueError("Not a RIFF/WAVE file")
    off = 12
    while off + 8 <= len(wav):
        cid = wav[off : off + 4]
        size = int.from_bytes(wav[off + 4 : off + 8], "little")
        data_off = off + 8
        data_end = data_off + size
        # Be tolerant: ffmpeg output can occasionally be cut short (or the RIFF
        # size fields can be inconsistent). If we can still extract `fmt ` and
        # partial `data`, that is better than hard-failing the whole service call.
        truncated = data_end > len(wav)
        if truncated:
            data_end = len(wav)
        yield cid, wav[data_off:data_end]
        if truncated:
            break
        off = data_end + (size % 2)  # chunks are word-aligned


def extract_wav_fmt_and_data(wav: bytes) -> tuple[dict, bytes]:
    fmt: dict = {}
    data: bytes | None = None
    for cid, payload in _riff_chunks(wav):
        if cid == b"fmt ":
            if len(payload) < 16:
                raise ValueError("Invalid fmt chunk")
            fmt["audio_format"] = int.from_bytes(payload[0:2], "little")
            fmt["channels"] = int.from_bytes(payload[2:4], "little")
            fmt["sample_rate"] = int.from_bytes(payload[4:8], "little")
            fmt["byte_rate"] = int.from_bytes(payload[8:12], "little")
            fmt["block_align"] = int.from_bytes(payload[12:14], "little")
            fmt["bits_per_sample"] = int.from_bytes(payload[14:16], "little")
        elif cid == b"data":
            data = payload
    if not fmt or data is None:
        raise ValueError("WAV missing fmt or data chunk")
    return fmt, data


def bcmedia_adpcm_packet(block: bytes) -> bytes:
    # A talk frame carries one DVI-4 block with a four-byte predictor header.
    if len(block) < 5:
        raise ValueError("ADPCM block too small")
    payload_len = len(block) + 4  # marker and format fields
    header = struct.pack(
        "<IHHHH",
        0x62773130,  # MAGIC_HEADER_BCMEDIA_ADPCM
        payload_len,
        payload_len,
        0x0100,  # MAGIC_HEADER_BCMEDIA_ADPCM_DATA
        2,  # Format field used by the official Reolink gateway for cmd 202.
    )
    return header + block


def talk_binary_payload(
    adpcm_bytes: bytes, full_block_size: int, blocks_per_payload: int = 4
) -> list[tuple[bytes, int]]:
    # Returns list of (binary_payload, blocks_in_payload).
    out: list[tuple[bytes, int]] = []
    blocks = [adpcm_bytes[i : i + full_block_size] for i in range(0, len(adpcm_bytes), full_block_size)]
    # Drop incomplete trailing block (if any)
    if blocks and len(blocks[-1]) != full_block_size:
        blocks = blocks[:-1]
    for i in range(0, len(blocks), blocks_per_payload):
        group = blocks[i : i + blocks_per_payload]
        payload = b"".join(bcmedia_adpcm_packet(b) for b in group)
        out.append((payload, len(group)))
    return out


# A clip (anything not streamed as music) is downloaded whole before it is
# played. Live streams sent as a clip would otherwise download until Home
# Assistant's session timeout while holding the entity lock.
CLIP_DOWNLOAD_MAX_BYTES: Final = 50 * 1024 * 1024
CLIP_DOWNLOAD_TIMEOUT: Final = 60.0


class MediaFetchError(RuntimeError):
    """Media download failed. The message never contains the URL."""


async def fetch_bytes(hass: HomeAssistant, url: str) -> bytes:
    session = async_get_clientsession(hass)
    fetch_url = url
    # If it's a Home Assistant local URL (TTS/media proxy), we need to sign it,
    # because we are fetching server-side (no browser cookies / auth headers).
    try:
        parsed = urlparse(url)
        if url.startswith("/"):
            path_q = url
        elif parsed.scheme in ("http", "https"):
            path_q = parsed.path + (("?" + parsed.query) if parsed.query else "")
            base = get_url(hass, allow_internal=True)
            base_netloc = urlparse(base).netloc
            if parsed.netloc != base_netloc:
                path_q = ""
        else:
            path_q = ""

        if path_q:
            from homeassistant.components.http.auth import async_sign_path

            base = get_url(hass, allow_internal=True)
            signed = async_sign_path(hass, path_q)
            fetch_url = f"{base}{signed}"
    except Exception:
        # Best-effort; fall back to raw URL.
        pass

    try:
        async with asyncio.timeout(CLIP_DOWNLOAD_TIMEOUT):
            async with session.get(fetch_url, allow_redirects=True) as resp:
                resp.raise_for_status()
                return await _read_capped(resp)
    except aiohttp.ClientResponseError as err:
        # aiohttp error texts contain the (signed) URL; keep it out of the log.
        raise MediaFetchError(f"Media download failed: HTTP {err.status}") from None
    except TimeoutError:
        # Covers our own time limit and aiohttp's timeouts alike.
        raise MediaFetchError("Media download failed: timed out") from None
    except aiohttp.ClientError as err:
        raise MediaFetchError(f"Media download failed: {type(err).__name__}") from None


async def _read_capped(resp) -> bytes:
    """Read a clip body, refusing more than CLIP_DOWNLOAD_MAX_BYTES."""
    limit = CLIP_DOWNLOAD_MAX_BYTES
    if resp.content_length is not None and resp.content_length > limit:
        raise MediaFetchError("Media download failed: too large")
    body = bytearray()
    async for chunk in resp.content.iter_chunked(64 * 1024):
        body += chunk
        if len(body) > limit:
            raise MediaFetchError("Media download failed: too large")
    return bytes(body)


async def ffmpeg_to_adpcm_wav(
    input_bytes: bytes,
    sample_rate: int,
    length_per_encoder: int,
    *,
    volume: float = 1.0,
) -> bytes:
    # Convert arbitrary audio to ADPCM IMA WAV with a predictable block layout.
    # `length_per_encoder` comes from TalkAbility (typically 1024).
    ffmpeg = shutil.which("ffmpeg") or "ffmpeg"
    cmd = [
        ffmpeg,
        "-hide_banner",
        "-loglevel",
        "error",
        "-i",
        "pipe:0",
        # Volume is applied in software. This provides a consistent UX even if a
        # camera model does not support hardware "speak volume" control.
        "-af",
        f"volume={max(0.0, float(volume))}",
        "-ac",
        "1",
        "-ar",
        str(sample_rate),
        "-c:a",
        "adpcm_ima_wav",
        "-block_size",
        str(length_per_encoder),
        "-f",
        "wav",
        "pipe:1",
    ]

    proc = await asyncio.create_subprocess_exec(
        *cmd,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    assert proc.stdin and proc.stdout
    out, err = await proc.communicate(input_bytes)
    if proc.returncode != 0:
        raise RuntimeError(f"ffmpeg failed: {err.decode('utf-8', 'ignore')}")
    return out


# IMA/DVI ADPCM encoder tables (standard IMA ADPCM).
_IMA_INDEX_TABLE: Final[list[int]] = [-1, -1, -1, -1, 2, 4, 6, 8, -1, -1, -1, -1, 2, 4, 6, 8]
_IMA_STEP_TABLE: Final[list[int]] = [
    7,
    8,
    9,
    10,
    11,
    12,
    13,
    14,
    16,
    17,
    19,
    21,
    23,
    25,
    28,
    31,
    34,
    37,
    41,
    45,
    50,
    55,
    60,
    66,
    73,
    80,
    88,
    97,
    107,
    118,
    130,
    143,
    157,
    173,
    190,
    209,
    230,
    253,
    279,
    307,
    337,
    371,
    408,
    449,
    494,
    544,
    598,
    658,
    724,
    796,
    876,
    963,
    1060,
    1166,
    1282,
    1411,
    1552,
    1707,
    1878,
    2066,
    2272,
    2499,
    2749,
    3024,
    3327,
    3660,
    4026,
    4428,
    4871,
    5358,
    5894,
    6484,
    7132,
    7845,
    8630,
    9493,
    10442,
    11487,
    12635,
    13899,
    15289,
    16818,
    18500,
    20350,
    22385,
    24623,
    27086,
    29794,
    32767,
]


async def ffmpeg_to_pcm_s16le(
    input_bytes: bytes,
    *,
    sample_rate: int,
    volume: float = 1.0,
) -> bytes:
    """Decode arbitrary audio to mono 16-bit PCM (little-endian) at sample_rate."""
    proc = await asyncio.create_subprocess_exec(
        *_pcm_command(sample_rate, volume),
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    out, err = await proc.communicate(input_bytes)
    if proc.returncode != 0:
        raise RuntimeError(f"ffmpeg failed: {err.decode('utf-8', 'ignore')}")
    return out


def _pcm_command(sample_rate: int, volume: float, *, stream: bool = False) -> list[str]:
    ffmpeg = shutil.which("ffmpeg") or "ffmpeg"
    return [
        ffmpeg,
        "-hide_banner",
        "-loglevel",
        "error",
        *(["-probesize", "32768", "-analyzeduration", "250000"] if stream else []),
        "-i",
        "pipe:0",
        "-af",
        f"volume={max(0.0, float(volume))}",
        "-ac",
        "1",
        "-ar",
        str(int(sample_rate)),
        "-f",
        "s16le",
        "pipe:1",
    ]


@asynccontextmanager
async def stream_pcm(hass: HomeAssistant, url: str, *, sample_rate: int):
    """Feed HTTP audio into FFmpeg with backpressure and yield its PCM reader."""
    session = async_get_clientsession(hass)
    timeout = aiohttp.ClientTimeout(total=None, connect=10, sock_read=20)
    async with session.get(url, allow_redirects=True, timeout=timeout) as response:
        response.raise_for_status()
        proc = await asyncio.create_subprocess_exec(
            *_pcm_command(sample_rate, 1.0, stream=True),
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
        assert proc.stdin is not None and proc.stdout is not None
        stdin = proc.stdin

        async def feed() -> None:
            try:
                async for chunk in response.content.iter_chunked(4096):
                    try:
                        stdin.write(chunk)
                        await stdin.drain()
                    except (BrokenPipeError, ConnectionResetError):
                        # FFmpeg closed stdin. Its exit status below explains why.
                        return
            finally:
                stdin.close()

        feeder = asyncio.create_task(feed())
        try:
            yield proc.stdout
            status = await proc.wait()
            if feeder.done():
                await feeder
            if status:
                raise RuntimeError("FFmpeg could not decode the audio stream")
        finally:
            feeder.cancel()
            if proc.returncode is None:
                try:
                    proc.kill()
                except ProcessLookupError:
                    pass
            await asyncio.gather(feeder, proc.communicate(), return_exceptions=True)


def _ima_encode_nibble(sample: int, predictor: int, step_index: int) -> tuple[int, int, int]:
    """Encode one PCM sample to a 4-bit IMA ADPCM nibble.

    Returns (nibble, new_predictor, new_step_index).
    """
    step = _IMA_STEP_TABLE[step_index]
    diff = sample - predictor
    sign = 0
    if diff < 0:
        sign = 8
        diff = -diff

    delta = 0
    vpdiff = step >> 3
    if diff >= step:
        delta |= 4
        diff -= step
        vpdiff += step
    if diff >= (step >> 1):
        delta |= 2
        diff -= step >> 1
        vpdiff += step >> 1
    if diff >= (step >> 2):
        delta |= 1
        vpdiff += step >> 2

    if sign:
        predictor -= vpdiff
    else:
        predictor += vpdiff

    predictor = max(-32768, min(32767, predictor))

    step_index += _IMA_INDEX_TABLE[delta | sign]
    step_index = max(0, min(88, step_index))

    return (delta | sign) & 0xF, predictor, step_index


def ima_adpcm_encode_dvi_blocks(pcm_s16le: bytes, *, full_block_size: int) -> bytes:
    """Encode PCM s16le into the official Reolink talk ADPCM layout.

    Each block stores the starting decoder state as a little-endian predictor,
    step index, and reserved byte. All PCM samples are encoded as deltas, with
    the earlier sample in the high nibble.
    """
    if full_block_size < 8:
        raise ValueError("full_block_size too small")
    if len(pcm_s16le) % 2 != 0:
        raise ValueError("PCM length must be even (s16le)")

    pcm_block_size = (full_block_size - 4) * 4
    predictor = step_index = 0
    out = bytearray()
    for start in range(0, len(pcm_s16le), pcm_block_size):
        pcm = pcm_s16le[start : start + pcm_block_size].ljust(pcm_block_size, b"\0")
        block, predictor, step_index = _encode_dvi_block(pcm, predictor, step_index)
        out.extend(block)
    return bytes(out)


def _encode_dvi_block(pcm: bytes, predictor: int, step_index: int, *, volume: float = 1.0) -> tuple[bytes, int, int]:
    block = bytearray(struct.pack("<hBB", predictor, step_index, 0))
    pairs = struct.iter_unpack("<hh", pcm)
    samples = pairs if volume == 1.0 else ((int(a * volume), int(b * volume)) for a, b in pairs)
    for first, second in samples:
        high, predictor, step_index = _ima_encode_nibble(first, predictor, step_index)
        low, predictor, step_index = _ima_encode_nibble(second, predictor, step_index)
        block.append((high << 4) | low)
    return bytes(block), predictor, step_index


async def stream_adpcm(
    pcm: asyncio.StreamReader,
    *,
    full_block_size: int,
    sample_rate: int,
    get_volume: Callable[[], float],
) -> AsyncIterator[bytes]:
    """Encode one block at a time, preserving the predictor across the stream."""
    pcm_block_size = (full_block_size - 4) * 4
    if full_block_size < 8:
        raise ValueError("full_block_size too small")
    first = await pcm.read(pcm_block_size)
    if not first:
        return
    pending = bytearray(bytes(sample_rate * 200 // 1000 * 2) + first)
    predictor = step_index = 0
    while pending:
        while len(pending) < pcm_block_size:
            data = await pcm.read(pcm_block_size - len(pending))
            if not data:
                break
            pending.extend(data)
        samples = bytes(pending[:pcm_block_size]).ljust(pcm_block_size, b"\0")
        del pending[:pcm_block_size]
        block, predictor, step_index = _encode_dvi_block(samples, predictor, step_index, volume=get_volume())
        yield block
        if not pending:
            pending.extend(await pcm.read(pcm_block_size))


async def send_talk_binary(
    bc,  # reolink_aio.baichuan.Baichuan
    channel: int,
    binary_payload: bytes,
    *,
    mess_id: int | None = None,
    enc_type=None,
) -> None:
    # Like reolink_aio Baichuan.send(), but:
    # - doesn't wait for a response
    # - encrypts only the Extension XML
    # - appends the BcMedia binary payload unencrypted
    from reolink_aio.baichuan import util as bc_util

    if not getattr(bc, "_logged_in", False):
        await bc.login()

    # reolink_aio internal fields have changed between versions. We only need a
    # monotonically increasing 24-bit message id for the Baichuan header.
    if not hasattr(bc, "_mess_id"):
        setattr(bc, "_mess_id", 0)

    # Map channel -> ch_id like reolink_aio does (1.. for channels)
    ch_id = channel + 1

    ext = (
        '<?xml version="1.0" encoding="UTF-8" ?>\n'
        + '<Extension version="1.1">\n'
        + "<binaryData>1</binaryData>\n"
        + f"<channelId>{channel}</channelId>\n"
        + "</Extension>\n"
    )

    if mess_id is None:
        bc._mess_id = (bc._mess_id + 1) % 16777216
    else:
        bc._mess_id = mess_id

    # IMPORTANT: Baichuan TCP parsing uses:
    # - len_body (rec_len_body) to know how many bytes to consume after the header
    # - payload_offset to split "message" vs "payload" bytes
    #
    # For normal AES messages, reolink_aio sets both to the *plaintext* length
    # and sends only encrypted body bytes (no extra payload bytes).
    #
    # For talk/audio (cmd 202), we send:
    # - encrypted Extension XML ("message" bytes)
    # - raw, unencrypted BcMedia ADPCM bytes ("payload" bytes)
    #
    # Therefore, the header must use ON-WIRE byte lengths:
    # - payload_offset = len(enc_ext)
    # - mess_len = len(enc_ext) + len(binary_payload)
    if enc_type is None:
        enc_type = bc_util.EncType.AES

    if _LOGGER.isEnabledFor(logging.DEBUG):
        _LOGGER.debug(
            "Pre-encrypt types: ext=%s payload=%s (%d bytes), enc=%s",
            type(ext).__name__,
            type(binary_payload).__name__,
            len(binary_payload),
            getattr(enc_type, "value", str(enc_type)),
        )

    if enc_type == bc_util.EncType.BC:
        # encrypt_baichuan accepts str and returns bytes.
        enc_ext = bc_util.encrypt_baichuan(ext, ch_id)  # enc_offset = ch_id
    else:
        # reolink_aio Baichuan._aes_encrypt(body: bytes) hands its argument
        # straight to Cryptodome C code, which rejects str (upstream issue #6).
        enc_ext = bc._aes_encrypt(ensure_bytes(ext, name="extension XML"))

    # Everything concatenated into the wire packet must be bytes, and the
    # header length fields must count on-wire bytes, not str characters.
    enc_ext = ensure_bytes(enc_ext, name="encrypted extension")
    binary_payload = ensure_bytes(binary_payload, name="binary_payload")
    payload_offset = len(enc_ext)
    mess_len = payload_offset + len(binary_payload)

    cmd_id = 202
    header = (
        bytes.fromhex(bc_util.HEADER_MAGIC)
        + int(cmd_id).to_bytes(4, "little")
        + int(mess_len).to_bytes(4, "little")
        + int(ch_id).to_bytes(1, "little")
        + int(bc._mess_id).to_bytes(3, "little")
        + BC_MESSAGE_CLASS_1464
        + int(payload_offset).to_bytes(4, "little")
    )

    packet = header + enc_ext + binary_payload
    if _LOGGER.isEnabledFor(logging.DEBUG):
        _LOGGER.debug(
            "TalkBinary %s: ch=%s mess_id=%s enc=%s enc_ext=%s payload=%s mess_len=%s payload_offset=%s",
            getattr(bc, "_host", "?"),
            channel,
            getattr(bc, "_mess_id", "?"),
            getattr(enc_type, "value", str(enc_type)),
            len(enc_ext),
            len(binary_payload),
            mess_len,
            payload_offset,
        )

    # Audio frames are a realtime stream, not request/response commands. Waiting
    # for a cmd-202 acknowledgement adds one camera round-trip per packet (and
    # some firmware never acknowledges it), which delayed short announcements
    # by seconds. They are paced below, so write each frame without waiting.
    await bc._connect_if_needed()

    # reolink_aio >= 0.21 keeps the transport in a connection object. Its public
    # send_without_wait() holds the connection write lock without installing a
    # response future, so delayed/unavailable cmd-202 replies cannot stall audio.
    connection = getattr(bc, "_connection", None)
    if connection is not None:
        send_without_wait = getattr(connection, "send_without_wait", None)
        if callable(send_without_wait):
            await send_without_wait(packet, cmd_id)
            return

        # Compatibility with an intermediate reolink_aio connection layout.
        connection_mutex = getattr(connection, "_mutex", None)
        connection_write = getattr(connection, "_write", None)
        if connection_mutex is None or not callable(connection_write):
            raise RuntimeError("Unsupported reolink_aio connection layout for talk audio")
        full_mess_id = int.from_bytes(
            int(ch_id).to_bytes(1, "little") + int(bc._mess_id).to_bytes(3, "little"), "little"
        )
        async with connection_mutex:
            connection_write(packet, cmd_id, full_mess_id)
        return

    # Older reolink_aio exposed the transport directly on Baichuan.
    transport = getattr(bc, "_transport", None)
    mutex = getattr(bc, "_mutex", None)
    if transport is None or mutex is None:
        raise RuntimeError("Unsupported reolink_aio Baichuan layout for talk audio")
    async with mutex:
        transport.write(packet)


async def talk_playback(
    bc,  # reolink_aio.baichuan.Baichuan
    channel: int,
    adpcm_bytes: bytes | AsyncIterator[bytes],
    ability: TalkAbility,
    *,
    block_align: int | None = None,
    cancel: asyncio.Event | None = None,
    on_block_sent: Callable[[], None] | None = None,
) -> None:
    from reolink_aio.exceptions import ApiError
    from reolink_aio.baichuan import util as bc_util

    async def _send_with_fallback(cmd_id: int, *, body: str = "") -> bc_util.EncType:
        # Some firmwares expect BC encryption for talk commands (otherwise 400).
        for enc in (bc_util.EncType.AES, bc_util.EncType.BC):
            try:
                await bc.send(cmd_id=cmd_id, channel=channel, body=body, enc_type=enc)
                return enc
            except ApiError as err:
                # Retry with BC only for "bad request" style errors.
                if getattr(err, "rspCode", None) == 400 and enc == bc_util.EncType.AES:
                    continue
                raise
        return bc_util.EncType.BC

    async def _stop_talk_best_effort(enc: bc_util.EncType) -> None:
        try:
            await bc.send(cmd_id=11, channel=channel, enc_type=enc)
            await asyncio.sleep(0.1)
        except Exception:
            pass

    enc_used = bc_util.EncType.AES
    try:
        # Send TalkConfig first (cmd 201). If we get 422, stop talk and retry.
        try:
            last_err: Exception | None = None
            for talk_cfg in build_talk_config_variants(channel, ability):
                try:
                    enc_used = await _send_with_fallback(201, body=talk_cfg)
                    last_err = None
                    break
                except ApiError as err:
                    last_err = err
                    rsp = getattr(err, "rspCode", None)
                    if rsp in (400, 421, 422):
                        # Many firmwares require stopping an existing talk session first.
                        await _stop_talk_best_effort(bc_util.EncType.AES)
                        await _stop_talk_best_effort(bc_util.EncType.BC)
                        continue
                    raise
            if last_err is not None:
                _LOGGER.error(
                    "TalkConfig rejected for ch=%s sample_rate=%s length_per_encoder=%s audio_type=%s (rspCode=%s)",
                    channel,
                    ability.sample_rate,
                    ability.length_per_encoder,
                    ability.audio_type,
                    getattr(last_err, "rspCode", None),
                )
                raise last_err
        except ApiError as err:
            if getattr(err, "rspCode", None) in (421, 422):
                # Stop talk and retry. Use the same AES->BC fallback logic.
                await _send_with_fallback(11)
                last_err = None
                for talk_cfg in build_talk_config_variants(channel, ability):
                    try:
                        enc_used = await _send_with_fallback(201, body=talk_cfg)
                        last_err = None
                        break
                    except ApiError as err2:
                        last_err = err2
                        rsp = getattr(err2, "rspCode", None)
                        if rsp in (400, 421, 422):
                            await _stop_talk_best_effort(bc_util.EncType.AES)
                            await _stop_talk_best_effort(bc_util.EncType.BC)
                            continue
                        raise
                if last_err is not None:
                    _LOGGER.error(
                        "TalkConfig rejected after stop/retry for ch=%s sample_rate=%s length_per_encoder=%s audio_type=%s (rspCode=%s)",
                        channel,
                        ability.sample_rate,
                        ability.length_per_encoder,
                        ability.audio_type,
                        getattr(last_err, "rspCode", None),
                    )
                    raise last_err
            else:
                raise

        full_block_size = block_align or (ability.length_per_encoder // 2) + 4
        block_seconds = ((full_block_size - 4) * 2) / ability.sample_rate

        async def blocks() -> AsyncIterator[bytes]:
            if isinstance(adpcm_bytes, bytes):
                for offset in range(0, len(adpcm_bytes) - full_block_size + 1, full_block_size):
                    yield adpcm_bytes[offset : offset + full_block_size]
            else:
                async for block in adpcm_bytes:
                    yield block

        async def wait(delay: float) -> None:
            if delay <= 0:
                return
            if cancel is None:
                await asyncio.sleep(delay)
            else:
                try:
                    await asyncio.wait_for(cancel.wait(), timeout=delay)
                except TimeoutError:
                    pass

        loop = asyncio.get_running_loop()
        deadline = loop.time()
        sent = False
        async for block in blocks():
            if cancel is not None and cancel.is_set():
                break
            # Use a monotonic deadline so scheduling delays do not accumulate.
            deadline = max(deadline + block_seconds, loop.time())
            await send_talk_binary(bc, channel, bcmedia_adpcm_packet(block), enc_type=enc_used)
            if on_block_sent is not None:
                on_block_sent()
            sent = True
            await wait(deadline - loop.time())
        if sent and (cancel is None or not cancel.is_set()):
            # Give the camera time to play buffered audio before TalkStop
            # (clips and music alike).
            await wait(0.8)
    finally:

        async def stop_talk() -> None:
            try:
                await bc.send(cmd_id=11, channel=channel, enc_type=enc_used)
            except Exception:
                # Best-effort stop; do not mask the primary exception.
                pass

        # A pause can arrive while a naturally ending segment is already closing.
        # Keep exclusive camera access until the Stop command finishes.
        stop = asyncio.create_task(stop_talk())
        try:
            await asyncio.shield(stop)
        except asyncio.CancelledError:
            await stop
            raise
