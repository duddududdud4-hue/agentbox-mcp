"""OAuth registrations reused by Notion must survive upgrades and restarts."""
import asyncio
import base64
import hashlib
import json
from urllib.parse import parse_qs, urlencode, urlparse

import pytest

import runtime
from app_config import AppConfig
from oauth import OAuthManager


CALLBACK = "https://app.notion.com/workflows/mcp/oauth/callback"
VERIFIER = "v" * 50
CHALLENGE = base64.urlsafe_b64encode(hashlib.sha256(VERIFIER.encode()).digest()).decode().rstrip("=")


@pytest.fixture
def manager(tmp_path):
    config = AppConfig(workspace=str(tmp_path), bearer_token="test-owner-token")
    runtime.initialize(config, tmp_path / "data")
    return OAuthManager(config.bearer_token)


def request(client_id, *, method="GET", accept="text/html", redirect=CALLBACK):
    params = {"client_id": client_id, "redirect_uri": redirect, "response_type": "code",
              "state": "notion-state", "scope": "mcp openid profile",
              "resource": "https://agentbox.example", "prompt": "consent",
              "code_challenge": CHALLENGE, "code_challenge_method": "S256"}
    scope = {"type": "http", "method": method, "query_string": urlencode(params).encode(),
             "headers": [(b"accept", accept.encode())]}
    return scope, params


def registration(client_id):
    return {"client_id": client_id, "client_name": "Notion", "client_secret": "test-secret",
            "redirect_uris": [CALLBACK], "auth_method": "none"}


def test_notion_registration_authorization_and_exchange_after_restart(manager):
    async def check():
        response = await manager.handle_register(json.dumps({"redirect_uris": [CALLBACK],
                                                             "client_name": "Notion"}).encode())
        assert response.status_code == 201
        client_id = json.loads(response.body)["client_id"]
        restarted = OAuthManager(manager.bearer_token)
        scope, params = request(client_id)
        page = await restarted.handle_authorize(scope)
        assert page.status_code == 200
        assert manager.bearer_token.encode() not in page.body
        scope["method"] = "POST"
        assert (await restarted.handle_authorize(scope, params)).status_code == 403
        approved = await restarted.handle_authorize(scope, params | {"server_token": manager.bearer_token})
        assert approved.status_code == 302
        target = urlparse(approved.headers["location"])
        assert target.hostname == "app.notion.com" and target.path == urlparse(CALLBACK).path
        query = parse_qs(target.query)
        assert query["state"] == [params["state"]]
        token = await restarted.handle_token(scope, urlencode({"grant_type": "authorization_code",
            "code": query["code"][0], "client_id": client_id, "redirect_uri": CALLBACK,
            "code_verifier": VERIFIER}).encode())
        assert token.status_code == 200
        assert json.loads(token.body)["access_token"] == manager.bearer_token
    asyncio.run(check())


def test_registration_added_after_start_is_read_from_persistent_store(manager):
    client_id = "test-restored-notion-client"
    manager.store.put("oauth_client", {"client": registration(client_id)}, client_id)
    assert client_id not in manager.clients
    scope, _ = request(client_id)
    assert asyncio.run(manager.handle_authorize(scope)).status_code == 200
    assert OAuthManager(manager.bearer_token)._get_client(client_id)["redirect_uris"] == [CALLBACK]


def test_registration_outside_500_entry_startup_cache_still_works(manager):
    oldest = "test-oldest-notion-client"
    manager.store.put("oauth_client", {"client": registration(oldest)}, oldest)
    with manager.store.connect() as db:
        db.execute("UPDATE records SET created=? WHERE kind='oauth_client' AND id=?",
                   ("2020-01-01T00:00:00+00:00", oldest))
    for index in range(500):
        client_id = f"test-newer-client-{index}"
        manager.store.put("oauth_client", {"client": registration(client_id)}, client_id)
    restarted = OAuthManager(manager.bearer_token)
    assert oldest not in restarted.clients
    scope, _ = request(oldest)
    assert asyncio.run(restarted.handle_authorize(scope)).status_code == 200


@pytest.mark.parametrize("redirect", ["https://app.notion.com/workflows/mcp/oauth/callback/",
    "https://app.notion.com/workflows/mcp/oauth/callback?other=1", "https://attacker.example/callback"])
def test_restored_client_still_requires_exact_redirect_uri(manager, redirect):
    client_id = "test-restored-notion-client"
    manager.store.put("oauth_client", {"client": registration(client_id)}, client_id)
    scope, params = request(client_id, method="POST", redirect=redirect)
    response = asyncio.run(manager.handle_authorize(scope, params | {"server_token": manager.bearer_token}))
    assert response.status_code == 400 and "location" not in response.headers
    assert not manager.auth_codes


@pytest.mark.parametrize("method", ["GET", "POST"])
def test_unknown_client_is_not_automatically_registered(manager, method):
    scope, params = request("test-unknown-notion-client", method=method)
    response = asyncio.run(manager.handle_authorize(scope, params | {"server_token": manager.bearer_token}))
    assert response.status_code == 400
    assert "Нужно обновить подключение" in response.body.decode()
    assert "Tools &amp; Access" in response.body.decode()
    assert "location" not in response.headers and not manager.auth_codes
    assert "test-unknown-notion-client" not in manager.clients
    assert response.headers["cache-control"] == "no-store"


def test_machine_client_gets_actionable_oauth_json_error(manager):
    scope, _ = request("unknown", accept="application/json")
    response = asyncio.run(manager.handle_authorize(scope))
    assert response.status_code == 400
    assert json.loads(response.body) == {"error": "invalid_request",
        "error_description": "Client registration not found. Reconnect AgentBox in your MCP client."}


def test_saved_registration_cannot_override_another_client_id(manager):
    manager.store.put("oauth_client", {"client": registration("different-id")}, "requested-id")
    assert manager._get_client("requested-id") is None
