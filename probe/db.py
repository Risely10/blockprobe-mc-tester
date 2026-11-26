"""PostgreSQL schema initialization and safe benchmark persistence."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Iterable, Optional

import psycopg

DEFAULT_DSN = os.environ.get(
    "BLOCKPROBE_DB_DSN",
    "postgresql://blockprobe:blockprobe@127.0.0.1:5432/blockprobe",
)

ROOT_DIR = Path(__file__).resolve().parent.parent


def get_connection(dsn: Optional[str] = None) -> psycopg.Connection:
    return psycopg.connect(dsn or DEFAULT_DSN, autocommit=False)


def init_schema(dsn: Optional[str] = None) -> None:
    schema_sql = (ROOT_DIR / "db" / "schema.sql").read_text(encoding="utf-8")
    analytics_sql = (ROOT_DIR / "sql" / "analytics.sql").read_text(encoding="utf-8")
    with get_connection(dsn) as conn:
        with conn.cursor() as cur:
            cur.execute(schema_sql)
            cur.execute(analytics_sql)
        conn.commit()


def create_or_get_run(
    conn: psycopg.Connection,
    *,
    run_key: str,
    server_profile: str,
    test_type: str,
    target_host: str,
    target_port: int,
    git_sha: str = "local",
    notes: str = "",
) -> int:
    with conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO benchmark_runs (
                run_key, server_profile, test_type, target_host, target_port, git_sha, notes
            )
            VALUES (%s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (run_key) DO UPDATE
                SET notes = EXCLUDED.notes
            RETURNING id;
            """,
            (run_key, server_profile, test_type, target_host, target_port, git_sha, notes),
        )
        row = cur.fetchone()
        assert row is not None
        conn.commit()
        return int(row[0])


def finish_run(
    conn: psycopg.Connection,
    run_id: int,
    *,
    server_crashed: bool = False,
    max_bots_under_50ms: Optional[int] = None,
) -> None:
    with conn.cursor() as cur:
        cur.execute(
            """
            UPDATE benchmark_runs
            SET finished_at = NOW(),
                server_crashed = %s,
                max_bots_under_50ms = COALESCE(%s, max_bots_under_50ms)
            WHERE id = %s;
            """,
            (server_crashed, max_bots_under_50ms, run_id),
        )
        conn.commit()


def insert_tick_samples(
    conn: psycopg.Connection,
    run_id: int,
    samples: Iterable[tuple],
) -> int:
    """Insert (elapsed_s, active_bots, mspt_avg, mspt_p50, mspt_p95, mspt_p99, rtt_ms, disconnects) safely."""
    rows = [(run_id, *s) for s in samples]
    if not rows:
        return 0
    with conn.cursor() as cur:
        cur.executemany(
            """
            INSERT INTO tick_samples (
                run_id, elapsed_s, active_bots, mspt_avg, mspt_p50, mspt_p95, mspt_p99, rtt_ms, disconnects
            )
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (run_id, elapsed_s, active_bots) DO NOTHING;
            """,
            rows,
        )
        conn.commit()
    return len(rows)


def insert_fuzz_cases(
    conn: psycopg.Connection,
    run_id: int,
    cases: Iterable[tuple],
) -> int:
    """Insert (case_index, seed, phase, mutation_type, payload_hex, outcome, response_ms, server_alive_after)."""
    rows = [(run_id, *c) for c in cases]
    if not rows:
        return 0
    with conn.cursor() as cur:
        cur.executemany(
            """
            INSERT INTO fuzz_cases (
                run_id, case_index, seed, phase, mutation_type, payload_hex, outcome, response_ms, server_alive_after
            )
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (run_id, case_index) DO NOTHING;
            """,
            rows,
        )
        conn.commit()
    return len(rows)
