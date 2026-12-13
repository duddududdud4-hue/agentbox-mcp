"""
OAuth 2.0 Provider for MCP AgentBox.
Implements RFC 8414 (Authorization Server Metadata), RFC 7591 (Dynamic Client Registration),
RFC 7636 (PKCE), and authorization code exchange for ChatGPT and other OAuth-enabled MCP clients.
"""

import base64
import hashlib
import hmac
import html
import json
import logging
import secrets
import time
import urllib.parse
import re
from typing import Any
from starlette.datastructures import Headers
from starlette.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from starlette.types import Scope
from state_store import ToolFailure

logger = logging.getLogger("mcp_oauth")


class OAuthManager:
    """
    Lightweight, embedded OAuth 2.0 authorization server that integrates
    seamlessly with ChatGPT, LibreChat, and other AI platforms.
    """

    def __init__(self, bearer_token: str, access_mode: str = "full"):
        self.bearer_token = bearer_token.strip()
        self.access_mode = access_mode
        # Authorization codes are short-lived; registrations survive app restarts.
        self.clients: dict[str, dict[str, Any]] = {
            "chatgpt": {
                "client_id": "chatgpt",
                "client_secret": "chatgpt_secret",
                "redirect_uris": [],
                "client_name": "ChatGPT",
            }
        }
        self.auth_codes: dict[str, dict[str, Any]] = {}
        self.refresh_tokens: dict[str, dict[str, Any]] = {}
        import runtime
        self.store = runtime.store()
        self.epoch = hashlib.sha256(self.bearer_token.encode()).hexdigest()
        self.clients.update({r["id"]:r["client"] for r in self.store.list("oauth_client",limit=500)})
        self.refresh_tokens.update({r["id"]:r["refresh"] for r in self.store.list("oauth_refresh",limit=500)
                                   if r["refresh"].get("epoch") == self.profile_epoch(r['refresh'].get('profile_id', 'default'))})

    def profile_token(self, profile_id):
        import runtime
        if profile_id == 'default':
            return self.bearer_token if runtime.base_config().agent_enabled else ''
        return next((p['token'] for p in runtime.base_config().agent_profiles
                     if p['id'] == profile_id and p.get('enabled', True)), '')

    def profile_epoch(self, profile_id):
        token = self.profile_token(profile_id)
        return hashlib.sha256(token.encode()).hexdigest() if token else None

    def resolve_identity(self, token):
        import runtime
        if token and hmac.compare_digest(token.encode(), self.bearer_token.encode()):
            return 'default' if runtime.base_config().agent_enabled else None
        from agent_profiles import authenticate
        return authenticate(runtime.base_config(), token)

    def _get_client(self, client_id: str) -> dict[str, Any] | None:
        """Load a saved registration even when it is outside the startup cache."""
        client = self.clients.get(client_id)
        if client or not client_id:
            return client
        try:
            client = self.store.get("oauth_client", client_id).get("client")
        except ToolFailure:
            return None
        if not isinstance(client, dict) or client.get("client_id") != client_id:
            return None
        self.clients[client_id] = client
        return client

    def _authorization_error(self, scope: Scope, description: str, message: str) -> Response:
        """Keep OAuth JSON errors for clients and explain recovery in browsers."""
        headers = self._cors_headers() | {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"}
        if "text/html" not in Headers(scope=scope).get("accept", ""):
            return JSONResponse({"error": "invalid_request", "error_description": description},
                                status_code=400, headers=headers)
        page = f"""<!doctype html><html lang="ru"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>Подключение — AgentBox</title>
<style>body{{margin:0;min-height:100vh;display:grid;place-items:center;background:#0b0f19;color:#f1f5f9;font:16px 'Segoe UI',sans-serif}}
main{{margin:24px;padding:32px;max-width:500px;background:#111827;border:1px solid #334155;border-radius:16px}}
h1{{font-size:23px}}p,li{{line-height:1.6;color:#cbd5e1}}li{{margin-bottom:8px}}</style></head><body><main>
<h1>Нужно обновить подключение</h1><p>{html.escape(message)}</p>
<ol><li>Оставьте сервер AgentBox включённым и убедитесь, что HTTPS-туннель (ngrok / Cloudflare / Tailscale) запущен.</li>
<li>В настройках интеграции вашего MCP-клиента (Viktor, Notion — Tools &amp; Access, или ChatGPT) удалите или обновите прежнее подключение AgentBox.</li>
<li>Подключите URL с <code>/mcp</code> со страницы «Подключение» в AgentBox заново.</li>
<li>При авторизации введите Bearer-токен с той же страницы.</li></ol>
<p>Закройте эту вкладку и повторите подключение из клиента заново.</p></main></body></html>"""
        return HTMLResponse(page, status_code=400, headers=headers)

    def _cleanup_expired(self) -> None:
        """Remove authorization codes older than 10 minutes."""
        now = time.time()
        expired = [c for c, data in self.auth_codes.items() if now - data.get("created_at", 0) > 600]
        for c in expired:
            self.auth_codes.pop(c, None)

    def _get_base_url(self, scope: Scope) -> str:
        """Derive the public base URL from forwarded headers or host."""
        headers = Headers(scope=scope)
        host = headers.get("x-forwarded-host") or headers.get("host", "127.0.0.1:8765")
        scheme = headers.get("x-forwarded-proto") or scope.get("scheme", "http")
        return f"{scheme}://{host}"

    def _cors_headers(self) -> dict[str, str]:
        return {
            "Access-Control-Allow-Origin": "*",
            "Access-Control-Allow-Methods": "GET, POST, OPTIONS, HEAD",
            "Access-Control-Allow-Headers": "*",
        }

    async def handle_metadata(self, scope: Scope) -> Response:
        """RFC 8414 / OpenID Connect discovery metadata."""
        base_url = self._get_base_url(scope)
        metadata = {
            "issuer": base_url,
            "authorization_endpoint": f"{base_url}/oauth/authorize",
            "token_endpoint": f"{base_url}/oauth/token",
            "registration_endpoint": f"{base_url}/oauth/register",
            "userinfo_endpoint": f"{base_url}/oauth/userinfo",
            "response_types_supported": ["code"],
            "grant_types_supported": ["authorization_code", "refresh_token"],
            "code_challenge_methods_supported": ["S256"],
            "token_endpoint_auth_methods_supported": ["client_secret_post", "client_secret_basic", "none"],
            "scopes_supported": ["mcp", "openid", "profile"],
        }
        return JSONResponse(metadata, headers=self._cors_headers())

    async def handle_protected_resource(self, scope: Scope) -> Response:
        """RFC 9728 OAuth 2.0 Protected Resource Metadata."""
        base_url = self._get_base_url(scope)
        data = {
            "resource": base_url,
            "authorization_servers": [base_url],
            "scopes_supported": ["mcp", "openid", "profile"],
            "bearer_methods_supported": ["header"],
        }
        return JSONResponse(data, headers=self._cors_headers())

    async def handle_mcp_json(self, scope: Scope) -> Response:
        """MCP discovery metadata."""
        data = {
            "name": "AgentBox",
            "description": (
                "AgentBox Blender-only MCP Server"
                if self.access_mode == "blender"
                else "AgentBox Full System Autonomous Coding Agent MCP Server"
            ),
            "access_mode": self.access_mode,
            "version": "2.0.0",
            "endpoints": {
                "mcp": "/mcp",
                "sse": "/sse"
            },
            "authentication": {
                "type": "oauth2"
            }
        }
        return JSONResponse(data, headers=self._cors_headers())

    async def handle_register(self, body_bytes: bytes) -> Response:
        """RFC 7591 Dynamic Client Registration (DCR)."""
        data = {}
        if body_bytes:
            try:
                data = json.loads(body_bytes.decode("utf-8"))
            except Exception:
                pass

        client_id = f"mcp_client_{secrets.token_urlsafe(16)}"
        client_secret = f"mcp_sec_{secrets.token_urlsafe(24)}"
        redirect_uris = data.get("redirect_uris", [])
        client_name = data.get("client_name", "ChatGPT Client")
        auth_method = data.get("token_endpoint_auth_method", "none")
        if auth_method not in ("none", "client_secret_post", "client_secret_basic"):
            return JSONResponse({"error":"invalid_client_metadata"},status_code=400)
        if not isinstance(redirect_uris, list) or not redirect_uris or len(redirect_uris) > 20:
            return JSONResponse({"error": "invalid_redirect_uri"}, status_code=400)
        for uri in redirect_uris:
            parsed = urllib.parse.urlparse(str(uri))
            if parsed.fragment or not parsed.hostname or not (parsed.scheme == "https" or
                    parsed.scheme == "http" and parsed.hostname in ("localhost", "127.0.0.1", "::1")):
                return JSONResponse({"error": "invalid_redirect_uri"}, status_code=400)

        self.clients[client_id] = {
            "client_id": client_id,
            "client_secret": client_secret,
            "redirect_uris": redirect_uris,
            "client_name": client_name,
            "auth_method": auth_method,
        }
        self.store.put("oauth_client", {"client":self.clients[client_id]}, client_id)

        resp = {
            "client_id": client_id,
            "client_secret": client_secret,
            "client_name": client_name,
            "redirect_uris": redirect_uris,
            "token_endpoint_auth_method": auth_method,
            "grant_types": ["authorization_code", "refresh_token"],
            "response_types": ["code"],
        }
        headers = self._cors_headers()
        return JSONResponse(resp, status_code=201, headers=headers)

    async def handle_authorize(self, scope: Scope, form_data: dict[str, str] | None = None) -> Response:
        """OAuth 2.0 Authorization Endpoint (/oauth/authorize)."""
        method = scope.get("method", "GET")
        query_string = scope.get("query_string", b"").decode("utf-8")
        query_params = urllib.parse.parse_qs(query_string)

        params = form_data or {}
        client_id = params.get("client_id") or query_params.get("client_id", [""])[0]
        redirect_uri = params.get("redirect_uri") or query_params.get("redirect_uri", [""])[0]
        state = params.get("state") or query_params.get("state", [""])[0]
        code_challenge = params.get("code_challenge") or query_params.get("code_challenge", [""])[0]
        code_challenge_method = params.get("code_challenge_method") or query_params.get("code_challenge_method", ["S256"])[0]
        scope_req = params.get("scope") or query_params.get("scope", ["mcp"])[0]
        client = self._get_client(client_id)
        if not client:
            logger.warning("OAuth authorization rejected: client registration not found")
            return self._authorization_error(scope,
                "Client registration not found. Reconnect AgentBox in your MCP client.",
                "Старая регистрация клиента не найдена. Это бывает после обновления старой версии сервера или смены папки данных.")
        if redirect_uri not in client.get("redirect_uris", []):
            logger.warning("OAuth authorization rejected: redirect URI does not match registration")
            return self._authorization_error(scope,
                "Redirect URI does not match the registered client.",
                "Адрес возврата не совпадает с сохранённой регистрацией. Обновите подключение, чтобы клиент зарегистрировал правильный адрес.")
        if not code_challenge or code_challenge_method != "S256":
            return JSONResponse({"error": "invalid_request", "error_description": "S256 PKCE is required."}, status_code=400)

        # If POST or auto-approved parameter is set, perform authorization redirect
        if method == "POST":
            profile_id = self.resolve_identity(params.get('server_token', ''))
            if profile_id is None:
                return JSONResponse({"error": "access_denied", "error_description": "Введите токен из приложения AgentBox."}, status_code=403)
            self._cleanup_expired()
            auth_code = f"mcp_code_{secrets.token_urlsafe(24)}"
            self.auth_codes[auth_code] = {
                "client_id": client_id,
                "redirect_uri": redirect_uri,
                "code_challenge": code_challenge,
                "code_challenge_method": code_challenge_method,
                "scope": scope_req,
                "created_at": time.time(),
                "epoch": self.profile_epoch(profile_id),
                "profile_id": profile_id,
            }

            sep = "&" if "?" in redirect_uri else "?"
            target = f"{redirect_uri}{sep}code={urllib.parse.quote(auth_code)}"
            if state:
                target += f"&state={urllib.parse.quote(state)}"

            headers = self._cors_headers()
            headers["Location"] = target
            return Response(status_code=302, headers=headers)

        # Serve clean, modern dark-themed authorization page
        safe_redirect = html.escape(redirect_uri)
        safe_state = html.escape(state)
        safe_client_id = html.escape(client_id)
        safe_code_challenge = html.escape(code_challenge)
        safe_code_challenge_method = html.escape(code_challenge_method)
        if self.access_mode == "blender":
            mode_label = "Ограниченный доступ — только Blender"
            permissions_html = """
      <div class="perm-item"><span class="icon">🎨</span> Работа со сценой, объектами и материалами Blender</div>
      <div class="perm-item"><span class="icon">🐍</span> Python-код внутри Blender с правами его процесса</div>
      <div class="perm-item"><span class="icon">📷</span> Снимки сцены, контрольные точки и 3D-ассеты</div>"""
        else:
            mode_label = "Полный доступ — система, файлы и Blender"
            permissions_html = """
      <div class="perm-item"><span class="icon">⚡</span> Запуск команд в PowerShell терминале</div>
      <div class="perm-item"><span class="icon">📁</span> Чтение, запись и diff-редактирование файлов</div>
      <div class="perm-item"><span class="icon">🔍</span> Поиск по файлам и grep-поиск по коду</div>
      <div class="perm-item"><span class="icon">🖼</span> Просмотр изображений с диска</div>
      <div class="perm-item"><span class="icon">🎨</span> Все инструменты Blender</div>"""

        import runtime
        if runtime.base_config().agent_profiles:
            mode_label = 'Доступ определяется токеном выбранного профиля агента'
            permissions_html = '<div class="perm-item">Используйте токен из выбранного профиля на странице «Подключение». Настройки доступа, папка и история этого профиля применятся автоматически.</div>'
        html_content = f"""<!DOCTYPE html>
<html lang="ru">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>Подключение агента — AgentBox MCP</title>
  <style>
    * {{ box-sizing: border-box; margin: 0; padding: 0; }}
    body {{
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, "Helvetica Neue", Arial, sans-serif;
      background: #0b0f19;
      color: #f1f5f9;
      display: flex;
      align-items: center;
      justify-content: center;
      min-height: 100vh;
      padding: 20px;
    }}
    .card {{
      background: #111827;
      border: 1px solid #1f2937;
      border-radius: 16px;
      padding: 36px 32px;
      max-width: 480px;
      width: 100%;
      box-shadow: 0 20px 40px -15px rgba(0, 0, 0, 0.7);
    }}
    .badge {{
      display: inline-block;
      background: rgba(16, 185, 129, 0.15);
      color: #10b981;
      font-size: 12px;
      font-weight: 600;
      padding: 4px 10px;
      border-radius: 9999px;
      margin-bottom: 16px;
      border: 1px solid rgba(16, 185, 129, 0.3);
    }}
    h1 {{
      font-size: 22px;
      font-weight: 700;
      color: #f8fafc;
      margin-bottom: 12px;
      line-height: 1.3;
    }}
    p {{
      font-size: 14px;
      color: #94a3b8;
      line-height: 1.6;
      margin-bottom: 20px;
    }}
    .permissions {{
      background: #0f172a;
      border: 1px solid #1e293b;
      border-radius: 10px;
      padding: 16px;
      margin-bottom: 24px;
      font-size: 13px;
    }}
    .perm-item {{
      display: flex;
      align-items: center;
      margin-bottom: 8px;
      color: #cbd5e1;
    }}
    .perm-item:last-child {{ margin-bottom: 0; }}
    .icon {{ margin-right: 10px; font-size: 16px; }}
    .token-info {{
      font-size: 12px;
      color: #64748b;
      margin-bottom: 24px;
      font-family: monospace;
    }}
    .btn {{
      display: block;
      width: 100%;
      background: #10a37f;
      color: #ffffff;
      border: none;
      padding: 14px 20px;
      border-radius: 10px;
      font-size: 15px;
      font-weight: 600;
      cursor: pointer;
      text-align: center;
      text-decoration: none;
      transition: background 0.2s, transform 0.1s;
    }}
    .btn:hover {{ background: #0d8c6d; }}
    .btn:active {{ transform: scale(0.99); }}
  </style>
</head>
<body>
  <div class="card">
    <div class="badge">AgentBox MCP Server</div>
    <h1>Подключение агента</h1>
    <p>Клиент запрашивает доступ к инструментам AgentBox. Введите токен со страницы «Подключение» в приложении.</p>
    <p>{mode_label}</p>

    <div class="permissions">
      {permissions_html}
    </div>


    <form method="POST">
      <input type="hidden" name="client_id" value="{safe_client_id}">
      <input type="hidden" name="redirect_uri" value="{safe_redirect}">
      <input type="hidden" name="state" value="{safe_state}">
      <input type="hidden" name="code_challenge" value="{safe_code_challenge}">
      <input type="hidden" name="code_challenge_method" value="{safe_code_challenge_method}">
      <input type="hidden" name="scope" value="{html.escape(scope_req)}">
      <input type="password" name="server_token" required autocomplete="off" placeholder="Токен AgentBox" style="width:100%;padding:14px;background:#0b0f19;color:white;border:1px solid #334155;border-radius:10px;margin-bottom:16px">
      <button type="submit" class="btn">Разрешить подключение</button>
    </form>
  </div>
</body>
</html>"""
        return HTMLResponse(html_content, status_code=200,
                            headers=self._cors_headers() | {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"})

    async def handle_token(self, scope: Scope, body_bytes: bytes) -> Response:
        """OAuth 2.0 Token Endpoint (/oauth/token)."""
        self._cleanup_expired()

        params: dict[str, str] = {}
        body_str = body_bytes.decode("utf-8", errors="replace") if body_bytes else ""

        if body_str.strip().startswith("{"):
            try:
                raw_json = json.loads(body_str)
                params = {k: str(v) for k, v in raw_json.items()}
            except Exception:
                pass
        else:
            raw_form = urllib.parse.parse_qs(body_str)
            params = {k: v[0] for k, v in raw_form.items() if v}

        grant_type = params.get("grant_type", "authorization_code")
        basic = Headers(scope=scope).get("authorization", "")
        if basic.lower().startswith("basic "):
            try:
                client_id, client_secret = base64.b64decode(basic[6:]).decode().split(":",1)
                params["client_id"] = urllib.parse.unquote(client_id)
                params["client_secret"] = urllib.parse.unquote(client_secret)
            except Exception:
                return JSONResponse({"error":"invalid_client"},status_code=401)
        client = self._get_client(params.get("client_id", ""))
        if grant_type in ("authorization_code", "refresh_token") and client and client.get("auth_method", "none") != "none":
            if not hmac.compare_digest(params.get("client_secret", "").encode(),client["client_secret"].encode()):
                return JSONResponse({"error":"invalid_client"},status_code=401)
        code = params.get("code", "")
        code_verifier = params.get("code_verifier", "")

        cors = self._cors_headers()

        # 1. Authorization Code Grant
        if grant_type == "authorization_code":
            if not code or code not in self.auth_codes:
                return JSONResponse(
                    {"error": "invalid_grant", "error_description": "Authorization code invalid or expired."},
                    status_code=400,
                    headers=cors,
                )

            code_data = self.auth_codes.pop(code)
            profile_id = code_data.get('profile_id', 'default')
            if code_data.get("epoch") != self.profile_epoch(profile_id):
                return JSONResponse({"error":"invalid_grant"},status_code=400,headers=cors)
            if params.get("client_id") != code_data["client_id"] or params.get("redirect_uri") != code_data["redirect_uri"]:
                return JSONResponse({"error": "invalid_grant"}, status_code=400, headers=cors)

            # PKCE verification
            challenge = code_data.get("code_challenge")
            method = code_data.get("code_challenge_method", "S256")
            if challenge and not code_verifier:
                return JSONResponse({"error": "invalid_grant", "error_description": "PKCE verifier required."}, status_code=400, headers=cors)
            if challenge and code_verifier:
                if not re.fullmatch(r"[A-Za-z0-9._~-]{43,128}",code_verifier):
                    return JSONResponse({"error":"invalid_grant"},status_code=400,headers=cors)
                if method.upper() == "S256":
                    hashed = hashlib.sha256(code_verifier.encode("ascii")).digest()
                    computed = base64.urlsafe_b64encode(hashed).decode("ascii").rstrip("=")
                    if not hmac.compare_digest(computed, challenge.rstrip("=")):
                        return JSONResponse(
                            {"error": "invalid_grant", "error_description": "PKCE verification failed."},
                            status_code=400,
                            headers=cors,
                        )
                elif method.lower() == "plain":
                    if not hmac.compare_digest(code_verifier, challenge):
                        return JSONResponse(
                            {"error": "invalid_grant", "error_description": "PKCE verification failed."},
                            status_code=400,
                            headers=cors,
                        )

            refresh_token = f"mcp_refresh_{secrets.token_urlsafe(24)}"
            self.refresh_tokens[refresh_token] = {
                "created_at": time.time(),
                "client_id": code_data.get("client_id", ""),
                "epoch": self.profile_epoch(profile_id),
                "profile_id": profile_id,
            }
            self.store.put("oauth_refresh", {"refresh":self.refresh_tokens[refresh_token]}, refresh_token)

            resp = {
                "access_token": self.profile_token(profile_id),
                "token_type": "Bearer",
                "expires_in": 31536000,
                "refresh_token": refresh_token,
                "scope": code_data.get("scope", "mcp"),
            }
            return JSONResponse(resp, status_code=200, headers=cors)

        # 2. Refresh Token Grant
        elif grant_type == "refresh_token":
            ref_tok = params.get("refresh_token", "")
            if not ref_tok or ref_tok not in self.refresh_tokens:
                return JSONResponse(
                    {"error": "invalid_grant", "error_description": "Refresh token invalid."},
                    status_code=400,
                    headers=cors,
                )
            original = self.refresh_tokens[ref_tok]
            profile_id = original.get('profile_id', 'default')
            if original.get('epoch') != self.profile_epoch(profile_id):
                return JSONResponse({'error': 'invalid_grant'}, status_code=400, headers=cors)
            if params.get("client_id") != original.get("client_id"):
                return JSONResponse({"error": "invalid_grant"}, status_code=400, headers=cors)

            new_refresh = f"mcp_refresh_{secrets.token_urlsafe(24)}"
            self.refresh_tokens.pop(ref_tok, None)
            self.refresh_tokens[new_refresh] = {"created_at": time.time(), "client_id": original["client_id"],
                "epoch":self.profile_epoch(profile_id), 'profile_id': profile_id}
            self.store.delete("oauth_refresh", ref_tok)
            self.store.put("oauth_refresh", {"refresh":self.refresh_tokens[new_refresh]}, new_refresh)

            resp = {
                "access_token": self.profile_token(profile_id),
                "token_type": "Bearer",
                "expires_in": 31536000,
                "refresh_token": new_refresh,
                "scope": "mcp",
            }
            return JSONResponse(resp, status_code=200, headers=cors)

        # 3. Client Credentials Grant
        elif grant_type == "client_credentials":
            return JSONResponse({"error": "unsupported_grant_type"}, status_code=400, headers=cors)

        return JSONResponse(
            {"error": "unsupported_grant_type", "error_description": f"Unsupported grant_type: {grant_type}"},
            status_code=400,
            headers=cors,
        )

    async def handle_userinfo(self, profile_id='default') -> Response:
        """OIDC UserInfo endpoint."""
        resp = {
            "sub": "agentbox_owner",
            "name": "AgentBox Owner",
            "email": "owner@agentbox.local",
            "preferred_username": "agentbox_owner",
        }
        if profile_id != 'default':
            import runtime
            profile = next(p for p in runtime.base_config().agent_profiles if p['id'] == profile_id)
            resp = {'sub': 'agentbox_' + profile_id, 'name': profile['name'], 'preferred_username': profile_id}
        return JSONResponse(resp, headers=self._cors_headers())

    async def handle_revoke(self) -> Response:
        """Token Revocation endpoint."""
        return JSONResponse({"status": "revoked"}, headers=self._cors_headers())
