-- 12.3: people. Users (pending, approved, rejected, revoked; role user or admin; a budget
-- in micro-dollars, spent and reserved, used from 12.4), single-use magic-link tokens and
-- sessions (only their SHA-256 is stored), and an audit of status changes and admin actions.
-- Postgres: identity columns, and RLS on every new table (as migration 2).
CREATE TABLE {s}users (
  id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  email TEXT NOT NULL UNIQUE,
  status TEXT NOT NULL CHECK (status IN ('pending', 'approved', 'rejected', 'revoked')),
  role TEXT NOT NULL DEFAULT 'user' CHECK (role IN ('user', 'admin')),
  budget_micros BIGINT NOT NULL CHECK (budget_micros >= 0),
  spent_micros BIGINT NOT NULL DEFAULT 0 CHECK (spent_micros >= 0),
  reserved_micros BIGINT NOT NULL DEFAULT 0 CHECK (reserved_micros >= 0),
  created DOUBLE PRECISION NOT NULL,
  decided DOUBLE PRECISION,
  last_seen DOUBLE PRECISION,
  email_error TEXT
);
CREATE INDEX users_status ON {s}users (status);
CREATE TABLE {s}login_tokens (
  token_sha256 TEXT PRIMARY KEY,
  user_id BIGINT NOT NULL REFERENCES {s}users (id) ON DELETE CASCADE,
  purpose TEXT NOT NULL CHECK (purpose IN ('approval', 'sign-in')),
  created DOUBLE PRECISION NOT NULL,
  expires DOUBLE PRECISION NOT NULL,
  used DOUBLE PRECISION
);
CREATE INDEX login_tokens_user ON {s}login_tokens (user_id);
CREATE TABLE {s}sessions (
  token_sha256 TEXT PRIMARY KEY,
  user_id BIGINT NOT NULL REFERENCES {s}users (id) ON DELETE CASCADE,
  created DOUBLE PRECISION NOT NULL,
  expires DOUBLE PRECISION NOT NULL,
  last_seen DOUBLE PRECISION NOT NULL
);
CREATE INDEX sessions_user ON {s}sessions (user_id);
CREATE TABLE {s}events (
  id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  user_id BIGINT REFERENCES {s}users (id) ON DELETE CASCADE,
  actor TEXT NOT NULL,
  action TEXT NOT NULL,
  at DOUBLE PRECISION NOT NULL
);
ALTER TABLE {s}users ENABLE ROW LEVEL SECURITY;
ALTER TABLE {s}login_tokens ENABLE ROW LEVEL SECURITY;
ALTER TABLE {s}sessions ENABLE ROW LEVEL SECURITY;
ALTER TABLE {s}events ENABLE ROW LEVEL SECURITY;
