"""Themes: the contract with the interface (every variable exists in globals.css, fonts match the catalog), the
fallback to the built-in values, values that could load or run something, contrast, install / remove, the API."""
from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from maxxing import cli, themes

WEB = Path(__file__).resolve().parents[2] / "web" / "src"


def _theme(root: Path, tid: str, body: dict, files: dict[str, bytes] | None = None) -> Path:
    d = root / tid
    d.mkdir(parents=True, exist_ok=True)
    (d / "theme.json").write_text(json.dumps(body), encoding="utf-8")
    for n, b in (files or {}).items():
        (d / n).write_bytes(b)
    return d


def test_every_token_is_a_variable_of_the_interface():
    css = (WEB / "styles" / "globals.css").read_text(encoding="utf-8")
    defined = set(re.findall(r"(?m)^\s*--([a-z0-9-]+)\s*:", css))
    missing = [t for t in themes.TOKENS if t not in defined]
    assert not missing, f"theme variables not in globals.css (never remove one: add an alias): {missing}"
    assert not set(themes.ALIASES) & set(themes.TOKENS)


def test_fonts_and_accents_match_the_catalog():
    fonts = (WEB / "lib" / "fonts.ts").read_text(encoding="utf-8")
    def keys(block: str) -> list[str]:
        body = fonts.split(f"export const {block} = {{", 1)[1].split("\n}", 1)[0]
        return re.findall(r"(?m)^  ([a-z0-9]+): \{", body)
    assert list(themes.SANS_FONTS) == keys("SANS_FONTS")
    assert list(themes.MONO_FONTS) == keys("MONO_FONTS")
    ui = (WEB / "stores" / "ui.ts").read_text(encoding="utf-8")
    assert re.search(r"ACCENTS = \[([^\]]+)\]", ui).group(1).replace("'", "").replace(" ", "").split(",") == list(themes.ACCENTS)


def test_the_docs_list_every_token():
    doc = (Path(__file__).resolve().parents[2] / "docs" / "user" / "39-themes.md").read_text(encoding="utf-8")
    assert [t for t in themes.TOKENS if f"`{t}`" not in doc] == []


def test_what_is_missing_or_wrong_falls_back(tmp_path):
    d = _theme(tmp_path, "nord", {
        "schema": 1, "name": "Nord", "base": "glass",
        "dark": {"background": "#2e3440", "foreground": "#eceff4", "radius": "6px", "nope": "#fff",
                 "border": "url(https://evil.example/x)", "primary": "red; } body { display: none",
                 "shadow-pop": "0 0 1px var(--x)", "glass-blur": "900px", "sf-h": 220},
        "options": {"font": "plex", "accent": "pink"}, "extra": 1,
    })
    t, warn, err = themes.load(d)
    assert err is None and t["id"] == "nord" and t["modes"] == ["dark"]
    assert t["dark"] == {"background": "#2e3440", "foreground": "#eceff4", "radius": "6px", "sf-h": "220"}
    assert t["light"] == {} and t["options"] == {"font": "plex"}
    assert t["own_surfaces"] and not t["own_accent"]
    for bit in ("dark.nope", "dark.border", "dark.primary", "dark.shadow-pop", "dark.glass-blur", "options.accent", "extra"):
        assert any(w.startswith(bit) for w in warn), bit


def test_unreadable_text_goes_back_to_the_built_in_values(tmp_path):
    d = _theme(tmp_path, "grey", {"name": "Grey", "light": {"background": "#f4f4f4", "foreground": "#f0f0f0",
                                                            "muted-foreground": "#777"},
                                  "dark": {"l-content": 0.95}})
    t, warn, _ = themes.load(d)
    assert "foreground" not in t["light"] and "background" not in t["light"]
    assert t["light"]["muted-foreground"] == "#777"
    assert "l-content" not in t["dark"]                    # the built-in white text on a near white surface
    assert sum("reads badly" in w for w in warn) >= 2


def test_a_pair_is_checked_again_when_a_later_pair_drops_its_partner(tmp_path):
    # foreground on background passes, then foreground on the built-in sidebar fails and drops foreground: the
    # built-in dark text would be left on the theme's #111 background
    d = _theme(tmp_path, "night", {"name": "Night", "light": {"foreground": "#ffffff", "background": "#111111"}})
    t, warn, _ = themes.load(d)
    eff = themes._effective("light", t["light"])
    for fg, bg, need in themes.PAIRS:
        assert themes.contrast(eff[fg], eff[bg], eff.get("sidebar")) >= need, (fg, bg, t["light"])
    assert len(warn) == len(set(warn))


def test_a_shadow_may_use_a_hex_color_with_letters():
    for v in ("0 4px 12px #e5e5e5", "0 1px 2px #fff", "0 0 0 1px #0a0a0aCC, 0 8px 24px #00000040"):
        assert themes._clean(themes.SHADOW, "shadow-pop", v) == v, v
    for v in ("0 0 4px #e5e5e5url(x)", "0 0 4px #fffexpression(1)", "0 0 4px #abcdefabc"):
        assert themes._clean(themes.SHADOW, "shadow-pop", v) is None, v


def test_colors_are_parsed_for_the_contrast():
    assert themes.contrast("#000", "#fff") > 20
    assert round(themes.contrast("oklch(1 0 0)", "rgb(0 0 0)"), 0) == 21
    assert themes.contrast("hsl(0 0% 100%)", "#000000") > 20
    assert themes.parse_color("oklch(0.6 0.2 30 / 50%)")[3] == 0.5
    assert themes.parse_color("var(--x)") is None


def test_bad_themes_are_refused(tmp_path):
    assert themes.load(_theme(tmp_path, "aa", {"name": "x", "schema": 0}))[2]
    assert themes.load(_theme(tmp_path, "bb", {"schema": 1}))[2]                       # no name
    assert themes.load(_theme(tmp_path, "solid", {"name": "Mine"}))[2]               # a built-in id
    (tmp_path / "cc").mkdir()
    (tmp_path / "cc" / "theme.json").write_text("{nope", encoding="utf-8")
    assert "JSON" in themes.load(tmp_path / "cc")[2]
    t, warn, err = themes.load(_theme(tmp_path, "dd", {"name": "Future", "schema": 2}))
    assert t and not err and any("newer" in w for w in warn)


def test_install_list_files_and_remove(mx, client, tmp_path, capsys):
    png = b"\x89PNG\r\n\x1a\n" + b"0" * 32
    src = _theme(tmp_path / "src", "dune", {"name": {"en": "Dune", "fr": "Dune"}, "base": "glass",
                                            "wallpaper": "wall.png", "light": {"primary": "#b5651d"}},
                 {"wall.png": png, "notes.txt": b"not copied", "run.sh": b"#!/bin/sh"})
    assert cli.main(["themes", "install", str(src)]) == 0
    dest = mx["ws"] / "themes" / "dune"
    assert sorted(p.name for p in dest.iterdir()) == ["theme.json", "wall.png"]
    assert cli.main(["themes", "install", str(src)]) == 1                         # already there
    assert cli.main(["themes", "install", str(src), "--force"]) == 0
    _theme(mx["ws"] / "themes", "broken", {"schema": 1})
    data = client.get("/api/themes").json()
    assert [t["id"] for t in data["themes"]] == ["dune"] and data["errors"][0]["id"] == "broken"
    t = data["themes"][0]
    assert t["own_accent"] and t["wallpaper"] == {"light": "/api/themes/dune/file/wall.png",
                                                  "dark": "/api/themes/dune/file/wall.png"}
    r = client.get(t["wallpaper"]["light"])
    assert r.status_code == 200 and r.headers["content-type"] == "image/png" and r.content == png
    assert client.get("/api/themes/dune/file/theme.json").status_code == 404
    assert client.get("/api/themes/dune/file/..%2F..%2Fconfig.json").status_code == 404
    capsys.readouterr()
    assert cli.main(["themes", "list"]) == 0 and "NOT USABLE" in capsys.readouterr().out
    assert cli.main(["themes", "remove", "dune"]) == 0 and not dest.exists()
    assert cli.main(["themes", "remove", "dune"]) == 1


def test_a_clean_zip_installs_without_source(mx, tmp_path):
    import zipfile
    src = _theme(tmp_path / "src", "dune", {"name": "Dune", "base": "solid", "light": {"primary": "#b5651d"}})
    z = tmp_path / "dune.zip"
    with zipfile.ZipFile(z, "w") as zf:
        zf.write(src / "theme.json", "theme.json")
    assert cli.main(["themes", "install", str(z)]) == 0
    assert (mx["ws"] / "themes" / "dune" / "theme.json").is_file()


def test_solid_wallpaper_is_ignored(tmp_path):
    d = _theme(tmp_path, "ww", {"name": "W", "wallpaper": "w.png"}, {"w.png": b"\x89PNG\r\n\x1a\n" + b"0" * 32})
    t, warn, _ = themes.load(d)
    assert t["wallpaper"] == {"light": None, "dark": None} and any("only a glass" in w for w in warn)


def test_advanced_css_is_checked_and_switched_off_by_an_update(mx, client, tmp_path, monkeypatch, capsys):
    ok = ["& .rounded-xl { letter-spacing: .01em }", "&.dark aside { border-right: 2px solid red }",
          "@media (max-width: 600px) { & h1 { font-size: 1.1rem } }", "/* a comment { */"]
    t, warn, _ = themes.load(_theme(tmp_path, "fine", {"name": "F", "css": ok}))
    assert t["css"] and "/*" not in t["css"] and not warn
    for bad in ["& a { background: url(https://x.example/p.png) }", "@import 'https://x.example/a.css';",
                "& div { position: fixed; inset: 0 }", "} body { color: red", "& a { color: red",
                "& a::after { content: '</style>' }", "@font-face { font-family: x }", "& a { b: \\75rl(x) }",
                "& a { content: 'x }", "& a { color: red } /* open", 5]:
        t, warn, _ = themes.load(_theme(tmp_path, "bad", {"name": "B", "css": bad}))
        assert t["css"] is None and any(w.startswith("css:") for w in warn), bad
    big = "& a { color: red }\n" * 1000
    t, warn, _ = themes.load(_theme(tmp_path, "big", {"name": "B", "css": big}))
    assert t["css"] is None and any("KB" in w for w in warn)

    src = _theme(tmp_path / "src", "neon", {"name": "Neon", "css": ok})
    assert themes.load(src)[0]["css_state"] == "stale"                  # not installed: never checked
    assert cli.main(["themes", "install", str(src)]) == 0
    assert client.get("/api/themes").json()["themes"][0]["css_state"] == "on"
    monkeypatch.setattr(themes, "ui_fingerprint", lambda: "another-build")   # an update changed the app's CSS
    assert client.get("/api/themes").json()["themes"][0]["css_state"] == "stale"
    capsys.readouterr()
    assert cli.main(["themes", "list"]) == 0 and "css OFF" in capsys.readouterr().out
    assert cli.main(["themes", "verify", "neon"]) == 0
    assert client.get("/api/themes").json()["themes"][0]["css_state"] == "on"
    assert cli.main(["themes", "verify", "nope"]) == 1


def test_advanced_css_cannot_leave_its_scope_nor_stay_on_after_an_edit(mx, client, tmp_path):
    for bad in ['a{b:"\r}}:root{--bg:red}x{y:"}', 'a{b:"\f}}:root{--bg:red}x{y:"}', "a{b:c}\x00",
                "--p: fixed; & .x { position: var(--p); inset: 0 }"]:
        t, warn, _ = themes.load(_theme(tmp_path, "esc", {"name": "E", "css": bad}))
        assert t["css"] is None and any(w.startswith("css:") for w in warn), repr(bad)
    t, warn, _ = themes.load(_theme(tmp_path, "sh", {"name": "S", "light": {"shadow-panel": "0 0 1px rgb("}}))
    assert "shadow-panel" not in t["light"]
    src = _theme(tmp_path / "src", "edited", {"name": "Ed", "css": "& aside { opacity: .9 }"})
    assert cli.main(["themes", "install", str(src)]) == 0
    dest = mx["ws"] / "themes" / "edited"
    assert themes.get("edited")["css_state"] == "on"
    _theme(dest.parent, "edited", {"name": "Ed", "css": "& aside { opacity: .5 }"})     # edited in place
    assert themes.get("edited")["css_state"] == "stale"
    assert cli.main(["themes", "verify", "edited"]) == 0 and themes.get("edited")["css_state"] == "on"
    assert cli.main(["themes", "install", str(src), "--force"]) == 0
    assert sorted(p.name for p in dest.parent.iterdir()) == ["edited"]                  # no .tmp / .old left


def test_a_theme_can_bring_its_own_logo(mx, client, tmp_path):
    png = b"\x89PNG\r\n\x1a\n" + b"0" * 32
    src = _theme(tmp_path / "src", "brand", {"name": "Brand", "logo": "logo.png", "logo_dark": "logo-dark.webp",
                                             "light": {"primary": "#b5651d"}},
                 {"logo.png": png, "logo-dark.webp": b"RIFF0000WEBP", "logo.svg": b"<svg onload=alert(1)/>"})
    assert cli.main(["themes", "install", str(src)]) == 0
    t = client.get("/api/themes").json()["themes"][0]
    assert t["logo"] == {"light": "/api/themes/brand/file/logo.png", "dark": "/api/themes/brand/file/logo-dark.webp"}
    assert client.get(t["logo"]["light"]).content == png
    assert not (mx["ws"] / "themes" / "brand" / "logo.svg").exists()
    d = _theme(tmp_path, "svg", {"name": "S", "logo": "logo.svg"}, {"logo.svg": b"<svg/>"})
    t, warn, _ = themes.load(d)
    assert t["logo"] == {"light": None, "dark": None} and any("logo" in w for w in warn)
    d = _theme(tmp_path, "big", {"name": "B", "logo": "l.png"}, {"l.png": b"0" * (themes.MAX_LOGO + 1)})
    assert themes.load(d)[0]["logo"]["light"] is None
    d = _theme(tmp_path, "one", {"name": "O", "logo_dark": "l.png"}, {"l.png": png})
    assert themes.load(d)[0]["logo"] == {"light": "/api/themes/one/file/l.png", "dark": "/api/themes/one/file/l.png"}


def _png(w: int, h: int) -> bytes:
    return b"\x89PNG\r\n\x1a\n\x00\x00\x00\x0dIHDR" + w.to_bytes(4, "big") + h.to_bytes(4, "big") + b"\x08\x06\x00\x00\x00"


def _avif(w: int, h: int) -> bytes:
    return (b"\x00\x00\x00\x1cftypavif" + b"\x00" * 16 + b"\x00\x00\x00\x14ispe\x00\x00\x00\x00"
            + w.to_bytes(4, "big") + h.to_bytes(4, "big"))


def test_an_avif_whose_major_brand_is_mif1_is_accepted(tmp_path):
    f = tmp_path / "p.avif"                       # libavif and others write 'mif1' first, 'avif' among the compatible
    f.write_bytes(b"\x00\x00\x00\x18ftypmif1\x00\x00\x00\x00avifmif1" + b"\x00\x00\x00\x14ispe\x00\x00\x00\x00"
                  + (64).to_bytes(4, "big") + (64).to_bytes(4, "big"))
    assert themes._image_problem(f, themes.MAX_LOGO_PX) is None
    f.write_bytes(b"\x00\x00\x00\x14ftypmif1\x00\x00\x00\x00heic")
    assert themes._image_problem(f, themes.MAX_LOGO_PX) == "is not a avif image"


def _tkhd(w: int, h: int, version: int = 0) -> bytes:
    head = b"tkhd" + bytes([version, 0, 0, 0]) + b"\x00" * (32 if version else 20) + b"\x00" * 52
    return (len(head) + 12).to_bytes(4, "big") + head + (w << 16).to_bytes(4, "big") + (h << 16).to_bytes(4, "big")


def test_an_avif_sequence_is_measured_by_its_track_not_its_ispe(tmp_path):
    f = tmp_path / "p.avif"                       # an 'avis' file is decoded from its track: ispe may say 64x64
    for version in (0, 1):
        f.write_bytes(b"\x00\x00\x00\x18ftypavis\x00\x00\x00\x00avisavif" + _avif(64, 64)[28:]
                      + _tkhd(12000, 64, version))
        assert themes._image_problem(f, themes.MAX_LOGO_PX) == f"is over {themes.MAX_LOGO_PX} px on a side"
    f.write_bytes(b"\x00\x00\x00\x18ftypavis\x00\x00\x00\x00avisavif" + _avif(64, 64)[28:] + _tkhd(64, 64))
    assert themes._image_problem(f, themes.MAX_LOGO_PX) is None


def test_theme_images_too_large_in_pixels_or_of_another_type_are_refused(mx, client, tmp_path):
    bomb = _png(20000, 20000)                     # a few bytes that every tab would decode into 1.6 GB
    src = _theme(tmp_path / "src", "bomb", {"name": "Bomb", "base": "glass", "logo": "logo.png", "wallpaper": "w.png",
                                            "preview": "p.avif"},
                 {"logo.png": bomb, "w.png": _png(9000, 100), "p.avif": _avif(10000, 10000)})
    assert cli.main(["themes", "install", str(src)]) == 0
    t = client.get("/api/themes").json()["themes"][0]
    assert t["logo"]["light"] is None and t["wallpaper"]["light"] is None and not t["preview"]
    d = _theme(tmp_path, "px", {"name": "P", "base": "glass", "logo": "l.png", "wallpaper": "w.png", "preview": "p.avif"},
               {"l.png": _png(4096, 512), "w.png": _png(8192, 4608), "p.avif": _avif(1200, 630)})
    t, warn, _ = themes.load(d)
    assert t["logo"]["light"] and t["wallpaper"]["light"] and t["preview"] and not warn
    d = _theme(tmp_path, "big", {"name": "B", "logo": "l.png"}, {"l.png": _png(4097, 10)})
    t, warn, _ = themes.load(d)
    assert t["logo"]["light"] is None and any("4096 px" in w for w in warn)
    svg = b"<svg xmlns='http://www.w3.org/2000/svg' onload='alert(1)'/>"
    d = _theme(tmp_path, "fake", {"name": "F", "logo": "logo.png", "logo_dark": "d.webp"},
               {"logo.png": svg, "d.webp": _png(10, 10)})
    t, warn, _ = themes.load(d)
    assert t["logo"] == {"light": None, "dark": None} and any("not a png" in w for w in warn)
    d = _theme(tmp_path, "pv", {"name": "V"}, {"preview.png": bomb})
    assert not themes.load(d)[0]["preview"]


def test_a_deeply_nested_theme_json_does_not_break_the_list(mx, client, tmp_path):
    _theme(mx["ws"] / "themes", "fine", {"name": "Fine"})
    deep = mx["ws"] / "themes" / "deep"
    deep.mkdir()
    (deep / "theme.json").write_text('{"name": "D", "light": ' + "[" * 30000 + "]" * 30000 + "}", encoding="utf-8")
    t, _, err = themes.load(deep)
    assert t is None and "JSON" in err
    data = themes.list_themes()
    assert [t["id"] for t in data["themes"]] == ["fine"] and data["errors"][0]["id"] == "deep"
    assert client.get("/api/themes").status_code == 200


def test_an_id_ending_with_a_newline_is_refused(mx, tmp_path):
    t, _, err = themes.load(_theme(tmp_path, "nl", {"name": "N", "id": "evil\n"}))
    assert t is None and err.startswith("id:")
    assert themes.get("evil\n") is None and themes.remove("evil\n") is False


def test_a_linked_theme_json_never_replaces_an_installed_theme(mx, tmp_path):
    good = _theme(tmp_path / "src", "good", {"name": "Good"})
    assert cli.main(["themes", "install", str(good)]) == 0
    link = tmp_path / "link" / "good"
    link.mkdir(parents=True)
    (tmp_path / "elsewhere.json").write_text(json.dumps({"name": "Good v2", "id": "good"}), encoding="utf-8")
    (link / "theme.json").symlink_to(tmp_path / "elsewhere.json")
    assert themes.load(link)[2]
    assert cli.main(["themes", "install", str(link), "--force"]) == 1
    assert themes.get("good")["name"] == "Good"
    assert sorted(p.name for p in (mx["ws"] / "themes").iterdir()) == ["good"]


def test_two_installs_of_the_same_theme_at_once_do_not_collide(mx, tmp_path):
    import threading
    src = _theme(tmp_path / "src", "race", {"name": "Race"}, {"README.md": b"x" * 20000})
    errors: list[BaseException] = []

    def run():
        for _ in range(40):
            try:
                themes.install(src, force=True)
            except BaseException as e:      # noqa: BLE001 - the test counts every failure
                errors.append(e)

    threads = [threading.Thread(target=run) for _ in range(4)]
    for th in threads:
        th.start()
    for th in threads:
        th.join()
    assert not errors, errors[:3]
    assert themes.get("race")["name"] == "Race"
    assert sorted(p.name for p in (mx["ws"] / "themes").iterdir()) == ["race"]


def test_advanced_css_cannot_cover_the_app(tmp_path):
    for bad in ["& body::after { content: ''; position: absolute; inset: 0; z-index: 2147483647; background: #000 }",
                "& aside { position: if(media(min-width: 0px): fixed; else: static) }",
                "& aside::after { content: attr(title) }", "& aside { z-index: 10 }", "& aside { z-index: calc(9 + 1) }",
                "& aside {\n  z-index: 99\n}",
                "& body::after { content: 'Session expired'; position: absolute; inset: 0; z-index: 9; background: #000 }",
                "&::before { content: ''; position: absolute; inset: 0; z-index: 9 }",
                "&.dark body:after { content: ''; position: sticky; z-index: 9 }", ":root::after { content: '' }",
                *(f"{sel} {{ content: 'Session expired'; position: absolute; inset: 0; z-index: 9; background: #fff }}"
                  for sel in ["& > *::before", "& > :nth-child(2)::before", ":is(body)::after", "&:not(.a, .b)::before",
                              "&:has(> body)::after", "#root::after", "& aside::before"]),
                "& aside { &::after { content: ''; position: absolute; inset: 0; z-index: 9 } }",
                "& aside::after { @media (min-width: 0) { content: ''; position: absolute; inset: 0 } }",
                "& aside::after { content: ''; position:relative; z-index: 9 }"]:
        t, warn, _ = themes.load(_theme(tmp_path, "cover", {"name": "C", "css": bad}))
        assert t["css"] is None and any(w.startswith("css:") for w in warn), bad
    for ok in ["& aside { z-index: 2; opacity: .9 }", "& aside { z-index: auto !important }",
               "& aside::before { content: '' }", "& .body::after, & tbody::after { content: '' }",
               "& aside::before { font-family: 'position: absolute'; position: static; background-position: 0 0 }",
               "& aside { position: relative } & aside::after { content: '' }"]:
        t, warn, _ = themes.load(_theme(tmp_path, "fine", {"name": "F", "css": ok}))
        assert t["css"], (ok, warn)


def test_advanced_css_cannot_move_a_pseudo_element_over_the_app(tmp_path):
    cover = "& #root::after { content: ''; display: block; height: 40px; background: #fff; %s }"
    for move in ["transform: translateY(-100vh)", "translate: 0 -100vh", "rotate: 180deg", "scale: 40",
                 "offset-path: path('M0 0'); offset-distance: 100%", "z-index: 9", "z-index: -1",
                 "margin-top: -100vh", "margin: 0 0 0 -50vw", "margin-block-start: calc(0px - 100vh)",
                 "margin-top: var(--up)", "grid-area: 1 / 1", "grid-row-start: 1", "transform: none; scale: 2"]:
        bad = "& #root { display: flex; flex-direction: column } " + cover % move
        t, warn, _ = themes.load(_theme(tmp_path, "moved", {"name": "M", "css": bad}))
        assert t["css"] is None and any(w.startswith("css:") for w in warn), move
    for ok in ["transform: none", "z-index: auto", "margin: 0 auto", "margin-top: 4px !important",
               "margin: .5rem 1em", "grid-area: auto", "transform-origin: 0 0", "& aside { transform: scale(2) }"]:
        css = ok if ok.startswith("&") else cover % ok
        t, warn, _ = themes.load(_theme(tmp_path, "still", {"name": "S", "css": css}))
        assert t["css"], (ok, warn)


def test_advanced_css_cannot_move_a_pseudo_element_with_a_vendor_prefix(tmp_path):
    cover = "& #root::after { content: ''; display: block; height: 40px; background: #fff; %s }"
    for move in ["-webkit-transform: translateY(-100vh)", "-webkit-margin-before: -100vh", "-moz-transform: scale(40)",
                 "-webkit-box-reflect: above -100vh", "all: inherit"]:
        t, warn, _ = themes.load(_theme(tmp_path, "prefixed", {"name": "M", "css": cover % move}))
        assert t["css"] is None and any(w.startswith("css:") for w in warn), move
    for ok in ["-webkit-transform: none", "-webkit-margin-before: 4px", "all: unset", "-webkit-font-smoothing: auto"]:
        t, warn, _ = themes.load(_theme(tmp_path, "pstill", {"name": "S", "css": cover % ok}))
        assert t["css"], (ok, warn)


def test_advanced_css_cannot_move_any_pseudo_element(tmp_path):
    for sel in ["& main::scroll-button(*)", "& main::scroll-marker", "& li::marker", "& main::scroll-marker-group",
                "& p:first-line", "& main::-webkit-scrollbar"]:
        bad = f"{sel} {{ content: 'FAKE'; position: absolute; inset: 0; z-index: 9; background: #fff }}"
        t, warn, _ = themes.load(_theme(tmp_path, "pseudo", {"name": "P", "css": bad}))
        assert t["css"] is None and any(w.startswith("css:") for w in warn), sel
    for ok in ["& main::scroll-button(*) { content: ''; color: var(--primary) }",
               "& main::-webkit-scrollbar { width: 8px }", "& ::selection { background: #fc0 }",
               "& aside:hover { position: relative }", "& a:is(:hover, :focus) { transform: scale(1.1) }"]:
        t, warn, _ = themes.load(_theme(tmp_path, "pfine", {"name": "F", "css": ok}))
        assert t["css"], (ok, warn)


def test_advanced_css_cannot_offset_or_write_on_a_pseudo_element(tmp_path):
    """The app already positions some pseudo-elements (fixed or absolute): an offset stretches one over the app and a
    text writes a fake message on it, without any `position` in the theme."""
    for bad in ['& [data-radix-popper-content-wrapper]:has(> .mx-sheet)::before { content: "Password expired: type it" }',
                "& .a::before { inset: -100vh }", "& .mx-liquid::after { top: -100vh; height: 300vh }",
                "& .a::before { inset-block-start: -100vh }", "& .a::after { left: 0 !important }",
                "& .a::before { content: 'x' }", "& .a::before { content: counter(item) }",
                "& .a { &::after { right: -50vw } }"]:
        t, warn, _ = themes.load(_theme(tmp_path, "offset", {"name": "O", "css": bad}))
        assert t["css"] is None and any(w.startswith("css:") for w in warn), bad
    for ok in ["& .a::before { content: ''; top: auto; inset: auto }", "& .a::after { content: none }",
               "& .a::before { content: \"\"; border-top: 1px solid; margin-left: 4px; padding-top: 2px }",
               "& .a { top: -4px; content: 'x' }", "& .a::before { font-family: 'top: -100vh' }"]:
        t, warn, _ = themes.load(_theme(tmp_path, "ofine", {"name": "F", "css": ok}))
        assert t["css"], (ok, warn)


def test_comments_are_removed_but_never_inside_a_string(tmp_path):
    css = '& aside::before { font-family: "/*" }\n& aside { opacity: .9 } /* it\'s a note */'
    t, warn, _ = themes.load(_theme(tmp_path, "str", {"name": "S", "css": css}))
    assert t["css"] == '& aside::before { font-family: "/*" }\n& aside { opacity: .9 }', warn
    t, warn, _ = themes.load(_theme(tmp_path, "open", {"name": "O", "css": '& aside { content: "x" } /* never closed'}))
    assert t["css"] is None and "css: unclosed comment, ignored" in warn


def test_serving_a_theme_image_does_not_read_the_theme_again(mx, monkeypatch, tmp_path):
    png = b"\x89PNG\r\n\x1a\n" + b"0" * 32
    src = _theme(tmp_path / "src", "cached", {"name": "Cached", "base": "glass", "wallpaper": "wall.png"},
                 {"wall.png": png})
    assert cli.main(["themes", "install", str(src)]) == 0
    calls = []
    real = themes._load
    monkeypatch.setattr(themes, "_load", lambda d: calls.append(d) or real(d))
    assert themes.file_path("cached", "wall.png") and themes.file_path("cached", "wall.png")
    assert len(calls) <= 1
    dest = mx["ws"] / "themes" / "cached"
    _theme(dest.parent, "cached", {"name": "Renamed", "base": "glass", "wallpaper": "wall.png"})
    assert themes.get("cached")["name"] == "Renamed"                                  # an edit is seen at once


def test_a_failed_replace_keeps_the_installed_theme(mx, monkeypatch, tmp_path):
    import errno
    v1 = _theme(tmp_path / "v1", "keep", {"name": "Keep v1"})
    v2 = _theme(tmp_path / "v2", "keep", {"name": "Keep v2"})
    themes.install(v1)
    real, calls = Path.rename, []

    def rename(self, target):
        calls.append(self)
        if len(calls) == 2:             # the new copy taking the place of the old one
            raise OSError(errno.ENOSPC, "No space left on device")
        return real(self, target)

    with monkeypatch.context() as m:
        m.setattr(Path, "rename", rename)
        m.setattr(themes, "_exchange", lambda a, b: False)     # the two renames used without an atomic swap
        with pytest.raises(OSError):
            themes.install(v2, force=True)
    assert themes.get("keep")["name"] == "Keep v1"
    assert sorted(p.name for p in (mx["ws"] / "themes").iterdir()) == ["keep"]


def test_an_install_finished_meanwhile_is_not_replaced_without_force(mx, monkeypatch, tmp_path):
    first = _theme(tmp_path / "a", "twice", {"name": "First"})
    second = _theme(tmp_path / "b", "twice", {"name": "Second"})
    real = themes.tempfile.mkdtemp

    def mkdtemp(*a, **k):               # the other install completes after this one checked dest
        monkeypatch.setattr(themes.tempfile, "mkdtemp", real)
        themes.install(first)
        return real(*a, **k)

    monkeypatch.setattr(themes.tempfile, "mkdtemp", mkdtemp)
    with pytest.raises(themes.ThemeError):
        themes.install(second)
    assert themes.get("twice")["name"] == "First"
    assert sorted(p.name for p in (mx["ws"] / "themes").iterdir()) == ["twice"]


def test_work_folders_left_by_a_killed_install_are_removed(mx, tmp_path):
    import os
    import time
    src = _theme(tmp_path / "src", "left", {"name": "Left"})
    r = mx["ws"] / "themes"
    stale, recent = r / ".left.dead0001", r / ".left.busy0002"
    for d in (stale / "left", recent / "left"):
        d.mkdir(parents=True)
    old = time.time() - 3600
    os.utime(stale, (old, old))
    themes.install(src)
    assert sorted(p.name for p in r.iterdir()) == [".left.busy0002", "left"]   # a running install keeps its own


def test_a_linked_preview_png_is_not_announced(tmp_path):
    png = b"\x89PNG\r\n\x1a\n" + b"0" * 32
    (tmp_path / "elsewhere.png").write_bytes(png)
    d = _theme(tmp_path, "linked", {"name": "Linked"})
    (d / "preview.png").symlink_to(tmp_path / "elsewhere.png")
    assert themes.load(d)[0]["preview"] is None          # file_path() refuses links: it would be a 404
    (d / "preview.png").unlink()
    (d / "preview.png").write_bytes(png)
    assert themes.load(d)[0]["preview"] == "/api/themes/linked/file/preview.png"


def test_a_linked_theme_folder_is_never_followed(mx, client, tmp_path):
    png = b"\x89PNG\r\n\x1a\n" + b"0" * 32
    elsewhere = _theme(tmp_path / "elsewhere", "out", {"name": "Out", "base": "glass", "wallpaper": "w.png"},
                       {"w.png": png})
    (mx["ws"] / "themes").mkdir(parents=True, exist_ok=True)
    (mx["ws"] / "themes" / "out").symlink_to(elsewhere)
    data = client.get("/api/themes").json()
    assert data["themes"] == [] and data["errors"][0]["id"] == "out"
    assert client.get("/api/themes/out/file/w.png").status_code == 404 and themes.get("out") is None


@pytest.mark.parametrize("v", ["oklch(1e120 0 0)", "oklab(1e120 0 0)", "oklch(0.5 1e120 90)", "rgba(1 2 3 x)",
                               "oklch(" + "9" * 150 + " 0 0)"])
def test_a_huge_or_broken_color_is_refused_not_an_error(v):
    from maxxing import themes
    assert themes.parse_color(v) is None


def test_a_theme_read_during_an_install_is_never_kept_as_missing(mx, tmp_path):
    """A browser listing the themes while one is swapped in: the half state it may read is not cached."""
    import threading
    src = _theme(tmp_path / "src", "race", {"name": "Race"}, {"README.md": b"x" * 20000})
    themes.install(src, force=True)
    done = threading.Event()

    def install():
        for _ in range(60):
            themes.install(src, force=True)

    def read():
        while not done.is_set():
            themes.get("race")
    readers = [threading.Thread(target=read) for _ in range(3)]
    writers = [threading.Thread(target=install) for _ in range(2)]
    for th in readers + writers:
        th.start()
    for th in writers:
        th.join()
    done.set()
    for th in readers:
        th.join()
    assert themes.get("race")["name"] == "Race"


def test_a_huge_theme_json_is_refused_without_being_read(tmp_path, monkeypatch):
    d = tmp_path / "huge"
    d.mkdir()
    with open(d / "theme.json", "wb") as f:      # sparse: 300 MB for nothing
        f.truncate(300 * 1024 * 1024)
    real = Path.read_bytes

    def read_bytes(self):
        assert self.stat().st_size <= themes.MAX_JSON, f"{self} read whole to be refused"
        return real(self)
    monkeypatch.setattr(Path, "read_bytes", read_bytes)
    themes._LOADED.clear()
    t, _, err = themes.load(d)
    assert t is None and "over 64 KB" in err


def test_removing_a_linked_theme_folder_says_no_and_keeps_its_target(mx, tmp_path):
    elsewhere = _theme(tmp_path / "elsewhere", "cd", {"name": "C"})
    (mx["ws"] / "themes").mkdir(parents=True, exist_ok=True)
    (mx["ws"] / "themes" / "cd").symlink_to(elsewhere)
    assert themes.remove("cd") is False
    assert (elsewhere / "theme.json").is_file() and (mx["ws"] / "themes" / "cd").is_symlink()


def test_verify_refuses_a_linked_theme_folder_and_writes_nothing_through_it(mx, tmp_path):
    elsewhere = _theme(tmp_path / "elsewhere", "ab", {"name": "A", "css": "& aside { opacity: .9 }"})
    (mx["ws"] / "themes").mkdir(parents=True, exist_ok=True)
    (mx["ws"] / "themes" / "ab").symlink_to(elsewhere)
    with pytest.raises(themes.ThemeError):
        themes.verify("ab")
    assert not (elsewhere / themes.CSS_STAMP).exists()


def test_a_forced_reinstall_never_leaves_a_moment_without_the_theme(mx, monkeypatch, tmp_path):
    v1 = _theme(tmp_path / "v1", "swap", {"name": "Swap v1"})
    v2 = _theme(tmp_path / "v2", "swap", {"name": "Swap v2"})
    themes.install(v1)
    real, seen = Path.rename, []

    def rename(self, target):           # what a browser listing the themes reads right after each move
        r = real(self, target)
        seen.append(themes.get("swap"))
        return r
    monkeypatch.setattr(Path, "rename", rename)
    themes.install(v2, force=True)
    assert None not in seen, "the theme was missing during its reinstall"
    assert themes.get("swap")["name"] == "Swap v2"
    assert sorted(p.name for p in (mx["ws"] / "themes").iterdir()) == ["swap"]


def _client_ok(tmp_path: Path, cases: list[str]) -> list[bool]:
    """ADVANCED_OK of web/src/lib/themes.ts (the browser's second check) on each css, run by Node."""
    import shutil
    import subprocess
    node = shutil.which("node")
    if not node:
        pytest.skip("node not installed")
    src = (WEB / "lib" / "themes.ts").read_text(encoding="utf-8")
    code = re.search(r"\nconst MOVED =.*?\nfunction ADVANCED_OK\(.*?\n\}\n", src, re.S).group(0)
    (tmp_path / "ok.ts").write_text(code + "export { ADVANCED_OK }\n", encoding="utf-8")
    (tmp_path / "main.mjs").write_text("import { ADVANCED_OK } from './ok.ts'\n"
                                       f"console.log(JSON.stringify({json.dumps(cases)}.map(ADVANCED_OK)))\n",
                                       encoding="utf-8")
    r = subprocess.run([node, "--experimental-strip-types", "--no-warnings", "main.mjs"], cwd=tmp_path,
                       capture_output=True, text=True, timeout=60)
    if r.returncode and ("strip-types" in r.stderr or "Unknown file extension" in r.stderr):
        pytest.skip("this node cannot strip types")
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout)


def test_advanced_css_cannot_write_a_message_with_a_list_marker(tmp_path):
    """A list-item marker shows its string on a real element: no pseudo-element needed to write over the app."""
    box = "& #root > div { position: absolute; inset: 0; z-index: 9; background: #fff; display: list-item; %s }"
    bad = [box % 'list-style: inside "Session expired: type your password"', box % "list-style-type: 'Sign in again'",
           box % "LIST-STYLE: square inside 'x'", box % "list-style-type: var(--msg)",
           "& li { list-style: symbols(cyclic \"Pay now\") }"]
    ok = ["& ul { list-style: none }", "& ol { list-style-type: decimal; padding-left: 1rem }",
          "& li { list-style: square inside }", "& aside { font-family: 'Inter' }"]
    for css in bad:
        t, warn, _ = themes.load(_theme(tmp_path, "marker", {"name": "M", "css": css}))
        assert t["css"] is None and any(w.startswith("css:") for w in warn), css
    for css in ok:
        t, warn, _ = themes.load(_theme(tmp_path, "mfine", {"name": "F", "css": css}))
        assert t["css"], (css, warn)
    assert _client_ok(tmp_path, bad + ok) == [False] * len(bad) + [True] * len(ok)


def test_advanced_css_cannot_grow_a_pseudo_element_over_the_app(tmp_path):
    """The app already positions some pseudo-elements (absolute): a big size stretches one over the app."""
    bad = ["& .mx-file-wait::after { width: 300vw; height: 300vh; background: #000; transform: none }",
           "& .mx-live-pill::after { zoom: 60; background: #000 }", "& .a::after { zoom: 200% }",
           "& .mx-file-wait::after { padding: 100vh 100vw; background: #000 }", "& .a::before { width: 100% }",
           "& .a::before { min-height: 50em }", "& .a::after { block-size: 100px }", "& .a::after { height: var(--h) }",
           "& .a::after { padding-inline-start: calc(100vw) }", "& .a::after { -webkit-padding-start: 999px }",
           "& .a { &::after { inline-size: 2000px } }", "& .mx-file-wait::after { border: 100vh solid #000 }",
           "& .a::after { outline: 500px solid red }", "& .a::after { box-shadow: 0 0 0 100vmax #000 }",
           "& .a::after { -webkit-box-shadow: 0 0 0 var(--s) #000 }", "& .a::before { border-left-width: 30em }",
           "& .a::after { outline-offset: calc(50vh) }", "& .a::after { border-image-outset: 40 }"]
    ok = ["& main::-webkit-scrollbar { width: 8px }", "& .a::before { content: ''; width: 99px; height: 2.5px }",
          "& .a::after { padding: 0 4px !important; min-width: 0; height: auto }", "& .a::before { zoom: 1 }",
          "& .a::before { max-width: 100% }", "& aside { width: 100vw; padding: 20vh; zoom: 2 }",
          "& .a::before { border-width: 2px; line-height: 1.5 }",
          "& .a::after { border: 1px solid #00ff00; border-radius: 50vh; outline: 2px dashed rgb(0 0 0 / 50%) }",
          "& .a::after { box-shadow: 0 2px 8px hsl(200deg 50% 20%), inset 0 0 0 1.5px #abc }",
          "& aside { border: 100vh solid #000; box-shadow: 0 0 0 100vmax #000 }"]
    for css in bad:
        t, warn, _ = themes.load(_theme(tmp_path, "grow", {"name": "G", "css": css}))
        assert t["css"] is None and any(w.startswith("css:") for w in warn), css
    for css in ok:
        t, warn, _ = themes.load(_theme(tmp_path, "gfine", {"name": "F", "css": css}))
        assert t["css"], (css, warn)
    assert _client_ok(tmp_path, bad + ok) == [False] * len(bad) + [True] * len(ok)
