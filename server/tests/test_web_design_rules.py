"""DESIGN.md rules checked on the web sources: no browser dialogs (§8), no backdrop blur (§11)."""
from __future__ import annotations

import re
from pathlib import Path

SRC = Path(__file__).resolve().parents[2] / "web" / "src"
FILES = sorted(p for p in SRC.rglob("*") if p.suffix in (".ts", ".tsx", ".css"))
# the one file still blurring, developed separately upstream
BLUR_EXEMPT = "features/agents/OfficeFuture.tsx"
# bare alert/prompt/confirm calls, but not member calls such as installEvent.prompt()
DIALOG = re.compile(r"(?<![.\w])(?:(?:window\.|globalThis\.)(?:confirm|alert|prompt)|alert|prompt)\(")


def _code(p: Path) -> str:
    s = p.read_text(encoding="utf-8")
    s = re.sub(r"/\*.*?\*/", "", s, flags=re.S)
    return re.sub(r"(?m)^\s*//.*$|\s//\s.*$", "", s)


def test_no_browser_dialogs():
    assert FILES
    bad = [str(p.relative_to(SRC)) for p in FILES if p.suffix != ".css" and DIALOG.search(_code(p))]
    assert not bad, f"window.confirm/alert/prompt in {bad}: use confirm() of ui/alert-dialog or a toast"


def _glass_free(p: Path) -> str:
    """The code minus the rules of the opt-in Glass material (globals.css `html[data-material='glass'] …{…}`)."""
    s = _code(p)
    if p.name == "globals.css":
        s = re.sub(r"html\[data-material='glass'\][^{]*\{[^}]*\}", "", s)
    return s


def test_no_backdrop_blur():
    bad = [
        str(p.relative_to(SRC))
        for p in FILES
        if not p.as_posix().endswith(BLUR_EXEMPT) and re.search(r"backdrop-(?:blur|filter)", _glass_free(p))
    ]
    assert not bad, f"backdrop blur in {bad}: use a near-opaque background (blur only in the Glass material rules)"


def test_fills_come_from_the_scale():
    """DESIGN.md "Surface levels": fills are fill-1 / muted / accent / sunken, never an ad hoc opacity of them."""
    adhoc = re.compile(r"\bbg-(?:muted|accent|card)/\d+")
    bad = sorted({str(p.relative_to(SRC)) for p in FILES if p.suffix == ".tsx" and adhoc.search(_code(p))})
    assert not bad, f"ad hoc fills (bg-muted/NN, bg-accent/NN, bg-card/NN) in {bad}: use bg-fill-1, bg-muted, bg-accent or bg-sunken"


def test_the_use_an_agent_link_of_webhooks_is_readable_and_tappable():
    # text-primary is the accent fill: as text on a light card the amber and clay accents fall under 4.5:1
    src = (SRC / "features" / "webhooks" / "WebhooksSettings.tsx").read_text(encoding="utf-8")
    m = re.search(r'<Link to="/agents" className="([^"]*)">\s*\{t\(\'webhooks\.useAgent\'\)\}', src)
    assert m, "the use-an-agent link"
    cls = m.group(1).split()
    assert "text-primary-text" in cls and "text-primary" not in cls
    assert "pointer-coarse:min-h-10" in cls


def test_the_cards_of_appearance_have_distinct_titles():
    en = (SRC / "i18n" / "en.ts").read_text(encoding="utf-8")
    src = (SRC / "pages" / "settings" / "sections" / "Appearance.tsx").read_text(encoding="utf-8")
    keys = re.findall(r"<SettingsCard title=\{t\('([\w.]+)'\)\}", src)
    titles = [re.search(rf"^\s*'{re.escape(k)}': (['\"])(.*?)\1,", en, re.M).group(2) for k in keys]
    assert len(titles) > 1 and len(set(titles)) == len(titles), titles


def test_the_period_buttons_of_local_models_usage_are_tall_enough_to_tap():
    # px-3 py-1 made 66x29 px buttons: under the 44 px touch target of DESIGN.md
    src = (SRC / "features" / "localModels" / "Usage.tsx").read_text(encoding="utf-8")
    m = re.search(r"data-testid=\{`local-usage-\$\{d\}`\}\s*className=\{cn\('([^']*)'", src)
    assert m, "the period buttons"
    cls = m.group(1).split()
    assert "max-md:min-h-11" in cls and "pointer-coarse:min-h-11" in cls


def test_native_controls_follow_the_harness_theme_not_the_os_one():
    # index.html declares `color-scheme: dark light`: without a rule the browser draws native controls (checkboxes of
    # page extensions, selects, scrollbars) in the OS scheme, dark boxes on a light theme (issue #292)
    css = _code(SRC / "styles" / "globals.css")
    assert re.search(r"(?m)^:root\s*\{\s*color-scheme:\s*light;?\s*\}", css)
    assert re.search(r"(?m)^:root\.dark\s*\{\s*color-scheme:\s*dark;?\s*\}", css)
