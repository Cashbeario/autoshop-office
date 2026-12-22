"""Minimal Model Context Protocol server over stdio (newline-delimited JSON-RPC)."""

from __future__ import annotations

import json
import sqlite3
import sys
from typing import Any

from . import __version__, tools
from .context import Shop
from .util import ShopError

PROTOCOL = "2025-06-18"


def _result(request_id: Any, result: dict) -> dict:
    return {"jsonrpc": "2.0", "id": request_id, "result": result}


def _error(request_id: Any, code: int, message: str) -> dict:
    return {"jsonrpc": "2.0", "id": request_id, "error": {"code": code, "message": message}}


def _call_tool(params: dict) -> dict:
    shop = None
    try:
        shop = Shop(actor="claude")  # per call, so settings changes apply at once
        value = tools.call(shop, params.get("name", ""), params.get("arguments") or {})
        text = value if isinstance(value, str) else json.dumps(value, indent=1, default=str)
        return {"content": [{"type": "text", "text": text}], "isError": False}
    except ShopError as exc:
        return {"content": [{"type": "text", "text": f"Error: {exc}"}], "isError": True}
    except (sqlite3.Error, OSError, ValueError, TypeError, KeyError, OverflowError) as exc:
        print(f"tool failure: {type(exc).__name__}: {exc}", file=sys.stderr)
        return {"content": [{"type": "text", "text": f"Internal error: {type(exc).__name__}"}], "isError": True}
    finally:
        if shop:
            shop.close()


def handle(message: Any) -> dict | None:
    if not isinstance(message, dict) or "method" not in message:
        return _error(None, -32600, "invalid request")
    method, request_id = message["method"], message.get("id")
    params = message.get("params") or {}
    if request_id is None:
        return None  # notification
    if method == "initialize":
        return _result(request_id, {"protocolVersion": params.get("protocolVersion", PROTOCOL),
                                    "capabilities": {"tools": {}},
                                    "serverInfo": {"name": "autoshop", "version": __version__}})
    if method == "ping":
        return _result(request_id, {})
    if method == "tools/list":
        return _result(request_id, {"tools": [tools.schema(name) for name in tools.TOOLS]})
    if method == "tools/call":
        return _result(request_id, _call_tool(params))
    return _error(request_id, -32601, f"method not found: {method}")


def main() -> None:
    for line in sys.stdin:
        if not line.strip():
            continue
        try:
            reply = handle(json.loads(line))
        except ValueError:
            reply = _error(None, -32700, "parse error")
        if reply is not None:
            sys.stdout.write(json.dumps(reply) + "\n")
            sys.stdout.flush()


if __name__ == "__main__":
    main()
