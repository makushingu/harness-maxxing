"""The human-like driving of a profile (its `human` setting is "on", browser.human_of): the same tools for Claude
(click, hover, drag, fill, type_text: same names, same arguments, so not one more token), done by pool.call the way a
person's hand does them instead of at once by the tools child:

  - the pointer travels to its target along a curved path, faster in the middle, with a small tremor, sometimes a
    little too far before it comes back; it lands somewhere in the element, not on its exact centre;
  - a click is a press held a moment then a release (a double click: two of them); a drag is a press, a first small
    move, the travel, a pause over the target, the release;
  - an element out of sight is reached by turning the wheel, notch after notch;
  - the text is typed key by key (keys.py) with the pauses of someone typing.

Every event is a real input event of Chromium (`Input.dispatchMouseEvent`, trusted), sent through the live view's
session of the tab: the page sees mousemove / pointermove / mouseover / mouseenter on the way, then pointerdown /
mousedown / focus / pointerup / mouseup / click (or dragstart / dragover / drop, or wheel / scroll).

`Hand` knows nothing of the tools: pool._human gives it points of the page (CSS pixels of the viewport).
"""
from __future__ import annotations

import asyncio
import math
import random

TOOLS = ("click", "hover", "drag")      # the tools of the child done by the hand when the profile is human-like
TYPE_DELAY_MS = 95                      # mean time between two keys when the call gives none (keys.Typist)

# The box of an element, for evaluate_script (its argument: the element of a uid). `top`: the element is in the page
# itself, not in a frame (a frame's coordinates are its own: the hand leaves those to the tools child).
BOX_FN = """(el) => {
  const r = el.getBoundingClientRect();
  return {x: r.x, y: r.y, w: r.width, h: r.height, vw: window.innerWidth, vh: window.innerHeight,
          top: window === window.top};
}"""
# Last resort when the wheel does not bring the element in sight (a list that scrolls inside the page...).
SCROLL_FN = "(el) => { el.scrollIntoView({block: 'center', inline: 'center'}); return true; }"


def hit_fn(x: float, y: float) -> str:
    """For evaluate_script: whether the point (x, y) of the viewport is on this element (nothing covers it)."""
    return ("(el) => { const e = document.elementFromPoint(%f, %f); "
            "return !!e && (e === el || el.contains(e) || e.contains(el)); }" % (x, y))


def point_in(box: dict, rng: random.Random | None = None) -> tuple[float, float]:
    """Where a person clicks in an element: around its middle, never on its edge, inside the viewport."""
    r = rng or random
    fx = min(0.8, max(0.2, r.gauss(0.5, 0.12)))
    fy = min(0.8, max(0.2, r.gauss(0.5, 0.12)))
    x = box["x"] + box["w"] * fx
    y = box["y"] + box["h"] * fy
    return (min(max(x, 1.0), max(1.0, box["vw"] - 2.0)), min(max(y, 1.0), max(1.0, box["vh"] - 2.0)))


def path(a: tuple[float, float], b: tuple[float, float], rng: random.Random | None = None) -> list[tuple[float, float]]:
    """The points of the pointer's travel from a to b: a curve (cubic Bezier bent on one side), slow at both ends
    (ease in and out), with a tremor of a fraction of a pixel. The last point is exactly b."""
    r = rng or random
    dx, dy = b[0] - a[0], b[1] - a[1]
    dist = math.hypot(dx, dy)
    if dist < 2:
        return [b]
    steps = int(min(48, max(8, dist / r.uniform(9, 15))))
    # the two control points: off the straight line, on the same side (the arc of a wrist)
    bend = r.uniform(0.06, 0.22) * dist * r.choice((-1, 1))
    nx, ny = -dy / dist, dx / dist
    c1 = (a[0] + dx * 0.3 + nx * bend, a[1] + dy * 0.3 + ny * bend)
    c2 = (a[0] + dx * 0.7 + nx * bend * 0.6, a[1] + dy * 0.7 + ny * bend * 0.6)
    out = []
    for i in range(1, steps + 1):
        t = i / steps
        t = t * t * (3 - 2 * t)                                  # ease in and out
        u = 1 - t
        x = u ** 3 * a[0] + 3 * u * u * t * c1[0] + 3 * u * t * t * c2[0] + t ** 3 * b[0]
        y = u ** 3 * a[1] + 3 * u * u * t * c1[1] + 3 * u * t * t * c2[1] + t ** 3 * b[1]
        if i < steps:
            x += r.uniform(-0.6, 0.6)
            y += r.uniform(-0.6, 0.6)
        out.append((x, y))
    out[-1] = b
    return out


class Hand:
    """The pointer of one page (a flattened DevTools session of the live view). `pos`: where it was left."""

    def __init__(self, cdp, session: str, pos: tuple[float, float] | None = None,
                 rng: random.Random | None = None, speed: float = 1.0) -> None:
        self.cdp, self.session = cdp, session
        self.pos = pos
        self.rng = rng or random.Random()
        self.speed = speed                              # 0 = no pause at all (tests)
        self.down = False                               # the left button is held

    async def _mouse(self, kind: str, x: float, y: float, **more) -> None:
        await self.cdp.call("Input.dispatchMouseEvent", {
            "type": kind, "x": round(x, 2), "y": round(y, 2), "pointerType": "mouse",
            "button": more.pop("button", "left" if self.down else "none"), "buttons": 1 if self.down else 0, **more},
            session=self.session, timeout=10)

    async def _sleep(self, low: float, high: float) -> None:
        if self.speed:
            await asyncio.sleep(self.rng.uniform(low, high) * self.speed)

    async def move(self, x: float, y: float) -> None:
        """The pointer goes to (x, y): a curved travel, and on a long one sometimes a little too far first."""
        if self.pos is None:                            # first use on this page: it comes from somewhere in it
            self.pos = (self.rng.uniform(40, 400), self.rng.uniform(40, 300))
            await self._mouse("mouseMoved", *self.pos)
        target = (x, y)
        legs = [target]
        dist = math.hypot(x - self.pos[0], y - self.pos[1])
        if dist > 350 and self.rng.random() < 0.3:      # overshoot, then the small correction
            k = self.rng.uniform(1.03, 1.08)
            legs = [(self.pos[0] + (x - self.pos[0]) * k, self.pos[1] + (y - self.pos[1]) * k), target]
        for leg in legs:
            for px, py in path(self.pos, leg, self.rng):
                await self._mouse("mouseMoved", px, py)
                await self._sleep(0.006, 0.016)
            self.pos = leg
            if leg is not target:
                await self._sleep(0.04, 0.1)

    async def click(self, x: float, y: float, count: int = 1) -> None:
        """Goes to (x, y), then presses and releases the left button `count` times (2 = a double click)."""
        await self.move(x, y)
        await self._sleep(0.05, 0.16)                   # the eye checks, the finger goes down
        for n in range(1, count + 1):
            await self._mouse("mousePressed", x, y, button="left", buttons=1, clickCount=n)
            await self._sleep(0.045, 0.12)
            await self._mouse("mouseReleased", x, y, button="left", buttons=0, clickCount=n)
            if n < count:
                await self._sleep(0.07, 0.15)

    async def wheel(self, dy: float) -> None:
        """Turns the wheel by about `dy` pixels (down when positive), notch after notch, where the pointer is."""
        if self.pos is None:
            await self.move(self.rng.uniform(200, 600), self.rng.uniform(200, 400))
        left = dy
        while abs(left) > 1:
            notch = math.copysign(min(abs(left), self.rng.uniform(80, 140)), left)
            await self._mouse("mouseWheel", *self.pos, deltaX=0, deltaY=round(notch))   # type: ignore[misc]
            left -= notch
            await self._sleep(0.012, 0.04)
            if self.rng.random() < 0.08:                # the finger leaves the wheel a moment
                await self._sleep(0.12, 0.3)
        await self._sleep(0.12, 0.25)                   # the page settles (smooth scrolling)

    async def drag(self, a: tuple[float, float], b: tuple[float, float]) -> None:
        """Presses on a, carries to b, releases: the first small move starts the drag (pages wait for it), a pause
        over the target lets it react (dragover, the place that opens in a list)."""
        await self.move(*a)
        await self._sleep(0.06, 0.15)
        await self._mouse("mousePressed", *a, button="left", buttons=1, clickCount=1)
        self.down = True
        try:
            await self._sleep(0.12, 0.25)
            first = (a[0] + self.rng.uniform(4, 9) * (1 if b[0] >= a[0] else -1),
                     a[1] + self.rng.uniform(4, 9) * (1 if b[1] >= a[1] else -1))
            for leg in (first, b):
                for px, py in path(self.pos or a, leg, self.rng):
                    await self._mouse("mouseMoved", px, py)
                    await self._sleep(0.01, 0.022)
                self.pos = leg
                await self._sleep(0.05, 0.12)
            await self._mouse("mouseMoved", b[0] + self.rng.uniform(-1.5, 1.5), b[1] + self.rng.uniform(-1.5, 1.5))
            await self._sleep(0.1, 0.22)
        finally:
            self.down = False
            await self._mouse("mouseReleased", *b, button="left", buttons=0, clickCount=1)
            self.pos = b
