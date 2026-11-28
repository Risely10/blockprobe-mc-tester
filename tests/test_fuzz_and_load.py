"""Integration tests against a live Dockerized Minecraft server + PostgreSQL."""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path

import pytest


def test_live_fuzz_and_load_smoke(tmp_path: Path) -> None:
    mc_host = os.environ.get("BLOCKPROBE_MC_HOST")
    mc_port = int(os.environ.get("BLOCKPROBE_MC_PORT", "25577"))
    rcon_host = os.environ.get("BLOCKPROBE_RCON_HOST", "127.0.0.1")
    rcon_port = int(os.environ.get("BLOCKPROBE_RCON_PORT", "25575"))
    rcon_pass = os.environ.get("RCON_PASSWORD", "blockprobe_rcon")
    dsn = os.environ.get("BLOCKPROBE_DB_DSN")

    if not mc_host or not dsn:
        pytest.skip("Live integration requires BLOCKPROBE_MC_HOST and BLOCKPROBE_DB_DSN")

    from probe import db
    from probe.fuzzer import run_fuzz_campaign
    from probe.load_runner import run_load_campaign

    fuzz_summary = run_fuzz_campaign(
        host=mc_host,
        port=mc_port,
        health_host=rcon_host,
        health_port=25565,
        profile="ci-vanilla",
        count=120,
        seed=42,
        check_every=30,
        save_db=True,
        dsn=dsn,
    )
    assert fuzz_summary["cases_sent"] == 120
    assert fuzz_summary["crashed"] is False

    # 1. Baseline workload smoke test + DB & export verification
    load_summary = asyncio.run(
        run_load_campaign(
            host=mc_host,
            port=mc_port,
            rcon_host=rcon_host,
            rcon_port=rcon_port,
            rcon_password=rcon_pass,
            profile="ci-vanilla",
            workload="baseline",
            max_bots=10,
            step=5,
            warmup_seconds=2,
            stage_duration=4,
            export_dir=tmp_path,
            save_db=True,
            dsn=dsn,
        )
    )
    assert load_summary["failure_reason"] == "none"
    assert load_summary["crashed"] is False
    assert load_summary["bots_entered_play"] >= 10
    assert load_summary["peak_in_game_bots"] >= 10
    assert Path(load_summary["exported"]["csv"]).exists()
    meta_json = json.loads(Path(load_summary["exported"]["json"]).read_text(encoding="utf-8"))
    assert meta_json["workload"] == "baseline"
    assert meta_json["bots_entered_play"] >= 10

    with db.get_connection(dsn) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT COUNT(*) FILTER (WHERE phase = 'measure'),
                       COALESCE(MAX(active_bots), 0),
                       COALESCE(MAX(bots_entered_play), 0),
                       COUNT(*) FILTER (WHERE phase = 'measure' AND mspt_avg IS NOT NULL AND mspt_p95 IS NOT NULL AND mspt_avg > 0)
                FROM tick_samples
                WHERE run_id = %s;
                """,
                (load_summary["run_id"],),
            )
            measure_count, max_active, max_entered, real_mspt_count = cur.fetchone()
            assert measure_count >= 6
            assert max_active >= 10
            assert max_entered >= 10
            assert real_mspt_count >= 6

    # 2. Explore workload smoke test: verify bots enter game, move out, and load chunks
    explore_summary = asyncio.run(
        run_load_campaign(
            host=mc_host,
            port=mc_port,
            rcon_host=rcon_host,
            rcon_port=rcon_port,
            rcon_password=rcon_pass,
            profile="ci-vanilla",
            workload="explore",
            max_bots=4,
            step=4,
            warmup_seconds=2,
            stage_duration=5,
            export_dir=tmp_path,
            save_db=True,
            dsn=dsn,
        )
    )
    assert explore_summary["failure_reason"] == "none"
    assert explore_summary["bots_entered_play"] == 4
    assert explore_summary["total_chunks_received"] > 0
