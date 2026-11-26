"""Minecraft Java Edition 1.21.4 (Protocol 769) async packet codec & offline bot session."""

from __future__ import annotations

import asyncio
import hashlib
import json
import struct
import uuid
import zlib
from dataclasses import dataclass
from typing import Optional, Tuple

PROTOCOL_1_21_4 = 769

# Login packet IDs
LOGIN_C2S_START = 0x00
LOGIN_C2S_ACK = 0x03
LOGIN_S2C_DISCONNECT = 0x00
LOGIN_S2C_SUCCESS = 0x02
LOGIN_S2C_COMPRESS = 0x03

# Configuration packet IDs
CFG_C2S_SETTINGS = 0x00
CFG_C2S_FINISH = 0x03
CFG_C2S_KEEP_ALIVE = 0x04
CFG_C2S_PONG = 0x05
CFG_C2S_KNOWN_PACKS = 0x07

CFG_S2C_DISCONNECT = 0x02
CFG_S2C_FINISH = 0x03
CFG_S2C_KEEP_ALIVE = 0x04
CFG_S2C_PING = 0x05
CFG_S2C_KNOWN_PACKS = 0x0E

# Play packet IDs (1.21.4 / Protocol 769)
PLAY_C2S_TELEPORT_CONFIRM = 0x00
PLAY_C2S_CHUNK_BATCH_RECEIVED = 0x09
PLAY_C2S_KEEP_ALIVE = 0x1A
PLAY_C2S_POSITION = 0x1C
PLAY_C2S_PLAYER_LOADED = 0x2A
PLAY_C2S_PONG = 0x2B

PLAY_S2C_CHUNK_BATCH_FINISHED = 0x0C
PLAY_S2C_DISCONNECT = 0x1D
PLAY_S2C_KEEP_ALIVE = 0x27
PLAY_S2C_PING = 0x37
PLAY_S2C_POSITION = 0x42


def encode_varint(value: int) -> bytes:
    uval = value & 0xFFFFFFFF
    out = bytearray()
    while True:
        byte = uval & 0x7F
        uval >>= 7
        if uval != 0:
            byte |= 0x80
        out.append(byte)
        if uval == 0:
            break
    return bytes(out)


def decode_varint(buf: bytes, offset: int = 0) -> Tuple[int, int]:
    """Decode VarInt from buf starting at offset; returns (value, next_offset)."""
    value = 0
    shift = 0
    pos = offset
    for i in range(5):
        if pos >= len(buf):
            raise EOFError("Truncated VarInt")
        b = buf[pos]
        pos += 1
        if i == 4 and (b & 0xF0) != 0:
            raise ValueError("VarInt overflow (>32 bits)")
        value |= (b & 0x7F) << shift
        if (b & 0x80) == 0:
            if value & 0x80000000:
                value -= 0x100000000
            return value, pos
        shift += 7
    raise ValueError("VarInt exceeded 5 bytes")


def encode_string(text: str) -> bytes:
    raw = text.encode("utf-8")
    return encode_varint(len(raw)) + raw


def decode_string(buf: bytes, offset: int = 0) -> Tuple[str, int]:
    length, pos = decode_varint(buf, offset)
    if length < 0 or pos + length > len(buf):
        raise ValueError("Invalid string length")
    return buf[pos : pos + length].decode("utf-8", errors="replace"), pos + length


def offline_player_uuid(username: str) -> uuid.UUID:
    """Standard Minecraft offline-mode UUIDv3 (MD5 of 'OfflinePlayer:<name>')."""
    digest = bytearray(hashlib.md5(f"OfflinePlayer:{username}".encode("utf-8")).digest())
    digest[6] = (digest[6] & 0x0F) | 0x30
    digest[8] = (digest[8] & 0x3F) | 0x80
    return uuid.UUID(bytes=bytes(digest))


def pack_packet(packet_id: int, payload: bytes = b"", compression_threshold: int = -1) -> bytes:
    inner = encode_varint(packet_id) + payload
    if compression_threshold < 0:
        return encode_varint(len(inner)) + inner
    if len(inner) >= compression_threshold:
        compressed = zlib.compress(inner)
        body = encode_varint(len(inner)) + compressed
    else:
        body = encode_varint(0) + inner
    return encode_varint(len(body)) + body


async def read_varint(reader: asyncio.StreamReader) -> int:
    value = 0
    shift = 0
    for i in range(5):
        raw = await reader.readexactly(1)
        b = raw[0]
        if i == 4 and (b & 0xF0) != 0:
            raise ValueError("VarInt overflow")
        value |= (b & 0x7F) << shift
        if (b & 0x80) == 0:
            if value & 0x80000000:
                value -= 0x100000000
            return value
        shift += 7
    raise ValueError("VarInt exceeded 5 bytes")


async def read_packet(
    reader: asyncio.StreamReader,
    compression_threshold: int = -1,
    max_packet_bytes: int = 8 * 1024 * 1024,
) -> Tuple[int, bytes]:
    frame_len = await read_varint(reader)
    if frame_len <= 0 or frame_len > max_packet_bytes:
        raise ValueError(f"Invalid frame length: {frame_len}")
    raw_frame = await reader.readexactly(frame_len)

    if compression_threshold >= 0:
        uncompressed_len, pos = decode_varint(raw_frame, 0)
        rest = raw_frame[pos:]
        if uncompressed_len == 0:
            inner = rest
        else:
            inner = zlib.decompress(rest)
    else:
        inner = raw_frame

    packet_id, body_pos = decode_varint(inner, 0)
    return packet_id, inner[body_pos:]


def build_handshake(host: str, port: int, next_state: int, protocol_version: int = PROTOCOL_1_21_4) -> bytes:
    payload = (
        encode_varint(protocol_version)
        + encode_string(host)
        + struct.pack(">H", port)
        + encode_varint(next_state)
    )
    return pack_packet(0x00, payload, compression_threshold=-1)


def build_login_start(username: str) -> bytes:
    uid = offline_player_uuid(username)
    return pack_packet(LOGIN_C2S_START, encode_string(username) + uid.bytes, compression_threshold=-1)


def build_client_settings(view_distance: int = 6) -> bytes:
    payload = (
        encode_string("en_us")
        + struct.pack(">b", view_distance)
        + encode_varint(0)  # chatFlags: enabled
        + b"\x01"           # chatColors: true
        + struct.pack(">B", 0x7F)
        + encode_varint(1)  # mainHand: right
        + b"\x00"           # enableTextFiltering
        + b"\x01"           # enableServerListing
        + encode_varint(0)  # particleStatus: all
    )
    return payload


@dataclass
class BotSessionResult:
    username: str
    connected_play: bool
    keep_alives_answered: int
    avg_keepalive_gap_ms: Optional[float]
    disconnect_reason: Optional[str] = None


async def run_virtual_bot(
    host: str,
    port: int,
    username: str,
    stop_event: asyncio.Event,
    *,
    protocol_version: int = PROTOCOL_1_21_4,
    connect_timeout: float = 8.0,
) -> BotSessionResult:
    """Connect one headless bot through Handshake -> Login -> Config -> Play."""
    reader: Optional[asyncio.StreamReader] = None
    writer: Optional[asyncio.StreamWriter] = None
    compression = -1
    keep_alives = 0
    in_play = False
    disconnect_reason: Optional[str] = None
    pos_x, pos_y, pos_z = 0.0, 64.0, 0.0
    have_pos = False
    sent_loaded = False

    try:
        reader, writer = await asyncio.wait_for(
            asyncio.open_connection(host, port),
            timeout=connect_timeout,
        )

        # 1. Handshake (next_state=2 Login) + Login Start
        writer.write(build_handshake(host, port, 2, protocol_version))
        writer.write(build_login_start(username))
        await writer.drain()

        # 2. Login Phase
        while True:
            pkt_id, payload = await asyncio.wait_for(read_packet(reader, compression), timeout=10.0)
            if pkt_id == LOGIN_S2C_COMPRESS:
                compression, _ = decode_varint(payload, 0)
            elif pkt_id == LOGIN_S2C_SUCCESS:
                writer.write(pack_packet(LOGIN_C2S_ACK, b"", compression))
                await writer.drain()
                break
            elif pkt_id == LOGIN_S2C_DISCONNECT:
                disconnect_reason = payload.decode("utf-8", errors="replace")
                return BotSessionResult(username, False, 0, None, disconnect_reason)

        # 3. Configuration Phase
        writer.write(pack_packet(CFG_C2S_SETTINGS, build_client_settings(6), compression))
        await writer.drain()

        while True:
            pkt_id, payload = await asyncio.wait_for(read_packet(reader, compression), timeout=15.0)
            if pkt_id == CFG_S2C_KNOWN_PACKS:
                # Echo back the exact known-packs payload so vanilla/Paper skip sending duplicate registries.
                writer.write(pack_packet(CFG_C2S_KNOWN_PACKS, payload, compression))
                await writer.drain()
            elif pkt_id == CFG_S2C_KEEP_ALIVE:
                writer.write(pack_packet(CFG_C2S_KEEP_ALIVE, payload[:8], compression))
                await writer.drain()
            elif pkt_id == CFG_S2C_PING:
                writer.write(pack_packet(CFG_C2S_PONG, payload[:4], compression))
                await writer.drain()
            elif pkt_id == CFG_S2C_FINISH:
                writer.write(pack_packet(CFG_C2S_FINISH, b"", compression))
                await writer.drain()
                in_play = True
                break
            elif pkt_id == CFG_S2C_DISCONNECT:
                disconnect_reason = payload.decode("utf-8", errors="replace")
                return BotSessionResult(username, False, 0, None, disconnect_reason)

        # 4. Play Phase loop
        step_counter = 0
        last_move = asyncio.get_running_loop().time()
        while not stop_event.is_set():
            now_t = asyncio.get_running_loop().time()
            if have_pos and (now_t - last_move) >= 0.5:
                step_counter += 1
                dx = 0.08 if (step_counter % 2 == 0) else -0.08
                pos_x += dx
                move_payload = struct.pack(">dddB", pos_x, pos_y, pos_z, 0x01)
                writer.write(pack_packet(PLAY_C2S_POSITION, move_payload, compression))
                await writer.drain()
                last_move = now_t

            try:
                pkt_id, payload = await asyncio.wait_for(read_packet(reader, compression), timeout=0.5)
            except asyncio.TimeoutError:
                continue

            if pkt_id == PLAY_S2C_KEEP_ALIVE:
                keep_alives += 1
                writer.write(pack_packet(PLAY_C2S_KEEP_ALIVE, payload[:8], compression))
                await writer.drain()
            elif pkt_id == PLAY_S2C_PING:
                writer.write(pack_packet(PLAY_C2S_PONG, payload[:4], compression))
                await writer.drain()
            elif pkt_id == PLAY_S2C_CHUNK_BATCH_FINISHED:
                writer.write(pack_packet(PLAY_C2S_CHUNK_BATCH_RECEIVED, struct.pack(">f", 20.0), compression))
                await writer.drain()
            elif pkt_id == PLAY_S2C_POSITION:
                tp_id, next_pos = decode_varint(payload, 0)
                if len(payload) >= next_pos + 24:
                    pos_x, pos_y, pos_z = struct.unpack(">ddd", payload[next_pos : next_pos + 24])
                    have_pos = True
                writer.write(pack_packet(PLAY_C2S_TELEPORT_CONFIRM, encode_varint(tp_id), compression))
                if not sent_loaded:
                    writer.write(pack_packet(PLAY_C2S_PLAYER_LOADED, b"", compression))
                    sent_loaded = True
                await writer.drain()
            elif pkt_id == PLAY_S2C_DISCONNECT:
                disconnect_reason = payload.decode("utf-8", errors="replace")
                break

        return BotSessionResult(username, in_play, keep_alives, None, disconnect_reason)

    except asyncio.CancelledError:
        return BotSessionResult(username, in_play, keep_alives, None, disconnect_reason)
    except Exception as exc:
        return BotSessionResult(username, in_play, keep_alives, None, str(exc))
    finally:
        if writer is not None:
            try:
                writer.close()
                await writer.wait_closed()
            except Exception:
                pass
