"""Typing as a person does: one real key press per character, through the DevTools protocol of the live view.

chrome-devtools-mcp types with Puppeteer: no delay, no Shift held for capitals, and every character outside the US
keyboard (é, à, ç, €, emojis) goes in with Input.insertText - no keydown / keypress / keyup at all, so forms that
listen to the keys never see them. Here each character is rawKeyDown -> char -> keyUp (Input.dispatchKeyEvent: the
page gets trusted events, isTrusted = true), with the key / code / keyCode of the US layout, Shift pressed around
capitals and shifted symbols, a human delay with some randomness, and a clean way out for characters with no key."""
from __future__ import annotations

import asyncio
import random
import unicodedata

# the shifted / plain symbols of the US layout: char -> (code, windowsVirtualKeyCode, shift held)
_SYMBOLS: dict[str, tuple[str, int, bool]] = {
    " ": ("Space", 32, False),
    "`": ("Backquote", 192, False), "~": ("Backquote", 192, True),
    "-": ("Minus", 189, False), "_": ("Minus", 189, True),
    "=": ("Equal", 187, False), "+": ("Equal", 187, True),
    "[": ("BracketLeft", 219, False), "{": ("BracketLeft", 219, True),
    "]": ("BracketRight", 221, False), "}": ("BracketRight", 221, True),
    "\\": ("Backslash", 220, False), "|": ("Backslash", 220, True),
    ";": ("Semicolon", 186, False), ":": ("Semicolon", 186, True),
    "'": ("Quote", 222, False), '"': ("Quote", 222, True),
    ",": ("Comma", 188, False), "<": ("Comma", 188, True),
    ".": ("Period", 190, False), ">": ("Period", 190, True),
    "/": ("Slash", 191, False), "?": ("Slash", 191, True),
}
for _i, _c in enumerate(")!@#$%^&*("):                 # Shift + a digit
    _SYMBOLS[_c] = (f"Digit{_i}", 48 + _i, True)

# keys without a character: name -> (code, windowsVirtualKeyCode, text sent with the key)
NAMED: dict[str, tuple[str, int, str]] = {
    "Enter": ("Enter", 13, "\r"),
    "Tab": ("Tab", 9, ""),
    "Backspace": ("Backspace", 8, ""),
    "Delete": ("Delete", 46, ""),
    "Escape": ("Escape", 27, ""),
}

SHIFT = 8                                               # the Shift bit of Input.dispatchKeyEvent modifiers


def key_of(ch: str) -> tuple[str, int, bool] | None:
    """(code, keyCode, shift) of the physical key that gives `ch`, or None when no key does (emoji, Chinese...).
    An accented letter (é, À, ç) uses the key of its base letter, as the key of a layout that has it would."""
    if "a" <= ch <= "z":
        return f"Key{ch.upper()}", ord(ch.upper()), False
    if "A" <= ch <= "Z":
        return f"Key{ch}", ord(ch), True
    if "0" <= ch <= "9":
        return f"Digit{ch}", ord(ch), False
    if ch in _SYMBOLS:
        return _SYMBOLS[ch]
    base = unicodedata.normalize("NFD", ch)[:1]         # é -> e, Ç -> C
    if base != ch and base.isascii() and base.isalpha():
        code, vk, _ = key_of(base.lower()) or ("", 0, False)
        return code, vk, ch.isupper()
    return None


class Typist:
    """Sends the key events to one page (a flattened DevTools session of the live view)."""

    def __init__(self, cdp, session: str, delay_ms: int = 40, human: bool = False) -> None:
        self.cdp, self.session = cdp, session
        self.human = human                              # the human-like driving: now and then a longer pause
        self.delay = max(0, min(1000, int(delay_ms))) / 1000.0
        self.fallbacks = 0                              # characters that went in without a key (insertText)

    async def _send(self, params: dict) -> None:
        await self.cdp.call("Input.dispatchKeyEvent", params, session=self.session, timeout=10)

    async def _pause(self, share: float = 1.0) -> None:
        """The time between two keys of a person: the delay asked, between half and one and a half of it."""
        if self.delay:
            await asyncio.sleep(self.delay * share * random.uniform(0.5, 1.5))
            if self.human and share >= 1.0 and random.random() < 0.04:
                await asyncio.sleep(random.uniform(0.25, 0.6))      # the eyes go back to the text, a hesitation

    async def _shift(self, down: bool) -> None:
        await self._send({"type": "rawKeyDown" if down else "keyUp", "key": "Shift", "code": "ShiftLeft",
                          "windowsVirtualKeyCode": 16, "location": 1, "modifiers": SHIFT if down else 0})

    async def press(self, name: str) -> None:
        """A key without a character of its own (Enter, Tab, Backspace, Delete, Escape)."""
        code, vk, text = NAMED[name]
        base = {"key": name, "code": code, "windowsVirtualKeyCode": vk}
        await self._send({"type": "rawKeyDown", **base})
        if text:                                        # Enter: its char event makes the new line / the submit
            await self._send({"type": "char", **base, "text": text, "unmodifiedText": text})
        await self._pause(0.3)
        await self._send({"type": "keyUp", **base})

    async def char(self, ch: str) -> None:
        """One character: Shift down if needed, rawKeyDown, char (keypress + input), keyUp, Shift up."""
        k = key_of(ch)
        if k is None:
            await self._no_key(ch)
            return
        code, vk, shift = k
        mods = SHIFT if shift else 0
        if shift:
            await self._shift(True)
        base = {"key": ch, "code": code, "windowsVirtualKeyCode": vk, "modifiers": mods}
        await self._send({"type": "rawKeyDown", **base})
        await self._send({"type": "char", **base, "text": ch, "unmodifiedText": ch.lower() if shift else ch})
        await self._pause(0.3)                          # the key is held a moment
        await self._send({"type": "keyUp", **base})
        if shift:
            await self._shift(False)

    async def _no_key(self, ch: str) -> None:
        """A character no key gives (emoji, €, œ, Chinese): typed as a key that produces it (key = the character,
        no code, keyCode 0, as an input method does); if Chromium refuses that, inserted as text."""
        base = {"key": ch, "code": "", "windowsVirtualKeyCode": 0}
        try:
            await self._send({"type": "rawKeyDown", **base})
            await self._send({"type": "char", **base, "text": ch, "unmodifiedText": ch})
            await self._send({"type": "keyUp", **base})
        except RuntimeError:
            self.fallbacks += 1
            await self.cdp.call("Input.insertText", {"text": ch}, session=self.session, timeout=10)

    async def type(self, text: str, multiline: bool = True) -> int:
        """Types `text`; a line break is the Enter key in a multi-line field, a space elsewhere (Enter in a
        one-line field would send the form). Returns the number of characters typed."""
        n = 0
        for ch in text.replace("\r\n", "\n"):
            if ch == "\n":
                if multiline:
                    await self.press("Enter")
                else:
                    await self.char(" ")
            elif ch == "\t":
                await self.press("Tab")
            else:
                await self.char(ch)
            n += 1
            await self._pause()
        return n


# the field that has the focus, inside shadow roots and same-origin frames: what kind of field it is
FOCUSED_JS = """(() => {
  let a = document.activeElement;
  for (;;) {
    if (a && a.shadowRoot && a.shadowRoot.activeElement) { a = a.shadowRoot.activeElement; continue; }
    if (a && (a.tagName === 'IFRAME' || a.tagName === 'FRAME')) {
      try { const d = a.contentDocument; if (d && d.activeElement) { a = d.activeElement; continue; } } catch (e) {}
    }
    break;
  }
  if (!a || a === document.body || a === document.documentElement) return 'none';
  if (a.isContentEditable) return 'multiline';
  if (a.tagName === 'TEXTAREA') return 'multiline';
  if (a.tagName === 'INPUT') return 'line';
  return 'other';
})()"""

# for fill in keys mode, on the element of a uid: is it a text field? (selects, checkboxes, files... stay with fill)
KIND_FN = """(el) => {
  el.scrollIntoView({block: 'center', inline: 'center'});
  if (el.isContentEditable || el.tagName === 'TEXTAREA') return 'multiline';
  if (el.tagName === 'INPUT') {
    const t = (el.type || 'text').toLowerCase();
    return ['text', 'search', 'email', 'password', 'tel', 'url', 'number', ''].includes(t) ? 'line' : 'other';
  }
  return 'other';
}"""

# after the click on the field: the caret where the typing goes. `clear` selects everything (removed by one
# Backspace, as a person does); otherwise the caret goes to the end. Returns how much text was there.
# (evaluate_script passes only element uids: caret_fn bakes `clear` in.)
CARET_FN = """(el, clear) => {
  let a = document.activeElement;
  while (a && a.shadowRoot && a.shadowRoot.activeElement) a = a.shadowRoot.activeElement;
  if (!(a === el || el.contains(a))) el.focus();
  if (el.isContentEditable) {
    const r = document.createRange(); r.selectNodeContents(el);
    if (!clear) r.collapse(false);
    const s = getSelection(); s.removeAllRanges(); s.addRange(r);
    return (el.innerText || '').replace(/\\n$/, '').length;
  }
  const n = (el.value || '').length;
  try { clear ? el.select() : el.setSelectionRange(n, n); } catch (e) {}
  return n;
}"""


def caret_fn(clear: bool) -> str:
    """CARET_FN as a one-argument function (the element) for evaluate_script."""
    return f"(el) => ({CARET_FN})(el, {'true' if clear else 'false'})"
