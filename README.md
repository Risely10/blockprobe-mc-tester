# BlockProbe — Minecraft Server Load, Fault-Injection & Packet Fuzzing Suite

BlockProbe puts a **C++17 TCP proxy** in front of a Dockerized **Minecraft Java Edition (1.21.4)** server, drives virtual players and broken packets from **Python**, records real server tick timings (**MSPT / TPS**) and errors into **PostgreSQL**, and graphs where performance breaks in **Streamlit**.

## What It Solves
1. **Finds the exact player lag cliff before players complain:** Ramps virtual players up while polling `/tick query` over RCON to pinpoint the player count where 95th-percentile tick time (**P95 MSPT**) crosses **50 ms** (the 20 TPS lag boundary).
2. **Compares server configurations with hard numbers:** Benchmarks `Vanilla 1.21.4` vs `Paper 1.21.4` vs tuned `Paper` (`view-distance=6`, G1GC/Aikar flags) in identical containers.
3. **Tests network resilience & malformed-packet safety:** Fires deterministic broken VarInts, oversized length headers, truncated frames, and out-of-order packets—plus artificial proxy latency/jitter/corruption—to confirm zero unhandled crashes.
4. **Safe remote latency checks:** Includes a low-rate, read-only Server List Ping probe (`probe/shockbyte_probe.py`) to compare internet WAN latency (e.g., a hosted Shockbyte server) against local Docker latency without flooding external hosts.

## Architecture

```text
Python Runner & Fuzzer (asyncio, pytest, Hypothesis)
        │  TCP frames + malformed packets
        ▼
C++17 TCP Proxy (poll(), VarInt check, delay/jitter/truncate/corrupt)
        │  Forwarded TCP stream
        ▼
Docker Minecraft Server (1.21.4 Vanilla / Paper, RCON /tick query)
        │  MSPT, TPS, RTT, Fuzz outcomes
        ▼
PostgreSQL 16 (benchmark_runs, tick_samples, fuzz_cases + SQL views)
        │
        ▼
Streamlit Dashboard (http://localhost:8501)
```

## Quick Start

```bash
# 1. Build & test the C++ proxy
make proxy-test

# 2. Boot PostgreSQL, Minecraft Vanilla 1.21.4, C++ proxy, and Streamlit dashboard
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

## Measured Results (Local Apple M1 Pro Docker Benchmarks — Minecraft 1.21.4)

### 1. Virtual-Player Load Benchmarks (0 → 120 Bots via C++ Proxy)

| Profile | Config | Peak Bots | Overall Avg MSPT | Worst P95 MSPT (Burst) | Avg RTT | Disconnects | Crashes |
|---|---|---:|---:|---:|---:|---:|---:|
| `vanilla-default` | Vanilla 1.21.4, `vd=10`, 2G | 80 | 11.80 ms | 50.80 ms | 0.74 ms | 0 | 0 |
| `vanilla-120bots` | Vanilla 1.21.4, `vd=10`, 2G | 120 | 12.95 ms | 54.30 ms | 0.62 ms | 0 | 0 |
| `paper-default` | Paper 1.21.4, `vd=10`, 2G | 120 | 18.09 ms | 73.30 ms | 2.49 ms | 0 | 0 |
| `paper-tuned-vd6` | Paper 1.21.4, `vd=6`, `sim=4`, Aikar GC | 119 | 17.04 ms | 97.50 ms | 2.26 ms | 1 | 0 |

### 2. C++17 Proxy Fault-Injection & Overhead Results

* **Proxy processing overhead:** **8.74–9.20 µs** average per client read event (`20.2 MB` of chunk/play packets forwarded across 6,830+ packets with 0 connect errors).
* **Latency & jitter (`--delay-ms 40 --jitter-ms 15`, 20 bots):** P50 RTT shifted from `0.63 ms` baseline to **`89.84 ms`** (P95 `107.06 ms`), 0 disconnects.
* **Packet corruption & truncation (`--corrupt-pct 5.0 --truncate-pct 5.0`, 20 bots):** Injected **16 truncations** and **11 bit-flips**, forcing **13 virtual-player disconnects** while the server remained alive (`0` crashes).

### 3. Malformed Packet Fuzzing (1,000 Cases: 500 Vanilla + 500 Paper)

| Mutation Type | Vanilla Outcome (500 cases) | Paper Outcome (500 cases) | Crashes |
|---|---|---|---:|
| `overlong_varint` (6-byte header) | 84/84 `rejected_cleanly` (6.09 ms avg) | 84/84 `rejected_cleanly` (3.67 ms avg) | 0 |
| `negative_length_varint` | 83/83 `rejected_cleanly` (4.51 ms avg) | 83/83 `rejected_cleanly` (3.87 ms avg) | 0 |
| `oversized_length` (`0x7FFFFFFF`) | 83/83 `rejected_cleanly` (9.68 ms avg) | 83/83 `rejected_cleanly` (7.51 ms avg) | 0 |
| `out_of_order_state` (Play in Login) | 83/83 `disconnect_packet_or_reply` (6.43 ms avg) | 83/83 `disconnect_packet_or_reply` (6.84 ms avg) | 0 |
| `invalid_utf8_login` | 47/47 `disconnect_packet_or_reply` (3.07 ms avg) | 47/47 `disconnect_packet_or_reply` (3.02 ms avg) | 0 |
| `truncated_frame` / `truncated_login_start` | 120/120 `timeout_ignored` (~402 ms avg) | 120/120 `timeout_ignored` (~402 ms avg) | 0 |

