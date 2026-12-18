import sqlite3
from contextlib import closing

import pytest

from app.services.strategy_calendar_n8n import APPLY_ACTION_SQL_USER_TZ


@pytest.mark.parametrize("status, workspace, action, allowed", [
    ("archived", "own", "delete_strategy", True),
    ("archived", "other", "delete_strategy", False),
    ("archived", None, "delete_strategy", False),
    ("archived", "own", "set_strategy_status", False),
    ("archived", "own", "schedule_action_posts", False),
    ("active", "own", "delete_strategy", True),
    ("draft", "own", "set_strategy_status", True),
])
def test_strategy_action_access(status, workspace, action, allowed):
    # This selection uses standard SQL and can run without a PostgreSQL server.
    selection = APPLY_ACTION_SQL_USER_TZ.split("owned_strategy AS (", 1)[1].split("), selected_actions AS (", 1)[0]
    with closing(sqlite3.connect(":memory:")) as db:
        db.execute("ATTACH DATABASE ':memory:' AS public")
        db.execute("CREATE TABLE public.app_growth_strategies (id, workspace_id, status)")
        db.execute("INSERT INTO public.app_growth_strategies VALUES (1, 'own', ?)", (status,))
        row = db.execute(
            "WITH p(strategy_id, workspace_id, action, valid) AS (VALUES (1, ?, ?, true)) " + selection,
            (workspace, action),
        ).fetchone()
        assert (row is not None) is allowed
