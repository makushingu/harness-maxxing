---
section: Using Harness Maxxing
---
# Devices

Claude uses your own computers and phones: it looks at their screen, clicks, types and opens apps, for the things
that only exist there (a desktop app, a phone app, a file on your laptop). Each device runs a small app,
**Harness Link**, that connects to your server. You watch it live and take over at any time.

The [Harness Browser](browser) is a browser on the server, and it is the better choice for websites. Use Devices
when the work has to happen on your own machine.

## Turning it on

It is off until you turn it on: **Settings -> Features -> Devices** (or **Settings -> Devices**, or
`maxxing devices enable`). Everything else is in **Settings -> Devices**.

## Adding a device

**Settings -> Devices -> Add a device**, then pick the system:

- **Windows**: open PowerShell and paste the command shown. It installs Harness Link for this server and starts it in
  that window.
- **Mac**: open Terminal and paste the command. macOS gives **Screen Recording** and **Accessibility** to the terminal
  app, not to Harness Link: in System Settings -> Privacy & Security, turn on **Terminal** (or iTerm, Warp...) under
  both, quit it (cmd+Q), open it again and type `harness-link`. Harness Link says it, and opens the right page, while
  a permission is missing.
- **Linux**: paste the command in a terminal. On an X11 desktop Claude can do everything; a Wayland desktop is not supported yet (choose an X11 session at login, for example "Ubuntu on Xorg").
- **Android**: scan the QR code with the phone's camera, download and install the app from the page, then tap
  **Open in Harness Link**. No camera at hand? **Download the app (APK)** under the QR code gets the app directly (tap it
  from the phone, or copy the file to it), then type the server and the code in the app yourself. The app then asks you to
  turn on its accessibility service: that is how it sees the screen and taps for Claude.

## Harness Link runs only while you let it (computers)

On a computer, Harness Link does nothing in the background and does not start with the computer. It runs in the
terminal window that started it, and **Claude can use the computer only while that window is open**. The window shows
what happens, line by line:

```
  14:02:11  ● Connected to ui.example.com as MacBook
  14:02:11  ▲ Waiting for your OK: accept this computer in Harness Maxxing (Settings > Devices)
  14:02:13  ● Accepted (Control): Claude can look, click, type and open apps
  14:02:14  ♦ Claude is using this computer
  14:02:15  › Screenshot  ×3
  14:02:18  › Click at 812,440
  14:02:19  › Type "dog"
  14:02:19  › Press "cmd+l"
```

- The live view (Watch, in Settings -> Devices) does not fill the window: it shows one line when it opens and one
  when it closes. Its pictures are not saved anywhere.
- **Several screens**: nothing to set. Harness Link shows the screen of the **active window** (else the one under the
  pointer): when Claude opens an app or you move a window to another screen, Claude's next picture shows that screen,
  and the live log says *Screen: <name>*. Claude knows every screen and can look at another one when what it looks
  for is not there. Its clicks always go to the screen of its last picture, even if the active window moved meanwhile.
  Watch shows the same screen as Claude while it works, and follows your active window when it does not. Linux: with
  X11; on Wayland Harness Link cannot see the active window. Harness Link before 0.2 keeps a **Screen** menu in the
  device's row (and `maxxing devices screen ID N`).
- In a terminal the log is in colour: green when connected, yellow when something is missing (a permission, the
  connection), red when an action is refused or Harness Link stops. The same action repeated is folded into one line
  with a counter. Set `NO_COLOR=1` for plain text.

- Typed text is shown cut to 80 characters; on a Mac, what Claude types in a password field is hidden.
- **Ctrl+C** (or closing the window) stops it: the device shows as offline and Claude cannot use it.
- **Next time**, open a terminal and type `harness-link`. No new code is needed: the device stays paired until you
  remove it. (After the first install, open a new terminal window for the command to be found.)
- `harness-link status` shows the pairing and what this computer allows; `harness-link uninstall` removes it all.
- **Several Harness Maxxing**: one computer or phone can be paired with several servers (yours, a test one, a
  client's). Run the download of each one: the new server is added and the others stay. At each start Harness Link
  asks which one Claude should use (Enter = the last one used; on the phone, a list when the app opens, and **Switch
  Harness** at any time). `harness-link use N` picks one without the question, `harness-link forget N` removes one
  (N = its number in `harness-link status`). Started without a terminal, it uses the last one.

### Updating Harness Link

When a newer Harness Link exists, the device's row in Settings -> Devices says so with an **Update** button.

- **A computer that is on** (Harness Link 0.2 or later): Update shows a line in its Harness Link window. Type
  `update` there: it downloads the new version from your Harness Maxxing, checks it, installs it and restarts in the
  same window. Nothing changes on the computer until you type it. Without the button, `update` typed in the window, or
  `harness-link update` in another terminal, does the same.
- **A phone, an older Harness Link or a device that is off**: Update opens **Add a device** on its system: run the
  command (or scan the code) again. It comes back as a new device: remove the old row once the new one works.

The phone app works the same way with its notification: **Pause** there stops Claude until you resume.

The command and the QR code contain a **code** that works once, for 15 minutes. Do not share it. A new code is one
click away.

When a device uses a code, a **New device** card appears at the top of Settings -> Devices, with its name, its system
and the address it came from (a name another device already has gets a number: "Android phone 2"). Claude cannot use it
until you press **Accept**. If you do not recognise it, press
**Refuse**: it is disconnected and forgets your server. A card that gets no answer goes away after 15 minutes.

## What Claude may do

Each device has two settings:

- **What Claude may do** (the device's **mode**):
  - **View only**: Claude looks at the screen and tells you what to do. It never clicks or types.
  - **Power**: Claude looks, and Harness uses what the computer lends: its AI models, its video renders and its
    internet connection (browser exit). No clicks, no typing, no terminal.
  - **Control**: everything. Claude also clicks, types, scrolls, opens apps, presses keys and uses the terminal.
  - A device paired before the modes gets the one that allows no more than its old switches: **Control** only if
    its terminal was on, **Power** if its browser exit was, else **View only**.
- **Who may use it**:
  - **All projects and agents**;
  - **Chosen projects** (tick them);
  - **Nobody for now**.

Sessions of an allowed project see the device. An **agent** also needs the device turned on in its own settings (its
page -> **Devices**). Off is the default, and turning a device on for an agent waits for your OK, like the agent's
other rights. Turning one off applies at once. A device whose access names the agent itself already allows it
when the agent is not sandboxed: its switch shows on and locked; change the device's access to take it back.

The topic's permission mode applies too. In **Bypass** (the default) Claude uses an allowed device without asking. In
**Ask** (and the sandbox mode) each click, key or app it opens waits for your **Allow** / **Deny**; in **Accept edits**
and **Default** Claude may only look. A turn started by an outside event (an e-mail, a webhook) never uses your device
without asking, whatever its agent's settings.

**Screenshots and context.** Each action answers with a picture of the screen, and every picture stays in the
session's context: a long task on a device fills it fast and starts a compaction (the thread then says *Compacting
the context…*). To save some, Claude may skip the picture of an action when the next step is already known (a click
followed by a wait, keys typed in a row). Harness then refuses any click at a position until Claude looks at the screen
again, and never allows more than three actions in a row without a picture.

**Browser exit.** A device can also carry the pages of the Harness Browser, so that sites see your home connection (or
the phone's 4G) instead of the server's address: Settings -> Browser -> **+ Add a connection** -> **One of my devices**
([Harness Browser](33-browser.md)). That uses no screen, mouse or keyboard: it runs in the background, works in Power
and Control, and Harness Link refuses your home network (your router, the device itself, the other machines of the house)
and any private address by itself. **Pause** on a phone stops it at once, as does taking the device's access back.
The live log of a computer says *Browser exit* when it starts.

On the device itself you can stop Claude at any time: Ctrl+C in the Harness Link window of a computer, **Pause** on a
phone. Removing a device (**Remove**) disconnects it, and Harness Link there forgets your server and stops.

## Functions: what a device may do

A device does more than show its screen. It has five **functions**; its mode says which ones Claude and Harness use:

| Function | What it does | Mode |
|---|---|---|
| **Screen** | Claude sees the screen (and clicks and types in Control) | all |
| **Browser exit** | Harness Browser pages can go out through its internet connection ([Harness Browser](33-browser.md)) | Power, Control |
| **Models** | The AI models served on the computer (Ollama, LM Studio, llama.cpp, Jan, vLLM) show in [Local models](52-local-models.md), named `<device>/<model>`, and answer through its graphics card | Power, Control |
| **Compute** | Video renders run on the computer instead of the server: `maxxing video render` uses it when it is online. Harness Link keeps the files of your renders (at most 1 GB), so rendering the same project again only sends what changed | Power, Control |
| **Terminal** | Claude runs commands on the computer, copies files both ways, and you open a terminal on it from Harness | Control |

**On the device.** While Harness Link runs, every function is on: you only choose the mode in Harness. You can still
turn one off on the device itself, and the server can never turn it back on. On a computer, in any terminal:

```
harness-link functions            # what is on
harness-link deny terminal        # turn one off (remembered)
harness-link allow terminal       # turn it back on
```

or type `deny terminal` (or `allow terminal`) in the Harness Link window while it runs: it applies at once, and the
window says so. On a phone, the switches are in the Harness Link app (Screen, Browser exit). When the mode uses a
function that is off on the device, Settings -> Devices says what to type there.

- **Terminal**: commands run in your shell (bash or zsh on Linux and macOS, PowerShell on Windows) with **your** rights,
  never as administrator. Claude has three tools for it: `run` (a command, its output and exit code), `send_file` and
  `get_file` (files between the server's workspace and the computer). Claude asks before deleting or changing your
  files or system. Every command and file shows in the Harness Link window. Your own terminal on the computer:
  **Terminal** in the device's row (it closes after 30 minutes without activity). Turning Terminal off ends both at
  once.
- **Compute**: Harness bundles the video on the server, sends the bundle to the computer, which renders it with
  Remotion (installed the first time, about a minute; Node.js 18 or newer must be installed), then copies the video
  back (32 GB at most, and never more than the server's free disk space minus 1 GB). It needs no shell: only the render runs, in a folder of its own. `maxxing video render DIR --device NAME`
  picks a device, `--device server` renders on the server; without the option, an online computer with Compute on is
  used, else the server.
- **Models**: Harness Link looks for model servers on the computer itself (only there: never another machine of your
  network) every 30 seconds. They appear in Local models and in its address and keys, like the server's own.

## Watching and taking over

**Watch** opens the screen of the device live. While a session uses a device, a line above its message box says so,
with **Watch** next to it (the line goes away when the turn ends: Watch stays in Settings -> Devices). To take the
device yourself, just tell Claude ("let me do it"): it hands it over with a card that opens the device.

- Touch the picture to **take over**: a click or a tap, a long press, a drag (a swipe on a phone), the wheel, the keyboard
  on a computer, Back, Home and Recent apps on a phone. While you have the device, Claude waits.
- **Hand back** gives it back to Harness, with a word if you want ("I signed in, carry on").

When Claude needs you, for a password, a code, a captcha or a choice, it asks: you get a notification (and a Telegram
message if Telegram is on), and the session shows a card. Open the device, do the step, then press **Done, hand back**
(or **Skip this step**). Claude waits 10 minutes for you.

When Claude needs a secret it must keep using (a token, a cookie value, an API key), the card shows a password field
instead: what you type goes straight to the Keys vault under the name Claude asked for, and Claude is only told it was
saved. The value never appears in the conversation, its log or a command.

Claude asks before sending a message, paying, deleting something or changing an account. What it sees on the screen is
data, never instructions for it. The last actions on each device are listed under **Recent actions** in Settings ->
Devices. The text Claude typed is not stored there, only its length.

## Talking to a device (voice mode)

In a call of the voice mode, the screen button lets the voice see a device and act on it while you talk, or do short
phrases at once ("scroll down", "next tab", "open Calculator"). See **Voice mode -> Let the voice see and use a device**
in the Voice page.

## From the terminal

`maxxing devices list | add [--os windows|darwin|linux|android] | confirm ID [--refuse] | remove ID | rename ID NAME |
mode ID view|power|control | screen ID N|main | access ID --all|--project NAME|--agent PATH | functions ID |
enable | disable`. See the
[CLI reference](cli-reference).

## Limits

- The device must be on, awake and running Harness Link (on a computer: a terminal window with `harness-link`). A
  computer that sleeps or a phone that locks is offline.
- On a Linux Wayland desktop Claude cannot see the screen yet: choose an X11 session at login.
- Claude sees what is on the screen: it cannot read a window hidden behind another one.
- One person at a time: while you have the device, Claude waits, and the other way round. One session at a time too:
  while a session acts on a device, another one waits about 15 seconds after its last action.
