# BlockProbe — Reproducible Minecraft Java Server Benchmarking & Fault Suite

BlockProbe puts a **C++17 TCP proxy** (`poll()`, VarInt framing checks, and programmable fault injection) in front of Dockerized **Minecraft Java Edition (`26.2` / protocol `776`)** servers, drives headless virtual-player workloads and malformed-packet campaigns from **Python**, collects real server tick timings (`/tick query` MSPT over RCON) into **PostgreSQL 16**, exports structured **CSV + JSON** artifacts, and visualizes repeat variation and failure modes in **Streamlit**.

## Architecture

```text
Python Orchestrator & Workloads (asyncio, pytest, Hypothesis)
        │  baseline / explore virtual players + malformed packets (protocol 776)
        ▼
C++17 TCP Proxy (poll(), VarInt bounds check, latency/jitter/truncate/corrupt)
        │  Forwarded TCP stream
        ▼
Docker Minecraft Server (26.2 Vanilla / Paper / Tuned Paper, Java 25, RCON /tick query)
        │  MSPT (avg, P50, P95, P99), TPS, RTT, disconnects, chunks_received
        ▼
PostgreSQL 16 + Results Export (results/<campaign_key>/ CSV + JSON)
        │
        ▼
Streamlit Dashboard (per-run P95, disconnects, repeat mean ± stddev, failure state)
```

## Shortest Working Setup

Requirements: **Docker** (with Docker Compose v2), a **C++17 compiler + GNU Make**, and **Python 3.12+** (resolved via `command -v python3.12 || command -v python3` — no hardcoded Homebrew paths).

```bash
# 1. Create the virtual environment and install Python dependencies
make venv

# 2. Build and run the C++17 proxy unit suite
make proxy-test

# 3. Run Python unit, Hypothesis, C++ CLI, export, failure-classification, and dashboard tests
#    (requires PostgreSQL running on localhost:5432, or override BLOCKPROBE_DB_DSN)
docker compose up -d db
BLOCKPROBE_DB_DSN=postgresql://blockprobe:blockprobe@127.0.0.1:5432/blockprobe make test
```

## Workloads & What Each Measures

BlockProbe separates virtual-player load testing into two distinct workloads reported side by side rather than merged:

| Workload | What the Bots Do | What It Measures |
|---|---|---|
| `baseline` | Connect through Play (`entered_play`), complete initial login chunk load, reply to Keep Alive packets, and send light periodic position/jitter packets near spawn. | Connection/entity/keepalive scaling and baseline simulation tick cost with minimal chunk streaming. |
| `explore` | Obtain Creative flight once per stage and travel steadily outward along golden-angle radial headings (`0.75 blocks / 0.10s`, falling back to ground movement on rubberband), continuously streaming new chunks (`level_chunk_with_light` counted in `chunks_received`). | World-streaming, chunk generation/loading throughput, and network backpressure under movement rather than idle spawn load. |

### Comparable Benchmark Guarantees (`make benchmark`)

1. **Isolated Docker Compose project:** Runs in `BENCH_PROJECT=blockprobe-bench` (default host ports `55432`, `26565`, `26575`, `26577`) so existing `blockprobe-mc-tester` worlds, databases, and named volumes are untouched.
2. **Identical pre-warmed world snapshot:** Generates a reusable Vanilla `26.2` world tarball (`.cache/world_snapshot_26.2_warmed.tar.gz`) seeded identically (`SEED=20260262`, `ALLOW_FLIGHT=TRUE`, `LEVEL_TYPE=minecraft:normal`, `GENERATE_STRUCTURES=true`) and restores it onto a fresh `mc_data` volume before **every** profile/workload repeat. Note that `vanilla-26.2` and `paper-26.2` share `VIEW_DISTANCE=10` / `SIMULATION_DISTANCE=8`, while `paper-26.2-tuned` deliberately lowers `VIEW_DISTANCE=6`, `SIMULATION_DISTANCE=4` and enables `USE_AIKAR_FLAGS=true`.
3. **Failure-aware accounting & capacity honesty:**
   * Counts bots that actually entered Play (`bots_entered_play`) separately from launched TCP tasks.
   * Classifies failures cleanly into `proxy_timeout`, `server_unreachable`, `missing_tick_metrics`, or `confirmed_server_exit`.
   * If a run reaches `BOT_CAP` without crossing the `50 ms` P95 MSPT threshold (and without failing), marks `capacity_status = within_threshold_max_undetermined`, reporting the highest load tested within threshold and leaving true maximum capacity **`undetermined`**.
4. **Structured exports:** Every campaign writes:
   * `results/<campaign_key>/campaign_metadata.json` (Git commit/dirty state, parameters, profile env configs, snapshot SHA-256, aggregated stats)
   * `results/<campaign_key>/run_summaries.csv` (one row per profile × workload × repeat)
   * `results/<campaign_key>/<run_key>/tick_samples.csv` and `metadata.json` (raw time-series samples with `phase`, `active_bots`, `bots_entered_play`, MSPT percentiles, RTT, disconnects, `chunks_received`)
   * `results/latest/` mirrors the most recent campaign.

## Verified End-to-End Benchmark Command & Observed Results

### Fast Configurable Smoke Benchmark (Verified Locally)

The following exact isolated campaign was run and verified end to end (12 runs = 3 profiles × 2 workloads × 2 repeats):

```bash
make benchmark PROFILES="vanilla,paper,paper_tuned" WORKLOADS="baseline,explore" BOT_CAP=20 BOT_STEP=20 WARMUP_SECONDS=4 STAGE_DURATION=5 REPEATS=2
make benchmark-dashboard
```

**Verified campaign results (`bench-20261127-144118-c6ab78`, commit `ce9aa30`):**

> [!NOTE]
> **Host load & failure disclosure:** This local verification campaign executed on an Apple M1 Pro while an external desktop GPU/CPU workload was competing heavily on the host (`~8.5–10.4` load average). Every run is reported verbatim from `results/bench-20261127-144118-c6ab78/run_summaries.csv`, including RCON measurement stalls and `missing_tick_metrics` classification—no cherry-picked runs.

| Profile | Workload | Repeat | Entered Play | Avg MSPT (ms) | Mean P95 MSPT (ms) | Worst P95 (ms) | Disconnects | Chunks Recv | Outcome / Status |
|---|---|---:|---:|---:|---:|---:|---:|---:|---|
| `vanilla-26.2` | `baseline` | 1 | 20 | 107.46 | 521.20 | 521.2 | 0 | 960 | `cliff_reached` (>50 ms) |
| `vanilla-26.2` | `baseline` | 2 | 20 | 81.76 | 486.68 | 508.5 | 0 | 780 | `cliff_reached` (>50 ms) |
| `vanilla-26.2` | `explore` | 1 | 20 | 66.22 | 322.66 | 467.8 | 1 | 899 | `cliff_reached` (>50 ms) |
| `vanilla-26.2` | `explore` | 2 | 20 | 66.73 | 421.20 | 467.4 | 0 | 720 | `cliff_reached` (>50 ms) |
| `paper-26.2` | `baseline` | 1 | 20 | 138.36 | 744.66 | 747.7 | 0 | 420 | `cliff_reached` (>50 ms) |
| `paper-26.2` | `baseline` | 2 | 20 | 123.92 | 640.18 | 708.7 | 0 | 420 | `cliff_reached` (>50 ms) |
| `paper-26.2` | `explore` | 1 | 20 | 112.05 | 656.30 | 656.3 | 2 | 324 | `cliff_reached` (>50 ms) |
| `paper-26.2` | `explore` | 2 | 20 | `—` | `—` | `—` | 0 | 289 | `within_threshold_max_undetermined` (no measurement MSPT) |
| `paper-26.2-tuned` | `baseline` | 1 | 20 | 133.04 | 701.04 | 702.2 | 0 | 516 | `cliff_reached` (>50 ms) |
| `paper-26.2-tuned` | `baseline` | 2 | 20 | 125.10 | 601.70 | 601.7 | 0 | 500 | `cliff_reached` (>50 ms) |
| `paper-26.2-tuned` | `explore` | 1 | 20 | `—` | `—` | `—` | 1 | 73 | `within_threshold_max_undetermined` (warmup tick only; no measurement MSPT) |
| `paper-26.2-tuned` | `explore` | 2 | 20 | `—` | `—` | `—` | 0 | 213 | `failed:missing_tick_metrics` (`RCON errors=8; 0 valid /tick query MSPT readings recorded.`) |

**Repeat Summary (across collected repeats):**
* **`vanilla-26.2` (`baseline`, `n=2`):** mean avg MSPT `94.61 ± 12.85 ms`, mean P95 `503.94 ± 17.26 ms`, `0` disconnects, `1,740` chunks
* **`vanilla-26.2` (`explore`, `n=2`):** mean avg MSPT `66.47 ± 0.26 ms`, mean P95 `371.93 ± 49.27 ms`, `1` disconnect, `1,619` chunks
* **`paper-26.2` (`baseline`, `n=2`):** mean avg MSPT `131.14 ± 7.22 ms`, mean P95 `692.42 ± 52.24 ms`, `0` disconnects, `840` chunks
* **`paper-26.2` (`explore`, `n=2`, 1 valid measurement repeat):** avg MSPT `112.05 ms`, P95 `656.30 ms`, `2` disconnects, `613` chunks
* **`paper-26.2-tuned` (`baseline`, `n=2`):** mean avg MSPT `129.07 ± 3.97 ms`, mean P95 `651.37 ± 49.67 ms`, `0` disconnects, `1,016` chunks
* **`paper-26.2-tuned` (`explore`, `n=2`):** `0` valid measurement MSPT repeats (`r2` failed `missing_tick_metrics`), `1` disconnect, `286` chunks; capacity undetermined

### Reproducing the Full 120-Bot Comparison

Run the default `make benchmark` parameters (`BOT_CAP=120`, `BOT_STEP=20`, `WARMUP_SECONDS=5`, `STAGE_DURATION=10`, `REPEATS=3`) on an idle host:

```bash
make benchmark
# Equivalent explicit invocation:
make benchmark PROFILES="vanilla,paper,paper_tuned" WORKLOADS="baseline,explore" BOT_CAP=120 BOT_STEP=20 WARMUP_SECONDS=5 STAGE_DURATION=10 REPEATS=3
```

> Full `120`-bot × `3`-repeat idle-host comparison numbers are **not** published above because that full matrix has not yet been re-collected under this isolated harness on an unloaded host.

## Additional Verified Commands & Tests

* **Live integration & DB verification (`tests/test_fuzz_and_load.py`):**

  ```bash
  docker compose up -d --wait db mc-server proxy
  BLOCKPROBE_DB_DSN=postgresql://blockprobe:blockprobe@127.0.0.1:5432/blockprobe \
  BLOCKPROBE_MC_HOST=127.0.0.1 BLOCKPROBE_MC_PORT=25577 \
  BLOCKPROBE_RCON_HOST=127.0.0.1 BLOCKPROBE_RCON_PORT=25575 \
  .venv/bin/pytest -v tests/test_fuzz_and_load.py tests/test_dashboard.py
  ```

  Asserts that bots genuinely enter Play (`bots_entered_play >= 2`), real non-null `mspt_avg` / `mspt_p95` samples reach PostgreSQL `tick_samples`, malformed-packet fuzzing hits `>= 10` cases with `0` server crashes, and Streamlit `AppTest` renders against the live database without errors.

* **Dashboard previews (legacy UI views before repeat-variation panels):**
  * [Packet Fuzzing Audit](docs/screenshots/blockprobe_packet_fuzzing.png)
  * [Proxy & Network Latency](docs/screenshots/blockprobe_network_latency.png)

* **Safe Read-Only External Ping Probe (`probe/shockbyte_probe.py`):** Sends low-rate Server List Ping requests (`<= 2 req/s`) configured via `.env` (`SHOCKBYTE_HOST`, `SHOCKBYTE_PORT`) without load floods or fuzzing packets:

  ```bash
  cp .env.example .env
  .venv/bin/python -m probe.shockbyte_probe --seconds 30 --interval 1.0
  ```
