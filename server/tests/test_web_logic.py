"""Pure helpers of the interface, run by Node on their TypeScript source (skipped without a Node that strips types)."""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

WEB = Path(__file__).resolve().parents[2] / "web" / "src"


def _run_ts(tmp_path: Path, source: Path, script: str):
    """Import `source` (only type imports allowed) as `m` and print JSON.stringify of `script`'s value."""
    node = shutil.which("node")
    if not node:
        pytest.skip("node not installed")
    (tmp_path / "mod.ts").write_text(source.read_text(encoding="utf-8"), encoding="utf-8")
    (tmp_path / "main.mjs").write_text(
        f"import * as m from './mod.ts'\nconsole.log(JSON.stringify(await (async () => {{ {script} }})()))\n",
        encoding="utf-8")
    r = subprocess.run([node, "--experimental-strip-types", "--no-warnings", "main.mjs"], cwd=tmp_path,
                       capture_output=True, text=True, timeout=60)
    if r.returncode and ("strip-types" in r.stderr or "Unknown file extension" in r.stderr):
        pytest.skip("this node cannot strip types")
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout)


SCHEDULE = WEB / "features" / "crons" / "schedule.ts"


def test_a_cron_step_that_does_not_divide_the_hour_or_the_day_is_custom(tmp_path):
    kinds = _run_ts(tmp_path, SCHEDULE, """return ['*/45 * * * *', '*/7 * * * *', '0 */7 * * *', '0 */5 * * *',
        '*/15 * * * *', '*/20 * * * *', '30 */6 * * *', '0 */12 * * *'].map((e) => m.toPreset(e).kind)""")
    assert kinds == ["custom"] * 4 + ["minutes", "minutes", "hours", "hours"]


def test_the_default_one_time_date_is_a_whole_hour_in_the_configured_zone(tmp_path):
    out = _run_ts(tmp_path, SCHEDULE, """const t = Date.UTC(2026, 10, 14, 10, 0) / 1000
        return ['Asia/Kolkata', 'Asia/Kathmandu', 'Australia/Adelaide', 'UTC', 'Europe/Paris']
          .map((z) => [m.defaultOnceAt(z, t), m.defaultOnceAt(z, t + 1)])""")
    assert out == [["2026-11-14T16:00", "2026-11-14T17:00"], ["2026-11-14T17:00", "2026-11-14T17:00"],
                   ["2026-11-14T21:00", "2026-11-14T22:00"], ["2026-11-14T11:00", "2026-11-14T11:00"],
                   ["2026-11-14T12:00", "2026-11-14T12:00"]]


def test_a_zone_the_browser_refuses_falls_back_instead_of_throwing(tmp_path):
    t = 1794816000                                         # 2026-11-16T08:00:00Z
    out = _run_ts(tmp_path, SCHEDULE, f"return [m.inputInZone({t}, 'Factory'), m.defaultOnceAt('Factory', {t})]")
    assert out == ["2026-11-16T08:00", "2026-11-16T09:00"]
    out = _run_ts(tmp_path, WEB / "lib" / "format.ts", f"return [m.fmtDate({t}, 'en', 'Factory', {{timeZone: 'Factory'}}) !== '',"
                  f" m.fmtDate({t}, 'en', 'UTC', {{dateStyle: 'short', timeStyle: 'short'}})]")
    assert out == [True, "11/16/26, 8:00 AM"]


def test_a_legacy_zone_of_the_browser_is_listed_under_the_name_the_server_accepts(tmp_path):
    out = _run_ts(tmp_path, WEB / "lib" / "timezones.ts", """const zones = m.timezoneOptions().map((o) => o.value)
        return [m.canonicalTimezone('Asia/Calcutta'), m.canonicalTimezone('Europe/Paris'), zones.includes('Asia/Calcutta'),
                zones.includes('Asia/Kolkata'), zones.length === new Set(zones).size]""")
    assert out == ["Asia/Kolkata", "Europe/Paris", False, True, True]

def test_a_task_whose_project_is_gone_is_listed_where_it_is_counted(tmp_path):
    out = _run_ts(tmp_path, WEB / "features" / "tasks" / "model.ts", """
        const task = (id, project_id) => ({ id, title: id, notes: '', status: 'todo', priority: 0, project_id, labels: [], due: null })
        const projects = [{ id: 'p_a', name: 'A' }]
        const tasks = m.withKnownProjects([task('t1', 'p_gone'), task('t2', 'p_a'), task('t3', null)], projects)
        const none = { ...m.EMPTY_FILTERS, project: 'none' }
        return [m.projectStats(tasks, projects, '2026-11-14').get('')?.total,
                tasks.filter((x) => m.matches(x, none, '2026-11-14')).map((x) => x.id), tasks[1].project_id]""")
    assert out == [2, ["t1", "t3"], "p_a"]


def test_the_quick_add_of_a_board_column_keeps_the_focus_while_it_adds():
    src = (WEB / "features" / "tasks" / "Board.tsx").read_text(encoding="utf-8")
    end = src.index("placeholder={t('tasks.quickAddPlaceholder')}")
    field = src[src.rindex("<Input", 0, end):end]
    assert "readOnly={busy}" in field and "disabled=" not in field


def test_the_agents_layout_never_reads_a_project_name_from_the_prototype():
    # a project named "constructor" (a valid slug) with 2 agents: lay.agents[p] was Object, and the page crashed
    src = (WEB / "features" / "agents" / "layout.tsx").read_text(encoding="utf-8")
    assert not re.search(r"lay\.(?:agents|colors)\[", src)
    assert "Array.isArray(list)" in src


def test_a_group_limit_keeps_what_is_typed_until_the_field_is_left():
    # Bounding on every key turned an emptied field into 1, then typing 5 gave 15 (or 6).
    src = (WEB / "features" / "agents" / "GroupForm.tsx").read_text()
    assert "value={String(f.limits[k])}" not in src
    field = re.search(r"function LimitInput\(.*?\n}\n", src, re.S)
    assert field and "value={text}" in field[0] and "onBlur={() => setText(String(value))}" in field[0]


def test_save_a_copy_never_picks_the_name_of_a_hidden_file():
    """The copy is written without a mtime check: its name must avoid hidden files too, not only the shown ones."""
    view = (WEB / "pages" / "files" / "FileView.tsx").read_text(encoding="utf-8")
    page = (WEB / "pages" / "files" / "index.tsx").read_text(encoding="utf-8")
    assert "const taken = new Set((folder ?? siblings).map((s) => s.name))" in view
    assert re.search(r"<FileView [^>]*folder=\{list\?\.entries\}", page)


NAV_PICTURE = WEB / "features" / "browser" / "useNavPicture.ts"


def _nav_picture(tmp_path: Path, script: str):
    """Run useNavPicture with a stubbed React (one effect at a time), fetch and blob URLs; `script` returns the value."""
    src = NAV_PICTURE.read_text(encoding="utf-8")
    src = src.replace("import * as React from 'react'", "const React = (globalThis as any).R")
    src = src.replace("import { seg } from '@/lib/api'", "const seg = encodeURIComponent")
    (tmp_path / "hook.ts").write_text(src, encoding="utf-8")
    stubs = """
let cleanup
const sets = [], created = [], revoked = []
let n = 0
globalThis.R = { useState: (v) => [v, (x) => sets.push(x)], useEffect: (f) => { cleanup = f() } }
globalThis.document = { visibilityState: 'visible' }
URL.createObjectURL = () => { const u = 'blob:' + ++n; created.push(u); return u }
URL.revokeObjectURL = (u) => revoked.push(u)
const wait = () => new Promise((r) => setTimeout(r, 10))
const { useNavPicture } = await import('./hook.ts')
"""
    return _run_main(tmp_path, stubs + script)


def _run_main(tmp_path: Path, body: str):
    node = shutil.which("node")
    if not node:
        pytest.skip("node not installed")
    (tmp_path / "main.mjs").write_text(f"{body}\nconsole.log(JSON.stringify(out))\nprocess.exit(0)\n", encoding="utf-8")
    r = subprocess.run([node, "--experimental-strip-types", "--no-warnings", "main.mjs"], cwd=tmp_path,
                       capture_output=True, text=True, timeout=60)
    if r.returncode and ("strip-types" in r.stderr or "Unknown file extension" in r.stderr):
        pytest.skip("this node cannot strip types")
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout)


def test_a_nav_picture_closed_while_it_downloads_leaves_no_blob_url(tmp_path):
    out = _nav_picture(tmp_path, """
let release
globalThis.fetch = async () => ({ status: 200, blob: () => new Promise((r) => (release = () => r(new Blob(['x'])))) })
useNavPicture('p1', 'me', true)
await wait()
cleanup()            // the panel is closed while the picture is still downloading
release()
await wait()
const out = { leaked: created.filter((u) => !revoked.includes(u)), shown: sets.filter(Boolean) }
""")
    assert out == {"leaked": [], "shown": []}


def test_a_nav_picture_never_shows_the_revoked_picture_of_the_previous_profile(tmp_path):
    out = _nav_picture(tmp_path, """
globalThis.fetch = async (u) => u.includes('/p1/') ? { status: 200, blob: async () => new Blob(['x']) } : { status: 503 }
useNavPicture('p1', 'me', true)
await wait()
cleanup()
useNavPicture('p2', 'me', true)      // p2 is still starting: no picture yet
await wait()
cleanup()
const last = sets[sets.length - 1]
const out = { last, revoked: revoked.includes(last) }
""")
    assert out == {"last": None, "revoked": False}


def test_a_long_code_block_is_shown_without_colours_and_markdown_sooner(tmp_path):
    out = _run_ts(tmp_path, WEB / "components" / "ui" / "highlightLimit.ts", """return [
        m.canHighlight('markdown', 20000), m.canHighlight('MD', 3001), m.canHighlight('md', 3000),
        m.canHighlight('java', 20001), m.canHighlight('java', 20000), m.canHighlight('python', 500)]""")
    assert out == [False, False, True, False, True, True]
    src = (WEB / "components" / "ui" / "markdown.tsx").read_text(encoding="utf-8")
    assert re.search(r"if \(!canHighlight\(lang, text\.length\)\) continue\s+code\.children = ll\.highlight\(lang, text\)", src)


def _html_to_text(tmp_path: Path, tree: str, body: str):
    """Run htmlToText (plainText.ts imports remark: only its HTML part is taken) on a small fake DOM built by `tree`
    (node has no DOMParser), then `body` (`run()` gives the text)."""
    src = (WEB / "features" / "files" / "plainText.ts").read_text(encoding="utf-8")
    part = src[src.index("// Trims written as loops"):src.index("export function markdownToText(")] + \
        src[src.index("const HTML_SKIP"):src.index("/** Cells separated by tabs")]
    dom = """
class T { constructor(v) { this.nodeType = 3; this.nodeValue = v; this.childNodes = [] } }
class E {
  constructor(tag, attrs, kids) {
    this.nodeType = 1; this.tagName = tag.toUpperCase(); this.attrs = attrs; this.childNodes = []; this.parentElement = null
    for (const k of kids) this.add(typeof k === 'string' ? new T(k) : k)
  }
  add(k) { if (k.nodeType === 1) { k.parentElement = this; k.previousElementSibling = this.last ?? null; this.last = k } this.childNodes.push(k) }
  getAttribute(a) { return this.attrs[a] ?? null }
  closest(sel) { for (let e = this; e; e = e.parentElement) if (e.tagName === sel.toUpperCase()) return e; return null }
}
const h = (tag, attrs, ...kids) => new E(tag, attrs, kids)
let BODY
globalThis.DOMParser = class { parseFromString() { return { body: BODY } } }
"""
    (tmp_path / "main.ts").write_text(dom + part + f"\nBODY = (() => {{ {tree} }})()\nconst run = () => htmlToText('')\n"
                                      f"console.log(JSON.stringify((() => {{ {body} }})()))\n", encoding="utf-8")
    node = shutil.which("node")
    if not node:
        pytest.skip("node not installed")
    r = subprocess.run([node, "--experimental-strip-types", "--no-warnings", "main.ts"], cwd=tmp_path,
                       capture_output=True, text=True, timeout=120)
    if r.returncode and ("strip-types" in r.stderr or "Unknown file extension" in r.stderr):
        pytest.skip("this node cannot strip types")
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout)


def test_html_to_text_keeps_its_layout(tmp_path):
    tree = """return h('body', {}, h('h1', {}, 'Title '), h('p', {}, 'one  ', h('b', {}, 'two'), h('br', {}), 'three'),
      h('ul', {}, h('li', {}, 'a'), h('li', {}, 'b', h('ol', { start: '3' }, h('li', {}, 'x'), h('li', {}, 'y')))),
      h('table', {}, h('tr', {}, h('td', {}, 'c1'), h('td', {}, 'c2')), h('tr', {}, h('td', {}, 'd1'), h('td', {}, 'd2'))),
      h('pre', {}, '  code\\n  more'), h('div', {}, h('img', { alt: 'pic' }), ' end'))"""
    assert _html_to_text(tmp_path, tree, "return run()") == (
        "Title\n\none two\nthree\n\n- a\n- b\n  3. x\n  4. y\n\nc1\tc2\nd1\td2\n\n  code\n  more\n\npic end")


def test_html_to_text_of_a_long_page_takes_linear_time(tmp_path):
    """40 000 paragraphs (870 KB of HTML), 40 000 list items, a table of 40 000 cells: each took 10 to 90 s before
    (regexes and replaces over the whole text at each block, list numbers counted from the first item each time)."""
    tree = """const ps = []; for (let i = 0; i < 40000; i++) ps.push(h('p', {}, `paragraph ${i}`))
      const lis = []; for (let i = 0; i < 40000; i++) lis.push(h('li', {}, `item ${i}`))
      const trs = []; for (let i = 0; i < 4000; i++) { const tds = []; for (let j = 0; j < 10; j++) tds.push(h('td', {}, `v${i}-${j}`)); trs.push(h('tr', {}, ...tds)) }
      return h('body', {}, ...ps, h('ol', {}, ...lis), h('table', {}, ...trs))"""
    out = _html_to_text(tmp_path, tree, """const t0 = performance.now(); const s = run()
      return [Math.round(performance.now() - t0), s.split('\\n').length, s.endsWith('v3999-8\\tv3999-9'), s.includes('\\n40000. item 39999\\n')]""")
    assert out[1:] == [40000 * 2 + 1 + 40000 + 1 + 4000 - 1, True, True]
    assert out[0] < 10_000, out


def test_the_context_window_and_the_draft_attachments_read_stored_data_with_their_types():
    util = (WEB / "pages" / "sessions" / "util.ts").read_text(encoding="utf-8")
    body = util[util.index("export function windowOf"):util.index("export function modelLabel")]
    assert "Object.hasOwn(windows" in body and not re.search(r"windows\[(chosen|real)\]", body)   # `constructor` is not a window
    store = (WEB / "pages" / "sessions" / "store.ts").read_text(encoding="utf-8")
    atts = store[store.index("export function loadAtts"):store.index("export function saveAtts")]
    assert "typeof a.name === 'string'" in atts and "Number.isFinite(a.size)" in atts


def test_the_project_filter_puts_stacked_sessions_and_widths_back(tmp_path):
    store = (WEB / "pages" / "sessions" / "store.ts").read_text(encoding="utf-8")   # (runtime imports: cut out the strip helpers)
    mod = tmp_path / "strip.ts"
    mod.write_text("type Col = any\n" + store[store.index("export const MAX_STACK"):store.index("export const ROW_SPLIT_MIN")],
                   encoding="utf-8")
    run = tmp_path / "run"
    run.mkdir()
    out = _run_ts(run, mod, """const proj = {a: 'A', b: 'A', c: 'B', d: 'B', e: 'A', f: 'A'}
        const inA = (c) => proj[c.key] === 'A'
        const S = (cols, widths = {}) => ({cols, widths, hidden: [], hiddenOrder: [], hiddenLayout: {above: {}, widths: {}}, focused: null})
        const round = (s) => m.filterCols(m.filterCols(s, inA), null)
        const fmt = (s) => [s.cols.map((c) => c.key + (c.below ? '^' : '')).join(' '), s.widths, s.hidden.length]
        return [fmt(round(S([{key: 'a'}, {key: 'b', below: true}, {key: 'c'}], {a: 400, c: 300}))),
                fmt(round(S([{key: 'd'}, {key: 'e', below: true}, {key: 'f'}]))),
                m.filterCols(S([{key: 'a'}]), null)]""")
    assert out == [["a b^ c", {"a": 400, "c": 300}, 0], ["d e^ f", {}, 0], None]


def test_own_text_starting_with_a_quote_mark_is_not_read_back_as_one_more_quote(tmp_path):
    util = (WEB / "pages" / "sessions" / "util.ts").read_text(encoding="utf-8")   # (runtime imports: cut out the quote helpers)
    mod = tmp_path / "quotes.ts"
    mod.write_text(util[util.index("export type QuoteNotes"):util.index("/* ---------------------------------------------------------------- Line diff")],
                   encoding="utf-8")
    run = tmp_path / "run"
    run.mkdir()
    out = _run_ts(run, mod, """const sent = m.quotesMarkdown(['hello']) + '\\n\\n' + m.ownText('> mine\\nmore')
        const r = m.splitQuotes(sent)
        return [r.quotes, r.rest.replace('\\u200b', ''), m.ownText('plain'), m.splitQuotes(m.quotesMarkdown(['a', 'b'])).quotes]""")
    assert out == [["hello"], "> mine\nmore", "plain", ["a", "b"]]


def test_durations_and_tokens_are_rounded_before_they_are_split(tmp_path):
    util = (WEB / "pages" / "sessions" / "util.ts").read_text(encoding="utf-8")   # (it has runtime imports: cut out two helpers)
    pick = lambda a, b: util[util.index(a):util.index(b)]  # noqa: E731
    mod = tmp_path / "fmt.ts"
    mod.write_text(pick("export function fmtTokens", "export function fmtCost")
                   + pick("export function fmtMs", "export function fmtElapsed"), encoding="utf-8")
    run = tmp_path / "run"
    run.mkdir()
    out = _run_ts(run, mod, "return [m.fmtMs(119600), m.fmtMs(59600), m.fmtMs(65000), m.fmtTokens(999999), m.fmtTokens(999400)]")
    assert out == ["2 min 0 s", "1 min 0 s", "1 min 5 s", "1.0M", "999k"]


def test_a_claude_artifact_is_embedded_whatever_its_name_and_only_inside_the_files_root(tmp_path):
    util = (WEB / "pages" / "sessions" / "util.ts").read_text(encoding="utf-8")   # (runtime imports: cut out the helpers)
    mod = tmp_path / "artifact.ts"
    mod.write_text(util[util.index("const HTML = "):util.index("function pathsOf")], encoding="utf-8")
    run = tmp_path / "run"
    run.mkdir()
    out = _run_ts(run, mod, """const t = '/root/maxxing/projects/p/topics/t'
        return ['rapport (v2).html', "l'offre.html", './my report.html', '/root/out/a b.html', 'sub/../x.html',
                '~/x.html', '../../../../../../etc/x.html', '../../../../../../../../x.html', '/etc/x.html', 'x.txt'].map((f) => m.claudeArtifactFile('Artifact', { file_path: f }, t, '/root'))""")
    assert out == ["/root/maxxing/projects/p/topics/t/rapport (v2).html", "/root/maxxing/projects/p/topics/t/l'offre.html",
                   "/root/maxxing/projects/p/topics/t/my report.html", "/root/out/a b.html", "/root/maxxing/projects/p/topics/t/x.html",
                   None, None, None, None, None]
    items = (WEB / "pages" / "sessions" / "Items.tsx").read_text(encoding="utf-8")
    body = items[items.index("function ClaudeArtifact("):items.index("export function MessageMedia")]
    assert "artifactPaths(" not in body   # the path is not parsed again (a space or a parenthesis cut it)


def test_a_name_glued_to_a_word_is_not_a_mention():
    src = (WEB / "pages" / "sessions" / "mentions.tsx").read_text(encoding="utf-8")
    assert "(?<!\\\\S)@${label" in src                    # an "@Name" glued to a word (bob@Lea.fr) is no mention


def test_the_initials_of_a_sender_starting_with_an_emoji_are_not_cut_in_half(tmp_path):
    src = (WEB / "features" / "mail" / "shared.tsx").read_text(encoding="utf-8")
    mod = tmp_path / "initials.ts"
    mod.write_text(src[src.index("export function initials"):src.index("const HUES")].replace(
        "a: MailAddress | undefined", "a: any"), encoding="utf-8")
    run = tmp_path / "run"
    run.mkdir()
    out = _run_ts(run, mod, "return [m.initials({ name: '😀 Bob' }), m.initials({ name: 'Ann Lee' })]")
    assert out == ["😀B", "AL"]


def test_a_project_colour_named_like_an_object_property_falls_back_to_zinc(tmp_path):
    out = _run_ts(tmp_path, WEB / "features" / "tasks" / "model.ts",
                  "return ['constructor', '__proto__', 'toString', 'blue'].map((c) => m.projectColor(c))")
    zinc, blue = "oklch(0.6 0.01 286)", "oklch(0.62 0.185 258)"
    assert out == [zinc, zinc, zinc, blue]


def test_a_voice_call_failure_reads_the_message_the_server_sends(tmp_path):
    src = (WEB / "features" / "voice" / "call" / "api.ts").read_text(encoding="utf-8")
    mod = tmp_path / "failure.ts"
    mod.write_text(src[src.index("async function failure"):src.index("/** One exchange")].replace(
        "async function failure", "export async function failure"), encoding="utf-8")
    run = tmp_path / "run"
    run.mkdir()
    out = _run_ts(run, mod, """
        const res = (status, body) => new Response(JSON.stringify(body), { status })
        return [await m.failure(res(413, { error: 'too_large', message: 'audio too long' })),
                await m.failure(res(422, { detail: { message: 'old shape' } })),
                await m.failure(new Response('<html>', { status: 502 }))]""")
    assert out == ["audio too long", "old shape", "HTTP 502"]


def test_a_remote_picture_without_slashes_still_waits_for_a_click(tmp_path):
    """`http:evil.com/p.png` is absolute for a browser on an https page: remote, like `https://…` and `//…`."""
    src = (WEB / "components" / "ui" / "markdown.tsx").read_text(encoding="utf-8")
    rx = re.search(r"^const EXTERNAL = (/.+/i)$", src, re.M)[1]
    mod = tmp_path / "ext.ts"
    mod.write_text(f"export const EXTERNAL = {rx}\n", encoding="utf-8")
    out = _run_ts(tmp_path, mod, """return ['http:evil.com/?d=1', 'HTTPS:evil.com', 'https://evil.com', '//evil.com',
        '/\\\\evil.com', '/sessions', '/api/files/raw?p=a.png', 'img/a.png', '#top'].map((u) => m.EXTERNAL.test(u))""")
    assert out == [True, True, True, True, True, False, False, False, False]


def test_only_the_widget_itself_speaks_to_the_page_that_frames_it(tmp_path):
    """A link in widget.html can load another site INTO the frame (same window, origin 'null'): without the key of
    the mount from the fragment, its messages are ignored and it gets no data."""
    out = _run_ts(tmp_path, WEB / "pages" / "dashboard" / "widgetKey.ts", """const a = m.frameKey(), b = m.frameKey()
        const s = m.newFrame(), seen = []
        m.frameLoaded(s); seen.push(m.ours(s)); m.frameHello(s); seen.push(m.ours(s))      // load, then the ping's hello
        m.frameBye(s); seen.push(m.ours(s)); m.frameLoaded(s); seen.push(m.ours(s))         // a link: a foreign page
        m.frameHello(s); m.frameLoaded(s); seen.push(m.ours(s)); m.frameHello(s); seen.push(m.ours(s))   // Back
        return [/^[0-9a-f]{32}$/.test(a), a !== b, seen]""")
    assert out == [True, True, [False, True, False, False, False, True]]
    src = (WEB / "pages" / "dashboard" / "HtmlWidget.tsx").read_text(encoding="utf-8")
    assert "if (m.key !== key) return" in src and "vars: themeVars(), key }" in src
    assert src.count("ours(seen.current) &&") == 2                 # data and theme
    assert "postMessage({ mx: 'ping' }, '*')" in src and src.count("win.postMessage(") == 2   # replies only via mayReply
    from maxxing.api.extensions import WIDGET_BRIDGE
    assert "K=String(init.key||'')" in WIDGET_BRIDGE and "post({mx:'hello'})" in WIDGET_BRIDGE
    assert "if(m.mx==='ping')post({mx:'hello'})" in WIDGET_BRIDGE and "post({mx:'bye'})" in WIDGET_BRIDGE
    assert "parent.postMessage(m,'*')" in WIDGET_BRIDGE and WIDGET_BRIDGE.count("parent.postMessage") == 1


def test_a_widget_answer_never_reaches_a_page_that_replaced_the_widget(tmp_path):
    """An api / app answer comes back after an await: only the document that asked gets it."""
    out = _run_ts(tmp_path, WEB / "pages" / "dashboard" / "widgetKey.ts", """const r = []
        let s = m.newFrame(); m.frameLoaded(s); m.frameHello(s)
        const asked = s.gen; m.frameBye(s); r.push(m.mayReply(s, asked)); m.frameLoaded(s); r.push(m.mayReply(s, asked))
        m.frameHello(s); m.frameLoaded(s); m.frameHello(s); r.push(m.mayReply(s, asked))     // Back: a new widget document
        s = m.newFrame(); m.frameHello(s); const early = s.gen          // the widget asks before its own load event
        m.frameLoaded(s); r.push(m.mayReply(s, early)); m.frameHello(s); r.push(m.mayReply(s, early))
        return r""")
    assert out == [False, False, False, False, True]


def test_a_link_to_a_chat_that_is_gone_keeps_the_team_header():
    """?chat=<gone> (a group left, an old notification): the chat cannot load, the page still has its header (title,
    New chat, and on a phone the button to the list and the menu)."""
    src = (WEB / "features" / "team" / "TeamPage.tsx").read_text(encoding="utf-8")
    assert "const known = !chatId || !team || team.chats.some((c) => c.id === chatId)" in src
    assert "{(!chatId || !known || (isError && !team)) && <PageHeader" in src


def test_a_dictation_cancelled_then_started_again_while_asking_leaves_no_mic_on(tmp_path):
    """start(); cancel(); start(); then the permission comes: one recorder only, the first stream is given back."""
    node = shutil.which("node")
    if not node:
        pytest.skip("node not installed")
    src = (WEB / "features" / "voice" / "recorder.ts").read_text(encoding="utf-8")
    (tmp_path / "rec.ts").write_text(src.replace("from 'react'", "from './react.mjs'").replace("from './mic'", "from './mic.mjs'"))
    (tmp_path / "react.mjs").write_text(
        "export const useState = (v) => [v, () => {}]\nexport const useRef = (v) => ({ current: v })\n"
        "export const useCallback = (f) => f\nexport const useEffect = () => {}\n")
    (tmp_path / "mic.mjs").write_text(
        "export const asks = []\nexport const openMic = () => new Promise((res) => asks.push(res))\n")
    (tmp_path / "main.mjs").write_text("""
import { useRecorder } from './rec.ts'
import { asks } from './mic.mjs'
const recorders = []
globalThis.window = { isSecureContext: true, setInterval: () => 1, clearInterval() {} }
Object.defineProperty(globalThis, 'navigator', { value: { mediaDevices: { getUserMedia() {} } }, configurable: true })
globalThis.MediaRecorder = class { constructor(s) { this.state = 'inactive'; this.stream = s; recorders.push(this) }
  start() { this.state = 'recording' } stop() { this.state = 'inactive'; this.onstop?.() } requestData() {} }
globalThis.requestAnimationFrame = () => 0
globalThis.cancelAnimationFrame = () => {}
const stream = () => { const s = { on: true, getTracks: () => [{ stop: () => { s.on = false } }] }; return s }
const r = useRecorder()
const first = r.start(); r.cancel(); const second = r.start()
const a = stream(), b = stream()
asks[0](a); asks[1](b)
await first; await second
console.log(JSON.stringify({ recorders: recorders.length, firstOn: a.on, secondOn: b.on, records: recorders[0]?.stream === b }))
""")
    r = subprocess.run([node, "--experimental-strip-types", "--no-warnings", "main.mjs"], cwd=tmp_path,
                       capture_output=True, text=True, timeout=60)
    if r.returncode and ("strip-types" in r.stderr or "Unknown file extension" in r.stderr):
        pytest.skip("this node cannot strip types")
    assert r.returncode == 0, r.stderr
    assert json.loads(r.stdout) == {"recorders": 1, "firstOn": False, "secondOn": True, "records": True}


def test_both_sidebars_dragged_wide_still_leave_the_page_its_room(tmp_path):
    """Sidebars dragged to 440 + 520 px: on a 1024 px window the page kept 48 px. Now it keeps MAIN_MIN (480)."""
    out = _run_ts(tmp_path, WEB / "components" / "shell" / "barWidths.ts", """
        const S = {min: 220, max: 440}, T = {min: 220, max: 520}
        return [1024, 1100, 1280, 1920, 700].map((vw) => {
          const side = Math.min(440, m.sideMax(vw, S, T)), second = Math.min(520, m.secondMax(vw, side, T))
          return [side, second, vw - side - second]
        })""")
    assert out == [[324, 220, 480], [400, 220, 480], [440, 360, 480], [440, 520, 960], [220, 220, 260]]
    for f, call in (("Sidebar.tsx", "sideMax(useViewportWidth(), SIDEBAR_W, SECOND_W)"),
                    ("PageList.tsx", "secondMax(useViewportWidth(), left, SECOND_W)")):
        src = (WEB / "components" / "shell" / f).read_text(encoding="utf-8")
        assert call in src and "max={maxW}" in src, f


def test_a_relative_date_that_is_not_a_number_is_empty_not_a_crash(tmp_path):
    out = _run_ts(tmp_path, WEB / "lib" / "format.ts", """return [undefined, NaN, 'x', null, Infinity].map((v) => m.fmtRelative(v, 'en', 1000))
        .concat([m.fmtRelative(1000 - 7200, 'en', 1000)])""")
    assert out == ["", "", "", "", "", "2 hr. ago"]


def test_a_member_stopped_in_a_group_message_is_not_shown_as_a_recipient(tmp_path):
    src = (WEB / "features" / "agents" / "mentions.tsx").read_text(encoding="utf-8")
    mod = tmp_path / "named.ts"
    mod.write_text(src[src.index("const ALL_WORDS"):src.index("/** A member (null = @all) as a chip")]
                   .replace("export function useMentionMap", "function useMentionMap_")
                   .replace("export type MentionMap = Map<string, AgentGroupMember | null>", "type MentionMap = Map<string, any>")
                   .replace("AgentGroupMember", "any"), encoding="utf-8")
    run = tmp_path / "run"
    run.mkdir()
    out = _run_ts(run, mod, """const bob = { handle: 'bob' }, ann = { handle: 'ann' }
        const map = new Map([['all', null], ['bob', bob], ['ann', ann]])
        return ['stop @Bob', 'stop @bob and @ann, go', '@bob please', 'nonstop @bob'].map((t) => m.namedIn(t, map, [bob, ann]).map((x) => x.handle))""")
    assert out == [[], ["ann"], ["bob"], ["bob"]]


def test_a_quick_add_made_only_of_tokens_is_refused_before_the_server(tmp_path):
    out = _run_ts(tmp_path, WEB / "features" / "tasks" / "model.ts", "return m.parseQuickAdd('#bug ^fri', [], '2026-11-25').title")
    assert out.strip() == ""                               # nothing left for a title
    page = (WEB / "pages" / "tasks" / "index.tsx").read_text(encoding="utf-8")
    add = page[page.index("const addParsed"):page.index("const endOf")]
    assert add.index("if (!p.title.trim())") < add.index("create.mutateAsync") and "tasks.titleRequired" in add
    for form in ("Board.tsx", "Calendar.tsx"):              # a refused add keeps the text, no unhandled rejection
        src = (WEB / "features" / "tasks" / form).read_text(encoding="utf-8")
        assert "await onAdd(text)\n" in src and "} catch {" in src[src.index("await onAdd(text)"):][:200]


def test_the_source_headings_are_the_ones_the_preview_draws(tmp_path):
    src = (WEB / "features" / "files" / "readPos.ts").read_text(encoding="utf-8")
    mod = tmp_path / "headings.ts"
    mod.write_text(src[src.index("export function sourceHeadings"):src.index("/** Heading index + progress")], encoding="utf-8")
    run = tmp_path / "run"
    run.mkdir()
    cases = ["# A\ntext\n\nTitle\n=====\n\n## B",                 # setext headings count
             "Para\nmore\n---\n\n# C",                            # ... on the first line of their paragraph
             "````\n```\n# no\n````\n# yes",                      # a shorter fence does not close a longer one
             "```js\n# no\n```js\n# still no\n```\n# yes",        # nor one with an info text
             "~~~\n# no\n```\n~~~\n# yes",                        # nor one of the other character
             "- a\nb\n---\n# H",                                  # a list's line underlined: a rule
             "***\n---\nP\n==="]                                  # rules are no paragraph
    out = _run_ts(run, mod, f"return {json.dumps(cases)}.map((c) => m.sourceHeadings(c))")
    assert out == [[1, 4, 7], [1, 5], [5], [6], [5], [4], [3]]


def test_the_team_chat_name_keeps_its_room_next_to_the_header_buttons():
    chat = (WEB / "features" / "team" / "Chat.tsx").read_text(encoding="utf-8")
    head = chat[chat.index("function ChatHeader"):]
    assert head.count("min-w-24 flex-1") == 2                 # a dm and a group: never squashed to 0 px
    page = (WEB / "features" / "team" / "TeamPage.tsx").read_text(encoding="utf-8")
    assert "newChat('max-xl:sr-only')" in page and "max-xl:sr-only\">{t('team.toBubble')}" in page


REACT_STUB = """export function useRef(v) { return { current: v } }
export function useEffect(f) { f() }
export function useLayoutEffect(f) { f() }
export function createContext(v) { return { value: v } }
export function useContext(c) { return c.value }
"""


def _run_ts_stubbed(tmp_path: Path, source: Path, script: str, prelude: str = "", swap: dict | None = None):
    """_run_ts for a module that imports React (a stub running effects at once) or an `@/` module (`swap`: its
    import line -> a replacement); `prelude` runs before the import (globals such as window, localStorage)."""
    node = shutil.which("node")
    if not node:
        pytest.skip("node not installed")
    text = source.read_text(encoding="utf-8")
    for old, new in (swap or {}).items():
        assert old in text, old
        text = text.replace(old, new)
    (tmp_path / "node_modules/react").mkdir(parents=True, exist_ok=True)
    (tmp_path / "node_modules/react/package.json").write_text('{"name": "react", "type": "module", "main": "index.js"}')
    (tmp_path / "node_modules/react/index.js").write_text(REACT_STUB)
    (tmp_path / "mod.ts").write_text(text, encoding="utf-8")
    (tmp_path / "pre.mjs").write_text(prelude, encoding="utf-8")
    (tmp_path / "main.mjs").write_text(
        "import './pre.mjs'\nconst load = (q = '') => import('./mod.ts' + q)\nconst m = await load()\n"
        f"console.log(JSON.stringify(await (async () => {{ {script} }})()))\n", encoding="utf-8")
    r = subprocess.run([node, "--experimental-strip-types", "--no-warnings", "main.mjs"], cwd=tmp_path,
                       capture_output=True, text=True, timeout=60)
    if r.returncode and ("strip-types" in r.stderr or "Unknown file extension" in r.stderr):
        pytest.skip("this node cannot strip types")
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout)


def test_a_toggle_shortcut_held_down_runs_once(tmp_path):
    out = _run_ts_stubbed(tmp_path, WEB / "commands/shortcuts.ts", """
      const ev = (o) => ({ key: 'p', shiftKey: true, ctrlKey: false, metaKey: false, altKey: false, isComposing: false,
        defaultPrevented: false, repeat: false, target: { tagName: 'BODY', closest: () => null }, preventDefault() {}, ...o })
      let toggled = 0, zoom = 0
      m.useHotkey('shift+p', () => toggled++, { repeat: false })
      m.useHotkey('+', () => zoom++)
      const fire = (e) => globalThis.L.forEach((f) => f(e))
      fire(ev({})); for (let i = 0; i < 7; i++) fire(ev({ repeat: true }))
      fire(ev({ key: '+' })); fire(ev({ key: '+', repeat: true }))
      return [toggled, zoom]""", prelude="globalThis.L = []\nglobalThis.window = { addEventListener: (_, f) => L.push(f), "
                                         "removeEventListener() {} }\n",
      swap={"import { matchStep } from './hotkeyMatch'\n": (WEB / "commands/hotkeyMatch.ts").read_text(encoding="utf-8")})
    assert out == [1, 2]                                  # zoom keys still repeat


def test_a_row_back_before_its_exit_ends_is_shown_again(tmp_path):
    out = _run_ts_stubbed(tmp_path, WEB / "lib/presence.ts", """
      let cancelled = false
      const el = { inert: false, offsetLeft: 1, offsetTop: 2, offsetWidth: 3, offsetHeight: 4,
        style: { pointerEvents: '', position: 'relative', left: '', top: '', width: '', height: '', margin: '', zIndex: '' },
        animate: () => ({ cancel: () => { cancelled = true } }) }
      m.animateOut(el, 'y')
      const out = { inert: el.inert, position: el.style.position }
      m.animateBack(el)
      return [out, el.inert, el.style.position, el.style.pointerEvents, el.style.width, cancelled]""",
                          prelude="globalThis.window = { matchMedia: () => ({ matches: false }) }\n")
    assert out == [{"inert": True, "position": "absolute"}, False, "relative", "", "", True]


def test_media_positions_of_two_tabs_are_merged_not_erased(tmp_path):
    out = _run_ts_stubbed(tmp_path, WEB / "features/files/mediaMemory.ts", """
      const b = await load('?tab-b')
      m.resumePos('x', 100); b.resumePos('y', 100)            // each tab reads the (empty) key once
      m.setMediaPos('a', 40); await new Promise((r) => setTimeout(r, 1100))
      b.setMediaPos('b', 50); await new Promise((r) => setTimeout(r, 1100))
      m.clearMediaPos('a'); await new Promise((r) => setTimeout(r, 1100))
      return Object.entries(JSON.parse(globalThis.S.get('mx-media-pos'))).filter(([, v]) => v.t >= 0).map(([k]) => k)""",
                          prelude="const s = new Map()\nglobalThis.S = { get: (k) => s.get(k) ?? null, "
                                  "set: (k, v) => s.set(k, v) }\n",
                          swap={"import { store } from '@/lib/utils'": "const store = globalThis.S"})
    assert out == ["b"]                                   # b's position kept, the one cleared in a stays cleared


def test_a_media_position_cleared_in_one_tab_is_not_brought_back_by_another(tmp_path):
    # tab B still held the position cleared in A (the video watched to its end): B's next write stored it again
    out = _run_ts_stubbed(tmp_path, WEB / "features/files/mediaMemory.ts", """
      const flush = () => globalThis.window.dispatchEvent(new Event('pagehide'))
      const b = await load('?tab-b')
      m.setMediaPos('v', 120); flush()
      const before = b.resumePos('v', 600)                    // B opens the video: reads the key
      await new Promise((r) => setTimeout(r, 5))
      m.clearMediaPos('v'); flush()                           // watched to the end in A
      await new Promise((r) => setTimeout(r, 5))
      b.setMediaPos('other', 50); flush()                     // B saves another file
      const c = await load('?tab-c')                          // a tab opened afterwards
      return [before, c.resumePos('v', 600), b.resumePos('v', 600)]""",
                          prelude="const s = new Map()\nglobalThis.S = { get: (k) => s.get(k) ?? null, "
                                  "set: (k, v) => s.set(k, v) }\nglobalThis.window = new EventTarget()\n",
                          swap={"import { store } from '@/lib/utils'": "const store = globalThis.S"})
    assert out == [120, None, None]


def test_a_tab_already_open_resumes_where_another_tab_left_the_file(tmp_path):
    # tab A read the key once at load: a position B saved afterwards was unknown to A until A wrote something
    out = _run_ts_stubbed(tmp_path, WEB / "features/files/mediaMemory.ts", """
      const flush = () => globalThis.window.dispatchEvent(new Event('pagehide'))
      const b = await load('?tab-b')
      const before = m.resumePos('x', 600)                    // A already loaded
      b.setMediaPos('x', 300); flush()                        // watched up to 300 s in B
      return [before, m.resumePos('x', 600)]""",
                          prelude="const s = new Map()\nglobalThis.S = { get: (k) => s.get(k) ?? null, "
                                  "set: (k, v) => s.set(k, v) }\nglobalThis.window = new EventTarget()\n",
                          swap={"import { store } from '@/lib/utils'": "const store = globalThis.S"})
    assert out == [None, 300]


def test_a_long_pasted_quick_add_normalizes_each_project_name_once(tmp_path):
    """The quick add is parsed at every key: the project names are normalized once per parse, not per @word."""
    out = _run_ts(tmp_path, WEB / "features" / "tasks" / "model.ts", """let reads = 0
        const projects = Array.from({ length: 30 }, (_, i) => {
          const p = { id: 'p' + i }
          Object.defineProperty(p, 'name', { get: () => { reads++; return 'Project ' + i } })
          return p
        })
        const r = m.parseQuickAdd('@ab '.repeat(25000) + '@project-7 x', projects, '2026-11-25')
        return [reads, r.project_id, r.title.length]""")
    assert out[0] <= 60 and out[1] == "p7" and out[2] == len("@ab " * 25000 + "x")


def test_the_spreadsheet_filter_follows_a_deferred_query_on_precomputed_rows():
    """The Filter field of a sheet: rows lowered once per sheet, the table filtered on a deferred value (not at each key)."""
    src = (WEB / "features" / "files" / "docs.tsx").read_text(encoding="utf-8")
    view = src[src.index("function SheetsView"):src.index("const open = (i: number)")]
    assert "React.useDeferredValue(q)" in view and "[rows, query])" in view
    assert "lows.current?.rows !== rows" in view and "c.toLowerCase()" not in view


def test_plain_text_trims_stay_linear_on_long_runs_of_blanks(tmp_path):
    """« Copy as plain text » on a file with a long run of spaces or empty lines that is not at its end: no freeze."""
    out = _html_to_text(tmp_path, "return h('body', {}, h('pre', {}, ' '.repeat(100000)), h('p', {}, 'end'))", """
        const t0 = Date.now()
        const blanks = ' '.repeat(100000), lines = '\\n'.repeat(100000)
        const r = [edges('a' + blanks + 'b  '), oneLine('a' + blanks + 'b\\n  \\n c'), cutEnd('x' + blanks + 'y' + blanks, (c) => c === ' '),
                   endBreaks('a' + lines + 'b' + lines).toString(), run()]
        return [r[0].length, r[1].slice(-5), r[2].length, r[3], r[4].trim(), Date.now() - t0 < 3000]""")
    assert out == [100002, "  b c"[-5:], 100002, "100000", "end", True]


def _md_light(tmp_path: Path, body: str):
    src = (WEB / "features" / "files" / "plainText.ts").read_text(encoding="utf-8")
    part = src[src.index("// Trims written as loops"):src.index("/** Above this size")] + \
        src[src.index("/** A longer line"):src.index("const mdBlocks")]
    (tmp_path / "main.ts").write_text(part + f"\nconsole.log(JSON.stringify((() => {{ {body} }})()))\n", encoding="utf-8")
    node = shutil.which("node")
    if not node:
        pytest.skip("node not installed")
    r = subprocess.run([node, "--experimental-strip-types", "--no-warnings", "main.ts"], cwd=tmp_path,
                       capture_output=True, text=True, timeout=120)
    if r.returncode and ("strip-types" in r.stderr or "Unknown file extension" in r.stderr):
        pytest.skip("this node cannot strip types")
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout)


def test_a_big_markdown_is_made_plain_without_the_parser(tmp_path):
    """Over MD_PARSE_MAX characters, « Copy as plain text » takes the marks off line by line: 2 MB in well under a second."""
    src = (WEB / "features" / "files" / "plainText.ts").read_text(encoding="utf-8")
    fn = src[src.index("export function markdownToText("):src.index("/** A longer line")]
    assert "if (md.length > MD_PARSE_MAX) return markdownToTextLight(md)" in fn
    out = _md_light(tmp_path, """
        const small = markdownToTextLight('# Title\\r\\n\\n> **bold** and *it* `code` ~~gone~~\\n* item [x](https://a.b) [y](y) ![pic](p.png)\\n```\\n# kept\\n```\\n---\\n')
        const t0 = Date.now()
        const big = markdownToTextLight('Hello **world** [x](https://a.b) é\\r\\n\\r\\n'.repeat(50000))
        return [small, big.split('\\n')[0], Date.now() - t0 < 1500]""")
    assert out == ["Title\n\nbold and it code gone\n- item x (https://a.b) y pic\n# kept", "Hello world x (https://a.b) é", True]


def test_a_live_batch_of_text_does_not_copy_the_tool_index_nor_the_hidden_messages():
    """fold() runs for every live batch: the tool index and the hidden messages are copied only by a batch that
    changes them (once), not by each batch (its cost grew with the whole history loaded)."""
    src = (WEB / "pages" / "sessions" / "log.ts").read_text(encoding="utf-8")
    fold = src[src.index("function fold("):src.index("return { ...st, items, toolIdx")]
    assert "{ ...st.toolIdx }" not in fold and "hidden = { ...hidden, [" not in fold
    assert fold.count("if (!ownIdx) {") == 1 and fold.count("if (!ownHidden) {") == 1
    use = fold[fold.index("case 'tool_use':"):fold.index("case 'tool_result':")]
    assert use.index("toolIdx = { ...toolIdx }") < use.index("toolIdx[ev.id] = items.length")


def test_a_stopped_harness_turn_leaves_the_turn_before_it_clean(tmp_path):
    """Stop during a compaction summary (a request, source system): the result of the user's turn before it, ended
    cleanly, was marked stopped (red). A turn stopped after its own result line still is."""
    stub = "const noop = () => {}\n"
    swap = {
        "import { useQueryClient, type QueryClient } from '@tanstack/react-query'": "type QueryClient = unknown",
        "import { fetchBefore, fetchTail, liveStreams, qk, setLogProbe, takeEarlyTail, TAIL_EVENTS, useSetSessionCache } "
        "from '@/lib/queries'": stub + "const setLogProbe = noop",
        "import { refreshFileStamps } from '@/lib/queries/files'": "",
        "import { errorMessage } from '@/lib/api'": "",
        "import { useEventSource } from '@/lib/sse'": "",
        "import { usePending } from './store'": "const usePending = { getState: () => ({ settle: noop }) }",
        "import { turnMs } from './turnTime'": "const turnMs = () => 0",
        "function fold(": "export function fold(",
    }
    out = _run_ts_stubbed(tmp_path, WEB / "pages" / "sessions" / "log.ts", """
      const user = { type: 'user', text: 'hi', source: 'web', at: 1 }
      const res = { type: 'result', ok: true, at: 2 }
      const stop = { type: 'note', text: 'Stopped.', level: 'warn', stopped: true, at: 5 }
      const marks = (evs) => m.fold(m.getLog('x'), evs, evs.length, 'x', 'e', false).items
        .filter((it) => it.kind === 'result').map((it) => !!it.stopped)
      return [marks([user, res, { type: 'user', text: 'sum', source: 'system', at: 4 }, stop]),
              marks([user, res, stop])]""", swap=swap)
    assert out == [[False], [True]]


def _log_ts(tmp_path, script, swap=None):
    """Run `script` against web/src/pages/sessions/log.ts with its imports stubbed; `fold` and `foldBefore` exported."""
    stub = "const noop = () => {}\n"
    base = {
        "import { useQueryClient, type QueryClient } from '@tanstack/react-query'": "type QueryClient = unknown",
        "import { fetchBefore, fetchTail, liveStreams, qk, setLogProbe, takeEarlyTail, TAIL_EVENTS, useSetSessionCache } "
        "from '@/lib/queries'": stub + "const setLogProbe = noop\nconst takeEarlyTail = () => null\nconst TAIL_EVENTS = 100\n"
        "const fetchTail = (...a) => globalThis.fetchTail(...a)",
        "import { refreshFileStamps } from '@/lib/queries/files'": "",
        "import { errorMessage } from '@/lib/api'": "const errorMessage = String",
        "import { useEventSource } from '@/lib/sse'": "",
        "import { usePending } from './store'": "const usePending = { getState: () => ({ settle: noop }) }",
        "import { turnMs } from './turnTime'": "const turnMs = () => 0",
        "function fold(": "export function fold(",
        "function foldBefore(": "export function foldBefore(",
    }
    return _run_ts_stubbed(tmp_path, WEB / "pages" / "sessions" / "log.ts", script, swap={**base, **(swap or {})})


def test_revert_is_offered_on_the_message_that_started_the_turn_not_on_one_added_to_it(tmp_path):
    """The runner takes its snapshot before the turn: a message added to it (injected) cannot be reverted to, in
    one page or across two."""
    out = _log_ts(tmp_path, """
      const a = { type: 'user', text: 'A', source: 'web', at: 1 }
      const b = { type: 'user', text: 'B', source: 'web', at: 2, injected: true }
      const end = [{ type: 'result', ok: true, at: 3 }, { type: 'changes', n: 4, repos: [], at: 4 }]
      const marks = (st) => st.items.filter((it) => it.kind === 'user').map((it) => [it.ev.text, it.changed ?? null])
      const ready = { ...m.getLog('x'), status: 'ready' }
      const one = m.fold(ready, [a, b, ...end], 4, 'x', 'e', false)
      const newer = m.fold(ready, end, 4, 'x', 'e', false)
      return [marks(one), marks(m.foldBefore(newer, [a, b], 0, false, 'x'))]""")
    assert out == [[["A", 4], ["B", None]], [["A", 4], ["B", None]]]


def test_a_voice_message_on_an_older_page_gets_its_transcript(tmp_path):
    out = _log_ts(tmp_path, """
      const ready = { ...m.getLog('x'), status: 'ready' }
      const newer = m.fold(ready, [{ type: 'voice_text', text: 'hello there', error: null, at: 2 }], 1, 'x', 'e', false)
      const st = m.foldBefore(newer, [{ type: 'user', text: '', source: 'web', at: 1, voice: ['/a.webm'] }], 0, false, 'x')
      return st.items.map((it) => it.heard?.text ?? null)""")
    assert out == ["hello there"]


def test_waiting_for_a_log_still_loading_waits_for_its_events(tmp_path):
    out = _log_ts(tmp_path, """
      let release
      globalThis.fetchTail = () => new Promise((r) => (release = r))
      m.loadLog('x')
      let early = null
      const p = m.loadLog('x').then(() => (early ??= m.getLog('x').status))
      await new Promise((r) => setTimeout(r, 10))
      const before = early
      release({ events: [], next: 0, start: 0, more_before: false })
      await p
      return [before, early]""")
    assert out == [None, "ready"]


def test_only_a_summary_turn_folds_its_answer_into_its_request(tmp_path):
    """A message of Harness that asks for real work (a failed check to fix, a review) shows its answer; a compaction
    or a handoff folds its summary under « Summary requested »."""
    out = _log_ts(tmp_path, """
      const ready = { ...m.getLog('x'), status: 'ready' }
      const turn = (kind) => m.fold(ready, [{ type: 'user', text: 'do it', source: 'system', at: 1, ...(kind ? { kind } : {}) },
        { type: 'assistant', text: 'done', at: 2 }], 2, 'x', 'e', false).items.map((it) => [it.kind, it.summary ?? null])
      return [turn(undefined), turn('compact'), turn('handoff')]""")
    assert out == [[["request", None], ["assistant", None]], [["request", "done"]], [["request", "done"]]]


def test_the_space_office_pauses_what_cannot_be_seen():
    """Each desk runs about ten endless animations: a bay far from the screen pauses them, and past CALM_ABOVE agents
    only the desks of agents at work or waiting keep theirs."""
    src = (WEB / "features" / "agents" / "OfficeFuture.tsx").read_text(encoding="utf-8")
    bay = src[src.index("function Bay("):src.index("<DropBar side={dnd.side} vertical={false} />")]
    assert "const away = useAway(ref)" in bay and "ref={ref}" in bay and "away && 'mx-wait'" in bay
    desk = src[src.index("function Console("):src.index('data-testid="office-desk"')]
    assert "calm && !working && st.id !== 'waiting' && 'mx-wait'" in desk
    assert "> CALM_ABOVE" in src and "calm={calm}" in src
    css = (WEB / "styles" / "globals.css").read_text(encoding="utf-8")
    assert ".mx-wait, .mx-wait * { animation-play-state: paused !important; }" in css
def test_a_long_project_name_never_widens_its_space_bay():
    """The bay is w-fit: a wall sized by its sign made a long project name widen the bay (half of it empty, one bay a
    row) and the sign's max-w-[60%] never cut the name. The wall takes the floor's width instead."""
    src = (WEB / "features" / "agents" / "OfficeFuture.tsx").read_text(encoding="utf-8")
    bay = src[src.index("function Bay("):]
    assert "'relative w-fit max-w-full border-2'" in bay
    wall = bay[bay.index("<Wall"):bay.index("sign={")]
    assert re.search(r"className=\{cn\('w-0 min-w-full'", wall)


def test_the_demo_server_knows_the_phone_notifications(tmp_path):
    """The demo server (screenshots, UI checks): a phone registered, `push` kept at creation and by PATCH (with
    favorite and effort), so the per-session switch shows as on the real server."""
    import socket
    import time
    import urllib.request
    node = shutil.which("node")
    if not node:
        pytest.skip("node not installed")
    with socket.socket() as so:
        so.bind(("127.0.0.1", 0))
        port = so.getsockname()[1]
    env = {**os.environ, "MOCK_PORT": str(port), "MOCK_DIST": str(tmp_path)}
    proc = subprocess.Popen([node, str(WEB.parent / "mock" / "server.mjs")], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def call(method, path, body=None):
        req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", method=method, data=None if body is None else json.dumps(body).encode(),
                                     headers={"Content-Type": "application/json", "X-Maxxing": "1"})
        with urllib.request.urlopen(req, timeout=5) as r:
            return json.loads(r.read())
    try:
        for _ in range(100):
            try:
                devices = call("GET", "/api/push/devices")
                break
            except OSError:
                time.sleep(0.1)
        else:
            pytest.fail("the demo server did not start")
        assert len(devices) == 1
        topic = call("GET", "/api/sessions")[0]["path"]
        s = call("POST", "/api/sessions", {"path": topic, "push": False})
        assert s["push"] is False
        s = call("PATCH", f"/api/sessions/{s['id']}", {"push": True, "favorite": True, "effort": "high"})
        assert s["push"] is True and s["favorite"] is True and s["effort"] == "high"
    finally:
        proc.terminate()
        proc.wait(5)


def test_theme_cards_are_drawn_in_the_mode_they_get_once_picked():
    # With a dark-only theme in use and Mode = light, Solid and Glass were drawn dark although picking them gives light.
    src = (WEB / "pages" / "settings" / "sections" / "Appearance.tsx").read_text(encoding="utf-8")
    picker = re.search(r"function ThemePicker\(\).*?\n}\n", src, re.S)
    assert picker and "shownMode(" not in picker[0] and "resolveTheme(useUI((s) => s.theme))" in picker[0]


def test_a_resize_handle_removed_mid_drag_gives_back_the_cursor_and_text_selection():
    # The sidebar closed during a drag: no pointerup reached the handle, body kept col-resize and user-select: none.
    src = (WEB / "components" / "shell" / "ResizeEdge.tsx").read_text(encoding="utf-8")
    assert "addEventListener('lostpointercapture', onUp)" in src
    assert "removeEventListener('lostpointercapture', onUp)" in src


def test_a_tooltip_switched_off_while_open_does_not_reopen_by_itself():
    # Radix never asks to close a tooltip whose controlled value is already false: `open` stayed true while off.
    src = (WEB / "components" / "ui" / "tooltip.tsx").read_text(encoding="utf-8")
    body = src[src.index("export function Tooltip("):]
    assert re.search(r"React\.useEffect\(\(\) => \{\s*if \(off\) setOpen\(false\)\s*\}, \[off\]\)", body)
    assert body.index("setOpen(false)") < body.index("if (off && !keep) return")      # a hook before the early return


def test_the_cpu_panel_hides_unit_names_in_presentation_mode():
    src = (WEB / "components" / "shell" / "HealthIndicator.tsx").read_text(encoding="utf-8")
    panel = src[src.index("function CpuPanel("):]
    panel = panel[:panel.index("\n}\n")]
    assert "const present = useUI((u) => u.presentation)" in panel
    assert "title={u.unit}" not in panel and "title={present ? undefined : u.unit}" in panel


def test_every_health_issue_has_an_open_button():
    health = (WEB.parents[1] / "server" / "maxxing" / "health.py").read_text(encoding="utf-8")
    codes = set(re.findall(r'_issue\("[^,]*, "([a-z_]+)"', health))
    src = (WEB / "components" / "shell" / "HealthIndicator.tsx").read_text(encoding="utf-8")
    table = src[src.index("const ISSUE_TO"):]
    keys = set(re.findall(r"^\s+([a-z_]+): '/", table[:table.index("\n}\n")], re.M))
    assert "claude_login_ends" in codes and "disk_full" in codes
    assert codes <= keys, codes - keys


def test_pages_shown_while_the_settings_load_are_the_ones_a_new_install_has_on():
    core = (WEB.parents[1] / "server" / "maxxing" / "cmd_core.py").read_text(encoding="utf-8")
    new_on = set(re.findall(r'\("(\w+_page)", not older\)', core))
    nav = (WEB / "components" / "shell" / "nav.ts").read_text(encoding="utf-8")
    shown = set(re.findall(r"setting: '(\w+_page)', defaultOn: true", nav))
    assert new_on == {"agents_page"} and shown == new_on
    warm = (WEB / "lib" / "prefetchIdle.ts").read_text(encoding="utf-8")
    assert "s.tasks_page !== false" not in warm and "if (!s || s.agents_page !== false) tops.push('agents')" in warm


def test_the_extensions_folder_is_marked_on_an_extension_page_typed_in_capitals():
    src = (WEB / "components" / "shell" / "Sidebar.tsx").read_text(encoding="utf-8")
    assert "const onExt = useLocation().pathname.toLowerCase().startsWith('/x/')" in src


def test_a_cpu_the_server_could_not_read_is_shown_as_a_dash_not_zero():
    # health.cpu_pct() is None when /proc/stat cannot be read: Math.round(null) showed "0 %".
    types = (WEB / "lib" / "types.ts").read_text(encoding="utf-8")
    assert re.search(r"\n  cpu_pct: number \| null\n", types)
    src = (WEB / "components" / "shell" / "HealthIndicator.tsx").read_text(encoding="utf-8")
    assert "value={h.cpu_pct == null ? '–' :" in src and "pct: h.cpu_pct ?? null" in src
    assert "(n: number | null) => (n == null ? '–' :" in src
    assert "Math.round(h.cpu_pct ?? 0)" in (WEB / "components" / "shell" / "mood.ts").read_text(encoding="utf-8")


def test_the_sidebar_mark_glides_from_where_the_old_row_is_when_it_leaves():
    # Measured only when mounted: a row moved since (page switched on above it, reordered, shorter rows) made the
    # next glide start from a stale place.
    src = (WEB / "components" / "shell" / "ActiveMark.tsx").read_text(encoding="utf-8")
    effect = src[src.index("React.useLayoutEffect("):src.index("}, [collapsed])")]
    leave = re.search(r"const leave = \(\) => \{(.*?)\n    \}", effect, re.S)
    assert leave and "getBoundingClientRect()" in leave[1] and "last = {" in leave[1]
    returns = re.findall(r"\breturn\b[^\n]*", effect)
    assert returns and all(r.strip() == "return leave" for r in returns[1:]), returns


def test_many_quick_add_labels_are_deduplicated_in_linear_time(tmp_path):
    """Each #label checked against the ones already taken through a Set: a long pasted list of tags stays fast."""
    out = _run_ts(tmp_path, WEB / "features" / "tasks" / "model.ts", """
        const text = Array.from({ length: 20000 }, (_, i) => '#l' + i).join(' ') + ' #l1 x'
        const t0 = performance.now()
        const r = m.parseQuickAdd(text, [], '2026-11-25')
        return [performance.now() - t0, r.labels.length, r.labels[1], r.title]""")
    assert out[1:] == [20000, "l1", "x"] and out[0] < 100


def test_a_quick_add_at_token_with_no_letters_names_no_project(tmp_path):
    out = _run_ts(tmp_path, WEB / "features" / "tasks" / "model.ts", """
        const ps = [{ id: 'p1', name: 'Alpha' }, { id: 'p2', name: 'harness-maxxing' }]
        return ['Buy milk @-', 'Buy milk @_', 'Buy milk @--', 'Buy milk @\\u0301', 'Buy milk @alp'].map((t) => {
          const r = m.parseQuickAdd(t, ps, '2026-11-25')
          return [r.project_id ?? null, r.title]
        })""")
    assert out == [[None, "Buy milk @-"], [None, "Buy milk @_"], [None, "Buy milk @--"], [None, "Buy milk @́"],
                   ["p1", "Buy milk"]]


def test_a_value_just_under_zero_keeps_the_chart_scale_at_zero(tmp_path):
    out = _run_ts(tmp_path, WEB / "pages" / "dashboard" / "chartScale.ts",
                  "return [[-0.001, 50], [-1e-17, 3], [-10, 50], [-3, -1], [0, 8]].map((v) => m.chartScale(v).ticks)")
    assert out == [[0, 25, 50], [0, 2.5, 5], [-10, 0, 50], [-5, 0, 1], [0, 5, 10]]


def test_a_mail_port_corrected_after_a_known_one_keeps_its_security(tmp_path):
    """465/ssl -> 587 (starttls) -> 58 -> 588: the user stopped on 587, the security stays starttls; typing on through
    a known port ("25" on the way to "2525") gives the earlier one back."""
    out = _run_ts(tmp_path, WEB / "features" / "mail" / "portTls.ts", """
        const known = { '25': 'none', '465': 'ssl', '587': 'starttls', '143': 'starttls', '993': 'ssl' }
        const walk = (start, ports) => {
          let tls = start, kept
          for (const p of ports) ({ tls, kept } = m.portTls(p, tls, kept, known))
          return tls
        }
        return [walk('ssl', ['465', '46', '5', '58', '587', '58', '588']), walk('ssl', ['587', '58', '2525']),
                walk('starttls', ['143', '14', '1', '19', '199', '1993']), walk('ssl', ['2', '25', '252', '2525']),
                walk('ssl', ['587']), walk('ssl', ['constructor']),
                walk('ssl', ['465', '587', '25', '2525']), walk('ssl', ['587', '2', '25', '252', '2525'])]""")
    assert out == ["starttls", "starttls", "starttls", "ssl", "starttls", "ssl", "starttls", "starttls"]


def test_quick_add_labels_that_look_the_same_are_one_and_count_characters(tmp_path):
    out = _run_ts(tmp_path, WEB / "features" / "tasks" / "model.ts", """
        const a = m.parseQuickAdd('x #caf\\u00e9 #cafe\\u0301', [], '2026-11-25')
        const b = m.parseQuickAdd('y #' + '\\u{1F642}'.repeat(21), [], '2026-11-25')
        return [a.labels, a.title, b.labels.length, b.title]""")
    assert out == [["café"], "x", 1, "y"]


def test_a_late_answer_to_a_widget_that_reloaded_never_reaches_the_new_document(tmp_path):
    """A reload (or a link then Back) is a new widget document whose seq starts again at 1: it may greet before its
    load event, at the same generation as the one that asked."""
    out = _run_ts(tmp_path, WEB / "pages" / "dashboard" / "widgetKey.ts", """const r = []
        const s = m.newFrame(); m.frameLoaded(s); m.frameHello(s)
        const asked = s.gen, doc = s.doc
        m.frameBye(s); m.frameHello(s); r.push(m.mayReply(s, asked, doc), m.mayReply(s, s.gen, s.doc))
        m.frameLoaded(s); m.frameHello(s); r.push(m.mayReply(s, asked, doc))
        m.frameHello(s); r.push(m.mayReply(s, s.gen, s.doc))                          // a ping's hello: the same one
        return r""")
    assert out == [False, True, False, True]
    src = (WEB / "pages" / "dashboard" / "HtmlWidget.tsx").read_text(encoding="utf-8")
    assert "mayReply(seen.current, asked, doc)" in src and "mayReply(seen.current, r.asked, r.doc)" in src


def test_a_chart_value_that_is_not_a_number_leaves_the_scale_of_the_others(tmp_path):
    out = _run_ts(tmp_path, WEB / "pages" / "dashboard" / "chartScale.ts",
                  "return [[3, undefined], [1, NaN, 3], [8, 'n/a', -2], [null]].map((v) => m.chartScale(v).ticks)")
    assert out == [[0, 2.5, 5], [0, 2.5, 5], [-2, 0, 10], [0, 0.5, 1]]
    src = (WEB / "pages" / "dashboard" / "charts.tsx").read_text(encoding="utf-8")
    assert src.count("Number.isFinite(p[1])") == 2                  # no bar, a gap in the line


def test_the_branch_name_preview_is_the_name_the_server_gives(tmp_path):
    from maxxing import worktrees
    src = (WEB / "features" / "code" / "copyApi.ts").read_text(encoding="utf-8")
    a = src.index("export function branchSlug(")
    (tmp_path / "slug.ts").write_text(src[a:src.index("\n}\n", a) + 3], encoding="utf-8")
    texts = ["Straße reparieren", "Ærø", "Fix the login page!", "Łódź đường", "Crème brûlée, øl og æbler", "İstanbul ﬁx",
             "a" * 30 + " ß " + "b" * 30]
    out = _run_ts(tmp_path, tmp_path / "slug.ts", f"return {json.dumps(texts)}.map((t) => m.branchSlug(t))")
    assert out == [worktrees.slug(t) for t in texts]


def test_a_grouped_alert_repeated_today_is_shown_under_today(tmp_path):
    src = (WEB / "pages" / "feed" / "index.tsx").read_text(encoding="utf-8")
    a = src.index("function byDay(")
    (tmp_path / "days.ts").write_text("type FeedEvent = { id: number; at: number }\nexport "
                                      + src[a:src.index("\n}\n", a) + 3], encoding="utf-8")
    day = 86400
    # ids newest first, as the server sends them: id 1 is an alert of yesterday repeated now (its date moved)
    events = [{"id": 3, "at": 10 * day + 100}, {"id": 2, "at": 9 * day + 100}, {"id": 1, "at": 10 * day + 200}]
    out = _run_ts(tmp_path, tmp_path / "days.ts",
                  f"return m.byDay({json.dumps(events)}).map((d) => d.events.map((e) => e.id))")
    assert out == [[1, 3], [2]]


def test_an_agent_menu_item_held_down_never_reaches_the_long_press_of_the_card():
    src = (WEB / "features" / "agents" / "AgentMenu.tsx").read_text(encoding="utf-8")
    a = src.index("<DropdownMenuContent align=\"start\"")
    content = src[a:src.index(">", src.index("aria-label=", a))]
    for ev in ("onContextMenu", "onTouchStart", "onTouchMove", "onTouchEnd", "onTouchCancel"):
        assert f"{ev}={{stop}}" in content, ev


def test_the_team_forward_dialog_forgets_the_session_chosen_the_previous_time():
    src = (WEB / "features" / "team" / "Dialogs.tsx").read_text(encoding="utf-8")
    body = src[src.index("export function ForwardDialog("):]
    body = body[:body.index("\n}\n")]
    resets = re.findall(r"React\.useEffect\(\(\) => \{\n    if \(!open\) return\n(.*?)\n  \}, \[open\]\)", body, re.S)
    assert resets and all(f in resets[0] for f in ("setSession('')", "setPath('')", "setMode('existing')"))


def test_an_invitation_asked_before_the_team_dialog_was_reopened_is_not_shown():
    src = (WEB / "features" / "team" / "Friends.tsx").read_text(encoding="utf-8")
    body = src[src.index("export function AddFriendDialog("):]
    assert "opened.current += 1" in body[:body.index("}, [open])")]
    assert re.search(r"const n = opened\.current\s+invite\.mutate\(undefined, \{ onSuccess: \(r\) => n === opened\.current && setCode", body)


def test_the_join_error_goes_once_the_link_is_changed_or_tried_again():
    src = (WEB / "features" / "team" / "Friends.tsx").read_text(encoding="utf-8")
    body = src[src.index("export function AddFriendDialog("):]
    assert re.search(r"const doJoin = \(\) => \{\s+setJoinError\(''\)", body)
    assert re.search(r"onChange=\{\(e\) => \{\s+setPaste\(e\.target\.value\)\s+setJoinError\(''\)", body)


def test_a_chart_value_sent_as_text_is_drawn_like_a_number(tmp_path):
    """An extension in shell / jq often sends "40": the scale counts it; null, "" and "abc" stay points without a value."""
    out = _run_ts(tmp_path, WEB / "pages" / "dashboard" / "chartScale.ts", """
        return [m.chartScale(['40', '7']), m.chartScale([null, '', 'abc', 8]).max,
                [m.chartValue(' 12 '), m.chartValue(null), m.chartValue(''), m.chartValue('abc')].map((v) => Number.isFinite(v) ? v : 'nan')]""")
    assert out == [{"min": 0, "max": 50, "ticks": [0, 25, 50]}, 10, [12, "nan", "nan", "nan"]]
    src = (WEB / "pages" / "dashboard" / "charts.tsx").read_text(encoding="utf-8")
    assert "chartValue(p[1])" in src


def test_a_very_long_chart_series_still_gets_a_scale(tmp_path):
    out = _run_ts(tmp_path, WEB / "pages" / "dashboard" / "chartScale.ts", """
        const v = Array.from({ length: 200000 }, (_, i) => i % 97 - 10)
        return m.chartScale(v)""")
    assert out == {"min": -10, "max": 100, "ticks": [-10, 0, 100]}


def test_the_chart_tooltip_shows_a_dash_for_a_point_without_a_value(tmp_path):
    out = _run_ts(tmp_path, WEB / "pages" / "dashboard" / "chartScale.ts", """
        const f = (n) => n + ' €'
        return [null, undefined, NaN, 'abc', 0, '40'].map((v) => m.tipValue(v, f))""")
    assert out == ["–", "–", "–", "–", "0 €", "40 €"]
    src = (WEB / "pages" / "dashboard" / "charts.tsx").read_text(encoding="utf-8")
    assert "tipValue(s.points[hover]?.[1], fmtV)" in src and "?.[1] ?? 0" not in src


def test_dragging_a_card_counts_the_cards_before_each_slot_in_linear_time():
    src = (WEB / "features" / "tasks" / "Board.tsx").read_text(encoding="utf-8")
    body = src[src.index("{list.map((task, i) => {"):][:400]
    assert "const indexAmongOthers = dragAt >= 0 && dragAt < i ? i - 1 : i" in body and ".slice(0, i)" not in body
    assert "const dragAt = drag ? list.findIndex((c) => c.id === drag.id) : -1" in src


def test_the_quick_add_reads_aujourd_hui_with_either_apostrophe(tmp_path):
    out = _run_ts(tmp_path, WEB / "features" / "tasks" / "model.ts", """
        return ["Appeler ^aujourd'hui", 'Appeler ^aujourd’hui', 'Appeler ^aujourdhui']
          .map((s) => { const r = m.parseQuickAdd(s, [], '2026-11-29'); return [r.title, r.due] })""")
    assert out == [["Appeler", "2026-11-29"]] * 3


def test_a_card_dropped_between_two_equal_orders_is_not_put_after_the_next_one(tmp_path):
    out = _run_ts(tmp_path, WEB / "features" / "tasks" / "model.ts",
                  "return [m.orderBetween(0, 0), m.orderBetween(3, 3), m.orderBetween(1, 2), m.orderBetween(2, undefined)]")
    assert out == [0, 3, 1.5, 3]


def test_a_team_preview_never_cuts_an_emoji_in_half(tmp_path):
    out = _run_ts(tmp_path, WEB / "lib" / "format.ts", """const s = m.clip('x'.repeat(159) + '😀' + 'y', 160)
        return [s.length, encodeURIComponent(s).length > 0, m.clip('abc', 2), m.clip('a😀', 3)]""")
    assert out == [159, True, "ab", "a😀"]
    live = (WEB / "features" / "team" / "Live.tsx").read_text(encoding="utf-8")
    assert "const body = who + clip(" in live and ".slice(0, 160)" not in live


TEAM_TEXT = WEB / "features" / "team" / "text.ts"


def test_a_team_link_keeps_the_closing_paren_it_opened_itself(tmp_path):
    out = _run_ts(tmp_path, TEAM_TEXT, """return [m.linkParts('see https://x.io/a_(b) now'), m.linkParts('(see https://x.io/a)'),
        m.linkParts('https://x.io/a_(b))')]""")
    assert out == [["see ", "https://x.io/a_(b)", " now"], ["(see ", "https://x.io/a", ")"], ["", "https://x.io/a_(b)", ")"]]
    chat = (WEB / "features" / "team" / "Chat.tsx").read_text(encoding="utf-8")
    assert "linkParts(text)" in chat and "URL_RE" not in chat


def test_a_team_link_keeps_the_bracket_it_opened(tmp_path):
    out = _run_ts(tmp_path, TEAM_TEXT, """return [m.linkParts('open http://[::1] now'), m.linkParts('[see https://x.io/a]'),
        m.linkParts('https://x.io/items[1]/b_(c)].')]""")
    assert out == [["open ", "http://[::1]", " now"], ["[see ", "https://x.io/a", "]"], ["", "https://x.io/items[1]/b_(c)", "]."]]


def test_a_team_copy_the_browser_refuses_says_so(tmp_path):
    out = _run_ts(tmp_path, TEAM_TEXT, """const seen = []
        let unhandled = 0
        process.on('unhandledRejection', () => { unhandled++ })
        const refuse = { writeText: () => Promise.reject(new Error('NotAllowedError')) }
        const accept = { writeText: () => Promise.resolve() }
        await m.copyText('a', () => seen.push('ok'), () => seen.push('failed'), refuse)
        await m.copyText('b', () => seen.push('ok'), () => seen.push('failed'), accept)
        await new Promise((r) => setTimeout(r, 20))
        return [seen, unhandled]""")
    assert out == [["failed", "ok"], 0]
    for name in ("Chat.tsx", "Friends.tsx"):
        src = (WEB / "features" / "team" / name).read_text(encoding="utf-8")
        assert "navigator.clipboard?.writeText" not in src and "t('team.copyFailed')" in src


def test_a_task_started_in_a_session_survives_an_emoji_at_the_cut(tmp_path):
    out = _run_ts(tmp_path, WEB / "lib" / "format.ts", r"""const cut = ('a'.repeat(5999) + '😀').slice(0, 6000)
        const ok = (s) => { try { encodeURIComponent(s); return true } catch { return false } }
        return [ok(cut), ok(m.wellFormed(cut)), m.wellFormed('a😀b'), m.wellFormed('\uDE00x').charCodeAt(0),
                ok(m.clip('a'.repeat(5999) + '😀', 6000))]""")
    assert out == [False, True, "a😀b", 0xFFFD, True]
    edit = (WEB / "features" / "agents" / "EditWithClaude.tsx").read_text(encoding="utf-8")
    assert "encodeURIComponent(wellFormed(prompt))" in edit
    sheet = (WEB / "features" / "tasks" / "TaskSheet.tsx").read_text(encoding="utf-8")
    assert "clip(task.notes.trim(), 6000)" in sheet


def test_the_mic_list_unmounted_before_the_permission_answer_leaves_no_listener(tmp_path):
    node = shutil.which("node")
    if not node:
        pytest.skip("node not installed")
    src = (WEB / "features" / "voice" / "mic.ts").read_text(encoding="utf-8")
    (tmp_path / "mic.ts").write_text(src.replace("from 'react'", "from './react.mjs'"))
    (tmp_path / "react.mjs").write_text(
        "export const effects = []\nexport const useState = (v) => [v, () => {}]\n"
        "export const useCallback = (f) => f\nexport const useEffect = (f) => { effects.push(f) }\n")
    (tmp_path / "main.mjs").write_text("""
import { useMics } from './mic.ts'
import { effects } from './react.mjs'
const answers = []
let listeners = 0
const status = { addEventListener() { listeners++ }, removeEventListener() { listeners-- } }
Object.defineProperty(globalThis, 'navigator', { configurable: true, value: {
  mediaDevices: { enumerateDevices: async () => [], addEventListener() {}, removeEventListener() {} },
  permissions: { query: () => new Promise((res) => answers.push(res)) } } })
for (let i = 0; i < 5; i++) { useMics(); const cleanup = effects.pop()(); cleanup() }
answers.forEach((res) => res(status))
await new Promise((r) => setTimeout(r, 10))
console.log(JSON.stringify(listeners))
""")
    r = subprocess.run([node, "--experimental-strip-types", "--no-warnings", "main.mjs"], cwd=tmp_path,
                       capture_output=True, text=True, timeout=60)
    if r.returncode and ("strip-types" in r.stderr or "Unknown file extension" in r.stderr):
        pytest.skip("this node cannot strip types")
    assert r.returncode == 0, r.stderr
    assert json.loads(r.stdout) == 0


def test_the_agent_creation_sheet_forgets_how_it_was_opened_once_closed():
    src = (WEB / "features" / "agents" / "AgentsLayout.tsx").read_text(encoding="utf-8")
    assert re.search(r"React\.useEffect\(\(\) => \{\s+if \(!creating\) setStart\(null\)\s+\}, \[creating\]\)", src)
    sheet = (WEB / "features" / "agents" / "CreateAgent.tsx").read_text(encoding="utf-8")
    assert "if (open) {\n      setWhere(start?.topic || topicPath)\n      setImporting(!!start?.importing)" in sheet


def test_an_agent_file_picked_last_is_the_one_imported():
    src = (WEB / "features" / "agents" / "CreateAgent.tsx").read_text(encoding="utf-8")
    pick = src[src.index("  const pick = async (f: File | undefined) => {"):]
    pick = pick[:pick.index("\n  }\n")]
    assert "const n = ++picked.current" in pick
    assert pick.index("await f.text()") < pick.index("if (n !== picked.current) return") < pick.index("setText(")
    assert pick.index("if (n !== picked.current) return") < pick.index("setName(")


def test_a_team_popup_being_answered_is_never_pushed_out_by_new_chats(tmp_path):
    src = (WEB / "features" / "team" / "MessagePopup.tsx").read_text(encoding="utf-8")
    keep = src[src.index("function keep(list: Popup[]): Popup[] {"):]
    keep = keep[:keep.index("\n}\n") + 3].replace("(list: Popup[]): Popup[]", "(list)")
    (tmp_path / "keep.ts").write_text("const POPUP_CHATS = 3\nexport const writingChats = new Set()\n"
                                      f"export {keep}", encoding="utf-8")
    out = _run_ts(tmp_path, tmp_path / "keep.ts", """let list = []
        const show = (chat) => { list = m.keep([{ chat }, ...list.filter((p) => p.chat !== chat)]) }
        show('A'); m.writingChats.add('A'); show('B'); show('C'); show('D')
        const one = list.map((p) => p.chat)
        m.writingChats.delete('A'); show('E')
        return [one, list.map((p) => p.chat)]""")
    assert out == [["D", "C", "A"], ["E", "D", "C"]]
    assert "keep([{ chat, open, lines: [line] }, ...list])" in src and "writingChats.add(id)" in src


def test_closed_eyes_behind_glasses_stay_visible(tmp_path):
    (tmp_path / "accent.ts").write_text((WEB / "lib" / "accent.ts").read_text(encoding="utf-8"), encoding="utf-8")
    src = (WEB / "features" / "agents" / "pixels.ts").read_text(encoding="utf-8").replace("'@/lib/accent'", "'./accent.ts'")
    (tmp_path / "pixels.ts").write_text(src, encoding="utf-8")
    out = _run_ts(tmp_path, tmp_path / "pixels.ts", """const bad = []
        for (const hair of m.AVATAR_OPTIONS.hair) for (const face of m.AVATAR_OPTIONS.face) for (const sleep of [false, true]) {
          const p = m.pixelsOf({ ...m.DEFAULT_AVATAR, hair, face, accessory: 'glasses' }, sleep)
          if (!p.eyes.length || (!sleep && face !== 'sleepy' && face !== 'happy' && face !== 'cheeky' && face !== 'calm' && !p.blink.length)) bad.push(`${hair}/${face}/${sleep}`)
        }
        return bad""")
    assert out == []


def test_faces_and_accessories_stay_above_the_neck(tmp_path):
    # The head nods on its own (mx-px-nod): a face or an accessory drawn into the bust would be cut in two.
    (tmp_path / "accent.ts").write_text((WEB / "lib" / "accent.ts").read_text(encoding="utf-8"), encoding="utf-8")
    src = (WEB / "features" / "agents" / "pixels.ts").read_text(encoding="utf-8").replace("'@/lib/accent'", "'./accent.ts'")
    (tmp_path / "pixels.ts").write_text(src, encoding="utf-8")
    out = _run_ts(tmp_path, tmp_path / "pixels.ts", """const bad = []
        const key = (rs) => rs.map((r) => `${r.x},${r.y},${r.w},${r.fill}`).join(' ')
        for (const hair of m.AVATAR_OPTIONS.hair) for (const skin of m.AVATAR_OPTIONS.skin) {
          const ref = key(m.pixelsOf({ ...m.DEFAULT_AVATAR, hair, skin }).bust)
          for (const face of m.AVATAR_OPTIONS.face) for (const accessory of m.AVATAR_OPTIONS.accessory)
            if (key(m.pixelsOf({ ...m.DEFAULT_AVATAR, hair, skin, face, accessory }).bust) !== ref) bad.push(`${hair}/${face}/${accessory}`)
        }
        return bad.slice(0, 5)""")
    assert out == []


def test_older_agent_messages_keep_what_the_live_page_pushed_out_during_the_request():
    src = (WEB / "features" / "agents" / "AgentPage.tsx").read_text(encoding="utf-8")
    load = src[src.index("  const loadOlder = React.useCallback(() => {"):]
    load = load[:load.index("\n  }, [")]
    assert load.index("const shown = msgs") < load.index("fetchAgentThreadBefore(")
    then = load[load.index(".then((r) => {"):]
    assert "const live = new Set(prevLatest.current.map((m) => m.id))" in then
    assert "shown.filter((m) => !live.has(m.id))" in then and "[...r.messages, ...o, ...gone]" in then


def test_the_jarvis_page_off_or_loading_keeps_its_header():
    src = (WEB / "pages" / "jarvis" / "index.tsx").read_text(encoding="utf-8")
    off = src[src.index("  if (isLoading || !st?.on)"):src.index("  const waiting = st.asks")]
    assert '<PageHeader leading={badge} title="Jarvis" />' in off
    assert off.index("<PageHeader") < off.index("<Skeleton") and off.index("<PageHeader") < off.index("<EmptyState")


def test_the_file_toolbar_shows_its_size_whole_and_no_second_name():
    src = (WEB / "pages" / "files" / "FileView.tsx").read_text(encoding="utf-8")
    bar = src[src.index("{/* toolbar */}"):src.index("<TextZoomControl")]
    assert "{name}" not in bar
    meta = bar[bar.index("fmtBytes(size)") - 200:bar.index("fmtRelative(mtime, lang)") + 40]
    assert "shrink-0" in meta and "whitespace-nowrap" in meta and "truncate" not in meta
    assert '<span className="max-sm:hidden">' in meta


def test_a_size_that_rounds_up_to_the_next_unit_is_shown_in_it(tmp_path):
    out = _run_ts(tmp_path, WEB / "lib" / "format.ts",
                  "return [1023.5, 1048575, 1024 * 1024 * 1023.9, 1023, -2048, 512].map((n) => m.fmtBytes(n))")
    assert out == ["1.0 KB", "1.0 MB", "1.0 GB", "1023 B", "-2.0 KB", "512 B"]


def test_a_size_that_rounds_up_to_ten_is_shown_whole(tmp_path):
    out = _run_ts(tmp_path, WEB / "lib" / "format.ts",
                  "return [10189, 10239, 10240, 10137, -10220, 1024 * 1024 * 9.97].map((n) => m.fmtBytes(n))")
    assert out == ["10 KB", "10 KB", "10 KB", "9.9 KB", "-10 KB", "10 MB"]


def test_a_zone_the_browser_refuses_builds_its_fallback_formatter_once(tmp_path):
    out = _run_ts(tmp_path, WEB / "lib" / "format.ts", """const O = Intl.DateTimeFormat
        let built = 0
        Intl.DateTimeFormat = function (...a) { built++; return new O(...a) }
        const shown = new Set()
        for (let i = 0; i < 1000; i++) shown.add(m.fmtDate(1794816000 + i, 'en', 'Mars/Base') !== '')
        Intl.DateTimeFormat = O
        return [built <= 2, [...shown]]""")
    assert out == [True, [True]]


def test_a_relative_time_switches_unit_on_the_rounded_value(tmp_path):
    out = _run_ts(tmp_path, WEB / "lib" / "format.ts", """const now = 1e9
        const r = new Intl.RelativeTimeFormat('en', { numeric: 'auto', style: 'short' })
        const got = [-3590, 86399, 86400 * 29.9, 86400 * 359, -120, 7200].map((d) => m.fmtRelative(now + d, 'en', now))
        return [got, [r.format(-1, 'hour'), r.format(1, 'day'), r.format(1, 'month'), r.format(1, 'year'),
                      r.format(-2, 'minute'), r.format(2, 'hour')]]""")
    assert out[0] == out[1]


GUIDE_API_SWAP = {
    "import { useQuery, useQueryClient } from '@tanstack/react-query'":
        "const useQuery = (o: any) => o, useQueryClient = () => (globalThis as any).QC",
    "import { api } from '@/lib/api'": "const api = (globalThis as any).API",
}
GUIDE_API_PRELUDE = """
let data = { index: 0, cards: {} }
globalThis.QC = { getQueryData: () => data, setQueryData: (_, f) => { data = typeof f === 'function' ? f(data) : f },
                  invalidateQueries() {} }
globalThis.server = { index: 0, cards: {} }
globalThis.later = (ms, f) => new Promise((r, j) => setTimeout(() => { try { r(f()) } catch (e) { j(e) } }, ms))
globalThis.API = {
  put: (_, p) => later(p.index === 1 ? 100 : 300, () => (server = { ...server, ...p }, { ...server })),
  get: () => later(10, () => ({ ...server })),
}
"""


def test_a_guide_poll_waits_for_a_step_made_while_it_waited(tmp_path):
    out = _run_ts_stubbed(tmp_path, WEB / "guide" / "api.ts", """
      const acts = m.useGuideActions(), q = m.useGuide()
      acts.patch({ index: 1 })
      const wait = (ms) => new Promise((r) => setTimeout(r, ms))
      await wait(10)
      const poll = q.queryFn()
      await wait(40)
      acts.patch({ index: 2 })
      return (await poll).index""", prelude=GUIDE_API_PRELUDE, swap=GUIDE_API_SWAP)
    assert out == 2


def test_a_guide_card_request_that_fails_shows_the_card_failed(tmp_path):
    out = _run_ts_stubbed(tmp_path, WEB / "guide" / "api.ts", """
      QC.setQueryData(null, { index: 0, cards: { done: { status: 'ready', intro: 'x', at: 1 } } })
      API.post = () => Promise.reject(new Error('offline'))
      await m.useGuideActions().cards(['a', 'done'])
      const c = QC.getQueryData().cards
      return [c.a.status, c.done.status]""", prelude=GUIDE_API_PRELUDE, swap=GUIDE_API_SWAP)
    assert out == ["failed", "ready"]


def test_a_mousedown_in_a_portaled_toolbar_menu_keeps_its_focus():
    src = (WEB / "features" / "composer" / "MessageBox.tsx").read_text(encoding="utf-8")
    down = src[src.index("onMouseDown={(e) => {"):]
    down = down[:down.index("e.preventDefault()")]
    assert "if (!e.currentTarget.contains(e.target as Node)) return" in down
    assert down.index("e.currentTarget.contains(e.target as Node)") < down.index("querySelector('textarea')")


def test_a_git_block_reads_limits_quotes_comments_cases_and_yaml_lists(tmp_path):
    src = (WEB / "features" / "git" / "GitBlock.tsx").read_text(encoding="utf-8")
    part = tmp_path / "parse.ts"
    part.write_text(src[src.index("export type GitBlockSpec"):src.index("/** Waits until")], encoding="utf-8")
    (tmp_path / "run").mkdir()
    out = _run_ts(tmp_path / "run", part, r"""return [
        'repo: /r\nlimit: 1e2', 'repo: "/root/my site"  # the shop', 'Repo: /r\nLimit: 1,000',
        'repo: /r\nbranches:\n  - main\n  - "feat/x"\nhighlight:\n  - ABC123',
        'repo: /r\nlimit: 12'].map((c) => m.parseGitBlock(c))""")
    assert out[0]["limit"] == 100
    assert out[1]["repo"] == "/root/my site"
    assert out[2]["repo"] == "/r" and out[2]["limit"] == 300
    assert out[3]["branches"] == ["main", "feat/x"] and out[3]["highlight"] == ["abc123"]
    assert out[4] == {"repo": "/r", "branches": [], "limit": 12, "highlight": []}


def test_a_writing_command_behind_sudo_env_timeout_or_nice_is_not_folded_as_a_read(tmp_path):
    out = _run_ts(tmp_path, WEB / "pages" / "sessions" / "toolLabel.ts", """return [
        'sudo sort -o x a', 'env sort -o x a', 'timeout 5 xxd -r a b', 'nice fd -x rm', "sudo sed -n 'w out' f",
        'sudo uniq in out', 'sudo tree -o x', 'sudo journalctl --vacuum-time=1s', 'command sort -o x a',
        'env -u HOME LC_ALL=C sort -o x a', 'sudo cat f'].map((c) => m.toolKind('Bash', 'shell', { command: c }))""")
    assert out == ["other"] * 10 + ["read"]


def test_sed_that_writes_or_runs_and_sort_or_xxd_writing_a_file_are_not_folded_as_reads(tmp_path):
    out = _run_ts(tmp_path, WEB / "pages" / "sessions" / "toolLabel.ts", """const k = (c) => m.toolKind('Bash', 'shell', { command: c })
        return [['sed -n wout f', 'sed -e 1wout f', 'sed "s/a/touch x/e" f', 'sed -Ei s/a/Z/ e', 'sort --outp=x a',
                 'sort --o=x a', 'xxd in out', "sed -n '$w out' f", "sed 's/a/b/gw out' f", "sed '1e date' f",
                 'sed -f script.sed f', 'sed -ixe1p f'].map(k),
                ["sed -n '1,50p' f", "sed -n '/error/p' log", "sed 's/a/b/g' f", 'sed -n 10p f', 'xxd -l 64 f',
                 'sort -u a', "sed -E 's#x#y#' f", "sed -n '/^w/p' f"].map(k)]""")
    assert out[0] == ["other"] * 12
    assert out[1] == ["read"] * 8


def test_two_quick_show_earlier_clicks_add_two_pages(tmp_path):
    src = (WEB / "pages" / "sessions" / "Thread.tsx").read_text(encoding="utf-8")
    load = src[src.index("  const loadEarlier = React.useCallback(() => {"):]
    load = load[:load.index("\n  }, [")]
    line = next(x for x in load.splitlines() if "const target =" in x).strip()
    body = line.replace("const target =", "return").replace("growTo.current", "g")
    out = _run_ts(tmp_path, SCHEDULE, f"""const PAGE = 120, STEP = 30
        const click = (from, g) => {{ {body} }}
        const t1 = click(760, null), t2 = click(Math.max(t1, 760 - STEP), t1)
        return [t1, t2, click(50, null)]""")
    assert out == [640, 520, 0]


def test_the_danger_check_stays_fast_on_a_long_line_after_git_push(tmp_path):
    out = _run_ts(tmp_path, WEB / "pages" / "sessions" / "toolLabel.ts", """
        const d = (c) => m.toolLabel('Bash', 'shell', { command: c }, (k) => k, (p) => p).danger
        const long = 'git push' + ' '.repeat(800000) + 'x'
        const t0 = performance.now(); const slow = d(long); const ms = performance.now() - t0
        return [slow, ms < 150, d('git push  --force origin main'), d('git push origin main')]""")
    assert out == [False, True, True, False]


def test_forced_or_deleting_pushes_and_find_delete_get_the_danger_badge(tmp_path):
    out = _run_ts(tmp_path, WEB / "pages" / "sessions" / "toolLabel.ts", """
        const d = (c) => m.toolLabel('Bash', 'shell', { command: c }, (k) => k, (p) => p).danger
        return [['git push origin +main', 'git push -uf origin main', 'git push -fu origin main',
                 'git push origin --delete feat', 'git push -d origin feat', 'git push origin :main',
                 'find . -name "*.log" -delete'].map(d),
                ['git push origin main', 'git push -u origin feat/x', 'git push origin main:main',
                 'git push --follow-tags origin main', 'find . -name "*.log"'].map(d)]""")
    assert out[0] == [True] * 7
    assert out[1] == [False] * 5


def test_a_symbol_shortcut_matches_when_the_layout_types_it_with_altgr_option_or_shift(tmp_path):
    out = _run_ts(tmp_path, WEB / "commands" / "hotkeyMatch.ts", """
        const ev = (key, o = {}) => ({ key, metaKey: false, ctrlKey: false, altKey: false, shiftKey: false, ...o })
        return [m.matchStep(ev('\\\\', { ctrlKey: true }), 'mod+\\\\'),                          // US
                m.matchStep(ev('\\\\', { ctrlKey: true, altKey: true }), 'mod+\\\\'),            // AZERTY / QWERTZ AltGr
                m.matchStep(ev('\\\\', { metaKey: true, altKey: true, shiftKey: true }), 'mod+\\\\'),  // French Mac
                m.matchStep(ev('\\\\'), 'mod+\\\\'),                                              // no Ctrl / Cmd
                m.matchStep(ev('k', { ctrlKey: true, altKey: true }), 'mod+k'),                 // a letter keeps its check
                m.matchStep(ev('P', { shiftKey: true }), 'shift+p'), m.matchStep(ev('p'), 'shift+p')]""")
    assert out == [True, True, True, False, False, True, False]


def test_a_long_paste_into_the_live_view_is_sent_whole_in_pieces_cut_between_characters(tmp_path):
    out = _run_ts(tmp_path, WEB / "features" / "browser" / "paste.ts", """
        const text = 'a' + '\\u{1F600}'.repeat(3500)                 // 7001 UTF-16 units
        const parts = m.pasteChunks(text)
        const lone = parts.some((p) => /[\\uD800-\\uDBFF]$/.test(p) || /^[\\uDC00-\\uDFFF]/.test(p))
        return [parts.join('') === text, parts.every((p) => p.length <= 2000), lone, m.pasteChunks('x'.repeat(200000)).join('').length]""")
    assert out == [True, True, False, 100000]


def test_the_live_view_ignores_the_late_close_of_its_previous_socket():
    src = (WEB / "features" / "browser" / "LiveView.tsx").read_text(encoding="utf-8")
    onclose = src[src.index("s.onclose = () => {"):]
    assert onclose.index("if (ws.current !== s) return") < onclose.index("ws.current = null")
    cleanup = src[src.index("stop = true"):]
    assert cleanup.index("s.onclose = s.onmessage = null") < cleanup.index("s.close()")


def test_the_browser_window_asks_again_to_move_the_persons_browser_after_a_close_or_a_failure():
    src = (WEB / "features" / "browser" / "BrowserWindow.tsx").read_text(encoding="utf-8")
    effect = src[src.index("const moved = React.useRef('')"):src.index("const id = person")]
    assert "if (!open) moved.current = ''" in effect
    assert "onError: () => (moved.current = '')" in effect


def test_a_claude_review_is_published_with_the_commit_it_read_and_never_approves_without_it(tmp_path):
    sha = "a" * 40
    out = _run_ts(tmp_path, WEB / "features" / "code" / "prReview.ts", f"""
        const r = (o) => m.parseReview(JSON.stringify({{ repo: 'o/n', number: 7, summary: 's', ...o }}))
        const a = r({{ event: 'APPROVE', sha: '{sha}' }}), b = r({{ event: 'APPROVE' }}), c = r({{ event: 'APPROVE', sha: 'HEAD' }})
        return [a.sha, a.event, m.reviewEvents(a), b.sha ?? null, b.event, m.reviewEvents(b), c.sha ?? null]""")
    assert out == [sha, "APPROVE", ["COMMENT", "APPROVE", "REQUEST_CHANGES"], None, "COMMENT", ["COMMENT", "REQUEST_CHANGES"], None]
    block = (WEB / "features" / "code" / "PrReviewBlock.tsx").read_text(encoding="utf-8")
    assert "r.comments, r.sha)" in block
    assert "sha: pr.head_sha })" in (WEB / "features" / "code" / "PrPane.tsx").read_text(encoding="utf-8")


def test_a_floor_above_a_real_speed_measure_raises_it_instead_of_erasing_it(tmp_path):
    out = _run_ts(tmp_path, WEB / "features" / "files" / "netSpeed.ts", """
        const store = new Map()
        globalThis.localStorage = { getItem: (k) => store.get(k) ?? null, setItem: (k, v) => store.set(k, v), removeItem: (k) => store.delete(k) }
        const a = []
        m.addNetSample(8e6, true); a.push(m.netSpeed())
        m.addNetSample(9e6, false); a.push(m.netSpeed())
        m.addNetSample(5e6, false); a.push(m.netSpeed())
        store.clear(); m.addNetSample(9e6, false); a.push(m.netSpeed())
        return a""")
    assert out == [8e6, 9e6, 9e6, None]


def test_a_shared_audio_no_player_shows_is_dropped_when_it_fails_while_playing(tmp_path):
    out = _run_ts(tmp_path, WEB / "features" / "files" / "sharedAudio.ts", """
        globalThis.Audio = class extends EventTarget {
          paused = true; ended = false; src = ''
          removeAttribute() { this.src = '' }
          load() {}
        }
        const a = m.takeAudio('/x.mp3'); a.src = '/x.mp3'; a.paused = false
        m.releaseAudio('/x.mp3')
        a.dispatchEvent(new Event('error'))                  // the network went away, still "playing"
        const b = m.takeAudio('/x.mp3')
        return [a.src, a === b]""")
    assert out == ["", False]


def test_a_shortcut_with_shift_on_a_driven_computer_keeps_its_shift(tmp_path):
    out = _run_ts(tmp_path, WEB / "features" / "devices" / "keys.ts", """
        const k = (key, o = {}) => m.keyInput({ key, ctrlKey: false, altKey: false, metaKey: false, shiftKey: false, ...o })
        return [k('T', { ctrlKey: true, shiftKey: true }), k('t', { ctrlKey: true }), k('A', { shiftKey: true }),
                k('Tab', { shiftKey: true }), k('Shift', { shiftKey: true })]""")
    assert out == [{"a": "key", "keys": "ctrl+shift+t"}, {"a": "key", "keys": "ctrl+t"}, {"a": "type", "text": "A"},
                   {"a": "key", "keys": "shift+tab"}, None]


def test_altgr_or_option_on_a_driven_computer_types_the_character(tmp_path):
    out = _run_ts(tmp_path, WEB / "features" / "devices" / "keys.ts", """
        const k = (key, o = {}, mac = true) => m.keyInput({ key, ctrlKey: false, altKey: false, metaKey: false, shiftKey: false, ...o }, mac)
        return [k('@', { altGraph: true, ctrlKey: true, altKey: true }, false), k('€', { altGraph: true, ctrlKey: true, altKey: true }, false),
                k('~', { altKey: true }), k('t', { ctrlKey: true, altKey: true }), k('e', { altGraph: true }),
                k('@', { metaKey: true, altKey: true })]""")
    assert out == [{"a": "type", "text": "@"}, {"a": "type", "text": "€"}, {"a": "type", "text": "~"},
                   {"a": "key", "keys": "ctrl+alt+t"}, {"a": "type", "text": "e"}, {"a": "key", "keys": "alt+cmd+@"}]


def test_the_device_view_ignores_the_late_close_of_the_previous_devices_socket():
    src = (WEB / "features" / "devices" / "DeviceLive.tsx").read_text(encoding="utf-8")
    assert "if (ws.current === s) ws.current = null" in src
    cleanup = src[src.index("closed = true"):src.index("}, [id])")]
    assert cleanup.index("sock.onmessage = sock.onclose = null") < cleanup.index("sock.close()")
    assert "setSt(null)" in cleanup and "setSrc('')" in cleanup


def test_a_drag_that_ends_off_the_device_picture_stops_at_its_edge_instead_of_tapping(tmp_path):
    out = _run_ts(tmp_path, WEB / "features" / "devices" / "point.ts", """
        const r = { left: 100, top: 0, width: 200, height: 400 }
        return [m.picturePoint(200, 200, r, 1080, 2160), m.picturePoint(50, 200, r, 1080, 2160),
                m.picturePoint(50, 500, r, 1080, 2160, true)]""")
    assert out == [{"x": 540, "y": 1080, "sw": 1080, "sh": 2160}, None, {"x": 0, "y": 2160, "sw": 1080, "sh": 2160}]
    src = (WEB / "features" / "devices" / "DeviceLive.tsx").read_text(encoding="utf-8")
    assert "const p1 = at(e.clientX, e.clientY, true)" in src


def test_the_agent_card_delay_is_not_restarted_by_moving_inside_the_same_link():
    src = (WEB / "features" / "agents" / "AgentHover.tsx").read_text(encoding="utf-8")
    over = src[src.index("onPointerOver={(e) => {"):src.index("onPointerLeave=")]
    assert "if (!(openTimer.current && pending.current === link)) show(link, PREVIEW_DELAY_MS)" in over
    show = src[src.index("const show = (el: HTMLAnchorElement"):src.index("const hide =")]
    assert "pending.current = el" in show


def test_a_mail_port_that_is_not_plain_digits_is_refused_not_replaced(tmp_path):
    out = _run_ts(tmp_path, WEB / "features" / "mail" / "portTls.ts", """
        const known = { '465': 'ssl', '587': 'starttls', '993': 'ssl' }
        return [['', 'abc', '0x3e1', '1e3', '0', '70000', ' 587 ', '0465'].map((v) => m.portNumber(v)),
                ['0465', '0x3e1', '1e3'].map((v) => m.portTls(v, 'starttls', undefined, known).tls)]""")
    assert out == [[None, None, None, None, None, None, 587, 465], ["ssl", "starttls", "starttls"]]
    src = (WEB / "features" / "mail" / "AccountDialog.tsx").read_text()
    assert "|| 993" not in src and "|| 465" not in src and "portNumber(f.smtp_port)" in src


def test_gemini_never_sends_on_a_socket_that_is_not_set_up():
    src = (WEB / "features" / "voice" / "call" / "gemini.ts").read_text(encoding="utf-8")
    assert "this.ws?.send(" not in src                  # every message goes through send(), which checks the socket
    body = src[src.index("private send(obj"):src.index("private flushOutbox")]
    assert "this.ready" in body and "WebSocket.OPEN" in body and "this.outbox.push" in body
    tools = src[src.index("private async tools("):src.index("private send(obj")]
    assert "this.ws === ws" in tools and "[Tool results]" in tools
    assert "this.flushOutbox()" in src[src.index("private async reconnect("):]


def test_openai_a_failed_offer_leaves_no_rejection_behind():
    src = (WEB / "features" / "voice" / "call" / "openai.ts").read_text(encoding="utf-8")
    connect = src[src.index("const opened = new Promise"):src.index("live = true")]
    assert "opened.catch(() => {})" in connect
    early = connect[connect.index("try {"):connect.index("dc.onclose")]
    assert "catch (e)" in early and "window.clearTimeout(openTimer)" in early and "createOffer" in early


def test_a_reserved_project_name_is_an_error_not_a_project_to_reuse():
    src = (WEB / "features" / "workspace" / "CreateProjectTopic.tsx").read_text(encoding="utf-8")
    assert "err.status === 409" not in src and "if (!isApiError(err, 'exists')) throw" in src


def test_a_free_agent_named_in_a_devices_access_shows_it_on(tmp_path):
    """Same rule as devices.agent_allows: the card must not show off a device the agent can use."""
    src = WEB / "features" / "devices" / "access.ts"
    out = _run_ts(tmp_path, src, """const A = 'projects/acme/topics/blog/agents/bot'
        return [m.agentDevice(['agent:' + A], A, false, [], 'd1'), m.agentDevice(['agent:' + A], A, true, [], 'd1'),
                m.agentDevice(['agent:' + A], A, true, ['d1'], 'd1'), m.agentDevice(['project:acme'], A, false, [], 'd1')]""")
    assert out == ["access", "", "switch", ""]


LISTEN_AUDIO = WEB / "features" / "voice" / "listen-audio.ts"


def test_one_kana_in_an_answer_does_not_disable_listen(tmp_path):
    out = _run_ts(tmp_path, LISTEN_AUDIO, """return [
        m.isJapanese('Here is the recipe for ramen (ラーメン): boil water, add the noodles and wait four minutes.'),
        m.isJapanese('ラーメンの作り方を説明します。お湯を沸かしてください。'),
        m.isJapanese('拉面的做法很简单。'),
        m.isJapanese('No Japanese at all.'),
        m.isJapanese('ramen (ラーメン)'),
        m.isJapanese('I like すし'),
        m.isJapanese('日本語を話します。')]""")
    assert out == [False, True, False, False, False, False, True]   # a short answer quoting a word stays readable


def test_japanese_in_a_code_block_does_not_disable_listen(tmp_path):
    """The server skips code blocks when it reads an answer: Japanese inside one says nothing of the answer's language."""
    out = _run_ts(tmp_path, LISTEN_AUDIO, """return [
        m.isJapanese('Here is the file:\\n```\\nラーメンの作り方を説明します。お湯を沸かしてください。\\n```\\nRun it.'),
        m.isJapanese('Unclosed:\\n```\\nラーメンの作り方を説明します。'),
        m.isJapanese('ラーメンの作り方を説明します。\\n```\\nprint(1)\\n```')]""")
    assert out == [False, False, True]


def test_a_listen_part_the_browser_refuses_to_play_is_said(tmp_path):
    """play() rejected by the autoplay rules used to end each part silently: it now says why, and listen.tsx shows
    an error when no part could be heard. The element is made in the click and reused for every part."""
    out = _run_ts(tmp_path, LISTEN_AUDIO, """
        const made = []
        globalThis.Audio = class { constructor(src) { this.src = src; made.push(this) }
          play() { return this.src.startsWith('data:') ? Promise.resolve()
            : this.src === 'refused' ? Promise.reject(new Error('NotAllowedError')) : (setTimeout(() => this.onended(), 0), Promise.resolve()) } }
        const a = m.unlockedAudio()
        const signal = new AbortController().signal
        return [await m.play(a, 'refused', signal), await m.play(a, 'ok.wav', signal), made.length]""")
    assert out == ["NotAllowedError", None, 1]
    src = (WEB / "features" / "voice" / "listen.tsx").read_text(encoding="utf-8")
    assert "heard === 0) fail(" in src and "unlockedAudio()" in src


def test_a_chart_scale_stays_finite_at_the_ends_of_the_float_range(tmp_path):
    """1.7e308 made a max of Infinity, 5e-324 a max of 0: the chart drew NaN coordinates."""
    out = _run_ts(tmp_path, WEB / "pages" / "dashboard" / "chartScale.ts",
                  "return [[1.7e308], [-1.7e308], [5e-324], [3, 1.7e308]].map((v) => m.chartScale(v))")
    for sc in out:
        assert isinstance(sc["min"], (int, float)) and isinstance(sc["max"], (int, float)), out   # null = not finite
        assert sc["max"] > sc["min"] and all(isinstance(t, (int, float)) for t in sc["ticks"]), out


def test_after_offers_no_task_that_already_waits_for_this_one(tmp_path):
    """A waits for B, C waits for A: B's "After" offered A and C, and the server refused both (a loop)."""
    out = _run_ts(tmp_path, WEB / "features" / "tasks" / "model.ts", """
        const ts = [{id: 'A', after: ['B']}, {id: 'B', after: []}, {id: 'C', after: ['A']}, {id: 'D'}]
        const many = Array.from({length: 21}, (_, i) => ({id: 'x' + i, after: []}))
        return [m.afterOptions(ts[1], ts), m.afterOptions(ts[0], ts),
                m.afterOptions({id: 'y', after: many.slice(0, 20).map((x) => x.id)}, [...many, {id: 'y'}])]""")
    assert out == [["D"], ["D"], []]



def test_the_csv_delimiter_is_guessed_on_the_first_record_even_with_a_line_break_in_a_header(tmp_path):
    src = (WEB / "features" / "files" / "rich.tsx").read_text(encoding="utf-8")
    part = src[src.index("function guessDelimiter("):src.index("const ROWS_STEP")]
    (tmp_path / "mod.ts").write_text("const extOf = (n: string) => n.split('.').pop()\nexport " + part, encoding="utf-8")
    out = _run_ts(tmp_path, tmp_path / "mod.ts", """return [
        m.guessDelimiter('"Nom\\ncomplet";"Ville";"Pays"\\nA;B;C', 'a.csv'),
        m.guessDelimiter('"Nom\\r\\ncomplet";"Ville";"Pays"\\r\\nA;B;C', 'a.csv'),
        m.guessDelimiter('a;b;c\\n1,2;3;4', 'a.csv'), m.guessDelimiter('a,b', 'a.csv'), m.guessDelimiter('x', 'a.tsv')]""")
    assert out == [";", ";", ";", ",", "\t"]



def test_a_lone_inch_mark_in_a_csv_header_does_not_hide_its_semicolons(tmp_path):
    src = (WEB / "features" / "files" / "rich.tsx").read_text(encoding="utf-8")
    part = src[src.index("function guessDelimiter("):src.index("const ROWS_STEP")]
    (tmp_path / "mod.ts").write_text("const extOf = (n: string) => n.split('.').pop()\nexport " + part, encoding="utf-8")
    out = _run_ts(tmp_path, tmp_path / "mod.ts", """return [
        m.guessDelimiter('ref;taille 5";description\\n1;10;"rouge, vert, bleu, jaune"\\n2;12;"a, b, c"', 'a.csv'),
        m.guessDelimiter('"a ""x"", y";b;c\\n1,2,3,4,5', 'a.csv'),
        m.guessDelimiter('"Nom\\ncomplet";"Ville";"Pays"\\nA,B,C,D', 'a.csv')]""")
    assert out == [";", ";", ";"]


def test_an_inch_mark_before_a_quoted_csv_header_cell_does_not_hide_its_commas(tmp_path):
    """The quoted text was cut by a regex that took 5" for an opening quote: the commas up to the next quote went."""
    src = (WEB / "features" / "files" / "rich.tsx").read_text(encoding="utf-8")
    part = src[src.index("function guessDelimiter("):src.index("const ROWS_STEP")]
    (tmp_path / "mod.ts").write_text("const extOf = (n: string) => n.split('.').pop()\nexport " + part, encoding="utf-8")
    out = _run_ts(tmp_path, tmp_path / "mod.ts", """return [
        m.guessDelimiter('id,size 5",h3,h4,"x;y;z"\\n1,2,3,4,5', 'a.csv'),
        m.guessDelimiter('a,b 5",c\\n1,2,3', 'a.csv'),
        m.guessDelimiter('"a;b";c;d\\n1;2;3', 'a.csv'),
        m.guessDelimiter('"a ""x;y"", z";b;c\\r\\n1;2;3', 'a.csv'),
        m.guessDelimiter('a|b|c', 'a.csv')]""")
    assert out == [",", ",", ";", ";", "|"]

def test_a_pdf_page_keeps_its_picture_when_the_sharper_one_fails_after_a_zoom():
    src = (WEB / "features" / "files" / "pdfPages.tsx").read_text(encoding="utf-8")
    assert "const failed = src !== null && failedUrl === src" in src     # not the address wanted after the zoom
    assert "img.onerror = () => live && setFailedUrl(want)" in src        # a failed preload is not tried again
    assert "onError={() => setFailedUrl(src)}" in src                     # the picture shown failed: the error


def test_names_and_previews_cut_at_a_length_never_keep_half_an_emoji():
    """A cut on .slice could keep half of an emoji: a broken name sent to the server, encodeURIComponent throwing."""
    cuts = {"agents/GroupForm.tsx": "clip(s, 59)", "agents/AgentPage.tsx": ".split('\\n')[0], 90)",
            "agents/OfficeCustom.tsx": "clip(last.text || '', 300)", "team/SendTo.tsx": "clip(initial.trim(), TEXT_MAX)"}
    for f, cut in cuts.items():
        src = (WEB / "features" / f).read_text(encoding="utf-8")
        assert cut in src and re.search(r"import \{[^}]*\bclip\b[^}]*\} from '@/lib/format'", src), f
    assert "const firstLine = (s: string) => clip(" in (WEB / "features" / "agents" / "AgentPage.tsx").read_text()


def test_clip_never_ends_on_half_an_emoji(tmp_path):
    out = _run_ts(tmp_path, WEB / "lib" / "format.ts",
                  "const s = 'A'.repeat(58) + '🚀 extra'; return [m.clip(s, 59), m.clip('x'.repeat(89) + '🎉 fin', 90)]"
                  ".map((c) => { try { encodeURIComponent(c); return c.length } catch { return -1 } })")
    assert out == [58, 89]



def test_flicking_through_heavy_videos_queues_no_copy_only_one_left_open_does(tmp_path):
    # each preview opened then left at once asked the server for an encode (never cancelled): 20 queued, then refused
    out = _run_ts_stubbed(tmp_path, WEB / "features/files/preloadCopy.ts", """
      const info = { auto: 1080, qualities: [{ q: 1080, state: 'none' }] }
      for (let i = 0; i < 25; i++) {
        m.usePreloadCopy(`clip${i}.mp4`, info, true)
        globalThis.left.splice(0).forEach((f) => f())     // the next video replaces this preview
      }
      m.usePreloadCopy('kept.mp4', info, true)
      await new Promise((r) => setTimeout(r, 5200))
      return globalThis.asked""",
                          prelude="globalThis.asked = []\nglobalThis.left = []\n"
                                  "globalThis.R = { useRef: (v) => ({ current: v }), "
                                  "useEffect: (f) => { const c = f(); if (c) globalThis.left.push(c) } }\n",
                          swap={"import * as React from 'react'": "const React = globalThis.R",
                                "import { useQueryClient } from '@tanstack/react-query'":
                                    "const useQueryClient = () => ({ setQueryData() {} })",
                                "import { api } from '@/lib/api'":
                                    "const api = { post: (u, b) => (globalThis.asked.push(b.path), Promise.resolve({})) }",
                                "import { videoInfoKey, type VideoInfo } from './videoQuality'":
                                    "const videoInfoKey = (p, v) => ['files', 'video', p, v ?? null]"})
    assert out == ["kept.mp4"]


def test_a_hidden_browser_line_stays_hidden_at_the_end_of_its_turn(tmp_path):
    out = _run_ts(tmp_path, WEB / "features" / "browser" / "hidden.ts", """
        m.hideLine('s', true)
        return [m.lineHidden('s', true), m.lineHidden('s', true), m.lineHidden('s', false), m.lineHidden('s', true)]""")
    assert out == [True, True, True, False]


def test_a_tab_back_from_the_browser_cache_never_writes_a_message_another_tab_took(tmp_path):
    out = _run_ts(tmp_path, WEB / "features" / "mail" / "localDraft.ts", """
        const store = new Map()
        globalThis.localStorage = {getItem: (k) => store.has(k) ? store.get(k) : null, get length() { return store.size },
          key: (i) => [...store.keys()][i] ?? null,
          setItem: (k, v) => { if (globalThis.full) throw new Error('QuotaExceededError'); store.set(k, String(v)) },
          removeItem: (k) => store.delete(k)}
        globalThis.document = {addEventListener() {}}
        globalThis.indexedDB = {open() { const r = {}; setTimeout(() => r.onerror && r.onerror()); return r }}
        const held = new Map(), queue = []
        const grant = (name, cb) => { held.set(name, true); Promise.resolve(cb({name})).then(() => {
          held.delete(name); const i = queue.findIndex((q) => q.name === name)
          if (i >= 0) { const [q] = queue.splice(i, 1); grant(q.name, q.cb) } }) }
        Object.defineProperty(globalThis, 'navigator', {configurable: true, value: {locks: {
          request(name, opts, cb) { if (!held.has(name)) grant(name, cb); else if (opts.ifAvailable) cb(null)
            else queue.push({name, cb}); return Promise.resolve() },
          query: async () => ({held: [...held.keys()].map((name) => ({name})), pending: queue.map((q) => ({name: q.name}))})}}})
        const win = () => { const l = {}; return {setInterval: () => 0, clearInterval() {},
          addEventListener(t, f) { (l[t] ||= []).push(f) }, removeEventListener(t, f) { l[t] = (l[t] || []).filter((x) => x !== f) },
          fire(t) { for (const f of [...(l[t] || [])]) f() }} }
        const tick = () => new Promise((r) => setTimeout(r, 5))
        const wa = win(); globalThis.window = wa
        const A = await import('./mod.ts?tab=A')
        const wb = win(); globalThis.window = wb
        const B = await import('./mod.ts?tab=B')
        const msg = {mode: 'new', acc: 'x', to: ['bob@example.com'], cc: [], bcc: [], subject: 's', text: 'hi', kept: [],
                     showCc: false, files: 0}
        let lostA = 0
        globalThis.window = wa
        const slot = A.newSlot()
        A.holdCompose(slot, false, () => lostA++)
        A.saveCompose(slot, msg)
        await tick()
        wa.fire('pagehide'); await tick()                     // A leaves; B opens the page and takes the message
        globalThis.window = wb
        const got = B.loadCompose()
        B.holdCompose(slot, true, () => {})
        await tick()
        globalThis.window = wa
        wa.fire('pageshow'); await tick()                     // Back in A: B holds the message, A is told
        if (!lostA) A.saveCompose(slot, {...msg, text: 'edited in A'})   // (Compose: a closed dialog writes nothing)
        // an untouched dialog (no copy left) comes back as it was
        let lostC = 0
        const other = A.newSlot()
        A.holdCompose(other, false, () => lostC++)
        wa.fire('pagehide'); wa.fire('pageshow'); await tick()
        // a full storage drops the copy: coming back, the dialog keeps its message (it was closed, text lost)
        let lostF = 0
        const full = A.newSlot()
        A.holdCompose(full, false, () => lostF++)
        A.saveCompose(full, msg)
        globalThis.full = true
        A.saveCompose(full, {...msg, text: 'too long'})
        globalThis.full = false
        await tick()
        wa.fire('pagehide'); await tick(); wa.fire('pageshow'); await tick()
        return [got && got.slot === slot, lostA, JSON.parse(store.get('mx-mail-compose:' + slot)).text, lostC,
                held.has('mx-mail-compose:' + other), store.has('mx-mail-compose:' + full), lostF,
                held.has('mx-mail-compose:' + full)]""")
    assert out == [True, 1, "hi", 0, True, False, 0, True]


def test_a_browser_line_hidden_just_after_its_turn_comes_back_in_the_next_turn(tmp_path):
    # x within the 15 s after a turn (idle, `using` still true): the next turn that uses the browser shows the line
    out = _run_ts(tmp_path, WEB / "features" / "browser" / "hidden.ts", """
        m.hideLine('s', true)
        return [m.lineHidden('s', true), m.lineHidden('s', false), m.lineHidden('s', true)]""")
    assert out == [True, True, False]


def test_a_hidden_browser_line_follows_the_browser_use_not_the_turn_count_when_a_message_is_queued(tmp_path):
    # With a message queued the session stays running from one turn to the next while the count goes up at the end of
    # each turn, and `using` stays true up to 15 s after it. Each step: the server state (using, turns, running), only
    # `using` being read.
    out = _run_ts(tmp_path, WEB / "features" / "browser" / "hidden.ts", """
        const seen = (sid, steps) => steps.map(([u, t, r]) => m.lineHidden(sid, u))
        m.hideLine('a', true)                               // x during turn 1, Claude using the browser
        const a = seen('a', [[true, 1, true], [false, 1, true]])   // queued turn 2 starts without the browser
        m.hideLine('b', true)                               // x after turn 1, before the queued turn starts
        const b = seen('b', [[false, 1, true], [true, 1, true]])   // turn 2: Claude uses the browser again
        return [a, b]""")
    assert out == [[True, True], [True, False]]


def test_a_hidden_browser_line_comes_back_for_a_new_browser_use_begun_while_the_session_was_away(tmp_path):
    # x during use 1, the user leaves the session (the line is not mounted: lineHidden not called), use 1 ends and use 2
    # begins; on return the first render already sees `using`: the start of the use tells them apart
    out = _run_ts(tmp_path, WEB / "features" / "browser" / "hidden.ts", """
        m.hideLine('s', true, 100)
        const same = m.lineHidden('s', true, 100)
        return [same, m.lineHidden('s', true, 200)]""")
    assert out == [True, False]


def test_a_damaged_list_of_reply_drafts_never_stops_a_reply_from_being_saved(tmp_path):
    out = _run_ts(tmp_path, WEB / "features" / "mail" / "localDraft.ts", """
        const store = new Map()
        globalThis.localStorage = {getItem: (k) => store.has(k) ? store.get(k) : null,
                                   setItem: (k, v) => { store.set(k, String(v)) }, removeItem: (k) => store.delete(k)}
        const res = []
        for (const bad of ['{"u|INBOX|1":null,"u|INBOX|2":{"folder":"INBOX"}}', '[1,2]', '"x"']) {
          store.set('mx-mail-replies', bad)
          m.rememberReply('u', {folder: 'Drafts', uid: 9}, {folder: 'INBOX', uid: 4})
          res.push(m.replyOf('u', {folder: 'Drafts', uid: 9}))
        }
        return res""")
    assert out == [{"folder": "INBOX", "uid": 4}] * 3


def test_a_long_pdf_mounts_only_the_pages_around_the_one_read(tmp_path):
    out = _run_ts(tmp_path, WEB / "features" / "files" / "pdfWindow.ts", """
        return [m.pageWindow(1, 12), m.pageWindow(1, 50000), m.pageWindow(25000, 50000), m.pageWindow(50000, 50000),
                m.pageWindow(5, 201)]""")
    assert out == [[1, 12], [1, 61], [24970, 25030], [49940, 50000], [1, 61]]


def test_a_segmented_control_whose_value_is_not_an_option_can_still_be_reached_with_tab():
    # Usage -> Tokens with a custom period passes value='': every option had tabIndex=-1 and Tab skipped the group
    src = (WEB / "components" / "ui" / "segmented.tsx").read_text(encoding="utf-8")
    assert "tabIndex={active || (at < 0 && i === 0) ? 0 : -1}" in src
    assert "const at = options.findIndex((o) => o.value === value)" in src


def test_a_path_that_the_browser_reads_as_another_host_is_not_internal(tmp_path):
    # '/\\site' and '/<tab>/site' are '//site' for the browser: react-router failed then loaded that site in the tab
    out = _run_ts_stubbed(tmp_path, WEB / "lib" / "utils.ts", r"""
        return ['/tasks', '/sessions/x?y=1', '/\\example.org/login', '/\t/example.org', '//example.org', 'https://x.org', '']
          .map((p) => m.isInternalPath(p))""",
                          swap={"import { clsx, type ClassValue } from 'clsx'\n": "",
                                "import { twMerge } from 'tailwind-merge'\n": ""})
    assert out == [True, True, False, False, False, False, False]


def test_a_base_group_saved_with_the_other_kind_shows_once_in_its_own_section(tmp_path):
    out = _run_ts(tmp_path, WEB / "components" / "shell" / "appsLayout.ts",
                  "return m.resolveLayout([{id: 'features', title: '', kind: 'extensions', items: ['/x/a']}],"
                  " ['/files', '/git'], ['/x/a']).map((g) => [g.id, g.kind, g.items])")
    assert out == [["features", "features", ["/files", "/git"]], ["extensions", "extensions", ["/x/a"]]]


TURN_TIME = WEB / "pages" / "sessions" / "turnTime.ts"


def test_a_result_line_shows_the_time_since_the_turn_started_not_claude_codes_last_stretch(tmp_path):
    out = _run_ts(tmp_path, TURN_TIME, """return [
        m.turnMs(4000, 2000, 602),      // woken again by a background sub-agent: 23 min 18 s, not 4 s
        m.turnMs(58409, 1050, 1000),    // a plain turn: Claude Code's figure when the clock says less
        m.turnMs(30000, 1100, 1000),    // the start of the process counts too
        m.turnMs(4000, 2000, null),     // turn start in an older page not loaded: Claude Code's figure
        m.turnMs(0, 900, 1000),         // a result written before the turn start (clock): never negative
      ]""")
    assert out == [1_398_000, 58_409, 100_000, 4000, 0]


def test_alt_with_a_symbol_off_a_mac_stays_a_shortcut_on_a_driven_computer(tmp_path):
    # Alt+. in bash on Windows (last argument) was typed as "." since Option-on-a-Mac characters are typed
    out = _run_ts(tmp_path, WEB / "features" / "devices" / "keys.ts", """
        const k = (key, o = {}, mac = false) => m.keyInput({ key, ctrlKey: false, altKey: false, metaKey: false, shiftKey: false, ...o }, mac)
        return [k('.', { altKey: true }), k('-', { altKey: true }), k('-', { ctrlKey: true, altKey: true }),
                k('[', { altKey: true }), k('<', { altKey: true, shiftKey: true }),
                k('-', { ctrlKey: true, altKey: true }, true), k('@', { altKey: true, altGraph: true }),
                k('.', { altKey: true }, true)]""")
    assert out == [{"a": "key", "keys": "alt+."}, {"a": "key", "keys": "alt+-"}, {"a": "key", "keys": "ctrl+alt+-"},
                   {"a": "key", "keys": "alt+["}, {"a": "key", "keys": "alt+shift+<"}, {"a": "key", "keys": "ctrl+alt+-"},
                   {"a": "type", "text": "@"}, {"a": "type", "text": "."}]


def test_ctrl_alt_with_a_symbol_without_the_altgraph_state_is_typed_on_a_driven_computer(tmp_path):
    # left Ctrl+Alt used as AltGr (or a remote desktop) reports no AltGraph: "@" went out as the shortcut "ctrl+alt+@"
    out = _run_ts(tmp_path, WEB / "features" / "devices" / "keys.ts", """
        const k = (key, o = {}) => m.keyInput({ key, ctrlKey: true, altKey: true, metaKey: false, shiftKey: false,
                                                 getModifierState: () => false, ...o }, false)
        return [k('@', { code: 'Digit0' }), k('€', { code: 'KeyE' }), k('€'), k('{', { code: 'Digit7' }),
                k('-', { code: 'Minus' }), k('t', { code: 'KeyT' }), k('5', { code: 'Digit5' }),
                k('.', { code: 'Period', ctrlKey: false })]""")
    assert out == [{"a": "type", "text": "@"}, {"a": "type", "text": "€"}, {"a": "type", "text": "€"},
                   {"a": "type", "text": "{"}, {"a": "key", "keys": "ctrl+alt+-"}, {"a": "key", "keys": "ctrl+alt+t"},
                   {"a": "key", "keys": "ctrl+alt+5"}, {"a": "key", "keys": "alt+."}]


def test_dead_keys_ime_text_and_function_keys_reach_a_driven_computer(tmp_path):
    # ^ then e typed "e" (the dead key was dropped), an IME typed nothing, F1-F12 and Insert were ignored
    out = _run_ts(tmp_path, WEB / "features" / "devices" / "keys.ts", """
        const k = (key, o = {}) => m.keyInput({ key, ctrlKey: false, altKey: false, metaKey: false, shiftKey: false, ...o }, false)
        return [k('F5'), k('F12', { ctrlKey: true }), k('Insert', { shiftKey: true }),
                k('e', { isComposing: true }), k('Enter', { isComposing: true }),
                m.composedText?.('ê', false), m.composedText?.('ê', true), m.composedText?.('', false)]""")
    assert out == [{"a": "key", "keys": "f5"}, {"a": "key", "keys": "ctrl+f12"}, {"a": "key", "keys": "shift+insert"},
                   None, None, {"a": "type", "text": "ê"}, None, None]
    live = (WEB / "features" / "devices" / "DeviceLive.tsx").read_text(encoding="utf-8")
    field = live[live.index("<textarea"):live.index("<img")]
    assert "onKeyDown={onKeyDown}" in field and "onCompositionEnd=" in field and "onInput=" in field
    assert "isComposing: e.nativeEvent.isComposing" in live and "keyField.current?.focus(" in live


def _drawer_release(tmp_path: Path, moves: list) -> bool:
    """Drive the drawer's swipe hook (drawer.tsx, its JSX left out) through touches [(x, ms)], True when it closes."""
    node = shutil.which("node")
    if not node:
        pytest.skip("node not installed")
    src = (WEB / "components" / "ui" / "drawer.tsx").read_text(encoding="utf-8")
    hook = src[src.index("function useSwipeClose"):]
    hook = hook[:hook.index("\n}\n") + 3]
    (tmp_path / "hook.ts").write_text("const React = { useRef: (v) => ({ current: v }), useCallback: (f) => f }\n"
                                      "const NO_DRAG = '[data-no-drag]'\nexport " + hook, encoding="utf-8")
    (tmp_path / "main.mjs").write_text(f"""
let now = 0
globalThis.performance = {{ now: () => now }}
globalThis.MutationObserver = class {{ observe() {{}} disconnect() {{}} }}
const on = {{}}
const node = {{ style: {{}}, offsetWidth: 320, addEventListener: (k, f) => {{ on[k] = f }}, getAttribute: () => 'open' }}
const {{ useSwipeClose }} = await import('./hook.ts')
let closed = false
useSwipeClose('right', () => {{ closed = true }}, {{ current: null }})(node)
const t = (x) => ({{ touches: [{{ clientX: x, clientY: 0 }}], target: {{ closest: () => null }}, preventDefault() {{}} }})
on.touchstart(t(0))
for (const [x, ms] of {json.dumps(moves)}) {{ now = ms; on.touchmove(t(x)) }}
on.touchend()
console.log(JSON.stringify(closed))
""", encoding="utf-8")
    r = subprocess.run([node, "--experimental-strip-types", "--no-warnings", "main.mjs"], cwd=tmp_path,
                       capture_output=True, text=True, timeout=60)
    if r.returncode and ("strip-types" in r.stderr or "Unknown file extension" in r.stderr):
        pytest.skip("this node cannot strip types")
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout)


def test_a_drawer_pushed_back_fast_towards_its_place_stays_open(tmp_path):
    slow = [[10, 0], [30, 300], [60, 600], [96, 900]]            # slowly to 90 px (under 30 % of 320 px)...
    assert _drawer_release(tmp_path, slow + [[46, 940]]) is False   # ...then fast back to 40 px: no close
    assert _drawer_release(tmp_path, slow[:3] + [[90, 640]]) is True   # a fast flick towards the edge closes


def _sheet_follows(tmp_path: Path, chain: str) -> bool:
    """A finger put on the innermost element of `chain` (sheet > ... > input, `!` = data-no-drag) then moved down:
    True when the sheet follows it (sheet-drag.ts on a small fake DOM)."""
    node = shutil.which("node")
    if not node:
        pytest.skip("node not installed")
    src = (WEB / "components" / "ui" / "sheet-drag.ts").read_text(encoding="utf-8")
    (tmp_path / "drag.ts").write_text(src.replace("from 'react'", "from './react.mjs'")
                                      .replace("from '@/stores/media'", "from './media.mjs'"), encoding="utf-8")
    (tmp_path / "react.mjs").write_text("export const useRef = (v) => ({ current: v })\n"
                                        "export const useCallback = (f) => f\nexport const useMemo = (f) => f()\n")
    (tmp_path / "media.mjs").write_text("export const isCompact = () => true\n")
    (tmp_path / "main.mjs").write_text(f"""
globalThis.HTMLElement = class {{
  constructor(tag, noDrag, parent) {{ this.tag = tag; this.noDrag = noDrag; this.parentElement = parent; this.style = {{}} }}
  matches(sel) {{ return sel.split(',').map((s) => s.trim()).some((s) => s === this.tag || (s === '[data-no-drag]' && this.noDrag)) }}
  closest(sel) {{ for (let e = this; e; e = e.parentElement) if (e.matches(sel)) return e; return null }}
}}
globalThis.HTMLInputElement = class extends HTMLElement {{ type = 'text' }}
globalThis.document = {{ activeElement: null }}
globalThis.getComputedStyle = () => ({{ overflowY: 'visible' }})
globalThis.MutationObserver = class {{ observe() {{}} disconnect() {{}} }}
const on = {{}}
let el = new HTMLElement('div', false, null)
const sheet = Object.assign(el, {{ offsetHeight: 400, addEventListener: (k, f) => {{ on[k] = f }}, getAttribute: () => 'open' }})
for (const part of {json.dumps(chain.split(">")[1:])}) {{
  const tag = part.replace('!', '')
  el = tag === 'input' ? new HTMLInputElement(tag, part.includes('!'), el) : new HTMLElement(tag, part.includes('!'), el)
}}
const {{ useSheetDrag }} = await import('./drag.ts')
useSheetDrag(() => {{}}, () => true)(sheet)
const t = (y) => ({{ touches: [{{ clientX: 0, clientY: y }}], target: el, preventDefault() {{}} }})
on.touchstart(t(0)); on.touchmove(t(20)); on.touchmove(t(60))
console.log(JSON.stringify(!!sheet.style.transform))
""", encoding="utf-8")
    r = subprocess.run([node, "--experimental-strip-types", "--no-warnings", "main.mjs"], cwd=tmp_path,
                       capture_output=True, text=True, timeout=60)
    if r.returncode and ("strip-types" in r.stderr or "Unknown file extension" in r.stderr):
        pytest.skip("this node cannot strip types")
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout)


def test_an_unfocused_field_in_a_no_drag_area_never_drags_the_sheet(tmp_path):
    assert _sheet_follows(tmp_path, "sheet>div>input") is True          # a search at the top of a sheet: it drags
    assert _sheet_follows(tmp_path, "sheet>div!>div>form>input") is False   # the address bar of a no-drag panel


def test_the_restore_of_an_undone_file_sends_only_its_paths():
    # Without paths, /api/code/undo put back every file changed since the undo, not only the undone one.
    src = (WEB / "features" / "code" / "ChangesPane.tsx").read_text(encoding="utf-8")
    body = src[src.index("function useRestore("):src.index("function UndoBarView()")]
    assert "codeApi.restore(repo.root, repo.pre, paths)" in body and "undo: out.undo, paths: done }" in body


def test_a_second_undo_keeps_the_restore_of_the_first(tmp_path):
    # The bar held one undo: undoing b.ts after a.ts made a.ts impossible to restore.
    out = _run_ts(tmp_path, WEB / "features" / "code" / "undoStack.ts", """
        const a = m.stackUndo(null, {id: 1, label: 'a.ts', files: 1, back: [{root: '/r', undo: 'A', paths: ['a.ts']}], expires: 20}, 5)
        const b = m.stackUndo(a, {id: 2, label: 'b.ts', files: 1, back: [{root: '/r', undo: 'B', paths: ['b.ts']}], expires: 30}, 10)
        return [a.back.map((u) => u.undo), b.back.map((u) => u.undo), b.files, b.id]""")
    assert out == [["A"], ["B", "A"], 2, 2]
    src = (WEB / "features" / "code" / "ChangesPane.tsx").read_text(encoding="utf-8")
    assert "set(stackUndo(bar, " in src


def test_an_expired_undo_bar_is_never_joined_or_shown_again(tmp_path):
    # The 10 s timer lived in the view: reopened later, the old bar came back with 10 s more and Restore put back
    # an old photo together with the new one.
    out = _run_ts(tmp_path, WEB / "features" / "code" / "undoStack.ts", """
        const a = {id: 1, label: 'a.ts', files: 1, back: [{root: '/r', undo: 'A'}], expires: 10}
        const b = m.stackUndo(a, {id: 2, label: 'b.ts', files: 1, back: [{root: '/r', undo: 'B'}], expires: 60}, 50)
        return [b.back.map((u) => u.undo), b.files]""")
    assert out == [["B"], 1]
    src = (WEB / "features" / "code" / "ChangesPane.tsx").read_text(encoding="utf-8")
    view = src[src.index("function UndoBarView()"):]
    assert "bar.expires <= Date.now()" in view and "bar.expires - Date.now()" in view


def test_commit_and_push_waits_for_the_verification_even_before_it_is_loaded():
    # guarded was false while useVerify loaded (or failed): commit(push=true) went out without the check.
    # Push and PR now always go through the check (ensure() reads the verification itself).
    src = (WEB / "features" / "code" / "ChangesPane.tsx").read_text(encoding="utf-8")
    line = re.search(r"const guarded = (.*)\n", src)[1]
    assert line == "then !== 'commit'"


def test_the_repo_header_of_the_changes_pane_stays_on_one_line():
    # At 360 px the header wrapped: the "undo all" button fell alone onto a second line, at the left.
    src = (WEB / "features" / "code" / "ChangesPane.tsx").read_text(encoding="utf-8")
    block = src[src.index("function RepoBlock("):src.index("{repo.error && <p")]
    assert "flex-wrap" not in block
    right = block[block.index('<div className="ml-auto flex shrink-0 items-center gap-1">'):]
    assert "+{repo.add}" in right and "aria-label={t('code.undoAll')}" in right
    chip = src[src.index("function BranchChip("):src.index("function PrBadge(")]
    assert 'inline-flex min-w-0 ' in chip and '<span className="min-w-0 truncate">' in chip


def test_the_terminal_shortcut_of_the_small_session_menu_is_hidden_on_touch_screens():
    # "Ctrl J" showed next to "Open a terminal" on touch screens, where there is no keyboard shortcut.
    src = (WEB / "pages" / "sessions" / "SessionOptions.tsx").read_text(encoding="utf-8")
    row = src[src.index("function MiniRow("):]
    line = next(l for l in row.splitlines() if "{kbd &&" in l)
    assert "pointer-coarse:hidden" in line


def test_archive_and_delete_of_the_small_session_menu_are_tall_enough_for_a_finger():
    # Tablet (820x600, touch): the popover's Archive and Delete were 22 px tall, too small for a finger.
    src = (WEB / "pages" / "sessions" / "SessionOptions.tsx").read_text(encoding="utf-8")
    for action in ("onArchive", "onDelete"):
        m = re.search(r'<button type="button" onClick=\{run\(' + action + r'\)\} className="([^"]*)"', src)
        assert m, action
        assert "pointer-coarse:min-h-10" in m.group(1).split(), action


WAKE = WEB / "features" / "voice" / "call" / "wake.ts"


def test_a_refused_wake_listener_takes_the_microphone_when_the_owner_stops(tmp_path):
    """Split view: the column holding the wake word closes -> the other one listens, not nobody."""
    node = shutil.which("node")
    if not node:
        pytest.skip("node not installed")
    src = WAKE.read_text(encoding="utf-8")
    assert "from './capture'" in src
    (tmp_path / "wake.ts").write_text(src.replace("from './capture'", "from './capture.ts'"), encoding="utf-8")
    (tmp_path / "capture.ts").write_text(
        "export const live: string[] = []\n"
        "export type Capture = { stop: () => void }\n"
        "export function toWav(c: unknown) { return c }\n"
        "let n = 0\n"
        "export async function startCapture(_f: unknown): Promise<Capture> {\n"
        "  const id = String(++n); live.push(id)\n"
        "  return { stop: () => { live.splice(live.indexOf(id), 1) } }\n"
        "}\n", encoding="utf-8")
    (tmp_path / "main.mjs").write_text(
        "import { WakeListener } from './wake.ts'\nimport { live } from './capture.ts'\n"
        "const none = () => {}\n"
        "const a = new WakeListener(undefined, none, none), b = new WakeListener(undefined, none, none)\n"
        "const c = new WakeListener(undefined, none, none)\n"
        "const out = [await a.start(), await b.start(), await c.start(), live.length]\n"
        "c.stop()\n"   # gone while waiting: never takes the microphone
        "a.stop(); await new Promise((r) => setTimeout(r, 10))\n"
        "out.push(live.length, await a.start())\n"
        "b.stop(); await new Promise((r) => setTimeout(r, 10))\n"
        "out.push(live.length)\n"
        "console.log(JSON.stringify(out))\n", encoding="utf-8")
    # transform, not strip: WakeListener's constructor has parameter properties
    r = subprocess.run([node, "--experimental-transform-types", "--no-warnings", "main.mjs"], cwd=tmp_path,
                       capture_output=True, text=True, timeout=60)
    if r.returncode and ("transform-types" in r.stderr or "Unknown file extension" in r.stderr):
        pytest.skip("this node cannot transform types")
    assert r.returncode == 0, r.stderr
    # a holds it, b and c refused; a stops -> b holds it (c left); a closed cannot start again; b stops -> none
    assert json.loads(r.stdout) == [True, False, False, 1, 1, False, 0]


def test_a_late_microphone_refusal_of_a_stopped_wake_listener_does_not_start_a_second_one(tmp_path):
    """A asks for the microphone, B and C wait; A's column closes (B takes it), then A's permission is refused:
    C took the microphone too, two captures ran at once."""
    node = shutil.which("node")
    if not node:
        pytest.skip("node not installed")
    src = WAKE.read_text(encoding="utf-8")
    assert "from './capture'" in src
    (tmp_path / "wake.ts").write_text(src.replace("from './capture'", "from './capture.ts'"), encoding="utf-8")
    (tmp_path / "capture.ts").write_text(
        "export const live: string[] = []\n"
        "export const pending: { res: () => void; rej: (e: Error) => void }[] = []\n"
        "export type Capture = { stop: () => void }\n"
        "export function toWav(c: unknown) { return c }\n"
        "let n = 0\n"
        "export function startCapture(_f: unknown): Promise<Capture> {\n"
        "  const id = String(++n)\n"
        "  return new Promise((res, rej) => pending.push({ rej, res: () => { live.push(id); "
        "res({ stop: () => { live.splice(live.indexOf(id), 1) } }) } }))\n"
        "}\n", encoding="utf-8")
    (tmp_path / "main.mjs").write_text(
        "import { WakeListener } from './wake.ts'\nimport { live, pending } from './capture.ts'\n"
        "const none = () => {}, tick = () => new Promise((r) => setTimeout(r, 10))\n"
        "const a = new WakeListener(undefined, none, none), b = new WakeListener(undefined, none, none)\n"
        "const c = new WakeListener(undefined, none, none)\n"
        "const pa = a.start().catch((e) => e.message)\n"
        "const out = [await b.start(), await c.start()]\n"
        "a.stop(); await tick()\n"           # b takes the microphone (its start is pending)
        "pending[0].rej(new Error('NotAllowedError')); out.push(await pa); await tick()\n"
        "for (const p of pending.slice(1)) p.res()\n"
        "await tick()\n"
        "out.push(pending.length, live.length)\n"
        "console.log(JSON.stringify(out))\n", encoding="utf-8")
    r = subprocess.run([node, "--experimental-transform-types", "--no-warnings", "main.mjs"], cwd=tmp_path,
                       capture_output=True, text=True, timeout=60)
    if r.returncode and ("transform-types" in r.stderr or "Unknown file extension" in r.stderr):
        pytest.skip("this node cannot transform types")
    assert r.returncode == 0, r.stderr
    # only b asked for the microphone after a: one capture alive
    assert json.loads(r.stdout) == [False, False, "NotAllowedError", 2, 1]


def test_no_wake_word_listens_in_another_column_during_a_call(tmp_path):
    """Split view: a call in column 1 stopped only its own listener; column 2's took the microphone, heard the
    conversation and could start a second call."""
    node = shutil.which("node")
    if not node:
        pytest.skip("node not installed")
    src = WAKE.read_text(encoding="utf-8")
    (tmp_path / "wake.ts").write_text(src.replace("from './capture'", "from './capture.ts'"), encoding="utf-8")
    (tmp_path / "capture.ts").write_text(
        "export const live: string[] = []\n"
        "export type Capture = { stop: () => void }\n"
        "export function toWav(c: unknown) { return c }\n"
        "let n = 0\n"
        "export async function startCapture(_f: unknown): Promise<Capture> {\n"
        "  const id = String(++n); live.push(id)\n"
        "  return { stop: () => { live.splice(live.indexOf(id), 1) } }\n"
        "}\n", encoding="utf-8")
    (tmp_path / "main.mjs").write_text(
        "import * as w from './wake.ts'\nimport { live } from './capture.ts'\n"
        "const none = () => {}, tick = () => new Promise((r) => setTimeout(r, 10))\n"
        "const a = new w.WakeListener(undefined, none, none), b = new w.WakeListener(undefined, none, none)\n"
        "const out = [await a.start(), await b.start()]\n"
        "w.holdWake?.(); a.stop(); await tick()\n"     # call in a's column: its listener stops
        "out.push(live.length)\n"
        "w.releaseWake?.(); await tick()\n"            # call ended: b listens
        "out.push(live.length)\n"
        "w.holdWake?.(); await tick(); out.push(live.length)\n"  # call in a's column again, b holds the microphone
        "w.releaseWake?.(); await tick(); out.push(live.length)\n"
        "console.log(JSON.stringify(out))\n", encoding="utf-8")
    r = subprocess.run([node, "--experimental-transform-types", "--no-warnings", "main.mjs"], cwd=tmp_path,
                       capture_output=True, text=True, timeout=60)
    if r.returncode and ("transform-types" in r.stderr or "Unknown file extension" in r.stderr):
        pytest.skip("this node cannot transform types")
    assert r.returncode == 0, r.stderr
    assert json.loads(r.stdout) == [True, False, 0, 1, 0, 1]
    call = (WEB / "features" / "voice" / "VoiceCall.tsx").read_text(encoding="utf-8")
    assert "holdWake()" in call and "releaseWake()" in call


def test_a_failed_audio_setup_after_the_microphone_permission_turns_the_microphone_off(tmp_path):
    """One AudioContext too many after getUserMedia was granted: the tracks stayed live (browser mic light on)."""
    node = shutil.which("node")
    if not node:
        pytest.skip("node not installed")
    src = (WEB / "features" / "voice" / "call" / "capture.ts").read_text(encoding="utf-8")
    assert "from '../mic'" in src
    (tmp_path / "capture.ts").write_text(src.replace("from '../mic'", "from './mic.ts'"), encoding="utf-8")
    (tmp_path / "mic.ts").write_text(
        "export const tracks: { live: boolean; stop: () => void }[] = []\n"
        "export async function openMic() {\n"
        "  const t = { live: true, stop() { t.live = false } }; tracks.push(t)\n"
        "  return { getTracks: () => [t] }\n"
        "}\n", encoding="utf-8")
    (tmp_path / "main.mjs").write_text(
        "import { startCapture } from './capture.ts'\nimport { tracks } from './mic.ts'\n"
        "let closed = 0\n"
        "globalThis.window = { AudioContext: class { state = 'running'; sampleRate = 48000\n"
        "  createMediaStreamSource() { return {} }\n"
        "  createScriptProcessor() { throw new Error('NotSupportedError') }\n"
        "  close() { closed++; return Promise.resolve() } } }\n"
        "const err = await startCapture(() => {}).then(() => 'started', (e) => e.message)\n"
        "console.log(JSON.stringify([err, tracks.filter((t) => t.live).length, closed]))\n", encoding="utf-8")
    r = subprocess.run([node, "--experimental-strip-types", "--no-warnings", "main.mjs"], cwd=tmp_path,
                       capture_output=True, text=True, timeout=60)
    if r.returncode and ("strip-types" in r.stderr or "Unknown file extension" in r.stderr):
        pytest.skip("this node cannot strip types")
    assert r.returncode == 0, r.stderr
    assert json.loads(r.stdout) == ["NotSupportedError", 0, 1]


def test_the_characters_read_of_local_models_usage_are_compact_like_the_other_numbers():
    # "15230 characters read" next to "1.4M" and "234.6K"; a count of 1 stays a number for the "#one" form
    src = (WEB / "features" / "localModels" / "Usage.tsx").read_text(encoding="utf-8")
    call = re.search(r"t\('local\.usage\.chars', \{([^}]*)\}\)", src)
    assert call, "the characters read"
    assert "compact(c.chars, lang)" in call.group(1) and "c.chars === 1 ? 1" in call.group(1)


def test_an_upload_that_fails_with_no_box_open_is_kept_for_its_draft(tmp_path):
    """Its composer gone, a failed upload vanished: the message armed to leave once its files were up went without it."""
    src = (WEB / "pages" / "sessions" / "uploads.ts").read_text(encoding="utf-8")
    swap = {"import { uploadAttachment } from '@/lib/queries'": "const uploadAttachment = (...a) => globalThis.up(...a)",
            "import { busyEnd, busyStart } from '@/lib/busy'": "const busyEnd = () => {}, busyStart = () => {}",
            "import { loadAtts, saveAtts } from './store'": "const loadAtts = () => [], saveAtts = () => {}"}
    if "import { errorMessage } from '@/lib/api'" in src:
        swap["import { errorMessage } from '@/lib/api'"] = "const errorMessage = (e) => e.message"
    out = _run_ts_stubbed(tmp_path, WEB / "pages" / "sessions" / "uploads.ts", """
      globalThis.up = () => Promise.reject(new Error('disk full'))
      m.startUpload('draft-1', 'topic', { name: 'a.png', size: 3 }, 'L1')
      await new Promise((r) => setTimeout(r, 10))
      const kept = m.uploadsOf('draft-1').map((u) => [u.lid, u.error])
      m.cancelUpload('L1')                              // removed from the box: gone
      return [kept, m.uploadsOf('draft-1').length]""", swap=swap)
    assert out == [[["L1", "disk full"]], 0]


def test_a_task_link_waiting_for_its_new_session_survives_a_reload(tmp_path):
    out = _run_ts_stubbed(tmp_path, WEB / "lib" / "taskStart.ts", """
      m.giveTask('new:a', 't1', 'Fix the bug')
      const again = await load('?reloaded')            // the page was reloaded before the first message
      return [again.hasTask('new:a'), again.takeTask('new:a', 'Fix the bug today'), again.hasTask('new:a')]""",
                          prelude="const box = new Map()\nglobalThis.sessionStorage = { getItem: (k) => box.get(k) ?? null, "
                                  "setItem: (k, v) => box.set(k, String(v)), removeItem: (k) => box.delete(k) }\n")
    assert out == [True, "t1", False]


def test_a_task_link_left_aside_does_not_take_a_later_session(tmp_path):
    out = _run_ts_stubbed(tmp_path, WEB / "lib" / "taskStart.ts", """
      const now = Date.now()
      m.giveTask('new:a', 't1', 'Docs')
      const middle = m.takeTask('new:a', 'Update the Docs page')     // the title in the middle: something else
      m.giveTask('new:a', 't1', 'Docs')
      Date.now = () => now + 60 * 60_000                             // the draft was left aside an hour ago
      const late = [m.hasTask('new:a'), m.takeTask('new:a', 'Docs')]
      Date.now = () => now
      m.giveTask('new:a', 't1', 'Docs')
      return [middle, late, m.takeTask('new:a', 'Docs\\n\\nnotes')]""",
                          prelude="const box = new Map()\nglobalThis.sessionStorage = { getItem: (k) => box.get(k) ?? null, "
                                  "setItem: (k, v) => box.set(k, String(v)), removeItem: (k) => box.delete(k) }\n")
    assert out == [None, [False, None], "t1"]


CODE = WEB / "features" / "code"


def _src(*parts: str) -> str:
    return WEB.joinpath(*parts).read_text(encoding="utf-8")


def _fn(src: str, start: str, end: str) -> str:
    return src[src.index(start):src.index(end, src.index(start))]


def test_a_file_deleted_elsewhere_while_edited_keeps_its_editor():
    # The Files page swapped the editor for "not found": the unsaved text was lost.
    page = _src("pages", "files", "index.tsx")
    assert "kindQ.data === 'missing' && !keepGone ?" in page and "useUnsaved((s) => !!s.paths[path])" in page
    view = _src("pages", "files", "FileView.tsx")
    assert "useUnsaved.getState().set(path, dirty)" in view and "{gone && (" in view


def test_a_session_of_another_project_asks_before_the_files_window_loses_an_unsaved_file(tmp_path):
    # A notification / the palette opened a session of "shop" from the space "acme": the new space sent the Files
    # window (draft.md, not saved) to shop's folder without the question of the top bar, the edit was lost.
    files = "/files?path=" + "%2Froot%2Fws%2Fprojects%2Facme%2Ftopics%2Fblog%2Fdraft.md"
    ws = '{root: "/root/ws", projects: [{name: "acme", path: "projects/acme"}, {name: "shop", path: "projects/shop"}]}'
    got = _run_ts(tmp_path, WEB / "features" / "desktop" / "paths.ts",
                  f"const ws = {ws}; return [m.spaceMovesFiles({files!r}, 'acme', 'shop', ws), "
                  f"m.spaceMovesFiles({files!r}, 'acme', 'acme', ws), m.spaceMovesFiles(undefined, 'acme', 'shop', ws), "
                  f"m.spaceMovesFiles('/files?path=%2Froot%2Fws%2Fnotes', 'acme', 'shop', ws)]")
    assert got == [True, False, False, False]
    guard = _src("features", "desktop", "unsaved.ts")
    assert "dirty && spaceMovesFiles(" in guard and "filesMayLeave(t).then(" in guard
    desk = _src("features", "desktop", "Desktop.tsx")
    assert "setFocusProject(" not in desk                     # every space change goes through the question
    assert desk.count("spaceForAddress(") == 3 and "chooseFocusProject(there, tree, t)" in desk

def test_a_commit_from_a_past_view_says_what_it_takes():
    # "This turn" listed a.ts while Commit took every uncommitted file (git add -A): b.ts went out unseen.
    body = _fn(_src("features", "code", "ChangesPane.tsx"), "function GitActions(", "\nfunction ")
    assert "st.dirty > 0 && scope !== 'uncommitted'" in body and "t('code.commitTakes', { count: st.dirty })" in body


def test_commit_push_and_pr_is_off_on_the_base_branch():
    # The combined action pushed main, then the pull request failed (same branch).
    src = _src("features", "code", "ChangesPane.tsx")
    assert "onSelect={() => void commit('pr')} disabled={!st.github || !st.branch || BASES.includes(st.branch)}" in src


def test_a_verification_that_is_no_longer_fresh_holds_the_push():
    # A commit made while the check ran: the check passed on the old commit and the push went out unchecked.
    body = _fn(_src("features", "code", "Verify.tsx"), "const ensure = ", "}, [root, put])")
    assert "return v.run?.state === 'passed' && v.run.fresh" in body


def test_a_separate_copy_is_never_dropped_while_the_repositories_are_read():
    # Sent before the repositories were read, the session started without the separate copy asked for.
    assert "const pending = on && want && !!path && q.isLoading" in _src("features", "code", "NewCopy.tsx")
    start = _fn(_src("pages", "sessions", "Column.tsx"), "const start = async", "const onSend = ")
    assert start.index("if (copy.pending) {") < start.index("create.mutateAsync(")


def test_a_partial_revert_names_what_did_not_go_back():
    src = _src("features", "code", "useRevert.ts")
    assert "out.missing ?? []" in src and "out.failed ?? []" in src and "t('code.revertPartial'" in src


def test_more_than_20_undos_are_sent_in_batches(tmp_path):
    # The server put back the first 20 repositories only: Restore skipped the others.
    out = _run_ts(tmp_path, CODE / "undoStack.ts", "return m.undoBatches(Array.from({length: 45}, (_, i) => i)).map((b) => b.length)")
    assert out == [20, 20, 5]
    assert "for (const part of undoBatches(repos))" in _src("features", "code", "api.ts")


def test_a_line_comment_being_written_does_not_follow_the_next_file():
    assert "<PrFileBody key={file.path} " in _src("features", "code", "PrPane.tsx")


def test_review_drafts_written_on_an_older_commit_ask_first():
    src = _src("features", "code", "PrPane.tsx")
    assert "body: text.trim(), sha: pr.head_sha })" in src
    review = _fn(src, "const review = async", "const failed = ")
    assert review.index("d.sha && d.sha !== pr.head_sha") < review.index("prApi.review(")


def test_a_sent_review_keeps_the_comments_added_meanwhile():
    review = _fn(_src("features", "code", "PrPane.tsx"), "const review = async", "const failed = ")
    assert "useDrafts.getState().sent(key, sent)" in review and ".clear(key)" not in review and "setText(keep)" in review


def test_a_refused_push_still_shows_the_commit_that_was_made():
    run = _fn(_src("features", "code", "ChangesPane.tsx"), "const run = async (what: Act", "const deliver = ")
    catch = run[run.index("} catch (e) {"):]
    assert "refresh()" in catch[:catch.index("return false")]


def test_closed_pull_requests_stay_reachable_on_a_narrow_screen():
    body = _fn(_src("features", "git", "GitPage.tsx"), "function PullList(", "\nfunction ")
    assert "return null" not in body.split("return (")[0] and "{quiet ? null : pulls.isLoading" in body


def test_refresh_on_the_git_page_reloads_the_pull_requests():
    body = _fn(_src("features", "git", "GitPage.tsx"), "const doRefresh = async", "} finally {")
    assert "queryKey: ['git', 'pulls']" in body


VNC_LOOP = WEB / "features" / "browser" / "vncReconnect.ts"
# a fake noVNC client and the clock of vncLoop: `live` = the clients whose stream is still open, `waits` = the
# delays of the new tries it planned, `prepared` = view tokens asked
_VNC_FAKES = """
const live = new Set(); let made = 0, prepared = 0, asked = 0; const waits = [], phases = []; let st = { state: 'running' }
class Fake extends EventTarget { constructor() { super(); this.id = ++made; live.add(this) }
  open() { this.dispatchEvent(new Event('connect')) }
  drop(code = 1006) { this.code = code; if (live.delete(this)) this.dispatchEvent(new Event('disconnect')) }
  disconnect() { this.drop(1000) } }
const tick = (ms = 0) => new Promise((r) => setTimeout(r, ms))
const loop = m.vncLoop({
  prepare: async () => { prepared++; await tick(20); return () => { const c = new Fake(); return { client: c, code: () => c.code || 0 } } },
  state: async () => { asked++; return st },
  phase: (p) => phases.push(p),
  wait: (fn, ms) => { waits.push(ms); return setTimeout(fn, 0) },
  cancel: (t) => clearTimeout(t),
})
"""


def test_a_vnc_window_does_not_restart_a_stopped_browser_nor_retry_a_refused_screen(tmp_path):
    out = _run_ts(tmp_path, VNC_LOOP, _VNC_FAKES + """
        loop.connect(); await tick(40); loop.current().open()
        // the person clicks Stop: the profile stops, its stream drops
        st = { state: 'stopped' }; loop.current().drop(); await tick(60)
        const stop = [prepared, waits.length, live.size, phases.at(-1)]
        // the server refuses the screen (not installed): no new try, the state is not even asked
        loop.connect(); await tick(40); const a = asked; loop.current().drop(4409); await tick(60)
        const refused = [prepared, waits.length, asked - a, phases.at(-1)]
        // a running profile whose stream drops: new tries, a longer wait each time, 2 s again once connected
        st = { state: 'running' }; loop.connect(); await tick(40)
        for (let i = 0; i < 3; i++) { loop.current().drop(); await tick(60) }
        loop.current().open(); loop.current().drop(); await tick(60)
        loop.close()
        return { stop, refused, waits, phase: phases.at(-1) }""")
    assert out["stop"] == [1, 0, 0, "stopped"]
    assert out["refused"] == [2, 0, 0, "closed"]
    assert out["waits"] == [2000, 4000, 8000, 2000]


def test_a_vnc_window_keeps_one_client_and_closes_it_with_the_window(tmp_path):
    out = _run_ts(tmp_path, VNC_LOOP, _VNC_FAKES + """
        loop.connect(); loop.connect(); await tick(40)       // a double click on "Show this browser again"
        const double = [prepared, made, live.size]
        loop.connect(); await tick(40)                       // once more: the previous client is closed first
        const again = [made, live.size, waits.length]
        loop.connect(); loop.close(); await tick(40)         // the window closes while a connection is prepared
        return { double, again, after: [made, live.size, waits.length] }""")
    assert out["double"] == [1, 1, 1]
    assert out["again"] == [2, 1, 0]
    assert out["after"] == [2, 0, 0]


def test_a_vnc_window_tries_again_when_its_token_could_not_be_had_but_not_when_signed_out(tmp_path):
    out = _run_ts(tmp_path, VNC_LOOP, """
const tick = (ms = 0) => new Promise((r) => setTimeout(r, ms))
const run = async (err, n) => {
  let prepared = 0; const waits = [], phases = []
  const loop = m.vncLoop({
    prepare: async () => { prepared++; throw err },
    state: async () => ({ state: 'running' }),
    phase: (p) => phases.push(p),
    final: (e) => e.status === 401,
    wait: (fn, ms) => { waits.push(ms); return prepared < n ? setTimeout(fn, 0) : null },
    cancel: (t) => clearTimeout(t),
  })
  loop.connect(); await tick(40); loop.close()
  return { prepared, waits, phase: phases.at(-1) }
}
return { offline: await run({ status: 0 }, 3), signedOut: await run({ status: 401 }, 3) }""")
    # offline a moment: new tries, a longer wait each time (the window shows it failed meanwhile)
    assert out["offline"] == {"prepared": 3, "waits": [2000, 4000, 8000], "phase": "failed"}
    # signed out: the sign-in page takes over, no new try
    assert out["signedOut"] == {"prepared": 1, "waits": [], "phase": "failed"}


def test_a_whole_agent_or_group_thread_is_captured_without_waiting_for_a_status(tmp_path):
    out = _run_ts(tmp_path, WEB / "components/shell/threadHistory.ts", """
      const run = async (attrs, earlier = 0) => {
        let t = 0, frames = 0
        const btn = { disabled: false, click() { earlier-- } }
        const el = { querySelector: () => (earlier > 0 ? btn : null), getAttribute: (k) => attrs[k] ?? null }
        const whole = await m.loadWholeThread(el, async () => { t += 16; frames++ }, () => t)
        return [whole, frames]
      }
      return [await run({}), await run({}, 2), await run({ 'data-status': 'ready' }, 1),
              await run({ 'data-status': 'loading' }), await run({ 'data-status': 'error' })]""")
    assert out[:3] == [[True, 3], [True, 5], [True, 4]]  # agent / group threads have no data-status
    assert out[3] == [False, 7500]                        # a session history still loading after 2 minutes
    assert out[4] == [False, 0]


def test_the_last_shift_click_wins_while_the_selection_texts_load(tmp_path):
    out = _run_ts_stubbed(tmp_path, WEB / "pages/sessions/selection.ts", """
      const tree = { querySelectorAll: () => ['a', 'b', 'c', 'd', 'e'].map((r) => ({ dataset: { sessionRow: r } })) }
      const row = { closest: () => tree }
      const S = m.useSessionSelection
      m.setAnchor('a')
      const p1 = m.pickRange('b', row), p2 = m.pickRange('e', row)   // two clicks before the texts are loaded
      globalThis.release(); await Promise.all([p1, p2])
      const range = S.getState().ids
      const p3 = m.pickAll(['x']), p4 = m.pickAll(['y'])
      globalThis.release(); await Promise.all([p3, p4])
      return [range, S.getState().ids]""",
                          prelude="let gate\nglobalThis.loaded = new Promise((r) => (gate = r))\n"
                                  "globalThis.release = () => gate()\n",
                          swap={"import { create } from 'zustand'\n": """const create = (init: any) => {
  let state = init(); const store: any = () => state
  store.getState = () => state
  store.setState = (p: any) => { state = { ...state, ...p } }
  return store
}
""", "import { loadGroups } from '@/i18n'\n": "const loadGroups = (_: string[]) => (globalThis as any).loaded.then(() => undefined)\n"})
    assert out == [["a", "b", "c", "d", "e"], ["a", "b", "c", "d", "e", "y"]]


def test_a_plain_click_on_the_starting_row_while_the_texts_load_drops_the_range(tmp_path):
    out = _run_ts_stubbed(tmp_path, WEB / "pages/sessions/selection.ts", """
      const tree = { querySelectorAll: () => ['a', 'b', 'c'].map((r) => ({ dataset: { sessionRow: r } })) }
      const row = { closest: () => tree }
      const S = m.useSessionSelection
      m.setAnchor('a')
      const p1 = m.pickRange('c', row)
      m.setAnchor('a')                                   // a plain click on the starting row before the texts are loaded
      globalThis.release(); await p1
      return [S.getState().ids, S.getState().anchor]""",
                          prelude="let gate\nglobalThis.loaded = new Promise((r) => (gate = r))\n"
                                  "globalThis.release = () => gate()\n",
                          swap={"import { create } from 'zustand'\n": """const create = (init: any) => {
  let state = init(); const store: any = () => state
  store.getState = () => state
  store.setState = (p: any) => { state = { ...state, ...p } }
  return store
}
""", "import { loadGroups } from '@/i18n'\n": "const loadGroups = (_: string[]) => (globalThis as any).loaded.then(() => undefined)\n"})
    assert out == [[], "a"]


def test_a_topic_server_hides_the_project_one_of_the_same_name_as_claude_code_does(tmp_path):
    out = _run_ts(tmp_path, WEB / "features/mcp/visible.ts", """
      const srv = (name, scope, rel, state) => ({ name, scope, state, type: 'http', where: { rel } })
      const all = [srv('notion', 'project', 'projects/acme', 'needs_auth'), srv('notion', 'local', 'projects/acme/topics/blog', 'connected'),
                   srv('notion', 'user', null, 'needs_auth'), srv('docs', 'project', '.', 'connected'),
                   srv('docs', 'project', 'projects/acme/', 'needs_auth'), srv('mail', 'user', null, 'connected')]
      const pick = (f) => m.serversFor(all, f).map((s) => `${s.name}:${s.scope}:${s.where.rel}`)
      return [pick('projects/acme/topics/blog'), pick('projects/acme/topics/other'), pick('projects/zen')]""")
    assert out == [["notion:local:projects/acme/topics/blog", "docs:project:projects/acme/", "mail:user:null"],
                   ["notion:project:projects/acme", "docs:project:projects/acme/", "mail:user:null"],
                   ["notion:user:null", "docs:project:.", "mail:user:null"]]


def test_an_unapproved_project_server_hides_nothing_as_claude_code_does(tmp_path):
    out = _run_ts(tmp_path, WEB / "features/mcp/visible.ts", """
      const all = [{ name: 'notion', scope: 'user', state: 'needs_auth', type: 'http', where: { rel: null } },
                   { name: 'notion', scope: 'project', state: 'needs_auth', type: 'http', where: { rel: 'projects/acme' },
                     approved: false }]
      return m.serversFor(all, 'projects/acme/topics/blog').map((s) => `${s.name}:${s.scope}`)""")
    assert out == ["notion:user"]


PRELOAD_COPY = WEB / "features" / "files" / "preloadCopy.ts"


def test_a_video_replaced_at_the_same_path_gets_its_own_lighter_copy(tmp_path):
    # MediaPlayer keeps its instance (key={path}) when the file changes; the light copy follows mtime+size
    src = PRELOAD_COPY.read_text(encoding="utf-8")
    for imp, shim in [("import * as React from 'react'", "const React = (globalThis as any).R"),
                      ("import { useQueryClient } from '@tanstack/react-query'",
                       "const useQueryClient = () => ({ setQueryData() {} })"),
                      ("import { api } from '@/lib/api'", "const api = (globalThis as any).API"),
                      ("import { videoInfoKey, type VideoInfo } from './videoQuality'",
                       "type VideoInfo = any\nconst videoInfoKey = (p: string, v: unknown) => [p, v]")]:
        assert imp in src
        src = src.replace(imp, shim)
    (tmp_path / "hook.ts").write_text(src, encoding="utf-8")
    out = _run_main(tmp_path, """
let refs = [], effects = [], ri = 0, ei = 0
globalThis.R = {
  useRef: (v) => (refs[ri] ??= { current: v }, refs[ri++]),
  useEffect: (fn, deps) => {
    const e = effects[ei] ?? (effects[ei] = {}); ei++
    if (e.deps && deps.every((d, i) => Object.is(d, e.deps[i]))) return
    e.cleanup?.(); e.deps = deps; e.cleanup = fn() || undefined
  },
}
const timers = []
globalThis.setTimeout = (f) => (timers.push(f), timers.length)
globalThis.clearTimeout = (id) => { timers[id - 1] = null }
const flush = () => timers.splice(0).forEach((f) => f && f())
const posts = []
globalThis.API = { post: (u, b) => (posts.push(b), new Promise(() => {})) }
const { usePreloadCopy } = await import('./hook.ts')
const render = (...a) => { ri = 0; ei = 0; usePreloadCopy(...a) }
const info = () => ({ auto: 480, qualities: [{ q: 480, state: 'none' }] })
render('/v.mp4', info(), true, 100); flush()
render('/v.mp4', info(), true, 100); flush()
render('/v.mp4', info(), true, 200); flush()
const out = posts.length
""")
    assert out == 2


MEDIA_MEMORY = WEB / "features" / "files" / "mediaMemory.ts"


def test_a_stored_position_dated_in_the_future_does_not_win_over_a_new_one(tmp_path):
    src = MEDIA_MEMORY.read_text(encoding="utf-8")
    imp = "import { store } from '@/lib/utils'"
    assert imp in src
    (tmp_path / "mod.ts").write_text(src.replace(imp, "const store = (globalThis as any).S"), encoding="utf-8")
    out = _run_main(tmp_path, """
const ls = new Map([['mx-media-pos', JSON.stringify({ 'v|': { t: 40, at: 9e15 } })]])
globalThis.S = { get: (k) => ls.get(k) ?? null, set: (k, v) => ls.set(k, v), remove: (k) => ls.delete(k) }
const m = await import('./mod.ts')
m.setMediaPos('v|', 80)
await new Promise((r) => setTimeout(r, 1100))
const out = [m.resumePos('v|', 100), JSON.parse(ls.get('mx-media-pos'))['v|'].t]
""")
    assert out == [80, 80]
