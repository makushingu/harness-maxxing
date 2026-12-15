# Harness Link - protocol (v3)

Harness Link lets Claude sessions on a Harness Maxxing server see and use a device of the user: a computer
(Linux, macOS, Windows: this folder) or an Android phone (same protocol). The device opens **one outbound TLS
websocket** to the server; nothing listens on the network.

**The boundary: functions.** The app does only what the person turned on **on the device itself**, whatever the
server says. Five functions (v3):

| function | what the server may ask | default on the device |
|---|---|---|
| `screen` | screenshots, pointer, keys, text, the app list, opening a listed app (`shot`, `input`, `apps`, `open`, `tree`, `tap_node`, `set_text`) | on |
| `browser` | TCP connections of the Harness Browser to addresses of the public internet (`tcp`), never a private address (the house's network, the device itself) nor port 25 | on |
| `models` | `stream` kind `local`: the model servers of the computer only (127.0.0.1, a port the app found, see `models`) | off |
| `compute` | renders in a folder of their own (`job`, `job_clean`, `file_*` with a `job`): no shell, arguments that name nothing outside that folder | off |
| `terminal` | commands (`exec`), an interactive terminal (`stream` kind `pty`), files anywhere the person's account reaches (`file_*`) | off |

Desktop: `harness-link functions | allow F... | deny F...` (any terminal; the running app applies it within 2 s) or
`allow F` / `deny F` typed in the window of the running app; saved in `functions.json` (0600) for that server (another
server = the defaults). Android: switches of the app (Screen, Browser exit; the others do not exist on a phone). The
server has its own switches (Settings -> Devices): a function works when both say yes. A request of a function turned
off on the device -> `off`. The app never opens a URL, never starts a program that is not in its app list but the
person's shell (`terminal`), Node.js with a pinned `@remotion/cli` or ffmpeg (`compute`), and never listens on the
network. This holds even against a compromised server: the app checks it itself.

## Pairing
Desktop: the server appends a trailer to the generic binary it serves:
`<json utf-8><uint32 big-endian len(json)>HMLINK01`, JSON `{"server": "https://ui.example.com", "code": "AB12CD34"}`.
The app reads its own executable's tail at start (`tools/stamp` does the same as the server, for tests). Also:
`harness-link pair https://ui.example.com AB12CD34`. Android: `harnesslink://pair?s=<server>&c=<code>` or typed.
`server` must be `https://`, except `http://127.0.0.1|localhost[:port]` (tests).

`POST {server}/api/devices/pair` JSON
`{"code", "name": host name, "os": "linux|darwin|windows|android", "arch", "version", "caps": [...]}`
-> 200 `{"device_id", "token"}` | 4xx `{"error", "message"}` (`bad_code`, `expired`; 4xx = final, network / 5xx
errors are retried 6 times).
The app saves `{"server", "device_id", "token", "paired_code"}` (desktop: `config.json`, mode 0600, in the config
dir) and never uses the code again. A trailer with another code than the saved one pairs again (a new download =
a new pairing). Desktop (after 0.1.1): a trailer (or `pair`) naming **another server** than the saved one replaces the
pairing only after a `Pair this computer with <host>? [y/N]` in the terminal; without a terminal the saved pairing
is kept (and the app says why). The first pairing needs no question.

## Channel
`GET {server}/api/devices/ws` upgraded to a websocket, header `Authorization: Bearer <token>`.
401/403 -> token revoked: delete the config, stop (desktop exit code 3, with a message).
Any other failure -> reconnect with backoff 1 s, 2 s, 4 s ... 60 s (+ up to 20 % jitter), forever (reset after
30 s connected). Websocket ping every 30 s. Frames are JSON text (and binary for `tcp`), at most 16 MB each way. Desktop (after 0.1.1) offers
`permessage-deflate` (no context takeover); the server may accept it or not, both work.
`id` (any JSON value) is chosen by the server and echoed in the reply.

### device -> server
- Right after connecting:
  `{"t":"hello","v":"0.1.0","os":"linux","arch":"amd64","name":"studio","kind":"desktop",
    "caps":["screen","input","apps"],"screen":{"w":2560,"h":1440,"scale":1},"note":"..."}`
  - desktop, optional: `"screens":[{"i":0,"name":"Display 1","w":1920,"h":1080,"main":true},...]` and
    `"display":0` (the one `screen` describes and requests use).
  - `caps`: subset of `screen`, `input`, `apps`, `tree` (Android only), `relay` (0.1.2+: `tcp` and binary frames,
    always there, it needs no screen nor permission), and (desktop 0.2+) `exec`, `files`, `pty`, `compute`, `local`,
    (0.2+) `update`, `bundles`, `follow` (picks its screen itself, below):
    what this version of the app can do. Missing = requests of that kind fail.
  - `allow` (v3): the functions the person turned on on the device (`["screen","browser"]` by default). Absent (an
    older app) = `screen` and `browser`, as before.
  - `models` (v3, desktop, while `models` is on): the model servers found on 127.0.0.1, looked for every 30 s:
    `[{"name":"ollama","port":11434}]` (also `lmstudio` 1234, `llamacpp` 8080, `jan` 1337, `vllm` 8000).
  - `screen`: full size of a capture in **pixels** and the system scale (pixels per point: 2 on Retina,
    1.5 at 150 %). Absent when there is no usable screen.
  - `note` (optional): why something is missing, for the user ("Wayland session: ...", "Accessibility is off
    ..."). Show it in Harness.
  - **`hello` is sent again whenever it changes** (checked every 30 s: screen resized, a permission granted):
    the server treats a later hello as an update of the same device.
- Android only, unsolicited: `{"t":"paused","on":bool}`; while paused every request fails with `paused`.

### server -> device; reply `{"t":"ok","id",...}` or `{"t":"err","id","code","message"}`
Requests are run one at a time, in order (input never interleaves). At most 16 may wait; more -> `busy`.
Desktop (after 0.1.1): a request is run only on the connection it came on: those still waiting when it drops are dropped,
never run on the next one (the server retries them); one that waited more than 20 s (14 s for `input`, `tap_node`, `set_text`: the server gives them up after 15 s) -> `failed`, not run.

- `{"t":"shot","id","max_w":1280,"quality":70}` ->
  `{"t":"ok","id","jpeg":"<base64>","w":1280,"h":720,"sw_screen":2560,"sh_screen":1440}`.
  The image is reduced to `max_w` pixels wide, aspect kept, never enlarged (`max_w` 0 or absent = full size);
  `quality` 20-95 (default 70). `w`,`h` = the JPEG; `sw_screen`,`sh_screen` = the full screen in pixels.
  Zoom: `"crop":{"x","y","w","h"}` with `sw`,`sh` (same space as input coordinates) -> only that part of the
  screen, cut from the full-size capture then reduced to `max_w`; outside the screen -> `bad_request`.
  Desktop: the screen chosen by `display` (the main one by default). With the cap `follow` (0.2): the reply has
  `"display":n` (the screen of the picture) and the app picks the screen itself (`link/screen.go`): `"display":n` in
  the request = that screen; else a zoom stays on the current screen, a live picture (`live`) while Claude acts
  (`state` by `claude`) too, and any other picture shows the screen of the active window (else of the pointer;
  macOS: frontmost layer-0 window, Windows: foreground window, X11: `_NET_ACTIVE_WINDOW`). A change sends the hello
  again. `input` with `"display":n` acts on screen `n` (the server sends the screen of Claude's last picture).
- `{"t":"input","id","a":<action>, ...}` -> `{"t":"ok","id"}`. Coordinates `x`,`y` (`x2`,`y2`) are in the
  space of a capture of size `sw` x `sh` (send back the `w`,`h` of the screenshot the coordinates come from);
  the device scales them to the real screen and clamps them. `sw`/`sh` absent = full-size pixels.
  - `click`: `x`,`y`, `button` `left` (default) | `right` | `middle`, `double` bool.
  - `long_press`: `x`,`y`, hold `ms` (default 600, at most 10000), `button`.
  - `move`: `x`,`y`.
  - `drag`: from `x`,`y` to `x2`,`y2` in `ms` (default 300, 50-10000), `button` held.
  - `scroll`: `dx`, `dy` in **wheel notches** (rounded, a non-zero value is at least 1, at most 100), `dy` > 0 =
    down, `dx` > 0 = right; `x`,`y` optional (pointer moved there first). Android: one notch = about a tenth of
    the screen.
  - `type`: `text` (UTF-8, at most 20000 bytes; `\n` = Enter, `\t` = Tab), typed as is, whatever the keyboard
    layout. Optional `"secret":true`: the text is a secret (desktop: accepted and ignored, its live log and log
    file only ever show the number of characters typed, never the text).
  - `key`: `keys` = a combo `"ctrl+s"`, `"cmd+space"`, `"alt+tab"`, `"shift+f10"`, `"enter"`, or several separated
    by spaces (`"ctrl+a delete"`, at most 32). Names (case-insensitive): modifiers `ctrl`, `shift`, `alt`
    (`option`), `cmd` (`command`, `win`, `super`, `meta`: Command on macOS, Windows / Super key elsewhere); keys
    `enter` (`return`), `tab`, `esc`, `backspace`, `delete`, `insert`, `home`, `end`, `pageup`, `pagedown`, `left`,
    `up`, `right`, `down`, `space`, `capslock`, `printscreen`, `menu`, `f1`-`f24`, or one character (`a`, `/`, `é`;
    `plus` or a trailing `++` for `+`). Modifiers first, then at most one key. Android also: `back`, `home`,
    `recents`.
- `{"t":"apps","id"}` -> `{"t":"ok","id","apps":[{"id","name"}]}` (sorted by name, at most 1000).
  Desktop: Linux `.desktop` files of the XDG folders (id = desktop file id), macOS `.app` bundles of the
  Applications folders (id = bundle name), Windows Start Menu shortcuts (id = path in the Start Menu without
  `.lnk`) + Notepad, Calculator, Paint, File Explorer.
- `{"t":"open","id","app":"<id or name>"}` -> `ok`: starts that app (exact id first, then id or name ignoring case);
  anything else -> `not_found`. Linux: its `Exec` line (field codes removed), detached; macOS: `open -a`;
  Windows: `ShellExecute` of the shortcut.
- `{"t":"tree","id"}` -> Android: `{"t":"ok","id","nodes":[{"id","role","text","desc","b":[x,y,w,h],"click",
  "edit","focus"}],"sw","sh"}`; `{"t":"tap_node","id","node"}`, `{"t":"set_text","id","node","text"}`. Node ids
  are never reused from one tree to the next: an id of an older tree -> `bad_request` (ask for a new tree).
  Desktop: `unsupported` in this version.
- `{"t":"tcp","id","c":n,"ip":"203.0.113.7","port":443}` -> `ok` once connected (`relay`): a connection of the
  Harness Browser going out through this device (a browser exit). `c` (1 to 2^32-1, chosen by the server) numbers it in
  the binary frames; `ip` is always an address (the server resolved and checked the name), never a name. Refused
  (`refused`) unless the address is on the public internet (not private, loopback, link-local, CGNAT 100.64/10,
  multicast, reserved, documentation, ULA, 6to4 / Teredo / NAT64 prefixes; IPv6 only in `2000::/3`), is not an
  address of the device's own interfaces nor of their on-link networks (the house's IPv6 /64), and the port is not
  25; also refused while the device is not accepted (`access` not ok: the desktop app). `busy` above 128 at once;
  `failed` when the connection fails (10 s). The server refuses first, and also the device's own public addresses:
  where its websockets come from, and where it goes out (before the first connection of each websocket, the server
  asks the device itself for `http://1.1.1.1/cdn-cgi/trace` and its IPv6 twin: the house's router), IPv6 by /56. Not in the queue of the requests above: answered at once, in
  parallel. Android paused -> `paused`, and pausing ends the open ones (`end` sent). An access taken back
  (`access` not ok) ends them on the desktop.
  **Binary frames** (both ways): 1 byte op (`0` data, `1` end, `2` ack) + `c` uint32 big-endian + the bytes (data: at
  most 32 KB per frame; ack: uint32 big-endian, the size of one data frame now handed to the site / the browser).
  Flow control: each side keeps at most 1 MB and 128 data frames of a connection not acked yet, and acks every data
  frame once delivered; a full window with no ack for 5 min ends the connection. `end` either way closes it: the
  device's when the site closed or failed, the server's when the browser is done (or when an open timed out: a late
  `ok` is then ignored). Bytes for an unknown `c` are ignored. A connection with no byte either way for 10 min is
  closed; one whose peer ignores the window (256 frames waiting) is cut. The channel going down ends them all, and a
  connection's bytes only ever go on the websocket it was opened on.
- `{"t":"state","busy":bool,"by":"claude"|"human"}` (no reply): Android shows it; desktop only logs it.
- `{"t":"display","i":n}` (no reply): use screen `n` of `hello.screens` (`-1`: the main one) for pictures and input;
  the app sends its hello again. Sent on connect when a screen was chosen, and when it changes. Not sent to an app with the cap
  `follow`.
- `{"t":"watch","on":bool}` (no reply): the live view opened / closed in Harness Maxxing. Its pictures are `shot`
  requests with `"live":true`: the desktop live log shows "Live view" once instead of one line per picture (`live` is
honoured on `shot` only: any other request is always shown).
- `{"t":"access","ok":bool,"mode":"view"|"power"|"control"}` (no reply): sent on connect and whenever it changes.
  `power` (only to an app with the cap `update`; an older one hears `view`) refuses clicks and typing like `view`;
  the server then uses the device's models, renders and connection, never its terminal. `ok:false`:
  waiting for the person's OK in Harness Maxxing; then `ok:true` once accepted, and again when the mode changes.
  The desktop live log says it ("Waiting for your OK", "Accepted (Control)", "Now View only"). Desktop also
  (after 0.1.1) refuses `input`, `open`, `tap_node`, `set_text` with `view_only` after an `access` that is not `ok:true` +
  `control` (the server refuses them first; before any `access` frame, everything is allowed as before).
- `{"t":"unpair"}` (no reply): delete the config, stop (exit code 0).
- `{"t":"update","version"}` (no reply; desktop with the cap `update`): a newer app exists. The live log asks the
  person to type `update`; nothing is downloaded before. `update` (typed, or `harness-link update`) fetches
  `GET /api/devices/update/<os>-<arch>` with the device token, checks `X-Link-SHA256`, replaces the installed copy
  (Windows: the old .exe is renamed `.old`), then the running app starts the new one in the same terminal
  (Unix: exec; Windows: a child it waits for).

**v3, desktop.** These run outside the queue above (a render takes minutes), at most 8 at once (`busy` above), each
answered on the connection it came on, only once the device is accepted (`refused` before):
- `{"t":"exec","id","cmd","cwd","timeout"}` (`terminal`) -> `{"t":"ok","id","code","out","err","truncated","ms"}`
  (+ `"timed_out":true`). The person's login shell (`$SHELL -lc`, PowerShell on Windows), in `cwd` (`~` and relative
  paths: the home folder), stdin closed, `TERM=dumb`, `HARNESS_LINK=1`; `timeout` seconds (default 120, at most 3600),
  then the whole process group is killed. Output: the first 64 KB and the last 448 KB of each stream. Turning
  `terminal` off kills the commands running (`off`).
- `{"t":"file_info","id","path"}` -> `{exists, path, dir, size, mtime}`; `{"t":"file_read","id","path","offset","len"}`
  -> `{data (base64, at most 4 MB), size, mtime (ns), eof}` (a size or mtime that changes between chunks: the
  server drops the copy); `{"t":"file_write","id","path","offset","data","truncate"}` ->
  `{size, path}` (folders created). With `"part":"<id>"` the chunks go to `.<name>.<id>.part` beside the
  file, renamed over it by the chunk with `"done":true`: a copy cut in the middle leaves the file as it was (an
  older app ignores `part` and writes the file itself). Without `job`: `terminal`, any path (`~`, relative = home). With `"job":"<id>"`
  (`compute` or `terminal`): a path inside that job's folder only (no `..`, absolute path, link out of it; writing a
  hidden file, `package.json`, `node_modules` or `remotion.config.*` there -> `bad_request`).
- `{"t":"job","id","job","kind","args","version","timeout"}` (`compute`) -> `{code, out, err, ms}`. In the job's folder
  (`<user cache>/HarnessLink/jobs/<job>`). `kind` `remotion`: `node <toolkit>/remotion-cli.js render <args>` with
  `@remotion/cli@<version>` installed once by `npm install --ignore-scripts` in `<user cache>/HarnessLink/compute/
  remotion-<version>`; `ffmpeg`: the computer's ffmpeg, else the toolkit's (`version` given). No shell; every argument
  refused if it holds `/`, `\`, `..`, `~`, a drive, or `ladspa`, `frei0r`, `lv2`, `--config`, `--env-file`,
  `executable`, `--browser`. `timeout` default 3600 s, at most 4 h. Harness Link writes `jobs/package.json` (job ids
  `node_modules` and `public` are refused): Remotion keeps its Chrome in `jobs/node_modules/.remotion`, downloaded once
  for every job, instead of in each job folder. `{"t":"job_clean","id","job"}` removes the folder.
  Missing Node.js / ffmpeg -> `missing`.
- `bundles` (0.2+, `compute`): the files of a render are kept by SHA-256 in `<user cache>/HarnessLink/store` (at
  most 1 GB, least recently used removed first), so a bundle is sent once. `{"t":"blobs_have","id","hashes":[...]}` ->
  `{missing:[...]}`. `{"t":"bundle_build","id","job","dir","files":{rel: sha256},"path"?}` -> `{files, bytes}`:
  `path` (optional) is a `.tar.gz` written in the job folder with `file_write`, holding regular files named by their
  SHA-256 only (each checked; anything else -> `bad_request`); it is unpacked into the store and removed, then
  `<job>/<dir>/<rel>` are hard links to the store (copies if links fail). `rel` and `dir` follow the rules of
  `file_write` in a job folder. A file neither in the store nor in the archive -> `missing`. At start, job folders
  older than a day (a connection lost before `job_clean`) are removed.
- `{"t":"stream","id","c","kind",...}`: a stream like `tcp` (same binary frames, window and acks). `kind` `tcp` (=
  the `tcp` request), `local` + `port` (`models`: 127.0.0.1, a port of `models` only, else `refused`), `pty` + `cols`,
  `rows` (`terminal`: the login shell / PowerShell (ConPTY) in the home folder, `TERM=xterm-256color`; no byte either
  way for 30 min ends it). `{"t":"pty_size","c","cols","rows"}` (no reply) resizes a `pty`. A function turned off ends
  its streams (`end` sent).
- Any other `t` with an `id` -> `unsupported`; without an `id` -> ignored.

### Error codes
| code | meaning |
|---|---|
| `bad_request` | missing / invalid field, unknown action, key or button |
| `unsupported` | not possible on this device (Wayland, no XTEST, `tree` on a computer, unknown request) |
| `permission` | an OS permission is missing (macOS Accessibility); see the hello `note` |
| `no_display` | no graphical session / screen |
| `protected` | the screen cannot be captured now (locked, secure desktop, Android FLAG_SECURE) |
| `locked` | Android: screen locked |
| `blocked` | Windows refused the input (locked screen, window of an administrator app) |
| `not_found` | `open`: no such app |
| `view_only` | desktop and Android: an acting request while the last `access` said View only or not accepted |
| `busy` | too many requests waiting |
| `paused` | Android: paused by the user |
| `refused` | `tcp`: not an address of the public internet, or port 25 |
| `off` | v3: a function the person turned off on the device (`harness-link allow <function>` turns it on) |
| `missing` | v3 `job`: Node.js or ffmpeg is not installed on the computer |
| `timeout` | v3 `job`: the render ran longer than its `timeout` |
| `failed` | anything else (message says what) |

## Files (desktop)
| What | Windows | macOS | Linux |
|---|---|---|---|
| config dir | `%APPDATA%\HarnessLink` | `~/Library/Application Support/HarnessLink` | `$XDG_CONFIG_HOME/harness-link` |
| installed copy (on the user PATH) | `%LOCALAPPDATA%\HarnessLink\harness-link.exe` | `~/.local/bin/harness-link` | `~/.local/bin/harness-link` |
| login entry of older versions (removed at start) | HKCU `...\CurrentVersion\Run` value `HarnessLink` | `~/Library/LaunchAgents/com.harnessmaxxing.link.plist` | `~/.config/autostart/harness-link.desktop` |

Config dir: `config.json` (0600), `harness-link.log` (1 MB, one rotation), `harness-link.lock` (single instance),
On each start the app copies itself to the installed-copy path (unless it runs from there) and removes the login entry
of older versions; it runs only in the foreground of its terminal. The install script puts the installed copy on the
PATH (`~/.zshrc` / `~/.bashrc` / `~/.bash_profile` / `~/.profile` line, user `Path` on Windows).
`harness-link uninstall` removes the config dir and the installed copy.
Environment for tests: `HARNESS_LINK_CONFIG_DIR`, `HARNESS_LINK_INSTALL_PATH`, `HARNESS_LINK_NO_INSTALL=1`.
