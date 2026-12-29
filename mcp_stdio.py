"""Stdio-мост для подключения TRMNL MCP-сервера к клиентам без Streamable HTTP.

Читает JSON-RPC 2.0 сообщения построчно из stdin, проксирует на http://127.0.0.1:8090/mcp
и пишет ответы построчно в stdout (UTF-8).
"""

from __future__ import annotations

import json
import os
import sys

import requests


def main() -> None:
    if hasattr(sys.stdin, "reconfigure"):
        sys.stdin.reconfigure(encoding="utf-8")
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")

    base_url = os.environ.get("TRMNL_URL", "http://127.0.0.1:8090").rstrip("/")
    mcp_url = f"{base_url}/mcp"
    session = requests.Session()
    token = os.environ.get("TRMNL_PROFILE_TOKEN", "")
    if not token:
        print("Укажите TRMNL_PROFILE_TOKEN из настроек своего профиля Делюг", file=sys.stderr)
        return
    session.headers["Authorization"] = f"Bearer {token}"

    for raw_line in sys.stdin:
        line = raw_line.strip()
        if not line:
            continue
        req_id = None
        try:
            msg = json.loads(line)
            if isinstance(msg, dict):
                req_id = msg.get("id")
        except json.JSONDecodeError as exc:
            err = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": f"Invalid JSON: {exc}"}}
            sys.stdout.write(json.dumps(err, ensure_ascii=False) + "\n")
            sys.stdout.flush()
            continue

        try:
            resp = session.post(
                mcp_url,
                json=msg,
                headers={"Content-Type": "application/json", "Accept": "application/json"},
                timeout=30,
            )
            if resp.status_code == 202 or not resp.text.strip():
                continue
            sys.stdout.write(resp.text.strip() + "\n")
            sys.stdout.flush()
        except Exception as exc:  # noqa: BLE001
            if req_id is not None:
                err = {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "error": {"code": -32000, "message": f"TRMNL server unreachable ({mcp_url}): {exc}"},
                }
                sys.stdout.write(json.dumps(err, ensure_ascii=False) + "\n")
                sys.stdout.flush()


if __name__ == "__main__":
    main()
