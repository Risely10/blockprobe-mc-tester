"""Smoke test ensuring the Streamlit dashboard renders cleanly against live PostgreSQL."""

from __future__ import annotations

import os
import pytest


def test_streamlit_dashboard_renders_without_errors() -> None:
    dsn = os.environ.get("BLOCKPROBE_DB_DSN")
    if not dsn:
        pytest.skip("BLOCKPROBE_DB_DSN not set")

    from streamlit.testing.v1 import AppTest

    at = AppTest.from_file("dashboard/app.py", default_timeout=45)
    at.run()
    assert not at.exception
    assert len(at.error) == 0
    # Empty database shows the info banner; populated database renders KPI metrics.
    assert len(at.metric) >= 5 or len(at.info) >= 1
