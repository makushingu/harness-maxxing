---
section: Using Harness Maxxing
---
# Sessions

A **session** is one Claude Code conversation running in a topic folder. Sessions are persistent:
close the browser, restart the server, come back next month – the conversation continues where it
stopped.

## Layout

- **Left pane**: the project / topic tree, in the second bar next to the sidebar (see below). Badges show
  running sessions and unread answers.
- **Main area**: the open sessions, in one of two modes. One button in the page's bar, top right, left of
  **New session** (Alt+T), goes from one to the other at any time: its icon draws the mode in use (tab heads over a session for
  **Tabs**, three columns for **Zones**) and moves from one picture to the other; a new browser starts in **Tabs**, and each browser remembers its
  mode.
  - **Tabs** (the default): one session at a time, full width, every open session as a tab at the top. Drag a tab
    (on a phone: press it, then move) to change the order of the open sessions; Zones keeps that order.
  - **Zones**: the sessions side by side, in **columns**, one session each. Resize and reorder the columns, stack
    them, or detach one into its own window.
- **Grid**, **widening**, **scrolling sideways** and the **ready-made layouts** below belong to the Zones mode.
- **Grid**: with two sessions or more, the grid button at the top right stacks them two per column (four sessions
  = 2x2). You can also drop a column on the lower part of another (it goes under it) or on its upper part (it goes above it), or pick **Stack** in
  its **…** window; a column holds up to three sessions (three stacked share the height evenly). Two stacked sessions
  both keep their message box; in a stack of three, only the session you clicked shows its full message box and the
  others show a slim **Write…** bar - click it to write there. Drag the line
  between two stacked sessions to share the height (double-click: half and half). The same button, or
  **Unstack**, puts them back side by side. A stacked session shorter than about 560 px keeps a one-line header
  (title, context, **…**, close): the plan and bell marks stay while they are on, the project / topic line and the
  cost are hidden.
- **Widening a session to read**: drag the right edge of a column, up to 2000 px (never wider than the screen leaves
  room for, the other columns keep their minimum width). A widened column's conversation and message box use its
  whole width; otherwise the text stays at a comfortable 860 px. Double-click the edge to undo.
- **Scrolling sideways** (trackpad swipe, the mouse wheel between sessions or over a session's title bar, or Shift + wheel anywhere) moves the columns; the strip
  stays exactly where you leave it (it never locks onto a session).
- **Ready-made layouts**: hold the mouse button down on a session's grip (the dots left of its title): small
  layouts appear, click the zone where it should go (the others fill the rest). Or drag the session by its grip: a
  layouts bar slides down at the top of the sessions, drop it on a zone. Rest the pointer on the grid button to
  arrange every open session at once. With the keyboard: **…** > **Layout**. From four sessions, the
  **Half left / Half right** layouts give one session half the screen and put the others beside it, two or three
  per column: when they do not all fit, the strip scrolls as usual (the half moves with it, nothing slides under
  it). While a half is shown the widths are fixed (no resize handle).
  **Grid of 3** stacks three per column.
- **Tabs mode**: one session at a time, full width, with every open session as a tab in the bar at the top of the
  page, left of the buttons. A tab shows whether its session is working, finished
  with an unread answer or stopped on an error; click it to show that session, or use the arrows on the left and
  right edges (Alt+← / Alt+→). Its cross closes the session. **Waiting** jumps to the next session that finished and
  waits for your answer. With many tabs open, the buttons of the bar keep only their icon to leave
  the room to the tabs. Switch to **Zones**: the same sessions are side by side, and your columns are exactly as
  you left them.
- **On a phone** one session fills the screen and you pick one of the two ways to go from session to session with
  the **Tabs / Zones** button of its header (the same icon as on a computer):
  - **Tabs**: a **tabs button** at the top right (a square with the number of open sessions, as in a mobile browser)
    drops a menu of the open sessions under it: tap one to show it, its cross closes it, **New session** starts one in the same topic. A
    swipe while reading never changes the session.
  - **Zones**: the open sessions lie side by side. Swipe left or right on the session: it follows your finger and the
    next one comes in, while the top bar stays still and the dots under it show where you are (the first and the
    last one resist). A swipe that starts on the very edge of the screen is left to the phone (going back on Android
    and iPhone, the drawer of the installed app), and one over a table or a code block scrolls it.
- **The same sessions on every device**: the sessions open on your computer are the ones of your phone, and the
  other way round, in Tabs and in Zones. Open one on either, it appears on the other; close it anywhere, it closes
  everywhere. The mode (Tabs or Zones) and the session in front follow the last device you used; each device keeps
  its own widths and stacks, and a new session not sent yet stays on the device where you type it. The first time, the phone takes the sessions of the
  computer and keeps only the one on its screen.
- **Fold the sidebar** with the button at its top, next to the logo (`Ctrl+\`): only its icons stay. A new browser
  starts with it unfolded.
- **The second bar**: on a computer, the pages with a list (Sessions, Agents, Team, Tasks, Infra, Files, E-mail,
  Notifications)
  show that list in a full-height bar right next to the sidebar; here, the session tree. The button at the top
  right of its head closes or opens it, and this choice is the same for every page and kept when you change page.
  Closed, nothing is left of it: rest the mouse on the current page's entry in the sidebar to show the list over
  the page (a click that opens a page does not show it: leave the entry and come back to it). Drag its right edge to widen or narrow it (220 to 520 px). Pages without a list (Dashboard, Git,
  Settings...) have no second bar. On a phone or a tablet, the same list opens from **☰** at the top left.
- On a phone or a tablet (the *touch layout*), one session fills the screen and the app opens on the last one.
  **☰** at the top left opens all your sessions: the [filters](#the-sessions-list) with **New session** on
  their right (in the topic of the session on screen), then your projects and topics. **Press and hold** a session, a
  topic or a project for its menu (rename, favorite, archive, delete...). Plan mode and *Notify me on
  Telegram* are in the session's **…** window. At the
  bottom of the screen, the tab bar opens Jarvis, Sessions, Agents and **Apps**, the rest of the app (see
  [Settings](11-settings-and-keys.md#on-a-phone-or-a-tablet)); a tap on **Sessions** while you are on a session opens
  the list too.
  While you type in the message box, it takes at most a third of the screen (its text scrolls inside) so the answer
  stays in sight, and the project line and the tabs step aside until the keyboard closes. With a single session
  open there is no tabs bar (it would only repeat the title); held sideways, the header keeps its top bar, the title
  and the tabs.

## Move a session to another topic

Under the session's title, its **project / topic** is a button: click it, type to search, pick another topic.
Or drag the session in the session list and drop it on another topic (or on any session of that topic) -
it is the same move. A session that is working cannot move to another topic until it finishes.
The session moves there (the list updates) and Claude continues the same conversation, now working in the
new topic's folder with that topic's context. Possible once Claude has finished (not during a turn or while
messages wait). Its Telegram thread is renamed. Files it created stay where they are.

The project and the topic of a session show as two badges under its title. Hover one to see what it is (its
description, what a project or a topic means for Harness, its folder); click them to move the session to
another topic.

## The order of the sessions in a topic

In the tree of the sessions list, drag a session above or below another session of the same topic: it keeps that
place, on every device. A session you never placed comes before the placed ones, the most recently active first,
so a new session still shows up at the top of its topic. A session that is working can change place too. The
**Favorites** (A → Z) and **Recent** (latest first) chips keep their own order.

## The sessions list

On a computer, the list sits in the second bar: drag its right edge to widen or narrow it, and the button at the
top right of its head closes it (see [Layout](#layout)). To find a session by its title or its content, use
**Ctrl+K** (⌘K on a Mac): the list has no filter field.

The top of the list is the same on a computer and on a phone:

- **Filters**: the first button (a stack of layers) shows every session; the second (a list) shows **Sessions
  only**: every session in one list, whatever its project, instead of the tree (click it again for the tree); the
  star shows only your **Favorites** (A → Z), the clock only the **Recent** sessions (the latest first, 20 at a
  time, **See more** under them); click again for all of them; then two counters, the same as on the
  **Sessions** entry of the sidebar: the sessions working right now, and the answers you have not read yet (green,
  red when one of them ended in error). Click a counter to show only those sessions, in one list (the latest first), click it again for
  all of them; a counter at 0 is hidden. On a computer, **Open all** opens them next to the columns already open.
- **Fold all** / **Unfold all** (the arrows at the end of the chips, tree only): every folder in one click.

Drag a project or a topic within its project to reorder, drag a session onto another topic to move it, or above or
below another session of its own topic to choose its place (see [below](#the-order-of-the-sessions-in-a-topic)).
**New project** is in the menu of any project.

**How the list looks** is chosen once, in Settings -> Appearance -> **Sessions list** (saved in this browser):
- **Sort of Sessions only**: the order of that list (**most used** first by default: the sessions you talk to the
  most lately come first; then recent activity, A → Z, creation date). One line each: the title and its `# topic` on
  the right; hover it for `project › topic`.

With a mouse, the **+** (new session in this topic) and **…** of a row show when you hover it, in place of its
counters; on a touch screen **+** stays visible and a long press opens the menu.

**The menus of the list**: the **…** of a row, a right-click or a long press opens its menu, beside the list on a
computer. One menu or window is open at a time: opening another one closes it.

- **Project**: *Project* (New topic, Rename, **Style ›**), *Organize* (Mark all as read, Browser…: shown only when
  there is something in it), Delete.
- **Topic**: *Topic* (New session, Rename, Open topic folder in Files, **Permissions ›**), *Organize* (Mark all as
  read, Browser…, its agents), Delete.
- **Session**: *Session* (Open, Rename session), *Organize* (Add to favorites, Mark as unread, Archive), Delete.
- **Rename** a project or a topic: its name turns into a field right in the list. Enter or a click elsewhere saves,
  Escape cancels. A name is a folder name: the one it will get shows beside while you type. (In the step-by-step
  list of a phone, a small window asks for it.)
- **Style ›** of a project: its emoji (common ones, or *Other emoji…*), its color (the palette, Random, No color, or
  *Hue and intensity*). Each choice applies at once and the menu stays open, so the project shows its new look while
  you pick. The look of colored projects in the list (**Soft**, **Band** or **Edge**) is in Settings -> Appearance.
- **Permissions ›** of a topic: the permission mode of its sessions and scheduled jobs (Global setting, Full access,
  Sandbox, Accept file edits, Ask me, Strict), applied at once, and the rules *Always allowed in this topic* that
  *Ask me* collected (**×** removes one). See [Security](15-security.md).

On a phone, a submenu (Style, Permissions) opens as a sheet over the menu.

**Several sessions at once** (computer): click a session, then Ctrl+click (Cmd+click on a Mac, or Shift+click)
another one: every session in between is selected, in the same topic, project or across them. Ctrl+click a topic or
a project selects all its sessions (again to let them go). A bar above the list then **Opens** or **Closes** them
all, archives or deletes them; the Delete key deletes them, Escape lets them go. In every confirmation window the
confirm button has the focus: Enter confirms, Escape cancels, the arrows go from one button to the other.

- **Project emoji**: the **…** menu of a project -> **Style ›** (common ones, or *Other emoji…* to type / paste any emoji). It shows before the project in the list and labels, and its Telegram threads (`🛒 acme/blog · Launch plan`). It is saved with the project folder (kept by renames, the trash and the backup).
- **Favorites**: add a session with its **…** menu (or a right-click) -> **Add to favorites**; same menu to
  remove it. A star marks favorite sessions. Favorites are saved on the server: the same on your computer,
  your phone and the installed app, and a continued session (*cont.*) stays a favorite.
- **Recent**: the most recently active sessions, favorites included.
- The view and the sort are remembered by this browser.

## Starting a session

Pick a topic, click **New session**, write your message. The topic picker shows the projects as the list does
(emoji, and their color when project colors are on), and searches as you type. Under the message box, as in every
session: the model (and its effort). The rest is a command: type `/` (`/plan` for plan mode, `/worktree` for a
[separate copy](code#separate-copy-code-mode)); what you turn on shows above the message box or as a chip under it. The session runs in the topic folder, so
Claude automatically loads the workspace, project and topic memory (see [Memory](memory)).
A topic has one new-session draft: picking, in a new session, a topic that already has one open takes you to it.

**Its title** is chosen by Claude: the start of the message shows at once, then, a few seconds later, a short title
naming the subject replaces it - *Automatisation E-ink* (**Titles written by Claude**, Settings -> Engine -> Claude
Code, on by default: one quick call to the smallest model per new session, counted in your Claude plan). If the call
fails, or with that option off, the message is shortened instead (greetings and "can you…" removed, cut on a word):
"Tu vas me créer une session d'automatisation de E-ink" becomes *Créer une session d'automatisation*. The same goes for a session started from Telegram (its thread is renamed too) and for an empty session
on its first message. A title you typed, a Telegram thread you named, or a rename made meanwhile, is never replaced. Turn it off in Settings -> Engine -> Claude Code
(**Short session titles**): the title is then the start of the first message.

## The composer

- **Enter** sends, **Shift+Enter** adds a new line.
- **Commands (`/`)**: type `/` at the start of a message, as in Claude Code: a menu lists, in three groups, the
  session's commands, the skills of this topic and project, then the other skills (a long group shows its first ones
  and **+ N more**; typing searches them all). ↑/↓ to choose, **Tab** completes, **Enter** runs, **Esc** closes.
  `/model` and `/effort` show their values next (or type them: `/model opus`, `/effort high`), `/plan` turns plan
  mode on or off, `/compact` and `/handoff` as in the session menu, `/new` opens a new session in the topic,
  `/rename New title` renames the session. These never reach Claude. A skill (`/post`, `/seo-audit https://…`) is
  sent as typed: Claude starts that skill with what follows its name.
- **Name someone (`@`)**: type `@` anywhere in the message: a menu lists, under a title each, your other sessions
  (the running ones first), your agents and, when Team is on, your Team contacts and groups (a long list shows its
  first ones and **+ N more**); type to filter, **Enter** or **Tab**
  writes `@Name`, shown as a chip in the box and in the sent message (a click opens that session or agent). A
  `/command` at the start of a message is a chip too. Nothing goes out by itself: Claude is told how to write to each one named, and does it when your
  message asks for it - "summarize this and send it to @Shop opening", "ask @Lea if the site works for her",
  "hand this to @Writer". A session receives it as a message (marked **↩ the sending session**, a click opens it),
  an agent as work handed over, a Team contact as a message in your name. Claude says in its answer what it sent.
  Sessions that keep answering each other stop after 3 sends in a row. With Jarvis on, **@Jarvis** is the first line
  of the menu: one entry that always reaches its conversation of the moment (its daily conversations are never listed
  as sessions).
- **Attachments**: drag and drop files, paste an image, or use the paperclip. Files are saved in
  `<topic>/attachments/YYYY-MM/` and their paths are given to Claude. With many files, they sit in a small
  strip of two rows that scrolls (the newest in view), so the conversation keeps its room.
- **Pasting data**: a paste that is data rather than a message - JSON, XML / HTML, CSV, a log, cookies or keys,
  any very long text that is not prose - becomes an attachment (`pasted-2026-10-29-143205.json`) instead of filling
  the composer. A prompt stays text, even a long one with commas or links. The notice that shows has **Paste as text** to undo it, and
  Ctrl+Shift+V (⌘⇧V) always pastes as text.
- **Queue**: you can send while Claude is still working. Messages wait in a card above the
  composer, with their full text, and are sent one after the other; its **×** clears them. The card shows every
  waiting message, also after a reload or on another device; one that came from Telegram, a scheduled job or
  Harness itself says so in front of its text.
- **Stop** interrupts the running turn.

**Steer while Claude works.** A message sent during a turn waits in the queue above the composer.
Click **Steer** (in the waiting-messages card) to use it immediately: the current turn is interrupted, Claude keeps everything
it has done so far (same conversation) and continues the task taking your new message into account. Commands and
sub-agents it started in the background keep running. While a sub-agent is at work, nothing is interrupted: your message is added to the task and Claude reads it as soon as the sub-agent gives its result. Once Claude has answered and only background work runs (a dev server, a watch), a new message no longer waits: it goes to Claude at once, the background work still running (it only stops when the message cannot go to the same Claude: the model, Plan mode or the permissions of the session changed meanwhile, or the message names an MCP server that was not loaded; a line in the conversation says so). Several queued messages are sent together. **Edit** puts the waiting messages back into the composer at once
(attachments included) so you can change them before sending again; if one of them started meanwhile, only the
others stay in the composer. The **×** of the card empties the queue at once too (it comes back if the server
refuses). **Stop** still cancels the turn
and the queue (background work included).
A message, and all the messages waiting behind a turn together, hold at most 4 000 000 characters in
all: a bigger text is refused ("too long") and goes as a file instead.

**Add to the task, without interrupting.** **Add to task** (in the same card) hands the waiting messages to the
task that runs, without stopping anything: Claude reads them at its next step, between two actions, and goes on
with them in mind ("only the intro for now", "also update the README"). In the conversation the message is marked
*added to the running task* (hover it for what it means). Where **Steer** cuts the current step short to make
Claude read you now, **Add to task** lets
it finish what it is doing. A voice message or a plan approval cannot be added this way: it goes at the end of the
task (or use **Steer**).

**Ask without interrupting.** **Question** (in the same card) asks the waiting messages on the side:
Claude answers about the session - where it is at, why it did something, what is left - without stopping
its task. The answer opens in a larger panel above the composer; close it with its **×**. It is not added
to the conversation and Claude's work is not affected (it answers from a copy of the conversation, read-only).
The question and its answer stay there while you visit another page, and after a reload.

**Quote part of an answer.** Select text in one of Claude's replies (or in a side-question answer) and
click **Quote** above the selection (below it on a phone). The text goes into a **Quote** card above the
composer; quote several passages if you like, and remove one with its **×** (or all with the card's **×**).
When you send, the quotes go first, as Markdown blockquotes (`> …`), followed by what you typed - you can
also send the quotes alone. Quotes are kept with the draft and shown as quote blocks in your message.
Under **Quote**, **Send to a session** puts the passage in the message box of another session you pick (it opens),
and **New session with it** starts a new session of the same topic with the passage quoted. Nothing is sent: you
write your message there. A quote looks the same everywhere: a blue bar on its left.

**Nothing typed is lost on a reload or another page.** What you type in a session's message box, its quotes and its attached
files stay saved in the browser: they are still there after a page reload, an update of Harness Maxxing or a
server restart, and while you visit another page (a dictation cut short by a change of page goes into the box). A
message being sent at the moment the page reloads comes back in the box (a notice says so)
unless the server had received it. Messages waiting in the queue are kept by the server. After an update the
page switches to the new version only once nothing is being sent or uploaded. Signing out clears them from the browser
(on a shared computer nothing unsent stays behind), and deleting a session clears its own.

**Drag from one session into another.** With several sessions side by side (mouse), drag content of one session
onto another session's column: it lands in that session's **Quote** card, the message box gets the focus, and
nothing is sent until you send it. You can drag:
- a whole message: hover it and drag its grip (⋮⋮ at the top right of a reply, next to the time of your message,
  at the top right of a tool card's output);
- a piece of text: select it, then drag the selection;
- a file: a picture or video thumbnail, an attachment, a file path in an answer or a quoted file - it is added as
  one line with its path, like **Quote** in the file's menu.

While you drag, the other sessions show where to drop; the session the content comes from takes nothing. Dropped
into another app, the content arrives as plain text (a file as its path).

## What you see

- Answers stream live (markdown, code, images). A picture from another website shows as a **Load image from …**
  button and loads only when you click it (a page Claude read cannot make the answer send data to its server);
  links to other websites open in a new tab.
- **Messages you did not type** are folded into a small card instead of a bubble, so only your own words look like
  yours: who sent it (**Message from <session>** or from Jarvis, **Message from the agent <name>**, **Scheduled job
  · <name>**, **Group <name>**, **Event**, **E-mail**, **Started by <name>**, **Command line**, **Harness**; the
  reports that come back to Jarvis are **Report #N · <session>** with *answered*, *asks you* or *failed*) and its
  first line. Click it to read the message (what is meant for you, without the instructions for Claude around it);
  the arrow opens the session, the agent or the group that sent it. What you type to an agent, on Telegram or by
  voice stays a bubble.
- **Tool calls** (reading files, running commands, editing) appear as compact cards with a title in plain words
  ("Runs the tests", "Searches “useT”", "Reads app.py") and, in grey after it, what really runs (the command, the
  file, the pattern; in full when you hover it); expand them to see input and output. Edits are shown as diffs (on a
  phone their long lines wrap, no sideways scrolling). A command that deletes or rewrites things for good (`rm -rf`,
  `git push --force`, `git reset --hard`, `DROP TABLE`…) carries a red **Deletes or rewrites** badge, whatever its
  title says.
- **Reads in a row become one line**: three or more calls that only read (files read, searches, folder listings,
  `git status`) show as "Explored 4 files · 2 searches", a click lists them. A command joins it only when every part
  of it reads: anything that writes, deletes, runs a script or sends data stays on its own card.
- **Agents and background commands**: when Claude hands work to a sub-agent, or runs a command in the background,
  its card keeps spinning, with the time it has been running, until that work really ends (✓ done, ✗ failed, ⊘
  stopped or interrupted). Expand it for where it is: its last action, the tools and tokens used so far, then the
  agent's report once it is done. While some still run, the last line of the conversation says so (**2 subagents
  running**, or **· 2 subagents** after what Claude is doing): click it to list them, click one to jump to its card. All of it comes back as it was after a reload or a lost
  connection.
- **Diagrams**: to explain how something works, Claude can draw a small diagram (a flowchart, a sequence, the
  states of something...) right in the answer. Click it to open it in the file viewer like a picture (zoom,
  fullscreen, ← / → with the other files of the conversation, **Source** for its code); hover it for **Show the
  code** and **Copy**. On Telegram it arrives as its code.
- **Git graphs**: when Claude talks about a repository, it shows the real graph of its branches and commits (read
  live); click a commit for its files. See [Git & GitHub](26-git.md).
- **Pictures and videos** named in an answer show as thumbnails under it (click to open), and **audio files** as a
  small player you can play right there (its name opens the file viewer); audio you send plays the same way. It
  keeps playing when you scroll away, switch session or open another page; come back to the message to pause it.
  **GIFs** move in the thread (up to 8 MB; a bigger one shows a still, marked GIF).
  Thumbnails follow the files: when Claude rewrites a picture under the same name, the new version shows as soon as
  the tool has run (also in the viewer).
- **Web pages**: an `.html` page of the server that Claude names in an answer runs right under it (two at most), in
  the same sealed frame as the file viewer (the page cannot reach your session); **Open** shows it full size. A page
  Claude publishes as a **Claude artifact** shows the same way under the tool's card, with a **claude.ai** button
  once it is published (see [Claude artifacts](#claude-artifacts)). Select text in the page and the **Quote** pill
  of the answers appears: the text goes to your message, to another session or to a new one.
- **Right click** a picture, a video, an attachment or a file path (long press on Android): **Open**, **Download**,
  **Quote** (adds the file to your next message as one line with its path - Claude reads it only if needed, the
  picture does not fill the context), **Send to a session** and **New session with it** (the same, in the message
  box of another session or of a new session of the topic) and **Copy path**.
- **Turn details**: the ⚙ at the end of the line under an answer -> **Turn details** shows what the turn did, in
  order: each call to the model (how much context it read, how much of it came from the cache), each tool with its
  duration, the ones that failed, then the turn's tokens and cost. **Previous turn** / **Next turn** move through
  the session, **JSON** downloads the turn. Nothing more is stored for it: it is read from the session's log.
- **Code changes**: when a turn changed files of a git repository, a button under the answer sums them up
  (**app · 3 files · +12 −4**); click it to review the diff, undo a file, commit, push or open a pull request. Right
  click one of your messages for **Revert to before this message**. See [Code in a session](35-code.md).
- File paths are clickable and open the **file viewer**: ← / → go through every file of the conversation (see [Files](06-files.md#the-file-viewer)).
- The header shows the **model that actually answered** and the **cost**. Next to the model, in the message box, the
  **compaction gauge** shows how close the conversation is to its next automatic compaction (the threshold of
  Settings -> Engine, capped by the window of the model in use): a bar with "63 % · 188k / 300k" when there is room,
  a ring with "63 %" on a phone or in a narrow column. Hover it for the tokens left. With automatic compaction off,
  it measures the model's whole window.
- A line under each answer shows the model, the time it took, its **cost**, the tokens (input → output) and the
  share of input served from cache. Hover (or tap) any of them to see what it means: the token count splits
  uncached input, cache reads, cache writes and output.
- **About the cost**: it is what the answer would cost at Anthropic API prices, computed by Claude Code. Signed in
  with a **Claude subscription** (Pro, Max or Ultra) it is **not billed** - it only shows how much you used; signed in with
  an **API key** it is billed to your Anthropic account. The tooltip says which case applies to your server.
- **Choose what the line shows**: click the ⚙ at its end (it appears on hover; always there on a touch screen),
  or **Settings → Features → Line under each answer**. The choice applies to every device; hiding the cost also
  hides the session total in the header.

## Claude artifacts

Claude Code can publish a page it wrote as an **artifact** on claude.ai (its `Artifact` tool): a link you open
anywhere, share, and comment on; Claude reads the comments back. In Harness the page shows in the thread under the
tool's card (see [What you see](#what-you-see)), with a **claude.ai** button to its published page.

Anthropic turns the tool on per account, and Claude Code offers it only when it is signed in to **claude.ai** itself:
1. Sign Claude in with the CLI on the server: in a terminal (Code mode, Ctrl+J), run `claude auth login`, open the
   link, paste the code. A long-lived token (`claude setup-token`) or an API key does not give artifacts: remove the
   one stored in **Settings -> Engine -> Claude Code** (Harness then uses the CLI sign-in, see
   [Claude authentication](11-settings-and-keys.md#claude-authentication)).
2. Let Claude Code load its options: Harness starts it without them to start faster. Set `"claude_quiet_start": false`
   in `config.json`.
3. Start a new session and ask Claude to "publish this page as an artifact".

The artifact lives on your claude.ai account, not on your server: publish only what you would share there. If Claude
says artifacts are not available, the account does not have them yet, or one of the two steps above is missing.

## Plan mode

With plan mode on, Claude **changes nothing before you agree**. It reads and explores what it needs, then
answers with a plan: goal, steps, files concerned, risks and open questions. It cannot write files or run
commands that modify anything in this mode.

- Turn it on in the session's **…** window, or with `/plan` in the message box (a new session too). The composer shows a *Plan mode* chip (click it to leave).
- Once the turn is over, a slim *Plan ready* line appears on top of the composer (waiting messages take
  its place while there are some):
  - **Adjust** (or just write): say what should change - Claude sends the updated plan. Repeat as often as
    you like.
  - **Validate**: posts *Plan validated - go ahead.*, plan mode goes off and Claude carries out the latest
    version of the plan.
  - **×**: leave plan mode without running the plan.
- Plan mode applies to every message of the session, Telegram included; validate the plan from the web
  app. Compact and hand off still work normally.

## Maxxing mode

For many sessions at once: as soon as one finishes, it **comes to the front** so you type what comes next at once.

**Beta, off by default.** First enable it for the installation in **Settings -> Features -> Maxxing mode (beta)**:
the switch, the bar and the shortcut below only appear then (turning it off there ends it in every browser).

- Turn it on with **⚡ Maxxing** at the top right of the Sessions page (**Alt+M**), or **⚡** in a session's header
  on a phone. The setting belongs to this browser.
- The session that comes to the front **replaces the other columns** on screen: it is alone on the strip, full
  width. Your columns are not lost: turning Maxxing mode off puts them back.
- A session that finishes its turn (or whose plan waits, or that stopped on an error) joins a queue. The first one
  takes the **whole width** (it slides in where the previous one was), its composer takes the focus and it
  glows briefly; on a phone it opens full screen.
- **You are never cut off**: while the session in front waits for your prompt, or while you type in any composer,
  the next ones wait. The next comes right after you send. **⏭ N waiting** shows the queue; click it to leave the
  session in front as it is and go to the next one. **⏮** (Back) brings back the session you just left (a prompt sent
  too fast: stop it or edit it there); it stays in front until you send to it again, it finishes or you move on, and
  the session that was in front goes back to the head of the queue.
- Nothing to close by hand: one session at a time, and turned off, your previous arrangement comes back (plus the
  session on screen). Drafts stay saved in their session.
- The **liquid bar** next to it (always gently moving, green to orange) is a game: over the last 10 minutes, 70 %
  the time your sessions worked rather than waited for you, 30 % how fast you answered (30 s target). Faster than that and it overflows, up to 110 %. Hover
  it for the details; it stays in this browser and starts again on reload.

## Models

Each session can use its own model (menu in the session header). Empty = the default model from
Settings -> Engine -> Claude Code. With more than one engine ready, the same menu also lists the **engines**: a
session can run on another engine than the rest of Harness, and change it like its model (see
[Engines](engines#another-engine-for-one-session)). The label always shows the model that really answered the last turn; if it
differs from your choice, a marker tells you. Each model has its own prompt cache: on a session past 50k tokens of
context, switching asks first, because the new model reads the whole conversation once without cache (Compact first
to make the switch cheap).

**Intelligence**: under the models, the same menu sets how much Claude thinks before answering - **Auto** (Claude
Code's own default for the model), **Low**, **Medium**, **High**, **Extra high**, **Max**. More thinking gives better
answers on hard work but is slower and uses more of your Claude plan; Low suits quick, simple tasks. The level stays
on the session (a hand-off keeps it) and shows next to the model name; `/effort` in the composer does the same.
A new session starts on Auto; the level can be chosen in the new-session form too.

## Compact vs hand off

When a conversation gets long, the context fills up and answers get slower and more expensive.

| Action | Effect |
|---|---|
| **Compact** | Claude summarizes the conversation, then continues **in the same session** with a fresh context seeded by the summary: your next message starts it, nothing is answered in between. The history stays visible. |
| **Hand off** | Creates a **new session** seeded with a summary of this one; the old one is archived. Good when the work changes direction. You can write in the new session right away: your message waits for the summary, then runs with it. |

**Automatic compaction** (Settings -> Engine, 300k tokens by default): when a turn ends with more context than the
threshold, Harness compacts the session by itself before your next message - a note in the conversation says so.
Long sessions then stop re-sending their whole history on every call, which roughly halves the tokens they use.
Pick a higher threshold (or Off) for a session that needs every detail of a very long exchange. A single long turn
(many tool calls in a row) is compacted along the way too, near the same threshold, instead of growing up to the
model's limit. `maxxing sessions token-report` shows, on your own sessions, what each threshold would have saved.

**Compact when you come back** (Settings -> Engine, 200k tokens by default): Claude keeps the start of a conversation
in a cache for a few minutes (up to an hour). When you write to a session that has been quiet for longer and holds at least that
much context, the cache is gone and the whole history would be re-sent at full price - so Harness summarizes the
session first (a note says "Back after 2 h: ...") and your message runs in a fresh thread seeded with the summary.
You wait for one summary turn before the reply; every turn after it is much smaller. Messages from scheduled jobs
never trigger it, nor does a session whose context is mostly what every new thread loads anyway (CLAUDE.md,
memory): summarizing it would save nothing. Pick Off to keep the full thread whatever the pause. Stop during the
summary cancels only the summary, your message stays: it runs right after, in the full thread. While the summary
runs, your message stays shown in the thread, also after a reload, in another window or on another device.

**Smart resume** (Settings -> Engine, 100k tokens by default): when you come back to a session whose cache expired
with at least that much context - or after 5 minutes or more with twice as much - Harness first has Claude summarize
the session **for the message you just sent**. The summary keeps exact what your message needs (the files, commands,
values, errors, the plan in progress or the question Claude asked), then your message runs in a fresh, much smaller
thread, with the note "Back after 2 h: Harness summarized the session ... for your message". Measured on real
returns: 38 to 67 % fewer tokens from 100k, and details kept better than with the plain summary. Below the threshold
the full thread goes on. Off = the "Compact when you come back" rule alone.

**Models with a smaller context window.** The three thresholds above are written for models with a 1M window. On a
model with a smaller one (200k for some), a threshold above *the window minus 70k* counts as that value: 130k on a
200k model, whatever the setting says. Without it the 300k threshold would never be met, and the session would only
be compacted by Claude Code itself, in the middle of a turn, each time it reaches the end of the window (about a
minute of waiting, many times a day on a long session). The note of an automatic compaction then adds "this model's
window is 200k". Nothing changes on a 1M model, and Off stays off.

## When a turn stops short

When Claude stops before the end (usage limit reached, Claude's servers down, a crash), the conversation shows one
card that says what happened in plain words. **Resume** sends "Continue where you stopped."; the model next to it
is the one of the next turn, change it to resume with another one. A limit adds a link to your usage page, and
**Details** shows the technical lines. Once you have resumed, the card stays as a trace, without its buttons. A turn
you stopped yourself keeps its plain **Stopped.** line.

A turn stopped by the usage limit of your Claude plan can also start again by itself, in the same session, once the
limit resets (plus 60 seconds by default): switch on Settings -> Usage -> **Start again after the usage limit** ->
**My sessions too** (off by default). A line in the conversation then says at what time. Send a message before then
and it is cancelled (your message runs instead). It is tried 3 times at most in a row, and not when the limit resets
more than a day later.

## Edit or delete a message that got no answer

A message you stopped before Claude answered (it shows **Stopped.** under it) can be fixed or removed. Right-click
it (long press on Android), or use the buttons next to its time (always shown on a phone):
- **Edit** (pencil): its text, its quotes and its attachments come back in the message box (before what you had
  already typed), and the message leaves the conversation. Fix it and send it again.
- **Delete this message** (bin): it leaves the conversation with its "Stopped." line; **Undo** in the notice brings
  it back.

Only the conversation shown here changes: what Claude already received stays in its own memory of the session.

## Start a new session from a message

Right-click any message (long press on a phone) - yours, even answered, or a reply of Claude - and pick **New session
from this message**: a new session of the same topic opens with the message already in its box (a reply comes as a
quote). Read it, change it if you like, and send it. **Copy** is in the same menu. A selected piece of text keeps the
browser's own menu (and the **Quote** button), a file keeps its own menu (Open, Download, Quote, Copy path).

## Notify, archive, delete

The **…** of a session (or a right-click on its header, a long press on a phone) opens its window: the
*Plan mode* and *Notify me on Telegram* switches (they apply at once), then **Compact context**,
**Summarise & restart**, **Open topic folder in Files**, then on a computer the column actions (**Detach**, **Stack**,
**Layout**), and **Archive** / **Delete** at the bottom.

- **Notify me on Telegram** (in the session's **…** window; a small bell next to the topic while it is on): when a turn that did not come from Telegram ends, a short message rings on Telegram - in the
  session's thread, else in the main chat (reply to it to continue the session). See [Telegram](telegram).
- **In the browser**: Settings -> **Alerts** -> *Notify me when a session finishes* shows a
  system notification when the tab is in the background (a small banner with **Open** otherwise),
  with an optional chime. A failed turn is notified too; scheduled jobs are not. **Test** checks that
  it works in this browser. Unread answers show a green round counter in the sidebar, on the Sessions tab of a phone and
  the tree, red when one of those sessions ended in error; it can pulse until you read them (*Pulsing badge*).
  Settings -> Features -> **Badges** -> Sessions hides the counter of the sidebar and of the Sessions tab.
- **On your phone, even with the app closed**: Settings -> **Alerts** -> **Mobile notifications** -> turn on
  *Notify on this device* (the browser asks for permission once). Every turn of yours that ends then rings on that
  device - "Harness has finished", the session title and the start of the answer - and a tap opens the session; the one
  you are looking at stays quiet. **Send a test** checks it; the list below shows the registered devices and removes
  them. It needs the app served over HTTPS (as for installing it); on iPhone and iPad add it to the Home Screen first.
  Nothing goes through Google or Apple but an empty "wake up" - the text comes from your own server.
  The same devices also ring for what the Notifications feed says that cannot wait: a request waiting for your OK
  (an agent or a session asking to run a command, an e-mail waiting to be sent...) and the alerts - warnings and
  errors such as a job that failed, an unusual spend or a site down. On Android and on a computer the request comes
  with **Allow** and **Deny** in the notification itself; on an iPhone a tap opens it. A request too long to be shown
  whole can only be denied from there. *From the Notifications feed* chooses **Requests and alerts**, **Requests
  only** or **Nothing**.
  To keep one session quiet on your phones, turn off **Mobile notifications** in its **…** window (or untick it in
  the new-session form); the switch shows once a device is registered.
  Click a counter - running or finished, in the sidebar or on a project / topic of the tree -
  and the session tree shows only those sessions, unfolded (the matching counter above the list lights up; a click on a
  project or topic still folds it, until the filter changes). **Open all** opens them next to the columns already
  open; the first button of the filters (the layers) brings the whole tree back. The **Sessions** link
  itself brings back your last layout.
- **Mark as read / Mark as unread** (the menu of a session in the list or the second bar, a long press on a phone):
  the dot and the counters of its topic, project and of the sidebar follow at once. A session marked unread stays
  so until you open it.
- **Mark all as read** (the double tick at the top of the list, when sessions are unread; also in the menu of a
  project or a topic, for its sessions only): every unread session is read at once, as in the Agents list.
- **Archive** hides a session from the list without deleting it: it goes under the **Archived (N)** row of its
  topic, which unfolds on a click. An archived session untouched for **90 days** goes to the trash during the night (still
  restorable from it for 30 days); favorites, running sessions and separate copies stay. Settings -> Trash ->
  *Archived sessions* changes the delay or turns it off (*Never*).
- **Delete** stops a running turn and removes the session files.

## Search

**Ctrl/⌘+K** (or the search bar at the top of the sidebar, a search icon when it is folded) is the one search of the app.
Sessions come first: your last sessions before you type, then the sessions whose title holds what you type, then
the pages, settings and commands. It finds:

- **sessions**, by their title and by what you and Claude wrote;
- with Agents on, every **agent** and **agent group** by its name (and its project, topic or members), and what
  was said in the groups' conversations;
- **memory** (`memory.md`, `CLAUDE.md`), **tasks** (title, notes, labels) and the **content** of the
  text files of the workspace (markdown, code, config…), plus file and folder **names**. Every `memory.md` /
  `CLAUDE.md` is always found; in a very big workspace each topic gets its fair share of the other files, and
  data files (`.json`, `.csv`, `.xml`, `.svg`) are left out, as are links to files outside the workspace. New files show up within 10 minutes, memory at once;
- pages, settings, topics and actions.

Type a few words in any order: a word of 3 letters or more may be the start of a word ("fac" finds
"facture"; 2 letters find that word only), accents do not matter, and the best matches come first with the
matched words highlighted, one line per session. A session whose title matches no longer hides the other
sessions that match. A very common word ranks its newest matches. A message is searchable a second after it is
written; edited files within half a minute.

Chips above the results narrow them to one type - **Sessions** (with the topics), **Agents** (agents, groups and
the runs of the agents), **Tasks**, **Files**, **Memory**, **Settings**, **Docs**, **Commands** - with the number
found for each; only the types that found something show. **Tab** / **Shift+Tab** goes from one chip to the next,
a click on the chip picked goes back to **All**. **All** shows a few lines of each type, then **See the N…**
opens that type's chip, which searches further in that type only.

## Sessions from Telegram and crons

Telegram conversations and Claude cron jobs create normal sessions (marked with their source).
A Telegram session can be continued from the web UI and the other way round.

## Keyboard shortcuts

| Keys | Action |
|---|---|
| Ctrl/⌘+K | command palette |
| ? | list of shortcuts |
| Ctrl/⌘+\ | show / hide the sidebar |
| Shift+P | presentation mode (hides sensitive data on screen) |
| G then D / S / F / , | go to Home (the dashboard) / Sessions / Files / Settings |
| G then J / A / T / M / E / I / B | go to Jarvis / Agents / Tasks / Team / E-mail / Infra / Git, for the pages that are switched on |
| Alt+T | switch between Tabs and Zones (Sessions page) |
| Alt+M | Maxxing mode on / off (Sessions page, once enabled in Settings -> Features) |
| Ctrl+J | terminal under the session on / off (once Code mode is on in Settings -> Features -> Sessions, see [Code in a session](35-code.md#terminal)) |

## Good to know

- Each turn runs in its own systemd unit (`maxxing-<id>`): it survives a server restart.
- Claude Code keeps transcripts for ~10 years (`cleanupPeriodDays` is set to 3650), so old
  sessions can always be resumed. If a transcript is missing, a fresh Claude context is started
  automatically and a note is shown.
- The commits and pull requests Claude makes carry no AI credit (no `Co-Authored-By` line, no
  "Generated with" signature): `attribution` is set to empty in Claude Code's `settings.json`, unless
  you already chose something there (`attribution` or `includeCoAuthoredBy`).


**Fold all / Unfold all folders** (tree layout, in the **Display** menu of the session list): folds every project and topic as soon as something is open, and unfolds everything when all is folded.
