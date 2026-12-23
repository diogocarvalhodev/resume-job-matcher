from sqlalchemy import inspect

from alembic import command
from alembic.config import Config

TABLES = {"analysis_cache", "llm_budget_day", "llm_usage"}


def test_migration_round_trip(database):
    config = Config("alembic.ini")
    assert TABLES <= set(inspect(database).get_table_names())
    command.check(config)
    command.downgrade(config, "base")
    assert TABLES.isdisjoint(inspect(database).get_table_names())
    command.upgrade(config, "head")
    assert TABLES <= set(inspect(database).get_table_names())
    command.check(config)
