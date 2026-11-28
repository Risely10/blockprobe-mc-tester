"""Subprocess integration test for the compiled C++ blockprobe_proxy binary."""

from __future__ import annotations

import json
import socket
import subprocess
import time
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
PROXY_BIN = ROOT_DIR / "proxy" / "build" / "blockprobe_proxy"


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def test_cpp_proxy_strict_framing_and_stats(tmp_path: Path) -> None:
    if not PROXY_BIN.exists():
        raise AssertionError(f"Missing C++ binary {PROXY_BIN}; run `make -C proxy` first.")

    # Start a tiny echo server on an ephemeral port
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.bind(("127.0.0.1", 0))
    srv.listen(4)
    srv_port = srv.getsockname()[1]

    proxy_port = _free_port()
    stats_path = tmp_path / "proxy_stats.json"

    proc = subprocess.Popen(
        [
            str(PROXY_BIN),
            "--listen-host", "127.0.0.1",
            "--listen-port", str(proxy_port),
            "--target-host", "127.0.0.1",
            "--target-port", str(srv_port),
            "--strict-framing",
            "--stats-out", str(stats_path),
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )

    try:
        # Wait until proxy accepts connections
        deadline = time.monotonic() + 3.0
        cli = None
        while time.monotonic() < deadline:
            try:
                cli = socket.create_connection(("127.0.0.1", proxy_port), timeout=1.0)
                break
            except OSError:
                time.sleep(0.05)
        assert cli is not None, "C++ proxy failed to listen in time"

        # 1. Valid 4-byte Minecraft frame should pass through to upstream
        valid_frame = b"\x03\x00\x01\x02"
        cli.sendall(valid_frame)
        upstream_conn, _ = srv.accept()
        upstream_conn.settimeout(2.0)
        got = upstream_conn.recv(16)
        assert got == valid_frame
        upstream_conn.close()
        cli.close()

        # 2. Overlong 6-byte VarInt should be dropped by --strict-framing
        bad_cli = socket.create_connection(("127.0.0.1", proxy_port), timeout=1.0)
        bad_cli.sendall(b"\x80\x80\x80\x80\x80\x01\x00")
        time.sleep(0.1)
        bad_cli.close()

        proc.terminate()
        proc.wait(timeout=3.0)

        assert stats_path.exists()
        stats = json.loads(stats_path.read_text(encoding="utf-8"))
        assert stats["total_connections"] >= 2
        assert stats["packets_c2s"] == 1
        assert stats["malformed_frames"] == 1
        assert stats["dropped_strict_frames"] == 1
    finally:
        if proc.poll() is None:
            proc.kill()
        srv.close()


def test_python_cli_entrypoints_parse_help() -> None:
    import sys

    for mod in (
        "probe.load_runner",
        "probe.proxy_fault_runner",
        "probe.fuzzer",
        "probe.shockbyte_probe",
        "probe.benchmark",
        "probe.suite",
    ):
        res = subprocess.run(
            [sys.executable, "-m", mod, "--help"],
            cwd=str(ROOT_DIR),
            capture_output=True,
            text=True,
        )
        assert res.returncode == 0, f"{mod} --help failed: {res.stderr}"
