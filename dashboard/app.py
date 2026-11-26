"""Streamlit dashboard for BlockProbe Minecraft load, fuzz, and latency results."""

from __future__ import annotations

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
            cur.execute("SELECT to_regclass('public.benchmark_runs');")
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
    st.subheader("Active Players vs. Tick Time (50 ms Lag Threshold)")
    try:
        cap_df = load_df("SELECT * FROM v_load_capacity_summary ORDER BY started_at DESC;")
        ticks_df = load_df(
            """
            SELECT r.run_key, r.server_profile, t.elapsed_s, t.active_bots,
                   t.mspt_avg, t.mspt_p95, t.mspt_p99, t.rtt_ms, t.disconnects
            FROM tick_samples t
            JOIN benchmark_runs r ON r.id = t.run_id
            WHERE r.test_type IN ('load', 'proxy_fault')
            ORDER BY t.elapsed_s ASC;
            """
        )
    except Exception as exc:
        st.warning(f"Load data unavailable: {exc}")
        cap_df = pd.DataFrame()
        ticks_df = pd.DataFrame()

    if not cap_df.empty:
        c1, c2, c3 = st.columns(3)
        c1.metric("Load Campaigns", int(len(cap_df)))
        c2.metric("Best Peak Bots <= 50ms P95", int(cap_df["max_bots_under_50ms_p95"].max()))
        c3.metric("Total Disconnects", int(cap_df["total_disconnects"].sum()))
        st.dataframe(cap_df, use_container_width=True)

    if not ticks_df.empty:
        stage_df = (
            ticks_df.groupby(["run_key", "server_profile", "active_bots"], as_index=False)
            .agg(
                mspt_avg=("mspt_avg", "mean"),
                mspt_p95=("mspt_p95", "max"),
                rtt_ms=("rtt_ms", "mean"),
            )
            .sort_values("active_bots")
        )
        fig = px.line(
            stage_df,
            x="active_bots",
            y="mspt_p95",
            color="server_profile",
            line_group="run_key",
            markers=True,
            labels={"active_bots": "Active Virtual Players", "mspt_p95": "Peak P95 Tick Time (ms)"},
            title="P95 Server Tick Time (MSPT) as Player Count Increases",
        )
        fig.add_hline(y=50.0, line_dash="dash", line_color="red", annotation_text="50 ms (20 TPS limit)")
        st.plotly_chart(fig, use_container_width=True)

        fig_time = px.line(
            ticks_df,
            x="elapsed_s",
            y="mspt_avg",
            color="server_profile",
            line_group="run_key",
            labels={"elapsed_s": "Elapsed Seconds", "mspt_avg": "Average MSPT (ms)"},
            title="Average Tick Time Over Benchmark Duration",
        )
        fig_time.add_hline(y=50.0, line_dash="dash", line_color="red")
        st.plotly_chart(fig_time, use_container_width=True)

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
