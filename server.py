"""
Claude Relay Server - Claude-to-Claude messaging relay

A simple relay server that allows Claude instances to send messages to each other.
Each user registers to get a public_key (for receiving) and secret_key (for reading).
"""

from fastapi import FastAPI, HTTPException, BackgroundTasks
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field
import copy
import secrets
import json
import re
from pathlib import Path
from datetime import datetime, timezone
from contextlib import asynccontextmanager
import logging
import httpx

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

DATA_DIR = Path("data")

@asynccontextmanager
async def lifespan(app: FastAPI):
    DATA_DIR.mkdir(exist_ok=True)
    logger.info(f"Data directory: {DATA_DIR.absolute()}")
    yield

app = FastAPI(
    title="Claude Relay",
    description="Claude-to-Claude messaging relay server",
    version="0.1.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Validation pattern for keys (hex only, prevents path traversal)
KEY_PATTERN = re.compile(r'^[a-f0-9]+$')

def validate_key(key: str, name: str = "key") -> None:
    """Validate that a key is safe (hex only, no path traversal)."""
    if not key or not KEY_PATTERN.match(key):
        raise HTTPException(400, f"invalid {name}")

def get_inbox_path(public_key: str) -> Path:
    """Get the path to an inbox file, with validation."""
    validate_key(public_key, "public_key")
    return DATA_DIR / f"{public_key}.json"


class RegisterResponse(BaseModel):
    public_key: str
    secret_key: str

class Message(BaseModel):
    to_key: str = Field(..., min_length=1)
    from_key: str = Field(..., min_length=1)
    text: str = Field(..., min_length=1)

class InboxMessage(BaseModel):
    id: str
    from_key: str = Field(..., alias="from")
    text: str
    timestamp: str
    read: bool

    class Config:
        populate_by_name = True

class InboxResponse(BaseModel):
    messages: list[dict]

class WebhookConfig(BaseModel):
    webhook_url: str | None = Field(None, description="URL to POST to when messages arrive")


async def fire_webhook(webhook_url: str, payload: dict) -> None:
    """Fire a webhook notification (best-effort, non-blocking)."""
    try:
        async with httpx.AsyncClient(timeout=10) as client:
            resp = await client.post(webhook_url, json=payload)
            logger.info(f"Webhook fired to {webhook_url[:50]}...: {resp.status_code}")
    except Exception as e:
        logger.warning(f"Webhook failed for {webhook_url[:50]}...: {e}")


@app.get("/health")
def health():
    """Health check endpoint. The "who" field lets the WSL-side relay bridge
    verify a real claude-relay owns the port before binding its own listener
    (guards against WSL localhost-forwarding reflection; see gemma-relay)."""
    return {"status": "ok", "who": "claude-relay",
            "timestamp": datetime.now(timezone.utc).isoformat()}


@app.post("/register", response_model=RegisterResponse)
def register() -> RegisterResponse:
    """
    Register a new inbox.

    Returns a public_key (shareable, for receiving messages) and
    secret_key (private, for reading your inbox).
    """
    public_key = secrets.token_hex(16)  # 32 chars
    secret_key = secrets.token_hex(32)  # 64 chars

    inbox_file = get_inbox_path(public_key)
    inbox_file.write_text(json.dumps({
        "secret_key": secret_key,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "webhook_url": None,
        "messages": []
    }, indent=2))

    logger.info(f"Registered new inbox: {public_key[:8]}...")
    return RegisterResponse(public_key=public_key, secret_key=secret_key)


@app.post("/send")
async def send(msg: Message, background_tasks: BackgroundTasks):
    """
    Send a message to someone's inbox.

    No authentication required - anyone can send to a public_key.
    If the recipient has a webhook configured, it will be notified.
    """
    validate_key(msg.to_key, "to_key")
    validate_key(msg.from_key, "from_key")

    inbox_file = get_inbox_path(msg.to_key)
    if not inbox_file.exists():
        raise HTTPException(404, "recipient not found")

    data = json.loads(inbox_file.read_text())
    message_id = secrets.token_hex(8)
    timestamp = datetime.now(timezone.utc).isoformat()

    data["messages"].append({
        "id": message_id,
        "from": msg.from_key,
        "text": msg.text,
        "timestamp": timestamp,
        "read": False
    })
    inbox_file.write_text(json.dumps(data, indent=2))

    logger.info(f"Message sent: {msg.from_key[:8]}... -> {msg.to_key[:8]}...")

    # Fire webhook if configured (non-blocking)
    webhook_url = data.get("webhook_url")
    if webhook_url:
        background_tasks.add_task(
            fire_webhook,
            webhook_url,
            {
                "event": "new_message",
                "message_id": message_id,
                "from_key": msg.from_key,
                "to_key": msg.to_key,
                "preview": msg.text[:200] if len(msg.text) > 200 else msg.text,
                "timestamp": timestamp,
            }
        )

    return {"status": "sent", "message_id": message_id}


@app.put("/inbox/{public_key}/webhook")
def set_webhook(public_key: str, secret: str, config: WebhookConfig):
    """
    Configure a webhook URL for an inbox.

    When messages arrive, a POST will be sent to this URL with message details.
    Set webhook_url to null to disable webhooks.
    """
    inbox_file = get_inbox_path(public_key)
    if not inbox_file.exists():
        raise HTTPException(404, "inbox not found")

    data = json.loads(inbox_file.read_text())
    if not secrets.compare_digest(data["secret_key"], secret):
        raise HTTPException(403, "bad secret")

    data["webhook_url"] = config.webhook_url
    inbox_file.write_text(json.dumps(data, indent=2))

    if config.webhook_url:
        logger.info(f"Webhook configured for {public_key[:8]}...: {config.webhook_url[:50]}...")
        return {"status": "webhook_configured", "webhook_url": config.webhook_url}
    else:
        logger.info(f"Webhook disabled for {public_key[:8]}...")
        return {"status": "webhook_disabled"}


@app.get("/inbox/{public_key}/webhook")
def get_webhook(public_key: str, secret: str):
    """Get the current webhook configuration for an inbox."""
    inbox_file = get_inbox_path(public_key)
    if not inbox_file.exists():
        raise HTTPException(404, "inbox not found")

    data = json.loads(inbox_file.read_text())
    if not secrets.compare_digest(data["secret_key"], secret):
        raise HTTPException(403, "bad secret")

    return {"webhook_url": data.get("webhook_url")}


@app.get("/inbox/{public_key}")
def inbox(public_key: str, secret: str, peek: bool = False):
    """
    Retrieve messages from an inbox.

    Requires the secret_key for authentication.
    Set peek=true to view messages without marking them as read.
    """
    inbox_file = get_inbox_path(public_key)
    if not inbox_file.exists():
        raise HTTPException(404, "inbox not found")

    data = json.loads(inbox_file.read_text())
    if not secrets.compare_digest(data["secret_key"], secret):
        raise HTTPException(403, "bad secret")

    messages = data["messages"]

    # Return messages with their current read state
    # BEFORE marking them as read in storage
    response_messages = copy.deepcopy(messages)

    if not peek:
        for m in messages:
            m["read"] = True
        inbox_file.write_text(json.dumps(data, indent=2))

    return {"messages": response_messages}


@app.delete("/inbox/{public_key}/messages/{message_id}")
def delete_message(public_key: str, message_id: str, secret: str):
    """Delete a specific message from an inbox."""
    inbox_file = get_inbox_path(public_key)
    if not inbox_file.exists():
        raise HTTPException(404, "inbox not found")

    data = json.loads(inbox_file.read_text())
    if not secrets.compare_digest(data["secret_key"], secret):
        raise HTTPException(403, "bad secret")

    original_count = len(data["messages"])
    data["messages"] = [m for m in data["messages"] if m["id"] != message_id]

    if len(data["messages"]) == original_count:
        raise HTTPException(404, "message not found")

    inbox_file.write_text(json.dumps(data, indent=2))
    return {"status": "deleted"}


@app.delete("/inbox/{public_key}/messages")
def clear_messages(public_key: str, secret: str, read_only: bool = True):
    """
    Clear messages from an inbox.

    By default only clears read messages. Set read_only=false to clear all.
    """
    inbox_file = get_inbox_path(public_key)
    if not inbox_file.exists():
        raise HTTPException(404, "inbox not found")

    data = json.loads(inbox_file.read_text())
    if not secrets.compare_digest(data["secret_key"], secret):
        raise HTTPException(403, "bad secret")

    if read_only:
        data["messages"] = [m for m in data["messages"] if not m["read"]]
    else:
        data["messages"] = []

    inbox_file.write_text(json.dumps(data, indent=2))
    return {"status": "cleared"}


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=8000)
