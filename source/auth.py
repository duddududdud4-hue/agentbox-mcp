"""
Authentication & Network Middleware for the MCP Agent Server.
Enforces Bearer token authentication, handles CORS preflight,
logs all requests to server.log, prevents 307 redirects on /messages,
and formats absolute endpoint URLs with proxy buffer bursting.
"""

import hmac
import asyncio
import os
import secrets
import time
import logging
import urllib.parse
from starlette.datastructures import Headers, MutableHeaders
from starlette.responses import JSONResponse, Response
from starlette.types import ASGIApp, Receive, Scope, Send

from oauth import OAuthManager
from agent_profiles import use_profile, profiles

LOG_FILE = "server.log"


def log_msg(msg: str) -> None:
    """Log formatted message to both console and server.log file."""
    logging.getLogger("agentbox.http").info(msg)


def _client_label(scope: Scope) -> str:
    agent = Headers(scope=scope).get("user-agent", "")
    return f" ua={agent[:60]!r}" if agent else ""


def _error_reason(body: bytes) -> str:
    """Only the OAuth/JSON-RPC error code and description: these bodies never carry tokens."""
    import json
    try:
        data = json.loads(body.decode("utf-8", errors="replace"))
    except ValueError:
        return ""
    if not isinstance(data, dict):
        return ""
    error = data.get("error")
    if isinstance(error, dict):
        return f" error={str(error.get('message', ''))[:200]!r}"
    if error:
        return f" error={str(error)[:60]!r} {str(data.get('error_description', ''))[:160]!r}"
    return ""


async def _respond(response: Response, label: str, method: str, path: str, scope: Scope, receive: Receive, send: Send) -> None:
    reason = _error_reason(response.body) if response.status_code >= 400 and getattr(response, "body", None) else ""
    log_msg(f"{method} {path} -> {response.status_code} ({label}){reason}{_client_label(scope)}")
    await response(scope, receive, send)


def _rpc_summary(body: bytes) -> str:
    """JSON-RPC methods of an MCP POST, with the client name and protocol for initialize."""
    import json
    try:
        data = json.loads(body.decode("utf-8", errors="replace"))
    except ValueError:
        return " rpc=<not json>"
    items = data if isinstance(data, list) else [data]
    parts = []
    for item in items[:10]:
        if not isinstance(item, dict):
            continue
        name = str(item.get("method") or ("<response>" if "result" in item or "error" in item else "<none>"))
        if name == "initialize" and isinstance(item.get("params"), dict):
            params = item["params"]
            client = params.get("clientInfo") if isinstance(params.get("clientInfo"), dict) else {}
            name += f"[{params.get('protocolVersion')} {client.get('name', '')}]"
        parts.append(name[:80])
    return " rpc=" + ",".join(parts)


_TOKEN_HEADERS = (
    "x-api-key",
    "api-key",
    "x-auth-token",
    "x-access-token",
    "x-mcp-token",
    "x-token",
    "token",
)


def _strip_auth_scheme(value: str) -> str:
    value = value.strip()
    lower = value.lower()
    for prefix in ("bearer ", "token ", "apikey ", "api-key "):
        if lower.startswith(prefix):
            return value[len(prefix):].strip()
    return value


def _extract_token(headers: Headers, query_params: dict[str, list[str]]) -> str | None:
    """Extract an AgentBox token from Authorization, API-key headers, or query params."""
    auth_header = headers.get("authorization", "").strip()
    if auth_header and not auth_header.lower().startswith("basic "):
        token = _strip_auth_scheme(auth_header)
        if token:
            return token

    for name in _TOKEN_HEADERS:
        raw = headers.get(name, "").strip()
        if raw:
            token = _strip_auth_scheme(raw)
            if token:
                return token

    for key in ("token", "api_key", "auth"):
        values = query_params.get(key)
        if values and values[0].strip():
            return values[0].strip()

    return None


class BearerAuthMiddleware:
    """
    ASGI Middleware that validates Bearer tokens, manages OAuth 2.0 endpoints for ChatGPT,
    and handles Cloudflare SSE buffering.
    Supports:
      1. RFC 8414 & RFC 7591 OAuth 2.0 Server for ChatGPT & OpenAI Apps
      2. 'Authorization: Bearer <token>', bare 'Authorization: <token>', and 'X-API-Key: <token>' HTTP Headers
      3. '?token=<token>' or '?api_key=<token>' Query Parameter
      4. Active session tracking for /messages?session_id=... calls
      5. Absolute URL endpoint resolution for MCP clients
      6. CORS preflight (OPTIONS) bypass
      7. Detailed logging to server.log
    """

    def __init__(
        self, app: ASGIApp, token: str, allow_anonymous: bool = False, access_mode: str = "full",
        control_token: str = ""
    ):
        self.app = app
        self.token = token.strip()
        self.allow_anonymous = allow_anonymous
        self.access_mode = access_mode
        self.control_token = control_token
        self.authenticated_sessions: dict[str, tuple[str, float]] = {}
        self.oauth = OAuthManager(self.token, access_mode=access_mode)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] not in ("http", "websocket"):
            await self.app(scope, receive, send)
            return

        method = scope.get("method", "GET")
        path = scope.get("path", "")

        if path.startswith("/media/"):
            from media_tools import media_response
            import runtime
            response = None
            for profile in profiles(runtime.base_config()):
                if not profile.get('enabled', True):
                    continue
                with use_profile(profile['id']):
                    candidate = await asyncio.to_thread(media_response, scope, profile['token'])
                if candidate.status_code != 403:
                    response = candidate
                    break
            response = response or candidate
            await response(scope, receive, send)
            return

        # Desktop-app control always has separate authentication, including --no-auth.
        if path.startswith("/admin/"):
            supplied = Headers(scope=scope).get("authorization", "")
            if not self.control_token or not hmac.compare_digest(supplied, "Bearer " + self.control_token):
                await JSONResponse({"error": "Private app control API"}, status_code=401)(scope, receive, send)
                return
            await self.app(scope, receive, send)
            return

        # 1. Handle CORS preflight (OPTIONS)
        if method == "OPTIONS":
            log_msg(f"OPTIONS {path} -> 200 OK (CORS preflight)")
            response = Response(
                status_code=200,
                headers={
                    "Access-Control-Allow-Origin": "*",
                    "Access-Control-Allow-Methods": "GET, POST, DELETE, OPTIONS, HEAD",
                    "Access-Control-Allow-Headers": "*",
                    "Access-Control-Max-Age": "86400",
                }
            )
            await response(scope, receive, send)
            return

        # 2. Allow unauthenticated health check endpoint
        if path == "/health":
            response = JSONResponse({
                "status": "ok",
                "auth_required": not self.allow_anonymous,
                "access_mode": self.access_mode,
                "service": "MCP AgentBox"
            })
            await response(scope, receive, send)
            return

        # 2.1. OAuth 2.0 Discovery & Endpoints for ChatGPT / OIDC
        if "oauth-authorization-server" in path or "openid-configuration" in path:
            resp = await self.oauth.handle_metadata(scope)
            await _respond(resp, "OAuth Metadata", method, path, scope, receive, send)
            return

        if "oauth-protected-resource" in path:
            resp = await self.oauth.handle_protected_resource(scope)
            await _respond(resp, "OAuth Protected Resource Metadata", method, path, scope, receive, send)
            return

        if path == "/favicon.ico":
            response = Response(status_code=204, headers=self.oauth._cors_headers())
            await response(scope, receive, send)
            return

        if "mcp.json" in path:
            resp = await self.oauth.handle_mcp_json(scope)
            await _respond(resp, "MCP Metadata", method, path, scope, receive, send)
            return

        norm_path = path.rstrip("/")
        if norm_path.endswith("/oauth/register") or norm_path.endswith("/register"):
            body_parts = []
            while True:
                msg = await receive()
                if msg["type"] == "http.request":
                    body_parts.append(msg.get("body", b""))
                    if not msg.get("more_body", False):
                        break
            body_bytes = b"".join(body_parts)
            resp = await self.oauth.handle_register(body_bytes)
            await _respond(resp, "OAuth Client Registration", method, path, scope, receive, send)
            return

        if norm_path.endswith("/oauth/authorize") or norm_path.endswith("/authorize"):
            form_data = None
            if method == "POST":
                body_parts = []
                while True:
                    msg = await receive()
                    if msg["type"] == "http.request":
                        body_parts.append(msg.get("body", b""))
                        if not msg.get("more_body", False):
                            break
                body_bytes = b"".join(body_parts)
                form_data = {k: v[0] for k, v in urllib.parse.parse_qs(body_bytes.decode("utf-8", errors="ignore")).items() if v}
            resp = await self.oauth.handle_authorize(scope, form_data)
            await _respond(resp, "OAuth Authorize", method, path, scope, receive, send)
            return

        if norm_path.endswith("/oauth/token") or norm_path.endswith("/token"):
            body_parts = []
            while True:
                msg = await receive()
                if msg["type"] == "http.request":
                    body_parts.append(msg.get("body", b""))
                    if not msg.get("more_body", False):
                        break
            body_bytes = b"".join(body_parts)
            resp = await self.oauth.handle_token(scope, body_bytes)
            # Parameter names only (values are secrets): shows a client that omits redirect_uri or client_id.
            fields = sorted(urllib.parse.parse_qs(body_bytes.decode("utf-8", errors="ignore")))
            if body_bytes.strip().startswith(b"{"):
                try:
                    import json
                    fields = sorted(json.loads(body_bytes))
                except ValueError:
                    pass
            basic = " +basic" if Headers(scope=scope).get("authorization", "").lower().startswith("basic ") else ""
            await _respond(resp, f"OAuth Token Exchange fields={','.join(fields)}{basic}", method, path, scope, receive, send)
            return

        if norm_path.endswith("/oauth/userinfo") or norm_path.endswith("/userinfo"):
            supplied = Headers(scope=scope).get('authorization', '')
            profile_id = self.oauth.resolve_identity(supplied[7:].strip()) if supplied.lower().startswith('bearer ') else None
            resp = await self.oauth.handle_userinfo(profile_id) if profile_id is not None else JSONResponse({'error': 'invalid_token'}, status_code=401)
            await resp(scope, receive, send)
            return

        if norm_path.endswith("/oauth/revoke") or norm_path.endswith("/revoke"):
            resp = await self.oauth.handle_revoke()
            await resp(scope, receive, send)
            return

        # 3. Transparently rewrite paths:
        # GET / -> /sse, POST / -> /mcp
        if path in ("/", ""):
            if method == "GET":
                scope["path"] = "/sse"
                path = "/sse"
            elif method == "POST":
                scope["path"] = "/mcp"
                path = "/mcp"
        elif path.rstrip("/") == "/sse" and method == "POST":
            # ChatGPT and Streamable HTTP clients send JSON-RPC POST to the configured server URL (/sse).
            # Transparently forward POST /sse directly to /mcp so initialize and tools/list succeed.
            scope["path"] = "/mcp"
            path = "/mcp"
        elif path == "/sse/" and method in ("GET", "HEAD"):
            scope["path"] = "/sse"
            path = "/sse"
        elif path == "/mcp/":
            scope["path"] = "/mcp"
            path = "/mcp"

        # 3.1 Normalize Accept header for /mcp so FastMCP never returns 406 Not Acceptable
        if path == "/mcp":
            raw_headers = list(scope.get("headers", []))
            new_headers = []
            has_accept = False
            for k, v in raw_headers:
                if k.lower() == b"accept":
                    has_accept = True
                    val = v.decode("utf-8", errors="ignore")
                    parts = [p.strip() for p in val.split(",") if p.strip()]
                    if not any("application/json" in p for p in parts):
                        parts.insert(0, "application/json")
                    if not any("text/event-stream" in p for p in parts):
                        parts.append("text/event-stream")
                    new_headers.append((k, ", ".join(parts).encode("utf-8")))
                else:
                    new_headers.append((k, v))
            if not has_accept:
                new_headers.append((b"accept", b"application/json, text/event-stream"))
            scope["headers"] = new_headers

        # 4. Prevent 307 Redirect on POST /messages without trailing slash
        if path == "/messages":
            scope["path"] = "/messages/"
            path = "/messages/"

        # Parse query parameters
        query_string = scope.get("query_string", b"").decode("utf-8")
        query_params = urllib.parse.parse_qs(query_string)

        # Check Authorization, API-key headers, and query parameter fallbacks
        headers = Headers(scope=scope)
        provided_token = _extract_token(headers, query_params)

        session_id = query_params.get("session_id", [None])[0] or query_params.get("sessionId", [None])[0]

        is_authenticated = False
        profile_id = 'default'

        if self.allow_anonymous or not self.token:
            is_authenticated = True
        elif provided_token:
            profile_id = self.oauth.resolve_identity(provided_token)
            is_authenticated = profile_id is not None

        # Check session tracking (if authenticated earlier via /sse)
        if not provided_token and session_id and session_id in self.authenticated_sessions:
            saved_profile, timestamp = self.authenticated_sessions[session_id]
            if time.monotonic() - timestamp < 3600 and self.oauth.profile_token(saved_profile):
                profile_id, is_authenticated = saved_profile, True

        client_ip = scope.get("client", ["unknown"])[0] if scope.get("client") else "unknown"

        if not is_authenticated:
            log_msg(f"{method} {path} from {client_ip} -> REJECTED (401 Unauthorized){_client_label(scope)}")
            base_url = self.oauth._get_base_url(scope)
            response = JSONResponse(
                {
                    "error": "Unauthorized: Missing or invalid Bearer token.",
                    "hint": "Pass 'Authorization: Bearer <TOKEN>' or 'X-API-Key: <TOKEN>' header, or append '?token=<TOKEN>' to URL."
                },
                status_code=401,
                headers={
                    "WWW-Authenticate": f'Bearer resource_metadata="{base_url}/.well-known/oauth-protected-resource"',
                    "Access-Control-Allow-Origin": "*",
                    "Access-Control-Allow-Headers": "*",
                }
            )
            await response(scope, receive, send)
            return

        # For MCP POSTs the JSON-RPC method is logged: a failing step (initialize, tools/list…) is then visible.
        # The body is read once here and handed to the app unchanged.
        details = _client_label(scope)
        if headers.get("mcp-protocol-version"):
            details += f" proto={headers.get('mcp-protocol-version')[:20]}"
        if path == "/mcp" and method == "POST":
            chunks = []
            while True:
                message = await receive()
                if message["type"] != "http.request":
                    break
                chunks.append(message.get("body", b""))
                if not message.get("more_body", False):
                    break
            buffered = b"".join(chunks)
            details = _rpc_summary(buffered) + details
            original_receive, replayed = receive, False

            async def receive():
                nonlocal replayed
                if not replayed:
                    replayed = True
                    return {"type": "http.request", "body": buffered, "more_body": False}
                return await original_receive()

        log_msg(f"{method} {path} from {client_ip} -> ACCEPTED (Authorized){details}")

        # 5. Extract host for absolute URL rewriting
        host = headers.get("x-forwarded-host") or headers.get("host", "")
        scheme = headers.get("x-forwarded-proto") or scope.get("scheme", "http")

        is_legacy_sse = path == "/sse" or path.startswith("/sse/")
        is_sse_response = False
        began = time.monotonic()
        response_status = None
        completed = False
        error_body = bytearray()

        async def custom_send(message: dict) -> None:
            nonlocal is_sse_response, response_status, completed
            if message["type"] == "http.response.start":
                response_status = message["status"]
                m_headers = MutableHeaders(raw=message["headers"])
                m_headers["Access-Control-Allow-Origin"] = "*"
                m_headers["Access-Control-Allow-Headers"] = "*"

                content_type = m_headers.get("content-type", "")
                if "text/event-stream" in content_type:
                    is_sse_response = True
                    m_headers["Cache-Control"] = "no-cache, no-transform, no-store"
                    m_headers["X-Accel-Buffering"] = "no"

                message["headers"] = m_headers.raw
                await send(message)
                return

            if message["type"] == "http.response.body":
                body = message.get("body", b"")

                # If this is the initial endpoint event from legacy SSE, rewrite to absolute URL if possible
                if is_legacy_sse and is_sse_response and b"event: endpoint" in body and host:
                    import re
                    found = re.search(rb'session_id=([a-zA-Z0-9_-]+)', body)
                    if found:
                        self.authenticated_sessions[found[1].decode()] = (profile_id, time.monotonic())
                        if len(self.authenticated_sessions) > 512:
                            self.authenticated_sessions.pop(next(iter(self.authenticated_sessions)))
                    old_path = b"data: /messages/"
                    new_url = f"data: {scheme}://{host}/messages/".encode("utf-8")
                    body = body.replace(old_path, new_url)

                message["body"] = body
                if response_status and response_status >= 400 and len(error_body) < 2000:
                    error_body.extend(body[:2000])
                await send(message)
                if not message.get("more_body", False):
                    completed = True
                    reason = _error_reason(bytes(error_body)) if error_body else ""
                    log_msg(f"{method} {path} -> HTTP {response_status}; duration={time.monotonic()-began:.3f}s{reason}")
                return

            await send(message)

        try:
            scope['agentbox_profile'] = profile_id
            with use_profile(profile_id):
                await self.app(scope, receive, custom_send)
        except asyncio.CancelledError:
            if not completed:
                log_msg(f"{method} {path} -> connection closed before response completed; duration={time.monotonic()-began:.3f}s")
            raise


def get_or_create_token(env_path: str = ".env") -> str:
    """
    Retrieves the MCP_BEARER_TOKEN from environment variables or .env file.
    If none exists, securely generates a new 32-character token and saves it.
    """
    token = os.environ.get("MCP_BEARER_TOKEN", "").strip()
    if token:
        return token

    if os.path.exists(env_path):
        try:
            with open(env_path, "r", encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if line.startswith("MCP_BEARER_TOKEN="):
                        token = line.split("=", 1)[1].strip().strip('"').strip("'")
                        if token:
                            return token
        except Exception:
            pass

    new_token = f"mcp_sec_{secrets.token_urlsafe(24)}"
    try:
        with open(env_path, "a", encoding="utf-8") as f:
            f.write(f"\nMCP_BEARER_TOKEN={new_token}\n")
    except Exception:
        pass

    return new_token
