"""Streamlit dashboard for BlockProbe Minecraft load, fuzz, and latency results."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import pandas as pd
import plotly.express as px
import plotly.graph_objects as go
import psycopg
import streamlit as st

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from probe import db

DSN = os.environ.get(
    "BLOCKPROBE_DB_DSN",
    "postgresql://blockprobe:blockprobe@127.0.0.1:5432/blockprobe",
)

st.set_page_config(page_title="BlockProbe Dashboard", layout="wide")
st.title("BlockProbe — Minecraft Server Load & Packet Fuzzing Dashboard")


@st.cache_resource
def ensure_schema() -> None:
    with psycopg.connect(DSN) as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT to_regclass('public.v_repeat_variation_summary');")
            row = cur.fetchone()
            if row and row[0] is not None:
                return
    db.init_schema(DSN)


@st.cache_data(ttl=5)
def load_df(query: str) -> pd.DataFrame:
    with psycopg.connect(DSN) as conn:
        with conn.cursor() as cur:
            cur.execute(query)
            rows = cur.fetchall()
            cols = [desc.name for desc in cur.description] if cur.description else []
    return pd.DataFrame(rows, columns=cols)


try:
    ensure_schema()
    runs_df = load_df("SELECT * FROM benchmark_runs ORDER BY started_at DESC;")
except Exception as exc:
    st.error(f"Could not connect to PostgreSQL ({DSN}): {exc}")
    st.stop()

if runs_df.empty:
    st.info("No benchmark runs recorded yet. Run load or fuzz tests to populate the dashboard.")
    st.stop()

tab1, tab2, tab3 = st.tabs([
    "Capacity & Lag Cliff",
    "Packet Fuzzing Audit",
    "Proxy & Network Latency",
])

with tab1:
    st.subheader("Active In-Game Players vs. Tick Time (50 ms Lag Threshold)")
    try:
        cap_df = load_df("SELECT * FROM v_load_capacity_summary ORDER BY started_at DESC;")
        var_df = load_df("SELECT * FROM v_repeat_variation_summary;")
        ticks_df = load_df(
            """
            SELECT r.run_key, r.server_profile, r.workload, r.repeat_index, r.failure_reason,
                   t.phase, t.elapsed_s, t.active_bots, t.bots_entered_play,
                   t.mspt_avg, t.mspt_p50, t.mspt_p95, t.mspt_p99, t.rtt_ms, t.disconnects,
                   t.chunks_received
            FROM tick_samples t
            JOIN benchmark_runs r ON r.id = t.run_id
            WHERE r.test_type IN ('load', 'proxy_fault')
            ORDER BY t.elapsed_s ASC;
            """
        )
    except Exception as exc:
        st.warning(f"Load data unavailable: {exc}")
        cap_df = pd.DataFrame()
        var_df = pd.DataFrame()
        ticks_df = pd.DataFrame()

    if not cap_df.empty:
        for col in (
            "max_bots_under_50ms_p95",
            "peak_bots_tested",
            "bots_entered_play",
            "overall_avg_mspt",
            "avg_p95_mspt",
            "worst_p95_mspt",
            "avg_rtt_ms",
            "total_disconnects",
        ):
            if col in cap_df.columns:
                cap_df[col] = pd.to_numeric(cap_df[col], errors="coerce")

        c1, c2, c3, c4 = st.columns(4)
        c1.metric("Load Runs", int(len(cap_df)))
        c2.metric("Highest Load Tested <= 50ms P95", int(cap_df["max_bots_under_50ms_p95"].max()))
        c3.metric("Total Disconnects", int(cap_df["total_disconnects"].sum()))
        failed_n = int((cap_df["failure_reason"] != "none").sum())
        c4.metric("Non-Healthy Runs", failed_n)

        display_cols = [
            "run_id",
            "run_key",
            "server_profile",
            "workload",
            "repeat_index",
            "server_version",
            "bots_entered_play",
            "peak_bots_tested",
            "max_bots_under_50ms_p95",
            "capacity_status",
            "failure_reason",
            "overall_avg_mspt",
            "avg_p95_mspt",
            "worst_p95_mspt",
            "total_disconnects",
        ]
        present_cols = [c for c in display_cols if c in cap_df.columns]
        st.dataframe(cap_df[present_cols], use_container_width=True)

        if (cap_df["capacity_status"] == "within_threshold_max_undetermined").any():
            st.caption(
                "Note: runs marked `within_threshold_max_undetermined` reached the configured bot cap "
                "without crossing 50.0 ms P95 tick time; maximum capacity above that cap remains undetermined."
            )

        # Per-run P95 tick time and disconnects overview
        r1, r2 = st.columns(2)
        with r1:
            fig_run_p95 = px.bar(
                cap_df,
                x="run_key",
                y="worst_p95_mspt",
                color="server_profile",
                pattern_shape="workload",
                hover_data=["workload", "repeat_index", "avg_p95_mspt", "capacity_status", "failure_reason"],
                labels={"run_key": "Benchmark Run", "worst_p95_mspt": "Peak P95 MSPT (ms)"},
                title="Per-Run Peak P95 Tick Time (ms)",
            )
            fig_run_p95.add_hline(y=50.0, line_dash="dash", line_color="red", annotation_text="50 ms (20 TPS limit)")
            st.plotly_chart(fig_run_p95, use_container_width=True)
        with r2:
            fig_disc = px.bar(
                cap_df,
                x="run_key",
                y="total_disconnects",
                color="server_profile",
                pattern_shape="workload",
                hover_data=["bots_entered_play", "peak_bots_tested", "failure_reason"],
                labels={"run_key": "Benchmark Run", "total_disconnects": "Unexpected Disconnects"},
                title="Per-Run Unexpected Bot Disconnects",
            )
            st.plotly_chart(fig_disc, use_container_width=True)

    if not var_df.empty:
        for col in (
            "repeat_count",
            "peak_bots_tested",
            "min_avg_mspt",
            "mean_avg_mspt",
            "max_avg_mspt",
            "stddev_avg_mspt",
            "mean_p95_mspt",
            "stddev_p95_mspt",
            "min_worst_p95_mspt",
            "max_worst_p95_mspt",
            "total_disconnects",
        ):
            if col in var_df.columns:
                var_df[col] = pd.to_numeric(var_df[col], errors="coerce")

        st.subheader("Variation Across Repeats (Mean ± Stddev P95 MSPT)")
        st.dataframe(var_df, use_container_width=True)
        fig_var = px.bar(
            var_df,
            x="server_profile",
            y="mean_p95_mspt",
            error_y="stddev_p95_mspt",
            color="workload",
            barmode="group",
            hover_data=["repeat_count", "min_worst_p95_mspt", "max_worst_p95_mspt", "total_disconnects"],
            labels={"server_profile": "Server Profile", "mean_p95_mspt": "Mean P95 Tick Time (ms)"},
            title="Repeat-to-Repeat P95 Tick Time Variation by Workload",
        )
        fig_var.add_hline(y=50.0, line_dash="dash", line_color="red")
        st.plotly_chart(fig_var, use_container_width=True)

    if not ticks_df.empty:
        measure_df = ticks_df[ticks_df["phase"] == "measure"]
        if measure_df.empty:
            measure_df = ticks_df

        workloads = sorted(measure_df["workload"].dropna().unique().tolist())
        for w in workloads:
            w_df = measure_df[measure_df["workload"] == w].copy()
            w_df["run_label"] = w_df["server_profile"] + " (r" + w_df["repeat_index"].astype(str) + ")"
            stage_df = (
                w_df.groupby(["run_key", "run_label", "server_profile", "repeat_index", "active_bots"], as_index=False)
                .agg(
                    mspt_avg=("mspt_avg", "mean"),
                    mspt_p95=("mspt_p95", "max"),
                    rtt_ms=("rtt_ms", "mean"),
                    disconnects=("disconnects", "max"),
                )
                .sort_values("active_bots")
            )
            fig = px.line(
                stage_df,
                x="active_bots",
                y="mspt_p95",
                color="server_profile",
                line_group="run_key",
                line_dash="repeat_index",
                markers=True,
                labels={"active_bots": "Active In-Game Players", "mspt_p95": "Peak P95 Tick Time (ms)"},
                title=f"Workload '{w}': Measurement-Window P95 Tick Time vs. Active Players",
            )
            fig.add_hline(y=50.0, line_dash="dash", line_color="red", annotation_text="50 ms (20 TPS limit)")
            st.plotly_chart(fig, use_container_width=True)

    meta_rows = runs_df[runs_df["test_type"].isin(["load", "proxy_fault"])]
    if not meta_rows.empty:
        with st.expander("Run Metadata (Git commit, Server version, Profile config, Benchmark params)"):
            for _, row in meta_rows.head(12).iterrows():
                st.markdown(f"**{row['run_key']}** (`{row['server_profile']}` / `{row['workload']}` / status=`{row['failure_reason']}`)")
                try:
                    parsed = json.loads(row.get("metadata_json") or "{}")
                except Exception:
                    parsed = {"raw": row.get("metadata_json")}
                st.json(parsed)

with tab2:
    st.subheader("Malformed Packet & State-Machine Fuzzing Results")
    fuzz_summary = load_df("SELECT * FROM v_fuzz_summary;")
    fuzz_cases = load_df(
        """
        SELECT r.server_profile, f.case_index, f.seed, f.phase, f.mutation_type,
               f.payload_hex, f.outcome, f.response_ms, f.server_alive_after
        FROM fuzz_cases f
        JOIN benchmark_runs r ON r.id = f.run_id
        ORDER BY f.id DESC
        LIMIT 200;
        """
    )

    if fuzz_summary.empty:
        st.info("No packet fuzzing runs recorded yet.")
    else:
        total_cases = int(fuzz_summary["total_cases"].sum())
        all_ok = bool(fuzz_summary["all_survived"].all())
        f1, f2 = st.columns(2)
        f1.metric("Total Malformed Packets Sent", total_cases)
        f2.metric("Server Survived All Fuzz Cases", "YES (0 Crashes)" if all_ok else "CRASH DETECTED")

        fig_fuzz = px.bar(
            fuzz_summary,
            x="mutation_type",
            y="total_cases",
            color="outcome",
            barmode="stack",
            title="Fuzz Outcomes by Mutation Type",
        )
        st.plotly_chart(fig_fuzz, use_container_width=True)
        st.dataframe(fuzz_cases, use_container_width=True)

with tab3:
    st.subheader("Latency Percentiles (Local Direct vs. C++ Proxy vs. Remote WAN)")
    lat_df = load_df("SELECT * FROM v_latency_percentiles;")
    if lat_df.empty:
        st.info("No latency samples recorded yet.")
    else:
        st.dataframe(lat_df, use_container_width=True)
        lat_df["run_label"] = (
            "#" + lat_df["run_id"].astype(str) + " " + lat_df["server_profile"] + " (" + lat_df["test_type"] + ")"
        )
        melt_df = lat_df.melt(
            id_vars=["run_id", "run_label", "server_profile", "test_type", "target_host"],
            value_vars=["p50_rtt_ms", "p95_rtt_ms", "p99_rtt_ms"],
            var_name="percentile",
            value_name="rtt_ms",
        )
        fig_lat = go.Figure()
        for label, group in melt_df.groupby("run_label"):
            fig_lat.add_trace(go.Bar(name=str(label), x=group["percentile"], y=group["rtt_ms"]))
        fig_lat.update_layout(barmode="group", title="RTT Percentile Comparison (ms)", yaxis_title="Milliseconds")
        st.plotly_chart(fig_lat, use_container_width=True)
