-- M6 API: request log, per-user rate limits and spend caps (docs/adr/0014).
--
-- Every API call writes one row to `requests` before it runs, so rate limits and the daily spend
-- cap see requests that are still running. An `ask` reserves its worst-case cost
-- (agent_max_cost_usd) up front; the real cost replaces the reservation when it finishes.

ALTER TABLE requests ADD COLUMN endpoint     text        NOT NULL DEFAULT 'ask';
ALTER TABLE requests ADD COLUMN pack_id      text;
ALTER TABLE requests ADD COLUMN reserved_usd numeric(12, 6) NOT NULL DEFAULT 0;
ALTER TABLE requests ADD COLUMN model        text;
ALTER TABLE requests ADD COLUMN model_calls  integer;
ALTER TABLE requests ADD COLUMN finished_at  timestamptz;
ALTER TABLE requests ADD COLUMN detail       text;  -- refusal reason or error class, short

CREATE INDEX requests_created_idx ON requests (created_at);

-- Questions can be long; a request log isn't a document store.
ALTER TABLE requests ADD CONSTRAINT requests_question_len CHECK (length(question) <= 2000);
