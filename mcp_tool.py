"""Minimal stdio JSON-RPC MCP adapter for the local PredictGuard risk engine."""

import argparse
import json
import sys

from risk_engine import audit_prediction_edge


TOOL_SCHEMA = {
    "name": "audit_prediction_edge",
    "description": (
        "Audit a prediction-market order using fee-aware Kelly sizing, minimum "
        "net-edge enforcement, and two-leg adverse-selection protection."
    ),
    "inputSchema": {
        "type": "object",
        "properties": {
            "market": {"type": "string", "enum": ["BTC-15m", "ETH-15m", "POLYMARKET"]},
            "side": {"type": "string", "enum": ["UP", "DOWN", "YES", "NO"]},
            "p_win": {"type": "number", "minimum": 0, "maximum": 1},
            "ask_price": {"type": "number", "minimum": 0, "maximum": 1},
            "fee_rate_taker": {"type": "number", "default": 0.02, "minimum": 0},
            "min_edge": {"type": "number", "default": 0.006, "minimum": 0},
            "kelly_frac": {"type": "number", "default": 0.30, "minimum": 0},
            "bankroll": {"type": "number", "default": 100.0, "minimum": 0},
            "max_stake_pct": {"type": "number", "default": 0.02, "minimum": 0, "maximum": 1},
            "split_enabled": {"type": "boolean", "default": False},
        },
        "required": ["market", "side", "p_win", "ask_price"],
    },
}


def _result(request_id, result):
    return {"jsonrpc": "2.0", "id": request_id, "result": result}


def _error(request_id, code, message):
    return {
        "jsonrpc": "2.0",
        "id": request_id,
        "error": {"code": code, "message": message},
    }


def handle_message(message):
    request_id = message.get("id")
    method = message.get("method")

    if method == "notifications/initialized":
        return None
    if method == "initialize":
        return _result(
            request_id,
            {
                "protocolVersion": "2024-11-05",
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": "predictguard-x402", "version": "1.0.0"},
            },
        )
    if method == "ping":
        return _result(request_id, {})
    if method == "tools/list":
        return _result(request_id, {"tools": [TOOL_SCHEMA]})
    if method == "tools/call":
        params = message.get("params", {})
        if params.get("name") != TOOL_SCHEMA["name"]:
            return _error(request_id, -32602, "Unknown tool")
        try:
            audit = audit_prediction_edge(params.get("arguments", {}))
        except ValueError as exc:
            return _result(
                request_id,
                {
                    "content": [{"type": "text", "text": str(exc)}],
                    "isError": True,
                },
            )
        return _result(
            request_id,
            {
                "content": [
                    {
                        "type": "text",
                        "text": json.dumps(audit, separators=(",", ":")),
                    }
                ],
                "structuredContent": audit,
                "isError": False,
            },
        )
    return _error(request_id, -32601, "Method not found")


def serve_stdio():
    for line in sys.stdin:
        try:
            message = json.loads(line)
            response = handle_message(message)
        except json.JSONDecodeError as exc:
            response = _error(None, -32700, f"Parse error: {exc}")
        if response is not None:
            print(json.dumps(response, separators=(",", ":")), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--schema", action="store_true", help="Print the MCP tool schema")
    parser.add_argument("--call", metavar="JSON", help="Audit one JSON payload locally")
    args = parser.parse_args()

    if args.schema:
        print(json.dumps(TOOL_SCHEMA, indent=2))
        return
    if args.call:
        payload = json.loads(args.call)
        print(json.dumps(audit_prediction_edge(payload), indent=2))
        return
    serve_stdio()


if __name__ == "__main__":
    main()
