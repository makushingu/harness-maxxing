"""`maxxing video new DIR` / `maxxing video render DIR` / `maxxing video status` / `maxxing pdf IN.html OUT.pdf`.

Videos are made with Remotion by default: prepared once in <state>/tools/remotion (node_modules, ~700 MB), every
Remotion project links its node_modules there. Frame Maxxing on request (`--fm`; `fm`, a git clone in
<state>/tools/frame-maxxing, deps.py): one HTML page per film, rendered with the server's Chromium; each finished
render is posted to the feed (`maxxing video rendered`, fm's FM_ON_RENDER). The same Chromium prints HTML to PDF.
"""
from __future__ import annotations

import argparse
import json
import os
import shlex
import shutil
import subprocess
import sys
from pathlib import Path
from urllib.parse import quote

from . import cli, config


def _node() -> str | None:
    """The managed Node.js first (deps.toml: <state>/tools/nodejs/current), else the server's: print_pdf.mjs needs
    Node.js 22 (global WebSocket) and base_env() keeps an older system Node.js (Debian 12 ships 18) ahead of ours."""
    from .sessions.spawn import base_env
    managed = config.STATE / "tools" / "nodejs" / "current" / "bin"
    return shutil.which("node", path=f"{managed}:{base_env()['PATH']}")

HINT = "run `maxxing deps update` (as root) to install Node.js, Frame Maxxing, Remotion and the browser"
FM_HINT = "run `maxxing deps update frame-maxxing` (as root)"


def tools_dir() -> Path:
    return config.STATE / "tools" / "remotion"


def template_dir() -> Path:
    return config.CODE / "templates" / "remotion"


def browser() -> Path | None:
    """The server's one Chromium (Playwright's build, shared with Scrapling and Remotion renders), else the headless
    shell older installs downloaded for Remotion. Used for PDFs."""
    from . import deps
    shared = deps.chromium_bin()
    if shared:
        return shared
    base = tools_dir() / "node_modules" / ".remotion" / "chrome-headless-shell"
    for p in sorted(base.glob("*/chrome-headless-shell-*/chrome-headless-shell")) if base.is_dir() else []:
        if p.is_file():
            return p
    return None


def fm_bin() -> Path | None:
    """The `fm` of sessions (deps.fm_wrapper: the server's Chromium, renders posted to the feed)."""
    from . import deps
    w = deps.commands_dir() / "fm"
    return w if w.is_file() and (deps.fm_dir() / "bin" / "fm.js").is_file() else None


def fm_status() -> dict:
    """{"commit", "node_ok", "doctor": `fm doctor` passed, "detail": its failing lines}"""
    from . import deps
    commit = deps.installed("frame-maxxing")["version"]
    v = deps.fm_node_version()
    out = {"commit": commit, "node": v, "node_ok": bool(v) and deps.vtuple(v)[:1] >= deps.FM_NODE, "doctor": False,
           "detail": ""}
    fm = fm_bin()
    if commit and fm and out["node_ok"]:
        try:
            r = subprocess.run([str(fm), "doctor"], capture_output=True, text=True, timeout=60)
            out["doctor"] = r.returncode == 0
            out["detail"] = "; ".join(ln[1:].strip() for ln in r.stdout.splitlines() if ln.startswith("✗"))[:300]
        except (OSError, subprocess.TimeoutExpired) as e:
            out["detail"] = f"fm doctor did not run: {e}"
    return out


def status() -> dict:
    node = _node()
    version = ""
    if node:
        try:
            version = subprocess.run([node, "--version"], capture_output=True, text=True, timeout=10).stdout.strip()
        except (OSError, subprocess.TimeoutExpired):
            version = ""
    ready = (tools_dir() / "node_modules" / "remotion").is_dir()
    from . import deps
    scrapling = deps.scrapling_python() is not None and deps.chromium_bin() is not None
    return {"node": version or None, "remotion": ready, "browser": str(browser() or "") or None,
            "scrapling": scrapling, "tools_dir": str(tools_dir()),
            "fm": fm_status()}


def is_remotion(project: Path) -> bool:
    """A Remotion project (`maxxing video new --remotion`, or one made before Frame Maxxing): its package.json
    depends on remotion (the word elsewhere, a description, is not enough), or it has the src/index.* entry of
    the template."""
    try:
        pkg = json.loads((project / "package.json").read_text(errors="replace"))
    except (OSError, ValueError):
        pkg = None
    for k in ("dependencies", "devDependencies"):
        deps = pkg.get(k) if isinstance(pkg, dict) else None
        if isinstance(deps, dict) and any(d == "remotion" or str(d).startswith("@remotion/") for d in deps):
            return True
    return any((project / e).is_file() for e in ("src/index.jsx", "src/index.tsx", "src/index.ts", "src/index.js"))


def new_fm_project(dest: Path) -> Path:
    fm = fm_bin()
    if fm is None:
        raise SystemExit("Frame Maxxing is not installed on this server: " + FM_HINT)
    if dest.exists() and not dest.is_dir():
        raise SystemExit(f"{dest} already exists and is a file, not a folder")
    if dest.exists() and any(dest.iterdir()):
        raise SystemExit(f"{dest} already exists and is not empty")
    r = subprocess.run([str(fm), "new", str(dest)], capture_output=True, text=True, timeout=120)
    if r.returncode != 0:
        raise SystemExit(f"Cannot create the project in {dest}: {(r.stderr or r.stdout).strip()[-300:]}")
    return dest


def new_project(dest: Path) -> Path:
    if not (tools_dir() / "node_modules").is_dir():
        raise SystemExit("Remotion is not prepared on this server: " + HINT.format(code=config.CODE))
    if dest.exists() and not dest.is_dir():
        raise SystemExit(f"{dest} already exists and is a file, not a folder")
    if dest.exists() and any(dest.iterdir()):
        raise SystemExit(f"{dest} already exists and is not empty")
    try:
        dest.mkdir(parents=True, exist_ok=True)
        for item in template_dir().iterdir():
            if item.name in ("node_modules", "package-lock.json", "out"):
                continue
            (shutil.copytree if item.is_dir() else shutil.copy2)(item, dest / item.name)
        (dest / "public").mkdir(exist_ok=True)
        (dest / "node_modules").symlink_to(tools_dir() / "node_modules", target_is_directory=True)
        (dest / ".gitignore").write_text("node_modules\nout\n")
    except OSError as e:
        raise SystemExit(f"Cannot create the project in {dest}: {e.strerror or e}") from None
    return dest


def pdf(src: str, out: Path) -> None:
    b = browser()
    if b is None:
        raise SystemExit("No headless browser on this server: " + HINT.format(code=config.CODE))
    try:
        out.parent.mkdir(parents=True, exist_ok=True)
    except OSError as e:
        raise SystemExit(f"PDF failed: cannot create {out.parent}: {e.strerror or e}") from None
    url = src if src.startswith(("http://", "https://")) else Path(src).expanduser().resolve().as_uri()
    node = _node()
    if node is None:
        raise SystemExit("Node.js is not installed: " + HINT.format(code=config.CODE))
    script = Path(__file__).resolve().parent / "assets" / "print_pdf.mjs"
    try:
        r = subprocess.run([node, str(script), str(b), url, str(out.resolve())], capture_output=True, text=True,
                           timeout=180)
    except subprocess.TimeoutExpired:
        # a page that never finishes loading: same clean exit as the other failures, not a traceback
        raise SystemExit("PDF failed: the page did not print within 180 s") from None
    if r.returncode != 0 or not out.exists():
        raise SystemExit("PDF failed: " + (r.stderr or r.stdout).strip()[-400:])


def render_cmd(entry: str, comp: str, out: str) -> list[str]:
    from .sessions.spawn import base_env
    npx = shutil.which("npx", path=base_env()["PATH"]) or "npx"     # the server's Node, even an isolated one
    return [npx, "remotion", "render", entry, comp, out]


def render(project: Path, comp: str = "Intro", out: str | None = None) -> int:
    """Render a video project through `maxxing heavy`: a render takes every core for minutes, it goes after the UI
    and the sessions (CPU priorities) and is never slowed while the processor has room. Frame Maxxing (index.html):
    `fm render` (a new numbered file in out/, posted to the feed); Remotion: `npx remotion render`."""
    from . import cmd_heavy
    if not is_remotion(project) and (project / "index.html").is_file():
        fm = fm_bin()
        if fm is None:
            raise SystemExit("Frame Maxxing is not installed on this server: " + FM_HINT)
        return cmd_heavy.run([str(fm), "render", ".", *(["--out", out] if out else [])], cwd=project)
    out = out or "out/video.mp4"
    entry = next((e for e in ("src/index.jsx", "src/index.tsx", "src/index.ts", "src/index.js")
                  if (project / e).is_file()), None)
    if entry is None:
        raise SystemExit(f"{project} is not a video project (no index.html, no src/index.jsx): "
                         "`maxxing video new DIR` makes one")
    return cmd_heavy.run(render_cmd(entry, comp, out), cwd=project)


def render_on_device(project: Path, comp: str, out: str, device: str) -> int | None:
    """Render on one of the person's computers (Devices, Compute function): the server bundles, the computer renders.
    None: no such device right now (`auto`: the caller renders here)."""
    import json
    import urllib.error
    import urllib.request
    from .devices import render as dr
    url = f"http://{config.local_host()}:{config.local_port()}/api/devices/render"
    body = json.dumps({"device": device, "project": str(project.resolve()), "comp": comp, "out": out}).encode()
    req = urllib.request.Request(url, data=body, method="POST", headers={
        "Content-Type": "application/json", "X-Maxxing-Local": dr.local_token()})
    try:
        with urllib.request.urlopen(req, timeout=dr.RENDER_TIMEOUT_S + 600) as r:   # noqa: S310 - this server
            for raw in r:
                line = raw.decode(errors="replace").rstrip("\n")
                if line.startswith("done "):
                    print(f"Rendered on the device: {line[5:]}")
                    return 0
                if line.startswith("error "):
                    if device == "auto" and line.startswith(f"error {dr.NO_DEVICE}"):
                        return None
                    print(f"Render on a device failed: {line[6:]}")
                    return 1
                print(f"  {line}", flush=True)
    except urllib.error.HTTPError as e:                   # the server refused: say it (never a silent fallback)
        print(f"Render on a device failed: the server answered {e.code}")
        return 1
    except OSError as e:
        if device == "auto":                              # the server is not running: render here
            return None
        print(f"Render on a device failed: the server of Harness Maxxing did not answer ({e})")
        return 1
    return 1


def rendered() -> int:
    """fm's FM_ON_RENDER (deps.fm_wrapper): post the finished film to the feed, a link to it in Files. The values come
    from the environment fm sets, never from a command line."""
    f = os.environ.get("FM_FILE", "")
    if not f:
        print("FM_FILE is not set: fm runs this after a render (FM_ON_RENDER)", file=sys.stderr)
        return 2
    import argparse
    from . import cmd_feed
    return cmd_feed._run(argparse.Namespace(
        feed_cmd="post", title=f"Video rendered: {Path(f).name}", body=os.environ.get("FM_SUMMARY", ""), level="info",
        source="video", url="/files?path=" + quote(f, safe=""), dedupe=None, group=None, quiet=False, json=False))


def _configure_video(p) -> None:
    sub = p.add_subparsers(dest="video_cmd", required=True)
    n = sub.add_parser("new", help="create a video project: Remotion (default), or Frame Maxxing with --fm")
    n.add_argument("dir", help="folder to create, e.g. projects/acme/topics/blog/videos/launch")
    n.add_argument("--fm", action="store_true", help="a Frame Maxxing project (`fm new`) instead of Remotion")
    n.add_argument("--remotion", action="store_true", help=argparse.SUPPRESS)   # Remotion is the default now: kept for old scripts
    sub.add_parser("status", help="Node.js / Frame Maxxing / Remotion / headless browser on this server")
    sub.add_parser("rendered", help="post the render fm just finished to the feed (fm's FM_ON_RENDER)")
    r = sub.add_parser("render", help="render a video project with the background priority (`maxxing heavy`)")
    r.add_argument("dir", nargs="?", default=".", help="the video project (default: the current folder)")
    r.add_argument("--id", default="Intro", help="Remotion: the composition to render (default: Intro)")
    r.add_argument("--out", help="the file to write (default: a new numbered file in out/ for Frame Maxxing, "
                                 "out/video.mp4 for Remotion)")
    r.add_argument("--device", default="auto",
                   help="render on one of your computers (Devices, Compute function on): its name, `auto` (default: "
                        "one that is online with Compute on, else this server) or `server`")


def _video(a) -> int:
    if a.video_cmd == "status":
        st = status()
        fm = st["fm"]
        print(f"node     : {st['node'] or 'not installed'}")
        print(f"fm       : {fm_line(fm)}")
        print(f"remotion : {'ready' if st['remotion'] else 'not prepared'} ({st['tools_dir']})")
        print(f"browser  : {st['browser'] or 'not downloaded'}")
        print(f"scrapling: {'ready' if st['scrapling'] else 'not installed'} (web scraping)")
        if not fm["doctor"]:
            print(HINT)
        return 0 if fm["doctor"] else 1
    if a.video_cmd == "rendered":
        return rendered()
    if a.video_cmd == "render":
        project = Path(a.dir).expanduser()
        if a.device != "server" and is_remotion(project):
            from . import devices
            if devices.feature_on():
                done = render_on_device(project, a.id, a.out or "out/video.mp4", a.device)
                if done == 0 or (done is not None and a.device != "auto"):
                    return done
                if done is not None:
                    print("Rendering on this server instead.")
            elif a.device != "auto":
                print("Devices are off (Settings -> Features): rendering on this server")
        return render(project, a.id, a.out)
    if a.fm and not a.remotion:
        d = new_fm_project(Path(a.dir).expanduser())
        q = shlex.quote(str(d))
        print(f"Video project ready: {d} (Frame Maxxing: edit index.html, skill frame-maxxing)")
        print(f"  fm check {q} && fm still {q} --at 0,2   # check the film, key frames as PNG")
        print(f"  maxxing video render {q}              # out/ (after the UI and the sessions when the CPU is full)")
        return 0
    d = new_project(Path(a.dir).expanduser())
    print(f"Video project ready: {d}")
    print(f"  cd {d} && npm run still     # check one frame (out/still.png)")
    print(f"  maxxing video render {d}    # out/video.mp4 (after the UI and the sessions when the CPU is full)")
    return 0


def fm_line(fm: dict) -> str:
    if not fm.get("commit"):
        return "not installed (" + FM_HINT + ")"
    if not fm.get("node_ok"):
        return f"{fm['commit'][:9]}, needs Node.js 22 or later (found {fm.get('node') or 'none'})"
    return f"{fm['commit'][:9]}, " + ("fm doctor ok" if fm["doctor"] else f"fm doctor failed: {fm['detail'] or '?'}")


def _configure_pdf(p) -> None:
    p.add_argument("src", help="an HTML file (or an http(s) URL)")
    p.add_argument("out", help="the PDF to write")


def _pdf(a) -> int:
    if not a.src.startswith(("http://", "https://")) and not Path(a.src).expanduser().is_file():
        raise SystemExit(f"No such file: {a.src}")
    pdf(a.src, Path(a.out).expanduser())
    print(f"PDF written: {a.out}")
    return 0


cli.register("video", "Videos with Frame Maxxing, or Remotion (new, render, status)", _configure_video, _video)
cli.register("pdf", "Print an HTML page to PDF with the headless browser", _configure_pdf, _pdf)
