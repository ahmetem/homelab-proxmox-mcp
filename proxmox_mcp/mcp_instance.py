"""Shared MCP server instance.

All tool modules import `mcp` from here so they register with the same server.
This is the only module that touches the SDK's server class, so it is also the
single place that has to know which SDK major version is installed.
"""
from __future__ import annotations

try:  # mcp >= 2.0: FastMCP renamed to MCPServer (spec revision 2026-07-28)
    from mcp.server.mcpserver import MCPServer as _Server
except ImportError:  # mcp 1.x maintenance line -- old name, same decorator API
    from mcp.server.fastmcp import FastMCP as _Server

from proxmox_mcp import toolsets

mcp = _Server("proxmox_mcp")
# Register only the chosen tool sets (PROXMOX_MCP_TOOLSETS; default all). Done here, before any tool module imports `mcp`.
mcp.tool = toolsets.filtered_tool(mcp, toolsets.selected())
