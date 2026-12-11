"""Claude's Markdown -> the text format of each messaging app, cut into messages that fit.

Flavours (Caps.markdown): "markdown" (Discord, Teams: Markdown as is, tables as code), "slack" (mrkdwn), "whatsapp"
(*bold* _italic_ ~strike~ ```code```), "html" (Matrix: the HTML subset of the Telegram renderer), "plain" (LINE,
WeChat, Signal: no markup at all, links written out).
"""
from __future__ import annotations

import re

from ..telegram import format as tgfmt

# the block patterns of the Telegram renderer when they are the same; ours where the text formats need others
_BULLET, _TABLE_SEP, _QUOTE, _RULE = tgfmt._BULLET, tgfmt._TABLE_SEP, tgfmt._QUOTE, tgfmt._RULE   # noqa: SLF001
_FENCE = re.compile(r"^\s{0,3}(`{3,}|~{3,})")
_HEADING = re.compile(r"^\s{0,3}#{1,6}\s+(.*?)\s*#*\s*$")
_TASK = re.compile(r"^\[([ xX])\]\s+")
_LINK = re.compile(r"\[([^\]\n]{1,300})\]\((\S{1,2000}?)\)")
_BOLD = re.compile(r"\*\*(?=\S)([^*\n]{1,2000}?)(?<=\S)\*\*|__(?=\S)([^_\n]{1,2000}?)(?<=\S)__")
_ITALIC = re.compile(r"(?<![*\w])\*(?=\S)([^*\n]{1,2000}?)(?<=\S)\*(?![*\w])|(?<![_\w])_(?=\S)([^_\n]{1,2000}?)(?<=\S)_(?![_\w])")
_STRIKE = re.compile(r"~~(?=\S)([^~\n]{1,2000}?)(?<=\S)~~")
_CODE = re.compile(r"`([^`\n]{1,2000})`")
_SLOT = re.compile(r"\x00(\d+)\x00")
_MARKS = {"slack": ("*", "_", "~"), "whatsapp": ("*", "_", "~"), "plain": ("", "", "")}   # bold, italic, strike
LINE_MAX = 4000                    # longer lines are not parsed for inline markup (regex cost)


def _esc(text: str, flavour: str) -> str:
    """Slack mrkdwn reads &, < and > as control characters, inside code too."""
    if flavour != "slack":
        return text
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _inline(line: str, flavour: str) -> str:
    if len(line) > LINE_MAX:
        return _esc(line, flavour)
    slots: list[str] = []

    def keep(s: str) -> str:
        slots.append(s)
        return f"\x00{len(slots) - 1}\x00"

    def code(m: re.Match) -> str:
        return keep(m.group(1) if flavour == "plain" else f"`{_esc(m.group(1), flavour)}`")

    line = _CODE.sub(code, line.replace("\x00", ""))

    def link(m: re.Match) -> str:
        text, url = m.group(1), m.group(2).strip("<>")
        if flavour == "slack":                          # <, > or | in the address would end the link early
            if not re.match(r"^(https?|mailto):", url, re.I) or re.search(r"[<>|\s]", url):
                return keep(_esc(text, flavour))
            return keep(f"<{url.replace('&', '&amp;')}|{_esc(text, flavour).replace('|', '¦')}>")
        if text.strip() == url.strip():
            return keep(url)
        return keep(f"{text} ({url})")
    line = _LINK.sub(link, line)
    if flavour == "slack":                              # a channel link (a session's place): kept, never a mention
        line = re.sub(r"<#[CG][A-Z0-9]{2,20}(?:\|[^<>|]{0,80})?>", lambda m: keep(m.group(0)), line)
    for rx, mark in zip((_BOLD, _ITALIC, _STRIKE), _MARKS[flavour]):
        line = rx.sub(lambda m, mark=mark: keep(f"{mark}{_esc(m.group(m.lastindex), flavour)}{mark}"), line)
    line = _esc(line, flavour)                          # mrkdwn control characters (outside our own markup)
    for _ in range(3):                                  # nested slots (a link inside bold)
        if "\x00" not in line:
            break
        line = _SLOT.sub(lambda m: slots[int(m.group(1))], line)
    return line


def _table(rows: list[str]) -> list[str]:
    """A Markdown table as aligned plain columns (inside a code block when the flavour has one)."""
    cells = [[c.strip() for c in r.strip().strip("|").split("|")] for r in rows if not _TABLE_SEP.match(r)]
    if not cells:
        return []
    n = max(len(r) for r in cells)
    widths = [max(len(r[k]) if k < len(r) else 0 for r in cells) for k in range(n)]
    return ["  ".join((r[k] if k < len(r) else "").ljust(widths[k]) for k in range(n)).rstrip() for r in cells]


def convert(md: str, flavour: str) -> str:
    """Markdown -> one text in `flavour` (not cut)."""
    md = (md or "").replace("\r\n", "\n").strip()
    if flavour == "html":
        return tgfmt.to_html(md)
    out: list[str] = []
    lines = md.split("\n")
    k, fence = 0, ""
    while k < len(lines):
        ln = lines[k]
        m = _FENCE.match(ln)
        if fence:
            if m and m.group(1)[0] == fence[0] and len(m.group(1)) >= len(fence) and not ln.strip()[len(m.group(1)):].strip():
                fence = ""
                if flavour != "plain":
                    out.append("```")
            else:
                if flavour != "plain" and ln.lstrip().startswith("```"):   # inside the ``` it is reopened as: no closer
                    cut = ln.index("`") + 1
                    ln = ln[:cut] + "\u200b" + ln[cut:]
                out.append(_esc(ln, flavour))
            k += 1
            continue
        if m:
            fence = m.group(1)
            if flavour != "plain":
                # always opened as ``` (+ its language in markdown): closed as ``` and reopened as ``` by split()
                lang = ln.strip()[len(fence):].strip().replace("`", "")
                out.append("```" + ("" if flavour in ("whatsapp", "slack") else lang))
            k += 1
            continue
        if "|" in ln and k + 1 < len(lines) and _TABLE_SEP.match(lines[k + 1]):
            rows = []
            while k < len(lines) and "|" in lines[k]:
                rows.append(lines[k])
                k += 1
            body = _table(rows)
            out += (body if flavour == "plain" else ["```", *(_esc(r, flavour) for r in body), "```"])
            continue
        if flavour == "markdown":
            out.append(ln)
            k += 1
            continue
        h = _HEADING.match(ln)
        if h:
            title = _inline(h.group(1), flavour)
            out.append(title if flavour == "plain" else f"*{title.strip('*')}*")
        elif bm := _BULLET.match(ln):
            ind, item = bm.groups()
            t = _TASK.match(item)
            mark = ("☑ " if t.group(1) in "xX" else "☐ ") if t else "• "
            item = item[t.end():] if t else item
            out.append(f"{' ' * min(len(ind), 6)}{mark}{_inline(item, flavour)}")
        elif q := _QUOTE.match(ln):
            out.append(("> " if flavour in ("slack", "whatsapp") else "│ ") + _inline(q.group(1), flavour))
        elif _RULE.match(ln):
            out.append("──────")
        else:
            out.append(_inline(ln, flavour))
        k += 1
    if fence and flavour != "plain":
        out.append("```")
    return "\n".join(out).strip()


def split(text: str, limit: int) -> list[str]:
    """Cut a converted text into messages of at most `limit` characters: between paragraphs, else lines, else
    hard; a code block cut in two is closed and reopened."""
    text = (text or "").strip()
    if len(text) <= limit:
        return [text] if text else []
    out: list[str] = []
    cur: list[str] = []
    size, in_code = 0, False
    lim = max(50, limit - 8)                     # room to close / reopen a code block

    def flush(reopen: bool) -> None:
        nonlocal cur, size
        if cur:
            body = "\n".join(cur)
            if reopen:
                body += "\n```"
            out.append(body.strip())
        cur = ["```"] if reopen else []
        size = 4 if reopen else 0

    for ln in text.split("\n"):
        pieces = [ln[k:k + lim] for k in range(0, len(ln), lim)] or [""]
        for p in pieces:
            if size + len(p) + 1 > lim:
                flush(in_code)
            cur.append(p)
            size += len(p) + 1
        if ln.strip().startswith("```"):
            in_code = not in_code
        elif not ln.strip() and not in_code and size > lim * 0.6:
            flush(False)                          # a paragraph boundary late in the message: a natural cut
    flush(False)
    return [m for m in out if m.strip() and m.strip() != "```"]


def render(md: str, flavour: str, limit: int) -> list[str]:
    """Markdown -> the messages to send."""
    if flavour == "html":
        return tgfmt.render(md or "", limit)
    return split(convert(md, flavour), limit)

