CREATE TABLE IF NOT EXISTS benchmark_runs (
    id SERIAL PRIMARY KEY,
    run_key TEXT UNIQUE NOT NULL,
    campaign_key TEXT NOT NULL DEFAULT '',
    server_profile TEXT NOT NULL,
    test_type TEXT NOT NULL CHECK (test_type IN ('load', 'fuzz', 'remote_ping', 'proxy_fault')),
    workload TEXT NOT NULL DEFAULT 'baseline',
    repeat_index INTEGER NOT NULL DEFAULT 1,
    target_host TEXT NOT NULL,
    target_port INTEGER NOT NULL,
    git_sha TEXT NOT NULL DEFAULT 'local',
    server_version TEXT NOT NULL DEFAULT '',
    started_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    finished_at TIMESTAMPTZ,
    server_crashed BOOLEAN NOT NULL DEFAULT FALSE,
    failure_reason TEXT NOT NULL DEFAULT 'none',
    failure_detail TEXT NOT NULL DEFAULT '',
    bots_entered_play INTEGER NOT NULL DEFAULT 0,
    threshold_exceeded BOOLEAN NOT NULL DEFAULT FALSE,
    max_bots_under_50ms INTEGER,
    metadata_json TEXT NOT NULL DEFAULT '{}',
    notes TEXT DEFAULT ''
);

CREATE TABLE IF NOT EXISTS tick_samples (
    id BIGSERIAL PRIMARY KEY,
    run_id INTEGER NOT NULL REFERENCES benchmark_runs(id) ON DELETE CASCADE,
    elapsed_s DOUBLE PRECISION NOT NULL,
    active_bots INTEGER NOT NULL,
    mspt_avg DOUBLE PRECISION,
    mspt_p50 DOUBLE PRECISION,
    mspt_p95 DOUBLE PRECISION,
    mspt_p99 DOUBLE PRECISION,
    rtt_ms DOUBLE PRECISION,
    disconnects INTEGER NOT NULL DEFAULT 0,
    phase TEXT NOT NULL DEFAULT 'measure',
    bots_entered_play INTEGER NOT NULL DEFAULT 0,
    chunks_received BIGINT NOT NULL DEFAULT 0,
    UNIQUE (run_id, elapsed_s, active_bots)
);

-- Safe idempotent migrations when upgrading existing volumes
ALTER TABLE benchmark_runs ADD COLUMN IF NOT EXISTS campaign_key TEXT NOT NULL DEFAULT '';
ALTER TABLE benchmark_runs ADD COLUMN IF NOT EXISTS workload TEXT NOT NULL DEFAULT 'baseline';
ALTER TABLE benchmark_runs ADD COLUMN IF NOT EXISTS repeat_index INTEGER NOT NULL DEFAULT 1;
ALTER TABLE benchmark_runs ADD COLUMN IF NOT EXISTS server_version TEXT NOT NULL DEFAULT '';
ALTER TABLE benchmark_runs ADD COLUMN IF NOT EXISTS failure_reason TEXT NOT NULL DEFAULT 'none';
ALTER TABLE benchmark_runs ADD COLUMN IF NOT EXISTS failure_detail TEXT NOT NULL DEFAULT '';
ALTER TABLE benchmark_runs ADD COLUMN IF NOT EXISTS bots_entered_play INTEGER NOT NULL DEFAULT 0;
ALTER TABLE benchmark_runs ADD COLUMN IF NOT EXISTS threshold_exceeded BOOLEAN NOT NULL DEFAULT FALSE;
ALTER TABLE benchmark_runs ADD COLUMN IF NOT EXISTS metadata_json TEXT NOT NULL DEFAULT '{}';

ALTER TABLE tick_samples ADD COLUMN IF NOT EXISTS phase TEXT NOT NULL DEFAULT 'measure';
ALTER TABLE tick_samples ADD COLUMN IF NOT EXISTS bots_entered_play INTEGER NOT NULL DEFAULT 0;
ALTER TABLE tick_samples ADD COLUMN IF NOT EXISTS chunks_received BIGINT NOT NULL DEFAULT 0;

CREATE TABLE IF NOT EXISTS fuzz_cases (
    id BIGSERIAL PRIMARY KEY,
    run_id INTEGER NOT NULL REFERENCES benchmark_runs(id) ON DELETE CASCADE,
    case_index INTEGER NOT NULL,
    seed INTEGER NOT NULL,
    phase TEXT NOT NULL,
    mutation_type TEXT NOT NULL,
    payload_hex TEXT NOT NULL,
    outcome TEXT NOT NULL,
    response_ms DOUBLE PRECISION NOT NULL,
    server_alive_after BOOLEAN NOT NULL,
    UNIQUE (run_id, case_index)
);

CREATE INDEX IF NOT EXISTS idx_tick_samples_run_id ON tick_samples(run_id);
CREATE INDEX IF NOT EXISTS idx_fuzz_cases_run_id ON fuzz_cases(run_id);
CREATE INDEX IF NOT EXISTS idx_fuzz_cases_outcome ON fuzz_cases(outcome);
