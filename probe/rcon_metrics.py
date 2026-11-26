"""Pure-Python RCON client and Minecraft /tick query parser."""

from __future__ import annotations

import re
import socket
import struct
from dataclasses import dataclass
from typing import Optional

_PACKET_AUTH = 3
_PACKET_AUTH_RESPONSE = 2
_PACKET_COMMAND = 2

_TICK_AVG_RE = re.compile(r"Average time per tick:\s*([0-9]+(?:\.[0-9]+)?)ms", re.IGNORECASE)
_TICK_PCT_RE = re.compile(
    r"Percentiles:\s*P50:\s*([0-9]+(?:\.[0-9]+)?)ms\s*P95:\s*([0-9]+(?:\.[0-9]+)?)ms\s*P99:\s*([0-9]+(?:\.[0-9]+)?)ms",
    re.IGNORECASE,
)
_LIST_COUNT_RE = re.compile(r"There are\s+(\d+)\s+of a max", re.IGNORECASE)


@dataclass(frozen=True)
class TickMetrics:
    mspt_avg: Optional[float]
    mspt_p50: Optional[float]
    mspt_p95: Optional[float]
    mspt_p99: Optional[float]
    raw_output: str


def parse_tick_query(output: str) -> TickMetrics:
    """Parse `/tick query` output from Minecraft 1.20.3+ / 1.21.x servers."""
    avg_match = _TICK_AVG_RE.search(output)
    pct_match = _TICK_PCT_RE.search(output)
    return TickMetrics(
        mspt_avg=float(avg_match.group(1)) if avg_match else None,
        mspt_p50=float(pct_match.group(1)) if pct_match else None,
        mspt_p95=float(pct_match.group(2)) if pct_match else None,
        mspt_p99=float(pct_match.group(3)) if pct_match else None,
        raw_output=output.strip(),
    )


def parse_list_count(output: str) -> Optional[int]:
    """Parse `/list` output to verify active player count reported by server."""
    match = _LIST_COUNT_RE.search(output)
    return int(match.group(1)) if match else None


class RconClient:
    """Minimal synchronous Source RCON client over TCP."""

    def __init__(self, host: str, port: int, password: str, timeout: float = 3.0) -> None:
        self.host = host
        self.port = port
        self.password = password
        self.timeout = timeout
        self._sock: Optional[socket.socket] = None
        self._req_id = 1

    def __enter__(self) -> "RconClient":
        self.connect()
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()

    def connect(self) -> None:
        sock = socket.create_connection((self.host, self.port), timeout=self.timeout)
        sock.settimeout(self.timeout)
        self._sock = sock
        req_id, resp_type, _ = self._roundtrip(_PACKET_AUTH, self.password)
        if req_id == -1 or resp_type != _PACKET_AUTH_RESPONSE:
            self.close()
            raise PermissionError("RCON authentication failed")

    def close(self) -> None:
        if self._sock is not None:
            try:
                self._sock.close()
            finally:
                self._sock = None

    def command(self, cmd: str) -> str:
        if self._sock is None:
            self.connect()
        _, _, body = self._roundtrip(_PACKET_COMMAND, cmd)
        return body

    def query_ticks(self) -> TickMetrics:
        return parse_tick_query(self.command("tick query"))

    def query_player_count(self) -> Optional[int]:
        return parse_list_count(self.command("list"))

    def _roundtrip(self, pkt_type: int, payload: str) -> tuple[int, int, str]:
        assert self._sock is not None
        req_id = self._req_id
        self._req_id += 1
        encoded = payload.encode("utf-8")
        body = struct.pack("<ii", req_id, pkt_type) + encoded + b"\x00\x00"
        frame = struct.pack("<i", len(body)) + body
        self._sock.sendall(frame)

        len_bytes = self._recv_exact(4)
        (resp_len,) = struct.unpack("<i", len_bytes)
        if resp_len < 10 or resp_len > 65536:
            raise ValueError(f"Unexpected RCON packet length: {resp_len}")
        resp = self._recv_exact(resp_len)
        resp_id, resp_type = struct.unpack("<ii", resp[:8])
        resp_body = resp[8:-2].decode("utf-8", errors="replace")
        return resp_id, resp_type, resp_body

    def _recv_exact(self, n: int) -> bytes:
        assert self._sock is not None
        chunks = []
        remaining = n
        while remaining > 0:
            chunk = self._sock.recv(remaining)
            if not chunk:
                raise EOFError("RCON connection closed unexpectedly")
            chunks.append(chunk)
            remaining -= len(chunk)
        return b"".join(chunks)
