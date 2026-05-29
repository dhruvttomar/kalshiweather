"""
Shared position store for Condition 4 shadow decisions.
Prevents double-logging the same (city, date) decision within a session.
"""
import json, os
from datetime import date
from pathlib import Path

SHADOW_POSITIONS_FILE = Path(os.environ.get("SHADOW_POSITIONS_FILE", "shadow_positions.json"))

def load() -> dict:
    if SHADOW_POSITIONS_FILE.exists():
        return json.loads(SHADOW_POSITIONS_FILE.read_text())
    return {}

def save(positions: dict) -> None:
    SHADOW_POSITIONS_FILE.write_text(json.dumps(positions, indent=2))

def has_decision(city: str, trading_date: date) -> bool:
    pos = load()
    return city in pos and str(trading_date) in pos[city]

def record_decision(city: str, trading_date: date, record: dict) -> None:
    pos = load()
    if city not in pos:
        pos[city] = {}
    pos[city][str(trading_date)] = record
    save(pos)
