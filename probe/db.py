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
    campaign_key: str = "",
    workload: str = "baseline",
    repeat_index: int = 1,
    server_version: str = "",
    metadata_json: str = "{}",
) -> int:
    with conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO benchmark_runs (
                run_key, campaign_key, server_profile, test_type, workload, repeat_index,
                target_host, target_port, git_sha, server_version, metadata_json, notes
            )
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (run_key) DO UPDATE
                SET notes = EXCLUDED.notes,
                    metadata_json = EXCLUDED.metadata_json
            RETURNING id;
            """,
            (
                run_key,
                campaign_key,
                server_profile,
                test_type,
                workload,
                repeat_index,
                target_host,
                target_port,
                git_sha,
                server_version,
                metadata_json,
                notes,
            ),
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
    failure_reason: str = "none",
    failure_detail: str = "",
    bots_entered_play: Optional[int] = None,
    threshold_exceeded: Optional[bool] = None,
    server_version: Optional[str] = None,
    metadata_json: Optional[str] = None,
) -> None:
    with conn.cursor() as cur:
        cur.execute(
            """
            UPDATE benchmark_runs
            SET finished_at = NOW(),
                server_crashed = %s,
                max_bots_under_50ms = COALESCE(%s, max_bots_under_50ms),
                failure_reason = %s,
                failure_detail = %s,
                bots_entered_play = COALESCE(%s, bots_entered_play),
                threshold_exceeded = COALESCE(%s, threshold_exceeded),
                server_version = COALESCE(%s, server_version),
                metadata_json = COALESCE(%s, metadata_json)
            WHERE id = %s;
            """,
            (
                server_crashed,
                max_bots_under_50ms,
                failure_reason,
                failure_detail,
                bots_entered_play,
                threshold_exceeded,
                server_version,
                metadata_json,
                run_id,
            ),
        )
        conn.commit()


def insert_tick_samples(
    conn: psycopg.Connection,
    run_id: int,
    samples: Iterable[tuple],
) -> int:
    """Insert tick sample rows (8-tuple legacy or 11-tuple with phase/entered/chunks)."""
    rows = []
    for sample in samples:
        if len(sample) == 8:
            elapsed_s, active_bots, mspt_avg, mspt_p50, mspt_p95, mspt_p99, rtt_ms, disconnects = sample
            rows.append((
                run_id,
                elapsed_s,
                active_bots,
                mspt_avg,
                mspt_p50,
                mspt_p95,
                mspt_p99,
                rtt_ms,
                disconnects,
                "measure",
                active_bots,
                0,
            ))
        elif len(sample) == 11:
            rows.append((run_id, *sample))
        else:
            raise ValueError(f"Expected 8 or 11 fields per tick sample, got {len(sample)}")
    if not rows:
        return 0
    with conn.cursor() as cur:
        cur.executemany(
            """
            INSERT INTO tick_samples (
                run_id, elapsed_s, active_bots, mspt_avg, mspt_p50, mspt_p95, mspt_p99,
                rtt_ms, disconnects, phase, bots_entered_play, chunks_received
            )
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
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
