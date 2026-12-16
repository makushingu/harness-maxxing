"""General settings stored in config.json. See docs/dev/API.md#settings--secrets."""
from __future__ import annotations

import asyncio
import re
from pathlib import Path
from typing import Literal, Optional
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field, StrictFloat, StrictInt

from .. import budget, bus, config, crons, memory, profile_photo, usage_alerts
from ..engines import accounts
from ..security import require_auth
from ..sessions import limitretry
from ..vault import _is_text as _utf8

router = APIRouter(prefix="/api/settings", tags=["settings"], dependencies=[Depends(require_auth)])

KEYS = ("timezone", "language", "public_url", "files_root", "presentation_default", "usage_widget", "tasks_page", "git_page", "infra_page", "team_page", "agents_page", "mail_page", "browser_feature", "devices_feature", "local_models_feature", "accounts_feature", "jarvis_feature", "screenshot_button",
        "maxxing_mode", "memory_max_lines", "archive_keep_days", "cpu_priorities", "result_line_hidden", "donation_hidden", "sidebar_order", "sidebar_hidden", "sidebar_added", "apps_layout", "app_icons", "nav_badges_hidden",
        "daily_budget_usd", "daily_budget_hard", "limit_retry", "limit_retry_delay_s", "session_limit_retry", "alert_spend_factor", "alert_turn_usd", "alert_tool_errors", "plan_alert_pct", "account_auto_switch")
RESULT_FIELDS = ("model", "duration", "cost", "tokens", "cache")   # parts of the line under each answer
BADGE_PAGES = ("/", "/sessions", "/team", "/agents")                 # sidebar entries with a counter badge
SIDEBAR_OPT_IN = ("/settings",)                                         # pages out of the sidebar list until the user adds them
# on / off settings, off by default (code_mode is read-only here: /api/term/enable|disable)
FLAGS = ("presentation_default", "usage_widget", "tasks_page", "git_page", "code_mode", "infra_page", "team_page",
         "agents_page", "mail_page", "browser_feature", "devices_feature", "local_models_feature", "accounts_feature", "jarvis_feature",
         "maxxing_mode", "donation_hidden", "daily_budget_hard", "screenshot_button")
_ROUTE = re.compile(r"^/(x/[a-z0-9][a-z0-9-]{0,47}|[a-z0-9-]{0,40})\Z")   # a page (/sessions) or a pinned extension page (/x/<id>)
_URL = config.PUBLIC_URL_RE


class AppGroupIn(BaseModel):
    id: str = Field(pattern=r"^[a-z0-9][a-z0-9-]{0,39}$")
    title: str = Field(default="", max_length=60)    # "" for the two base groups (Features, Extensions)
    kind: Literal["features", "extensions"] = "features"   # the section it belongs to: apps never mix between the two
    items: list[str] = Field(default_factory=list, max_length=80)   # page routes (/files) and extension pages (/x/<id>)


class SettingsIn(BaseModel):
    timezone: Optional[str] = None
    language: Optional[Literal["en", "fr", "es", "de", "it", "pt", "zh", "ja"]] = None
    public_url: Optional[str] = None
    files_root: Optional[str] = None
    presentation_default: Optional[bool] = None
    usage_widget: Optional[bool] = None
    tasks_page: Optional[bool] = None
    git_page: Optional[bool] = None
    infra_page: Optional[bool] = None
    team_page: Optional[bool] = None
    agents_page: Optional[bool] = None
    maxxing_mode: Optional[bool] = None
    mail_page: Optional[bool] = None
    browser_feature: Optional[bool] = None
    devices_feature: Optional[bool] = None
    local_models_feature: Optional[bool] = None
    accounts_feature: Optional[bool] = None       # Settings -> Features: Accounts (the Hub)
    jarvis_feature: Optional[bool] = None
    screenshot_button: Optional[bool] = None      # Settings -> Features: the sidebar Screenshot button (PNG download)
    memory_max_lines: Optional[int] = None
    archive_keep_days: Optional[StrictInt] = None  # Settings -> Trash: archived sessions older than this go to the trash, 0 = never
    result_line_hidden: Optional[list[Literal[RESULT_FIELDS]]] = None  # type: ignore[valid-type]
    donation_hidden: Optional[bool] = None
    cpu_priorities: Optional[bool] = None         # Settings -> System: the UI first when the processor is full
    sidebar_order: Optional[list[str]] = None     # routes of the sidebar pages, in the order the user dragged them
    apps_layout: Optional[list[AppGroupIn]] = Field(default=None, max_length=30)  # Apps panel: its groups and order
    app_icons: Optional[dict[str, str]] = None    # Apps panel: an app's own icon (route -> icon name, emoji or image), everywhere
    sidebar_hidden: Optional[list[str]] = None    # Apps panel: pages taken off the sidebar (routes), still opened from the panel
    sidebar_added: Optional[list[str]] = None     # Apps panel: pages out of the sidebar by default put in it (only /settings)
    nav_badges_hidden: Optional[list[Literal[BADGE_PAGES]]] = None  # type: ignore[valid-type]  # Features: pages whose badge is off
    # strict: a JSON true is not 1 (a budget of $1, a delay of 1 s)
    daily_budget_usd: Optional[StrictFloat] = None  # Settings -> Usage: dollars a day for the whole server, 0 = none
    daily_budget_hard: Optional[bool] = None      # ...once reached, the owner's messages and Run now stop too
    limit_retry: Optional[bool] = None            # Settings -> Usage: a run stopped by the usage limit starts again
    limit_retry_delay_s: Optional[StrictInt] = None  # ...this many seconds after the reset (0-3600)
    session_limit_retry: Optional[bool] = None    # ...and a turn of the owner's sessions too (off by default)
    alert_spend_factor: Optional[StrictFloat] = None  # Settings -> Usage -> Alerts: today = N usual days, 0 = off
    alert_turn_usd: Optional[StrictFloat] = None      # ...one turn costs at least this, 0 = off
    alert_tool_errors: Optional[bool] = None          # ...most tool calls of a turn failed
    account_auto_switch: Optional[bool] = None    # Settings -> Providers: a usage limit switches to another account
    plan_alert_pct: Optional[StrictInt] = None        # ...a window of the Claude plan is this % used (1-100, 0 = off)


def _err(code: str, msg: str) -> HTTPException:
    return HTTPException(400, detail={"error": code, "message": msg})


def current() -> dict:
    cfg = config.load_config()
    hidden = cfg.get("result_line_hidden")
    hidden = hidden if isinstance(hidden, list) else []       # a hand-edited value of another type: nothing hidden
    return {"timezone": cfg.get("timezone") or "UTC", "language": config.language(cfg.get("language")),
            "public_url": cfg.get("public_url") or "", "files_root": cfg.get("files_root") or "/root",
            **{k: bool(cfg.get(k)) for k in FLAGS},
            "daily_budget_usd": budget.limit(),
            "limit_retry": crons.limit_retry_on(),
            "account_auto_switch": accounts.auto_on(),
            "session_limit_retry": limitretry.setting(),
            "alert_spend_factor": usage_alerts.settings()["spend_factor"],
            "alert_turn_usd": usage_alerts.settings()["turn_usd"],
            "alert_tool_errors": usage_alerts.settings()["tool_errors"],
            "plan_alert_pct": int(usage_alerts.settings()["plan_pct"]),
            "limit_retry_delay_s": int(crons.limit_retry_delay()),
            "memory_max_lines": memory.max_lines(),
            "archive_keep_days": _archive_keep_days(cfg),
            "cpu_priorities": cfg.get("cpu_priorities", True) is not False,
            "result_line_hidden": [f for f in RESULT_FIELDS if f in hidden],
            "sidebar_order": sidebar_order(cfg.get("sidebar_order")),
            "sidebar_hidden": sidebar_order(cfg.get("sidebar_hidden")),
            "sidebar_added": [r for r in SIDEBAR_OPT_IN if r in _list(cfg.get("sidebar_added"))],
            "apps_layout": apps_layout(cfg.get("apps_layout")),
            "app_icons": app_icons(cfg.get("app_icons")),
            "nav_badges_hidden": [p for p in BADGE_PAGES if p in _list(cfg.get("nav_badges_hidden"))],
            "managed": _managed()}


def _managed() -> dict | None:
    """An account of a Hub: what its organization decides (locked features, organization keys, brand); else None."""
    from .. import managed
    return managed.public()


def _archive_keep_days(cfg: dict) -> int:
    from ..sessions import service
    return service.archive_keep_days(cfg)


def _list(v: object) -> list:
    return v if isinstance(v, list) else []          # a hand-edited value of another type: nothing


def sidebar_order(raw: object) -> list[str]:
    """The saved sidebar order, cleaned (a hand-edited or restored config never breaks the settings or the sidebar)."""
    if not isinstance(raw, list):
        return []
    return list(dict.fromkeys(r for r in raw if isinstance(r, str) and _ROUTE.match(r)))[:40]


def apps_layout(raw: object) -> list[dict]:
    """The saved Apps panel layout (groups with a title and their apps in order), cleaned: [] = the default layout."""
    out, seen = [], set()
    for g in raw if isinstance(raw, list) else []:
        if not isinstance(g, dict) or not isinstance(g.get("id"), str) or g["id"] in {x["id"] for x in out}:
            continue
        items = [r for r in sidebar_order(g.get("items")) if r not in seen]
        title = g.get("title") if isinstance(g.get("title"), str) else ""
        kind = "extensions" if g.get("kind") == "extensions" or g["id"] == "extensions" else "features"
        kind = g["id"] if g["id"] in ("features", "extensions") else kind   # a base group keeps to its own section
        items = [r for r in items if r.startswith("/x/") == (kind == "extensions")]   # an app stays in its section
        seen.update(items)
        out.append({"id": g["id"][:40], "title": title.strip()[:60], "kind": kind, "items": items})
    return out[:30]


_IMAGE_ICON = re.compile(r"^data:image/(webp|png);base64,[A-Za-z0-9+/=]{1,60000}\Z")   # a 128 px image of the user's
_ICONS_MAX_BYTES = 800_000   # all the icons together (the settings are sent to the UI at each start)


def _icon_ok(v: object) -> bool:
    if not isinstance(v, str):
        return False
    if v.startswith("data:"):
        return bool(_IMAGE_ICON.match(v))       # only a WebP / PNG image, never another kind of data URL
    return 0 < len(v.strip()) <= 40             # an icon name or an emoji


def app_icons(raw: object) -> dict[str, str]:
    """The icons the user gave to apps (route -> icon name, emoji or small image data URL), cleaned."""
    if not isinstance(raw, dict):
        return {}
    out, size = {}, 0
    for k, v in list(raw.items())[:80]:
        if isinstance(k, str) and _ROUTE.match(k) and _icon_ok(v):
            size += len(v)
            if size <= _ICONS_MAX_BYTES:
                out[k] = v.strip()
    return out


ACCENTS = ("blue", "clay", "violet", "green", "amber", "rose")


class LookIn(BaseModel):
    theme: Literal["dark", "light", "system"]
    accent: Literal[ACCENTS]  # type: ignore[valid-type]
    tint: Literal["neutral", "tinted"] = "neutral"


def look() -> dict | None:
    """The look last chosen in a signed-in browser (theme, accent, tint): the sign-in page and browsers that never
    chose one show it. Not a secret - /api/auth/state returns it before sign-in."""
    data = config.load_config().get("look")
    try:
        return LookIn(**data).model_dump() if isinstance(data, dict) else None
    except ValueError:
        return None


@router.put("/look")
def put_look(body: LookIn):
    if body.model_dump() != look():
        config.update_config(look=body.model_dump())
    return {"ok": True, "look": look()}


PROFILE_COLORS = ("clay", "blue", "violet", "green", "amber", "rose", "teal", "zinc")   # = the task project swatches
_CONTROL = re.compile(r"[\x00-\x1f\x7f<>]")


class ProfileIn(BaseModel):
    name: str = ""
    color: str = ""
    emoji: str = ""


def profile() -> dict:
    """The user's pseudo (name, color, emoji, photo): shown on their messages and used in notifications.
    Empty name = no pseudo (the UI says "You"). `photo` = the version of the photo (see maxxing/profile_photo.py),
    `photo_url` = where the UI shows it ("" = none: emoji or initials)."""
    data = config.load_config().get("profile")
    data = data if isinstance(data, dict) else {}
    photo = str(data.get("photo") or "")
    photo = photo if profile_photo.VERSION.fullmatch(photo) else ""
    return {"name": str(data.get("name") or ""), "color": str(data.get("color") or ""),
            "emoji": str(data.get("emoji") or ""), "photo": photo,
            "photo_url": f"/api/settings/profile/photo?v={photo}" if photo else ""}


def clean_profile(name: str, color: str, emoji: str) -> dict:
    """Validated pseudo: up to 32 printable characters without < >, a known color, an emoji or initials."""
    name = " ".join(_CONTROL.sub("", name or "").split())[:32]
    if color and color not in PROFILE_COLORS:
        raise _err("invalid_color", f"color: {', '.join(PROFILE_COLORS)} or empty")
    emoji = _CONTROL.sub("", (emoji or "").strip())
    if len(emoji) > 8 or any(c.isspace() for c in emoji) or not _utf8(emoji):
        raise _err("invalid_emoji", "emoji: one emoji or initials (8 characters at most) or empty")
    if not _utf8(name):                        # a lone surrogate: config.json could not be written
        raise _err("invalid_name", "name: printable characters only")
    return {"name": name, "color": color, "emoji": emoji}


@router.get("/profile")
def get_profile():
    return profile()


def _profile_changed() -> None:
    bus.invalidate("profile")
    if config.load_config().get("team_page"):
        from .. import teampeer
        teampeer.share_profile()               # Team contacts see the new name / face


@router.put("/profile")
def put_profile(body: ProfileIn):
    new = clean_profile(body.name, body.color, body.emoji)
    old = profile()
    if new != {k: old[k] for k in new}:
        config.update_config(profile=new)      # deep-merged: the photo stays
        _profile_changed()
    return profile()


@router.get("/profile/photo")
def get_profile_photo():
    found = profile_photo.own()
    if not found or not profile()["photo"]:
        raise HTTPException(404, detail={"error": "not_found", "message": "No photo"})
    return FileResponse(found[0], media_type=found[1], headers={
        "Cache-Control": "private, max-age=31536000, immutable", "X-Content-Type-Options": "nosniff"})


def _save_photo(data: bytes) -> None:
    with profile_photo.own_lock:               # two uploads at once: the file kept is the version announced
        version = profile_photo.save(data)
        config.update_config(profile={"photo": version})


@router.put("/profile/photo")
async def put_profile_photo(request: Request):
    """The photo's bytes (JPEG, PNG or WebP, at most 512 KB; the UI sends a 256 px square)."""
    data = bytearray()
    async for chunk in request.stream():
        data += chunk
        if len(data) > profile_photo.PHOTO_MAX:
            raise _err("too_large", "The photo must be 512 KB at most")
    try:
        await asyncio.to_thread(_save_photo, bytes(data))
    except ValueError as e:
        raise _err(str(e), "A JPEG, PNG or WebP image of 512 KB at most") from None
    await asyncio.to_thread(_profile_changed)
    return profile()


@router.delete("/profile/photo")
def delete_profile_photo():
    with profile_photo.own_lock:               # never between the save and the version of an upload
        had = bool(profile()["photo"])
        if had:
            profile_photo.remove()
            config.update_config(profile={"photo": ""})
    if had:
        _profile_changed()
    return profile()


class RegisterIn(BaseModel):
    count: Optional[bool] = None
    email: Optional[str] = None
    news: Optional[bool] = None
    asked: Optional[bool] = None


_EMAIL = re.compile(r"^[^\s@]+@[^\s@]+\.[^\s@]+$")


@router.get("/register")
def get_register():
    from .. import register
    return register.state()


@router.put("/register")
async def put_register(body: RegisterIn):
    """Say hello to the authors or stop (docs/user/23-license.md). Talks to the cloud: in a thread."""
    from .. import feedback, register
    if body.email and (not _EMAIL.match(body.email.strip()) or not feedback.utf8(body.email)):
        raise _err("invalid_email", "email: a valid address or empty")
    st = await asyncio.to_thread(register.save, body.count, body.email, body.news, body.asked)
    bus.invalidate("register")
    return st


class FeedbackImageIn(BaseModel):
    mime: str
    data: str                       # base64, <= 1 MB once decoded (feedback.MAX_IMAGE)
    width: int = 0
    height: int = 0


class FeedbackIn(BaseModel):
    email: str
    type: Literal["bug", "idea", "other"] = "other"
    message: str
    image: Optional[FeedbackImageIn] = None   # the zone of the screen the user selected
    forced: bool = False                      # sent although this server's Claude had answered it (feedback.check)


class FeedbackCheckIn(BaseModel):
    type: Literal["bug", "idea", "other"] = "other"
    message: str


@router.get("/feedback")
def get_feedback():
    """What the Feedback dialog prefills: the last email used, the version sent along."""
    from .. import feedback
    return feedback.defaults()


@router.post("/feedback")
async def post_feedback(body: FeedbackIn):
    """Send a bug report / idea to the authors (api.harness-maxxing.com/v1/feedback). Email required."""
    from .. import feedback
    try:
        shot = feedback.image(body.image.mime, body.image.data, body.image.width, body.image.height) if body.image else None
        return await asyncio.to_thread(feedback.send, body.email, body.type, body.message, shot, body.forced)
    except feedback.FeedbackError as e:
        raise HTTPException(e.status, detail={"error": e.code, "message": str(e)}) from None


@router.post("/feedback/check")
async def post_feedback_check(body: FeedbackCheckIn):
    """This server's Claude reads the message before it is sent: verdict `send` (a bug, a general idea: it goes),
    `answer` or `self` (answered here, with the request for a new session). Never blocks: `send` when in doubt."""
    from .. import feedback
    try:
        return await asyncio.to_thread(feedback.check, body.type, body.message)
    except feedback.FeedbackError as e:
        raise HTTPException(e.status, detail={"error": e.code, "message": str(e)}) from None


class LicenseIn(BaseModel):
    key: str


def _license_state() -> dict:
    from .. import license
    st = license.status()
    return {k: st.get(k) for k in ("has_key", "key_hint", "kind", "email", "max_servers", "expires_at", "activated_at",
                                   "enabled", "moved_to_git")}


@router.get("/license")
def get_license():
    """The optional Enterprise key (docs/user/23-license.md). Never the key itself."""
    return _license_state()


@router.put("/license")
async def put_license(body: LicenseIn):
    from .. import license
    key = body.key.strip()
    if not re.fullmatch(r"(?i)HM(-[A-Z0-9]{4}){4}", key):
        raise _err("invalid_key", "a key looks like HM-XXXX-XXXX-XXXX-XXXX")
    try:
        await asyncio.to_thread(license.activate, key)
    except license.LicenseError as e:
        raise _err(e.code or "license", str(e)) from None
    bus.invalidate("license")
    return _license_state()


@router.delete("/license")
async def delete_license():
    from .. import license
    await asyncio.to_thread(license.remove_key)
    bus.invalidate("license")
    return _license_state()


@router.get("")
def get_settings():
    return current()


@router.put("")
def put_settings(body: SettingsIn):
    changes = body.model_dump(exclude_none=True)
    cfg = config.load_config()      # a client may send back every setting: the unchanged ones are neither checked nor applied
    shown = current()               # ... nor a damaged value it was shown cleaned (memory_max_lines 30.5 shown as 30)
    changes = {k: v for k, v in changes.items() if (k not in cfg or cfg[k] != v) and (k not in shown or shown[k] != v)}
    from .. import managed
    try:
        managed.guard(changes)                       # an account of a Hub: the features its organization decides
    except managed.ManagedError as e:
        raise HTTPException(403, detail={"error": e.code, "message": str(e)}) from None
    if changes.get("accounts_feature") and managed.active():
        raise HTTPException(403, detail={"error": "managed", "message": "An account of an organization cannot host accounts"})
    if "timezone" in changes:
        try:
            if changes["timezone"] in config.PSEUDO_ZONES:
                raise ValueError
            ZoneInfo(changes["timezone"])
        except Exception:
            raise _err("invalid_timezone", f"unknown time zone {changes['timezone']!r}") from None
    if "public_url" in changes:
        url = changes["public_url"].strip().rstrip("/")
        if url and not (_URL.match(url) and _utf8(url)):
            raise _err("invalid_url", "public_url must look like https://ui.example.com")
        changes["public_url"] = url
    if "memory_max_lines" in changes:
        n = changes["memory_max_lines"]
        if n != 0 and not 50 <= n <= 5000:
            raise _err("invalid_memory_max_lines", "memory_max_lines is 0 (no limit) or between 50 and 5000")
    if "archive_keep_days" in changes and not 0 <= changes["archive_keep_days"] <= 3650:
        raise _err("invalid_archive_keep_days", "archive_keep_days is 0 (never) or between 1 and 3650 days")
    if "limit_retry_delay_s" in changes and not 0 <= changes["limit_retry_delay_s"] <= 3600:
        raise _err("invalid_limit_retry_delay", "limit_retry_delay_s is between 0 and 3600 seconds")
    if "daily_budget_usd" in changes:
        usd = changes["daily_budget_usd"]
        if not 0 <= usd <= budget.MAX_USD:             # NaN and infinity fail both comparisons
            raise _err("invalid_daily_budget", f"daily_budget_usd is 0 (no budget) or at most {budget.MAX_USD:.0f}")
        changes["daily_budget_usd"] = round(usd, 2)
    if "alert_spend_factor" in changes:
        f = changes["alert_spend_factor"]
        if f != 0 and not usage_alerts.FACTOR_MIN <= f <= usage_alerts.FACTOR_MAX:      # NaN fails both
            raise _err("invalid_alert_spend_factor", f"alert_spend_factor is 0 (off) or between "
                       f"{usage_alerts.FACTOR_MIN:g} and {usage_alerts.FACTOR_MAX:g}")
        changes["alert_spend_factor"] = round(f, 2)
    if "plan_alert_pct" in changes and not 0 <= changes["plan_alert_pct"] <= 100:
        raise _err("invalid_plan_alert_pct", "plan_alert_pct is 0 (off) or between 1 and 100")
    if "alert_turn_usd" in changes:
        usd = changes["alert_turn_usd"]
        if not 0 <= usd <= usage_alerts.TURN_USD_MAX:
            raise _err("invalid_alert_turn_usd", f"alert_turn_usd is 0 (off) or at most {usage_alerts.TURN_USD_MAX:.0f}")
        changes["alert_turn_usd"] = round(usd, 2)
    if "result_line_hidden" in changes:
        changes["result_line_hidden"] = [f for f in RESULT_FIELDS if f in changes["result_line_hidden"]]
    if "nav_badges_hidden" in changes:
        changes["nav_badges_hidden"] = [p for p in BADGE_PAGES if p in changes["nav_badges_hidden"]]
    if "sidebar_order" in changes:
        order = changes["sidebar_order"]
        if len(order) > 40 or not all(_ROUTE.match(r) for r in order):
            raise _err("invalid_sidebar_order", "sidebar_order: at most 40 page routes like /sessions or /x/<id>")
        changes["sidebar_order"] = list(dict.fromkeys(order))
    if "apps_layout" in changes:
        if not all(_ROUTE.match(r) for g in changes["apps_layout"] for r in g["items"]):
            raise _err("invalid_apps_layout", "apps_layout: items are page routes like /files or /x/<id>")
        changes["apps_layout"] = apps_layout(changes["apps_layout"])
    if "app_icons" in changes:
        icons = changes["app_icons"]
        if len(icons) > 80 or not all(_ROUTE.match(k) and _icon_ok(v) for k, v in icons.items()) \
                or sum(len(v) for v in icons.values()) > _ICONS_MAX_BYTES:
            raise _err("invalid_app_icons", "app_icons: at most 80 routes, each with an icon name, an emoji or a small "
                                            "WebP / PNG image (data URL), 800 kB in all")
        changes["app_icons"] = app_icons(icons)
    if "sidebar_hidden" in changes:
        hidden = changes["sidebar_hidden"]
        if len(hidden) > 40 or not all(_ROUTE.match(r) for r in hidden) or "/settings" in hidden:
            raise _err("invalid_sidebar_hidden", "sidebar_hidden: at most 40 page routes like /files (never /settings)")
        changes["sidebar_hidden"] = list(dict.fromkeys(hidden))
    if "sidebar_added" in changes:
        added = changes["sidebar_added"]
        if not all(r in SIDEBAR_OPT_IN for r in added):
            raise _err("invalid_sidebar_added", "sidebar_added: only " + ", ".join(SIDEBAR_OPT_IN))
        changes["sidebar_added"] = list(dict.fromkeys(added))
    if "files_root" in changes:
        try:
            p = Path(changes["files_root"]).expanduser() if len(changes["files_root"]) <= 4096 else None
            ok = p is not None and p.is_absolute() and p.is_dir()
            if ok:
                p = p.resolve()
                state = config.STATE.resolve()
                ok = not (p == state or state in p.parents)          # the state folder holds the keys
                changes["files_root"] = str(p)
        except (RuntimeError, OSError, ValueError):   # ~user that does not exist, ENAMETOOLONG, a NUL byte
            ok = False
        if not ok:
            raise _err("invalid_files_root", "files_root must be an existing absolute folder, outside Harness's state folder")
    if changes:
        # a map the user edits as a whole (an icon taken back): replaced, not merged into the saved one
        whole = {k: changes.pop(k) for k in ("app_icons",) if k in changes}
        if whole:
            config.replace_config(**whole)
        if changes:
            config.update_config(**changes)
        changes.update(whole)
        if "timezone" in changes:
            if not crons.keep_system_clock() and not crons.align_system_timezone(changes["timezone"]):
                # cron must fire at the times the UI shows: the system zone cannot be switched, so the server
                # clock is kept and the crontab lines check the schedule in the new zone
                config.update_config(system_clock="keep")
            if crons.keep_system_clock():
                crons.sync_crontab()                          # guarded lines follow the new zone
        topics = ["health"]
        if "timezone" in changes:
            topics += ["crons", "tasks"]
        if "usage_widget" in changes:
            topics.append("extensions")
        if "daily_budget_usd" in changes or "daily_budget_hard" in changes:     # its alert opens or closes now, not at the next turn end
            budget.check_quietly()
        if "cpu_priorities" in changes:               # the slices' weights now (the server runs as root)
            from .. import cmd_core
            cmd_core.ensure_cpu_slices()
        bus.invalidate(*topics)
    return current()
