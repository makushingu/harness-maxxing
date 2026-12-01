"""Touch screens in the live view: where the page's text fields are, so a tap on one can open the phone's keyboard.

A phone opens its keyboard only for a field focused during the tap itself, and the live view only shows a picture:
the client asks for the visible fields' boxes ({"t": "fields"}) and, when a tap lands in one, focuses its own hidden
field in that same tap and forwards what is typed. {"t": "reveal"} scrolls the focused field into view once the
keyboard has made the view shorter. Main frame only (a field in an iframe still gets the click, not the keyboard)."""
from __future__ import annotations

FIELDS_JS = r"""(() => {
  const W = innerWidth || 1, H = innerHeight || 1, out = [];
  const skip = /^(checkbox|radio|range|button|submit|reset|file|color|image|hidden)$/;
  const els = document.querySelectorAll('input, textarea, [contenteditable=""], [contenteditable="true"]');
  for (const e of els) {
    if (out.length >= 150) break;
    if (e.tagName === 'INPUT' && skip.test(e.type)) continue;
    if (e.disabled || e.readOnly) continue;
    const r = e.getBoundingClientRect();
    if (r.width < 4 || r.height < 4 || r.bottom <= 0 || r.right <= 0 || r.top >= H || r.left >= W) continue;
    const s = getComputedStyle(e);
    if (s.visibility === 'hidden' || s.display === 'none' || +s.opacity === 0) continue;
    const ac = (e.getAttribute('autocomplete') || '').toLowerCase();
    const im = (e.getAttribute('inputmode') || '').toLowerCase();
    const k = e.type === 'password' ? 'password' : e.type === 'email' ? 'email'
      : (e.type === 'tel' || e.type === 'number' || im === 'numeric' || im === 'decimal' || ac === 'one-time-code') ? 'numeric'
      : 'text';
    out.push([r.left / W, r.top / H, r.width / W, r.height / H, k]);
  }
  return out;
})()"""

REVEAL_JS = "(() => { const e = document.activeElement; " \
            "if (e && e !== document.body) e.scrollIntoView({block: 'center', inline: 'nearest'}); })()"


async def handle(cdp, session: str, t: str) -> dict | None:
    """`fields` -> {"t": "fields", "rects": [[x, y, w, h, kind], ...]} (0..1 of the picture); `reveal` -> None."""
    if t == "reveal":
        await cdp.send_nowait("Runtime.evaluate", {"expression": REVEAL_JS}, session)
        return None
    try:
        r = await cdp.call("Runtime.evaluate", {"expression": FIELDS_JS, "returnByValue": True}, session=session, timeout=3)
    except Exception:  # noqa: BLE001 - a page that went away or is busy: no fields this time
        return {"t": "fields", "rects": []}
    rects = ((r.get("result") or {}).get("value")) or []
    return {"t": "fields", "rects": rects if isinstance(rects, list) else []}
