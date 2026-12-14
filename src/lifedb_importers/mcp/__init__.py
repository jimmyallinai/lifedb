"""Stateless read-only MCP server for LifeDB (JSON-RPC 2.0 over stdio)."""

from .server import LifeDBMCPServer, TOOLS, serve_stdio

__all__ = ["LifeDBMCPServer", "TOOLS", "serve_stdio"]
