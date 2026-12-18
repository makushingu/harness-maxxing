"""Claude Code in `maxxing doctor` and `maxxing status`: its CLI (installed, starts, behind its latest release) and
its sign-in (stored token, key, CLI sign-in; `--live` asks it one word). Given by the driver's `doctor()` and
`account()` (engines/claude_code.py): nothing outside this package calls these by name."""
from __future__ import annotations

import os
import re
import shutil
import time
from datetime import datetime
from pathlib import Path

from maxxing import config, crons
from maxxing.cmd_core import FAIL, INFO, OK, WARN, _c, home, run


def claude_bin() -> str | None:
    found = os.environ.get("MAXXING_CLAUDE_BIN") or shutil.which("claude")
    if found:
        return found
    return next((str(p) for p in (home() / ".local" / "bin" / "claude", Path("/usr/local/bin/claude")) if p.exists()),
                None)


def sign_in() -> tuple[str | None, str]:
    """-> (method, detail). method None = not signed in."""
    if config.get_secret("claude_oauth_token"):
        return "oauth_token", "long-lived token stored in Harness Maxxing"
    if config.get_secret("anthropic_api_key"):
        return "api_key", "API key stored in Harness Maxxing"
    if os.environ.get("CLAUDE_CODE_OAUTH_TOKEN"):
        return "oauth_token", "CLAUDE_CODE_OAUTH_TOKEN in the environment"
    if os.environ.get("ANTHROPIC_API_KEY"):
        return "api_key", "ANTHROPIC_API_KEY in the environment"
    cred = config.claude_dir() / ".credentials.json"
    if cred.is_file():
        return "credentials", f"Claude CLI sign-in ({cred})"
    return None, "no token, API key or CLI sign-in found"


def check_cli() -> Check:
    b = claude_bin()
    if not b:
        return _c("claude_cli", FAIL, "Claude Code CLI not installed", "",
                  "maxxing deps update claude  (the pinned build, checked by its sha256)")
    code, out = run([b, "--version"], timeout=20)
    if code != 0:
        return _c("claude_cli", FAIL, "Claude Code CLI does not start", out.strip()[:200], f"run `{b} --version`")
    return _c("claude_cli", OK, f"Claude Code {out.strip().splitlines()[0] if out.strip() else ''}".strip(), b)


def check_version(fetch: bool = True) -> Check | None:
    """Claude Code behind its latest release (its own auto-update may be off): updates carry security fixes."""
    b = claude_bin()
    if not b or not fetch:
        return None
    from maxxing import depcheck
    code, out = run([b, "--version"], timeout=20)
    installed = (re.findall(r"\d+\.\d+\.\d+", out) or [""])[0] if code == 0 else ""
    latest = depcheck.claude_latest()
    if not installed or not latest:
        return None
    n = depcheck.claude_behind(installed, latest)
    if not n:
        return _c("claude_version", OK, f"Claude Code {installed} is the latest release")
    from maxxing import claude_update
    if claude_update.enabled():
        last = claude_update.load().get("last") or {}
        why = (f"the automatic update failed: {last.get('error')}" if last.get("ok") is False and last.get("to") == latest
               else "the server updates it by itself when nothing has run for 10 min (Settings -> Engine -> Claude Code)")
    else:
        why = "releases carry fixes, security ones included; automatic update is off (Settings -> Engine -> Claude Code)"
    return _c("claude_version", INFO, f"Claude Code {installed}, {latest} available ({n} release(s) behind)",
              why[:300], f"{b} update   (then maxxing doctor --live)")


def check_auth(live: bool = False) -> Check:
    method, detail = sign_in()
    if not method:
        from maxxing import engines, providers
        cfg = config.load_config()
        via = engines.provider_of(engines.settings_of(cfg, "claude-code")["model"])
        if via and providers.connected(cfg, via):        # as claude_code.info: its turns go through that provider
            return _c("claude_auth", OK, f"Claude Code runs through {via} (no Claude account)",
                      "its default model is a model of that provider")
        return _c("claude_auth", FAIL, "Claude is not signed in", detail,
                  "run `claude setup-token` (any machine with a browser) and paste the token in "
                  "Settings -> Engine -> Claude Code, or set an API key there")
    if not live:
        from maxxing import claude_auth as ca
        st = ca.status()
        if st["method"] == method and not st["ok"]:
            return _c("claude_auth", FAIL, "Claude sign-in expired", st.get("error") or st["detail"],
                      "run `claude` then /login on the server, or `claude setup-token` and paste the token "
                      "in Settings -> Engine -> Claude Code (`maxxing doctor --live` re-tests)")
        ends = ca.ending(st) if st["method"] == method else None
        if ends:
            return _c("claude_auth", WARN, f"Claude sign-in ends on {ends}", detail,
                      "run `claude` then /login on the server again, or `claude setup-token` and paste the "
                      "long-lived token in Settings -> Engine -> Claude Code")
        when = (f", verified {datetime.fromtimestamp(st['checked_at'], crons.tz()).strftime('%Y-%m-%d %H:%M')}"
                if st["method"] == method and st.get("checked_at") else ", not verified yet")
        return _c("claude_auth", OK, f"Claude auth: {method}{when}", detail)
    b = claude_bin()
    from . import claude_code
    env = dict(os.environ)
    claude_code.config_env(env)                   # the folder of Claude Code the turns use (config claude_dir)
    env.update(claude_code.credentials_env())
    t0 = time.time()
    # an empty folder of its own, under the state folder: in /tmp any local account could leave project settings
    # (hooks) or a CLAUDE.md that this call, made as root with the Claude sign-in, would load
    import tempfile
    cwd = tempfile.mkdtemp(prefix="doctor-live-", dir=config.STATE if config.STATE.is_dir() else None)
    try:
        code, out = run([b or "claude", "-p", "Reply with the single word: ok"], timeout=120, cwd=cwd, env=env)
    finally:
        shutil.rmtree(cwd, ignore_errors=True)
    from maxxing import claude_auth as ca
    if code == 0 and "ok" in out.lower():
        ca.record(True, None, "check")
        return _c("claude_auth", OK, f"Claude auth: {method} (live test {time.time() - t0:.1f}s)", detail)
    auth_err = ca.detect(out)
    if auth_err:
        ca.record(False, auth_err, "check")
        return _c("claude_auth", FAIL, "Claude sign-in expired", auth_err,
                  "run `claude` then /login on the server, or `claude setup-token` and paste the token "
                  "in Settings -> Engine -> Claude Code")
    return _c("claude_auth", FAIL, f"Claude auth: {method} but the test call failed", out.strip()[-300:],
              "renew the token (`claude setup-token`) or check the API key in Settings -> Engine -> Claude Code")
