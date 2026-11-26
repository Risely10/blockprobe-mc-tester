"""Integration tests against a live Dockerized Minecraft server + PostgreSQL."""

from __future__ import annotations

import os
import pytest


def test_live_fuzz_and_load_smoke() -> None:
    mc_host = os.environ.get("BLOCKPROBE_MC_HOST")
    mc_port = int(os.environ.get("BLOCKPROBE_MC_PORT", "25577"))
    rcon_host = os.environ.get("BLOCKPROBE_RCON_HOST", "127.0.0.1")
    rcon_port = int(os.environ.get("BLOCKPROBE_RCON_PORT", "25575"))
    rcon_pass = os.environ.get("RCON_PASSWORD", "blockprobe_rcon")
    dsn = os.environ.get("BLOCKPROBE_DB_DSN")

    if not mc_host or not dsn:
        pytest.skip("Live integration requires BLOCKPROBE_MC_HOST and BLOCKPROBE_DB_DSN")

    import asyncio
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

    load_summary = asyncio.run(
        run_load_campaign(
            host=mc_host,
            port=mc_port,
            rcon_host=rcon_host,
            rcon_port=rcon_port,
            rcon_password=rcon_pass,
            profile="ci-vanilla",
            max_bots=10,
            step=5,
            hold_seconds=4,
            save_db=True,
            dsn=dsn,
        )
    )
    assert load_summary["crashed"] is False
    assert load_summary["samples"] >= 4
