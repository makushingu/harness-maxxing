"""Messaging apps other than Telegram: Slack, Discord, WhatsApp, Signal, LINE, WeChat, Matrix, Microsoft Teams.

Telegram keeps its own bridge (maxxing/telegram, the deepest one); the others share one core (core.py: who may talk,
which session, commands, files, voice, answers, alerts) and differ only by an adapter each (channels/<id>.py, the
contract in base.py). Every app is off until the user connects it in Settings -> Messaging (or at install).
Nothing here imports the adapters at import time: a server that uses none of them loads none of them.
"""
from __future__ import annotations

import importlib

# id -> (display name, module under channels/). Order = the order of Settings -> Messaging (after Telegram).
CHANNELS: dict[str, tuple[str, str]] = {
    "whatsapp": ("WhatsApp", "whatsapp"),
    "discord": ("Discord", "discord"),
    "slack": ("Slack", "slack"),
    "signal": ("Signal", "signal"),
    "teams": ("Microsoft Teams", "teams"),
    "matrix": ("Matrix", "matrix"),
    "line": ("LINE", "line"),
    "wechat": ("WeChat", "wechat"),
}
CHANNEL_IDS = tuple(CHANNELS)


def adapter_class(cid: str):
    """The Channel subclass of `cid` (ImportError / KeyError when unknown)."""
    _, mod = CHANNELS[cid]
    m = importlib.import_module(f".channels.{mod}", __package__)
    return m.ADAPTER
