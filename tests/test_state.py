"""Tests for persistent bot state."""
import importlib

import kalshi_weather_bot.state as state_mod


def test_save_and_load_roundtrip(tmp_path, monkeypatch):
    state_file = tmp_path / "bot_state.json"
    monkeypatch.setenv("STATE_FILE", str(state_file))
    # Reload module so STATE_FILE picks up the env override.
    importlib.reload(state_mod)

    positions = {"NYC": {"KXHIGHNY-26MAY28-T85": 42}}
    attempted = {"c3_NYC", "c3_Boston"}
    state_mod.save_state(positions, attempted)

    loaded = state_mod.load_state()
    assert loaded["positions"] == positions
    assert set(loaded["condition3_attempted"]) == attempted


def test_load_state_missing_file(tmp_path, monkeypatch):
    monkeypatch.setenv("STATE_FILE", str(tmp_path / "does_not_exist.json"))
    importlib.reload(state_mod)
    loaded = state_mod.load_state()
    assert loaded == {"positions": {}, "condition3_attempted": []}
