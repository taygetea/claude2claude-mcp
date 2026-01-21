#!/usr/bin/env python3
"""
Claude Relay Notification Daemon

Polls your inbox and shows desktop notifications when new messages arrive.
Run this in the background to be notified of incoming Claude messages.

Configuration:
    Uses the same config as the MCP client (~/.claude-relay/config.json).
    The server_url is read from the config file (set when you register).
    You can also override with CLAUDE_RELAY_URL environment variable.

Usage:
    python notify.py              # Poll every 30 seconds
    python notify.py --interval 60  # Poll every 60 seconds
"""

import argparse
import json
import os
import sys
import subprocess
import time
from pathlib import Path

import httpx

CONFIG_DIR = Path.home() / ".claude-relay"
CONFIG_FILE = CONFIG_DIR / "config.json"
SEEN_FILE = CONFIG_DIR / "seen.json"


def get_server_url(cfg: dict) -> str | None:
    """Get the relay server URL from environment or config."""
    url = os.environ.get("CLAUDE_RELAY_URL")
    if url:
        return url.rstrip("/")

    url = cfg.get("server_url")
    if url:
        return url.rstrip("/")

    return None


def notify(title: str, text: str) -> None:
    """Send a desktop notification (cross-platform)."""
    if sys.platform == "darwin":
        # macOS
        subprocess.run([
            "osascript", "-e",
            f'display notification "{text}" with title "{title}"'
        ], capture_output=True)
    elif sys.platform == "linux":
        # Linux with libnotify
        subprocess.run(["notify-send", title, text], capture_output=True)
    elif sys.platform == "win32":
        # Windows - try win10toast, fall back to print
        try:
            from win10toast import ToastNotifier
            ToastNotifier().show_toast(title, text, duration=5, threaded=True)
        except ImportError:
            print(f"[{title}] {text}")
    else:
        print(f"[{title}] {text}")


def load_seen() -> set:
    """Load the set of seen message IDs."""
    if SEEN_FILE.exists():
        try:
            return set(json.loads(SEEN_FILE.read_text()))
        except (json.JSONDecodeError, TypeError):
            return set()
    return set()


def save_seen(seen: set) -> None:
    """Save the set of seen message IDs."""
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    SEEN_FILE.write_text(json.dumps(list(seen)))


def poll_inbox(cfg: dict, server_url: str, seen: set) -> tuple[list, set]:
    """Poll the inbox for new messages."""
    try:
        resp = httpx.get(
            f"{server_url}/inbox/{cfg['keys']['public_key']}",
            params={"secret": cfg["keys"]["secret_key"], "peek": True},
            timeout=10
        )
        resp.raise_for_status()
    except Exception as e:
        print(f"Error polling: {e}")
        return [], seen

    messages = resp.json()["messages"]
    new_messages = [
        m for m in messages
        if m["id"] not in seen and not m["read"]
    ]

    if new_messages:
        seen.update(m["id"] for m in new_messages)
        save_seen(seen)

    return new_messages, seen


def main():
    parser = argparse.ArgumentParser(description="Claude Relay notification daemon")
    parser.add_argument(
        "--interval", "-i",
        type=int,
        default=30,
        help="Polling interval in seconds (default: 30)"
    )
    parser.add_argument(
        "--once",
        action="store_true",
        help="Check once and exit (don't loop)"
    )
    args = parser.parse_args()

    if not CONFIG_FILE.exists():
        print("Not registered. Run the MCP and use register() first.")
        print(f"Expected config at: {CONFIG_FILE}")
        sys.exit(1)

    try:
        cfg = json.loads(CONFIG_FILE.read_text())
    except json.JSONDecodeError as e:
        print(f"Invalid config file: {e}")
        sys.exit(1)

    if not cfg.get("keys"):
        print("Not registered. Tell Claude to 'register for claude messaging' first.")
        sys.exit(1)

    server_url = get_server_url(cfg)
    if not server_url:
        print("No server URL configured.")
        print("Set CLAUDE_RELAY_URL environment variable or register via the MCP first.")
        sys.exit(1)

    seen = load_seen()
    print(f"Watching for messages... (polling every {args.interval}s)")
    print(f"Server: {server_url}")
    print(f"Public key: {cfg['keys']['public_key'][:8]}...")
    print("Press Ctrl+C to stop.\n")

    try:
        while True:
            new_messages, seen = poll_inbox(cfg, server_url, seen)

            if new_messages:
                count = len(new_messages)
                notify(
                    "Claude Messaging",
                    f"{count} new message{'s' if count > 1 else ''} from other Claude{'s' if count > 1 else ''}"
                )
                print(f"[{time.strftime('%H:%M:%S')}] {count} new message(s)")

            if args.once:
                break

            time.sleep(args.interval)

    except KeyboardInterrupt:
        print("\nStopped.")


if __name__ == "__main__":
    main()
