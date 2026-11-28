"""Minecraft Java Edition async packet codec & offline bot session (default 26.2 / Protocol 776)."""

from __future__ import annotations

import asyncio
import hashlib
import math
import struct
import uuid
import zlib
from dataclasses import dataclass
from typing import Dict, Optional, Tuple

PROTOCOL_1_21_4 = 769
PROTOCOL_26_2 = 776
DEFAULT_PROTOCOL_VERSION = PROTOCOL_26_2
VALID_WORKLOADS = ("baseline", "explore")


@dataclass(frozen=True)
class ProtocolSpec:
    protocol_version: int
    version_name: str
    login_c2s_start: int = 0x00
    login_c2s_ack: int = 0x03
    login_s2c_disconnect: int = 0x00
    login_s2c_encryption_request: int = 0x01
    login_s2c_success: int = 0x02
    login_s2c_compress: int = 0x03
    cfg_c2s_settings: int = 0x00
    cfg_c2s_finish: int = 0x03
    cfg_c2s_keep_alive: int = 0x04
    cfg_c2s_pong: int = 0x05
    cfg_c2s_known_packs: int = 0x07
    cfg_s2c_disconnect: int = 0x02
    cfg_s2c_finish: int = 0x03
    cfg_s2c_keep_alive: int = 0x04
    cfg_s2c_ping: int = 0x05
    cfg_s2c_known_packs: int = 0x0E
    play_c2s_teleport_confirm: int = 0x00
    play_c2s_chunk_batch_received: int = 0x0B
    play_c2s_keep_alive: int = 0x1C
    play_c2s_position: int = 0x1E
    play_c2s_abilities: int = 0x28
    play_c2s_player_loaded: int = 0x2C
    play_c2s_pong: int = 0x2D
    play_s2c_chunk_batch_finished: int = 0x0B
    play_s2c_disconnect: int = 0x20
    play_s2c_keep_alive: int = 0x2C
    play_s2c_level_chunk_with_light: Optional[int] = 0x2D
    play_s2c_ping: int = 0x3D
    play_s2c_abilities: Optional[int] = 0x40
    play_s2c_position: int = 0x48


PROTOCOL_SPECS: Dict[int, ProtocolSpec] = {
    PROTOCOL_26_2: ProtocolSpec(
        protocol_version=PROTOCOL_26_2,
        version_name="26.2",
    ),
    PROTOCOL_1_21_4: ProtocolSpec(
        protocol_version=PROTOCOL_1_21_4,
        version_name="1.21.4",
        play_c2s_teleport_confirm=0x00,
        play_c2s_chunk_batch_received=0x09,
        play_c2s_keep_alive=0x1A,
        play_c2s_position=0x1C,
        play_c2s_abilities=0x26,
        play_c2s_player_loaded=0x2A,
        play_c2s_pong=0x2B,
        play_s2c_chunk_batch_finished=0x0C,
        play_s2c_disconnect=0x1D,
        play_s2c_keep_alive=0x27,
        play_s2c_level_chunk_with_light=None,
        play_s2c_ping=0x37,
        play_s2c_abilities=None,
        play_s2c_position=0x42,
    ),
}

# Default packet constants (26.2 / Protocol 776)
LOGIN_C2S_START = 0x00
LOGIN_C2S_ACK = 0x03
LOGIN_S2C_DISCONNECT = 0x00
LOGIN_S2C_SUCCESS = 0x02
LOGIN_S2C_COMPRESS = 0x03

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

PLAY_C2S_TELEPORT_CONFIRM = 0x00
PLAY_C2S_CHUNK_BATCH_RECEIVED = 0x0B
PLAY_C2S_KEEP_ALIVE = 0x1C
PLAY_C2S_POSITION = 0x1E
PLAY_C2S_PLAYER_LOADED = 0x2C
PLAY_C2S_PONG = 0x2D

PLAY_S2C_CHUNK_BATCH_FINISHED = 0x0B
PLAY_S2C_DISCONNECT = 0x20
PLAY_S2C_KEEP_ALIVE = 0x2C
PLAY_S2C_PING = 0x3D
PLAY_S2C_POSITION = 0x48


def get_protocol_spec(protocol_version: int) -> ProtocolSpec:
    """Return the packet-ID mapping for a supported Minecraft protocol version."""
    if protocol_version not in PROTOCOL_SPECS:
        supported = ", ".join(f"{k} ({v.version_name})" for k, v in sorted(PROTOCOL_SPECS.items()))
        raise ValueError(f"Unsupported protocol_version={protocol_version}; supported: {supported}")
    return PROTOCOL_SPECS[protocol_version]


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


def build_handshake(
    host: str,
    port: int,
    next_state: int,
    protocol_version: int = DEFAULT_PROTOCOL_VERSION,
) -> bytes:
    payload = (
        encode_varint(protocol_version)
        + encode_string(host)
        + struct.pack(">H", port)
        + encode_varint(next_state)
    )
    return pack_packet(0x00, payload, compression_threshold=-1)


def build_login_start(
    username: str,
    protocol_version: int = DEFAULT_PROTOCOL_VERSION,
) -> bytes:
    spec = get_protocol_spec(protocol_version)
    uid = offline_player_uuid(username)
    return pack_packet(spec.login_c2s_start, encode_string(username) + uid.bytes, compression_threshold=-1)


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
class BotLiveState:
    username: str
    phase: str = "connecting"
    entered_play: bool = False
    in_play: bool = False
    disconnected: bool = False
    unexpected_disconnect: bool = False
    disconnect_reason: Optional[str] = None
    error_kind: str = "none"  # none | timeout | refused | disconnect | protocol
    keep_alives_answered: int = 0
    chunks_received: int = 0
    chunk_batches_received: int = 0
    position_updates_sent: int = 0


@dataclass
class BotSessionResult:
    username: str
    connected_play: bool
    entered_play: bool
    keep_alives_answered: int
    avg_keepalive_gap_ms: Optional[float]
    disconnect_reason: Optional[str] = None
    chunks_received: int = 0
    error_kind: str = "none"


def validate_workload(workload: str) -> str:
    if workload not in VALID_WORKLOADS:
        raise ValueError(f"Unsupported workload={workload!r}; expected one of {VALID_WORKLOADS}")
    return workload


async def run_virtual_bot(
    host: str,
    port: int,
    username: str,
    stop_event: asyncio.Event,
    *,
    protocol_version: int = DEFAULT_PROTOCOL_VERSION,
    connect_timeout: float = 8.0,
    workload: str = "baseline",
    bot_index: int = 0,
    state: Optional[BotLiveState] = None,
) -> BotSessionResult:
    """Connect one headless bot through Handshake -> Login -> Config -> Play."""
    validate_workload(workload)
    spec = get_protocol_spec(protocol_version)
    live = state if state is not None else BotLiveState(username=username)
    reader: Optional[asyncio.StreamReader] = None
    writer: Optional[asyncio.StreamWriter] = None
    compression = -1
    keep_alives = 0
    in_play = False
    entered_play = False
    chunks_received = 0
    disconnect_reason: Optional[str] = None
    error_kind = "none"
    pos_x, pos_y, pos_z = 0.0, 64.0, 0.0
    have_pos = False
    sent_loaded = False
    can_fly = False
    flying = False
    turn_offset = 0
    golden_angle = 2.399963229728653

    try:
        live.phase = "connecting"
        reader, writer = await asyncio.wait_for(
            asyncio.open_connection(host, port),
            timeout=connect_timeout,
        )

        # 1. Handshake (next_state=2 Login) + Login Start
        live.phase = "login"
        writer.write(build_handshake(host, port, 2, protocol_version))
        writer.write(build_login_start(username, protocol_version=protocol_version))
        await writer.drain()

        # 2. Login Phase
        while True:
            pkt_id, payload = await asyncio.wait_for(read_packet(reader, compression), timeout=10.0)
            if pkt_id == spec.login_s2c_compress:
                compression, _ = decode_varint(payload, 0)
            elif pkt_id == spec.login_s2c_encryption_request:
                disconnect_reason = "Server requires online-mode authentication (encryption request)"
                error_kind = "disconnect"
                return BotSessionResult(username, False, False, 0, None, disconnect_reason, 0, error_kind)
            elif pkt_id == spec.login_s2c_success:
                writer.write(pack_packet(spec.login_c2s_ack, b"", compression))
                await writer.drain()
                break
            elif pkt_id == spec.login_s2c_disconnect:
                disconnect_reason = payload.decode("utf-8", errors="replace")
                error_kind = "disconnect"
                return BotSessionResult(username, False, False, 0, None, disconnect_reason, 0, error_kind)

        # 3. Configuration Phase
        live.phase = "config"
        writer.write(pack_packet(spec.cfg_c2s_settings, build_client_settings(6), compression))
        await writer.drain()

        while True:
            pkt_id, payload = await asyncio.wait_for(read_packet(reader, compression), timeout=30.0)
            if pkt_id == spec.cfg_s2c_known_packs:
                writer.write(pack_packet(spec.cfg_c2s_known_packs, payload, compression))
                await writer.drain()
            elif pkt_id == spec.cfg_s2c_keep_alive:
                writer.write(pack_packet(spec.cfg_c2s_keep_alive, payload[:8], compression))
                await writer.drain()
            elif pkt_id == spec.cfg_s2c_ping:
                writer.write(pack_packet(spec.cfg_c2s_pong, payload[:4], compression))
                await writer.drain()
            elif pkt_id == spec.cfg_s2c_finish:
                writer.write(pack_packet(spec.cfg_c2s_finish, b"", compression))
                await writer.drain()
                in_play = True
                live.in_play = True
                live.phase = "play"
                break
            elif pkt_id == spec.cfg_s2c_disconnect:
                disconnect_reason = payload.decode("utf-8", errors="replace")
                error_kind = "disconnect"
                return BotSessionResult(username, False, False, 0, None, disconnect_reason, 0, error_kind)

        # 4. Play Phase loop
        step_counter = 0
        move_interval = 0.10 if workload == "explore" else 0.50
        read_timeout = 0.05 if workload == "explore" else 0.25
        last_move = asyncio.get_running_loop().time()

        while not stop_event.is_set():
            now_t = asyncio.get_running_loop().time()
            if have_pos and (now_t - last_move) >= move_interval:
                step_counter += 1
                if workload == "explore":
                    if can_fly and not flying:
                        writer.write(pack_packet(spec.play_c2s_abilities, struct.pack(">b", 0x02), compression))
                        flying = True
                    heading = (bot_index * golden_angle) + (turn_offset * (math.pi / 3.0))
                    if flying:
                        horiz_step = 0.75 if pos_y >= 115.0 else 0.45
                        if pos_y < 118.0:
                            pos_y = min(118.0, pos_y + 0.60)
                        on_ground_flag = 0x00
                    else:
                        horiz_step = 0.35
                        on_ground_flag = 0x01
                    pos_x += horiz_step * math.cos(heading)
                    pos_z += horiz_step * math.sin(heading)
                    move_payload = struct.pack(">dddB", pos_x, pos_y, pos_z, on_ground_flag)
                else:
                    dx = 0.08 if (step_counter % 2 == 0) else -0.08
                    pos_x += dx
                    move_payload = struct.pack(">dddB", pos_x, pos_y, pos_z, 0x01)

                writer.write(pack_packet(spec.play_c2s_position, move_payload, compression))
                await writer.drain()
                live.position_updates_sent += 1
                last_move = now_t

            try:
                pkt_id, payload = await asyncio.wait_for(read_packet(reader, compression), timeout=read_timeout)
            except asyncio.TimeoutError:
                continue

            if pkt_id == spec.play_s2c_keep_alive:
                keep_alives += 1
                live.keep_alives_answered = keep_alives
                writer.write(pack_packet(spec.play_c2s_keep_alive, payload[:8], compression))
                await writer.drain()
            elif pkt_id == spec.play_s2c_ping:
                writer.write(pack_packet(spec.play_c2s_pong, payload[:4], compression))
                await writer.drain()
            elif spec.play_s2c_level_chunk_with_light is not None and pkt_id == spec.play_s2c_level_chunk_with_light:
                chunks_received += 1
                live.chunks_received = chunks_received
            elif pkt_id == spec.play_s2c_chunk_batch_finished:
                live.chunk_batches_received += 1
                writer.write(pack_packet(spec.play_c2s_chunk_batch_received, struct.pack(">f", 20.0), compression))
                await writer.drain()
            elif spec.play_s2c_abilities is not None and pkt_id == spec.play_s2c_abilities:
                if len(payload) >= 1:
                    (ab_flags,) = struct.unpack(">b", payload[:1])
                    can_fly = bool(ab_flags & 0x04)
                    if workload == "explore" and can_fly and not flying:
                        writer.write(pack_packet(spec.play_c2s_abilities, struct.pack(">b", 0x02), compression))
                        await writer.drain()
                        flying = True
            elif pkt_id == spec.play_s2c_position:
                tp_id, next_pos = decode_varint(payload, 0)
                if len(payload) >= next_pos + 56:
                    rx, ry, rz = struct.unpack(">ddd", payload[next_pos : next_pos + 24])
                    (rel_flags,) = struct.unpack(">I", payload[next_pos + 52 : next_pos + 56])
                    pos_x = (pos_x + rx) if (rel_flags & 0x01) else rx
                    pos_y = (pos_y + ry) if (rel_flags & 0x02) else ry
                    pos_z = (pos_z + rz) if (rel_flags & 0x04) else rz
                    have_pos = True
                elif len(payload) >= next_pos + 24:
                    pos_x, pos_y, pos_z = struct.unpack(">ddd", payload[next_pos : next_pos + 24])
                    have_pos = True
                if sent_loaded and workload == "explore":
                    # Rubberband detected on terrain/wall: turn 60 degrees cleanly
                    turn_offset += 1
                writer.write(pack_packet(spec.play_c2s_teleport_confirm, encode_varint(tp_id), compression))
                if not sent_loaded:
                    writer.write(pack_packet(spec.play_c2s_player_loaded, b"", compression))
                    sent_loaded = True
                    entered_play = True
                    live.entered_play = True
                await writer.drain()
            elif pkt_id == spec.play_s2c_disconnect:
                disconnect_reason = payload.decode("utf-8", errors="replace")
                error_kind = "disconnect"
                break

        return BotSessionResult(
            username,
            in_play,
            entered_play,
            keep_alives,
            None,
            disconnect_reason,
            chunks_received,
            error_kind,
        )

    except asyncio.CancelledError:
        return BotSessionResult(
            username, in_play, entered_play, keep_alives, None, disconnect_reason, chunks_received, error_kind
        )
    except (asyncio.TimeoutError, TimeoutError) as exc:
        error_kind = "timeout"
        disconnect_reason = f"Timeout in {live.phase}: {exc}"
        return BotSessionResult(
            username, in_play, entered_play, keep_alives, None, disconnect_reason, chunks_received, error_kind
        )
    except ConnectionRefusedError as exc:
        error_kind = "refused"
        disconnect_reason = str(exc)
        return BotSessionResult(
            username, in_play, entered_play, keep_alives, None, disconnect_reason, chunks_received, error_kind
        )
    except Exception as exc:
        error_kind = "protocol"
        disconnect_reason = str(exc)
        return BotSessionResult(
            username, in_play, entered_play, keep_alives, None, disconnect_reason, chunks_received, error_kind
        )
    finally:
        live.disconnected = True
        live.in_play = False
        live.disconnect_reason = disconnect_reason
        live.error_kind = error_kind
        live.unexpected_disconnect = not stop_event.is_set()
        live.phase = "disconnected"
        if writer is not None:
            try:
                writer.close()
                await writer.wait_closed()
            except Exception:
                pass
