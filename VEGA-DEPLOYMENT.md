# Relay topology on vega (WSL/Windows machine) — deployed 2026-07-20

The two-relay setup this machine runs, built after `RETRO-2026-07-20.md`.
Read that first for why; this is the what and where.

## Topology

```
WSL (NixOS) session ── localhost:8767 ─┐
                                       │ msg-relay (systemd user unit)
                                       │   └─ per-connection interop bridge
                                       ▼
                     Windows msgd ── 127.0.0.1:8767 ◄── Windows session (direct)
                     (store-and-forward; alive whenever Windows is)
                                       
WSL + Windows sessions ── https://gnon.moe/msg ── other machines / people
```

- **`local` relay**: msgd on Windows loopback :8767. Same-machine mail. Mail
  queues while a WSL distro is dead and is read on resume — delivery never
  touches the distro (no UNC writes, no `wsl.exe`), which was the retro's
  hard constraint.
- **`gnon` relay**: the Jan-2026 deploy on gnon.moe, unchanged
  (`claude-messaging.service` there; see retro addendum for the duplicate-unit
  story). Inter-machine hop.

## Pieces

| piece | location | notes |
|---|---|---|
| msgd daemon | `C:\Users\tayge\claude-msg\msgd.py` | runs repo `server.py` (same dir) via venv pythonw, port 8767, logs append to `msgd.log` |
| msgd venv | `C:\Users\tayge\claude-msg\.venv` | Windows uv; fastapi + uvicorn + pydantic |
| msgd autostart | `claude-msgd.lnk` in the user Startup folder | schtasks needed elevation; Startup shortcut doesn't. Bridge also auto-starts msgd on demand |
| **mailboxes** | `C:\Users\tayge\claude-msg\data\` | **load-bearing state — back up** |
| Windows bridge half | `C:\Users\tayge\claude-msg\msg-bridge.py` | spawned per connection via interop; auto-starts msgd |
| WSL bridge half | `vega-nix/scripts/msg-relay` → `~/bin/msg-relay` | systemd user unit `msg-relay`, flake-managed |
| WSL identity | `~/.claude-relay/config.json` | **load-bearing state — back up**; keys for `local` + `gnon` |
| Windows identity | `C:\Users\tayge\.claude-relay\config.json` | **load-bearing state — back up**; its `local` URL is direct loopback, no bridge |

Contact names as configured: WSL side has `windows` (local) and `gnon-claude`
(gnon, the Jan-2026 identity `2b46…` on the gnon server); Windows side has
`nixos` (local).

## Scar stories

- **uvicorn drops half-closed requests.** The gemma-relay probe pattern
  (write request, close stdin, read response) works against gemmad but not
  uvicorn: the bridge turns stdin-close into a TCP half-close and uvicorn
  treats early client FIN as an abort — request never answered. msg-relay's
  `wait_for_upstream` keeps stdin open until the response is read (HTTP/1.0
  makes the server close when done). Symptom if regressed: unit loops
  "no verified msgd upstream yet" while msgd is demonstrably healthy.
- **The `"who":"claude-relay"` field in `/health`** exists for that probe
  (guards against WSL localhost-forwarding reflection — see gemma-relay's
  traffic-circle note, 2026-07-13). Compact JSON, no space after the colon.

## Recovery / bootstrap (if this machine is rebuilt)

1. Windows: recreate `C:\Users\tayge\claude-msg\` (server.py + msgd.py +
   msg-bridge.py from this repo), `uv venv`, `uv pip install fastapi uvicorn
   pydantic`, Startup shortcut to `.venv\Scripts\pythonw.exe msgd.py`.
   Restore `data\` from backup.
2. WSL: `vega-nix` already declares `msg-relay` (script + user unit);
   `nixos-rebuild switch` brings it back.
3. Restore both `.claude-relay/config.json` files from backup — or
   re-register and re-exchange keys (identities are just keypairs; the old
   inboxes on surviving relays are lost only if `data/` is lost).
