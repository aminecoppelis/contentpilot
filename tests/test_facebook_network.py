from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from urllib.parse import parse_qs, urlsplit

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.models.auth import AuthUser
from app.routers import networks


def test_facebook_connection_returns_to_page_picker_and_saves_owned_candidates():
    user = AuthUser(id="user", email="test@example.com", session_id="session",
                    request_token="token", active_workspace_id="workspace")
    app = FastAPI()
    app.include_router(networks.router, prefix="/app")
    app.dependency_overrides[networks.require_auth] = lambda: user
    callback = "https://socialai.actifpilot.com/app/networks/facebook/callback"
    settings = SimpleNamespace(is_enabled=True, app_id="123", app_secret="secret",
                               public_app_url="https://socialai.actifpilot.com",
                               graph_version="v23.0", login_config_id="456")
    conn = AsyncMock()
    conn.fetchrow.side_effect = [
        {"user_id": user.id, "workspace_id": user.active_workspace_id, "redirect_uri": callback},
        {"id": "saved-account", "display_name": "Ma Page"},
    ]
    candidate = {
        "external_account_id": "234", "display_name": "Ma Page", "user_id": user.id,
        "platform_account_name": "Ma Page", "external_parent_id": None, "external_username": None,
        "token_ciphertext": "encrypted-page-token", "token_expires_at": None, "scopes": "[]", "metadata": "{}",
    }
    conn.fetch.side_effect = [[], [candidate], [candidate], []]
    conn.fetchval.side_effect = [0, None]

    @asynccontextmanager
    async def acquire():
        yield conn

    conn.transaction = acquire
    exchange = AsyncMock(return_value={"access_token": "user-token"})
    link = AsyncMock()
    with TestClient(app) as client, patch.object(networks, "get_meta_settings", AsyncMock(return_value=settings)), \
         patch.object(networks, "get_pool", return_value=SimpleNamespace(acquire=acquire)), \
         patch.object(networks, "resolve_public_origin", return_value=settings.public_app_url), \
         patch.object(networks.meta_client, "exchange_code_for_token", exchange), \
         patch.object(networks.meta_client, "exchange_for_long_lived_token", AsyncMock(return_value={})), \
         patch.object(networks.meta_client, "list_facebook_pages", AsyncMock(return_value={"data": [
             {"id": "234", "name": "Ma Page", "access_token": "page-token"},
             {"id": "345", "name": "Page sans autorisation"},
         ]})), patch.object(networks, "encrypt_token", return_value="encrypted-page-token") as encrypt, \
         patch.object(networks, "ensure_local_workspace_link", link):
        response = client.get("/app/networks/facebook/connect", follow_redirects=False)
        url = urlsplit(response.headers["location"])
        authorization = parse_qs(url.query)
        assert url.netloc == "www.facebook.com"
        assert authorization["redirect_uri"] == [callback]
        assert authorization["config_id"] == ["456"]

        result = client.get("/app/networks/facebook/callback",
                            params={"code": "test-code", "state": authorization["state"][0]}, follow_redirects=False)
        exchange.assert_awaited_once_with("test-code", callback)
        encrypt.assert_called_once_with("page-token")
        assert result.headers["location"] == "/app/networks?oauth_provider=facebook&candidates=1"

        page = client.get(result.headers["location"] + "&lang=fr")
        assert page.status_code == 200
        assert 'href="/app/networks/facebook/connect"' in page.text
        assert "Choisir les Pages Facebook" in page.text
        assert "Ma Page" in page.text
        assert "encrypted-page-token" not in page.text
        assert conn.fetch.await_args.args[1:] == (user.active_workspace_id, user.id)

        saved = client.post("/app/networks/facebook/select/save", json={"page_ids": ["234", "234"]})
        assert saved.json()["data"]["connected"] == 1
        assert conn.fetch.await_args.args[1:] == (user.active_workspace_id, ["234"], user.id)
        link.assert_awaited_once_with(conn, "saved-account", user.active_workspace_id, user.id)
        rejected = client.post("/app/networks/facebook/select/save", json={"page_ids": ["another-user-page"]})
        assert rejected.status_code == 409
