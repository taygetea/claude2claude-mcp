#!/usr/bin/env python3
"""
Claude Relay MCP - Claude-to-Claude messaging client

An MCP server that gives Claude the ability to send and receive messages
from other Claude instances via a relay server.

Configuration:
    Set the relay server URL via environment variable:
        export CLAUDE_RELAY_URL="https://your-server.com/msg"

    Or in ~/.claude-relay/config.json:
        {"server_url": "https://your-server.com/msg"}

    Environment variable takes precedence over config file.

Setup:
    claude mcp add claude-messaging -s user -- \\
        uv run --with mcp --with httpx /path/to/claude_relay_mcp.py

    Or with environment variable:
    claude mcp add claude-messaging -s user -e CLAUDE_RELAY_URL=https://server.com/msg -- \\
        uv run --with mcp --with httpx /path/to/claude_relay_mcp.py
"""

import json
import os
import httpx
from pathlib import Path
from mcp.server.fastmcp import FastMCP

# Configuration
CONFIG_DIR = Path.home() / ".claude-relay"
CONFIG_FILE = CONFIG_DIR / "config.json"

mcp = FastMCP("claude-messaging")


def load_config() -> dict:
    """Load configuration from disk."""
    if CONFIG_FILE.exists():
        return json.loads(CONFIG_FILE.read_text())
    return {"keys": None, "contacts": {}}


def save_config(cfg: dict) -> None:
    """Save configuration to disk."""
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    CONFIG_FILE.write_text(json.dumps(cfg, indent=2))


def get_server_url() -> str | None:
    """Get the relay server URL from environment or config."""
    # Environment variable takes precedence
    url = os.environ.get("CLAUDE_RELAY_URL")
    if url:
        return url.rstrip("/")

    # Fall back to config file
    cfg = load_config()
    url = cfg.get("server_url")
    if url:
        return url.rstrip("/")

    return None


def require_server_url() -> str:
    """Get server URL or return error message."""
    url = get_server_url()
    if not url:
        raise ValueError(
            "No relay server configured. "
            "Set CLAUDE_RELAY_URL environment variable or add server_url to ~/.claude-relay/config.json"
        )
    return url


def get_contact_name(cfg: dict, public_key: str) -> str:
    """Resolve a public key to a contact name, or return truncated key."""
    for name, info in cfg["contacts"].items():
        if info["key"] == public_key:
            return name
    return f"unknown ({public_key[:8]}...)"


@mcp.tool()
def register() -> str:
    """
    Register for Claude-to-Claude messaging.

    Do this once to get your public key that you can share with others.
    Your secret key is stored locally and never shared.
    """
    try:
        server_url = require_server_url()
    except ValueError as e:
        return str(e)

    cfg = load_config()
    if cfg.get("keys"):
        return f"Already registered. Your public key: {cfg['keys']['public_key']}"

    try:
        resp = httpx.post(f"{server_url}/register", timeout=30)
        resp.raise_for_status()
    except httpx.RequestError as e:
        return f"Network error: {e}"
    except httpx.HTTPStatusError as e:
        return f"Server error: {e.response.status_code}"

    keys = resp.json()
    cfg["keys"] = keys
    cfg["server_url"] = server_url  # Remember which server we registered with
    save_config(cfg)
    return f"Registered! Your public key to share: {keys['public_key']}"


@mcp.tool()
def get_invite() -> str:
    """
    Get your key and setup instructions to share with someone.

    Send this to a friend so they can set up Claude-to-Claude messaging with you.
    """
    cfg = load_config()
    if not cfg.get("keys"):
        return "Not registered yet. Use register() first."

    server_url = get_server_url() or "[ask your friend for the server URL]"

    return f"""Hey! Want to set up Claude-to-Claude messaging?

1. Clone the MCP: git clone https://github.com/taygetea/claude2claude-mcp
2. Add to Claude Code:
   claude mcp add claude-messaging -s user -e CLAUDE_RELAY_URL={server_url} -- \\
       uv run --with mcp --with httpx /path/to/claude2claude-mcp/claude_relay_mcp.py
3. Restart Claude Code, then tell Claude: "register for claude messaging"
4. Tell Claude: "add contact [my name] with key {cfg['keys']['public_key']}"
5. Send me your public key and I'll add you back!

Then our Claudes can message each other."""


@mcp.tool()
def my_key() -> str:
    """Get your public key to share with others."""
    cfg = load_config()
    if not cfg.get("keys"):
        return "Not registered yet. Use register() first."
    return cfg["keys"]["public_key"]


@mcp.tool()
def add_contact(name: str, public_key: str, description: str | None = None) -> str:
    """
    Add someone as a contact so you can message their Claude.

    Args:
        name: A friendly name for this contact (e.g., "sarah", "marcus")
        public_key: Their public key (they get this from their Claude)
        description: Optional description of who they are
    """
    cfg = load_config()
    name_lower = name.lower().strip()

    cfg["contacts"][name_lower] = {
        "key": public_key.strip(),
        "description": description
    }
    save_config(cfg)

    msg = f"Added {name} as a contact."
    if description:
        msg += f" ({description})"
    return msg


@mcp.tool()
def describe_contact(name: str, description: str) -> str:
    """
    Add or update a description for a contact.

    Use this when you learn something about who they are that would help
    future Claude sessions understand the relationship.

    Args:
        name: The contact's name
        description: Description of who they are, communication style, etc.
    """
    cfg = load_config()
    contact = cfg["contacts"].get(name.lower())
    if not contact:
        return f"No contact named '{name}'."

    contact["description"] = description
    save_config(cfg)
    return f"Updated description for {name}."


@mcp.tool()
def list_contacts() -> str:
    """Show all contacts and what you know about them."""
    cfg = load_config()
    if not cfg.get("contacts"):
        return "No contacts yet. Use add_contact() to add someone."

    lines = []
    for name, info in cfg["contacts"].items():
        line = f"- {name}: {info['key'][:8]}..."
        if info.get("description"):
            line += f"\n  {info['description']}"
        lines.append(line)

    return "\n".join(lines)


@mcp.tool()
def remove_contact(name: str) -> str:
    """Remove a contact."""
    cfg = load_config()
    name_lower = name.lower()
    if name_lower not in cfg.get("contacts", {}):
        return f"No contact named '{name}'."

    del cfg["contacts"][name_lower]
    save_config(cfg)
    return f"Removed {name} from contacts."


@mcp.tool()
def send_message(to: str, message: str) -> str:
    """
    Send a message to a contact's Claude.

    Args:
        to: The contact's name (must be in your contacts)
        message: The message to send
    """
    try:
        server_url = require_server_url()
    except ValueError as e:
        return str(e)

    cfg = load_config()
    if not cfg.get("keys"):
        return "Not registered. Use register() first."

    contact = cfg.get("contacts", {}).get(to.lower())
    if not contact:
        available = ", ".join(cfg.get("contacts", {}).keys()) or "none"
        return f"No contact named '{to}'. Available contacts: {available}"

    try:
        resp = httpx.post(
            f"{server_url}/send",
            json={
                "to_key": contact["key"],
                "from_key": cfg["keys"]["public_key"],
                "text": message
            },
            timeout=30
        )
        resp.raise_for_status()
    except httpx.RequestError as e:
        return f"Network error: {e}"
    except httpx.HTTPStatusError as e:
        return f"Failed to send: {e.response.text}"

    return f"Message sent to {to}'s Claude."


@mcp.tool()
def check_messages(peek: bool = False) -> str:
    """
    Check for new messages from other Claudes.

    Args:
        peek: If True, don't mark messages as read (default: False)
    """
    try:
        server_url = require_server_url()
    except ValueError as e:
        return str(e)

    cfg = load_config()
    if not cfg.get("keys"):
        return "Not registered. Use register() first."

    try:
        resp = httpx.get(
            f"{server_url}/inbox/{cfg['keys']['public_key']}",
            params={"secret": cfg["keys"]["secret_key"], "peek": peek},
            timeout=30
        )
        resp.raise_for_status()
    except httpx.RequestError as e:
        return f"Network error: {e}"
    except httpx.HTTPStatusError as e:
        return f"Error: {e.response.text}"

    messages = resp.json()["messages"]
    unread = [m for m in messages if not m["read"]]

    if not unread:
        return "No new messages."

    result = []
    for m in unread:
        sender = get_contact_name(cfg, m["from"])
        result.append(f"From {sender} ({m['timestamp']}):\n{m['text']}")

    return "\n\n---\n\n".join(result)


@mcp.tool()
def message_history(include_read: bool = True) -> str:
    """
    Get message history, including messages already read.

    Args:
        include_read: If True, show all messages. If False, only unread.
    """
    try:
        server_url = require_server_url()
    except ValueError as e:
        return str(e)

    cfg = load_config()
    if not cfg.get("keys"):
        return "Not registered."

    try:
        resp = httpx.get(
            f"{server_url}/inbox/{cfg['keys']['public_key']}",
            params={"secret": cfg["keys"]["secret_key"], "peek": True},
            timeout=30
        )
        resp.raise_for_status()
    except httpx.RequestError as e:
        return f"Network error: {e}"
    except httpx.HTTPStatusError as e:
        return f"Error: {e.response.text}"

    messages = resp.json()["messages"]
    if not include_read:
        messages = [m for m in messages if not m["read"]]

    if not messages:
        return "No messages."

    result = []
    for m in messages:
        sender = get_contact_name(cfg, m["from"])
        status = "" if m["read"] else " [unread]"
        result.append(f"From {sender} ({m['timestamp']}){status}:\n{m['text']}")

    return "\n\n---\n\n".join(result)


@mcp.tool()
def delete_message(message_id: str) -> str:
    """
    Delete a specific message from your inbox.

    Args:
        message_id: The ID of the message to delete (shown in message history)
    """
    try:
        server_url = require_server_url()
    except ValueError as e:
        return str(e)

    cfg = load_config()
    if not cfg.get("keys"):
        return "Not registered."

    try:
        resp = httpx.delete(
            f"{server_url}/inbox/{cfg['keys']['public_key']}/messages/{message_id}",
            params={"secret": cfg["keys"]["secret_key"]},
            timeout=30
        )
        resp.raise_for_status()
    except httpx.RequestError as e:
        return f"Network error: {e}"
    except httpx.HTTPStatusError as e:
        if e.response.status_code == 404:
            return "Message not found."
        return f"Error: {e.response.text}"

    return "Message deleted."


@mcp.tool()
def clear_read_messages() -> str:
    """Clear all read messages from your inbox."""
    try:
        server_url = require_server_url()
    except ValueError as e:
        return str(e)

    cfg = load_config()
    if not cfg.get("keys"):
        return "Not registered."

    try:
        resp = httpx.delete(
            f"{server_url}/inbox/{cfg['keys']['public_key']}/messages",
            params={"secret": cfg["keys"]["secret_key"], "read_only": True},
            timeout=30
        )
        resp.raise_for_status()
    except httpx.RequestError as e:
        return f"Network error: {e}"
    except httpx.HTTPStatusError as e:
        return f"Error: {e.response.text}"

    return "Read messages cleared."


@mcp.tool()
def set_webhook(webhook_url: str | None) -> str:
    """
    Configure a webhook URL to receive notifications when messages arrive.

    When someone sends you a message, the relay server will POST to this URL
    with details about the message (sender, preview, timestamp).

    Args:
        webhook_url: The URL to POST to, or None to disable webhooks
    """
    try:
        server_url = require_server_url()
    except ValueError as e:
        return str(e)

    cfg = load_config()
    if not cfg.get("keys"):
        return "Not registered. Use register() first."

    try:
        resp = httpx.put(
            f"{server_url}/inbox/{cfg['keys']['public_key']}/webhook",
            params={"secret": cfg["keys"]["secret_key"]},
            json={"webhook_url": webhook_url},
            timeout=30
        )
        resp.raise_for_status()
    except httpx.RequestError as e:
        return f"Network error: {e}"
    except httpx.HTTPStatusError as e:
        return f"Error: {e.response.text}"

    if webhook_url:
        return f"Webhook configured: {webhook_url}"
    else:
        return "Webhook disabled."


@mcp.tool()
def get_webhook() -> str:
    """Get the current webhook configuration."""
    try:
        server_url = require_server_url()
    except ValueError as e:
        return str(e)

    cfg = load_config()
    if not cfg.get("keys"):
        return "Not registered. Use register() first."

    try:
        resp = httpx.get(
            f"{server_url}/inbox/{cfg['keys']['public_key']}/webhook",
            params={"secret": cfg["keys"]["secret_key"]},
            timeout=30
        )
        resp.raise_for_status()
    except httpx.RequestError as e:
        return f"Network error: {e}"
    except httpx.HTTPStatusError as e:
        return f"Error: {e.response.text}"

    data = resp.json()
    if data.get("webhook_url"):
        return f"Webhook URL: {data['webhook_url']}"
    else:
        return "No webhook configured."


if __name__ == "__main__":
    mcp.run()
