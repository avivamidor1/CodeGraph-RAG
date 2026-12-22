-- 12.4: per-user budgets. A reservation holds part of a user's budget while their run is in
-- flight; the unique index allows one active run a user. The ledger has a row for every
-- change to a user's money: a run or a turn (its cost), an expired reservation (a crash),
-- and the admin's grant, set and reset (12.6).
-- Postgres: RLS on both tables (as migration 2).
CREATE TABLE {s}reservations (
  id TEXT PRIMARY KEY,
  user_id BIGINT NOT NULL REFERENCES {s}users (id) ON DELETE CASCADE,
  micros BIGINT NOT NULL CHECK (micros >= 0),
  started DOUBLE PRECISION NOT NULL
);
CREATE UNIQUE INDEX one_run_per_user ON {s}reservations (user_id);
CREATE TABLE {s}ledger (
  id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  user_id BIGINT NOT NULL REFERENCES {s}users (id) ON DELETE CASCADE,
  kind TEXT NOT NULL CHECK (kind IN ('run', 'turn', 'expired', 'grant', 'set', 'reset')),
  micros BIGINT NOT NULL,
  trace_id TEXT,
  actor TEXT NOT NULL,
  at DOUBLE PRECISION NOT NULL
);
CREATE INDEX ledger_user ON {s}ledger (user_id);
ALTER TABLE {s}reservations ENABLE ROW LEVEL SECURITY;
ALTER TABLE {s}ledger ENABLE ROW LEVEL SECURITY;
