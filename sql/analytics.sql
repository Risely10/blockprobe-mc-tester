-- 1. Capacity summary per benchmark run: peak bots kept below 50 ms P95 MSPT
CREATE OR REPLACE VIEW v_load_capacity_summary AS
SELECT
    r.id AS run_id,
    r.run_key,
    r.server_profile,
    r.started_at,
    COALESCE(MAX(t.active_bots) FILTER (WHERE t.mspt_p95 <= 50.0), 0) AS max_bots_under_50ms_p95,
    MAX(t.active_bots) AS peak_bots_tested,
    ROUND(AVG(t.mspt_avg)::numeric, 2) AS overall_avg_mspt,
    ROUND(MAX(t.mspt_p95)::numeric, 2) AS worst_p95_mspt,
    ROUND(AVG(t.rtt_ms)::numeric, 2) AS avg_rtt_ms,
    MAX(t.disconnects)::bigint AS total_disconnects
FROM benchmark_runs r
JOIN tick_samples t ON t.run_id = r.id
WHERE r.test_type IN ('load', 'proxy_fault')
GROUP BY r.id, r.run_key, r.server_profile, r.started_at;

-- 2. Fuzzing breakdown by mutation type and outcome
CREATE OR REPLACE VIEW v_fuzz_summary AS
SELECT
    r.id AS run_id,
    r.server_profile,
    f.mutation_type,
    f.outcome,
    COUNT(*) AS total_cases,
    ROUND(AVG(f.response_ms)::numeric, 2) AS avg_response_ms,
    BOOL_AND(f.server_alive_after) AS all_survived
FROM benchmark_runs r
JOIN fuzz_cases f ON f.run_id = r.id
WHERE r.test_type = 'fuzz'
GROUP BY r.id, r.server_profile, f.mutation_type, f.outcome
ORDER BY r.id DESC, total_cases DESC;

-- 3. Latency percentiles (local direct vs C++ proxy vs remote/Shockbyte)
CREATE OR REPLACE VIEW v_latency_percentiles AS
SELECT
    r.id AS run_id,
    r.server_profile,
    r.test_type,
    r.target_host,
    COUNT(t.id) AS sample_count,
    ROUND(PERCENTILE_CONT(0.50) WITHIN GROUP (ORDER BY t.rtt_ms)::numeric, 2) AS p50_rtt_ms,
    ROUND(PERCENTILE_CONT(0.95) WITHIN GROUP (ORDER BY t.rtt_ms)::numeric, 2) AS p95_rtt_ms,
    ROUND(PERCENTILE_CONT(0.99) WITHIN GROUP (ORDER BY t.rtt_ms)::numeric, 2) AS p99_rtt_ms
FROM benchmark_runs r
JOIN tick_samples t ON t.run_id = r.id
WHERE t.rtt_ms IS NOT NULL
GROUP BY r.id, r.server_profile, r.test_type, r.target_host;
