-- Stage 10's state, moved behind the store interface in 12.2: the day's spend, the traces
-- issued to each owner (24 hours), conversations and their turns. Amounts are integer
-- micro-dollars; times are UTC epoch seconds. {s} is the schema prefix ("codegraph." on
-- Postgres, nothing on SQLite).
CREATE TABLE {s}spend (
  day TEXT PRIMARY KEY,
  micros BIGINT NOT NULL CHECK (micros >= 0)
);
CREATE TABLE {s}issued_traces (
  trace_id TEXT PRIMARY KEY,
  owner TEXT NOT NULL,
  created DOUBLE PRECISION NOT NULL
);
CREATE INDEX issued_traces_created ON {s}issued_traces (created);
CREATE TABLE {s}conversations (
  id TEXT PRIMARY KEY,
  owner TEXT NOT NULL,
  created DOUBLE PRECISION NOT NULL,
  expires DOUBLE PRECISION NOT NULL
);
CREATE INDEX conversations_expires ON {s}conversations (expires);
CREATE TABLE {s}turns (
  conversation_id TEXT NOT NULL REFERENCES {s}conversations (id) ON DELETE CASCADE,
  n INTEGER NOT NULL,
  question TEXT NOT NULL,
  interpreted_as TEXT NOT NULL,
  answer TEXT NOT NULL,
  cited TEXT NOT NULL,
  trace_id TEXT,
  created DOUBLE PRECISION NOT NULL,
  PRIMARY KEY (conversation_id, n)
);
