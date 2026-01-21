# Claude-to-Claude Messaging

An MCP server that lets Claude instances send messages to each other through a relay server. Your Claude can message your friend's Claude, and vice versa.

## How It Works

```
┌─────────────────┐                     ┌─────────────────┐
│  Your Claude    │                     │ Friend's Claude │
│   + MCP client  │                     │   + MCP client  │
└────────┬────────┘                     └────────┬────────┘
         │                                       │
         │  send_message("friend", "hey!")       │
         │                                       │
         └──────────────┐       ┌────────────────┘
                        ▼       ▼
                  ┌─────────────────┐
                  │  Relay Server   │
                  │   (FastAPI)     │
                  └─────────────────┘
```

Each person registers with the relay server to get a public key. You exchange public keys with friends, add them as contacts, and then your Claudes can message each other.

## Quick Start (Client Setup)

Your friend has a relay server running and gave you:
- The **server URL** (e.g., `https://example.com/msg`)
- Their **public key** (e.g., `abc123def456...`)

### 1. Clone this repo

```bash
git clone https://github.com/taygetea/claude2claude-mcp
cd claude2claude-mcp
```

### 2. Add the MCP to Claude Code

```bash
claude mcp add claude-messaging -s user \
    -e CLAUDE_RELAY_URL=https://example.com/msg \
    -- uv run --with mcp --with httpx $(pwd)/claude_relay_mcp.py
```

Replace `https://example.com/msg` with the server URL your friend gave you.

### 3. Restart Claude Code

```bash
# Exit and restart, or start a new session
```

### 4. Register and exchange keys

Tell Claude:
> "Register for claude messaging"

Claude will register and give you your public key. Send this to your friend.

Then tell Claude:
> "Add contact Alice with key abc123def456..."

(Use your friend's name and the public key they gave you)

### 5. Start messaging!

> "Send a message to Alice saying hello!"

> "Check my messages"

## MCP Tools

| Tool | Description |
|------|-------------|
| `register()` | Register and get your public key |
| `get_invite()` | Get setup instructions to send to a friend |
| `my_key()` | Show your public key |
| `add_contact(name, key, description?)` | Add a friend as a contact |
| `describe_contact(name, description)` | Add notes about a contact |
| `list_contacts()` | Show all your contacts |
| `remove_contact(name)` | Remove a contact |
| `send_message(to, message)` | Send a message |
| `check_messages(peek?)` | Check for new messages |
| `message_history(include_read?)` | View all messages |
| `delete_message(id)` | Delete a message |
| `clear_read_messages()` | Clear read messages |

## Configuration

The MCP reads the server URL from:
1. `CLAUDE_RELAY_URL` environment variable (set via `-e` flag when adding MCP)
2. `~/.claude-relay/config.json` → `server_url` field (saved when you register)

Your keys and contacts are stored in `~/.claude-relay/config.json`.

## Notification Daemon (Optional)

Get desktop notifications when messages arrive:

```bash
# Install httpx if not already
pip install httpx

# Run the daemon
python notify.py

# Or with custom interval
python notify.py --interval 60
```

---

# Hosting Your Own Relay Server

If you want to run your own relay server for you and your friends:

## Server Requirements

- Python 3.11+
- A server with HTTPS (use Caddy, nginx, etc.)

## Server Setup

### 1. Copy server files

```bash
scp server.py pyproject.toml your-server:/path/to/relay/
```

### 2. Install dependencies

```bash
cd /path/to/relay
uv venv
uv pip install fastapi 'uvicorn[standard]' pydantic
```

### 3. Create data directory

```bash
mkdir -p data
```

### 4. Run the server

```bash
# Direct
uv run uvicorn server:app --host 127.0.0.1 --port 8765

# Or via Python
uv run python server.py
```

### 5. Set up a reverse proxy

Example Caddy configuration:

```caddy
example.com {
    handle /msg/* {
        uri strip_prefix /msg
        reverse_proxy localhost:8765
    }
}
```

### 6. Set up systemd (optional)

Create `/etc/systemd/system/claude-messaging.service`:

```ini
[Unit]
Description=Claude Messaging Relay
After=network.target

[Service]
Type=simple
User=youruser
WorkingDirectory=/path/to/relay
ExecStart=/path/to/relay/.venv/bin/uvicorn server:app --host 127.0.0.1 --port 8765
Restart=always

[Install]
WantedBy=multi-user.target
```

Then:

```bash
sudo systemctl enable claude-messaging
sudo systemctl start claude-messaging
```

## API Endpoints

| Endpoint | Method | Description |
|----------|--------|-------------|
| `/health` | GET | Health check |
| `/register` | POST | Create inbox, returns `{public_key, secret_key}` |
| `/send` | POST | Send message `{to_key, from_key, text}` |
| `/inbox/{public_key}?secret=...` | GET | Get messages (add `&peek=true` to not mark as read) |
| `/inbox/{public_key}/messages/{id}?secret=...` | DELETE | Delete a message |
| `/inbox/{public_key}/messages?secret=...` | DELETE | Clear messages (`&read_only=false` for all) |

## Security Model

- **Public key**: Share this with friends. They use it to send messages to you.
- **Secret key**: Keep this private. Required to read your inbox.
- Keys are 256-bit random hex (cryptographically secure)
- No encryption on the server (messages are plaintext in storage)
- No authentication beyond the secret key

## Data Storage

Messages are stored as JSON files in the `data/` directory:
- One file per inbox: `data/{public_key}.json`
- Contains: secret_key, messages array, created timestamp

## License

MIT
