"""Markdown (Claude output) -> Telegram HTML, split into messages of at most 4096 UTF-16 units.

Telegram's HTML mode supports a small subset: <b> <i> <u> <s> <code> <pre> <a href> <blockquote>.
Only `<`, `>` and `&` need escaping, which makes it far more robust than MarkdownV2 for arbitrary
model output.

Strategy: the markdown is cut into *blocks* (fenced code, tables, paragraphs/lists) first, each
block is rendered on its own (so a tag never spans two blocks), then blocks are packed greedily
into messages. A block larger than the limit is split on line boundaries (code blocks are
re-opened in every piece) and, as a last resort, on characters.
"""
from __future__ import annotations

import html
import re
from collections.abc import Iterable

LIMIT = 4096


def _u16(s: str) -> int:
    """Length as Telegram counts it: UTF-16 units, so an emoji outside the BMP counts 2 (measuring in
    characters let a message full of emoji go over the limit and be refused)."""
    return len(s.encode("utf-16-le", "surrogatepass")) // 2

_FENCE = re.compile(r"^\s{0,3}(`{3,}|~{3,})\s*([\w+#.-]{0,30})\s*$")
# The closing "###" is stripped in code: a lazy group before "\s*#*\s*$" backtracks
# cubically on a long run of spaces.
_HEADING = re.compile(r"^\s{0,3}#{1,6}\s+(.*)$")
_BULLET = re.compile(r"^(\s*)[-*+]\s+(.*)$")
_NUMBERED = re.compile(r"^(\s*)(\d{1,3})[.)]\s+(.*)$")
_QUOTE = re.compile(r"^\s{0,3}>\s?(.*)$")
_RULE = re.compile(r"^\s{0,3}([-*_])(\s*\1){2,}\s*$")
_TABLE_SEP = re.compile(r"^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)*\|?\s*$")
_TASK = re.compile(r"^\[([ xX])\]\s+(.*)$")
_URL_OK = re.compile(r"^(https?|tg|mailto):", re.I)
_SLOT = re.compile(r"\x00(\d+)\x00")
_CODE_SPAN = re.compile(r"(`+)(.+?)\1")
_LINK = re.compile(r"!?\[([^\]\n]*)\]\(([^)\s]+)(?:\s+\"[^\"]*\")?\)")
_AUTOLINK = re.compile(r"<((?:https?|mailto):[^>\s\x00]+)>")
_EMPHASIS = [(re.compile(r"\*\*(?=\S)(.+?)(?<=\S)\*\*"), r"<b>\1</b>"),
             (re.compile(r"(?<![\w])__(?=\S)(.+?)(?<=\S)__(?![\w])"), r"<b>\1</b>"),
             (re.compile(r"~~(?=\S)(.+?)(?<=\S)~~"), r"<s>\1</s>"),
             (re.compile(r"(?<![\w*])\*(?=[^\s*])(.+?)(?<=[^\s*])\*(?![\w*])"), r"<i>\1</i>"),
             (re.compile(r"(?<![\w])_(?=[^\s_])(.+?)(?<=[^\s_])_(?![\w])"), r"<i>\1</i>")]


def escape(text: str) -> str:
    """Escape the three characters Telegram HTML cares about."""
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _safe_url(url: str) -> str | None:
    url = url.strip().strip("<>")
    if _URL_OK.match(url):
        return html.escape(url, quote=True)
    return None


INLINE_MAX = 2000  # the lazy `(.+?)` patterns are quadratic: a longer line is sent as plain text


def inline(text: str) -> str:
    """Render inline markdown (code, links, bold, italic, strike) of one line/paragraph."""
    if len(text) > INLINE_MAX:
        return escape(text.replace("\x00", ""))
    slots: list[str] = []

    def keep(fragment: str) -> str:
        slots.append(fragment)
        return f"\x00{len(slots) - 1}\x00"

    text = text.replace("\x00", "")
    # inline code (``a`b`` or `a`) - content is verbatim
    text = _CODE_SPAN.sub(lambda m: keep(f"<code>{escape(m.group(2).strip())}</code>"), text)

    def _label(src: str) -> str:
        # the label may hold code slots already: render the text around them, keep the slots
        parts = _SLOT.split(src)
        return "".join(slots[int(x)] if i % 2 else inline(x) for i, x in enumerate(parts))

    # links [label](url) and autolinks <https://…>
    def _link(m: re.Match) -> str:
        # a code slot inside the url would put <code> into href: not a link then
        url = _safe_url(m.group(2)) if "\x00" not in m.group(2) else None
        label = _label(m.group(1)) if m.group(1) else escape(m.group(2))
        return keep(f'<a href="{url}">{label}</a>') if url else keep(escape(m.group(0)))

    text = _LINK.sub(_link, text)
    text = _AUTOLINK.sub(lambda m: keep(f'<a href="{_safe_url(m.group(1))}">{escape(m.group(1))}</a>'), text)
    text = escape(text)
    for rx, tag in _EMPHASIS:
        text = rx.sub(tag, text)
    text = _nest(text)
    # restore protected fragments (nested slots from link labels resolve recursively)
    for _ in range(3):
        if "\x00" not in text:
            break
        text = _SLOT.sub(lambda m: slots[int(m.group(1))], text)
    return text


_EMPH_TAG = re.compile(r"</?[bis]>")
_EMPTY_TAG = re.compile(r"<([bis])></\1>")


def _nest(text: str) -> str:
    """Crossed markers (`**a *b** c*`) give crossed tags, which Telegram refuses: close the inner tags before
    the outer one ends and reopen them after. Only our tags can match (the text itself is escaped)."""
    if not _EMPH_TAG.search(text):
        return text
    out: list[str] = []
    stack: list[str] = []
    pos = 0
    for m in _EMPH_TAG.finditer(text):
        out.append(text[pos:m.start()])
        pos = m.end()
        tag = m.group(0).strip("</>")
        if not m.group(0).startswith("</"):
            stack.append(tag)
            out.append(m.group(0))
            continue
        if tag not in stack:
            continue
        crossed: list[str] = []
        while stack[-1] != tag:
            crossed.append(stack.pop())
            out.append(f"</{crossed[-1]}>")
        stack.pop()
        out.append(m.group(0))
        for t in reversed(crossed):
            stack.append(t)
            out.append(f"<{t}>")
    out.append(text[pos:])
    out.extend(f"</{t}>" for t in reversed(stack))
    return _EMPTY_TAG.sub("", "".join(out))


def _code_block(code: str, lang: str) -> str:
    body = escape(code)
    if lang:
        return f'<pre><code class="language-{escape(lang)}">{body}</code></pre>'
    return f"<pre>{body}</pre>"


def _line(raw: str) -> str:
    """Render one non-code line (heading, list item, quote, rule or text)."""
    if _RULE.match(raw):
        return "──────────"
    m = _HEADING.match(raw)
    if m:
        return f"<b>{inline(m.group(1).rstrip().rstrip('#').rstrip())}</b>"
    m = _BULLET.match(raw)
    if m:
        indent = "  " * (len(m.group(1).expandtabs(2)) // 2)
        item = m.group(2)
        t = _TASK.match(item)
        if t:
            return f"{indent}{'☑' if t.group(1).strip() else '☐'} {inline(t.group(2))}"
        return f"{indent}• {inline(item)}"
    m = _NUMBERED.match(raw)
    if m:
        indent = "  " * (len(m.group(1).expandtabs(2)) // 2)
        return f"{indent}{m.group(2)}. {inline(m.group(3))}"
    return inline(raw)


# ---- blocks -------------------------------------------------------------------------------
# A block is (kind, payload): ("code", (lang, code)), ("table", text), ("quote", [lines]),
# ("text", [lines]). Blank lines separate text blocks.
Block = tuple


def blocks(md: str) -> list[Block]:
    """Cut markdown into renderable blocks."""
    out: list[Block] = []
    lines = md.replace("\r\n", "\n").split("\n")
    i, n = 0, len(lines)
    para: list[str] = []

    def flush() -> None:
        if para:
            out.append(("text", list(para)))
            para.clear()

    while i < n:
        ln = lines[i]
        fm = _FENCE.match(ln)
        if fm:
            flush()
            fence, lang = fm.group(1), fm.group(2)
            j = i + 1
            body: list[str] = []
            while j < n and not (lines[j].strip().startswith(fence[0] * len(fence))
                                 and lines[j].strip().strip(fence[0]) == ""):
                body.append(lines[j])
                j += 1
            out.append(("code", (lang, "\n".join(body))))
            i = j + 1
            continue
        if ln.lstrip().startswith("|") and i + 1 < n and _TABLE_SEP.match(lines[i + 1]):
            flush()
            j = i
            rows: list[str] = []
            while j < n and lines[j].strip().startswith("|"):
                rows.append(lines[j].strip())
                j += 1
            out.append(("table", "\n".join(rows)))
            i = j
            continue
        if _QUOTE.match(ln):
            flush()
            q: list[str] = []
            while i < n and _QUOTE.match(lines[i]):
                q.append(_QUOTE.match(lines[i]).group(1))
                i += 1
            out.append(("quote", q))
            continue
        if not ln.strip():
            flush()
        else:
            para.append(ln)
        i += 1
    flush()
    return out


def _cells(row: str) -> list[str]:
    """Cells of one `| a | b |` row (a `\\|` stays inside its cell)."""
    row = row.strip()
    row = row[1:] if row.startswith("|") else row
    row = row[:-1] if row.endswith("|") and not row.endswith("\\|") else row
    return [c.strip().replace("\\|", "|") for c in re.split(r"(?<!\\)\|", row)]


def _table_lines(table: str) -> list[str]:
    """A markdown table as a list readable on a phone: one bullet per row, its first cell in bold,
    the other cells on their own lines as "header: value". Telegram has no tables, and a <pre> grid
    of long cells wraps into an unreadable wall of pipes."""
    rows = [r for r in table.split("\n") if r.strip() and not _TABLE_SEP.match(r)]
    if not rows:
        return []
    head, out = _cells(rows[0]), []
    for r in rows[1:] or rows[:1]:
        cells = _cells(r)
        first = next((i for i, c in enumerate(cells) if c), None)
        if first is None:
            continue
        out.append(f"• <b>{inline(cells[first])}</b>")
        for i, c in enumerate(cells[first + 1:], first + 1):
            if not c:
                continue
            h = head[i] if i < len(head) and rows[1:] else ""
            out.append(f"   <i>{inline(h)}</i>: {inline(c)}" if h else f"   {inline(c)}")
    return out


def _rendered(b: Block) -> list[str]:
    """The rendered lines of a table, text or quote block."""
    return _table_lines(b[1]) if b[0] == "table" else [_line(x) for x in b[1]]


def _render_block(b: Block, lines: list[str] | None = None) -> str:
    """One block as HTML (`lines`: its rendered lines, when already known)."""
    kind, payload = b
    if kind == "code":
        return _code_block(payload[1], payload[0])
    body = "\n".join(_rendered(b) if lines is None else lines)
    return f"<blockquote>{body}</blockquote>" if kind == "quote" else body


def to_html(md: str) -> str:
    """Convert a whole markdown text to one Telegram HTML string (no length limit)."""
    return "\n\n".join(_render_block(b) for b in blocks(md or "")).strip()


def _pack(frags: Iterable[tuple[str, str]], limit: int, skip_blank: bool = False) -> list[str]:
    """Join (html, separator before it) fragments greedily into messages of at most `limit` UTF-16 units."""
    msgs: list[str] = []
    cur, n = "", 0                                           # n = _u16(cur), kept as it grows
    for f, sep in frags:
        if skip_blank and not f.strip():
            continue
        m = _u16(f)
        if not cur:
            cur, n = f, m
        elif n + len(sep) + m <= limit:
            cur, n = cur + sep + f, n + len(sep) + m
        else:
            msgs.append(cur)
            cur, n = f, m
    if cur:
        msgs.append(cur)
    return msgs


def _split_big(b: Block, limit: int, lines: list[str] | None = None) -> list[str]:
    """Render a block that does not fit into one message as several valid fragments."""
    kind, payload = b
    if kind == "code":
        lang, code = payload
        overhead = _u16(_code_block("", lang))
        pieces: list[str] = []
        cur, n = "", 0                                       # n = _u16(escape(cur)): escaping goes char by char
        for ln in code.split("\n"):
            m = _u16(escape(ln))
            if cur and n + 1 + m + overhead > limit:
                pieces.append(cur)
                cur, n = ln, m
            else:
                cur, n = (cur + "\n" + ln, n + 1 + m) if cur else (ln, m)
            if n + overhead > limit:                            # one gigantic line: cut it all at once
                cut = max(1, (limit - overhead) // 5)          # worst case: every char -> &amp;
                chunks = [cur[k:k + cut] for k in range(0, len(cur), cut)]
                pieces.extend(chunks[:-1])
                cur = chunks[-1] if chunks else ""
                n = _u16(escape(cur))
        if cur:
            pieces.append(cur)
        return [_code_block(p, lang) for p in pieces]
    lines = _rendered(b) if lines is None else lines
    step = max(1, (limit - 30) // 5)
    if kind == "table":                                      # rendered lines, packed like text
        rows: list[str] = []
        for r in lines:
            if _u16(r) > limit - 30:                          # a monster cell: its text, escaped, in pieces
                plain_r = strip_tags(r)
                rows += [escape(plain_r[k:k + step]) for k in range(0, len(plain_r), step)]
            else:
                rows.append(r)
        return _pack(((x, "\n") for x in rows), limit)
    wrap = (lambda s: f"<blockquote>{s}</blockquote>") if kind == "quote" else (lambda s: s)
    room = limit - _u16(wrap(""))
    frags: list[str] = []
    cur_lines: list[str] = []
    n = 0                                                    # _u16("\n".join(cur_lines))
    for ln, r in zip(payload, lines):
        m = _u16(r)
        if m > limit - 30:                                   # split a monster line on chars
            if cur_lines:
                frags.append(wrap("\n".join(cur_lines)))
                cur_lines = []
            frags.extend(wrap(escape(ln[k:k + step])) for k in range(0, len(ln), step))
            continue
        if cur_lines and n + 1 + m > room:
            frags.append(wrap("\n".join(cur_lines)))
            cur_lines, n = [r], m
        else:
            n = n + 1 + m if cur_lines else m
            cur_lines.append(r)
    if cur_lines:
        frags.append(wrap("\n".join(cur_lines)))
    return frags


def render(md: str, limit: int = LIMIT) -> list[str]:
    """Markdown -> list of Telegram HTML messages, each at most `limit` UTF-16 units.

    Messages are cut between blocks (paragraphs, lists, code blocks) whenever possible, so
    every message is valid HTML on its own.
    """
    frags: list[tuple[str, str]] = []                  # (html, separator before it)
    for b in blocks(md or ""):
        lines = None if b[0] == "code" else _rendered(b)
        r = _render_block(b, lines)
        if _u16(r) <= limit:
            frags.append((r, "\n\n"))
        elif b[0] in ("text", "table"):                 # lines stand alone: fill the current message first
            frags.extend((x, "\n\n" if k == 0 else "\n")
                         for k, x in enumerate(y for f in _split_big(b, limit, lines) for y in f.split("\n")))
        else:
            frags.extend((f, "\n\n") for f in _split_big(b, limit, lines))
    return _pack(frags, limit, skip_blank=True)


def code(text: str, limit: int = LIMIT) -> list[str]:
    """Verbatim text (command output) as <pre> blocks, split on lines to fit `limit`."""
    b = ("code", ("", text or ""))
    r = _render_block(b)
    return [r] if _u16(r) <= limit else _split_big(b, limit)


def plain(text: str, limit: int = LIMIT) -> list[str]:
    """Escape plain text and split it on line boundaries (for notifications)."""
    step = max(1, limit // 5)                    # worst case: every char becomes "&amp;"
    parts = (part for ln in (text or "").split("\n")
             for part in ([ln] if _u16(escape(ln)) <= limit else [ln[k:k + step] for k in range(0, len(ln), step)]))
    return _pack(((escape(p), "\n") for p in parts), limit) or [""]


def head(text: str, n: int) -> str:
    """The start of `text`, at most `n` characters, cut at a line (or else a word) boundary, with a
    visible "…" when something was dropped. Long reports keep their beginning: the title and summary."""
    text = (text or "").strip()
    if len(text) <= n:
        return text
    cut = text[:n]
    nl = cut.rfind("\n")
    if nl >= n // 2:
        return cut[:nl].rstrip() + "\n…"
    if " " in cut[n // 2:]:
        cut = cut[:cut.rfind(" ")]
    return cut.rstrip() + "…"


def tail(text: str, n: int) -> str:
    """The end of `text` (command output: the error is at the end), cut at a line boundary."""
    text = (text or "").strip()
    if len(text) <= n:
        return text
    cut = text[-n:]
    nl = cut.find("\n")
    if 0 <= nl <= n // 2:
        cut = cut[nl + 1:]
    return "…\n" + cut.lstrip("\n")


_MD_MARK = [
    (re.compile(r"```[\w+#.-]*"), ""), (re.compile(r"!?\[([^\]\n]*)\]\([^)\s]+\)"), r"\1"),
    (re.compile(r"^\s{0,3}#{1,6}\s+", re.M), ""), (re.compile(r"^\s{0,3}>\s?", re.M), ""),
    (re.compile(r"^\s*[-*+]\s+(\[[ xX]\]\s+)?", re.M), "• "), (re.compile(r"^\s*\|?\s*:?-{2,}[-:| ]*$", re.M), ""),
    (re.compile(r"\*\*|__|~~|`"), ""), (re.compile(r"(?<![\w*])\*(?=\S)|(?<=\S)\*(?![\w*])"), ""),
    (re.compile(r"\s*\|\s*"), " · "),
]


def preview(md: str, n: int) -> str:
    """One-line plain-text preview of markdown (no markers, no pipes), at most `n` characters."""
    text = md or ""
    for rx, rep in _MD_MARK:
        text = rx.sub(rep, text)
    text = re.sub(r"(?:\s*·\s*)+", " · ", " ".join(text.split())).strip(" ·")
    if len(text) > n:
        text = text[:n - 1]
        text = (text[:text.rfind(" ")] if " " in text[n // 2:] else text).rstrip(" ·,;:") + "…"
    return text


def strip_tags(html_text: str) -> str:
    """Fallback when Telegram rejects our HTML: plain text with entities decoded."""
    return html.unescape(re.sub(r"<[^>]+>", "", html_text))
