"""Claude CLI status, authentication and defaults. See docs/dev/API.md#claude."""
from __future__ import annotations

import asyncio
import json
import os
import shutil
import re
import subprocess
import time
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from .. import claude_auth, claude_models, claude_update, config
from ..security import require_auth
from .. import engines
from ..engines import accounts, claude_code
from ..sessions import service, spawn

router = APIRouter(prefix="/api/claude", tags=["claude"], dependencies=[Depends(require_auth)])

TEST_MODEL = "haiku"          # Claude Code's name for its newest Haiku
TEST_PROMPT = "Reply with the single word: ok"
TEST_TIMEOUT_S = 90
PERMISSION_MODES = ("bypass", "sandbox", "acceptEdits", "default", "ask")
SECRET_FOR = {"oauth_token": "claude_oauth_token", "api_key": "anthropic_api_key"}
_version_cache: dict[str, tuple[float, str | None]] = {}


# ---- detection -----------------------------------------------------------------------------
def _resolved_bin() -> str | None:
    b = claude_code.claude_bin()
    if os.path.isabs(b):
        return b if os.access(b, os.X_OK) else None
    return shutil.which(b, path=spawn.base_env()["PATH"])


def claude_version() -> str | None:
    """`claude --version` (cached per binary mtime)."""
    b = _resolved_bin()
    if not b:
        return None
    try:
        key = f"{b}:{os.stat(b).st_mtime}"
    except OSError:
        return None
    if key in _version_cache:
        return _version_cache[key][1]
    try:
        r = subprocess.run([b, "--version"], capture_output=True, text=True, timeout=20, env=spawn.base_env())
        v = (r.stdout.strip().split() or [None])[0] if r.returncode == 0 else None
    except (OSError, subprocess.TimeoutExpired):
        v = None
    _version_cache[key] = (time.time(), v)
    return v


def auth_status() -> dict:
    """{ok, method, detail, checked_at, error} - see maxxing/claude_auth.py (real-call based)."""
    return claude_auth.status()


# ---- test call -----------------------------------------------------------------------------
def run_test(model: str = TEST_MODEL, source: str = "test", timeout_s: int = TEST_TIMEOUT_S) -> dict:
    """Real one-line call through the CLI -> {ok, model, ms, error?} (also remembered)."""
    t0 = time.time()
    out: dict = {"ok": False, "model": model, "ms": 0}
    b = _resolved_bin()
    if not b:
        out["error"] = "Claude Code is not installed"
        return _remember(out, source)
    cwd = config.state_dir("claude-test")
    try:
        r = subprocess.run([b, "-p", "--output-format", "json", "--model", model], input=TEST_PROMPT,
                           capture_output=True, text=True, timeout=timeout_s, cwd=cwd,
                           env=claude_code.claude_env(None, "default"))
    except subprocess.TimeoutExpired:
        out.update(ms=int((time.time() - t0) * 1000), error=f"No answer within {timeout_s} s")
        return _remember(out, source)
    except OSError as e:
        out.update(error=str(e))
        return _remember(out, source)
    out["ms"] = int((time.time() - t0) * 1000)
    try:
        data = json.loads(r.stdout.strip().splitlines()[-1]) if r.stdout.strip() else {}
    except ValueError:
        data = {}
    data = data if isinstance(data, dict) else {}       # a last line of null, 42 or [1]: no answer
    text = str(data.get("result") or "")
    if r.returncode == 0 and not data.get("is_error") and text.strip():
        out["ok"] = True
        mu = data.get("modelUsage")
        if isinstance(mu, dict) and mu:
            out["model"] = next(iter(mu))
    else:
        out["error"] = (text or r.stderr or r.stdout or f"exit code {r.returncode}").strip()[-400:]
    return _remember(out, source, data.get("credential_expires_at"))


def _remember(out: dict, source: str, ends: object = None) -> dict:
    """Record the outcome. A background check only flips the state on a real sign-in error
    (a timeout or a network glitch is not "signed out"); an explicit test always does."""
    err = out.get("error")
    if out["ok"]:
        claude_auth.record(True, None, source, ends)
    elif source == "test" or claude_auth.detect(err):
        claude_auth.record(False, claude_auth.detect(err) or err, source)
    return out


# ---- background verification -----------------------------------------------------------------
CHECK_POLL_S = 600
CHECK_TIMEOUT_S = 60
_task: asyncio.Task | None = None
_last_attempt = 0.0


def check_now() -> dict | None:
    """One background verification if due (no real call in the last 6 h, none attempted here
    in the last 6 h); returns the test result or None when nothing was done."""
    global _last_attempt
    if (time.time() - _last_attempt < claude_auth.CHECK_EVERY_S or not claude_auth.needs_check()
            or not _resolved_bin()):
        return None
    _last_attempt = time.time()
    return run_test(source="check", timeout_s=CHECK_TIMEOUT_S)


async def _checker() -> None:
    await asyncio.sleep(float(os.environ.get("MAXXING_AUTH_CHECK_DELAY", "5")))
    while True:
        try:
            await asyncio.to_thread(check_now)
        except Exception:
            pass
        await asyncio.sleep(CHECK_POLL_S)


async def startup() -> None:
    global _task
    if os.environ.get("MAXXING_AUTH_CHECK", "1") != "0":
        _task = asyncio.create_task(_checker())
    claude_update.start()
    claude_models.start()


async def shutdown() -> None:
    global _task
    if _task:
        _task.cancel()
        _task = None
    claude_update.stop()
    claude_models.stop()


# ---- endpoints -----------------------------------------------------------------------------
@router.get("/status")
async def status():
    cfg = config.load_config()
    version = await asyncio.to_thread(claude_version)
    return {"installed": bool(await asyncio.to_thread(_resolved_bin)), "version": version,
            "auth": await asyncio.to_thread(auth_status),
            "default_model": cfg.get("default_model") or "",
            "subagent_model": cfg.get("subagent_model") or "",
            "permission_mode": cfg.get("permission_mode") or "bypass",
            "auto_compact_tokens": config.int_setting(cfg, "auto_compact_tokens"),
            "idle_compact_tokens": config.int_setting(cfg, "idle_compact_tokens"),
            "idle_compact_after_s": config.int_setting(cfg, "idle_compact_after_s"),
            "smart_resume_tokens": config.int_setting(cfg, "smart_resume_tokens"),
            "protect_secrets": bool(cfg.get("protect_secrets", True)),
            "short_titles": bool(cfg.get("short_titles", True)),
            "short_titles_model": bool(cfg.get("short_titles_model", True)),
            "auto_update": await asyncio.to_thread(claude_update.public),
            "models": await asyncio.to_thread(service.models)}


_auth_lock = asyncio.Lock()


class AuthIn(BaseModel):
    kind: Literal["oauth_token", "api_key"]
    value: str


@router.post("/auth")
async def set_auth(body: AuthIn):
    value = body.value.strip()
    # printable ASCII only: a NUL byte made every turn fail to start, a lone surrogate could not be stored
    if len(value) < 10 or any(c.isspace() for c in value) or not (value.isascii() and value.isprintable()):
        raise HTTPException(400, detail={"error": "invalid", "message": "This does not look like a token"})
    async with _auth_lock:                              # two saves at once never restore each other's credential
        before = {name: config.get_secret(name) for name in SECRET_FOR.values()}
        # one stored credential at a time
        config.set_secrets({name: value if kind == body.kind else None for kind, name in SECRET_FOR.items()})
        try:
            res = await asyncio.to_thread(run_test)
        except Exception:                               # the test itself broke: never keep an unchecked credential
            config.set_secrets({name: v or None for name, v in before.items()})
            claude_auth.forget()
            raise
        if not res["ok"] and any(before.values()):      # a token that fails its test: the one stored before stays
            config.set_secrets({name: v or None for name, v in before.items()})
            claude_auth.forget()
    if res["ok"] and body.kind == "oauth_token":
        try:                                            # a new account after "Add an account", else the same one
            await asyncio.to_thread(accounts.signed_in, engines.DEFAULT)
        except Exception:  # noqa: BLE001 - the sign-in itself worked
            pass
    return {"ok": res["ok"], **({"error": res["error"]} if not res["ok"] else {})}


@router.delete("/auth")
async def delete_auth():
    for name in SECRET_FOR.values():
        config.set_secret(name, None)
    claude_auth.forget()
    return {"ok": True}


@router.post("/test")
async def test():
    return await asyncio.to_thread(run_test)


MODEL_RE = config.MODEL_RE


class SettingsIn(BaseModel):
    default_model: str | None = None
    subagent_model: str | None = None
    permission_mode: str | None = None
    auto_compact_tokens: int | None = Field(None, ge=0, le=2_000_000)
    idle_compact_tokens: int | None = Field(None, ge=0, le=2_000_000)
    idle_compact_after_s: int | None = Field(None, ge=300, le=7 * 86400)
    smart_resume_tokens: int | None = Field(None, ge=0, le=2_000_000)
    protect_secrets: bool | None = None
    short_titles: bool | None = None
    short_titles_model: bool | None = None
    claude_auto_update: bool | None = None


@router.put("/settings")
async def settings(body: SettingsIn):
    changes: dict = {}
    if body.default_model is not None:
        model = body.default_model.strip()
        if model and not MODEL_RE.fullmatch(model):     # a NUL or a newline here broke every new session
            raise HTTPException(400, detail={"error": "invalid",
                                             "message": "default_model: a model id such as claude-opus-5-5"})
        changes["default_model"] = model
    if body.subagent_model is not None:
        sub = body.subagent_model.strip()
        if sub and not MODEL_RE.fullmatch(sub):
            raise HTTPException(400, detail={"error": "invalid",
                                             "message": "subagent_model: a model id or alias such as sonnet"})
        changes["subagent_model"] = sub
    if body.permission_mode is not None:
        if body.permission_mode not in PERMISSION_MODES:
            raise HTTPException(400, detail={"error": "invalid",
                                             "message": "permission_mode: bypass, sandbox, acceptEdits, default or ask"})
        changes["permission_mode"] = body.permission_mode
    for key in ("auto_compact_tokens", "idle_compact_tokens", "idle_compact_after_s", "smart_resume_tokens",
                "protect_secrets", "short_titles", "short_titles_model", "claude_auto_update"):
        if getattr(body, key) is not None:
            changes[key] = getattr(body, key)
    if "permission_mode" in changes:
        # a mode is chosen (full access too, the default, which _chosen never writes): the install's sandbox
        # fallback warning is answered - a key taken out of the config is not written back
        with config._lock:                # noqa: SLF001 - one writer at a time, as update_config
            cfg = config.load_config()
            cfg.pop("sandbox_fallback", None)
            cfg.update(changes)
            config.save_config(cfg)
    elif changes:
        config.update_config(**changes)
    return {"ok": True}
