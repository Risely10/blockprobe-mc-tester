"""Staged virtual-player load runner with warm-up/measurement windows, accurate state & failure classification."""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import os
import time
import uuid
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from dotenv import load_dotenv

from probe import db
from probe.diagnostics import (
    FAILURE_CONFIRMED_SERVER_EXIT,
    FAILURE_MISSING_TICK_METRICS,
    FAILURE_NONE,
    FAILURE_PROXY_TIMEOUT,
    FAILURE_SERVER_UNREACHABLE,
    classify_failure,
    get_git_metadata,
    parse_env_file,
)
from probe.export import export_run_artifacts
from probe.protocol import (
    DEFAULT_PROTOCOL_VERSION,
    VALID_WORKLOADS,
    BotLiveState,
    BotSessionResult,
    run_virtual_bot,
    validate_workload,
)
from probe.rcon_metrics import RconClient
from probe.shockbyte_probe import PingResult, server_list_ping

ROOT_DIR = Path(__file__).resolve().parent.parent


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
    hold_seconds: Optional[int] = None,
    warmup_seconds: int = 0,
    stage_duration: int = 8,
    settle_timeout: Optional[float] = None,
    workload: str = "baseline",
    repeat_index: int = 1,
    campaign_key: str = "",
    protocol_version: int = DEFAULT_PROTOCOL_VERSION,
    test_type: str = "load",
    skip_rcon: bool = False,
    save_db: bool = True,
    dsn: Optional[str] = None,
    direct_mc_port: int = 25565,
    profile_env_path: Optional[Path] = None,
    benchmark_params: Optional[Dict[str, Any]] = None,
    export_dir: Optional[Path] = None,
    ping_fn: Callable[..., PingResult] = server_list_ping,
    bot_runner: Callable[..., Any] = run_virtual_bot,
    rcon_factory: Callable[..., Any] = RconClient,
    server_exit_checker: Optional[Callable[[], Tuple[bool, str]]] = None,
) -> Dict[str, Any]:
    """Run staged virtual-player benchmark and collect tick/RTT/state telemetry."""
    validate_workload(workload)
    measure_seconds = int(stage_duration if hold_seconds is None else hold_seconds)
    warmup_seconds = max(0, int(warmup_seconds))
    measure_seconds = max(1, measure_seconds)
    run_key = f"{test_type}-{profile}-{workload}-r{repeat_index}-{uuid.uuid4().hex[:8]}"

    git_meta = get_git_metadata(ROOT_DIR)
    profile_settings = parse_env_file(profile_env_path)

    initial_ping = ping_fn(host, port, protocol_version=protocol_version, timeout=2.0)
    server_version = initial_ping.version_name or ""

    run_id: Optional[int] = None
    conn = None
    if save_db:
        db.init_schema(dsn)
        conn = db.get_connection(dsn)
        run_id = db.create_or_get_run(
            conn,
            run_key=run_key,
            campaign_key=campaign_key,
            server_profile=profile,
            test_type=test_type,
            workload=workload,
            repeat_index=repeat_index,
            target_host=host,
            target_port=port,
            git_sha=str(git_meta["short_sha"]),
            server_version=server_version,
            notes=f"{workload}: ramping 0->{max_bots} step={step} warmup={warmup_seconds}s measure={measure_seconds}s",
        )

    stop_events: List[asyncio.Event] = []
    bot_states: List[BotLiveState] = []
    bot_tasks: List[asyncio.Task[BotSessionResult]] = []
    creative_granted: set[str] = set()
    samples: List[tuple] = []
    start_time = time.monotonic()

    last_proxy_ping: PingResult = initial_ping
    last_direct_ping: Optional[PingResult] = None
    rcon_errors = 0
    valid_mspt_samples = 0
    proxy_ping_failures = 0
    server_exited = False
    server_exit_detail = ""
    fatal_abort = False

    max_bots_under_50ms = 0
    threshold_exceeded = False
    peak_in_game_bots = 0
    all_joined_entered_play = 0

    def _check_direct_and_exit() -> Tuple[Optional[PingResult], bool, str]:
        nonlocal last_direct_ping, server_exited, server_exit_detail
        if host == rcon_host and port == direct_mc_port:
            dp = last_proxy_ping
        else:
            dp = ping_fn(rcon_host, direct_mc_port, protocol_version=protocol_version, timeout=2.0)
        last_direct_ping = dp
        if server_exit_checker is not None:
            exited, detail = server_exit_checker()
            if exited:
                server_exited = True
                server_exit_detail = detail
        return dp, server_exited, server_exit_detail

    def _poll_rcon_sync(apply_creative: bool) -> Tuple[Any, Optional[int]]:
        with rcon_factory(rcon_host, rcon_port, rcon_password, timeout=3.0) as rcon:
            if apply_creative:
                with contextlib.suppress(Exception):
                    rcon.command("gamemode creative @a[gamemode=!creative]")
            tm = rcon.query_ticks()
            srv_players = rcon.query_player_count()
            return tm, srv_players

    def _count_live() -> Tuple[int, int, int, int]:
        active_in_play = sum(1 for st in bot_states if st.in_play and not st.disconnected)
        entered = sum(1 for st in bot_states if st.entered_play)
        unexpected_disc = sum(1 for st in bot_states if st.unexpected_disconnect)
        chunks_total = sum(st.chunks_received for st in bot_states)
        return active_in_play, entered, unexpected_disc, chunks_total

    async def _sample_once(phase: str) -> bool:
        """Collect one 1-second tick/ping sample; returns False if run should abort early."""
        nonlocal last_proxy_ping, rcon_errors, valid_mspt_samples, proxy_ping_failures
        nonlocal peak_in_game_bots, all_joined_entered_play, max_bots_under_50ms, threshold_exceeded, fatal_abort

        await asyncio.sleep(1.0)
        elapsed = round(time.monotonic() - start_time, 2)
        ping = await asyncio.to_thread(ping_fn, host, port, protocol_version=protocol_version, timeout=2.0)
        last_proxy_ping = ping
        if not server_version and ping.version_name:
            _update_server_version(ping.version_name)

        active_in_play, entered, disconnects, chunks_total = _count_live()
        all_joined_entered_play = max(all_joined_entered_play, entered)

        mspt_avg = mspt_p50 = mspt_p95 = mspt_p99 = None
        reported_online = active_in_play

        if not skip_rcon:
            pending = [st.username for st in bot_states if st.entered_play and st.username not in creative_granted]
            apply_creative = workload == "explore" and bool(pending)
            try:
                tm, srv_players = await asyncio.to_thread(_poll_rcon_sync, apply_creative)
                if apply_creative:
                    creative_granted.update(pending)
                mspt_avg = tm.mspt_avg
                mspt_p50 = tm.mspt_p50
                mspt_p95 = tm.mspt_p95
                mspt_p99 = tm.mspt_p99
                if srv_players is not None and active_in_play > 0:
                    reported_online = min(srv_players, active_in_play)
            except Exception as exc:
                rcon_errors += 1
                print(f"[load] RCON warning at t={elapsed}s: {exc}", flush=True)

        if mspt_avg is not None and mspt_p95 is not None:
            valid_mspt_samples += 1

        if reported_online > peak_in_game_bots:
            peak_in_game_bots = reported_online

        if phase == "measure" and mspt_p95 is not None and reported_online > 0:
            if mspt_p95 > 50.0:
                threshold_exceeded = True
            elif reported_online > max_bots_under_50ms:
                max_bots_under_50ms = reported_online

        samples.append((
            elapsed,
            reported_online,
            mspt_avg,
            mspt_p50,
            mspt_p95,
            mspt_p99,
            ping.rtt_ms,
            disconnects,
            phase,
            entered,
            chunks_total,
        ))
        print(
            f"[t={elapsed:5.1f}s phase={phase:7s}] in_game={reported_online:3d} entered={entered:3d} "
            f"mspt_avg={mspt_avg} mspt_p95={mspt_p95} rtt={ping.rtt_ms} "
            f"disconnects={disconnects} chunks={chunks_total}",
            flush=True,
        )

        if not ping.ok:
            proxy_ping_failures += 1
            dp, exited, _ = await asyncio.to_thread(_check_direct_and_exit)
            if exited:
                fatal_abort = True
                return False
            if dp is not None and not dp.ok and (len(bot_states) > 0 or proxy_ping_failures >= 2):
                fatal_abort = True
                return False
            if proxy_ping_failures >= 2 and entered == 0:
                fatal_abort = True
                return False
        else:
            proxy_ping_failures = 0
        return True

    def _update_server_version(ver: str) -> None:
        nonlocal server_version
        server_version = ver

    try:
        stages = list(range(step, max_bots + 1, step))
        if not stages or stages[-1] != max_bots:
            stages.append(max_bots)

        bot_counter = 0
        for target_bots in stages:
            stage_new = 0
            while bot_counter < target_bots:
                bot_counter += 1
                stage_new += 1
                uname = f"bp_bot_{bot_counter:03d}"
                ev = asyncio.Event()
                st = BotLiveState(username=uname)
                stop_events.append(ev)
                bot_states.append(st)
                task = asyncio.create_task(
                    bot_runner(
                        host,
                        port,
                        uname,
                        ev,
                        protocol_version=protocol_version,
                        workload=workload,
                        bot_index=bot_counter - 1,
                        state=st,
                    )
                )
                bot_tasks.append(task)
                await asyncio.sleep(0.05)

            # Give bots settle window to complete Config -> Play without blocking the event loop
            stage_settle = float(settle_timeout) if settle_timeout is not None else max(12.0, 4.0 + 0.15 * stage_new)
            settle_deadline = time.monotonic() + stage_settle
            while time.monotonic() < settle_deadline:
                done_or_entered = sum(1 for s in bot_states if s.entered_play or s.disconnected)
                if done_or_entered >= len(bot_states):
                    break
                await asyncio.sleep(0.1)

            for _ in range(warmup_seconds):
                ok = await _sample_once("warmup")
                if not ok:
                    break
            if fatal_abort:
                break

            for _ in range(measure_seconds):
                ok = await _sample_once("measure")
                if not ok:
                    break
            if fatal_abort:
                break
    finally:
        for ev in stop_events:
            ev.set()
        for task in bot_tasks:
            if not task.done():
                task.cancel()
        with contextlib.suppress(Exception):
            await asyncio.gather(*bot_tasks, return_exceptions=True)

        # Final counts after graceful shutdown
        active_now, entered_final, disconnects_final, chunks_final = _count_live()
        all_joined_entered_play = max(all_joined_entered_play, entered_final)
        connect_timeouts = sum(1 for s in bot_states if s.error_kind == "timeout")
        connect_refused = sum(1 for s in bot_states if s.error_kind == "refused")

        if last_direct_ping is None and (not last_proxy_ping.ok or all_joined_entered_play == 0):
            _check_direct_and_exit()
        elif server_exit_checker is not None and not server_exited:
            exited, detail = server_exit_checker()
            if exited:
                server_exited = True
                server_exit_detail = detail

        failure_reason, failure_detail = classify_failure(
            proxy_ping_ok=last_proxy_ping.ok,
            proxy_ping_error=last_proxy_ping.error,
            direct_ping_ok=last_direct_ping.ok if last_direct_ping is not None else None,
            direct_ping_error=last_direct_ping.error if last_direct_ping is not None else None,
            rcon_enabled=not skip_rcon,
            rcon_errors=rcon_errors,
            valid_mspt_samples=valid_mspt_samples,
            bots_launched=len(bot_states),
            bots_entered_play=all_joined_entered_play,
            connect_timeout_count=connect_timeouts,
            connect_refused_count=connect_refused,
            server_exited=server_exited,
            server_exit_detail=server_exit_detail,
        )
        server_crashed = failure_reason == FAILURE_CONFIRMED_SERVER_EXIT

        measure_samples = [s for s in samples if s[8] == "measure"]
        stat_pool = measure_samples if measure_samples else samples
        mspt_avgs = [s[2] for s in stat_pool if s[2] is not None]
        mspt_p95s = [s[4] for s in stat_pool if s[4] is not None]
        rtts = [s[6] for s in stat_pool if s[6] is not None]

        # Compute max_bots_under_50ms conservatively across stages where P95 never crossed 50 ms
        stage_worst_p95: Dict[int, float] = {}
        for s in measure_samples:
            bots_n = s[1]
            p95_val = s[4]
            if bots_n > 0 and p95_val is not None:
                stage_worst_p95[bots_n] = max(stage_worst_p95.get(bots_n, 0.0), float(p95_val))
        if stage_worst_p95:
            threshold_exceeded = any(v > 50.0 for v in stage_worst_p95.values())
            under = [b for b, v in stage_worst_p95.items() if v <= 50.0]
            max_bots_under_50ms = max(under) if under else 0
        else:
            max_bots_under_50ms = 0

        if failure_reason != FAILURE_NONE:
            capacity_status = f"failed:{failure_reason}"
            maximum_capacity: Any = "undetermined"
        elif threshold_exceeded:
            capacity_status = "cliff_reached"
            maximum_capacity = max_bots_under_50ms
        elif all_joined_entered_play > 0 and peak_in_game_bots > 0:
            capacity_status = "within_threshold_max_undetermined"
            maximum_capacity = "undetermined"
        else:
            capacity_status = "no_bots"
            maximum_capacity = "undetermined"

        overall_avg_mspt = round(sum(mspt_avgs) / len(mspt_avgs), 2) if mspt_avgs else None
        avg_p95_mspt = round(sum(mspt_p95s) / len(mspt_p95s), 2) if mspt_p95s else None
        worst_p95_mspt = round(max(mspt_p95s), 2) if mspt_p95s else None
        avg_rtt_ms = round(sum(rtts) / len(rtts), 2) if rtts else None

        metadata: Dict[str, Any] = {
            "run_key": run_key,
            "campaign_key": campaign_key,
            "server_profile": profile,
            "test_type": test_type,
            "workload": workload,
            "repeat_index": repeat_index,
            "git": git_meta,
            "server_version": server_version or profile_settings.get("VERSION", ""),
            "profile_settings": profile_settings,
            "benchmark_parameters": benchmark_params or {
                "bot_cap": max_bots,
                "step": step,
                "warmup_seconds": warmup_seconds,
                "stage_duration": measure_seconds,
                "protocol_version": protocol_version,
                "target_host": host,
                "target_port": port,
            },
            "bots_launched": len(bot_states),
            "bots_entered_play": all_joined_entered_play,
            "peak_in_game_bots": peak_in_game_bots,
            "highest_load_tested_within_threshold": max_bots_under_50ms,
            "maximum_capacity": maximum_capacity,
            "threshold_exceeded": threshold_exceeded,
            "capacity_status": capacity_status,
            "failure_reason": failure_reason,
            "failure_detail": failure_detail,
            "server_crashed": server_crashed,
            "overall_avg_mspt": overall_avg_mspt,
            "avg_p95_mspt": avg_p95_mspt,
            "worst_p95_mspt": worst_p95_mspt,
            "avg_rtt_ms": avg_rtt_ms,
            "disconnects_total": disconnects_final,
            "total_chunks_received": chunks_final,
        }
        metadata_json_str = json.dumps(metadata, default=str)

        if conn is not None and run_id is not None:
            db.insert_tick_samples(conn, run_id, samples)
            db.finish_run(
                conn,
                run_id,
                server_crashed=server_crashed,
                max_bots_under_50ms=max_bots_under_50ms,
                failure_reason=failure_reason,
                failure_detail=failure_detail,
                bots_entered_play=all_joined_entered_play,
                threshold_exceeded=threshold_exceeded,
                server_version=str(metadata["server_version"]),
                metadata_json=metadata_json_str,
            )
            conn.close()

        exported_paths: Dict[str, str] = {}
        if export_dir is not None:
            paths = export_run_artifacts(
                export_dir,
                run_key=run_key,
                metadata=metadata,
                samples=samples,
            )
            exported_paths = {k: str(v) for k, v in paths.items()}

    return {
        "run_id": run_id,
        "run_key": run_key,
        "campaign_key": campaign_key,
        "server_profile": profile,
        "workload": workload,
        "repeat_index": repeat_index,
        "server_version": metadata["server_version"],
        "samples": len(samples),
        "bots_launched": len(bot_states),
        "bots_entered_play": all_joined_entered_play,
        "peak_in_game_bots": peak_in_game_bots,
        "max_bots_under_50ms": max_bots_under_50ms,
        "highest_load_tested_within_threshold": max_bots_under_50ms,
        "maximum_capacity": maximum_capacity,
        "threshold_exceeded": threshold_exceeded,
        "capacity_status": capacity_status,
        "crashed": server_crashed,
        "failure_reason": failure_reason,
        "failure_detail": failure_detail,
        "overall_avg_mspt": overall_avg_mspt,
        "avg_p95_mspt": avg_p95_mspt,
        "worst_p95_mspt": worst_p95_mspt,
        "avg_rtt_ms": avg_rtt_ms,
        "disconnects_total": disconnects_final,
        "total_chunks_received": chunks_final,
        "metadata": metadata,
        "raw_samples": samples,
        "exported": exported_paths,
    }


def main() -> None:
    load_dotenv()
    parser = argparse.ArgumentParser(description="Run BlockProbe staged virtual-player load test")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=25577)
    parser.add_argument("--rcon-host", default="127.0.0.1")
    parser.add_argument("--rcon-port", type=int, default=25575)
    parser.add_argument("--rcon-password", default=os.environ.get("RCON_PASSWORD", "blockprobe_rcon"))
    parser.add_argument("--profile", default="vanilla-default")
    parser.add_argument("--workload", default="baseline", choices=list(VALID_WORKLOADS))
    parser.add_argument("--max-bots", type=int, default=50)
    parser.add_argument("--step", type=int, default=10)
    parser.add_argument("--warmup-seconds", type=int, default=3)
    parser.add_argument("--stage-duration", "--hold-seconds", dest="stage_duration", type=int, default=8)
    parser.add_argument("--repeat-index", type=int, default=1)
    parser.add_argument("--campaign-key", default="")
    parser.add_argument("--protocol-version", type=int, default=DEFAULT_PROTOCOL_VERSION)
    parser.add_argument("--direct-mc-port", type=int, default=25565)
    parser.add_argument("--profile-env", default=None)
    parser.add_argument("--export-dir", default=None)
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
            workload=args.workload,
            max_bots=args.max_bots,
            step=args.step,
            warmup_seconds=args.warmup_seconds,
            stage_duration=args.stage_duration,
            repeat_index=args.repeat_index,
            campaign_key=args.campaign_key,
            protocol_version=args.protocol_version,
            direct_mc_port=args.direct_mc_port,
            profile_env_path=Path(args.profile_env) if args.profile_env else None,
            export_dir=Path(args.export_dir) if args.export_dir else None,
            test_type=args.test_type,
            skip_rcon=args.skip_rcon,
            save_db=not args.no_db,
        )
    )
    compact = {k: v for k, v in summary.items() if k not in ("raw_samples", "metadata")}
    print(f"Load campaign complete: {compact}")


if __name__ == "__main__":
    main()
