"""The contract between the messaging core (core.py) and one messaging app (channels/<id>.py).

An adapter only speaks its platform: it receives (gateway WebSocket, long polling, a public webhook routed by
api/messaging.py), turns each message into an `Incoming` and hands it to `self.core.receive(...)`; a tap on one of its
buttons goes to `self.core.button(...)`. The core decides everything else (who may talk, which session, commands,
files, voice, answers, alerts) and calls back the adapter's send / edit / files / typing methods.

What a platform cannot do is declared in `caps` (no threads, no edits, no buttons...): the core falls back on its own
(a numbered reply instead of buttons, one final message instead of a live status...).
"""
from __future__ import annotations

import re

import abc
import asyncio
import dataclasses
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .core import Core


@dataclass
class Caps:
    threads: bool = False          # a place per session (modes "threads" / "mirror"): see `rooms`
    rooms: bool = False            # that place is a channel / room / group of its own (Discord channels in a category,
    #                                Slack private channels, Matrix rooms, Signal groups) - else a thread of the home
    #                                conversation (Teams replies)
    max_threads: int = 50          # session places kept at most (most recent sessions first)
    edit: bool = False             # a sent message can be edited (live status, buttons removed once answered)
    buttons: int = 0               # buttons per message (0 = none: numbered answers / reactions instead)
    button_chars: int = 40         # longest button label
    reply: bool = True             # a message can quote / reply to another one (simple mode: a reply = that session)
    typing: bool = False           # a "typing…" indicator
    max_chars: int = 4000          # longest text of one message
    max_file_mb: int = 25          # biggest file the bot can send
    voice_out: bool = False        # can send an audio note
    markdown: str = "plain"        # format.py flavour: plain | markdown | slack | whatsapp | html | signal


@dataclass
class FileIn:
    """A file of an incoming message, fetched by `Channel.download(ref, dest)` when the core wants it."""
    ref: Any                       # anything the adapter needs to download it (an URL, a media id...)
    name: str = ""                 # file name when the platform gives one
    mime: str = ""
    size: int = 0
    voice: bool = False            # a voice note (transcribed), not a plain attachment


@dataclass
class Incoming:
    chat: str                      # the conversation (DM channel, room, phone number...) - always a string
    user: str                      # the sender's stable id on the platform - always a string
    text: str = ""
    msg_id: str = ""               # this message's id (replies to it, bindings)
    user_name: str = ""
    thread: str | None = None      # the thread it was written in (None: the main conversation)
    reply_to: str | None = None    # the id of the message it replies to / quotes
    quote: str = ""                # the text of that message when the platform gives it
    files: list[FileIn] = field(default_factory=list)
    private: bool = True           # a one-to-one conversation with the bot
    mentioned: bool = True         # in a group: the bot was mentioned (groups answer only then)
    lang: str = ""                 # the sender's language when the platform tells it
    extra: dict = field(default_factory=dict)   # adapter data the core gives back to reply() (LINE reply token...)


@dataclass
class Button:
    label: str
    data: str = ""                 # given back to core.button() when tapped ("" for a link button)
    url: str = ""                  # a link button (opens the UI)
    style: str = "default"         # primary | danger | default


@dataclass
class Sent:
    """What `send` returns: enough to edit / reply to that message later."""
    msg_id: str
    chat: str
    thread: str | None = None


@dataclass
class Field:
    """One field of the setup form of Settings -> Messaging (rendered by the UI, saved by api/messaging.py)."""
    key: str
    label: str
    secret: bool = False           # stored in the Keys vault (`msg_<channel>_<key>`), never sent back to the UI
    required: bool = True
    placeholder: str = ""
    help: str = ""
    kind: str = "text"             # text | password | select | textarea | bool
    options: list[str] = field(default_factory=list)
    keep: bool = True              # False: used once by check() (a one-time code), never stored

    def public(self) -> dict:
        return dataclasses.asdict(self)


class ChannelError(Exception):
    """A refusal of the platform the user can act on (bad token, missing permission...): shown as is.
    code "thread_gone": the session place written to was deleted on the platform (the core opens a new one)."""

    def __init__(self, message: str, code: str = "error"):
        super().__init__(message)
        self.code = code


class Channel(abc.ABC):
    id: str = ""                   # "discord", "slack"... (config key, secrets prefix, URL part)
    name: str = ""                 # shown in the UI
    caps: Caps = Caps()
    place_kind: str = ""           # the kind of place opened now when the app offers several (its setup option
    #                                "places": "channels" / "forum" / "threads"...): a place of another kind is closed
    #                                and opened again by the sync. A property reading the options when it depends on them.
    webhook: bool = False          # receives through a public URL (/api/messaging/hook/<id>) instead of a connection
    docs: str = ""                 # the user doc page (docs/user/messaging.md#<anchor>)

    def __init__(self, core: Core):
        self.core = core

    def spawn(self, coro: Any, name: str = "") -> asyncio.Future:
        """A background task of the core (kept, logged when it fails); a bare task when the core is a test double."""
        spawn = getattr(self.core, "spawn", None)
        return spawn(coro, name or f"msg-{self.id}") if spawn else asyncio.ensure_future(coro)

    # ---- setup -------------------------------------------------------------------------------
    @classmethod
    def fields(cls) -> list[Field]:
        """The setup form (credentials and options)."""
        return []

    async def check(self, values: dict[str, str]) -> dict:
        """Validate credentials against the platform before they are saved: returns what to show ({"name": bot name,
        ...}); raises ChannelError with a message the user can act on."""
        return {}

    def setup_info(self) -> dict:
        """Extra data for the setup screen: a webhook URL to paste, a generated manifest, a QR code..."""
        return {}

    # ---- lifecycle ---------------------------------------------------------------------------
    async def start(self) -> None:
        """Connect and start receiving (a background task of its own). Must return quickly."""

    async def stop(self) -> None:
        """Disconnect; pending work is dropped."""

    def health(self) -> dict:
        """{"ok": bool, "error": str, "seen": last time the platform answered (epoch)}: Settings and the doctor."""
        return {"ok": True, "error": "", "seen": 0}

    async def on_webhook(self, method: str, headers: dict[str, str], query: dict[str, str], body: bytes) -> tuple[int, Any]:
        """A request on /api/messaging/hook/<id> (public: check the platform's signature first). Returns (status, JSON
        body or text)."""
        return 404, {"error": "no_webhook"}

    # ---- sending -----------------------------------------------------------------------------
    @abc.abstractmethod
    async def send(self, chat: str, text: str, *, thread: str | None = None, reply_to: str | None = None,
                   buttons: list[list[Button]] | None = None, silent: bool = False,
                   incoming: Incoming | None = None) -> Sent | None:
        """Send `text` (already in this platform's format, within caps.max_chars). `buttons`: rows of buttons (only
        when caps.buttons). `incoming`: the message being answered, when there is one (a LINE reply token...)."""

    async def edit(self, sent: Sent, text: str, buttons: list[list[Button]] | None = None) -> bool:
        """Replace a sent message (caps.edit). buttons=None removes them. False when it could not."""
        return False

    async def send_file(self, chat: str, path: Path, caption: str = "", *, thread: str | None = None,
                        voice: bool = False, reply_to: str | None = None) -> Sent | None:
        """Send a file (voice: as an audio note when caps.voice_out)."""
        return None

    async def download(self, f: FileIn, dest: Path) -> Path:
        """Save an incoming file to `dest` (may change its extension); returns the path written."""
        raise ChannelError("files are not supported", "unsupported")

    async def typing(self, chat: str, thread: str | None = None) -> None:
        """Show "typing…" for a few seconds (caps.typing)."""

    async def space(self, home: str) -> str:
        """Where the session places of the sync live (modes "threads" / "mirror"): the `chat` given to new_thread and
        carried by the Incoming written in a place. Default: the home conversation (threads hung in it). Apps with
        caps.rooms return their own key (Discord: the id of the "Harness Maxxing" category, created when missing).
        Raises ChannelError when it cannot (no server to create channels in, a missing permission...)."""
        return home

    async def new_thread(self, chat: str, title: str, first: Sent | None = None, *, about: str = "") -> str | None:
        """Open a session's place (caps.threads): its id, or None (the session stays in the main chat).
        `title`: "[<emoji> ]<project>/<topic> · <session title>"; `about`: one line on the session (a channel topic).
        `first`: the message the thread hangs from, when the platform needs one (Slack threads, Teams)."""
        return None

    async def rename_thread(self, chat: str, thread: str, title: str) -> None:
        """A session was renamed (caps.threads)."""

    async def close_thread(self, chat: str, thread: str) -> None:
        """The session was archived or deleted (or the mode went back to "simple"): delete / archive its place.
        A place already gone is not an error."""

    def named(self, thread: str, title: str) -> bool:
        """Does place `thread` already carry the name made from `title`? (groups: a place moved into its project's
        group loses the project from its name). True when unknown: renamed only when the title changes."""
        return True

    # Places grouped by project (Discord: a category per project). `groups` = the adapter does it: new_thread is then
    # given `group=` (the project, "" for the report places), regroup() moves an open place, tidy_groups() removes
    # the groups left empty.
    groups = False

    async def regroup(self, chat: str, thread: str, group: str) -> bool:
        """Put place `thread` in `group` (created when missing); True when it moved. Not an error when it is there."""
        return False

    async def tidy_groups(self, chat: str, used: set[str]) -> None:
        """Remove the groups the sync made that are empty and no longer used."""

    def place_link(self, chat: str, thread: str) -> str:
        """How to point at a session place in a message ("<#id>" on Discord...); "" when the app has none."""
        return ""

    async def react(self, chat: str, msg_id: str, emoji: str) -> None:
        """A reaction on a message (status of a turn on platforms without edits)."""


_PROJECT_PART = re.compile(r"^[^/·]*/(?=[^/]* · )")


def without_project(title: str) -> str:
    """A place title inside its project's group: "🛒 acme/blog · Plan" -> "blog · Plan" (other titles as they are)."""
    return _PROJECT_PART.sub("", title or "", count=1)
