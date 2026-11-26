CREATE TABLE IF NOT EXISTS benchmark_runs (
    id SERIAL PRIMARY KEY,
    run_key TEXT UNIQUE NOT NULL,
    server_profile TEXT NOT NULL,
    test_type TEXT NOT NULL CHECK (test_type IN ('load', 'fuzz', 'remote_ping', 'proxy_fault')),
    target_host TEXT NOT NULL,
    target_port INTEGER NOT NULL,
    git_sha TEXT NOT NULL DEFAULT 'local',
    started_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    finished_at TIMESTAMPTZ,
    server_crashed BOOLEAN NOT NULL DEFAULT FALSE,
    max_bots_under_50ms INTEGER,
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
    UNIQUE (run_id, elapsed_s, active_bots)
);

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
