"""First-login wizard progress. See docs/dev/API.md#onboarding.

Every check is cheap (no network call): the wizard polls it after each step.
"""
from __future__ import annotations

import asyncio

from fastapi import APIRouter, Depends

from .. import bus, config, register, security, workspace
from ..security import require_auth
from .claude import auth_status

from ..messaging import CHANNEL_IDS as _MSG_APPS

router = APIRouter(prefix="/api/onboarding", tags=["onboarding"], dependencies=[Depends(require_auth)])


def steps(cfg: dict | None = None) -> dict:
    cfg = config.load_config() if cfg is None else cfg
    try:
        has_topic = workspace.has_topic()
    except OSError:
        has_topic = False
    return {"password": security.password_is_set(),
            "claude": bool(auth_status()["ok"]),
            "workspace": has_topic,
            "telegram": bool((cfg.get("telegram") or {}).get("chat_id"))
            or any(((cfg.get("messaging") or {}).get(c) or {}).get("owners") for c in _MSG_APPS),   # any messaging app
            "backup": bool((cfg.get("backup") or {}).get("repo")),
            "profile": bool(register.settings()["asked"])}


@router.get("")
async def get_onboarding():
    cfg = await asyncio.to_thread(config.load_config)
    return {"completed": bool(cfg.get("onboarding_completed")), "steps": await asyncio.to_thread(steps, cfg)}


def _enable_pending_jobs() -> list[str]:
    """Claude signed in: the default jobs that wait for it (Memory compaction) are turned on, once."""
    if not auth_status()["ok"]:
        return []
    from .. import cmd_core
    return cmd_core.enable_pending_jobs()


@router.post("/complete")
async def complete():
    config.update_config(onboarding_completed=True)
    enabled = await asyncio.to_thread(_enable_pending_jobs)
    bus.invalidate("health")
    if enabled:
        bus.invalidate("crons")
    return {"ok": True, "jobs_enabled": enabled}
