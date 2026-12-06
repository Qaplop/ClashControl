# PostgreSQL on the NAS — connect and work with it

Status (2026-12-06): the community PostgreSQL package (PostgreSQL 17.x, with PostGIS and pgvector) is
installed on the NAS for **experiments only**. The bot still runs on SQLite; nothing in the repo uses
PostgreSQL. See DATABASE_ARCHITECTURE.md § When to Consider PostgreSQL for why.

Placeholders used below (Cardinal Rule 16 — never commit real hosts, accounts or passwords):
`<NAS_HOST>` = the NAS address, `<ADMIN_USER>` = the administrator name chosen in the package installer.

## Facts from the installer

- Port is **5433**, not PostgreSQL's default 5432.
- The administrator account created in the installer is a full **superuser**.
- Client on the NAS: `/usr/local/bin/psql` (installer hint). Default database: `postgres`.
- The password exists only in your password manager. Never put it in the repo, `.env` examples,
  commit messages or chat.

## Connect on the NAS (SSH)

```bash
/usr/local/bin/psql -h localhost -p 5433 -U <ADMIN_USER> -d postgres
```

Useful `psql` commands: `\l` databases, `\du` roles, `\c name` switch database, `\dt` tables,
`\d table` table layout, `\x` expanded output, `\timing` show query times, `\q` quit.

## Connect from the Windows dev machine (recommended: SSH tunnel)

The server listens on localhost only, which is the safe default. Do not open the port to the network;
tunnel it instead (needs SSH enabled on the NAS, which you already use):

```bash
ssh -L 5433:localhost:5433 <NAS_USER>@<NAS_HOST>
```

Leave that window open, then connect to `localhost:5433` from any client: `psql -h localhost -p 5433
-U <ADMIN_USER> -d postgres`, pgAdmin, or DBeaver. To avoid typing the password, use a `pgpass.conf`
file (Windows: `%APPDATA%\postgresql\pgpass.conf`, one line `localhost:5433:*:<user>:<password>`) —
outside the repo.

## Working conventions

Do not use the superuser account for applications or experiments. Create a database and a normal role:

```sql
CREATE ROLE clashcontrol_exp LOGIN PASSWORD '<choose-a-password>';
CREATE DATABASE clashcontrol_exp OWNER clashcontrol_exp;
```

Then connect with `-U clashcontrol_exp -d clashcontrol_exp`.

Check which extensions the package actually ships (pgvector's extension name is `vector`):

```sql
SELECT name, default_version FROM pg_available_extensions
WHERE name IN ('pg_trgm', 'vector', 'postgis') ORDER BY name;
-- then, in your own database:  CREATE EXTENSION pg_trgm;
```

`pg_trgm` is what would replace the SQLite FTS5 trigram search; if it is missing from that list, the
package cannot do that job.

## Where things live and backups

Ask the server instead of guessing paths: `SHOW config_file;`, `SHOW hba_file;`, `SHOW data_directory;`.
Back up logically with `pg_dump` (look next to `psql`: `ls /usr/local/bin/pg_*`):

```bash
/usr/local/bin/pg_dump -h localhost -p 5433 -U <ADMIN_USER> -Fc -f /path/to/backup.dump clashcontrol_exp
```

Do not copy the data directory of a running server as a "backup" (same lesson as Cardinal Rule 18 for
SQLite: the safe boundary is a proper dump or a stopped server).

## Updates

The package comes from a community publisher, like the Python package that lost FTS5 in December
2026. Switch off automatic updates for it in Package Center, and read the changelog before updating by
hand: a changed build or a major-version bump (17 to 18) needs a dump/restore, not an in-place update.
