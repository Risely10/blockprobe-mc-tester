"""Run virtual-player load tests through the C++ proxy with network fault injection."""

from __future__ import annotations

import argparse
import asyncio
import json
import socket
import subprocess
import tempfile
import time
from pathlib import Path

from dotenv import load_dotenv

from probe import db
from probe.load_runner import run_load_campaign
from probe.protocol import DEFAULT_PROTOCOL_VERSION

ROOT_DIR = Path(__file__).resolve().parent.parent
PROXY_BIN = ROOT_DIR / "proxy" / "build" / "blockprobe_proxy"


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def main() -> None:
    load_dotenv()
    parser = argparse.ArgumentParser(description="Run BlockProbe C++ proxy fault-injection campaign")
    parser.add_argument("--target-host", default="127.0.0.1")
    parser.add_argument("--target-port", type=int, default=25565)
    parser.add_argument("--rcon-host", default="127.0.0.1")
    parser.add_argument("--rcon-port", type=int, default=25575)
    parser.add_argument("--rcon-password", default="blockprobe_rcon")
    parser.add_argument("--profile", default="vanilla-delay40ms-jitter15ms")
    parser.add_argument("--delay-ms", type=int, default=40)
    parser.add_argument("--jitter-ms", type=int, default=15)
    parser.add_argument("--truncate-pct", type=float, default=0.0)
    parser.add_argument("--corrupt-pct", type=float, default=0.0)
    parser.add_argument("--strict-framing", action="store_true")
    parser.add_argument("--max-bots", type=int, default=20)
    parser.add_argument("--step", type=int, default=10)
    parser.add_argument("--warmup-seconds", type=int, default=2)
    parser.add_argument("--stage-duration", "--hold-seconds", dest="stage_duration", type=int, default=6)
    parser.add_argument("--workload", default="baseline", choices=["baseline", "explore"])
    parser.add_argument("--protocol-version", type=int, default=DEFAULT_PROTOCOL_VERSION)
    parser.add_argument("--export-dir", default=None)
    parser.add_argument("--skip-rcon", action="store_true")
    args = parser.parse_args()

    if not PROXY_BIN.exists():
        raise FileNotFoundError(f"Missing {PROXY_BIN}; build with `make -C proxy`")

    listen_port = _free_port()
    with tempfile.TemporaryDirectory() as tmpdir:
        stats_path = Path(tmpdir) / "fault_proxy_stats.json"
        cmd = [
            str(PROXY_BIN),
            "--listen-host", "127.0.0.1",
            "--listen-port", str(listen_port),
            "--target-host", args.target_host,
            "--target-port", str(args.target_port),
            "--delay-ms", str(args.delay_ms),
            "--jitter-ms", str(args.jitter_ms),
            "--truncate-pct", str(args.truncate_pct),
            "--corrupt-pct", str(args.corrupt_pct),
            "--stats-out", str(stats_path),
        ]
        if args.strict_framing:
            cmd.append("--strict-framing")

        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        try:
            deadline = time.monotonic() + 3.0
            while time.monotonic() < deadline:
                try:
                    with socket.create_connection(("127.0.0.1", listen_port), timeout=0.5):
                        break
                except OSError:
                    time.sleep(0.05)

            summary = asyncio.run(
                run_load_campaign(
                    host="127.0.0.1",
                    port=listen_port,
                    rcon_host=args.rcon_host,
                    rcon_port=args.rcon_port,
                    rcon_password=args.rcon_password,
                    profile=args.profile,
                    max_bots=args.max_bots,
                    step=args.step,
                    warmup_seconds=args.warmup_seconds,
                    stage_duration=args.stage_duration,
                    workload=args.workload,
                    protocol_version=args.protocol_version,
                    direct_mc_port=args.target_port,
                    export_dir=Path(args.export_dir) if args.export_dir else None,
                    test_type="proxy_fault",
                    skip_rcon=args.skip_rcon,
                    save_db=True,
                )
            )
        finally:
            proc.terminate()
            proc.wait(timeout=3.0)

        proxy_stats = {}
        if stats_path.exists():
            proxy_stats = json.loads(stats_path.read_text(encoding="utf-8"))
            if summary.get("run_id"):
                with db.get_connection() as conn:
                    with conn.cursor() as cur:
                        cur.execute(
                            "UPDATE benchmark_runs SET notes = %s WHERE id = %s;",
                            (json.dumps(proxy_stats), summary["run_id"]),
                        )
                    conn.commit()
        compact = {k: v for k, v in summary.items() if k not in ("raw_samples", "metadata")}
        print(f"Proxy fault campaign complete: {compact}")
        print(f"C++ proxy telemetry: {proxy_stats}")


if __name__ == "__main__":
    main()
