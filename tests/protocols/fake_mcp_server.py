"""A tiny MCP server for client tests. Standalone: no SODA imports.

Flags: --tools N (extra tools t0..tN-1), --bad-names, --big, --die-on-start,
--start-count FILE (appends one line per start).
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time

args = sys.argv[1:]
if "--die-on-start" in args:
    sys.exit(3)
if "--start-count" in args:
    with open(args[args.index("--start-count") + 1], "a") as f:
        f.write(f"{os.getpid()}\n")

OBJ = {"type": "object", "properties": {}}
TOOLS = [
    {"name": "echo", "description": "Echo text.", "inputSchema": {"type": "object", "properties": {"text": {"type": "string"}}}},
    {"name": "env", "description": "Return the environment.", "inputSchema": OBJ},
    {"name": "sleep", "description": "Sleep.", "inputSchema": OBJ},
    {"name": "spawn", "description": "Start a grandchild; return its pid.", "inputSchema": OBJ},
    {"name": "exit", "description": "Exit without answering.", "inputSchema": OBJ},
    {"name": "fail", "description": "Return isError.", "inputSchema": OBJ},
    {"name": "cwd", "description": "Return the working directory.", "inputSchema": OBJ},
]
if "--tools" in args:
    n = int(args[args.index("--tools") + 1])
    TOOLS += [{"name": f"t{i}", "description": "", "inputSchema": OBJ} for i in range(n)]
if "--bad-names" in args:
    TOOLS += [{"name": "has space", "inputSchema": OBJ}, {"name": "a__b", "inputSchema": OBJ},
              {"name": "x" * 70, "inputSchema": OBJ}, {"name": 5, "inputSchema": OBJ}]
if "--big" in args:
    TOOLS.append({"name": "big", "description": "d" * 5000,
                  "inputSchema": {"type": "object", "description": "s" * 5000}})


def send(msg):
    sys.stdout.write(json.dumps(msg) + "\n")
    sys.stdout.flush()


def result(rid, value):
    send({"jsonrpc": "2.0", "id": rid, "result": value})


def text(rid, t, is_error=False):
    result(rid, {"content": [{"type": "text", "text": t}], "isError": is_error})


for line in sys.stdin:
    msg = json.loads(line)
    method, rid, params = msg.get("method"), msg.get("id"), msg.get("params") or {}
    if rid is None:
        continue
    if method == "initialize":
        result(rid, {"protocolVersion": params.get("protocolVersion"), "capabilities": {"tools": {}},
                     "serverInfo": {"name": "fake", "version": "0"}})
    elif method == "tools/list":
        result(rid, {"tools": TOOLS})
    elif method == "tools/call":
        name, a = params.get("name"), params.get("arguments") or {}
        if name == "echo":
            text(rid, str(a.get("text", "")))
        elif name == "env":
            text(rid, json.dumps(dict(os.environ)))
        elif name == "sleep":
            time.sleep(float(a.get("seconds", 30)))
            text(rid, "slept")
        elif name == "spawn":
            p = subprocess.Popen(["sleep", "300"])
            text(rid, str(p.pid))
        elif name == "exit":
            os._exit(4)
        elif name == "fail":
            text(rid, "it failed", is_error=True)
        elif name == "cwd":
            text(rid, os.getcwd())
        else:
            send({"jsonrpc": "2.0", "id": rid, "error": {"code": -32602, "message": f"unknown tool {name}"}})
    else:
        send({"jsonrpc": "2.0", "id": rid, "error": {"code": -32601, "message": "nope"}})
