"""Tests for talk.py payload preparation and Baichuan frame sending.

Includes the regression test for upstream issue #6:
https://github.com/joeblack2k/reolink_talk/issues/6
(TypeError: Object type <class 'str'> cannot be passed to C code, caused by
passing the Extension XML as str to Baichuan._aes_encrypt).
"""

from __future__ import annotations

import asyncio
import struct

import pytest

from reolink_aio.baichuan import util as bc_util

from custom_components.reolink_talk import talk
from custom_components.reolink_talk.talk import (
    BC_MESSAGE_CLASS_1464,
    TalkAbility,
    bcmedia_adpcm_packet,
    ima_adpcm_encode_dvi_blocks,
    send_talk_binary,
    stream_adpcm,
    talk_binary_payload,
    talk_playback,
)

BLOCK = 516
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

HEADER_LEN = 24  # magic(4) + cmd_id(4) + mess_len(4) + ch_id(1) + mess_id(3) + class(4) + payload_offset(4)


async def test_send_talk_binary_passes_bytes_to_aes_encrypt(bc):
    """Regression for issue #6: ext must reach _aes_encrypt as bytes.

    The FakeBaichuan raises the same TypeError as Cryptodome when it sees a
    str, so this test failing loudly means the str leak is back.
    """
    payload = b"\x00" * 40
    await send_talk_binary(bc, 0, payload, enc_type=bc_util.EncType.AES)

    assert len(bc.aes_calls) == 1
    ext_arg = bc.aes_calls[0]
    assert isinstance(ext_arg, bytes)
    assert b"<binaryData>1</binaryData>" in ext_arg
    assert b"<channelId>0</channelId>" in ext_arg


async def test_send_talk_binary_packet_layout(bc):
    payload = b"\xaa" * 32
    await send_talk_binary(bc, 0, payload, enc_type=bc_util.EncType.AES)

    assert len(bc._transport.written) == 1
    packet = bc._transport.written[0]
    assert isinstance(packet, bytes)

    enc_ext = b"ENC:" + bc.aes_calls[0]  # what the fake _aes_encrypt returned

    magic = bytes.fromhex(bc_util.HEADER_MAGIC)
    assert packet[: len(magic)] == magic
    cmd_id = int.from_bytes(packet[4:8], "little")
    mess_len = int.from_bytes(packet[8:12], "little")
    ch_id = packet[12]
    mess_id = int.from_bytes(packet[13:16], "little")
    mess_class = packet[16:20]
    payload_offset = int.from_bytes(packet[20:24], "little")

    assert cmd_id == 202
    assert ch_id == 1  # channel 0 -> ch_id 1
    assert mess_id == 1  # incremented from 0
    assert bc._mess_id == 1
    assert mess_class == BC_MESSAGE_CLASS_1464
    assert payload_offset == len(enc_ext)
    assert mess_len == len(enc_ext) + len(payload)
    assert packet[HEADER_LEN : HEADER_LEN + len(enc_ext)] == enc_ext
    assert packet[HEADER_LEN + len(enc_ext) :] == payload
    assert len(packet) == HEADER_LEN + mess_len


async def test_send_talk_binary_explicit_mess_id(bc):
    await send_talk_binary(bc, 0, b"\x00" * 8, mess_id=42, enc_type=bc_util.EncType.AES)
    packet = bc._transport.written[0]
    assert int.from_bytes(packet[13:16], "little") == 42
    assert bc._mess_id == 42


async def test_send_talk_binary_bc_enctype_uses_encrypt_baichuan(bc):
    """The BC path goes through reolink_aio's encrypt_baichuan (str-safe)."""
    payload = b"\x55" * 16
    await send_talk_binary(bc, 0, payload, enc_type=bc_util.EncType.BC)

    assert bc.aes_calls == []  # _aes_encrypt must not be involved
    assert len(bc._transport.written) == 1
    packet = bc._transport.written[0]
    assert isinstance(packet, bytes)
    assert packet.endswith(payload)


async def test_send_talk_binary_logs_in_when_needed(bc):
    bc._logged_in = False
    await send_talk_binary(bc, 0, b"\x00" * 8, enc_type=bc_util.EncType.AES)
    assert bc.login_calls == 1


async def test_send_talk_binary_modern_connection_layer_is_nonblocking(bc_modern):
    """Current reolink_aio must write cmd 202 without awaiting an ACK.

    Binary talk frames use the connection layer introduced by reolink_aio 0.21,
    but must use its send_without_wait() API. Waiting on send() turns every
    packet into a request/response round-trip and makes short chimes lag.
    """
    payload = b"\xaa" * 32
    await send_talk_binary(bc_modern, 0, payload, enc_type=bc_util.EncType.AES)

    assert bc_modern._connection.sent == []
    assert len(bc_modern._connection.sent_without_wait) == 1
    data, cmd_id = bc_modern._connection.sent_without_wait[0]
    assert cmd_id == 202
    assert isinstance(bc_modern.aes_calls[0], bytes)
    assert data.endswith(payload)


async def test_send_talk_binary_same_packet_on_both_layouts(bc, bc_modern):
    """Old-layout and new-layout Baichuan must produce identical wire bytes."""
    payload = b"\x42" * 24
    await send_talk_binary(bc, 3, payload, enc_type=bc_util.EncType.AES)
    await send_talk_binary(bc_modern, 3, payload, enc_type=bc_util.EncType.AES)

    legacy_packet = bc._transport.written[0]
    modern_packet = bc_modern._connection.sent_without_wait[0][0]
    assert legacy_packet == modern_packet


async def test_send_talk_binary_against_real_baichuan_class():
    """Drive send_talk_binary through the REAL reolink_aio Baichuan class.

    Only the network layer is replaced. Catches drift in reolink_aio's
    private attribute layout (like the 0.21 connection refactor) that pure
    fakes cannot see.
    """
    from reolink_aio.baichuan.baichuan import Baichuan

    class RecordingConnection:
        def __init__(self):
            self.sent = []
            self.sent_without_wait = []

        async def send(self, data, cmd_id, full_mess_id, channel=None, log_mess=""):
            self.sent.append((data, cmd_id, full_mess_id, channel))
            return (b"", 0, b"")

        async def send_without_wait(self, data, cmd_id=None, timeout=5):
            self.sent_without_wait.append((data, cmd_id))

    bc = Baichuan("127.0.0.1", "user", "pass", None)
    bc._aes_key = b"0123456789abcdef"  # 128-bit key for the real _aes_encrypt
    bc._logged_in = True
    conn = RecordingConnection()
    bc._connection = conn

    async def _no_connect():
        return None

    bc._connect_if_needed = _no_connect

    payload = b"\x00" * 16
    await send_talk_binary(bc, 0, payload, enc_type=bc_util.EncType.AES)

    assert conn.sent == []
    assert len(conn.sent_without_wait) == 1
    data, cmd_id = conn.sent_without_wait[0]
    assert cmd_id == 202
    assert data.endswith(payload)


async def test_talk_playback_aborts_on_cancel(bc_modern):
    """media_stop/media_pause must cut a running announcement short."""
    cancel = asyncio.Event()
    inner_send_without_wait = bc_modern._connection.send_without_wait

    async def send_then_cancel(data, cmd_id=None, timeout=5):
        await inner_send_without_wait(data, cmd_id, timeout)
        cancel.set()  # simulate the user hitting stop after the first frame

    bc_modern._connection.send_without_wait = send_then_cancel

    adpcm = b"\x00" * (BLOCK * 24)
    await talk_playback(bc_modern, 0, adpcm, ABILITY, block_align=BLOCK, cancel=cancel)

    assert len(bc_modern._connection.sent_without_wait) == 1  # aborted after the first payload
    # the talk session is still stopped cleanly (cmd 11)
    assert 11 in [cmd for cmd, *_ in bc_modern.sent_cmds]


async def test_talk_playback_streams_all_payloads_without_cancel(bc_modern):
    adpcm = b"\x00" * (BLOCK * 2)
    await talk_playback(bc_modern, 0, adpcm, ABILITY, block_align=BLOCK)

    assert len(bc_modern._connection.sent_without_wait) == 2
    cmds = [cmd for cmd, *_ in bc_modern.sent_cmds]
    assert 201 in cmds  # TalkConfig
    assert 11 in cmds  # stop talk


async def test_talk_playback_can_stop_during_final_buffer_wait(bc_modern):
    waiting = asyncio.Event()

    class PlaybackCancel(asyncio.Event):
        async def wait(self):
            waiting.set()
            return await super().wait()

    cancel = PlaybackCancel()
    playback = asyncio.create_task(talk_playback(bc_modern, 0, bytes(BLOCK), ABILITY, cancel=cancel))
    try:
        await asyncio.wait_for(waiting.wait(), timeout=1)
        assert len(bc_modern._connection.sent_without_wait) == 1
        assert [cmd for cmd, *_ in bc_modern.sent_cmds] == [201]
    finally:
        cancel.set()
        await asyncio.wait_for(playback, timeout=0.25)

    assert [cmd for cmd, *_ in bc_modern.sent_cmds] == [201, 11]


async def test_talk_playback_cancel_set_upfront_sends_nothing(bc_modern):
    cancel = asyncio.Event()
    cancel.set()
    adpcm = b"\x00" * (BLOCK * 8)

    await talk_playback(bc_modern, 0, adpcm, ABILITY, block_align=BLOCK, cancel=cancel)

    assert bc_modern._connection.sent_without_wait == []
    assert 11 in [cmd for cmd, *_ in bc_modern.sent_cmds]


def test_talk_binary_payload_grouping():
    """AES payload prep: 9 blocks are grouped [4, 4, 1], all bytes."""
    full_block_size = 8
    adpcm = bytes(range(256))[: full_block_size * 9]

    payloads = talk_binary_payload(adpcm, full_block_size, blocks_per_payload=4)

    assert [count for _, count in payloads] == [4, 4, 1]
    for payload, count in payloads:
        assert isinstance(payload, bytes)
        # Each block is wrapped with its own 12-byte header.
        expected_packet = len(bcmedia_adpcm_packet(adpcm[:full_block_size]))
        assert len(payload) == expected_packet * count


def test_talk_binary_payload_drops_incomplete_trailing_block():
    full_block_size = 8
    adpcm = b"\x01" * (full_block_size * 2 + 3)  # 2 full blocks + 3 stray bytes
    payloads = talk_binary_payload(adpcm, full_block_size)
    assert [count for _, count in payloads] == [2]


def test_adpcm_talk_blocks_pack_high_nibble_first_and_carry_state():
    pcm = struct.pack("<10h", 1000, -1000, 500, -500, 100, -100, 50, -50, 1000, -1000)
    encoded = ima_adpcm_encode_dvi_blocks(pcm, full_block_size=8)

    # The second header carries predictor -67 and step index 31 from block one.
    # Its remaining samples are encoded as silence to fill the final block.
    assert encoded == bytes.fromhex("000000007f7f4b3b bdff1f007f280808")


def test_bcmedia_adpcm_frame_matches_official_gateway():
    block = bytes(BLOCK)
    assert bcmedia_adpcm_packet(block) == bytes.fromhex("303177620802080200010200") + block


@pytest.mark.parametrize("streaming", [False, True])
async def test_talk_playback_sends_each_block_on_schedule(bc_modern, monkeypatch, streaming):
    now = 0.0
    send_times = []
    payloads = []

    async def send(bc, channel, payload, *, enc_type):
        nonlocal now
        send_times.append(now)
        payloads.append(payload)
        now += 0.010

    async def sleep(delay):
        nonlocal now
        now += delay

    monkeypatch.setattr(asyncio.get_running_loop(), "time", lambda: now)
    monkeypatch.setattr(asyncio, "sleep", sleep)
    monkeypatch.setattr(talk, "send_talk_binary", send)

    block = bytes(BLOCK)

    async def stream_blocks():
        for _ in range(3):
            yield block

    await talk_playback(bc_modern, 0, stream_blocks() if streaming else block * 3, ABILITY)

    frame_duration = 1024 / 16000
    assert send_times == pytest.approx([0, frame_duration, 2 * frame_duration])
    assert now == pytest.approx(3 * frame_duration + 0.8)
    assert payloads == [bcmedia_adpcm_packet(block)] * 3
    assert [cmd for cmd, *_ in bc_modern.sent_cmds] == [201, 11]


async def test_stream_adpcm_matches_finite_encoder_across_chunks():
    pcm = struct.pack("<3001h", *(2500 if i % 11 else -3000 for i in range(3001)))
    reader = asyncio.StreamReader()
    reader.feed_data(pcm[:101])
    reader.feed_data(pcm[101:])
    reader.feed_eof()

    blocks = [
        block async for block in stream_adpcm(reader, full_block_size=BLOCK, sample_rate=16000, get_volume=lambda: 1.0)
    ]

    assert all(len(block) == BLOCK for block in blocks)
    assert b"".join(blocks) == ima_adpcm_encode_dvi_blocks(bytes(6400) + pcm, full_block_size=BLOCK)


async def test_stream_adpcm_applies_new_volume_to_the_next_block():
    pcm = struct.pack("<2048h", *([2500, -3000] * 1024))
    reader = asyncio.StreamReader()
    reader.feed_data(pcm)
    reader.feed_eof()
    volume = 1.0
    blocks = stream_adpcm(reader, full_block_size=BLOCK, sample_rate=5120, get_volume=lambda: volume)

    # At this sample rate, the 200 ms lead-in is exactly one block.
    lead_in = await anext(blocks)
    first = await anext(blocks)
    volume = 0.5
    second = await anext(blocks)

    expected = bytes(2048) + pcm[:2048] + struct.pack("<1024h", *([1250, -1500] * 512))
    assert lead_in + first + second == ima_adpcm_encode_dvi_blocks(expected, full_block_size=BLOCK)
    assert [block async for block in blocks] == []


async def test_cancelling_during_talk_stop_still_releases_camera(bc_modern):
    closing = asyncio.Event()
    finish = asyncio.Event()
    original_send = bc_modern.send

    async def send(*, cmd_id, **kwargs):
        if cmd_id == 11:
            closing.set()
            await finish.wait()
        return await original_send(cmd_id=cmd_id, **kwargs)

    bc_modern.send = send
    playback = asyncio.create_task(talk_playback(bc_modern, 0, b"", ABILITY))
    try:
        await asyncio.wait_for(closing.wait(), timeout=1)
        playback.cancel()
        await asyncio.sleep(0)
        assert not playback.done()
    finally:
        finish.set()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(playback, timeout=1)

    assert [cmd for cmd, *_ in bc_modern.sent_cmds] == [201, 11]
