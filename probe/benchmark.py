"""Isolated, reproducible multi-profile & multi-workload BlockProbe benchmark orchestrator."""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import shutil
import statistics
import subprocess
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from probe import db
from probe.diagnostics import get_git_metadata, parse_env_file
from probe.export import (
    _normalize_sample_row,
    export_campaign_artifacts,
)
from probe.load_runner import run_load_campaign
from probe.protocol import DEFAULT_PROTOCOL_VERSION, VALID_WORKLOADS, BotLiveState, run_virtual_bot, validate_workload
from probe.rcon_metrics import RconClient

ROOT_DIR = Path(__file__).resolve().parent.parent
COMPOSE_FILE = ROOT_DIR / "docker-compose.yml"


@dataclass(frozen=True)
class ProfileTarget:
    name: str
    profile_label: str
    env_relpath: str


PROFILE_CATALOG: Dict[str, ProfileTarget] = {
    "vanilla": ProfileTarget("vanilla", "vanilla-26.2", "servers/vanilla.env"),
    "paper": ProfileTarget("paper", "paper-26.2", "servers/paper.env"),
    "paper_tuned": ProfileTarget("paper_tuned", "paper-26.2-tuned", "servers/paper_tuned.env"),
}


def find_docker_bin() -> str:
    env_bin = os.environ.get("DOCKER_BIN")
    if env_bin and Path(env_bin).exists():
        return env_bin
    in_path = shutil.which("docker")
    if in_path:
        return in_path
    orbstack_bin = Path.home() / ".orbstack" / "bin" / "docker"
    if orbstack_bin.exists():
        return str(orbstack_bin)
    return "docker"


def _compose_env(
    *,
    compose_project: str,
    profile_env: str,
    pg_port: int,
    mc_port: int,
    rcon_port: int,
    proxy_port: int,
    dashboard_port: int,
) -> Dict[str, str]:
    env = os.environ.copy()
    env.update({
        "COMPOSE_PROJECT_NAME": compose_project,
        "MC_PROFILE_ENV": profile_env,
        "PG_PORT": str(pg_port),
        "MC_PORT": str(mc_port),
        "MC_RCON_PORT": str(rcon_port),
        "PROXY_PORT": str(proxy_port),
        "DASHBOARD_PORT": str(dashboard_port),
    })
    return env


def _run_docker(cmd: List[str], *, env: Optional[Dict[str, str]] = None, input_bytes: Optional[bytes] = None) -> subprocess.CompletedProcess:
    return subprocess.run(
        cmd,
        cwd=str(ROOT_DIR),
        env=env,
        input=input_bytes,
        capture_output=True,
        check=True,
    )


def _compose_cmd(docker_bin: str, compose_project: str, *args: str) -> List[str]:
    return [docker_bin, "compose", "-p", compose_project, "-f", str(COMPOSE_FILE), *args]


def check_compose_mc_exit(docker_bin: str, compose_project: str, env: Dict[str, str]) -> Tuple[bool, str]:
    """Inspect mc-server container state inside the isolated benchmark Compose project."""
    try:
        res = _run_docker(
            _compose_cmd(docker_bin, compose_project, "ps", "--all", "--format", "json", "mc-server"),
            env=env,
        )
        raw = res.stdout.decode("utf-8", errors="replace").strip()
        if not raw:
            return (True, "mc-server container disappeared from Compose project")
        records = [json.loads(line) for line in raw.splitlines() if line.strip()]
        for rec in records:
            state = str(rec.get("State", "")).lower()
            exit_code = rec.get("ExitCode")
            if state in ("exited", "dead", "removing"):
                return (True, f"Container {rec.get('Name')} state={state} exit_code={exit_code}")
        return (False, "")
    except Exception:
        return (False, "")


def ensure_world_snapshot(
    *,
    docker_bin: str,
    compose_project: str,
    env: Dict[str, str],
    snapshot_path: Path,
    mc_port: int,
    rcon_port: int,
    rcon_password: str,
    protocol_version: int = DEFAULT_PROTOCOL_VERSION,
) -> str:
    """Create or reuse deterministic Vanilla world snapshot tarball; return its SHA256."""
    snapshot_path.parent.mkdir(parents=True, exist_ok=True)
    if not snapshot_path.exists():
        print(f"[benchmark] Creating reusable warmed world snapshot at {snapshot_path}...", flush=True)
        mc_vol = f"{compose_project}_mc_data"
        _run_docker(_compose_cmd(docker_bin, compose_project, "stop", "mc-server", "proxy"), env=env)
        _run_docker(_compose_cmd(docker_bin, compose_project, "rm", "-f", "mc-server", "proxy"), env=env)
        subprocess.run([docker_bin, "volume", "rm", "-f", mc_vol], cwd=str(ROOT_DIR), capture_output=True)
        snap_env = dict(env)
        snap_env["MC_PROFILE_ENV"] = PROFILE_CATALOG["vanilla"].env_relpath
        _run_docker(
            _compose_cmd(docker_bin, compose_project, "up", "-d", "--wait", "mc-server"),
            env=snap_env,
        )

        # Spawn 1 bot briefly so Vanilla generates the player spawn area chunks before snapshotting
        async def _warm_spawn() -> None:
            ev = asyncio.Event()
            st = BotLiveState("bp_snapshot_seed")
            task = asyncio.create_task(
                run_virtual_bot(
                    "127.0.0.1",
                    mc_port,
                    st.username,
                    ev,
                    protocol_version=protocol_version,
                    workload="baseline",
                    state=st,
                )
            )
            deadline = time.monotonic() + 30.0
            while time.monotonic() < deadline and not st.entered_play and not st.disconnected:
                await asyncio.sleep(0.25)
            await asyncio.sleep(3.0)
            ev.set()
            await task

        asyncio.run(_warm_spawn())
        try:
            with RconClient("127.0.0.1", rcon_port, rcon_password, timeout=5.0) as rcon:
                rcon.command("save-all flush")
        except Exception as exc:
            print(f"[benchmark] Snapshot RCON save-all warning: {exc}", flush=True)
        time.sleep(2.0)
        _run_docker(_compose_cmd(docker_bin, compose_project, "stop", "mc-server"), env=snap_env)
        _run_docker(_compose_cmd(docker_bin, compose_project, "rm", "-f", "mc-server"), env=snap_env)
        tar_res = subprocess.run(
            [
                docker_bin,
                "run",
                "--rm",
                "-v",
                f"{mc_vol}:/data:ro",
                "postgres:16-alpine",
                "tar",
                "-czf",
                "-",
                "-C",
                "/data/world",
                ".",
            ],
            cwd=str(ROOT_DIR),
            capture_output=True,
            check=True,
        )
        snapshot_path.write_bytes(tar_res.stdout)
        subprocess.run([docker_bin, "volume", "rm", "-f", mc_vol], cwd=str(ROOT_DIR), capture_output=True)
        print(f"[benchmark] Saved canonical world snapshot ({len(tar_res.stdout)} bytes).", flush=True)

    return hashlib.sha256(snapshot_path.read_bytes()).hexdigest()


def prepare_profile_server(
    *,
    docker_bin: str,
    compose_project: str,
    profile_target: ProfileTarget,
    snapshot_path: Path,
    pg_port: int,
    mc_port: int,
    rcon_port: int,
    proxy_port: int,
    dashboard_port: int,
    server_warmup_seconds: int = 8,
) -> Dict[str, str]:
    """Reset ephemeral mc_data, restore identical world snapshot, and boot mc-server + proxy."""
    env = _compose_env(
        compose_project=compose_project,
        profile_env=profile_target.env_relpath,
        pg_port=pg_port,
        mc_port=mc_port,
        rcon_port=rcon_port,
        proxy_port=proxy_port,
        dashboard_port=dashboard_port,
    )
    mc_vol = f"{compose_project}_mc_data"
    subprocess.run(_compose_cmd(docker_bin, compose_project, "stop", "mc-server", "proxy"), env=env, capture_output=True)
    subprocess.run(_compose_cmd(docker_bin, compose_project, "rm", "-f", "mc-server", "proxy"), env=env, capture_output=True)
    subprocess.run([docker_bin, "volume", "rm", "-f", mc_vol], cwd=str(ROOT_DIR), capture_output=True)
    _run_docker([
        docker_bin,
        "volume",
        "create",
        "--label",
        f"com.docker.compose.project={compose_project}",
        "--label",
        "com.docker.compose.volume=mc_data",
        mc_vol,
    ])

    restore_script = (
        "mkdir -p /data/world && tar -xzf - -C /data/world && "
        "printf 'settings:\\n  connection-throttle: -1\\n' > /data/bukkit.yml"
    )
    _run_docker(
        [docker_bin, "run", "--rm", "-i", "-v", f"{mc_vol}:/data", "postgres:16-alpine", "sh", "-c", restore_script],
        input_bytes=snapshot_path.read_bytes(),
    )

    _run_docker(_compose_cmd(docker_bin, compose_project, "up", "-d", "--build", "--wait", "mc-server", "proxy"), env=env)

    # Ensure Paper didn't rewrite connection-throttle above -1 on initial boot
    if "paper" in profile_target.name:
        check = subprocess.run(
            _compose_cmd(docker_bin, compose_project, "exec", "-T", "mc-server", "grep", "-q", "connection-throttle: -1", "/data/bukkit.yml"),
            cwd=str(ROOT_DIR),
            env=env,
            capture_output=True,
        )
        if check.returncode != 0:
            _run_docker(
                _compose_cmd(
                    docker_bin,
                    compose_project,
                    "exec",
                    "-T",
                    "mc-server",
                    "sed",
                    "-i",
                    "s/connection-throttle: [0-9-]*/connection-throttle: -1/",
                    "/data/bukkit.yml",
                ),
                env=env,
            )
            _run_docker(_compose_cmd(docker_bin, compose_project, "restart", "mc-server", "proxy"), env=env)
            _run_docker(_compose_cmd(docker_bin, compose_project, "up", "-d", "--wait", "mc-server", "proxy"), env=env)

    if server_warmup_seconds > 0:
        time.sleep(server_warmup_seconds)
    return env


def read_proxy_stats(docker_bin: str, compose_project: str, env: Dict[str, str]) -> Dict[str, Any]:
    try:
        res = subprocess.run(
            _compose_cmd(docker_bin, compose_project, "exec", "-T", "proxy", "cat", "/tmp/proxy_stats.json"),
            cwd=str(ROOT_DIR),
            env=env,
            capture_output=True,
        )
        if res.returncode == 0 and res.stdout:
            return json.loads(res.stdout.decode("utf-8", errors="replace"))
    except Exception:
        pass
    return {}


def run_benchmark_campaign(
    *,
    profiles: List[str],
    workloads: List[str],
    bot_cap: int,
    step: int,
    warmup_seconds: int,
    stage_duration: int,
    repeats: int,
    compose_project: str,
    results_dir: Path,
    pg_port: int,
    mc_port: int,
    rcon_port: int,
    proxy_port: int,
    dashboard_port: int,
    rcon_password: str,
    protocol_version: int = DEFAULT_PROTOCOL_VERSION,
    snapshot_path: Optional[Path] = None,
    teardown: bool = False,
) -> Dict[str, Any]:
    for w in workloads:
        validate_workload(w)
    for p in profiles:
        if p not in PROFILE_CATALOG:
            raise ValueError(f"Unknown profile {p!r}; choose from {list(PROFILE_CATALOG)}")

    docker_bin = find_docker_bin()
    campaign_key = f"bench-{time.strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:6]}"
    campaign_dir = results_dir / campaign_key
    campaign_dir.mkdir(parents=True, exist_ok=True)
    snap_file = snapshot_path or (ROOT_DIR / ".cache" / "world_snapshot_26.2_warmed.tar.gz")

    base_env = _compose_env(
        compose_project=compose_project,
        profile_env=PROFILE_CATALOG[profiles[0]].env_relpath,
        pg_port=pg_port,
        mc_port=mc_port,
        rcon_port=rcon_port,
        proxy_port=proxy_port,
        dashboard_port=dashboard_port,
    )
    dsn = f"postgresql://blockprobe:blockprobe@127.0.0.1:{pg_port}/blockprobe"

    print(f"[benchmark] Starting isolated PostgreSQL in Compose project '{compose_project}' on port {pg_port}...", flush=True)
    _run_docker(_compose_cmd(docker_bin, compose_project, "up", "-d", "--wait", "db"), env=base_env)
    db.init_schema(dsn)

    snapshot_sha256 = ensure_world_snapshot(
        docker_bin=docker_bin,
        compose_project=compose_project,
        env=base_env,
        snapshot_path=snap_file,
        mc_port=mc_port,
        rcon_port=rcon_port,
        rcon_password=rcon_password,
        protocol_version=protocol_version,
    )

    run_summaries: List[Dict[str, Any]] = []
    all_sample_rows: List[List[Any]] = []
    git_meta = get_git_metadata(ROOT_DIR)

    try:
        for repeat_idx in range(1, repeats + 1):
            for prof_name in profiles:
                pt = PROFILE_CATALOG[prof_name]
                for workload in workloads:
                    print(
                        f"\n=== [{campaign_key}] Repeat {repeat_idx}/{repeats} | Profile={pt.profile_label} | Workload={workload} ===",
                        flush=True,
                    )
                    prof_env_dict = prepare_profile_server(
                        docker_bin=docker_bin,
                        compose_project=compose_project,
                        profile_target=pt,
                        snapshot_path=snap_file,
                        pg_port=pg_port,
                        mc_port=mc_port,
                        rcon_port=rcon_port,
                        proxy_port=proxy_port,
                        dashboard_port=dashboard_port,
                    )
                    env_file_path = ROOT_DIR / pt.env_relpath
                    bench_params = {
                        "bot_cap": bot_cap,
                        "step": step,
                        "warmup_seconds": warmup_seconds,
                        "stage_duration": stage_duration,
                        "repeats": repeats,
                        "repeat_index": repeat_idx,
                        "protocol_version": protocol_version,
                        "compose_project": compose_project,
                        "world_snapshot": str(snap_file),
                        "world_snapshot_sha256": snapshot_sha256,
                    }

                    summary = asyncio.run(
                        run_load_campaign(
                            host="127.0.0.1",
                            port=proxy_port,
                            rcon_host="127.0.0.1",
                            rcon_port=rcon_port,
                            rcon_password=rcon_password,
                            profile=pt.profile_label,
                            workload=workload,
                            max_bots=bot_cap,
                            step=step,
                            warmup_seconds=warmup_seconds,
                            stage_duration=stage_duration,
                            repeat_index=repeat_idx,
                            campaign_key=campaign_key,
                            protocol_version=protocol_version,
                            direct_mc_port=mc_port,
                            profile_env_path=env_file_path,
                            benchmark_params=bench_params,
                            export_dir=campaign_dir,
                            dsn=dsn,
                            save_db=True,
                            server_exit_checker=lambda e=prof_env_dict: check_compose_mc_exit(
                                docker_bin, compose_project, e
                            ),
                        )
                    )

                    proxy_stats = read_proxy_stats(docker_bin, compose_project, prof_env_dict)
                    summary["metadata"]["proxy_stats"] = proxy_stats
                    meta_path = Path(summary["exported"]["json"])
                    meta_path.write_text(json.dumps(summary["metadata"], indent=2, default=str) + "\n", encoding="utf-8")

                    if summary.get("run_id"):
                        with db.get_connection(dsn) as conn:
                            with conn.cursor() as cur:
                                cur.execute(
                                    "UPDATE benchmark_runs SET metadata_json = %s WHERE id = %s;",
                                    (json.dumps(summary["metadata"], default=str), summary["run_id"]),
                                )
                            conn.commit()

                    for sample in summary["raw_samples"]:
                        all_sample_rows.append(
                            _normalize_sample_row(
                                sample,
                                run_key=summary["run_key"],
                                campaign_key=campaign_key,
                                server_profile=pt.profile_label,
                                workload=workload,
                                repeat_index=repeat_idx,
                            )
                        )

                    compact = {k: v for k, v in summary.items() if k not in ("raw_samples", "metadata")}
                    run_summaries.append(compact)
    finally:
        # Always remove ephemeral game containers & world volume so existing user worlds are untouched
        subprocess.run(_compose_cmd(docker_bin, compose_project, "stop", "mc-server", "proxy"), env=base_env, capture_output=True)
        subprocess.run(_compose_cmd(docker_bin, compose_project, "rm", "-f", "mc-server", "proxy"), env=base_env, capture_output=True)
        subprocess.run([docker_bin, "volume", "rm", "-f", f"{compose_project}_mc_data"], cwd=str(ROOT_DIR), capture_output=True)
        if teardown:
            subprocess.run(_compose_cmd(docker_bin, compose_project, "down", "-v"), env=base_env, capture_output=True)

    # Aggregate variation per (profile, workload)
    aggregated: List[Dict[str, Any]] = []
    for prof_name in profiles:
        label = PROFILE_CATALOG[prof_name].profile_label
        for workload in workloads:
            matching = [r for r in run_summaries if r["server_profile"] == label and r["workload"] == workload]
            if not matching:
                continue
            avg_mspts = [r["overall_avg_mspt"] for r in matching if r["overall_avg_mspt"] is not None]
            avg_p95s = [r["avg_p95_mspt"] for r in matching if r["avg_p95_mspt"] is not None]
            worst_p95s = [r["worst_p95_mspt"] for r in matching if r["worst_p95_mspt"] is not None]
            any_cliff = any(r["threshold_exceeded"] for r in matching)
            any_fail = any(r["failure_reason"] != "none" for r in matching)
            highest_safe = min(r["highest_load_tested_within_threshold"] for r in matching)
            if any_fail:
                reasons = sorted({r["failure_reason"] for r in matching if r["failure_reason"] != "none"})
                capacity_note = f"run failed ({', '.join(reasons)}); capacity undetermined"
            elif any_cliff:
                capacity_note = f"lag cliff >50 ms crossed above {highest_safe} bots"
            else:
                capacity_note = (
                    f"highest load tested within 50 ms threshold: {highest_safe} bots (maximum capacity undetermined)"
                )
            aggregated.append({
                "server_profile": label,
                "workload": workload,
                "repeats": len(matching),
                "mean_avg_mspt": round(statistics.mean(avg_mspts), 2) if avg_mspts else None,
                "stddev_avg_mspt": round(statistics.pstdev(avg_mspts), 2) if len(avg_mspts) > 1 else 0.0,
                "mean_p95_mspt": round(statistics.mean(avg_p95s), 2) if avg_p95s else None,
                "stddev_p95_mspt": round(statistics.pstdev(avg_p95s), 2) if len(avg_p95s) > 1 else 0.0,
                "min_worst_p95_mspt": round(min(worst_p95s), 2) if worst_p95s else None,
                "max_worst_p95_mspt": round(max(worst_p95s), 2) if worst_p95s else None,
                "total_disconnects": sum(r["disconnects_total"] for r in matching),
                "total_chunks_received": sum(r["total_chunks_received"] for r in matching),
                "threshold_exceeded": any_cliff,
                "any_failure": any_fail,
                "capacity_finding": capacity_note,
            })

    campaign_metadata = {
        "campaign_key": campaign_key,
        "git": git_meta,
        "compose_project": compose_project,
        "world_snapshot": str(snap_file),
        "world_snapshot_sha256": snapshot_sha256,
        "parameters": {
            "profiles": profiles,
            "workloads": workloads,
            "bot_cap": bot_cap,
            "step": step,
            "warmup_seconds": warmup_seconds,
            "stage_duration": stage_duration,
            "repeats": repeats,
            "protocol_version": protocol_version,
        },
        "profile_configs": {p: parse_env_file(ROOT_DIR / PROFILE_CATALOG[p].env_relpath) for p in profiles},
        "aggregated_results": aggregated,
        "runs": run_summaries,
    }

    campaign_paths = export_campaign_artifacts(
        campaign_dir,
        campaign_metadata=campaign_metadata,
        run_summaries=run_summaries,
        all_sample_rows=all_sample_rows,
    )

    latest_dir = results_dir / "latest"
    if latest_dir.exists() or latest_dir.is_symlink():
        shutil.rmtree(latest_dir, ignore_errors=True)
    shutil.copytree(campaign_dir, latest_dir)

    print("\n=== Benchmark Summary by Workload ===", flush=True)
    for row in aggregated:
        print(
            f"[{row['workload']:8s}] {row['server_profile']:18s} | repeats={row['repeats']} | "
            f"avg_mspt={row['mean_avg_mspt']}±{row['stddev_avg_mspt']} ms | "
            f"p95_mspt={row['mean_p95_mspt']}±{row['stddev_p95_mspt']} ms "
            f"(worst={row['max_worst_p95_mspt']} ms) | disconnects={row['total_disconnects']} | "
            f"chunks={row['total_chunks_received']} | {row['capacity_finding']}",
            flush=True,
        )
    print(f"\nExported raw CSV & JSON artifacts to: {campaign_dir}", flush=True)
    if not teardown:
        print(f"To inspect in dashboard: make benchmark-dashboard BENCH_PG_PORT={pg_port} RESULTS_DIR={campaign_dir}", flush=True)

    return {
        "campaign_key": campaign_key,
        "campaign_dir": str(campaign_dir),
        "artifacts": {k: str(v) for k, v in campaign_paths.items()},
        "aggregated_results": aggregated,
        "runs": run_summaries,
        "db_dsn": dsn,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Run reproducible BlockProbe benchmark across Vanilla, Paper, and Paper Tuned")
    parser.add_argument("--profiles", default="vanilla,paper,paper_tuned")
    parser.add_argument("--workloads", default="baseline,explore")
    parser.add_argument("--bot-cap", type=int, default=120)
    parser.add_argument("--step", type=int, default=20)
    parser.add_argument("--warmup-seconds", type=int, default=5)
    parser.add_argument("--stage-duration", type=int, default=10)
    parser.add_argument("--repeats", type=int, default=3)
    parser.add_argument("--compose-project", default="blockprobe-bench")
    parser.add_argument("--results-dir", default="results")
    parser.add_argument("--pg-port", type=int, default=55432)
    parser.add_argument("--mc-port", type=int, default=26565)
    parser.add_argument("--rcon-port", type=int, default=26575)
    parser.add_argument("--proxy-port", type=int, default=26577)
    parser.add_argument("--dashboard-port", type=int, default=8601)
    parser.add_argument("--rcon-password", default=os.environ.get("RCON_PASSWORD", "blockprobe_rcon"))
    parser.add_argument("--protocol-version", type=int, default=DEFAULT_PROTOCOL_VERSION)
    parser.add_argument("--world-snapshot", default=None)
    parser.add_argument("--teardown", action="store_true")
    args = parser.parse_args()

    profiles = [p.strip() for p in args.profiles.split(",") if p.strip()]
    workloads = [w.strip() for w in args.workloads.split(",") if w.strip()]

    run_benchmark_campaign(
        profiles=profiles,
        workloads=workloads,
        bot_cap=args.bot_cap,
        step=args.step,
        warmup_seconds=args.warmup_seconds,
        stage_duration=args.stage_duration,
        repeats=args.repeats,
        compose_project=args.compose_project,
        results_dir=ROOT_DIR / args.results_dir,
        pg_port=args.pg_port,
        mc_port=args.mc_port,
        rcon_port=args.rcon_port,
        proxy_port=args.proxy_port,
        dashboard_port=args.dashboard_port,
        rcon_password=args.rcon_password,
        protocol_version=args.protocol_version,
        snapshot_path=Path(args.world_snapshot) if args.world_snapshot else None,
        teardown=args.teardown,
    )


if __name__ == "__main__":
    main()
