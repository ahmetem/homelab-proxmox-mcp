"""PROXMOX_MCP_STATE_DIR moves the exec audit logs and the vm_ssh alias file (a pip install would otherwise write into site-packages)."""
from __future__ import annotations

import importlib
import os
import sys
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def _load(monkeypatch, value):
    if value is None:
        monkeypatch.delenv("PROXMOX_MCP_STATE_DIR", raising=False)
    else:
        monkeypatch.setenv("PROXMOX_MCP_STATE_DIR", value)
    from proxmox_mcp import config, host_ssh, vm_ssh
    importlib.reload(config)
    importlib.reload(host_ssh)
    importlib.reload(vm_ssh)
    return host_ssh, vm_ssh


def test_env_moves_all_three(monkeypatch, tmp_path):
    host_ssh, vm_ssh = _load(monkeypatch, str(tmp_path))
    assert host_ssh._AUDIT_PATH == tmp_path / "_host_ssh_audit.log"
    assert vm_ssh._AUDIT_PATH == tmp_path / "_vm_ssh_audit.log"
    assert vm_ssh._REGISTRY_PATH == tmp_path / "vm_ssh_hosts.json"


def test_default_is_unchanged(monkeypatch):
    host_ssh, vm_ssh = _load(monkeypatch, None)
    root = Path(host_ssh.__file__).resolve().parent.parent
    assert host_ssh._AUDIT_PATH == root / "_host_ssh_audit.log"
    assert vm_ssh._REGISTRY_PATH == root / "vm_ssh_hosts.json"
