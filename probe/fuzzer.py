"""Deterministic malformed-packet and protocol state-machine fuzzer."""

from __future__ import annotations

import argparse
import os
import random
import socket
import struct
import time
import uuid
from dataclasses import dataclass
from typing import List, Optional, Tuple

from dotenv import load_dotenv

from probe import db
from probe.protocol import (
    DEFAULT_PROTOCOL_VERSION,
    build_handshake,
    build_login_start,
    encode_varint,
    get_protocol_spec,
    pack_packet,
)
from probe.shockbyte_probe import server_list_ping


@dataclass(frozen=True)
class FuzzCase:
    case_index: int
    seed: int
    phase: str
    mutation_type: str
    payload: bytes


def generate_fuzz_case(
    case_index: int,
    seed: int,
    host: str = "127.0.0.1",
    port: int = 25565,
    protocol_version: int = DEFAULT_PROTOCOL_VERSION,
) -> FuzzCase:
    """Deterministically generate one broken or out-of-order Minecraft TCP payload."""
    spec = get_protocol_spec(protocol_version)
    rng = random.Random(seed ^ (case_index * 2654435761))
    category = case_index % 6

    if category == 0:
        # Overlong / invalid 6-byte VarInt length header
        payload = bytes([0x80, 0x80, 0x80, 0x80, 0x80, 0x01, 0x00, 0x00])
        return FuzzCase(case_index, seed, "handshake", "overlong_varint", payload)

    if category == 1:
        # Truncated packet: claims 500 bytes but closes after 10
        payload = encode_varint(500) + bytes(rng.getrandbits(8) for _ in range(10))
        return FuzzCase(case_index, seed, "handshake", "truncated_frame", payload)

    if category == 2:
        # Oversized frame length header (claims ~2GB frame)
        payload = encode_varint(0x7FFFFFFF) + b"\x00\x01\x02\x03"
        return FuzzCase(case_index, seed, "handshake", "oversized_length", payload)

    if category == 3:
        # Valid Handshake into Login, then send Play-state packet ID out-of-order
        hs = build_handshake(host, port, 2, protocol_version)
        bogus_play = pack_packet(spec.play_c2s_position, struct.pack(">dddB", 1e9, -1e9, 1e9, 0x01))
        return FuzzCase(case_index, seed, "login", "out_of_order_state", hs + bogus_play)

    if category == 4:
        # Negative / zero length VarInt followed by random noise
        noise = bytes(rng.getrandbits(8) for _ in range(rng.randint(4, 32)))
        payload = encode_varint(-1) + noise
        return FuzzCase(case_index, seed, "handshake", "negative_length_varint", payload)

    # Category 5: Mutated Login Start with invalid UTF-8 / truncated UUID
    hs = build_handshake(host, port, 2, protocol_version)
    if rng.random() < 0.5:
        mutated = bytearray(build_login_start(f"fuzz_{case_index % 999}", protocol_version=protocol_version))
        cut = rng.randint(1, max(1, len(mutated) - 1))
        payload = hs + bytes(mutated[:cut])
        return FuzzCase(case_index, seed, "login", "truncated_login_start", payload)
    bad_utf8 = pack_packet(0x00, encode_varint(6) + b"\xFF\xFE\xFD\x80\x81\x82")
    return FuzzCase(case_index, seed, "login", "invalid_utf8_login", hs + bad_utf8)


def send_fuzz_case(host: str, port: int, case: FuzzCase, timeout: float = 0.4) -> Tuple[str, float]:
    """Send one fuzz payload over TCP and classify how the server/proxy reacted."""
    t0 = time.perf_counter()
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.settimeout(timeout)
    try:
        sock.connect((host, port))
        sock.sendall(case.payload)
        try:
            resp = sock.recv(512)
            elapsed = (time.perf_counter() - t0) * 1000.0
            if not resp:
                return "rejected_cleanly", elapsed
            return "disconnect_packet_or_reply", elapsed
        except socket.timeout:
            elapsed = (time.perf_counter() - t0) * 1000.0
            return "timeout_ignored", elapsed
        except ConnectionResetError:
            elapsed = (time.perf_counter() - t0) * 1000.0
            return "connection_reset", elapsed
    except Exception:
        elapsed = (time.perf_counter() - t0) * 1000.0
        return "connect_error", elapsed
    finally:
        sock.close()


def run_fuzz_campaign(
    *,
    host: str,
    port: int,
    health_host: str,
    health_port: int,
    profile: str,
    count: int = 500,
    seed: int = 42,
    check_every: int = 50,
    timeout: float = 0.4,
    protocol_version: int = DEFAULT_PROTOCOL_VERSION,
    save_db: bool = True,
    dsn: Optional[str] = None,
) -> dict:
    run_id: Optional[int] = None
    conn = None
    if save_db:
        db.init_schema(dsn)
        conn = db.get_connection(dsn)
        run_id = db.create_or_get_run(
            conn,
            run_key=f"fuzz-{profile}-s{seed}-{uuid.uuid4().hex[:8]}",
            server_profile=profile,
            test_type="fuzz",
            target_host=host,
            target_port=port,
            notes=f"{count} deterministic malformed-packet cases (seed={seed}, protocol={protocol_version})",
        )

    rows = []
    crashed = False
    outcomes: dict[str, int] = {}

    try:
        for idx in range(count):
            case = generate_fuzz_case(
                idx,
                seed,
                host=host,
                port=port,
                protocol_version=protocol_version,
            )
            outcome, resp_ms = send_fuzz_case(host, port, case, timeout=timeout)
            outcomes[outcome] = outcomes.get(outcome, 0) + 1

            alive = True
            if (idx + 1) % check_every == 0 or idx + 1 == count:
                ping = server_list_ping(
                    health_host,
                    health_port,
                    protocol_version=protocol_version,
                    timeout=3.0,
                )
                alive = ping.ok
                if not alive:
                    crashed = True

            rows.append((
                case.case_index,
                case.seed,
                case.phase,
                case.mutation_type,
                case.payload[:64].hex(),
                outcome,
                round(resp_ms, 2),
                alive,
            ))
            if crashed:
                break

        if conn is not None and run_id is not None:
            db.insert_fuzz_cases(conn, run_id, rows)
            db.finish_run(conn, run_id, server_crashed=crashed)
    finally:
        if conn is not None:
            conn.close()

    return {
        "run_id": run_id,
        "cases_sent": len(rows),
        "crashed": crashed,
        "outcomes": outcomes,
    }


def main() -> None:
    load_dotenv()
    parser = argparse.ArgumentParser(description="Run BlockProbe deterministic packet fuzzer")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=25577)
    parser.add_argument("--health-host", default="127.0.0.1")
    parser.add_argument("--health-port", type=int, default=25565)
    parser.add_argument("--profile", default="vanilla-default")
    parser.add_argument("--count", type=int, default=500)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--timeout", type=float, default=0.4)
    parser.add_argument("--protocol-version", type=int, default=DEFAULT_PROTOCOL_VERSION)
    parser.add_argument("--no-db", action="store_true")
    args = parser.parse_args()

    summary = run_fuzz_campaign(
        host=args.host,
        port=args.port,
        health_host=args.health_host,
        health_port=args.health_port,
        profile=args.profile,
        count=args.count,
        seed=args.seed,
        timeout=args.timeout,
        protocol_version=args.protocol_version,
        save_db=not args.no_db,
    )
    print(f"Fuzz campaign complete: {summary}")


if __name__ == "__main__":
    main()
