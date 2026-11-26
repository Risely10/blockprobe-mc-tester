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
                "v_fuzz_summary",
                "v_latency_percentiles",
            ):
                cur.execute(f"SELECT * FROM {view_name} LIMIT 10;")
                _ = cur.fetchall()
