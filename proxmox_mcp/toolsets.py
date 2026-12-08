"""Tool sets: register only the tools a session needs.

Every registered tool puts its name, description and parameter schema into EVERY request of the client session. With all 52 tools that is
about 22,000 tokens (measured with a Qwen tokenizer, compact JSON), which a small-context local model cannot carry. PROXMOX_MCP_TOOLSETS
chooses what is registered:

  read     the typed read tools over the REST API (health, nodes, guests, snapshots, backups, storage, disks, ZFS/LVM reads, tasks)
  inspect  allow-listed read-only SSH tools (host read exec, container log tail, VM file read, audit-log verification)
  guests   guest lifecycle: power, snapshot, clone, create VM or container, resize, move disk, container service action
  backup   create or restore a backup, clean up vzdump snapshots
  storage  storage config, LVM, disk preparation, ZFS pool/dataset/snapshot/property/scrub/send changes
  exec     full shell exec on the host, in a container, or in a VM (audit-logged, root-level)

PROXMOX_MCP_TOOLSETS is "all" (the default, which keeps the behaviour of earlier versions) or a comma list such as "read" or "read,inspect".
A name that is not in the list is an error, not a silent fallback. Every tool belongs to exactly one set (tests/test_toolsets.py enforces it).
"""
from __future__ import annotations

import os
from typing import Mapping, Optional

TOOLSETS: dict[str, tuple[str, ...]] = {
    "read": (
        "proxmox_health_overview", "proxmox_list_nodes", "proxmox_get_node_status", "proxmox_list_vms", "proxmox_get_vm_status",
        "proxmox_list_snapshots", "proxmox_list_backups", "proxmox_list_backup_jobs", "proxmox_list_storage", "proxmox_list_cluster_storage",
        "proxmox_storage_usage_detail", "proxmox_list_isos", "proxmox_list_disks", "proxmox_get_disk_smart", "proxmox_list_lvm",
        "proxmox_list_lvm_thin", "proxmox_list_zfs", "proxmox_get_zfs_pool", "proxmox_list_tasks", "proxmox_get_task_log",
        "proxmox_zfs_list_datasets", "proxmox_zfs_list_snapshots", "proxmox_zfs_pool_status", "proxmox_vm_list_hosts",
    ),
    "inspect": ("proxmox_host_read_exec", "proxmox_ct_log_tail", "proxmox_vm_read_file", "proxmox_audit_verify"),
    "guests": (
        "proxmox_vm_power", "proxmox_snapshot", "proxmox_clone_vm", "proxmox_create_vm", "proxmox_create_container", "proxmox_resize_vm",
        "proxmox_move_disk", "proxmox_ct_service_action",
    ),
    "backup": ("proxmox_create_backup", "proxmox_restore_backup", "proxmox_cleanup_vzdump_snapshots"),
    "storage": (
        "proxmox_storage_config", "proxmox_lvm_manage", "proxmox_disk_prepare", "proxmox_zfs_pool_manage", "proxmox_zfs_dataset",
        "proxmox_zfs_create_snapshot", "proxmox_zfs_destroy_snapshots_by_pattern", "proxmox_zfs_property", "proxmox_zfs_scrub", "proxmox_zfs_send",
    ),
    "exec": ("proxmox_host_exec", "proxmox_lxc_exec", "proxmox_vm_exec"),
}
ENV = "PROXMOX_MCP_TOOLSETS"
_SET_OF = {name: ts for ts, names in TOOLSETS.items() for name in names}


def toolset_of(tool_name: str) -> Optional[str]:
    return _SET_OF.get(tool_name)


def selected(environ: Optional[Mapping[str, str]] = None) -> set[str]:
    """The chosen set names. Unset, empty or "all" means every set; an unknown name raises ValueError."""
    env = os.environ if environ is None else environ
    raw = (env.get(ENV) or "").strip()
    if not raw or raw.lower() == "all":
        return set(TOOLSETS)
    names = {n.strip().lower() for n in raw.split(",") if n.strip()}
    unknown = names - set(TOOLSETS)
    if unknown:
        raise ValueError(f"unknown {ENV} {sorted(unknown)}; choose from {sorted(TOOLSETS)} or 'all'")
    return names


def enabled(tool_name: str, chosen: set[str]) -> bool:
    """A tool is registered when its set is chosen. A tool in no set is registered only when every set is chosen (so a new tool is never silently hidden by
    'all', and never silently shown by a narrow choice)."""
    ts = toolset_of(tool_name)
    return (ts in chosen) if ts else (chosen == set(TOOLSETS))


def filtered_tool(server, chosen: set[str]):
    """Return a replacement for `server.tool` that skips the tools outside `chosen`; the decorated function stays callable."""
    original = server.tool

    def tool(*args, **kwargs):
        decorate = original(*args, **kwargs)
        explicit = kwargs.get("name") or (args[0] if args and isinstance(args[0], str) else None)

        def wrap(fn):
            return decorate(fn) if enabled(explicit or fn.__name__, chosen) else fn
        return wrap
    return tool


def strip_titles(node) -> None:
    """The generated input schemas carry a cosmetic "title" on the arguments ("Disk Gb", ...): about 10% of the schema text and no information.
    A property that is itself called "title" is kept."""
    if isinstance(node, dict):
        if isinstance(node.get("title"), str):
            node.pop("title")
        for k, v in list(node.items()):
            if k == "properties" and isinstance(v, dict):
                for prop in v.values():
                    strip_titles(prop)
            else:
                strip_titles(v)
    elif isinstance(node, list):
        for v in node:
            strip_titles(v)


def slim_schemas(server) -> bool:
    """Best effort: arguments are still validated by the generated models; only the schema text sent to the client shrinks. False if the SDK has no such internal."""
    try:
        for t in server._tool_manager.list_tools():
            strip_titles(t.parameters)
        return True
    except AttributeError:
        return False
