"""`maxxing local-models` - the AI models that run on this server (the Local models page), from a terminal.

    maxxing local-models status [--json]     every model found (text, vision, embeddings, image, transcript, tts, video), the address, the keys
    maxxing local-models url                 the address to give an OpenAI / Anthropic client (+ the local one)
    maxxing local-models key                 the default API key (also in the Keys vault: $LOCAL_MODELS_API_KEY)
    maxxing local-models key new NAME        another key (shown once)
    maxxing local-models key revoke ID       a key stops working
    maxxing local-models server add URL      serve the models of an OpenAI-compatible server the scan does not find
    maxxing local-models server rm URL       stop serving it
    maxxing local-models enable|disable      switch the feature on / off (as Settings -> Features)

Engines and models are installed with their own tools (ollama pull, LocalAI's API...): skill maxxing-local-models.
"""
from __future__ import annotations

import asyncio
import json
import sys

from . import cli


def _configure(p) -> None:
    sub = p.add_subparsers(dest="cmd")
    s = sub.add_parser("status", help="the models found, the address and the keys")
    s.add_argument("--json", action="store_true")
    sub.add_parser("url", help="the address of the models (OpenAI and Anthropic clients)")
    s = sub.add_parser("key", help="the default API key; `key new NAME`, `key revoke ID`")
    s.add_argument("action", nargs="?", choices=["show", "new", "revoke"], default="show")
    s.add_argument("arg", nargs="?", default="")
    s = sub.add_parser("server", help="`server add URL` / `server rm URL`: an OpenAI-compatible server to serve")
    s.add_argument("action", choices=["add", "rm"])
    s.add_argument("url")
    sub.add_parser("enable", help="switch the feature on (Settings -> Features)")
    sub.add_parser("disable", help="switch the feature off")


def _size(n: int) -> str:
    return f"{n / 1e9:.1f} GB" if n >= 1e8 else (f"{n / 1e6:.0f} MB" if n else "")


def _handler(a) -> int:
    from . import config, local_models as lm
    cmd = a.cmd or "status"
    if cmd in ("enable", "disable"):
        config.update_config(local_models_feature=cmd == "enable")
        if cmd == "enable":
            lm.ensure_default_key()
        print("Local models: " + ("on (the Local models page)" if cmd == "enable" else "off"))
        return 0
    if not lm.enabled():
        print("Local models are off: `maxxing local-models enable` (or Settings -> Features)", file=sys.stderr)
        return 1
    if cmd == "status":
        st = asyncio.run(lm.status())
        if a.json:
            print(json.dumps(st, indent=2))
            return 0
        print(f"Address: {st['url'] or '(no public URL: Settings -> General)'}")
        print(f"On this server: {st['local_url']}")
        print(f"Models ({len(st['models'])}):")
        for m in st["models"]:
            extra = " · ".join(x for x in (m["params"], m["quant"], _size(m["size"]), "loaded" if m["loaded"] else "", "used by Harness" if m.get("used") else "") if x)
            print(f"  {m['id']:<36} {m.get('kind', 'text'):<10} {m['source']:<20} {extra}")
        for s in st["servers"]:
            if s["added"] and not s["ok"]:
                print(f"  ! {s['base']} is not answering")
        print(f"Keys ({len(st['keys'])}): " + ", ".join(f"{k['name']} (…{k['hint']}, {k['id']})" for k in st["keys"]))
        return 0
    if cmd == "url":
        u = lm.urls()
        print(u["url"] or "(no public URL: set it in Settings -> General)")
        print(f"on this server: {u['local_url']}")
        return 0
    if cmd == "key":
        lm.ensure_default_key()
        if a.action == "show":
            v = lm.default_key_value()
            if not v:
                print("The default key is no longer in the vault: Local models page -> Access -> New default key",
                      file=sys.stderr)
                return 1
            print(v)
            return 0
        if a.action == "new":
            try:
                _, v = lm.create_key(a.arg or "key")
            except ValueError:
                print(f"{lm.MAX_KEYS} keys at most: revoke one first", file=sys.stderr)
                return 1
            print(v)
            print("(shown once: keep it now)", file=sys.stderr)
            return 0
        if not lm.revoke_key(a.arg):
            print("No such key (`maxxing local-models status` lists them)", file=sys.stderr)
            return 1
        print("Revoked")
        return 0
    if cmd == "server":
        try:
            url = lm.clean_backend(a.url)
        except ValueError:
            print("An address: http(s)://host:port of an OpenAI-compatible server", file=sys.stderr)
            return 2
        have = lm.backends()
        try:
            lm.set_backends([*have, url] if a.action == "add" else [u for u in have if u != url])
        except ValueError:
            print("This server's own address cannot be added as an engine", file=sys.stderr)
            return 2
        print(("Added: " if a.action == "add" else "Removed: ") + url)
        return 0
    return 2


cli.register("local-models", "the AI models of this server: scan, one address and API keys",
             _configure, _handler)
