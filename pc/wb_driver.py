#!/usr/bin/env python3
"""WinBox terminal command runner used by the dashboard.

Credentials and defaults come from config.json (or YT_CONFIG) next to this
script. They can be overridden with MIKROTIK_USER / MIKROTIK_PASSWORD.
No password is stored in this file.

Usage: python wb_driver.py [router[:winbox_port]] "command" ["command" ...]
"""
import json
import os
import re
import sys
import time
from pathlib import Path

import winbox_terminal_client as wb

BASE_DIR = Path(__file__).resolve().parent
# Maintenance switch: while this file exists, the dashboard does not open
# WinBox sessions. Manual runs can bypass it with YT_WB_FORCE=1.
PAUSE_FILE = BASE_DIR / "router_poll.pause"


def load_config():
    path = Path(os.environ.get("YT_CONFIG", str(BASE_DIR / "config.json")))
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        return {}
    except Exception as e:
        print("config load warning:", e, file=sys.stderr)
        return {}


def clean(raw):
    text = raw.decode("utf-8", errors="replace")
    text = re.sub(r"\x1b\[[0-9;?]*[A-Za-z]", "", text)
    return text.replace("\r", "")


def drain(client, seconds):
    out = b""
    end = time.time() + seconds
    while time.time() < end:
        out += client.receive_terminal_output(timeout=0.3)
    return out


def main():
    cfg = load_config()
    if PAUSE_FILE.exists() and os.environ.get("YT_WB_FORCE") != "1":
        print(
            "router polling paused: remove %s to resume (or set YT_WB_FORCE=1)" % PAUSE_FILE.name,
            file=sys.stderr,
        )
        return 3
    args = sys.argv[1:]
    if args and not args[0].startswith("/"):
        host = args[0]
        cmds = args[1:]
    else:
        host = str(cfg.get("router_host", "10.77.31.1"))
        cmds = args

    port = int(cfg.get("router_winbox_port", 8291))
    if ":" in host:
        host, port_text = host.rsplit(":", 1)
        try:
            port = int(port_text)
        except ValueError:
            print("invalid WinBox port:", port_text, file=sys.stderr)
            return 2

    username = os.environ.get("MIKROTIK_USER") or str(cfg.get("router_user") or "admin")
    password = os.environ.get("MIKROTIK_PASSWORD") or str(cfg.get("router_password") or "")
    if not password:
        print(
            "router password is not configured: set router_password in config.json "
            "or MIKROTIK_PASSWORD in the environment",
            file=sys.stderr,
        )
        return 2

    client = wb.WinboxTerminalClient(host, port, timeout=int(cfg.get("router_timeout", 15)))
    try:
        client.connect()
        client.authenticate(username, password)
        ok = client.open_terminal(password, cols=200, rows=50)
        print("terminal opened:", ok, "session:", getattr(client, "session_id", None))

        client.send_ready_signal()
        time.sleep(0.5)
        print(clean(drain(client, 1.5)))

        for command in cmds:
            client.send_terminal_input((command + "\r").encode())
            time.sleep(0.2)
            print("### CMD:", command)
            buf = b""
            deadline = time.time() + 25
            while time.time() < deadline:
                chunk = client.receive_terminal_output(timeout=0.3)
                if chunk:
                    buf += chunk
                if clean(buf).rstrip().endswith(">"):
                    break
            print(clean(buf))
    finally:
        try:
            client.close_terminal()
        except Exception:
            pass
        try:
            client.close()
        except Exception:
            pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
