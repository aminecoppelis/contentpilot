from unittest.mock import AsyncMock, patch
from uuid import uuid4

from fastapi import FastAPI
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient

from app.routers import strategies


def test_generate_now_accepts_single_and_bulk_actions_without_duplicate_ids():
    app = FastAPI()
    app.include_router(strategies.router, prefix="/app")
    user = object()
    app.dependency_overrides[strategies.require_auth] = lambda: user
    strategy_id, first, second = (str(uuid4()) for _ in range(3))
    path = "/app/strategies/action?lang=fr"
    payload = {"action": "generate_posts_now", "strategy_id": strategy_id}
    queued = AsyncMock(return_value=JSONResponse({"success": True}))
    with TestClient(app) as client, patch.object(strategies, "_queue_strategy_posts_now", queued):
        assert client.post(path, json=payload).status_code == 422
        queued.assert_not_awaited()
        assert client.post(path, json={**payload, "action_id": first}).status_code == 200
        queued.assert_awaited_once_with(strategy_id, [first], user, "fr")
        assert client.post(path, json={**payload, "action_ids": [first, second, first.upper()]}).status_code == 200
        assert queued.await_args.args == (strategy_id, [first, second], user, "fr")
