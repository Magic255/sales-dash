"""Entrypoint for the dedicated daily expiry-digest Cron Job."""
import os

from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

from app.config import normalize_database_url
from app.expiry_alerts import run_daily_expiry_digest


def main():
    database_url = os.environ.get("EXPIRY_WORKER_DATABASE_URL")
    if not database_url:
        raise SystemExit("EXPIRY_WORKER_DATABASE_URL must be configured.")
    engine = create_engine(
        normalize_database_url(database_url),
        pool_pre_ping=True,
        connect_args={"connect_timeout": 10},
    )
    try:
        with engine.connect() as connection:
            if connection.dialect.name != "postgresql":
                raise RuntimeError("The expiry worker requires PostgreSQL.")
            role = connection.execute(text("""
                SELECT current_user, rol super, rolbypassrls
                FROM pg_catalog.pg_roles
                WHERE rolname = current_user
            """.replace("rol super", "rolsuper"))).one()
            if role[0] != "sales_dash_expiry_worker" or role[1] or role[2]:
                raise RuntimeError(
                    "Connect using the non-superuser, non-BYPASSRLS "
                    "sales_dash_expiry_worker role."
                )
        with Session(engine) as session:
            result = run_daily_expiry_digest(session)
        print(
            "Expiry digest complete: "
            f"{result['companies_processed']} companies, "
            f"{result['batch_transitions']} new batch transitions, "
            f"{result['digest_notifications']} private digests, "
            f"date {result['run_date']} EAT."
        )
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
