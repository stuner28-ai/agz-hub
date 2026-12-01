import os

from alembic import context
from sqlalchemy import create_engine

from app.persistencia.esquema import metadata

x = context.get_x_argument(as_dictionary=True)
URL = x.get("url") or os.getenv("VRP_DB_URL")
if not URL:
    raise SystemExit("Definir VRP_DB_URL o pasar -x url=...")


def run_migrations_offline():
    context.configure(url=URL, target_metadata=metadata, literal_binds=True)
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online():
    engine = create_engine(URL)
    with engine.connect() as con:
        context.configure(connection=con, target_metadata=metadata, compare_type=True)
        with context.begin_transaction():
            context.run_migrations()
    engine.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
