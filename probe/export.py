"""CSV and JSON exporters for raw tick samples, run summaries, and metadata."""

from __future__ import annotations

import csv
import json
from pathlib import Path
from typing import Any, Dict, Iterable, List

SAMPLE_CSV_COLUMNS = [
    "run_key",
    "campaign_key",
    "server_profile",
    "workload",
    "repeat_index",
    "phase",
    "elapsed_s",
    "active_bots",
    "bots_entered_play",
    "mspt_avg",
    "mspt_p50",
    "mspt_p95",
    "mspt_p99",
    "rtt_ms",
    "disconnects",
    "chunks_received",
]

RUN_SUMMARY_CSV_COLUMNS = [
    "run_key",
    "campaign_key",
    "server_profile",
    "workload",
    "repeat_index",
    "server_version",
    "bots_entered_play",
    "peak_in_game_bots",
    "max_bots_under_50ms",
    "threshold_exceeded",
    "capacity_status",
    "failure_reason",
    "failure_detail",
    "overall_avg_mspt",
    "avg_p95_mspt",
    "worst_p95_mspt",
    "avg_rtt_ms",
    "disconnects_total",
    "total_chunks_received",
    "samples",
]


def _normalize_sample_row(
    sample: tuple,
    *,
    run_key: str,
    campaign_key: str,
    server_profile: str,
    workload: str,
    repeat_index: int,
) -> List[Any]:
    if len(sample) == 8:
        elapsed_s, active_bots, mspt_avg, mspt_p50, mspt_p95, mspt_p99, rtt_ms, disconnects = sample
        phase = "measure"
        entered = active_bots
        chunks = 0
    elif len(sample) == 11:
        (
            elapsed_s,
            active_bots,
            mspt_avg,
            mspt_p50,
            mspt_p95,
            mspt_p99,
            rtt_ms,
            disconnects,
            phase,
            entered,
            chunks,
        ) = sample
    else:
        raise ValueError(f"Expected 8 or 11 fields per sample, got {len(sample)}")
    return [
        run_key,
        campaign_key,
        server_profile,
        workload,
        repeat_index,
        phase,
        elapsed_s,
        active_bots,
        entered,
        mspt_avg,
        mspt_p50,
        mspt_p95,
        mspt_p99,
        rtt_ms,
        disconnects,
        chunks,
    ]


def export_run_artifacts(
    output_dir: Path,
    *,
    run_key: str,
    metadata: Dict[str, Any],
    samples: Iterable[tuple],
) -> Dict[str, Path]:
    """Write per-run raw CSV samples and JSON metadata under output_dir/<run_key>/."""
    run_dir = output_dir / run_key
    run_dir.mkdir(parents=True, exist_ok=True)

    csv_path = run_dir / "tick_samples.csv"
    campaign_key = str(metadata.get("campaign_key", ""))
    server_profile = str(metadata.get("server_profile", ""))
    workload = str(metadata.get("workload", "baseline"))
    repeat_index = int(metadata.get("repeat_index", 1))

    with csv_path.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.writer(fh)
        writer.writerow(SAMPLE_CSV_COLUMNS)
        for sample in samples:
            writer.writerow(
                _normalize_sample_row(
                    sample,
                    run_key=run_key,
                    campaign_key=campaign_key,
                    server_profile=server_profile,
                    workload=workload,
                    repeat_index=repeat_index,
                )
            )

    json_path = run_dir / "metadata.json"
    json_path.write_text(json.dumps(metadata, indent=2, default=str) + "\n", encoding="utf-8")
    return {"csv": csv_path, "json": json_path}


def export_campaign_artifacts(
    output_dir: Path,
    *,
    campaign_metadata: Dict[str, Any],
    run_summaries: List[Dict[str, Any]],
    all_sample_rows: List[List[Any]],
) -> Dict[str, Path]:
    """Write campaign-level combined CSV samples, summary table CSV, and metadata JSON."""
    output_dir.mkdir(parents=True, exist_ok=True)

    samples_csv = output_dir / "all_tick_samples.csv"
    with samples_csv.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.writer(fh)
        writer.writerow(SAMPLE_CSV_COLUMNS)
        writer.writerows(all_sample_rows)

    summaries_csv = output_dir / "run_summaries.csv"
    with summaries_csv.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=RUN_SUMMARY_CSV_COLUMNS, extrasaction="ignore")
        writer.writeheader()
        for row in run_summaries:
            writer.writerow(row)

    meta_json = output_dir / "campaign_metadata.json"
    meta_json.write_text(
        json.dumps(campaign_metadata, indent=2, default=str) + "\n",
        encoding="utf-8",
    )
    return {
        "all_samples_csv": samples_csv,
        "run_summaries_csv": summaries_csv,
        "campaign_metadata_json": meta_json,
    }
