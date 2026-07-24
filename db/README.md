# db/ — PostgreSQL schema & seed

The database is the agent's **brain, memory, and audit log**. Full rationale and the
state machine live in [`../../PRoject-Plans/Arch/02-DATA-MODEL.md`](../../PRoject-Plans/Arch/02-DATA-MODEL.md).
Table/column names are fixed by [`../CONTRACT.md`](../CONTRACT.md) §4 — other services reference them, so do not rename.

## Files

| File | Purpose |
|------|---------|
| `schema.sql` | Extensions (`pgcrypto`, `vector`) + all tables and indexes. DDL from CONTRACT §4, verbatim. |
| `seed.sql` | The single `user_preferences` row (`id=1`) + a few sample companies with public-ATS slugs. Idempotent (`ON CONFLICT DO NOTHING`). |

Requires PostgreSQL with the [`pgvector`](https://github.com/pgvector/pgvector) extension
(the `questions.embedding VECTOR(768)` column + ivfflat index). The compose image
`pgvector/pgvector:pg16` (or any Postgres with pgvector installed) satisfies this.

## Applying the schema

### Automatic (local, docker-compose)

Anything mounted into a Postgres container's `/docker-entrypoint-initdb.d/` runs **once**,
in filename order, the first time the data volume is initialised. `docker-compose.yml`
(infra-builder) mounts this `db/` directory there, so `schema.sql` then `seed.sql` run
automatically on a fresh volume — no manual step. To re-init, drop the volume
(`docker compose down -v`) and bring it back up.

### Manual (Neon / Render / any managed Postgres)

Managed providers have no init-dir hook, so apply once by hand with `psql`:

```bash
psql "$DATABASE_URL" -f db/schema.sql
psql "$DATABASE_URL" -f db/seed.sql
```

`$DATABASE_URL` is the canonical var from CONTRACT §3
(`postgresql://recruiter:recruiter@postgres:5432/recruiter` locally; the provider's
connection string in the cloud). Both scripts are safe to re-run: `CREATE ... IF NOT EXISTS`
for extensions and `ON CONFLICT DO NOTHING` for seed rows. `schema.sql` uses bare
`CREATE TABLE`, so run it only against a fresh database (or drop tables first).

> **pgvector on managed hosts:** enable the extension once (`CREATE EXTENSION vector;`),
> which `schema.sql` already does. Neon has pgvector built in; on Render Postgres it is
> available by default.

## Hosting note — prefer Neon

Render's own free PostgreSQL instances **expire after ~30 days** and are then deleted,
which would wipe the agent's memory and audit log. Use **[Neon](https://neon.tech)** (free
tier, no forced expiry, pgvector built in) for the persistent database and point
`DATABASE_URL` at it, even when the app services run on Render.

## Verify

```bash
psql "$DATABASE_URL" -c "\dt"                          -- 12 tables
psql "$DATABASE_URL" -c "SELECT prefs FROM user_preferences WHERE id = 1;"
psql "$DATABASE_URL" -c "SELECT name, ats_type, ats_slug FROM companies;"
```
