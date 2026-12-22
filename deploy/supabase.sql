-- Run once in Supabase's SQL Editor, as its postgres user (deploy/railway.md, step 1).
-- Replace PASTE-PASSWORD-HERE first. The app connects as codegraph_app, which owns the schema
-- codegraph and nothing else; the API creates its tables there at its first start.
create role codegraph_app with login password 'PASTE-PASSWORD-HERE';
grant codegraph_app to postgres;
create schema codegraph authorization codegraph_app;
revoke all on schema codegraph from public, anon, authenticated;
