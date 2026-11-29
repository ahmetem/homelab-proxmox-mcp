"""Optional streamable-HTTP transport (stdio stays the default).

Why: some MCP clients (an OpenClaw gateway, Open WebUI) reach their servers by URL, not by starting a process. Set

    PROXMOX_MCP_TRANSPORT=http
    PROXMOX_MCP_HTTP_HOST=<one IP address of this machine>       required; "0.0.0.0", "::" and "*" are refused
    PROXMOX_MCP_HTTP_PORT=8765                                    default
    PROXMOX_MCP_HTTP_KEY_FILE=<path to a file holding the key>    mode 0600 or tighter; or PROXMOX_MCP_HTTP_KEY=<key> (visible in the process environment)
    PROXMOX_MCP_HTTP_ALLOWED_HOSTS=name:port,...                  extra Host header values accepted besides <host>:<port>

and the server answers at http://<host>:<port>/mcp. Every request must carry `Authorization: Bearer <key>` (checked in constant time; the key is at least 32
characters; there is no unauthenticated path). The Host header must be one the operator named, so a page in a browser on the same network cannot reach it by
DNS rebinding. There is no TLS here: bind to an address on a network that only the client can reach, or put a TLS terminator in front.
The tools are the same ones PROXMOX_MCP_TOOLSETS chose; a server on a network anyone else can reach should register only `read`.
"""
from __future__ import annotations

import hmac
import inspect
import ipaddress
import os
import stat
import sys
from dataclasses import dataclass, field
from typing import Mapping, Optional

MIN_KEY_LEN = 32
WILDCARDS = {"", "0.0.0.0", "::", "*", "0", "[::]"}


class HttpConfigError(ValueError):
    pass


@dataclass(frozen=True)
class HttpSettings:
    host: str
    port: int
    key: str = field(repr=False)                     # never printed
    allowed_hosts: frozenset[str] = frozenset()


def transport_name(environ: Optional[Mapping[str, str]] = None) -> str:
    """'stdio' (default) or 'http'; anything else is an error."""
    env = os.environ if environ is None else environ
    raw = (env.get("PROXMOX_MCP_TRANSPORT") or "stdio").strip().lower()
    if raw in {"stdio", ""}:
        return "stdio"
    if raw in {"http", "streamable-http"}:
        return "http"
    raise HttpConfigError(f"PROXMOX_MCP_TRANSPORT must be stdio or http, not {raw!r}")


def _read_key(env: Mapping[str, str]) -> str:
    path = (env.get("PROXMOX_MCP_HTTP_KEY_FILE") or "").strip()
    if path:
        path = os.path.expanduser(path)
        try:
            mode = os.stat(path).st_mode
        except OSError as exc:
            raise HttpConfigError(f"cannot read PROXMOX_MCP_HTTP_KEY_FILE: {exc.strerror}")
        if mode & (stat.S_IRWXG | stat.S_IRWXO):
            raise HttpConfigError(f"refusing {path}: mode {stat.S_IMODE(mode):o} lets others read it (chmod 600)")
        with open(path, encoding="utf-8") as fh:
            key = fh.read().strip()
    else:
        key = (env.get("PROXMOX_MCP_HTTP_KEY") or "").strip()
    if len(key) < MIN_KEY_LEN:
        raise HttpConfigError(f"the HTTP key is missing or shorter than {MIN_KEY_LEN} characters (try: openssl rand -hex 32)")
    return key


def load_settings(environ: Optional[Mapping[str, str]] = None) -> HttpSettings:
    env = os.environ if environ is None else environ
    host = (env.get("PROXMOX_MCP_HTTP_HOST") or "").strip()
    if host.lower() in WILDCARDS:
        raise HttpConfigError("PROXMOX_MCP_HTTP_HOST must be one specific address of this machine, not a wildcard or empty")
    if host.lower() != "localhost":
        try:
            ipaddress.ip_address(host)
        except ValueError:
            raise HttpConfigError("PROXMOX_MCP_HTTP_HOST must be an IP address (or localhost)")
    try:
        port = int(env.get("PROXMOX_MCP_HTTP_PORT") or 8765)
    except ValueError:
        raise HttpConfigError("PROXMOX_MCP_HTTP_PORT must be a number")
    if not 1 <= port <= 65535:
        raise HttpConfigError("PROXMOX_MCP_HTTP_PORT must be 1-65535")
    extra = {h.strip().lower() for h in (env.get("PROXMOX_MCP_HTTP_ALLOWED_HOSTS") or "").split(",") if h.strip()}
    shown = f"[{host}]" if ":" in host else host
    return HttpSettings(host=host, port=port, key=_read_key(env), allowed_hosts=frozenset(extra | {f"{shown}:{port}".lower()}))


class BearerAuth:
    """Pure ASGI wrapper: Host check, then bearer key, then the wrapped app. Lifespan events pass straight through; websockets are refused."""

    def __init__(self, app, settings: HttpSettings):
        self.app, self._key, self._hosts = app, settings.key.encode(), settings.allowed_hosts

    async def __call__(self, scope, receive, send):
        kind = scope["type"]
        if kind == "lifespan":
            return await self.app(scope, receive, send)
        if kind != "http":
            return await self._deny(scope, receive, send, 403, b"forbidden")
        headers = {k.lower(): v for k, v in scope.get("headers", [])}
        if headers.get(b"host", b"").decode("latin-1").lower() not in self._hosts:
            return await self._deny(scope, receive, send, 421, b"misdirected request")
        auth = headers.get(b"authorization", b"")
        scheme, _, token = auth.partition(b" ")
        ok = scheme.lower() == b"bearer" and hmac.compare_digest(token.strip(), self._key)
        if not ok:
            return await self._deny(scope, receive, send, 401, b"unauthorized", {b"www-authenticate": b"Bearer"})
        return await self.app(scope, receive, send)

    @staticmethod
    async def _deny(scope, receive, send, status, body, extra=None):
        if scope["type"] != "http":
            await send({"type": "websocket.close", "code": 1008})
            return
        hdrs = [(b"content-type", b"text/plain"), (b"content-length", str(len(body)).encode())] + list((extra or {}).items())
        await send({"type": "http.response.start", "status": status, "headers": hdrs})
        await send({"type": "http.response.body", "body": body})


def build_app(server, settings: HttpSettings):
    """SDK 2.x takes host and limits as arguments; SDK 1.x reads host and port from server.settings. Both are handled; the limits below are small on purpose."""
    params = inspect.signature(server.streamable_http_app).parameters
    kwargs = {}
    if "host" in params:
        kwargs["host"] = settings.host
    elif hasattr(server, "settings") and hasattr(server.settings, "host"):
        server.settings.host, server.settings.port = settings.host, settings.port
    if "max_sessions" in params:
        kwargs["max_sessions"] = 64                    # the default is 10,000; this server has one operator and a handful of clients
    if "max_request_body_size" in params:
        kwargs["max_request_body_size"] = 1_048_576    # tool calls are small; the default is 4 MiB
    return BearerAuth(server.streamable_http_app(**kwargs), settings)


def serve(server, settings: HttpSettings) -> None:  # pragma: no cover - exercised by the integration test through uvicorn directly
    import uvicorn
    print(f"proxmox_mcp: streamable HTTP on {settings.host}:{settings.port}/mcp (bearer key required)", file=sys.stderr)
    uvicorn.run(build_app(server, settings), host=settings.host, port=settings.port, log_level="warning", access_log=False, server_header=False)
