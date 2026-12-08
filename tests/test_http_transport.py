"""The optional streamable-HTTP transport: strict configuration, a bearer key on every request, and a real round trip through uvicorn."""
from __future__ import annotations

import asyncio
import json
import os
import socket
import stat
import sys
import tempfile
import threading
import time

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from proxmox_mcp import http_transport as H  # noqa: E402

KEY = "k" * 40
BASE = {"PROXMOX_MCP_TRANSPORT": "http", "PROXMOX_MCP_HTTP_HOST": "127.0.0.1", "PROXMOX_MCP_HTTP_PORT": "18765", "PROXMOX_MCP_HTTP_KEY": KEY}


def env(**over):
    e = dict(BASE); e.update(over)
    return {k: v for k, v in e.items() if v is not None}


# ---- configuration ------------------------------------------------------------------------------------------------------------
def test_stdio_is_the_default_and_other_names_are_errors():
    assert H.transport_name({}) == "stdio" and H.transport_name({"PROXMOX_MCP_TRANSPORT": "STDIO"}) == "stdio"
    assert H.transport_name({"PROXMOX_MCP_TRANSPORT": "http"}) == H.transport_name({"PROXMOX_MCP_TRANSPORT": "streamable-http"}) == "http"
    with pytest.raises(H.HttpConfigError):
        H.transport_name({"PROXMOX_MCP_TRANSPORT": "sse"})


@pytest.mark.parametrize("host", ["", "0.0.0.0", "::", "*", "[::]", "0", "example.org", "10.5.71.30.5"])
def test_a_wildcard_or_a_name_is_refused_as_the_bind_address(host):
    with pytest.raises(H.HttpConfigError):
        H.load_settings(env(PROXMOX_MCP_HTTP_HOST=host))


def test_good_settings_and_the_allowed_host_values():
    s = H.load_settings(env(PROXMOX_MCP_HTTP_ALLOWED_HOSTS="pve-mcp:18765, Other.Example:9"))
    assert (s.host, s.port) == ("127.0.0.1", 18765)
    assert s.allowed_hosts == {"127.0.0.1:18765", "pve-mcp:18765", "other.example:9"}
    assert H.load_settings(env(PROXMOX_MCP_HTTP_HOST="::1")).allowed_hosts == {"[::1]:18765"}
    assert KEY not in repr(s)                                            # the key never shows up in a repr or a log line


@pytest.mark.parametrize("port", ["0", "70000", "x", "-1"])
def test_bad_ports_are_refused(port):
    with pytest.raises(H.HttpConfigError):
        H.load_settings(env(PROXMOX_MCP_HTTP_PORT=port))


def test_the_key_must_be_long_and_a_key_file_must_be_private():
    with pytest.raises(H.HttpConfigError):
        H.load_settings(env(PROXMOX_MCP_HTTP_KEY="short"))
    with pytest.raises(H.HttpConfigError):
        H.load_settings(env(PROXMOX_MCP_HTTP_KEY=None))
    d = tempfile.mkdtemp(); path = os.path.join(d, "key")
    open(path, "w").write(KEY + "\n"); os.chmod(path, 0o644)
    with pytest.raises(H.HttpConfigError) as ei:
        H.load_settings(env(PROXMOX_MCP_HTTP_KEY=None, PROXMOX_MCP_HTTP_KEY_FILE=path))
    assert KEY not in str(ei.value)
    os.chmod(path, 0o600)
    assert H.load_settings(env(PROXMOX_MCP_HTTP_KEY=None, PROXMOX_MCP_HTTP_KEY_FILE=path)).key == KEY
    assert stat.S_IMODE(os.stat(path).st_mode) == 0o600


# ---- the ASGI wrapper ---------------------------------------------------------------------------------------------------------
def call(app, scope):
    sent, calls = [], []

    async def inner(sc, rc, sd):
        calls.append(sc["type"]); await sd({"type": "http.response.start", "status": 200, "headers": []}); await sd({"type": "http.response.body", "body": b"inner"})
    wrapped = H.BearerAuth(inner, H.load_settings(env()))

    async def send(m): sent.append(m)
    async def receive(): return {"type": "http.disconnect"}
    asyncio.run(wrapped(scope, receive, send))
    status = next((m["status"] for m in sent if m["type"] == "http.response.start"), None)
    return status, calls, sent


def req(host="127.0.0.1:18765", auth=f"Bearer {KEY}", kind="http"):
    hs = [(b"host", host.encode())] + ([(b"authorization", auth.encode())] if auth is not None else [])
    return {"type": kind, "headers": hs}


def test_only_the_right_host_and_the_right_key_reach_the_app():
    assert call(None, req())[:2] == (200, ["http"])
    for bad in (req(auth=None), req(auth="Bearer wrong" + KEY), req(auth=KEY), req(auth="Basic " + KEY), req(auth="Bearer "), req(auth="Bearer " + KEY[:-1])):
        status, calls, sent = call(None, bad)
        assert status == 401 and calls == [], bad
        assert (b"www-authenticate", b"Bearer") in next(m for m in sent if m["type"] == "http.response.start")["headers"]
        assert KEY.encode() not in b"".join(m.get("body", b"") for m in sent)
    status, calls, _ = call(None, req(host="evil.example:18765"))
    assert status == 421 and calls == []                                  # DNS rebinding: a name nobody configured
    assert call(None, req(host="127.0.0.1:18765".upper()))[0] == 200      # Host comparison ignores case


def test_lifespan_passes_through_and_websockets_are_refused():
    assert call(None, {"type": "lifespan"})[1] == ["lifespan"]
    status, calls, sent = call(None, req(kind="websocket"))
    assert calls == [] and any(m["type"] == "websocket.close" for m in sent)


def test_the_key_is_compared_in_constant_time():
    import inspect
    assert "hmac.compare_digest" in inspect.getsource(H.BearerAuth.__call__)


# ---- a real round trip --------------------------------------------------------------------------------------------------------
def _free_port():
    s = socket.socket(); s.bind(("127.0.0.1", 0)); p = s.getsockname()[1]; s.close(); return p


@pytest.fixture()
def live(monkeypatch):
    """The real server object (every tool registered) behind the wrapper, on a loopback port, in a thread."""
    import uvicorn
    from proxmox_mcp import server  # noqa: F401  (registers the tools)
    from proxmox_mcp.mcp_instance import mcp
    port = _free_port()
    s = H.load_settings(env(PROXMOX_MCP_HTTP_PORT=str(port)))
    cfg = uvicorn.Config(H.build_app(mcp, s), host="127.0.0.1", port=port, log_level="warning", access_log=False)
    srv = uvicorn.Server(cfg)
    t = threading.Thread(target=srv.run, daemon=True); t.start()
    for _ in range(100):
        if srv.started: break
        time.sleep(0.05)
    assert srv.started, "uvicorn did not start (is the loopback interface up?)"
    yield f"http://127.0.0.1:{port}/mcp"
    srv.should_exit = True; t.join(5)


def _rpc(httpx, url, method, params=None, key=KEY, session=None, id_=1, notify=False):
    hs = {"accept": "application/json, text/event-stream", "content-type": "application/json"}
    if key: hs["authorization"] = f"Bearer {key}"
    if session: hs["mcp-session-id"] = session
    body = {"jsonrpc": "2.0", "method": method, **({"params": params} if params is not None else {}), **({} if notify else {"id": id_})}
    r = httpx.post(url, headers=hs, content=json.dumps(body), timeout=20)
    return r


def _result(r):
    txt = r.text
    if r.headers.get("content-type", "").startswith("text/event-stream"):
        txt = next(line[5:].strip() for line in txt.splitlines() if line.startswith("data:"))
    return json.loads(txt)


def test_unauthenticated_requests_are_refused_and_an_authenticated_session_lists_the_tools(live):
    httpx = pytest.importorskip("httpx")
    assert _rpc(httpx, live, "initialize", {}, key=None).status_code == 401
    assert _rpc(httpx, live, "initialize", {}, key="x" * 40).status_code == 401
    init = _rpc(httpx, live, "initialize", {"protocolVersion": "2025-03-26", "capabilities": {}, "clientInfo": {"name": "t", "version": "0"}})
    assert init.status_code == 200, init.text
    sid = init.headers.get("mcp-session-id")
    assert _result(init)["result"]["serverInfo"]["name"]
    _rpc(httpx, live, "notifications/initialized", session=sid, notify=True)
    tools = _result(_rpc(httpx, live, "tools/list", {}, session=sid, id_=2))["result"]["tools"]
    assert len(tools) == 52 and all("title" not in json.dumps(t["inputSchema"]) for t in tools)
