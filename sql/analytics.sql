-- 1. Capacity summary per benchmark run: peak bots kept below 50 ms P95 MSPT
DROP VIEW IF EXISTS v_repeat_variation_summary CASCADE;
DROP VIEW IF EXISTS v_load_capacity_summary CASCADE;

CREATE VIEW v_load_capacity_summary AS
SELECT
    r.id AS run_id,
    r.run_key,
    r.campaign_key,
    r.server_profile,
    r.workload,
    r.repeat_index,
    r.server_version,
    r.started_at,
    GREATEST(r.bots_entered_play, COALESCE(MAX(t.bots_entered_play), 0))::integer AS bots_entered_play,
    COALESCE(
        r.max_bots_under_50ms,
        COALESCE(MAX(t.active_bots) FILTER (WHERE t.phase = 'measure' AND t.mspt_p95 <= 50.0), 0)
    )::integer AS max_bots_under_50ms_p95,
    MAX(t.active_bots)::integer AS peak_bots_tested,
    (
        r.threshold_exceeded
        OR COALESCE(BOOL_OR(t.phase = 'measure' AND t.mspt_p95 > 50.0 AND t.active_bots > 0), FALSE)
    ) AS threshold_exceeded,
    CASE
        WHEN r.failure_reason <> 'none' THEN 'failed:' || r.failure_reason
        WHEN r.threshold_exceeded
             OR COALESCE(BOOL_OR(t.phase = 'measure' AND t.mspt_p95 > 50.0 AND t.active_bots > 0), FALSE)
            THEN 'cliff_reached'
        WHEN COALESCE(MAX(t.active_bots), 0) > 0 THEN 'within_threshold_max_undetermined'
        ELSE 'no_bots'
    END AS capacity_status,
    r.failure_reason,
    COALESCE(
        ROUND((AVG(t.mspt_avg) FILTER (WHERE t.phase = 'measure'))::numeric, 2),
        ROUND(AVG(t.mspt_avg)::numeric, 2)
    ) AS overall_avg_mspt,
    COALESCE(
        ROUND((AVG(t.mspt_p95) FILTER (WHERE t.phase = 'measure'))::numeric, 2),
        ROUND(AVG(t.mspt_p95)::numeric, 2)
    ) AS avg_p95_mspt,
    COALESCE(
        ROUND((MAX(t.mspt_p95) FILTER (WHERE t.phase = 'measure'))::numeric, 2),
        ROUND(MAX(t.mspt_p95)::numeric, 2)
    ) AS worst_p95_mspt,
    ROUND(AVG(t.rtt_ms)::numeric, 2) AS avg_rtt_ms,
    MAX(t.disconnects)::bigint AS total_disconnects,
    MAX(t.chunks_received)::bigint AS total_chunks_received
FROM benchmark_runs r
JOIN tick_samples t ON t.run_id = r.id
WHERE r.test_type IN ('load', 'proxy_fault')
GROUP BY
    r.id, r.run_key, r.campaign_key, r.server_profile, r.workload,
    r.repeat_index, r.server_version, r.started_at, r.bots_entered_play,
    r.max_bots_under_50ms, r.threshold_exceeded, r.failure_reason;

-- 2. Repeat-to-repeat variation summary per profile and workload
CREATE VIEW v_repeat_variation_summary AS
SELECT
    COALESCE(NULLIF(s.campaign_key, ''), 'standalone') AS campaign_key,
    s.server_profile,
    s.workload,
    COUNT(*)::integer AS repeat_count,
    MAX(s.peak_bots_tested)::integer AS peak_bots_tested,
    ROUND(MIN(s.overall_avg_mspt)::numeric, 2) AS min_avg_mspt,
    ROUND(AVG(s.overall_avg_mspt)::numeric, 2) AS mean_avg_mspt,
    ROUND(MAX(s.overall_avg_mspt)::numeric, 2) AS max_avg_mspt,
    ROUND(COALESCE(STDDEV_POP(s.overall_avg_mspt), 0)::numeric, 2) AS stddev_avg_mspt,
    ROUND(AVG(s.avg_p95_mspt)::numeric, 2) AS mean_p95_mspt,
    ROUND(COALESCE(STDDEV_POP(s.avg_p95_mspt), 0)::numeric, 2) AS stddev_p95_mspt,
    ROUND(MIN(s.worst_p95_mspt)::numeric, 2) AS min_worst_p95_mspt,
    ROUND(MAX(s.worst_p95_mspt)::numeric, 2) AS max_worst_p95_mspt,
    SUM(s.total_disconnects)::bigint AS total_disconnects,
    COUNT(*) FILTER (WHERE s.threshold_exceeded)::integer AS threshold_exceeded_runs,
    COUNT(*) FILTER (WHERE s.failure_reason <> 'none')::integer AS failed_runs
FROM v_load_capacity_summary s
GROUP BY COALESCE(NULLIF(s.campaign_key, ''), 'standalone'), s.server_profile, s.workload;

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
