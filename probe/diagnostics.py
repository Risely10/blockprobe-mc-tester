"""Explicit failure classification and system/git diagnostics for BlockProbe."""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Dict, Optional, Tuple

FAILURE_NONE = "none"
FAILURE_PROXY_TIMEOUT = "proxy_timeout"
FAILURE_SERVER_UNREACHABLE = "server_unreachable"
FAILURE_MISSING_TICK_METRICS = "missing_tick_metrics"
FAILURE_CONFIRMED_SERVER_EXIT = "confirmed_server_exit"


def classify_failure(
    *,
    proxy_ping_ok: bool,
    proxy_ping_error: Optional[str],
    direct_ping_ok: Optional[bool],
    direct_ping_error: Optional[str],
    rcon_enabled: bool,
    rcon_errors: int,
    valid_mspt_samples: int,
    bots_launched: int,
    bots_entered_play: int,
    connect_timeout_count: int = 0,
    connect_refused_count: int = 0,
    server_exited: bool = False,
    server_exit_detail: str = "",
) -> Tuple[str, str]:
    """Distinguish proxy timeout, unreachable server, missing tick metrics, and confirmed exit."""
    if server_exited:
        return (
            FAILURE_CONFIRMED_SERVER_EXIT,
            server_exit_detail or "Minecraft server process/container exited unexpectedly.",
        )

    is_timeout_err = bool(
        connect_timeout_count > 0
        or (proxy_ping_error and "timed out" in proxy_ping_error.lower())
    )

    if not proxy_ping_ok and direct_ping_ok is True:
        detail = proxy_ping_error or f"{connect_timeout_count} proxy timeout(s)"
        return (
            FAILURE_PROXY_TIMEOUT,
            f"Proxy endpoint timed out or stalled while direct server ping remained healthy ({detail}).",
        )

    if bots_launched > 0 and bots_entered_play == 0:
        if is_timeout_err and direct_ping_ok is not False:
            return (
                FAILURE_PROXY_TIMEOUT,
                f"Bots timed out before entering Play ({proxy_ping_error or 'connect/handshake timeout'}).",
            )
        if direct_ping_ok is False or not proxy_ping_ok or connect_refused_count > 0:
            reason_hint = direct_ping_error or proxy_ping_error or "connection refused"
            return (
                FAILURE_SERVER_UNREACHABLE,
                f"No bots reached Play ({connect_refused_count} refused; {reason_hint}).",
            )
        return (
            FAILURE_PROXY_TIMEOUT,
            "Server answered pings, but 0 bots completed Login/Configuration into Play within the stage window.",
        )

    if not proxy_ping_ok and direct_ping_ok is False:
        reason_hint = direct_ping_error or proxy_ping_error or "direct and proxy pings failed"
        return (
            FAILURE_SERVER_UNREACHABLE,
            f"Server became unreachable without confirmed container/process exit ({reason_hint}).",
        )

    if rcon_enabled and valid_mspt_samples == 0:
        detail = f"RCON errors={rcon_errors}; 0 valid /tick query MSPT readings recorded."
        return (FAILURE_MISSING_TICK_METRICS, detail)

    return (FAILURE_NONE, "")


def get_git_metadata(repo_dir: Path) -> Dict[str, object]:
    """Return current git commit SHA, short SHA, and dirty flag."""
    try:
        commit = (
            subprocess.check_output(
                ["git", "-C", str(repo_dir), "rev-parse", "HEAD"],
                stderr=subprocess.DEVNULL,
            )
            .decode("utf-8")
            .strip()
        )
        short_sha = commit[:7]
        dirty = bool(
            subprocess.check_output(
                ["git", "-C", str(repo_dir), "status", "--porcelain"],
                stderr=subprocess.DEVNULL,
            )
            .decode("utf-8")
            .strip()
        )
        return {"commit": commit, "short_sha": short_sha, "dirty": dirty}
    except Exception:
        return {"commit": "local", "short_sha": "local", "dirty": False}


def parse_env_file(env_path: Optional[Path]) -> Dict[str, str]:
    """Parse key=value profile file while redacting secrets such as RCON passwords."""
    if env_path is None or not env_path.exists():
        return {}
    out: Dict[str, str] = {}
    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        k = key.strip()
        if any(s in k.upper() for s in ("PASSWORD", "SECRET", "TOKEN", "KEY")):
            continue
        out[k] = value.strip()
    return out
