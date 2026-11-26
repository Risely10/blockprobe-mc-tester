"""Unit tests for RCON tick parsing and DB persistence logic."""

from __future__ import annotations

import os
import pytest

from probe.rcon_metrics import parse_list_count, parse_tick_query


def test_parse_tick_query_standard() -> None:
    sample = (
        "Target tick rate: 20.0 per second.\n"
        "Average time per tick: 12.4ms (Target: 50.0ms)\n"
        "Percentiles: P50: 11.8ms P95: 18.2ms P99: 24.1ms, sample: 100"
    )
    metrics = parse_tick_query(sample)
    assert metrics.mspt_avg == pytest.approx(12.4)
    assert metrics.mspt_p50 == pytest.approx(11.8)
    assert metrics.mspt_p95 == pytest.approx(18.2)
    assert metrics.mspt_p99 == pytest.approx(24.1)


def test_parse_list_count() -> None:
    assert parse_list_count("There are 14 of a max of 200 players online: bot1, bot2") == 14
    assert parse_list_count("Unexpected output") is None


def test_db_schema_and_duplicate_protection() -> None:
    dsn = os.environ.get("BLOCKPROBE_DB_DSN")
    if not dsn:
        pytest.skip("BLOCKPROBE_DB_DSN not set")

    from probe import db

    db.init_schema(dsn)
    with db.get_connection(dsn) as conn:
        run_id = db.create_or_get_run(
            conn,
            run_key="pytest-idempotency-check",
            server_profile="unit-test",
            test_type="load",
            target_host="127.0.0.1",
            target_port=25565,
        )
        try:
            rows = [(1.0, 5, 10.0, 9.5, 14.0, 18.0, 1.2, 0)]
            db.insert_tick_samples(conn, run_id, rows)
            # Re-inserting same (run_id, elapsed_s, active_bots) must not duplicate
            db.insert_tick_samples(conn, run_id, rows)
            with conn.cursor() as cur:
                cur.execute("SELECT COUNT(*) FROM tick_samples WHERE run_id = %s;", (run_id,))
                count = cur.fetchone()[0]
            assert count == 1
        finally:
            with conn.cursor() as cur:
                cur.execute("DELETE FROM benchmark_runs WHERE id = %s;", (run_id,))
            conn.commit()
