"""Safe, low-rate Server List Ping probe (works on local servers and Shockbyte)."""

from __future__ import annotations

import argparse
import json
import os
import socket
import struct
import time
import uuid
from dataclasses import dataclass
from typing import List, Optional

from dotenv import load_dotenv

from probe import db
from probe.protocol import DEFAULT_PROTOCOL_VERSION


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


def read_varint_sock(sock: socket.socket) -> int:
    value = 0
    shift = 0
    for i in range(5):
        raw = sock.recv(1)
        if not raw:
            raise EOFError("Socket closed while reading VarInt")
        b = raw[0]
        value |= (b & 0x7F) << shift
        if (b & 0x80) == 0:
            if value & 0x80000000:
                value -= 0x100000000
            return value
        shift += 7
    raise ValueError("VarInt exceeded 5 bytes")


def recv_exact_sock(sock: socket.socket, length: int) -> bytes:
    buf = bytearray()
    while len(buf) < length:
        chunk = sock.recv(length - len(buf))
        if not chunk:
            raise EOFError("Socket closed mid-packet")
        buf.extend(chunk)
    return bytes(buf)


def pack_mc_string(text: str) -> bytes:
    encoded = text.encode("utf-8")
    return encode_varint(len(encoded)) + encoded


def pack_frame(packet_id: int, payload: bytes = b"") -> bytes:
    body = encode_varint(packet_id) + payload
    return encode_varint(len(body)) + body


@dataclass(frozen=True)
class PingResult:
    ok: bool
    rtt_ms: Optional[float]
    players_online: Optional[int]
    players_max: Optional[int]
    version_name: Optional[str]
    error: Optional[str] = None


def server_list_ping(
    host: str,
    port: int,
    protocol_version: int = DEFAULT_PROTOCOL_VERSION,
    timeout: float = 4.0,
) -> PingResult:
    """Perform one standard Minecraft Status + Ping round-trip (safe, read-only)."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.settimeout(timeout)
    try:
        sock.connect((host, port))
        handshake_payload = (
            encode_varint(protocol_version)
            + pack_mc_string(host)
            + struct.pack(">H", port)
            + encode_varint(1)  # next_state = Status
        )
        sock.sendall(pack_frame(0x00, handshake_payload))
        sock.sendall(pack_frame(0x00))  # Status Request

        frame_len = read_varint_sock(sock)
        frame = recv_exact_sock(sock, frame_len)
        # First VarInt is packet ID (0x00), next is JSON string length
        idx = 0
        pkt_id = 0
        shift = 0
        while True:
            b = frame[idx]
            idx += 1
            pkt_id |= (b & 0x7F) << shift
            if (b & 0x80) == 0:
                break
            shift += 7
        if pkt_id != 0x00:
            return PingResult(False, None, None, None, None, f"Unexpected status packet id {pkt_id}")

        json_len = 0
        shift = 0
        while True:
            b = frame[idx]
            idx += 1
            json_len |= (b & 0x7F) << shift
            if (b & 0x80) == 0:
                break
            shift += 7
        status_data = json.loads(frame[idx : idx + json_len].decode("utf-8", errors="replace"))

        ping_token = int(time.time() * 1000) & 0x7FFFFFFFFFFFFFFF
        t0 = time.perf_counter()
        sock.sendall(pack_frame(0x01, struct.pack(">q", ping_token)))
        pong_len = read_varint_sock(sock)
        pong = recv_exact_sock(sock, pong_len)
        t1 = time.perf_counter()

        if len(pong) < 9 or pong[0] != 0x01:
            return PingResult(False, None, None, None, None, "Invalid ping response")
        rtt_ms = (t1 - t0) * 1000.0
        players = status_data.get("players", {})
        version = status_data.get("version", {})
        return PingResult(
            ok=True,
            rtt_ms=rtt_ms,
            players_online=players.get("online"),
            players_max=players.get("max"),
            version_name=version.get("name"),
        )
    except Exception as exc:
        return PingResult(False, None, None, None, None, str(exc))
    finally:
        sock.close()


def run_ping_series(
    host: str,
    port: int,
    *,
    seconds: int = 30,
    interval_s: float = 1.0,
    protocol_version: int = DEFAULT_PROTOCOL_VERSION,
    save_db: bool = True,
    profile_name: str = "remote-ping",
    dsn: Optional[str] = None,
) -> List[PingResult]:
    # Enforce safe minimum interval >= 0.5s so external hosts (e.g. Shockbyte) are never flooded.
    safe_interval = max(0.5, interval_s)
    results: List[PingResult] = []
    run_id: Optional[int] = None
    conn = None

    if save_db:
        db.init_schema(dsn)
        conn = db.get_connection(dsn)
        run_key = f"ping-{profile_name}-{uuid.uuid4().hex[:8]}"
        run_id = db.create_or_get_run(
            conn,
            run_key=run_key,
            server_profile=profile_name,
            test_type="remote_ping",
            target_host=host,
            target_port=port,
            notes=f"Safe low-rate Server List Ping ({seconds}s @ {safe_interval}s)",
        )

    samples = []
    start = time.monotonic()
    count = max(1, int(seconds / safe_interval))
    try:
        for idx in range(count):
            res = server_list_ping(host, port, protocol_version=protocol_version)
            results.append(res)
            elapsed = round(time.monotonic() - start, 2)
            samples.append((
                elapsed,
                res.players_online or 0,
                None,
                None,
                None,
                None,
                res.rtt_ms,
                0 if res.ok else 1,
            ))
            status_msg = (
                f"[{idx + 1}/{count}] rtt={res.rtt_ms:.2f}ms version={res.version_name}"
                if res.ok
                else f"[{idx + 1}/{count}] error={res.error}"
            )
            print(status_msg, flush=True)
            if idx + 1 < count:
                time.sleep(safe_interval)

        if conn is not None and run_id is not None:
            db.insert_tick_samples(conn, run_id, samples)
            db.finish_run(conn, run_id, server_crashed=False)
    finally:
        if conn is not None:
            conn.close()

    return results


def main() -> None:
    load_dotenv()
    parser = argparse.ArgumentParser(description="Safe low-rate Minecraft Server List Ping probe")
    parser.add_argument("--host", default=os.environ.get("SHOCKBYTE_HOST", "127.0.0.1"))
    parser.add_argument("--port", type=int, default=int(os.environ.get("SHOCKBYTE_PORT", "25565")))
    parser.add_argument("--seconds", type=int, default=30)
    parser.add_argument("--interval", type=float, default=1.0)
    parser.add_argument("--protocol-version", type=int, default=DEFAULT_PROTOCOL_VERSION)
    parser.add_argument("--profile", default="shockbyte-wan")
    parser.add_argument("--no-db", action="store_true")
    args = parser.parse_args()

    results = run_ping_series(
        args.host,
        args.port,
        seconds=args.seconds,
        interval_s=args.interval,
        protocol_version=args.protocol_version,
        save_db=not args.no_db,
        profile_name=args.profile,
    )
    ok_rtts = [r.rtt_ms for r in results if r.ok and r.rtt_ms is not None]
    if ok_rtts:
        ok_rtts.sort()
        p50 = ok_rtts[len(ok_rtts) // 2]
        p95 = ok_rtts[min(len(ok_rtts) - 1, int(len(ok_rtts) * 0.95))]
        print(f"Summary: {len(ok_rtts)}/{len(results)} ok | p50={p50:.2f}ms | p95={p95:.2f}ms")
    else:
        print(f"Summary: 0/{len(results)} probes succeeded.")


if __name__ == "__main__":
    main()
