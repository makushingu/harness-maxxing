"""`maxxing local-models` - the AI models that run on this server (Settings -> Local models), from a terminal.

    maxxing local-models status [--json]     Ollama, the models found, the address and the keys
    maxxing local-models url                 the address to give an OpenAI / Anthropic client (+ the local one)
    maxxing local-models key                 the default API key (also in the Keys vault: $LOCAL_MODELS_API_KEY)
    maxxing local-models key new NAME        another key (shown once)
    maxxing local-models key revoke ID       a key stops working
    maxxing local-models pull NAME           download a model with Ollama (a name of ollama.com/library)
    maxxing local-models rm NAME             remove an Ollama model
    maxxing local-models install             install Ollama (Linux, root), or print the command to run
    maxxing local-models enable|disable      switch the feature on / off (as Settings -> Features)
"""
from __future__ import annotations

import asyncio
import json
import sys
import time

from . import cli


def _configure(p) -> None:
    sub = p.add_subparsers(dest="cmd")
    s = sub.add_parser("status", help="Ollama, the models found, the address and the keys")
    s.add_argument("--json", action="store_true")
    sub.add_parser("url", help="the address of the models (OpenAI and Anthropic clients)")
    s = sub.add_parser("key", help="the default API key; `key new NAME`, `key revoke ID`")
    s.add_argument("action", nargs="?", choices=["show", "new", "revoke"], default="show")
    s.add_argument("arg", nargs="?", default="")
    s = sub.add_parser("pull", help="download a model with Ollama")
    s.add_argument("name")
    s = sub.add_parser("rm", help="remove an Ollama model")
    s.add_argument("name")
    sub.add_parser("install", help="install Ollama (Linux, root) or print the command")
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
        print("Local models: " + ("on (Settings -> Local models)" if cmd == "enable" else "off"))
        return 0
    if not lm.enabled():
        print("Local models are off: `maxxing local-models enable` (or Settings -> Features)", file=sys.stderr)
        return 1
    if cmd == "status":
        st = asyncio.run(lm.status())
        if a.json:
            print(json.dumps(st, indent=2))
            return 0
        o = st["ollama"]
        print("Ollama: " + (f"running ({o['version']})" if o["running"] else "installed, not running" if o["installed"]
                            else "not installed (`maxxing local-models install`)"))
        print(f"Address: {st['url'] or '(no public URL: Settings -> General)'}")
        print(f"On this server: {st['local_url']}")
        print(f"Models ({len(st['models'])}):")
        for m in st["models"]:
            extra = " · ".join(x for x in (m["params"], m["quant"], _size(m["size"]), "loaded" if m["loaded"] else "") if x)
            print(f"  {m['id']:<36} {m['source']:<20} {extra}")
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
                print("The default key is no longer in the vault: Settings -> Local models -> New default key",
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
    if cmd in ("pull", "rm"):
        try:
            name = lm.clean_model_name(a.name)
        except ValueError:
            print("A model name of the Ollama library, like llama3.2:3b", file=sys.stderr)
            return 2
        if cmd == "rm":
            ok = asyncio.run(lm.delete(name))
            print("Removed" if ok else "Ollama could not remove it", file=sys.stdout if ok else sys.stderr)
            return 0 if ok else 1
        return _pull(lm, name)
    if cmd == "install":
        out = lm.start_install()
        if out.get("manual"):
            print(f"Run as root on this server:\n  {out['command']}\n(macOS: {out['download']})")
            return 0
        if out["error"]:
            print(out["error"], file=sys.stderr)
            return 1
        print("Installing Ollama (a minute or two): `maxxing local-models status` tells when it runs")
        return 0
    return 2


def _pull(lm, name: str) -> int:
    async def run() -> dict:
        task = asyncio.create_task(lm.pull(name))
        while not task.done():
            st = lm.pulls().get(name) or {}
            pct = f" {st['completed'] * 100 // st['total']}%" if st.get("total") else ""
            print(f"\r{st.get('status', 'starting')}{pct}".ljust(60), end="", flush=True)
            await asyncio.sleep(0.5)
        print()
        return lm.pulls().get(name) or {}
    st = asyncio.run(run())
    if st.get("error"):
        print(st["error"], file=sys.stderr)
        return 1
    print(f"{name}: ready ({time.strftime('%H:%M')})")
    return 0


cli.register("local-models", "the AI models of this server behind one address and API keys (Ollama & co.)",
             _configure, _handler)
