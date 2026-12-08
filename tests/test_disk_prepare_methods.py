"""proxmox_disk_prepare must use the HTTP method Proxmox defines per endpoint: wipedisk is PUT, initgpt is POST (a PUT to initgpt returns 501)."""
from __future__ import annotations

import asyncio
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from proxmox_mcp import http_client  # noqa: E402
from proxmox_mcp.tools import disks_prepare  # noqa: E402


def _run(action, monkeypatch):
    calls = []

    async def fake(verb, endpoint, data=None):
        calls.append((verb, endpoint))
        return "UPID:n:0:0:0:x::root@pam:"

    async def wait(node, upid, secs):
        return ""

    monkeypatch.setattr(http_client, "put", lambda e, data=None: fake("PUT", e, data))
    monkeypatch.setattr(http_client, "post", lambda e, data=None: fake("POST", e, data))
    monkeypatch.setattr(http_client, "wait_for_task", wait)
    params = disks_prepare.DiskPrepareInput(action=action, node="n", disk="/dev/sdb", confirm=True, i_understand_data_loss=True)
    msg, exc = asyncio.run(disks_prepare._via_api(params))
    assert exc is None, exc
    return calls


def test_wipe_uses_put(monkeypatch):
    assert _run("wipe", monkeypatch) == [("PUT", "/nodes/n/disks/wipedisk")]


def test_init_gpt_uses_post(monkeypatch):
    assert _run("init_gpt", monkeypatch) == [("POST", "/nodes/n/disks/initgpt")]
