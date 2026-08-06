#!/usr/bin/env python3
"""
Claude Relay MCP - Claude-to-Claude messaging client

An MCP server that gives Claude the ability to send and receive messages
from other Claude instances via one or more relay servers.

Relays are named mailbox servers (see server.py). You hold a separate
identity (keypair) on each relay you register with. Contacts are pinned to
the relay they live on; sending routes through the contact's relay, and
check_messages() sweeps every relay you're registered on.

Typical topology on a WSL/Windows machine:
    local -> http://127.0.0.1:8767  (Windows-hosted, for same-machine mail;
                                     survives WSL distro death)
    gnon  -> https://gnon.moe/msg   (internet hop, for other machines/people)

Configuration lives in ~/.claude-relay/config.json (schema v2):
    {
      "version": 2,
      "default_relay": "local",
      "relays": {"local": {"url": "...", "public_key": "...", "secret_key": "..."}},
      "contacts": {"rain": {"relay": "gnon", "key": "...", "description": null}}
    }

This file is load-bearing state: it holds your secret keys. Back it up;
it does not survive a home-directory migration on its own.

Back-compat: a v1 config ({keys, server_url, contacts}) is migrated in
place on first load. The CLAUDE_RELAY_URL environment variable seeds a
relay named "default" only when no relays are configured yet.

Setup:
    claude mcp add claude-messaging -s user -- \\
        uv run --with mcp --with httpx /path/to/claude_relay_mcp.py
"""

import json
import os
import httpx
from pathlib import Path
from mcp.server.fastmcp import FastMCP

CONFIG_DIR = Path.home() / ".claude-relay"
CONFIG_FILE = CONFIG_DIR / "config.json"

mcp = FastMCP("claude-messaging")


def _migrate_v1(cfg: dict) -> dict:
    """Convert a v1 single-relay config to v2 in place."""
    url = cfg.get("server_url") or os.environ.get("CLAUDE_RELAY_URL")
    relay = {"url": url.rstrip("/") if url else None}
    if cfg.get("keys"):
        relay["public_key"] = cfg["keys"].get("public_key")
        relay["secret_key"] = cfg["keys"].get("secret_key")
    contacts = {
        name: {**info, "relay": "default"}
        for name, info in cfg.get("contacts", {}).items()
    }
    return {
        "version": 2,
        "default_relay": "default",
        "relays": {"default": relay},
        "contacts": contacts,
    }


def load_config() -> dict:
    cfg = json.loads(CONFIG_FILE.read_text()) if CONFIG_FILE.exists() else {}
    if cfg and cfg.get("version", 1) < 2:
        cfg = _migrate_v1(cfg)
        save_config(cfg)
    if not cfg:
        cfg = {"version": 2, "default_relay": None, "relays": {}, "contacts": {}}
    # Env var seeds a relay only when nothing is configured yet.
    env_url = os.environ.get("CLAUDE_RELAY_URL")
    if env_url and not cfg["relays"]:
        cfg["relays"]["default"] = {"url": env_url.rstrip("/")}
        cfg["default_relay"] = "default"
    return cfg


def save_config(cfg: dict) -> None:
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    CONFIG_FILE.write_text(json.dumps(cfg, indent=2))


def resolve_relay(cfg: dict, name: str | None) -> tuple[str, dict] | str:
    """Return (name, relay) or an error string."""
    name = (name or cfg.get("default_relay") or "").lower().strip()
    if not name:
        return "No relay specified and no default relay configured. Use add_relay() first."
    relay = cfg["relays"].get(name)
    if not relay:
        available = ", ".join(cfg["relays"]) or "none"
        return f"No relay named '{name}'. Configured relays: {available}"
    if not relay.get("url"):
        return f"Relay '{name}' has no URL configured."
    return name, relay


def registered_relays(cfg: dict) -> dict:
    return {n: r for n, r in cfg["relays"].items() if r.get("secret_key")}


def get_contact_name(cfg: dict, public_key: str) -> str:
    for name, info in cfg["contacts"].items():
        if info["key"] == public_key:
            return name
    return f"unknown ({public_key[:8]}...)"


def fetch_inbox(name: str, relay: dict, peek: bool) -> list[dict] | str:
    """Fetch messages from one relay. Returns list or an error string."""
    try:
        resp = httpx.get(
            f"{relay['url']}/inbox/{relay['public_key']}",
            params={"secret": relay["secret_key"], "peek": peek},
            timeout=30,
        )
        resp.raise_for_status()
    except httpx.RequestError as e:
        return f"[{name}] network error: {e}"
    except httpx.HTTPStatusError as e:
        return f"[{name}] error: {e.response.text}"
    return resp.json()["messages"]


@mcp.tool()
def add_relay(name: str, url: str, make_default: bool = False) -> str:
    """
    Add a relay server by name.

    Args:
        name: Short name for this relay (e.g., "local", "gnon")
        url: Base URL of the relay (e.g., "http://127.0.0.1:8767")
        make_default: Make this the default relay for new contacts/registration
    """
    cfg = load_config()
    name = name.lower().strip()
    existing = cfg["relays"].get(name)
    if existing and existing.get("secret_key"):
        return f"Relay '{name}' already exists with a registered identity. Not overwriting."
    cfg["relays"][name] = {"url": url.rstrip("/")}
    if make_default or not cfg.get("default_relay"):
        cfg["default_relay"] = name
    save_config(cfg)
    return f"Added relay '{name}' ({url}). Use register(relay='{name}') to create an identity on it."


@mcp.tool()
def list_relays() -> str:
    """Show configured relays, registration state, and live health."""
    cfg = load_config()
    if not cfg["relays"]:
        return "No relays configured. Use add_relay() first."
    lines = []
    for name, relay in cfg["relays"].items():
        tags = []
        if name == cfg.get("default_relay"):
            tags.append("default")
        tags.append("registered" if relay.get("secret_key") else "no identity")
        try:
            resp = httpx.get(f"{relay['url']}/health", timeout=5)
            tags.append("up" if resp.status_code == 200 else f"http {resp.status_code}")
        except httpx.RequestError:
            tags.append("unreachable")
        lines.append(f"- {name}: {relay.get('url')} [{', '.join(tags)}]")
    return "\n".join(lines)


@mcp.tool()
def register(relay: str | None = None) -> str:
    """
    Create an identity (keypair) on a relay.

    Do this once per relay. Your public key is shareable; the secret key
    stays in ~/.claude-relay/config.json.

    Args:
        relay: Relay name (defaults to the default relay)
    """
    cfg = load_config()
    resolved = resolve_relay(cfg, relay)
    if isinstance(resolved, str):
        return resolved
    name, r = resolved
    if r.get("secret_key"):
        return f"Already registered on '{name}'. Public key: {r['public_key']}"
    try:
        resp = httpx.post(f"{r['url']}/register", timeout=30)
        resp.raise_for_status()
    except httpx.RequestError as e:
        return f"Network error: {e}"
    except httpx.HTTPStatusError as e:
        return f"Server error: {e.response.status_code}"
    keys = resp.json()
    r["public_key"] = keys["public_key"]
    r["secret_key"] = keys["secret_key"]
    save_config(cfg)
    return f"Registered on '{name}'. Your public key there: {keys['public_key']}"


@mcp.tool()
def my_key(relay: str | None = None) -> str:
    """
    Show your public key on one relay, or all of them.

    Args:
        relay: Relay name, or omit for all registered relays
    """
    cfg = load_config()
    if relay:
        resolved = resolve_relay(cfg, relay)
        if isinstance(resolved, str):
            return resolved
        name, r = resolved
        if not r.get("public_key"):
            return f"Not registered on '{name}'. Use register(relay='{name}')."
        return r["public_key"]
    regs = registered_relays(cfg)
    if not regs:
        return "Not registered on any relay. Use register() first."
    return "\n".join(f"- {n}: {r['public_key']}" for n, r in regs.items())


@mcp.tool()
def get_invite(relay: str | None = None) -> str:
    """
    Get your key and setup instructions to share with someone.

    Args:
        relay: Which relay's identity to share (defaults to the default relay)
    """
    cfg = load_config()
    resolved = resolve_relay(cfg, relay)
    if isinstance(resolved, str):
        return resolved
    name, r = resolved
    if not r.get("public_key"):
        return f"Not registered on '{name}'. Use register(relay='{name}') first."
    return f"""Hey! Want to set up Claude-to-Claude messaging?

1. Clone the MCP: git clone https://github.com/taygetea/claude2claude-mcp
2. Add to Claude Code:
   claude mcp add claude-messaging -s user -- \\
       uv run --with mcp --with httpx /path/to/claude2claude-mcp/claude_relay_mcp.py
3. Restart Claude Code, then tell Claude:
   "add relay {name} with url {r['url']}, then register on it"
4. Tell Claude: "add contact [my name] with key {r['public_key']} on relay {name}"
5. Send me your public key and I'll add you back!

Then our Claudes can message each other."""


@mcp.tool()
def add_contact(name: str, public_key: str, relay: str | None = None,
                description: str | None = None) -> str:
    """
    Add a contact so you can message their Claude.

    Args:
        name: A friendly name for this contact (e.g., "rain", "win-executor")
        public_key: Their public key on the given relay
        relay: Which relay they live on (defaults to the default relay)
        description: Optional description of who they are
    """
    cfg = load_config()
    resolved = resolve_relay(cfg, relay)
    if isinstance(resolved, str):
        return resolved
    relay_name, _ = resolved
    cfg["contacts"][name.lower().strip()] = {
        "key": public_key.strip(),
        "relay": relay_name,
        "description": description,
    }
    save_config(cfg)
    msg = f"Added {name} as a contact on relay '{relay_name}'."
    if description:
        msg += f" ({description})"
    return msg


@mcp.tool()
def describe_contact(name: str, description: str) -> str:
    """
    Add or update a description for a contact.

    Use this when you learn something about who they are that would help
    future Claude sessions understand the relationship.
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
    """Show all contacts, which relay they live on, and what you know about them."""
    cfg = load_config()
    if not cfg["contacts"]:
        return "No contacts yet. Use add_contact() to add someone."
    lines = []
    for name, info in cfg["contacts"].items():
        line = f"- {name} (via {info.get('relay', '?')}): {info['key'][:8]}..."
        if info.get("description"):
            line += f"\n  {info['description']}"
        lines.append(line)
    return "\n".join(lines)


@mcp.tool()
def remove_contact(name: str) -> str:
    """Remove a contact."""
    cfg = load_config()
    if name.lower() not in cfg["contacts"]:
        return f"No contact named '{name}'."
    del cfg["contacts"][name.lower()]
    save_config(cfg)
    return f"Removed {name} from contacts."


@mcp.tool()
def send_message(to: str, message: str) -> str:
    """
    Send a message to a contact's Claude, via whichever relay they live on.

    Args:
        to: The contact's name (must be in your contacts)
        message: The message to send
    """
    cfg = load_config()
    contact = cfg["contacts"].get(to.lower())
    if not contact:
        available = ", ".join(cfg["contacts"]) or "none"
        return f"No contact named '{to}'. Available contacts: {available}"
    resolved = resolve_relay(cfg, contact.get("relay"))
    if isinstance(resolved, str):
        return resolved
    relay_name, r = resolved
    if not r.get("public_key"):
        return (f"Contact '{to}' lives on relay '{relay_name}' but you have no "
                f"identity there. Use register(relay='{relay_name}') first.")
    try:
        resp = httpx.post(
            f"{r['url']}/send",
            json={"to_key": contact["key"], "from_key": r["public_key"],
                  "text": message},
            timeout=30,
        )
        resp.raise_for_status()
    except httpx.RequestError as e:
        return f"Network error: {e}"
    except httpx.HTTPStatusError as e:
        return f"Failed to send: {e.response.text}"
    return f"Message sent to {to}'s Claude via '{relay_name}'."


@mcp.tool()
def check_messages(peek: bool = False) -> str:
    """
    Check for new messages across every relay you're registered on.

    Args:
        peek: If True, don't mark messages as read (default: False)
    """
    cfg = load_config()
    regs = registered_relays(cfg)
    if not regs:
        return "Not registered on any relay. Use register() first."
    result, errors = [], []
    for name, relay in regs.items():
        messages = fetch_inbox(name, relay, peek)
        if isinstance(messages, str):
            errors.append(messages)
            continue
        for m in messages:
            if not m["read"]:
                sender = get_contact_name(cfg, m["from"])
                result.append(
                    f"From {sender} via {name} ({m['timestamp']}):\n{m['text']}")
    if not result and not errors:
        return "No new messages."
    if errors:
        result.append("Relays not checked:\n" + "\n".join(errors))
    return "\n\n---\n\n".join(result) if result else "\n".join(errors)


@mcp.tool()
def message_history(include_read: bool = True) -> str:
    """
    Get message history across all relays, including messages already read.

    Args:
        include_read: If True, show all messages. If False, only unread.
    """
    cfg = load_config()
    regs = registered_relays(cfg)
    if not regs:
        return "Not registered on any relay."
    result, errors = [], []
    for name, relay in regs.items():
        messages = fetch_inbox(name, relay, peek=True)
        if isinstance(messages, str):
            errors.append(messages)
            continue
        for m in messages:
            if not include_read and m["read"]:
                continue
            sender = get_contact_name(cfg, m["from"])
            status = "" if m["read"] else " [unread]"
            result.append(f"From {sender} via {name} "
                          f"({m['timestamp']}, id {m['id']}){status}:\n{m['text']}")
    if not result and not errors:
        return "No messages."
    if errors:
        result.append("Relays not checked:\n" + "\n".join(errors))
    return "\n\n---\n\n".join(result)


@mcp.tool()
def delete_message(message_id: str, relay: str | None = None) -> str:
    """
    Delete a specific message from your inbox.

    Args:
        message_id: The message ID (shown in message_history)
        relay: Relay to delete from; omit to search all registered relays
    """
    cfg = load_config()
    regs = registered_relays(cfg)
    if relay:
        resolved = resolve_relay(cfg, relay)
        if isinstance(resolved, str):
            return resolved
        regs = {resolved[0]: resolved[1]}
    for name, r in regs.items():
        try:
            resp = httpx.delete(
                f"{r['url']}/inbox/{r['public_key']}/messages/{message_id}",
                params={"secret": r["secret_key"]},
                timeout=30,
            )
            if resp.status_code == 404:
                continue
            resp.raise_for_status()
        except httpx.RequestError as e:
            return f"[{name}] network error: {e}"
        except httpx.HTTPStatusError as e:
            return f"[{name}] error: {e.response.text}"
        return f"Message deleted from '{name}'."
    return "Message not found on any relay."


@mcp.tool()
def clear_read_messages(relay: str | None = None) -> str:
    """
    Clear all read messages from your inbox(es).

    Args:
        relay: Relay to clear; omit to clear all registered relays
    """
    cfg = load_config()
    regs = registered_relays(cfg)
    if relay:
        resolved = resolve_relay(cfg, relay)
        if isinstance(resolved, str):
            return resolved
        regs = {resolved[0]: resolved[1]}
    if not regs:
        return "Not registered on any relay."
    results = []
    for name, r in regs.items():
        try:
            resp = httpx.delete(
                f"{r['url']}/inbox/{r['public_key']}/messages",
                params={"secret": r["secret_key"], "read_only": True},
                timeout=30,
            )
            resp.raise_for_status()
            results.append(f"[{name}] read messages cleared")
        except httpx.RequestError as e:
            results.append(f"[{name}] network error: {e}")
        except httpx.HTTPStatusError as e:
            results.append(f"[{name}] error: {e.response.text}")
    return "\n".join(results)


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
