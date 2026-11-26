"""Staged virtual-player load runner that polls RCON MSPT and proxy RTT into PostgreSQL."""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import os
import subprocess
import time
import uuid
from typing import List, Optional

from dotenv import load_dotenv

from probe import db
from probe.protocol import DEFAULT_PROTOCOL_VERSION, BotSessionResult, run_virtual_bot
from probe.rcon_metrics import RconClient
from probe.shockbyte_probe import server_list_ping


async def run_load_campaign(
    *,
    host: str,
    port: int,
    rcon_host: str,
    rcon_port: int,
    rcon_password: str,
    profile: str,
    max_bots: int = 50,
    step: int = 10,
    hold_seconds: int = 8,
    protocol_version: int = DEFAULT_PROTOCOL_VERSION,
    test_type: str = "load",
    skip_rcon: bool = False,
    save_db: bool = True,
    dsn: Optional[str] = None,
) -> dict:
    run_id: Optional[int] = None
    conn = None
    if save_db:
        db.init_schema(dsn)
        conn = db.get_connection(dsn)
        git_sha = _current_git_sha()
        run_id = db.create_or_get_run(
            conn,
            run_key=f"{test_type}-{profile}-{uuid.uuid4().hex[:8]}",
            server_profile=profile,
            test_type=test_type,
            target_host=host,
            target_port=port,
            git_sha=git_sha,
            notes=f"Ramping 0->{max_bots} bots in steps of {step} ({hold_seconds}s per stage)",
        )

    stop_events: List[asyncio.Event] = []
    bot_tasks: List[asyncio.Task[BotSessionResult]] = []
    samples = []
    start_time = time.monotonic()
    crashed = False
    max_bots_under_50ms = 0

    try:
        stages = list(range(step, max_bots + 1, step))
        if not stages or stages[-1] != max_bots:
            stages.append(max_bots)

        bot_counter = 0
        for target_bots in stages:
            while bot_counter < target_bots:
                bot_counter += 1
                ev = asyncio.Event()
                stop_events.append(ev)
                task = asyncio.create_task(
                    run_virtual_bot(
                        host,
                        port,
                        f"bp_bot_{bot_counter:03d}",
                        ev,
                        protocol_version=protocol_version,
                    )
                )
                bot_tasks.append(task)
                await asyncio.sleep(0.05)  # smooth join stagger

            for _ in range(hold_seconds):
                await asyncio.sleep(1.0)
                elapsed = round(time.monotonic() - start_time, 2)
                ping = server_list_ping(host, port, protocol_version=protocol_version, timeout=2.0)

                mspt_avg = mspt_p50 = mspt_p95 = mspt_p99 = None
                online_count = sum(1 for t in bot_tasks if not t.done())
                disconnects = sum(1 for t in bot_tasks if t.done())

                if not skip_rcon:
                    try:
                        with RconClient(rcon_host, rcon_port, rcon_password, timeout=3.0) as rcon:
                            tm = rcon.query_ticks()
                            mspt_avg = tm.mspt_avg
                            mspt_p50 = tm.mspt_p50
                            mspt_p95 = tm.mspt_p95
                            mspt_p99 = tm.mspt_p99
                            srv_players = rcon.query_player_count()
                            if srv_players is not None:
                                online_count = srv_players
                    except Exception as exc:
                        print(f"[load] RCON warning at t={elapsed}s: {exc}", flush=True)
                        if not ping.ok:
                            crashed = True
                elif not ping.ok:
                    crashed = True

                if mspt_p95 is not None and mspt_p95 <= 50.0 and online_count > max_bots_under_50ms:
                    max_bots_under_50ms = online_count

                samples.append((
                    elapsed,
                    online_count,
                    mspt_avg,
                    mspt_p50,
                    mspt_p95,
                    mspt_p99,
                    ping.rtt_ms,
                    disconnects,
                ))
                print(
                    f"[t={elapsed:5.1f}s] bots={online_count:3d} "
                    f"mspt_avg={mspt_avg} mspt_p95={mspt_p95} rtt={ping.rtt_ms} disconnects={disconnects}",
                    flush=True,
                )
                if crashed:
                    break
            if crashed:
                break
    finally:
        for ev in stop_events:
            ev.set()
        for task in bot_tasks:
            if not task.done():
                task.cancel()
        with contextlib.suppress(Exception):
            await asyncio.gather(*bot_tasks, return_exceptions=True)

        if conn is not None and run_id is not None:
            db.insert_tick_samples(conn, run_id, samples)
            db.finish_run(
                conn,
                run_id,
                server_crashed=crashed,
                max_bots_under_50ms=max_bots_under_50ms,
            )
            conn.close()

    return {
        "run_id": run_id,
        "samples": len(samples),
        "max_bots_under_50ms": max_bots_under_50ms,
        "crashed": crashed,
    }


def _current_git_sha() -> str:
    try:
        out = subprocess.check_output(["git", "rev-parse", "--short", "HEAD"], stderr=subprocess.DEVNULL)
        return out.decode().strip() or "local"
    except Exception:
        return "local"


def main() -> None:
    load_dotenv()
    parser = argparse.ArgumentParser(description="Run BlockProbe staged virtual-player load test")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=25577)
    parser.add_argument("--rcon-host", default="127.0.0.1")
    parser.add_argument("--rcon-port", type=int, default=25575)
    parser.add_argument("--rcon-password", default=os.environ.get("RCON_PASSWORD", "blockprobe_rcon"))
    parser.add_argument("--profile", default="vanilla-default")
    parser.add_argument("--max-bots", type=int, default=50)
    parser.add_argument("--step", type=int, default=10)
    parser.add_argument("--hold-seconds", type=int, default=8)
    parser.add_argument("--protocol-version", type=int, default=DEFAULT_PROTOCOL_VERSION)
    parser.add_argument("--test-type", default="load", choices=["load", "proxy_fault"])
    parser.add_argument("--skip-rcon", action="store_true")
    parser.add_argument("--no-db", action="store_true")
    args = parser.parse_args()

    summary = asyncio.run(
        run_load_campaign(
            host=args.host,
            port=args.port,
            rcon_host=args.rcon_host,
            rcon_port=args.rcon_port,
            rcon_password=args.rcon_password,
            profile=args.profile,
            max_bots=args.max_bots,
            step=args.step,
            hold_seconds=args.hold_seconds,
            protocol_version=args.protocol_version,
            test_type=args.test_type,
            skip_rcon=args.skip_rcon,
            save_db=not args.no_db,
        )
    )
    print(f"Load campaign complete: {summary}")


if __name__ == "__main__":
    main()
