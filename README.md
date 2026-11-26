# BlockProbe — Minecraft Server Load, Fault-Injection & Packet Fuzzing Suite

BlockProbe puts a **C++17 TCP proxy** in front of a Dockerized **Minecraft Java Edition (`26.2` / protocol `776`, with `1.21.4` / `769` support)** server, drives virtual players and broken packets from **Python**, records real server tick timings (**MSPT / TPS**) and errors into **PostgreSQL**, and graphs performance and resilience in **Streamlit**.

## What It Solves
1. **Finds player capacity & tick spikes before players complain:** Ramps virtual players up while polling `/tick query` over RCON to track average and **P95 MSPT** against the **50 ms** lag limit (20 TPS boundary).
2. **Compares server configurations with hard numbers:** Benchmarks `Vanilla 26.2` vs `Paper 26.2` vs tuned `Paper 26.2` (`view-distance=6`, `simulation-distance=4`, Aikar GC flags) on Java 25 in identical containers.
3. **Tests network resilience & malformed-packet safety:** Fires deterministic broken VarInts, oversized length headers, truncated frames, and out-of-order packets—plus artificial proxy latency/jitter/corruption—to confirm zero unhandled crashes.
4. **Safe remote latency checks:** Includes a low-rate, read-only Server List Ping probe (`probe/shockbyte_probe.py`) to compare hosted WAN latency (e.g., Shockbyte `Paper 26.2`) against local Docker latency without flooding external hosts.

## Architecture

```text
Python Runner & Fuzzer (asyncio, pytest, Hypothesis)
        │  TCP frames + malformed packets (26.2 / protocol 776)
        ▼
C++17 TCP Proxy (poll(), VarInt check, delay/jitter/truncate/corrupt)
        │  Forwarded TCP stream
        ▼
Docker Minecraft Server (26.2 Vanilla / Paper on Java 25, RCON /tick query)
        │  MSPT, TPS, RTT, Fuzz outcomes
        ▼
PostgreSQL 16 (benchmark_runs, tick_samples, fuzz_cases + SQL views)
        │
        ▼
Streamlit Dashboard (http://localhost:8501)
```

## Dashboard Previews

### 1. Capacity & Lag Cliff (`Vanilla 26.2` vs `Paper 26.2` vs `Paper 26.2 Tuned`)
![Capacity and Lag Cliff Dashboard](docs/screenshots/blockprobe_capacity_lag_cliff.png)

### 2. Malformed Packet & State-Machine Fuzzing Audit (1,000 Cases, 0 Crashes)
![Packet Fuzzing Audit Dashboard](docs/screenshots/blockprobe_packet_fuzzing.png)

### 3. Proxy & Network Latency Percentiles (Local vs C++ Fault Proxy vs Shockbyte WAN)
![Proxy and Network Latency Dashboard](docs/screenshots/blockprobe_network_latency.png)

## Quick Start

```bash
# 1. Build & test the C++ proxy
make proxy-test

# 2. Boot PostgreSQL, Minecraft Vanilla 26.2, C++ proxy, and Streamlit dashboard
make up

# 3. Run Python unit + Hypothesis + SQL tests
make test

# 4. Run a staged bot load test and packet fuzzing campaign
make bench-vanilla
make fuzz

# 5. Open the dashboard
open http://localhost:8501
```

## Switching Server Profiles (Vanilla vs Paper vs Paper-Tuned)

```bash
docker compose down -v
MC_PROFILE_ENV=servers/paper.env docker compose up -d
make bench-paper

docker compose down -v
MC_PROFILE_ENV=servers/paper_tuned.env docker compose up -d
make bench-tuned
```

## Safe External Latency Probe (e.g., Shockbyte)

Only sends standard, low-rate Server List Ping (`<= 2 req/s`) packets—never load floods or fuzz payloads—to avoid triggering host DDoS filters or disrupting live players.

```bash
cp .env.example .env   # add your SHOCKBYTE_HOST and SHOCKBYTE_PORT
.venv/bin/python -m probe.shockbyte_probe --seconds 30 --interval 1.0
```

## Measured Results (Local Apple M1 Pro Docker Benchmarks — Minecraft 26.2)

### 1. Virtual-Player Load Benchmarks (0 → 120 Bots via C++ Proxy)

| Profile | Config | Peak Bots | Peak Bots <= 50ms P95 | Overall Avg MSPT | Worst P95 MSPT (Burst) | Avg RTT | Disconnects | Crashes |
|---|---|---:|---:|---:|---:|---:|---:|---:|
| `vanilla-26.2` | Vanilla 26.2, `vd=10`, 2G | 120 | 120 | 15.94 ms | 44.60 ms | 0.67 ms | 0 | 0 |
| `paper-26.2` | Paper 26.2, `vd=10`, 2G | 120 | 120 | 11.79 ms | 43.20 ms | 1.02 ms | 0 | 0 |
| `paper-26.2-tuned` | Paper 26.2, `vd=6`, `sim=4`, Aikar GC | 120 | 120 | 10.28 ms | 36.80 ms | 0.52 ms | 0 | 0 |

### 2. C++17 Proxy Fault-Injection & Overhead + Remote WAN Results

* **Proxy processing overhead:** **10.64–11.22 µs** average per client read event (`27.9 MB` forwarded across 6,926 packets during the latency/jitter test with `0` connect errors).
* **Latency & jitter (`--delay-ms 40 --jitter-ms 15`, 20 bots):** P50 RTT shifted from `0.57 ms` baseline (`vanilla-26.2`) to **`97.77 ms`** (`P95 128.94 ms`, `P99 137.94 ms`), `0` disconnects, `0` crashes.
* **Packet corruption & truncation (`--corrupt-pct 5.0 --truncate-pct 5.0`, 20 bots):** Injected **16 truncations** and **17 bit-flips**, forcing **16 virtual-player disconnects** while the server remained online (`0` crashes).
* **Shockbyte `Paper 26.2` WAN latency check (`probe/shockbyte_probe.py`, 30 samples):** **`30/30` ok**, `P50 18.49 ms`, `P95 25.60 ms`, `P99 40.24 ms`.

### 3. Malformed Packet Fuzzing (1,000 Cases: 500 Vanilla 26.2 + 500 Paper 26.2)

| Mutation Type | Vanilla 26.2 Outcome (500 cases) | Paper 26.2 Outcome (500 cases) | Crashes |
|---|---|---|---:|
| `overlong_varint` (6-byte header) | 84/84 `rejected_cleanly` (8.43 ms avg) | 84/84 `rejected_cleanly` (4.68 ms avg) | 0 |
| `negative_length_varint` | 83/83 `rejected_cleanly` (4.65 ms avg) | 83/83 `rejected_cleanly` (4.37 ms avg) | 0 |
| `oversized_length` (`0x7FFFFFFF`) | 83/83 `rejected_cleanly` (7.16 ms avg) | 83/83 `rejected_cleanly` (7.39 ms avg) | 0 |
| `out_of_order_state` (Play in Login) | 83/83 `disconnect_packet_or_reply` (6.08 ms avg) | 83/83 `disconnect_packet_or_reply` (5.64 ms avg) | 0 |
| `invalid_utf8_login` | 47/47 `disconnect_packet_or_reply` (4.23 ms avg) | 47/47 `disconnect_packet_or_reply` (3.54 ms avg) | 0 |
| `truncated_frame` | 84/84 `timeout_ignored` (401.76 ms avg) | 84/84 `timeout_ignored` (401.29 ms avg) | 0 |
| `truncated_login_start` | 36/36 `timeout_ignored` (401.83 ms avg) | 36/36 `timeout_ignored` (401.28 ms avg) | 0 |

