-- Supabase (12.1's design): row-level security on, with no policies, so the anon and
-- authenticated roles of Supabase's Data API can read nothing even if the API is turned on
-- for this schema. The app's own role owns the tables, and owners are not subject to RLS.
ALTER TABLE {s}schema_migrations ENABLE ROW LEVEL SECURITY;
ALTER TABLE {s}spend ENABLE ROW LEVEL SECURITY;
ALTER TABLE {s}issued_traces ENABLE ROW LEVEL SECURITY;
ALTER TABLE {s}conversations ENABLE ROW LEVEL SECURITY;
ALTER TABLE {s}turns ENABLE ROW LEVEL SECURITY;
