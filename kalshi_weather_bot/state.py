"""
Persistent state for the bot: open positions and condition-3 dedup.
Stored in STATE_FILE (from env STATE_FILE or ./bot_state.json).
On startup, reconcile _positions against live Kalshi positions endpoint.
"""
import json
import os
from pathlib import Path

STATE_FILE = Path(os.environ.get("STATE_FILE", "bot_state.json"))


def load_state() -> dict:
    if STATE_FILE.exists():
        return json.loads(STATE_FILE.read_text())
    return {"positions": {}, "condition3_attempted": []}


def save_state(positions: dict, condition3_attempted: set) -> None:
    STATE_FILE.write_text(json.dumps({
        "positions": positions,
        "condition3_attempted": list(condition3_attempted),
    }, indent=2))
