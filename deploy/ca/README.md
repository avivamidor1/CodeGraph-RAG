# Certificate authorities the images trust for Postgres

`supabase.crt` is Supabase's public root certificate (not a secret), downloaded from the
project's *Database Settings → SSL Configuration*. Both the API and the backup image carry this
folder at `/etc/codegraph/ca`, so the database URL can end with
`?sslmode=verify-full&sslrootcert=/etc/codegraph/ca/supabase.crt`: the connection is refused
unless the server proves it is Supabase's.
