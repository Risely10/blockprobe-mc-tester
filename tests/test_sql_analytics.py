"""Verify SQL analytics views execute cleanly against live PostgreSQL."""

from __future__ import annotations

import os
import pytest


def test_analytics_views_execute() -> None:
    dsn = os.environ.get("BLOCKPROBE_DB_DSN")
    if not dsn:
        pytest.skip("BLOCKPROBE_DB_DSN not set")

    from probe import db

    db.init_schema(dsn)
    with db.get_connection(dsn) as conn:
        with conn.cursor() as cur:
            for view_name in (
                "v_load_capacity_summary",
                "v_repeat_variation_summary",
                "v_fuzz_summary",
                "v_latency_percentiles",
            ):
                cur.execute(f"SELECT * FROM {view_name} LIMIT 10;")
                _ = cur.fetchall()

        # Verify repeat variation & capacity summary compute across 2 synthetic repeats
        r1 = db.create_or_get_run(
            conn,
            run_key="pytest-repeat-var-1",
            campaign_key="pytest-camp",
            server_profile="pytest-paper",
            test_type="load",
            workload="explore",
            repeat_index=1,
            target_host="127.0.0.1",
            target_port=25577,
        )
        r2 = db.create_or_get_run(
            conn,
            run_key="pytest-repeat-var-2",
            campaign_key="pytest-camp",
            server_profile="pytest-paper",
            test_type="load",
            workload="explore",
            repeat_index=2,
            target_host="127.0.0.1",
            target_port=25577,
        )
        try:
            db.insert_tick_samples(conn, r1, [(2.0, 10, 12.0, 11.0, 18.0, 22.0, 0.9, 0, "measure", 10, 500)])
            db.finish_run(conn, r1, max_bots_under_50ms=10, bots_entered_play=10, threshold_exceeded=False)
            db.insert_tick_samples(conn, r2, [(2.0, 10, 14.0, 13.0, 22.0, 26.0, 1.1, 1, "measure", 10, 520)])
            db.finish_run(conn, r2, max_bots_under_50ms=10, bots_entered_play=10, threshold_exceeded=False)

            with conn.cursor() as cur:
                cur.execute(
                    "SELECT repeat_count, mean_avg_mspt, mean_p95_mspt, stddev_p95_mspt, total_disconnects "
                    "FROM v_repeat_variation_summary WHERE campaign_key = 'pytest-camp';"
                )
                row = cur.fetchone()
                assert row is not None
                assert row[0] == 2
                assert float(row[1]) == pytest.approx(13.0)
                assert float(row[2]) == pytest.approx(20.0)
                assert float(row[3]) == pytest.approx(2.0)
                assert int(row[4]) == 1

                cur.execute(
                    "SELECT capacity_status FROM v_load_capacity_summary WHERE run_id = %s;",
                    (r1,),
                )
                cap_row = cur.fetchone()
                assert cap_row is not None and cap_row[0] == "within_threshold_max_undetermined"
        finally:
            with conn.cursor() as cur:
                cur.execute("DELETE FROM benchmark_runs WHERE id IN (%s, %s);", (r1, r2))
            conn.commit()
