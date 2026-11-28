"""Regression tests for failure classification, accurate in-game counting, and capacity reporting."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Optional

from probe.diagnostics import (
    FAILURE_CONFIRMED_SERVER_EXIT,
    FAILURE_MISSING_TICK_METRICS,
    FAILURE_NONE,
    FAILURE_PROXY_TIMEOUT,
    FAILURE_SERVER_UNREACHABLE,
)
from probe.load_runner import run_load_campaign
from probe.protocol import BotLiveState, BotSessionResult
from probe.rcon_metrics import TickMetrics
from probe.shockbyte_probe import PingResult


class _FakeRcon:
    def __init__(self, ticks: Optional[TickMetrics], player_count: Optional[int] = None, raise_exc: bool = False) -> None:
        self._ticks = ticks
        self._player_count = player_count
        self._raise_exc = raise_exc

    def __enter__(self) -> "_FakeRcon":
        if self._raise_exc:
            raise ConnectionRefusedError("RCON unavailable")
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        return None

    def command(self, cmd: str) -> str:
        return ""

    def query_ticks(self) -> TickMetrics:
        assert self._ticks is not None
        return self._ticks

    def query_player_count(self) -> Optional[int]:
        return self._player_count


def test_proxy_timeout_distinguished_from_server_crash() -> None:
    def ping_fn(host: str, port: int, **kwargs) -> PingResult:
        if port == 25577:
            return PingResult(False, None, None, None, None, "timed out")
        return PingResult(True, 1.5, 0, 200, "Paper 26.2")

    async def timeout_bot(host, port, username, stop_event, *, state: BotLiveState, **kwargs):
        state.phase = "connecting"
        state.error_kind = "timeout"
        state.disconnected = True
        state.unexpected_disconnect = True
        return BotSessionResult(username, False, False, 0, None, "Timeout", 0, "timeout")

    summary = asyncio.run(
        run_load_campaign(
            host="127.0.0.1",
            port=25577,
            rcon_host="127.0.0.1",
            rcon_port=25575,
            rcon_password="pw",
            profile="test-proxy-timeout",
            max_bots=2,
            step=2,
            warmup_seconds=0,
            stage_duration=2,
            save_db=False,
            direct_mc_port=25565,
            ping_fn=ping_fn,
            bot_runner=timeout_bot,
            rcon_factory=lambda *a, **kw: _FakeRcon(TickMetrics(10.0, 9.0, 14.0, 18.0, "")),
            server_exit_checker=lambda: (False, ""),
        )
    )
    assert summary["failure_reason"] == FAILURE_PROXY_TIMEOUT
    assert summary["crashed"] is False
    assert summary["bots_entered_play"] == 0


def test_server_unreachable_distinguished_from_crash_and_proxy_timeout() -> None:
    def ping_fn(host: str, port: int, **kwargs) -> PingResult:
        return PingResult(False, None, None, None, None, "[Errno 61] Connection refused")

    async def refused_bot(host, port, username, stop_event, *, state: BotLiveState, **kwargs):
        state.phase = "connecting"
        state.error_kind = "refused"
        state.disconnected = True
        state.unexpected_disconnect = True
        return BotSessionResult(username, False, False, 0, None, "Connection refused", 0, "refused")

    summary = asyncio.run(
        run_load_campaign(
            host="127.0.0.1",
            port=25577,
            rcon_host="127.0.0.1",
            rcon_port=25575,
            rcon_password="pw",
            profile="test-unreachable",
            max_bots=2,
            step=2,
            warmup_seconds=0,
            stage_duration=2,
            save_db=False,
            direct_mc_port=25565,
            ping_fn=ping_fn,
            bot_runner=refused_bot,
            rcon_factory=lambda *a, **kw: _FakeRcon(None, raise_exc=True),
            server_exit_checker=lambda: (False, ""),
        )
    )
    assert summary["failure_reason"] == FAILURE_SERVER_UNREACHABLE
    assert summary["crashed"] is False
    assert summary["bots_entered_play"] == 0


def test_missing_tick_metrics_flagged_when_server_alive() -> None:
    def ping_fn(host: str, port: int, **kwargs) -> PingResult:
        return PingResult(True, 1.2, 4, 200, "Paper 26.2")

    async def healthy_bot(host, port, username, stop_event, *, state: BotLiveState, **kwargs):
        state.phase = "play"
        state.in_play = True
        state.entered_play = True
        await stop_event.wait()
        state.disconnected = True
        return BotSessionResult(username, True, True, 1, None, None, 25, "none")

    summary = asyncio.run(
        run_load_campaign(
            host="127.0.0.1",
            port=25577,
            rcon_host="127.0.0.1",
            rcon_port=25575,
            rcon_password="pw",
            profile="test-missing-metrics",
            max_bots=4,
            step=4,
            warmup_seconds=0,
            stage_duration=2,
            save_db=False,
            ping_fn=ping_fn,
            bot_runner=healthy_bot,
            rcon_factory=lambda *a, **kw: _FakeRcon(TickMetrics(None, None, None, None, "Unknown command"), 4),
            server_exit_checker=lambda: (False, ""),
        )
    )
    assert summary["failure_reason"] == FAILURE_MISSING_TICK_METRICS
    assert summary["crashed"] is False
    assert summary["bots_entered_play"] == 4


def test_confirmed_server_exit_marks_crashed() -> None:
    calls = {"n": 0}

    def ping_fn(host: str, port: int, **kwargs) -> PingResult:
        calls["n"] += 1
        if calls["n"] <= 1:
            return PingResult(True, 1.0, 0, 200, "Vanilla 26.2")
        return PingResult(False, None, None, None, None, "Connection reset by peer")

    async def crashing_bot(host, port, username, stop_event, *, state: BotLiveState, **kwargs):
        state.phase = "play"
        state.in_play = True
        state.entered_play = True
        await asyncio.sleep(0.1)
        state.in_play = False
        state.disconnected = True
        state.unexpected_disconnect = True
        return BotSessionResult(username, True, True, 0, None, "EOF", 10, "disconnect")

    summary = asyncio.run(
        run_load_campaign(
            host="127.0.0.1",
            port=25577,
            rcon_host="127.0.0.1",
            rcon_port=25575,
            rcon_password="pw",
            profile="test-crash",
            max_bots=2,
            step=2,
            warmup_seconds=0,
            stage_duration=2,
            save_db=False,
            ping_fn=ping_fn,
            bot_runner=crashing_bot,
            rcon_factory=lambda *a, **kw: _FakeRcon(None, raise_exc=True),
            server_exit_checker=lambda: (True, "Container mc-server exited code 137"),
        )
    )
    assert summary["failure_reason"] == FAILURE_CONFIRMED_SERVER_EXIT
    assert summary["crashed"] is True
    assert "137" in summary["failure_detail"]


def test_only_bots_that_entered_play_count_as_in_game_and_undetermined_cap_reported(tmp_path: Path) -> None:
    def ping_fn(host: str, port: int, **kwargs) -> PingResult:
        return PingResult(True, 0.8, 2, 200, "Paper 26.2")

    async def mixed_bot(host, port, username, stop_event, *, bot_index: int, state: BotLiveState, **kwargs):
        if bot_index < 2:
            state.phase = "play"
            state.in_play = True
            state.entered_play = True
            state.chunks_received = 49
            await stop_event.wait()
            state.disconnected = True
            return BotSessionResult(username, True, True, 2, None, None, 49, "none")
        if bot_index == 2:
            # Stalled in config phase (must NEVER count as in-game player)
            state.phase = "config"
            await stop_event.wait()
            state.disconnected = True
            return BotSessionResult(username, False, False, 0, None, None, 0, "none")
        # Rejected by whitelist during login
        state.phase = "disconnected"
        state.disconnected = True
        state.unexpected_disconnect = True
        state.error_kind = "disconnect"
        return BotSessionResult(username, False, False, 0, None, "Not whitelisted", 0, "disconnect")

    summary = asyncio.run(
        run_load_campaign(
            host="127.0.0.1",
            port=25577,
            rcon_host="127.0.0.1",
            rcon_port=25575,
            rcon_password="pw",
            profile="paper-26.2",
            workload="explore",
            max_bots=4,
            step=4,
            warmup_seconds=1,
            stage_duration=2,
            settle_timeout=0.5,
            save_db=False,
            export_dir=tmp_path,
            ping_fn=ping_fn,
            bot_runner=mixed_bot,
            rcon_factory=lambda *a, **kw: _FakeRcon(TickMetrics(12.0, 11.0, 19.5, 22.0, ""), 2),
            server_exit_checker=lambda: (False, ""),
        )
    )
    assert summary["failure_reason"] == FAILURE_NONE
    assert summary["bots_launched"] == 4
    assert summary["bots_entered_play"] == 2
    assert summary["peak_in_game_bots"] == 2
    assert summary["disconnects_total"] == 1
    assert summary["threshold_exceeded"] is False
    assert summary["capacity_status"] == "within_threshold_max_undetermined"
    assert summary["maximum_capacity"] == "undetermined"
    assert summary["highest_load_tested_within_threshold"] == 2
    assert summary["total_chunks_received"] == 98
    assert Path(summary["exported"]["csv"]).exists()
    assert Path(summary["exported"]["json"]).exists()
