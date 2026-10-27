#!/usr/bin/env python3
"""Prepare the application role without creating application tables."""
from pathlib import Path

from progcons.secret_settings import managed_dotenv as dotenv_values
import psycopg
from psycopg import sql
from sqlalchemy.engine import make_url


def main():
    root = Path(__file__).resolve().parents[2]
    operator = dotenv_values(root / ".env.compose")
    application = dotenv_values(root / ".env")
    url = make_url(application["DATABASE_URL"])

    if (
        operator.get("POSTGRES_USER") != "pgbootstrap"
        or operator.get("POSTGRES_DB") != "progcons"
        or operator.get("POSTGRES_PORT") != "5432"
        or url.username != "progcons"
        or url.database != "progcons"
        or url.host != "127.0.0.1"
        or (url.port or 5432) != 5432
        or not url.password
        or not operator.get("POSTGRES_PASSWORD")
        or url.password == operator["POSTGRES_PASSWORD"]
    ):
        raise SystemExit("STOP: unexpected database configuration")

    connection = {
        "host": url.host,
        "port": url.port or 5432,
        "dbname": url.database,
        "connect_timeout": 10,
    }
    role_query = """
        SELECT rolsuper, rolcreatedb, rolcreaterole,
               rolreplication, rolbypassrls, rolcanlogin
        FROM pg_roles WHERE rolname = %s
    """
    expected = (False, False, False, False, False, True)

    with psycopg.connect(
        **connection,
        user="pgbootstrap",
        password=operator["POSTGRES_PASSWORD"],
    ) as admin:
        existing = admin.execute(role_query, ("progcons",)).fetchone()

        if existing is None:
            admin.execute(
                sql.SQL(
                    "CREATE ROLE progcons LOGIN "
                    "NOSUPERUSER NOCREATEDB NOCREATEROLE "
                    "NOREPLICATION NOBYPASSRLS PASSWORD {}"
                ).format(sql.Literal(url.password))
            )
        elif existing != expected:
            raise SystemExit("STOP: existing progcons role has unexpected privileges")

        memberships = admin.execute(
            "SELECT count(*) FROM pg_auth_members "
            "WHERE member = 'progcons'::regrole"
        ).fetchone()[0]
        if memberships:
            raise SystemExit("STOP: unexpected role memberships")

        admin.execute("GRANT CONNECT ON DATABASE progcons TO progcons")
        admin.execute("GRANT USAGE, CREATE ON SCHEMA public TO progcons")

    with psycopg.connect(
        **connection,
        user=url.username,
        password=url.password,
    ) as app:
        flags = app.execute(role_query, ("progcons",)).fetchone()
        if flags != expected:
            raise SystemExit("STOP: application privilege verification failed")

        identity = app.execute(
            "SELECT current_user, current_database()"
        ).fetchone()
        table_count = app.execute(
            "SELECT count(*) FROM pg_tables WHERE schemaname = 'public'"
        ).fetchone()[0]

    print("App user:", identity[0])
    print("Database:", identity[1])
    print("Privileged role flags: all false")
    print("Public tables:", table_count)
    print("APP ROLE READY")


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        # Avoid printing connection strings, passwords or SQL statements.
        state = getattr(error, "sqlstate", None) or "-"
        raise SystemExit(
            f"STOP: DB role setup failed ({type(error).__name__}, SQLSTATE={state})"
        ) from None
