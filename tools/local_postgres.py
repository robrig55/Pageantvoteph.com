"""Start (or check) the local PostgreSQL used in development.

There is no Homebrew/Docker on this Mac, so Postgres 16 comes from the `pgserver` pip package.
Its data lives outside the project (the project path contains a space, which pg_ctl can't handle).

    .venv/bin/python tools/local_postgres.py          # start if needed, print the DATABASE_URL
    .venv/bin/python tools/local_postgres.py stop
"""
import os
import sys

import pgserver
import psycopg

DATA = os.path.expanduser("~/.local/share/pageantvote-net/pg")
DATABASES = ("pageantvoteph", "pageantvoteph_test")


def main() -> None:
    os.makedirs(DATA, exist_ok=True)
    if len(sys.argv) > 1 and sys.argv[1] == "stop":
        pgserver.get_server(DATA, cleanup_mode="stop").cleanup()
        print("stopped")
        return
    pgserver.get_server(DATA, cleanup_mode=None)  # starts it if it isn't running; leaves it running
    with psycopg.connect(f"postgresql://postgres@/postgres?host={DATA}", autocommit=True) as c:
        for name in DATABASES:
            if not c.execute("select 1 from pg_database where datname=%s", (name,)).fetchone():
                c.execute(f'CREATE DATABASE "{name}"')
    print(f"DATABASE_URL=postgresql+psycopg://postgres@/pageantvoteph?host={DATA}")


if __name__ == "__main__":
    main()
