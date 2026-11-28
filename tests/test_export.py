"""Tests for raw CSV sample export, JSON metadata export, and profile parsing."""

from __future__ import annotations

import csv
import json
from pathlib import Path

from probe.diagnostics import parse_env_file
from probe.export import export_campaign_artifacts, export_run_artifacts

ROOT_DIR = Path(__file__).resolve().parent.parent


def test_parse_env_file_excludes_secrets() -> None:
    parsed = parse_env_file(ROOT_DIR / "servers" / "paper_tuned.env")
    assert parsed["TYPE"] == "PAPER"
    assert parsed["VERSION"] == "26.2"
    assert parsed["VIEW_DISTANCE"] == "6"
    assert parsed["SEED"] == "20260262"
    assert "RCON_PASSWORD" not in parsed


def test_export_run_and_campaign_artifacts(tmp_path: Path) -> None:
    samples = [
        (1.0, 10, 11.2, 10.5, 16.0, 21.0, 0.8, 0, "warmup", 10, 490),
        (2.0, 10, 9.8, 9.2, 14.5, 18.0, 0.7, 0, "measure", 10, 720),
    ]
    meta = {
        "run_key": "load-paper-explore-r1",
        "campaign_key": "bench-test",
        "server_profile": "paper-26.2",
        "workload": "explore",
        "repeat_index": 1,
        "git": {"commit": "abc1234", "short_sha": "abc1234", "dirty": False},
        "server_version": "Paper 26.2",
        "profile_settings": {"TYPE": "PAPER", "VIEW_DISTANCE": "10"},
        "benchmark_parameters": {"bot_cap": 10, "warmup_seconds": 1, "stage_duration": 1},
        "failure_reason": "none",
        "capacity_status": "within_threshold_max_undetermined",
    }
    paths = export_run_artifacts(tmp_path, run_key="load-paper-explore-r1", metadata=meta, samples=samples)
    assert paths["csv"].exists()
    assert paths["json"].exists()

    with paths["csv"].open("r", encoding="utf-8") as fh:
        rows = list(csv.DictReader(fh))
    assert len(rows) == 2
    assert rows[0]["phase"] == "warmup"
    assert rows[1]["phase"] == "measure"
    assert rows[1]["chunks_received"] == "720"

    loaded_meta = json.loads(paths["json"].read_text(encoding="utf-8"))
    assert loaded_meta["workload"] == "explore"
    assert loaded_meta["git"]["short_sha"] == "abc1234"
    assert loaded_meta["capacity_status"] == "within_threshold_max_undetermined"

    camp = export_campaign_artifacts(
        tmp_path,
        campaign_metadata={"campaign_key": "bench-test"},
        run_summaries=[{"run_key": "load-paper-explore-r1", "server_profile": "paper-26.2", "workload": "explore"}],
        all_sample_rows=[],
    )
    assert camp["campaign_metadata_json"].exists()
    assert camp["run_summaries_csv"].exists()
    assert camp["all_samples_csv"].exists()
