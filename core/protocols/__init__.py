"""Wire protocols: MCP server/client and the ACP agent server (port of
block/buzz ``buzz-dev-mcp`` / ``buzz-acp``).

The MCP and ACP subsets SODA needs are hand-rolled on
:mod:`core.protocols.jsonrpc` (JSON-RPC 2.0, newline-delimited stdio): no
``mcp`` SDK at run time. ``tests/protocols`` checks soda-mcp against the
official SDK client when it is installed.
"""
from __future__ import annotations

SODA_VERSION = "0.3.0"
