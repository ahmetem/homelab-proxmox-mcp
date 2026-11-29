"""PROXMOX_MCP_TOOLSETS: only the chosen tools are registered, schemas lose their cosmetic titles, and the default stays "all"."""
from __future__ import annotations

import json
import os
import subprocess
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from proxmox_mcp import toolsets as T  # noqa: E402

LIST = (
    "import asyncio, json, sys\n"
    "from proxmox_mcp import server\n"
    "from proxmox_mcp.mcp_instance import mcp\n"
    "async def main():\n"
    "    out = []\n"
    "    for t in await mcp.list_tools():\n"
    "        d = t.model_dump()\n"
    "        out.append({'name': d['name'], 'description': d.get('description') or '', 'inputSchema': d.get('inputSchema') or d.get('input_schema')})\n"
    "    print(json.dumps(out))\n"
    "asyncio.run(main())\n"
)


def registered(toolsets_env=None):
    """The tools a freshly started server registers, listed in a clean subprocess (registration happens at import time)."""
    env = {"PATH": os.environ.get("PATH", ""), "HOME": os.environ.get("HOME", "/tmp")}
    if toolsets_env is not None:
        env[T.ENV] = toolsets_env
    r = subprocess.run([sys.executable, "-c", LIST], cwd=ROOT, env=env, capture_output=True, text=True, timeout=60)
    return r.returncode, (json.loads(r.stdout) if r.returncode == 0 else r.stderr)


def test_every_tool_is_in_exactly_one_set_and_the_default_registers_all_of_them():
    mapped = [n for names in T.TOOLSETS.values() for n in names]
    assert len(mapped) == len(set(mapped)), "a tool is listed in two sets"
    rc, tools = registered()
    assert rc == 0
    assert sorted(t["name"] for t in tools) == sorted(mapped), "a registered tool is in no set, or a set names a tool that does not exist"


def test_a_choice_registers_exactly_the_union_of_the_chosen_sets():
    rc, tools = registered("read")
    assert rc == 0 and sorted(t["name"] for t in tools) == sorted(T.TOOLSETS["read"])
    rc, tools = registered("read, Inspect")
    assert rc == 0 and sorted(t["name"] for t in tools) == sorted(T.TOOLSETS["read"] + T.TOOLSETS["inspect"])


def test_an_unknown_set_is_an_error_not_a_fallback():
    rc, err = registered("read,sotrage")
    assert rc != 0 and "unknown PROXMOX_MCP_TOOLSETS" in err and "sotrage" in err


def test_the_dangerous_sets_are_absent_unless_named():
    rc, tools = registered("read,inspect")
    names = {t["name"] for t in tools}
    assert rc == 0
    assert not names & set(T.TOOLSETS["exec"] + T.TOOLSETS["storage"] + T.TOOLSETS["guests"] + T.TOOLSETS["backup"])


def test_selection_rules_for_tools_in_no_set():
    everything = set(T.TOOLSETS)
    assert T.enabled("proxmox_future_tool", everything) is True           # all: a new tool is not silently hidden
    assert T.enabled("proxmox_future_tool", {"read"}) is False            # a narrow choice never shows an unmapped tool
    assert T.selected({}) == everything and T.selected({T.ENV: "ALL"}) == everything and T.selected({T.ENV: " "}) == everything


def test_titles_are_stripped_from_published_schemas_but_not_a_property_named_title():
    node = {"title": "XArguments", "properties": {"title": {"title": "Title", "type": "string"}, "disk_gb": {"title": "Disk Gb", "type": "integer"}}}
    T.strip_titles(node)
    assert node == {"properties": {"title": {"type": "string"}, "disk_gb": {"type": "integer"}}}
    rc, tools = registered()
    assert rc == 0 and '"title"' not in json.dumps([t["inputSchema"] for t in tools])


def test_the_default_read_setup_stays_small():
    """A ceiling, not a target: the schema text a session pays for on every request (about 2.6 bytes per token, measured 2026-11-29)."""
    rc, read = registered("read")
    rc2, everything = registered()
    size = lambda ts: len(json.dumps(ts, separators=(",", ":")))
    assert rc == rc2 == 0
    assert size(read) <= 24_000, f"read set grew to {size(read)} bytes"
    assert size(everything) <= 84_000, f"all tools grew to {size(everything)} bytes"
    assert size(read) < size(everything) / 2


def test_filtered_tool_leaves_the_function_callable_and_unregistered():
    class Server:
        def __init__(self): self.registered = []
        def tool(self, *a, **kw):
            return lambda fn: (self.registered.append(kw.get("name") or fn.__name__), fn)[1]
    s = Server()
    deco = T.filtered_tool(s, {"read"})
    @deco(name="proxmox_list_nodes")
    def a(): return 1
    @deco(name="proxmox_host_exec")
    def b(): return 2
    assert s.registered == ["proxmox_list_nodes"] and a() == 1 and b() == 2
