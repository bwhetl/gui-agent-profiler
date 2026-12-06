CREATE TABLE IF NOT EXISTS ga_run (
 id text PRIMARY KEY, task text, host text, model text, tp integer, variant text,
 started timestamptz NOT NULL, finished timestamptz NOT NULL, score double precision,
 trace text, copies integer, concurrency integer, speed double precision, cache text, hardware text
);
CREATE TABLE IF NOT EXISTS ga_request (
 run_id text REFERENCES ga_run ON DELETE CASCADE, seq integer, id text, at timestamptz NOT NULL,
 purpose text, marks jsonb, usage jsonb, status text, decode_s double precision, prefill_s double precision,
 PRIMARY KEY (run_id,seq), UNIQUE (run_id,id)
);
CREATE TABLE IF NOT EXISTS ga_series (
 run_id text REFERENCES ga_run ON DELETE CASCADE, series integer, name text, labels jsonb, PRIMARY KEY(run_id,series)
);
CREATE TABLE IF NOT EXISTS ga_point (
 run_id text REFERENCES ga_run ON DELETE CASCADE, at timestamptz, series integer, value double precision
);
CREATE INDEX IF NOT EXISTS ga_metric_time ON ga_point(run_id,series,at);
CREATE OR REPLACE VIEW ga_requests AS SELECT q.*,
 (usage->>'inputTokens')::int AS input_tokens, (usage->>'outputTokens')::int AS output_tokens,
 CASE WHEN (usage->>'outputTokens')::int > 1 THEN decode_s*1000/((usage->>'outputTokens')::int-1) END AS tpot_ms,
 at + (marks->>'end')::float8 * interval '1 millisecond' AS ended
 FROM ga_request q;
