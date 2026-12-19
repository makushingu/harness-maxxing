# Changelog

All notable changes to Harness Maxxing. Versions follow semantic versioning (the alphas of 2.0.0 are below).
`maxxing update` prints the lines added here since your installed version.

## Unreleased

New:
- **Talk to your computer or phone.** In a voice mode call, the new screen button lets the voice see one of your devices and use it while you talk: with a cloud voice, ask "click Send", "scroll down" or "open Notes" and it does it itself, and hands anything longer to the session as before; with the local voice, short phrases ("scroll down", "a bit more", "next tab", "go back", "type see you tomorrow", in English or French) are done at once, without a round trip to the session. Same checks as Claude's own actions (Control mode, paused, in your hands), listed in Recent actions.

Fixed:
- **Memory:** a line written by the memory review ends with the date of your workspace's day (Settings -> General) instead of the server's: a line written just after midnight in Paris on a server in UTC no longer carries the day before.
- **Usage:** The sidebar and Windows layout follow the focused session's engine and model. ChatGPT subscriptions show Codex usage over five hours and a week, with reset times on hover. OpenRouter keys with a spending limit show the percentage used.
- **Engine accounts:** `maxxing engines accounts` now tells when a usage limit ends ("limit reached, back at 14:05") in the time zone of your workspace (Settings -> General), the hour the conversation gives, instead of the server's clock.
- **Engine accounts:** when a session switches account on the usage limit, its note ("Work reached its usage limit (back at 14:05)", "the first one is back at 14:05") now gives the hour in the time zone of your workspace (Settings -> General) instead of the server's clock.
- **Backup:** a backup whose message holds an unusual line break character (a file name with a Unicode line separator in a "secret found" error) no longer disappears from the backup history at the next run, and the health check no longer reports the backup before it as the last one.
- **Agent groups:** renaming a topic or a project no longer loses a group message that holds an unusual line break character (often in a text pasted from a web page or a PDF).
- **PDF:** `maxxing pdf` works again on a server whose own Node.js is older than 22 (Debian 12 ships 18): it prints with the Node.js Harness installs instead of failing with "WebSocket is not defined".
- **The history of a session cannot be torn by a concurrent write.** The runner's events went through a plain append while the server's notes take the log's lock: a very long line could be cut in half by a note landing in between, and the lost event was never reported.
- **A power cut no longer erases a session's information.** The session file was renamed before its bytes were on disk, so a cut at the wrong moment could leave the session missing from the list while its history was still there.
- **A session deleted with its topic no longer comes back.** Deleting a topic while one of its sessions was finishing a turn could bring that session back in the list, next to its copy in the trash.
- **The end of a turn no longer waits for the system log.** Repairing a dead turn asked `journalctl` (up to five seconds) while holding the session's lock: every write of that session waited behind it.
- **A session on another server can no longer hang on a memory file.** A `memory.md` that is a pipe blocked the turn for ever, and one that is a link could send any file of the server to the other machine: both are read with the same guards as everywhere else now.
- **A worktree keeps the skills of its folder.** A session running outside the workspace (a copy of the repository) lost every project skill: only the global ones were offered.
- **The engine never reads a skill through a link.** Settings refused a linked `SKILL.md` ("a link could read any file of the server") while the engine followed it - the two disagreed on the same file.
- **A memory import that no longer exists is named in the log.** It used to be dropped in silence, and the turn started without its memory with nothing saying why.
- **A session on another engine no longer fills the disk with its tool calls.** Only Claude Code's calls were shortened: a session writing a big file kept the whole file in its history for every call, and the nightly compaction never shrank it. Every engine's calls are shortened as they are written now, and the compaction catches the older ones too.
- **Claude sign-in:** the date and time a stored Claude sign-in ends, shown in Settings -> Engine, the bell and `maxxing doctor`, are now in the time zone of your workspace (Settings -> General) instead of the server's clock. The time of the last sign-in check in `maxxing doctor` too.
- **Messages waiting in a session run again after a crash.** When a turn process died (server reboot, out of memory), the messages queued behind it stayed there until you wrote again - and one held behind a summary disappeared from view entirely. The session now starts them by itself.
- **A message sent while the logs are being compacted is no longer dropped.** The compaction held the session off without announcing itself, so the runner gave up in silence and the message was never sent. It now waits for the compaction instead.
- **A steer that arrives as a turn hands over no longer cuts the next turn.** The next turn could be interrupted on its very first line with "Interrupted to take your new message", although nothing was steered at it.
- **A voice message that fails to transcribe now shows its own error.** It kept the previous turn's result, and that previous turn was reported as ended twice.
- **Backup:** an image or another binary file (a screenshot in an extension's folder) no longer blocks the backup as if it held a password: random bytes after "pw:" or "pass=" are not one any more. A password written in text is still caught.

## 2.3.0 - 2026-12-18

New:
- **The Harness Browser gets a real window.** The browser is now a real Chromium window on a virtual screen of the server, watched and driven inside Harness (noVNC), instead of a windowless browser and its live view. Nothing to choose: profiles, sign-ins, exits, Claude's tools and limits stay the same. Claude's request and **Hand back to Harness** stay in a bar under the screen, always at the same place; copy and paste, files for the page and full screen are there, and the browser always takes the size of your window; the window is framed in its project's colour and shows its profile and the session using it, so you always know whose sign-ins you are in; up to three sessions of a profile are watched at once, and Claude writes the link of its screen when it needs you. The screen (Xvfb, x11vnc, noVNC) is installed with the browser; on a server set up before, Settings → Browser shows **Install** (or `maxxing browser setup`), and until then the browser runs as before. Thanks to MatisseMoni.
- **Claude can act like a person on sites that resist.** When a button ignores a click or a site refuses a field filled at once, Claude can ask for that one action to be done as a hand does it: the pointer travels along a curve, a click is a press held a moment, a drag is carried, fields are typed key by key. Slower, only when needed, no setting.
- **Text typed with real key presses.** In the Harness Browser, `type_text` now presses a real key for each character (capitals, accents and emojis included), so the fields that listen to the keys (search boxes with suggestions, codes, chats, rich editors) take what Claude types. Claude can also ask for it when it fills a form. Thanks to MatisseMoni.
- **Claude gives several files, and big ones, to a page.** In the Harness Browser, `upload_file` now takes up to 20 files of Claude's own folder at once, up to 2 GB each (a video for a post), and works on the button that opens the file window as well as on the file field itself: the window never opens, it is filled. Thanks to MatisseMoni.
- **Another engine for one session.** With more than one engine ready, the model menu of a session (and of a new session) now lists the engines above the models: pick Codex, OpenCode or another one for this session only, and change it later as you change its model. The next message runs on it, the new engine is given what was said before, and coming back goes on with the previous engine's own thread. The engine of Settings -> Engine stays the default of everything else (agents, scheduled jobs, Jarvis, Telegram). Also from a terminal: `maxxing sessions new ... --engine codex`. See the page Engines of the documentation.
- **Pinned messages in Team.** Pin an important message of a chat (its menu -> **Pin**): it stays at hand in a bar under the chat's name, for every member. A click on the bar shows the message and goes to the next pin; the list button shows them all, with **Unpin**.

Fixed:
- **Browser:** a sign-in made in the last minutes before a browser goes to sleep, is stopped or the server restarts is kept: the browser now closes itself properly and writes it first.
- **Browser:** testing a SOCKS5 exit whose proxy answers very slowly says that it did not answer in time, as for an HTTP proxy.
- **"Continue with Google" windows reach Claude's session, and sites no longer say "You are offline".** In the Harness Browser, the sign-in window Chromium opens by itself after such a button now belongs to the session that clicked it, instead of the person's browser where the session could not see it. Pages also stopped believing the browser was offline, which made some sign-in buttons do nothing. Thanks to MatisseMoni.
- **Links that open an application no longer block a page.** In the Harness Browser, a link such as `mailto:` or an app's own address (`tiktok://`, `zoommtg:`) is now cancelled and the page stays as it is. In a browser with a window, Chromium answered with its own "Open xdg-open?" window, which Claude could neither see nor close. Thanks to MatisseMoni.
- **Files:** a shortcut (symbolic link) whose target was removed shows in its folder again, so it can be renamed or deleted from the page.
- **Webhooks:** the times of a store hook's CSV export and of `maxxing webhooks list`, `calls` and `data` are in the time zone of Settings, as on the page, instead of the server's.
- **Webhooks:** a call whose event name holds a NUL character runs the script instead of failing, and a NUL in a hook's command or folder is refused when it is saved.
- **Mail server:** the first domain added can be removed like the others (the server's mail name does not depend on it); only the last domain stays, and the server's own notices go to a domain that still has a mailbox.
- **Signal:** an unreadable signal.json no longer wipes the linked account.
- **Signal:** two attachments without a name in one message no longer overwrite each other.
- **Signal:** saving the settings of a registered number no longer asks Signal for a new SMS code.
- **Signal:** a thumbs up on an older message no longer answers the pending choice.
- **Signal:** a mention of Harness no longer flattens the line breaks and indentation of the message.
- **Signal:** no longer shown connected when signal-cli does not answer or no longer knows the account.
- **LINE:** a reply rich in emojis is sent whole (in a second message) instead of losing its end.
- **LINE:** a mention of a bot whose name has an emoji no longer eats the first character of the command.
- **Grok:** reading its version no longer changes HOME for the whole server.
- **Grok:** an error without details is shown instead of crashing the turn.
- **Grok:** a decompression that takes too long is a failed install with a message, not a crash.
- **Grok:** a refused model switch fails the turn instead of answering with the old model, and the cost uses the model that answered.
- **Vibe:** a reinstall that fails keeps the version that worked.
- Other engines get the approved MCP servers of the folder's .mcp.json even before Claude Code ever ran.
- **MCP auto-load:** a server whose name has punctuation (tools.prod) is loaded again in the topics that used it.
- **Engine skills catalogue:** descriptions on several lines are read, and skills started only by /name are no longer offered to other engines.
- **Copilot:** an MCP tool whose input has a command is shown as that tool, not as a shell command.
- **Grok, Qwen and Vibe:** a web search is shown as a web search with its words, not as an empty web fetch.
- **Mail server:** the SPF check applies the first matching term, so an exclusion of this server is no longer shown as OK.
- **Mail server log:** a delivery the other server deferred with the word reject is shown as waiting, not refused.
- **Mail server:** logs --tail above 200 shows every event asked for.
- **Mail server CLI:** logs, uninstall, domain remove, box remove and password, and alias set and remove answer in JSON with --json.
- **Mail server CLI:** a domain written with a final dot works with mailserver dns.
- **Mail server:** uninstall puts back the configuration as it was before the latest install, not as it was before the first one.
- **Mail server:** Exim or Sendmail installed after an earlier mail server of Harness is detected again before an install.
- **Mail server:** uninstall starts again the mail services that were running before and enables only those that were enabled.
- **Mail server:** a failed restart, reload or Postfix setting is reported instead of being ignored.
- **Mail server:** uninstall --purge says which data could not be deleted instead of announcing it all deleted.
- **Mail server:** the certificate links are updated one at a time, so two open tabs no longer cause a passing error.
- **Engine fallback:** when an engine refuses a turn before it starts, the next engine gets the original message and its files.
- **Engine fallback:** an entry with its own model is checked against that model's provider key, not the engine's default model.
- **Engine fallback:** an entry whose model its engine does not run is refused, and never runs on that engine's default model instead.
- **engines model / favorite CLI:** saving one engine's setting no longer puts back old settings of the other engines.
- **engines favorite:** adding a favorite when the list is full is refused with a message instead of being dropped silently.
- **Engine accounts:** a new account gets a name no other account has, and accounts use refuses a name shared by several accounts.
- memory-review learn --write no longer overwrites a skill that already exists: it is skipped and listed.
- **memory-review:** run --json, apply, undo and reject exit with an error code when they fail.
- **devices add:** warns when the pairing address only works on the server itself, and takes --url for the address devices reach.
- **Providers:** a key limited to some topics is no longer suggested, since it cannot be selected.
- **telegram mode simple:** the CLI says how many threads Telegram really deleted, and which could not be.
- **hub keys / hub claude:** an account that did not get the change is reported and the command fails.
- maxxing hub without a sub-command shows the status instead of crashing.
- **Accounts:** when Incus does not answer, the shared folder is reported as not removed instead of passing for already gone.
- **Accounts:** a disk limit Incus failed to set is an error and is no longer recorded as applied.
- **macOS:** cleaning the caches never removes the folder of a running program whose path has a space, nor anything when ps fails.
- **macOS:** the server log shown keeps its long lines whole.
- **Discord:** a slash command reaches Harness before a message sent right after it.
- **WhatsApp:** a bridge install cut in the middle is tried again at the next start instead of being taken for done.
- **team send:** a file that cannot be copied is reported with a message instead of a Python trace.
- **Engines:** two installs of the same engine (page and CLI) no longer run at once and break each other's download.
- **Doctor:** the Claude sign-in check uses Harness's own Claude folder and accepts Claude Code running through a connected provider.
- **Browser:** removing a profile from the CLI also erases its journal.
- **Browser:** testing a device exit from the CLI says to test it from the page instead of reporting it down.
- **Community and themes:** the install command to run again is shell-quoted and keeps --force, --source and --kind.
- **Accounts:** the name update is refused by the form, like the server does.
- **Accounts:** the host bar warns when the memory given is over the real memory, not a rounded one.
- **Accounts:** leaving the new account form before the answer no longer jumps to the account.
- **Accounts:** two keys deleted from the vault can be unticked from the organization again.
- **Accounts:** saving limits, name or domain sends only what was changed here and keeps what was typed during the save; limits wait for the account to be created.
- **Windows layout:** closing the Files window, or a project that moves it to another folder, asks before unsaved edits are lost.
- **Windows layout:** a session of another project opened from a link shows up even before the workspace is loaded.
- **Windows layout:** adding a widget while the desktop's widgets could not be read no longer removes the others.
- **Presentation mode:** the tooltip of a desktop folder and the project color preview no longer show a real project name.
- **Windows layout:** a maximized window dragged down and dropped back at the top fills the desktop again.
- **Windows layout:** a desktop widget resized with a quick move follows the pointer to the end.
- **Browser:** the session line no longer offers to close the tabs of a profile that has stopped.
- **Browser:** the x of an agent run's browser line only hides it, it no longer closes the tabs another run of the agent is using.
- **Browser settings:** Add a profile opens from an already open page, a deleted connection says so instead of loading forever, and an agent's window stays on its browser after handing back.
- **Browser:** an exit's old test result is no longer shown after its settings change.
- **Browser:** a Proxy connection can be added again, its address is asked before it is created.
- **Browser:** the live picture of a browser whose last tab was closed no longer shows the closed page.
- **Browser:** pasting more than 100,000 characters into the live view says the text was cut.
- **Files:** a video replaced at the same path shows its own sound, length and qualities, not the old file's.
- **Files:** Auto plays a ready copy of a video instead of showing an error when the copy it would pick failed.
- **Files:** a video copy refused because the conversion queue was full is asked again a little later.
- **Files:** a spreadsheet with more sheets than can be shown says some sheets are missing.
- **Files:** editing a file that mixes Windows and Unix line breaks says saving will write them all the same way.
- **Changes:** Restore puts back only the files an undo or a revert changed, joins only undos of the same session, and a failed undo says so.
- **Changes:** Commit and push always runs the repository's verification first, even one just added in another tab.
- **Changes:** Commit, push and open a pull request no longer pushes to the default branch when it is not main or master.
- **Changes:** a verification that fails after a commit from the Uncommitted view is shown, with Push anyway.
- **Changes:** Ctrl+Enter during a commit no longer starts a second one, and a proposed message no longer replaces what was typed meanwhile.
- **Changes:** the commit message being written is kept when a file is opened to read it.
- **Changes:** the link to what a commit takes keeps This turn in the view selector.
- **Changes:** a diff still too long once shown whole says so instead of keeping a Show all button that does nothing.
- **Backup:** a nightly backup that could not be scheduled is shown with Retry, and the last run's result is cleared when the repository changes.
- **Settings:** security, signed-in browsers, backup, project packs and import show the error with Retry when they cannot be read, instead of loading forever.
- **Devices:** the terminal of a device takes the window's size even when it was resized while connecting.
- **E-mail:** the security chosen for a port no longer depends on the ports typed before it.
- **E-mail:** All mailboxes says when empty mailboxes were checked, or why a check failed, instead of never checked.
- **Mail server:** a reverse DNS that could not be checked is shown as not checked, not as set.
- **Mail server:** adding an alias that already exists asks before replacing its recipients, and deleting one asks first, listing the aliases that go with it.
- **Mail server:** DNS records published only in part are reported as an error, not as added.
- **Mail server:** removing a domain says when Cloudflare kept some of its DNS records.
- **Mail server:** the journal keeps its filter chips when the chosen kind has no event left after a refresh.
- **Import:** Cancel is disabled while an import is being applied, since it can no longer stop it.
- **Import:** the session that finishes an import starts in the general inbox, not in another project's inbox.
- **Agents:** importing an agent file names its folder after the last file picked, unless a name was typed.
- **MCP:** the connection dialog no longer shows the sign-in of a server opened before under another server's name.
- **MCP:** the Connect button in a chat signs in to the server of that session's folder when two topics have a server of the same name.
- **Agents:** the MCP servers offered in an agent's settings are only those its runs can load.
- **Local models:** Copy the key copies it in one click, and a key renewed or revoked elsewhere is no longer shown.
- **welcome:** the page scrolls on phones, the Continue button of a long step is reachable.
- **Voice settings:** switching between Groq and OpenAI clears the key typed for the other engine.
- **App updates:** a tab no longer reloads in the middle of an upload when another tab switches version, and a tab opened on the first visit picks up later updates.
- **Share to the app:** two shares made in a row both reach the app, the second no longer erases or mixes with the first.
- **Update button:** 'Updated' only once the new version answered its health check, and an update that never reports back offers to try again instead of spinning forever.
- **Session tree:** a plain click made while a multi-selection loads is no longer overridden, and archived sessions are left out of a multi-selection.
- **Notifications:** 'Mark all as read' waits for the list of the chosen source, so an event not shown yet stays unread.
- **Welcome:** a UTC time zone you chose is kept when you come back to the language step, not replaced by the browser's.
- **Welcome:** a step whose data cannot be loaded says so with Retry (and Skip on the profile step), and Back during a slow save no longer jumps ahead.
- **Welcome import:** Back and Skip wait while an import is applied, and Continue after an import goes straight to the next step.
- **Welcome summary:** with another engine than Claude, the summary shows that engine's connection instead of 'Claude connection: to do'.
- **Welcome:** linking Telegram marks the messaging step done at once.
- **Messaging settings:** a failed refresh no longer wipes the forms and what you were typing.
- **Screenshot tool:** 'Whole session' captures the session on screen (not a hidden tab), says when the start of a session could not be loaded, and Enter on Cancel cancels.
- **Session options:** the menu scrolls in a low window and follows the window size, and presentation mode hides session titles, artifact file names and the topics of a key.
- Text boxes grow again when they get narrower, so no line of a draft is hidden.
- **Key fields:** pasting the rest of a multi-line key after its first line keeps the line break.
- **Install on your phone:** the QR code uses the public address when the page is open on localhost, instead of an address the phone cannot reach.
- **Infra mail:** Refresh is no longer overwritten by an older answer arriving after it.
- **Themes and Updates settings:** a list that cannot be loaded says so with Retry instead of looking empty, and Reload in Themes also refreshes the 'changed' badge.
- **Settings:** the active section is scrolled fully into view in a long list, and confirming a word typed with an input method no longer opens a section.
- **Status line:** 'agents have news' counts agents, not their unread results, and a quota window past its reset is no longer reported as used up.
- Closing a session just created no longer flashes the new-session form while it slides away.
- Right-click menus stay open when another area of the page scrolls by itself (a conversation receiving output).
- **Time zone list:** the UTC offsets follow a daylight saving change while the app stays open.
- **App icons:** flags and keycap emoji (1️⃣, #️⃣) are accepted as an app's emoji.
- **German, Spanish and Chinese:** the avatar choices that had the same name now have distinct names.
- **Cloud voices:** saying 'stop' also drops the request not handed over yet, and a request is sent in the language just detected.
- **Cloud voices:** a session's answer or a tool result arriving while the connection opens or renews is delivered once it is up, and Gemini no longer sends the microphone to a connection not set up yet.
- **Gemini voice:** words transcribed just after the model hands a request over go with that request, not with the next one.
- **Wake word:** it can always be switched off, even while the phrase field holds an invalid phrase.
- **Voice mode:** voices still to download cannot be picked while another voice installs, so the chosen voice is never left uninstalled.
- **Listen:** Japanese inside a code block no longer disables Listen.
- **Listen:** a reading that stops partway now says so.
- **Terminal:** a network cut no longer drops the tab of a terminal still running on the server, it reconnects.
- **Terminal drawer:** 'Close all' asks first when it would close terminals of other sessions, the drawer closes when its last shell exits, and 'Send the selection' follows the active tab.
- **Welcome projects step:** Continue waits for the list of packs (with Retry if it fails), Back waits while packs are added, and a retry does not add a pack twice.
- **Feature switches:** two quick clicks can no longer save the opposite of what is shown.
- **Messaging app setup:** changes typed while a save runs are kept.
- **Phone:** the Sessions button of a task project opens a session of that project, not the last session seen elsewhere.
- **Team chat:** links ending with a closing bracket of their own (http://[::1], .../items[1]) keep it.
- **What's new:** after a big update it shows every version received, and a changelog that failed to load says so and is offered again.
- **Themes:** the theme in use follows the changes Claude makes to it without a page reload.

## 2.2.0 - 2026-12-16

Changed:
- **No more license key.** Settings -> About, the welcome steps and the installer no longer ask for or show an Enterprise key; the `maxxing license` command is gone. Nothing changes for you: Harness Maxxing installs and updates from GitHub as before.

New:
- **Harness Maxxing is now open source, under the GNU AGPL v3.** Free for everyone, companies included, in one entity or many: use it, change it, share it, sell services around it. A modified version that you share or host for others must share its source code. The names "Harness Maxxing" and "Makushingu" and their logos stay protected: a fork needs its own name (TRADEMARKS.md). Settings -> About and the License page of the docs say what changes.
- **Claude artifacts and web pages in the thread.** A page Claude publishes as a Claude artifact (Claude Code's `Artifact` tool, on claude.ai) now runs under its card, with a **claude.ai** button to the published page; an `.html` page of the server named in an answer shows the same way. The page stays sealed from your session, and text selected in it gets the **Quote** pill of the answers. Artifacts need Claude signed in to claude.ai on the server and `claude_quiet_start` off: Sessions -> Claude artifacts in the docs.
- **Accounts: several people on one server.** A new page (Settings -> Features -> Accounts) gives each person a Harness of their own on your server, in a separate container with the processor, memory and disk you choose. You decide what every account may use, give them keys or a Claude connection, show your own product name and logo, and update them all from your Harness. A shared folder, off by default, can be read and written by your Harness and every account. [Show me](#show:accounts)

Fixed:
- **Harness Link 0.3.0 on Android.** The phone app of Harness Link 0.3.0 was still the 0.2.0 app; it is now the real 0.3.0, signed with the same key (installed phones update over it).
- **Changes view: a file with a tab in its name shows its real line counts** instead of +0 -0.
- **The installer no longer stops when Anthropic refuses the server and you chose another engine.** With Codex, OpenCode or another engine, a Claude Code download refused (a country Anthropic does not serve, a blocked address range) only warns and the installation goes on; the dependency updates no longer retry it either. A refused download is now named as such (403) instead of "not reachable", with a hint when IPv4 works.

Fixed:
- **A Team summary is no longer paid for on almost nothing.** "Joined" or "left" lines and deleted messages no longer count toward the two messages a summary needs, and the summary's message count leaves them out.

Fixed:
- **Team summaries no longer miss a contact's messages when their clock is late.** "Since the last summary" now goes by when the messages reached you, so what a contact wrote just after a summary is in the next one.

## 2.1.2 - 2026-12-16

New:
- **Usage of your local models.** Local models -> **Usage** shows what each model did over 7 or 30 days: requests, tokens, speed, errors, minutes of audio, per day, per model and per caller (each API key, or Harness itself for dictation and the voice). Handy to see which tool uses what and which model is never used.
- **A period for the usage.** Settings → Usage → Tokens now shows the period you pick: today, 3, 7, 15 or 30 days, last month, everything, or any days in a calendar (one click = one day, two clicks = a range). A click on a bar of the daily chart shows that day alone. The totals, costs, engines, the table and its CSV / JSON follow the period.
- **Harness Link with several Harness Maxxing.** A computer or a phone can now be paired with more than one server: pairing a new one adds it instead of replacing the first. At each start Harness Link asks which one Claude should use (Enter = the last one used); on the phone, a list when the app opens and a **Switch Harness** button. `harness-link use` / `harness-link forget` pick or remove one.
- **Italian and Portuguese.** The interface, the Telegram and messaging apps' messages, the notifications and the agent templates now also exist in Italian and Brazilian Portuguese. Pick yours in Settings → General (or on the sign-in screen).
- **Frame Maxxing for videos, music and sound.** [Frame Maxxing](https://github.com/makushingu/frame-maxxing) (the `fm` command) is installed with the other tools: a film written as one HTML page with its own score, sound effects, voice and captions, checked and measured (loudness, flashes, black frames, cuts) before you see it; it also edits your own footage. Each finished render lands in the Notifications feed with a link that opens it in Files. Videos are still made with Remotion by default (`maxxing video new DIR`); Claude uses Frame Maxxing when you ask for it by name, for music, sound effects, captions or an edit of your footage (`maxxing video new --fm DIR`).

- **OpenCode Zen and OpenCode Go.** The key of your OpenCode account can now be chosen in Settings → Providers, for OpenCode Zen (paid as you go) or the OpenCode Go plan, and used by the OpenCode and Maxxing Code engines. OpenCode also takes the other providers Harness lists: Groq, Cerebras, Together AI, Fireworks AI, Deep Infra, NVIDIA, Z.AI and MiniMax, with their plans.

Changed:
- **The real time under each answer.** The time shown under an answer now counts from your message to the end, sub-agents and background commands included (it could say "4 s" after 20 minutes), and the running timer no longer starts again when you add a message to the turn.
- **Smoother E-mail page.** Mailboxes, folders and messages come in one after the other; a mail you archive, move or delete slides out while the others move up, and new mail slides in. A message opens with a soft fade (on a phone it slides in from the side, and the list comes back the same way). The compose window closes gently, and Cc / Bcc, attachments, flags, the unread dot and the mail server page animate too. Nothing moves when your system asks for reduced motion.
- **Steer no longer stops a sub-agent.** When you steer while Claude waits for a sub-agent, the sub-agent finishes its work and your message is read right after its result, instead of the sub-agent being cut short.
- **Team has its own sound.** A Team message now rings a short bubble instead of the two notes of a finished session, so you hear which one it is.
- **Team opens the newest chat on a phone too.** Arriving on the Team page on a phone no longer shows an empty "Choose a chat" screen: the most recent chat is open, as on a computer, and **☰** shows the others.
- **The right model under each answer.** When Claude handed work to sub-agents running on another model, the model shown under the answer could be the sub-agents' one (for example Sonnet for a session on Opus). It now always shows the model of the session itself.
- **The anonymous count sees an update right away.** After an update, the server sends its new version within a minute instead of at the next daily signal, so the version counts of the installations stay current.
- **Dependencies updated** (minor and patch versions only): web (@tanstack/react-query 5.108.4 -> 5.108.6, lucide-react 1.84.0 -> 1.88.0, vite 8.4.0 -> 8.4.1, @vitejs/plugin-react 6.3.0 -> 6.3.1, tailwind-merge 3.7.1 -> 3.7.3, the @radix-ui and @fontsource-variable packages) and server (fastapi 0.165.0 -> 0.165.2, httpx2 2.16.2 -> 2.18.0, huggingface-hub 2.5.0 -> 2.6.0, opentelemetry-api 1.45.2 -> 1.46.1, ctranslate2, filelock, idna). **Tools updated:** Scrapling 0.5.3, Remotion 4.0.548, uv 0.13.13, Claude Code 2.1.332; your server moves to them by itself after the update.
- **Dependencies updated** (minor and patch versions only): web (lucide-react 1.88.0 -> 1.91.0, react-router 8.5.3 -> 8.5.4, vite 8.4.1 -> 8.4.2, @tanstack/react-query 5.108.6 -> 5.108.7, @codemirror/view 6.44.2 -> 6.44.3, the @radix-ui and @fontsource-variable packages) and server (fastapi 0.165.2 -> 0.168.0, uvicorn 0.55.0 -> 0.56.0, uvloop 0.23.0 -> 0.24.0, huggingface-hub 2.6.0 -> 2.7.0, protobuf 7.36.2 -> 7.37.0, httpx2 2.18.0 -> 2.18.1, ctranslate2, filelock, hf-xet, idna). **Tools updated:** Scrapling 0.5.4, Remotion 4.0.549, uv 0.13.15, Node.js 22.24.0; your server moves to them by itself after the update.

Improved:
- **Faster agents on a phone.** An agent's page draws its 40 newest messages first and the older ones as you scroll up (a long conversation froze the screen for seconds); it slides in when opened. In the Space view a room has at most 3 desks per row, so two rooms sit side by side on a computer or a tablet. The background loading of the other pages waits while you touch the screen.
- **Open sessions on a phone, simpler.** Pick one of the two ways with the Tabs / Zones button of the session's header. **Tabs**: the row of tabs is replaced by a **tabs button** at the top right (a square with the number of open sessions): one tap drops a menu of them under it, to show one, close one or start a new one; a swipe while you read never changes the session. **Zones**: the sessions lie side by side and follow your finger: swipe left or right to drag the next one in, while the top bar stays still and larger dots show where you are. Swipes from the very edges of the screen are left to the phone (going back).
- **Smoother sessions.** On a phone a session that comes on screen (from the list, the tabs button or after closing one) slides in under the still top bar instead of jumping, the menu of tabs drops in and its number bumps when it changes; on a computer a tab that opens grows in and a tab you close folds away.
- **Subscription or API key: what each one cost.** Settings -> Usage -> Tokens has two new blocks: **Subscription cost (OAuth)**, the value at the API price of the turns your plans paid (Claude, ChatGPT), and **Real API cost (keys)**, what each API key really cost (OpenRouter, Anthropic API...), with the tokens of each one. Turns from before this version are counted by their model and engine.
- **A tighter Apps panel on a phone.** Four apps per row with larger icons, instead of three with wide gaps; the icons take a light tint of the accent colour.

Fixed:
- **A full audit of Harness Maxxing.** About 200 bugs found by a complete review of the code are fixed: e-mail and mail server (a mail sent twice, a domain removal that could cut all mail, aliases lost), Harness Link (pause, the right server for allow / deny, a file sent to a computer replaced only once complete), sessions and separate copies, agents (no extra paid turn after a usage limit retry, a budget refused for a model without a known price), scheduled jobs, webhooks, backups, the installers, Telegram, the Harness Browser and many screens of the interface (a budget field no longer saved as 0, drafts and attachments no longer lost, settings changed elsewhere no longer overwritten).
- **The memory review changes the right line.** When a memory held a longer line that began like the one to replace or remove ("Deploy with make and ssh" above "Deploy with make"), the review rewrote the longer one, and **Undo** of a removal did not bring the line back. It now takes the exact line, and Undo puts it back.
- **The right number of files to commit after a rename.** A renamed file whose old name had a space in it ("my notes.txt") counted twice in the Changes view and on the Git page; it now counts once.
- **A community package report says when its list is partial.** When a package has more findings than the report lists, its summary now says how many are shown out of how many were found (the most serious first; the counts include them all).
- **A restore keeps an emptied backup list.** When every extra pattern had been removed from the backup list in Settings → Backup, restoring that backup put the default patterns back, so the next backups sent files you had taken out. The empty list now comes back as it was saved.
- **One odd model in a price catalogue no longer hides every cost estimate.** When OpenRouter's or models.dev's public catalogue listed a model with an unexpected price field, the whole price list was thrown away: no cost estimate for any model until the next try, and a Codex turn could not count its cost at all. That model is now skipped and the others keep their prices.
- **The summary of an automatic compaction no longer looks like the answer.** When a long session is summarized, the summary folds into the "Summary requested" row (a click opens it) and the session list keeps the preview of the real last answer: the session no longer seems to have stopped on a summary.
- **No more negative costs on OpenRouter's routers.** A model with no fixed price in OpenRouter's catalogue (`openrouter/auto` and other routers, listed at -1) counted as a negative cost, which lowered the usage totals and an agent's spend. Such a model now has no estimate, like any unknown model.
- **A restored script stays executable.** Restoring the memory backup brought a skill's or an extension's script back without its executable bit, so a skill that runs `./scripts/run.sh` failed with "permission denied". The backup now keeps the bit and a restore puts it back, also on a script whose text had not changed.
- **Claude accounts no longer get mixed up.** When a session started before a switch renewed its sign-in afterwards, it could replace the sign-in of the account you had just chosen. Each renewed sign-in now goes back to its own account.
- **Push with a token of Settings → Keys.** When a repository's own credentials are refused on push (an `https://github.com` remote), each GitHub token of Settings → Keys is now tried, as the docs said; it is passed to git for that push only, never written into the repository.
- **An agent rule with a quote or a backslash now applies.** A rule such as refuse a command containing `rm -rf "/srv/data"` or `C:\Temp` never matched, because it was compared with the action written in an escaped form; it now refuses that action like any other rule.
- **A notification posted again with the same `--dedupe` key no longer counts twice in a group.** With `--group`, a repeat folded into the group's notification forgot its key, so a script or webhook sending it again raised the count (x3 instead of x2); the key is now remembered and the repeat ignored.
- **Renaming in a closed second sidebar.** With the second sidebar not pinned (shown over the page on hover), renaming a project, a topic or a mail folder in place no longer loses the name being typed when the pointer leaves the list: the list stays until the rename ends.
- **A scheduled job that could never run is now refused when you save it.** A command or prompt holding an invisible
  NUL character (pasted from a binary file or a terminal) was saved, then failed on every run with "embedded null
  byte"; you now get a clear error right away.
- **Backups no longer stop on the product's own lines of a customization.** The memory backup could fail every night
  on "secret-looking content" that was only in the product's lines shown around a change (test fixtures,
  translations). A customization is now checked on its message and the lines it adds.
- **Security: sandbox, Git, files, memory, backups and packages hardened.** Sandboxed sessions on every engine stay inside their walls, repositories and files under the files root are more tightly contained, memory reviews and backup restores follow stricter rules, and community packages, imports and voice uploads are checked more strictly.
- **A turn stopped by the 5-hour limit starts again after the reset.** Claude Code's message "You've hit your 5-hour limit · resets …" was not recognised as the usage limit (the hyphen in "5-hour"), so the sessions and agent runs it stopped were not started again by themselves.
- **Every message sent to an agent during the usage limit starts again after the reset.** An agent kept only one retry: a second message sent to it while it waited for the reset took the place of the first one, which was never carried on. Each stopped conversation now starts again, one after the other.
- **Token counts no longer miss part of a turn.** A turn in which you sent a new message while Claude was working ends more than once, and only its last part was counted: Settings -> Usage showed about 20 % fewer tokens than were used (the cost was right). Every part counts now, and the counters of older sessions are taken again from their history once.
- **No more dots on every app on a computer.** The Apps panel marked each app of the sidebar with a blue dot, read as an unread notification; it is gone (the app's menu says whether it is in the sidebar), and the real counters (agents, Team, notifications) now show there as on a phone.
- **Short session titles in the tabs bar.** A tab whose title has one or two letters kept the width of a long one, with an empty gap after its cross; it is now as wide as its content.
- **A new schedule turns a one-time job into a repeating one.** `maxxing cron edit ID --schedule "0 9 * * *"` (or `maxxing agents cron AGENT --job ID --schedule`) on a job set to run once printed `changed: schedule` but kept the date and threw the schedule away. The job now repeats on the schedule you give.
- **A theme can no longer leave unreadable text.** When a theme's text color failed on one surface (the sidebar) after passing on another (the background), only the text color went back to the built-in one, leaving the built-in text on the theme's background (for example dark on dark). Every pair is now checked again until all read well.
- **Shadows with a hex color in a theme.** A theme shadow such as `0 4px 12px #e5e5e5` or `0 1px 2px #fff` was refused as "not a valid shadow" whenever its hex color had a letter in it; it now applies.
- **A mail dated in UTC shows the right time.** A mail whose `Date` header ends in `-0000` (what many scripts and servers send) or has no time zone was read in the server's own time zone, so on a server outside UTC its date, the date an agent reads and the quote line of a reply were off by the difference (an hour in Paris).
- **Accented text sent from a mailbox with an accented name.** When the mailbox's name had an accent (José), a mail with accented text was sent as raw 8-bit without telling the server (`BODY=8BITMIME`), and without switching to 7-bit for a server that does not take 8-bit: such a server could refuse or garble it. The name no longer matters, only the address.
- **Removing a mail domain keeps its subdomain's records.** With both `example.org` and `shop.example.org` on the mail server, removing `example.org` also deleted on Cloudflare the MX, SPF, DKIM and DMARC records of `shop.example.org`, which then stopped receiving mail. Only the removed domain's own records go now.

## 2.1.1 - 2026-12-06

New:
- **Special characters of your own.** The frog, the big brain and the giga chad move to their own tab, **Special**, of an agent's Name and look. Its **+** asks Harness for a new one: describe it (a robot, a cat, a pumpkin head...), a session draws it as pixel art. It stays on your server, kept by updates and backups, for every agent; the x of its tile removes it.

Improved:
- **A clearer character editor for agents.** Name and look now shows the character large, then its parts in six tabs (hair, face, skin, outfit, accessory, special), side by side on a computer; each choice shows the part alone (the haircut, the face, the accessory) instead of a whole small character. More choices: 6 outfit colours, 2 skins plus 4 alien and robot skins (green, blue, purple, grey), 3 haircuts, 5 hair colours, 2 faces and 6 accessories (top hat, bow, halo, flower, mustache, beard). Existing agents and project colours do not change.
- **Reorder the tabs.** In Tabs mode, drag a session's tab (on a phone: press it, then move) to put it elsewhere in the bar; the columns of Zones follow the same order.
- **A lighter sessions list.** The display menu (the sliders icon) is gone: **Sessions only**, **Favorites** and **Recent** are now chips next to *All* above the list: one list of sessions instead of the tree, only your favorites, or only the latest sessions (20 at a time, **See more** under them); the *running* and *unread* counters also show one plain list of those sessions instead of the tree; the sort of Sessions only moved to Settings -> Appearance -> **Sessions list**, and the list keeps one button to fold or unfold every folder, before *Mark all as read*. **New project** is in the menu of any project. The *One level at a time* layout is retired: the list is the tree, or one list of sessions.
- **New session like every session.** The model sits under the message box, as in any session; the rest is a command (`/plan`, and the new `/worktree` for a separate copy, whose options show once it is on), so the page is just the topic, an optional title and the message box. The topic picker shows the projects as the list does, with their emoji and color, and searches as you type.
- **Titles written by Claude by default.** A new session gets a short title naming its subject a few seconds after its first message (one quick call to the smallest model, counted in your Claude plan; Settings -> Engine -> Claude Code turns it off). If you had turned it off yourself, it stays off.

Fixed:
- **Mail server: the right certificate right after the install.** When the real certificate of the mail name arrived during the install, the IMAP server kept showing the temporary one (or the one of a previous mail name) until the next daily check, so mail apps refused to connect. It now switches at once.
- **No more dot on every app of the phone.** On a phone, the Apps panel showed a pink dot on each app, read as unread notifications: it marked the apps that are in the sidebar, which a phone does not have. It is now shown on a computer only.
- **The search no longer freezes the computer.** On a big workspace (many topics, agents and sessions), typing in the search (Ctrl+K) could block the browser for several seconds at every key once the results came in, and freeze a modest computer. Every key now answers at once, and the search opens faster (with nothing typed it lists the pages and actions; settings, topics, agents and docs come with the first letter).

## 2.1.0 - 2026-12-06

New:
- **Messaging apps: one place per session, as on Telegram.** Settings -> Messaging -> an app -> Conversations now offers **Threads** and **Mirror** besides **Simple**: every open session of the last 30 days, web UI sessions included, gets its own place, renamed with the session, closed when you archive it (or send `/close` in it) and opened again if you delete it by hand, plus *Crons*, *Alerts* and *Notifications* places for the reports. Mirror also copies the turns made elsewhere (the web UI, Telegram, another app) into the session's place, and a session's bell rings there. A place is a private channel, a forum post or a thread on Discord, a private channel or a thread on Slack, a group on Signal, a room of a private space or a thread on Matrix, a post or a channel of a team on Teams (option *Session places*). WhatsApp, LINE and WeChat have no threads and no private groups for bots: they keep one conversation, where Mirror copies each turn and a reply continues the session. An existing Discord bot needs **Manage Channels** (open the invite link again), a Slack app the new manifest (reinstall it), a Teams app the new package (see the Messaging apps page of the docs).
- **Session places grouped by project.** On Discord (places `channels`) every project gets its own private category, its sessions' channels inside, named without the project; on Matrix (places `rooms`) a space per project inside "Harness Maxxing". The jobs, alerts, notifications and Jarvis places stay in "Harness Maxxing". Places made before are moved and renamed (the same channel or room, history kept), and a project category or space no open session uses any more is removed. The other apps have nothing a bot can group places in (see the docs).
- **Screenshot.** Settings -> Features -> Screenshot adds **Screenshot** to the Help menu (the ? at the bottom of the sidebar): point at a part of the page (the wheel or Up / Down takes the bigger or smaller part around it), click, and it is downloaded as a PNG. **Whole screen** takes what is on screen; **Whole session** the whole conversation, earlier messages loaded first (a very long one comes as several images). Everything happens in your browser. Off by default.
- **Eight more messaging apps besides Telegram.** WhatsApp (official Cloud API, or your own number by QR code), Discord, Slack, Signal, Microsoft Teams, Matrix, LINE and WeChat: in Settings -> **Messaging** (and at install, where the Telegram step now lets you pick your app), each one is set up in a few fields, then linked with a code you send to the bot. You talk to Harness from there as from Telegram: a reply continues a session, `/new`, `/sessions`, `/open N`, `/stop`, files and voice notes; alerts with their buttons (Allow / Deny), job reports, server problems and agent results land there too, each switchable. Two-step sign-in can be answered from any linked app (off by default; Telegram stays the default). Everything is off until you set it up. `maxxing messaging status|link|test|restart|on|off`; `maxxing doctor` checks them.
- **Your own mail server.** Mailboxes on your own domain, hosted on your server, free and without limit: open E-mail -> **Host a mailbox**, type your domain, press Install. Five sections then: **My mail server** sums up receiving and sending side by side, with recommendations under them (Harness tests whether your hosting provider lets mail out; if not, it tells you to ask your provider to open port 25 and tells you when the machine cannot receive mail at all (no public address); **Domains** connects a domain (the DNS records are added for you when it is on Cloudflare, or copied in one go); **Mailboxes** creates one in a click, each with the settings of a mail app, on the E-mail page at once; **Aliases & forwards**; **Settings** with a log you can read, one line per message. Debian and Ubuntu. [Show me](#show:mailserver)
- **The Apps panel.** The grid of dots at the bottom of the sidebar (first in the dock of the Windows layout) opens every page of Harness and every page extension as tiles, with a search, like the app drawer of a phone, with no edit mode: drag apps to reorder them (with a finger too: press, then move), sort them into groups with a title that the sidebar shows (the dock of the Windows layout follows it too), and right click (or long press) an app to add it to the sidebar or take it off (Settings -> Features now only turns pages on and off; Settings itself can be added too) or give it another icon: one of the icon set, an emoji or an image of your own, shown everywhere. Extensions get a section title in the sidebar. [Show me](#show:apps)
- **Docker apps in Infra.** Ask Claude "install Uptime Kuma" (or n8n, Umami, Vaultwarden...): it writes the app's compose file from its official docs, Harness checks it against fixed rules (no port open to the internet, pinned versions, data in the app's own folder, a memory limit, no access to the rest of the server), runs it and gives it its own HTTPS address. The new **Docker** section of Infra lists every container of the server, grouped by app, with its state and memory; an app installed this way gets **Start / Stop / Restart** and **Logs** buttons, and **Create a page**: the app shows inside Harness, as a page of the sidebar. `maxxing infra docker install` installs Docker the safe way; `maxxing infra app add|list|status|logs|page|remove`.
- **A tab bar on phones and tablets.** The bar at the bottom opens Jarvis, Sessions and Agents in one tap, with their counters; **Apps** opens every other page, the search of everything, the updates and the server's status (health, CPU, memory, disk, your Claude plan, theme, help). ☰ at the top left now opens only the list of the page you are on; tapping the tab of the page open does the same. The bar sits low like an app's, just above the iPhone's home indicator, and steps aside while the keyboard is up. On a computer nothing changes. [Show me](#show:tab-bar)

Improved:
- **Zones: two stacked sessions left alone go side by side.** When the other sessions close and only two sessions stacked one above the other remain, they move side by side, each on half of the screen (the top one on the left).
- **Shorter status messages.** The line at the bottom of the sidebar is a few words now ("Weekly quota out by Monday", "Disk at 90%") instead of a sentence cut in the middle. The button that loads a new version of the interface just says **New version** (a click reloads, as before). Server problems are one short sentence; the rest (the exact error, what to do) is folded under **Details** in the problems window, and is the body of the notification.
- **Search in Settings.** A search field at the top of Settings (of the list on a phone) finds a section by its name, its description or a word of what it holds ("password", "telegram", "timezone"); Enter opens the first one. Settings -> Keys gets a filter too: by name, note or topic.
- **The Style menu of a project is only its emoji and its color.** The look of colored projects in the list (Soft, Band, Edge) is set in Settings -> Appearance only.
- **Quotes look the same everywhere, and go to any session.** A quote has the same blue bar in the message box, in the sent message, in the file viewer and in the Send dialog. A picture, a video or a file (right click) and a passage of a document of the file viewer can now be sent, like a passage of a reply, to the message box of another session (**Send to a session**) or of a new session of the same topic (**New session with it**).
- **Comments on a document are quotes now.** In the file viewer (a file opened from a session), the selected passage shows the same **Quote** pill as a reply: with your note, it goes into the Quote card of the session's message box, the file it comes from on its last line, and leaves with your message. The separate tray of comments under the document is gone.
- **Maxxing Code engine: almost everything Claude Code does.** With Maxxing Code as the engine, the model now sees the pictures attached to a message, "Add to task" works, effort levels are offered (low to max), the topic's agents can be called as sub-agents, and every permission mode is available: Ask (Allow / Deny before an action, as with Claude Code), Default, Accept edits and Plan mode (the plan comes back as the answer, you validate it as usual). A question it asks you shows as an approval card: Deny with the answer (its label or number) as the reason. Side questions work too, with Maxxing Code 0.6.0 or later.
- **Infra: a page per resource instead of a side panel.** Clicking a site, a database, a container, a domain or a server now opens its page in place of the list, with the same blocks for every type: Details, Manage, Linked to, Organize and Ask Claude, under its name with Open, the repository and the dashboard. A Docker app's logs show in the page.
- **Windows layout: the desktop arrives.** When you switch to the Windows layout or load the app in it, the top bar comes down, the dock rises with its buttons one after the other, the folders and the widgets settle, and the windows you had open arrive from the back to the front one, right after the logo of the loader lands. Off when your system asks for less motion.

Fixed:
- **Apps closes with a swipe down on phones**, from its top too (the search bar, the grab handle now shown), not only from the apps.
- **Phones feel like an app.** The interface holds still: the header stays on screen while you type (Jarvis, an agent, every page, like a session), a finger dragged on the tab bar, a header or an empty area no longer moves the whole page (only lists, chats and fields scroll), and a tap or a long press on a button, a tab or a row no longer flashes grey, selects its text or opens a link preview.
- **Red alerts only for real problems.** The red ⚠ badge of an agent in the Agents list no longer counts its notices (a memory bullet it added, its schedules changed): only a failed run, a limit reached or a broken agent. The health warning "Processor full" now comes only when the interface or your sessions and agents actually wait for the processor, not when background work (a video render, a build, `maxxing heavy`) keeps it busy while they go first. A service caught in the middle of a restart is no longer reported as down; one still starting after 2 minutes is.
- **Reading an agent's failure notification clears its failure.** Marking the "run failed" notification as seen (in Notifications, on Telegram, or with Mark all as read) now also removes *Last run failed*, the **!** bubble and the red screen from the agent's card on the Agents page; a newer failure shows again, and the run stays failed in its Activity.
- **Themes: installing a theme twice at once, or while a browser lists the themes, no longer shows it as missing.** The installed theme is read back while the install still holds its lock, and a theme read while its folder is being swapped is no longer kept in the cache as broken (reported in #199).
- **Windows layout: the project buttons are a filter, they no longer change your open sessions.** Each project space used to keep its own set of open sessions, and the Sessions window reopened the session it showed the last time: switching to the Windows layout could bring back sessions closed days ago, which then stayed open in the other layouts and on your other devices. Now the open sessions are one list, the same in every layout and on every device: a project's space only keeps the sessions of other projects off the screen, and they come back where they were with *All* or when you leave the Windows layout.
- **Zones: a session dragged by its grip drops on the lower session of a stack too, and splits its own stack.** Dropping on the lower of two stacked sessions did nothing; dropping a stacked session beside itself now takes it out of the stack. The orange line no longer runs along the dragged session itself, and a session alone shows none over itself.
- **Devices: big files copy to and from a computer on a slow connection.** A file was sent in 4 MB pieces: on a slow upload one piece took more than 20 s, the computer could not answer the server's ping meanwhile and the link dropped mid-file, again and again. Pieces are 512 KB now, and a link that drops during a copy no longer ends it: once the computer is back, the copy goes on where it stopped. Commands on Windows answer in UTF-8 (accents were garbled), a tool call made while the server restarts waits for it instead of failing, and `send_file` / `get_file` reach a folder linked into the workspace from another disk.
- **A very long line no longer freezes Harness while secrets are hidden from it.** A line of tens of thousands of characters such as `a.b.c.…` (a log, an approval, a key check output) made the server hang for seconds; it is now handled in milliseconds.
- **`maxxing doctor` no longer stops when Claude Code is behind its latest release.** It crashed on that check instead of saying an update is available.

## 2.0.1 - 2026-12-04

New:
- **The automatic update no longer stops at your customizations.** When a new version needs this server's customizations adapted, the automatic update (Settings -> Updates) now opens the *Update with Harness* session by itself: Claude adapts them, then updates, or says in the notifications what waits for you (once per new version, at most every 3 days; `"auto_update_adapt": false` in config.json to be told instead). Before, it waited for a click, and on beta it said so only once per version number. On a server already behind, `maxxing update --with-harness` does it in one command.
- **Quote a reply into another session, or start a new one with it.** Select text in a reply: under Quote, *Send to a session* puts it in the message box of the session you pick (with what you already typed there, nothing is sent), *New session with it* opens a new session of the same topic with the quote. The pill stays whole on screen, on a phone too.
- **Give Claude a secret without it ever seeing it.** When Claude needs a token, a cookie or a password on one of your devices, its request card can show a password field: the value goes straight to Settings -> Keys under the name Claude asked for, and Claude is only told it was saved. Before, a secret read on the screen could end up written in a command, and so in the session's log.
- **An agent's schedules changed by another session: you are told, and can undo it.** The feed says which schedule changed (or was removed), how, and by which session, with an Undo button. Your own changes and the agent's own are not reported. New `maxxing cron show|edit|delete`: Claude changes one field of a job instead of rewriting the whole jobs file, where two sessions at once lost a change without an error.
- **`maxxing agents check` sees a role and schedules that disagree** (the role says "every hour" or "at 20:30", no schedule does), and you can hide an item you know about: `--ignore path_missing:/srv/old`.
- **Agents: `maxxing agents check` warns about rules that drift.** An agent whose memory is very long (read at every run) or whose schedule message carries its own rules gets a warning: those rules are not updated with its role and end up contradicting it.
- Settings -> Engine: every engine now shows the logo of the company behind it (Anthropic, OpenAI, Google...).
- **A new engine: Maxxing Code** (beta), the open source coding agent made by Harness's maintainers. Settings -> Engine -> Maxxing Code -> *Install*, then choose a key in Settings -> Providers: it works with OpenRouter (free models included) and many other providers. It reads your folders' CLAUDE.md, memory and skills as they are, applies your deny rules itself in every mode, and reports the real cost of each turn. New key providers in Settings -> Providers for it: Groq, Cerebras, Together AI, Fireworks AI, Deep Infra, NVIDIA, Z.AI (and its Coding Plan), MiniMax (and its Token Plan).
- **When the engine stops, another one carries on.** Settings -> Engine -> *If the engine stops*: a list of engines (Codex, OpenCode with a local model, Claude Code on another model...) tried in order when a scheduled job or an agent run stops on its engine's usage limit or an API error. The engine that takes over is given what was said before and finishes the task; the run's report and the agent's result are its own. Each job (*If the engine stops, carry on with*) and each agent (`fallback` in its settings) can have its own list. Your own conversations never move to another engine. Off by default (empty list).
- **Wake word.** Settings -> Voice -> Voice mode -> *Wake word*: say a phrase of your choice ("Hey Harness", in any language) and the voice mode of the open session starts, hands free; what you say right after the phrase goes to the session. It listens only while a Harness tab is visible and hears with this server's own Whisper (local dictation): nothing leaves the server and nothing is kept. Off by default.
- **Run a topic on another server.** A topic's ⋯ menu -> *Run on a server* (Infra page on): its sessions and scheduled jobs run Claude Code on a server of Infra over SSH, in a folder of that server (a GPU machine, a client's server): the files stay there, you follow and steer the work here as usual. *Test* checks the connection, the folder and Claude Code there. The server uses its own Claude sign-in unless you choose to send yours; no other key is ever sent. Full access or Accept edits only (the sandbox, the approvals, the browser and the devices stay on the Harness server). `maxxing infra remote TOPIC SERVER FOLDER`. Off by default.
- **Chains of tasks.** A task can wait for others (*Waits for* in its sheet). Starting the first one starts the chain: each next task starts its own session, on a copy of the same repository, as soon as what it waits for is done; a wait of more than 24 hours is said in the notifications. *Split into smaller tasks* asks Claude for a list of smaller tasks with their order, created only once you accept. And under *Hold the merges*, the new option *Then merge by itself* merges what is verified and reviewed, so a chain can run from the first click to the last merge.
- **Run a scheduled prompt only when there is something to do.** A Claude cron job (an agent's schedule too) takes an optional *Run only if…* command: a shell check run first, without Claude. Exit 1 skips the run at no cost (no session, no notification, *Skipped* in the history); exit 0 runs the prompt with what the check printed added to it.
- **Agents that run alone: their readiness.** An agent's profile says *Ready to run alone* or *N problems*, each with its fix: keys its role uses that it does not get or that are missing from the vault, MCP servers it uses that are not set up or may be missing in a run, the browser or devices off, files its role cites that are gone or in a temporary folder, a role too long, and its last 7 days (runs ok and failed, time limits hit, requests waiting). From the terminal: `maxxing agents check [<agent>]`.
- **MCP servers pinned per agent.** Settings -> Protection -> *MCP servers in every run*: those servers are loaded in each of its runs and conversations, whatever its topic used lately. Its conversation can only ask you for one, like a key.
- **Key checks.** A key of the vault can get a check command (Settings -> Keys, or `maxxing keys check-set`), run once a day with the key as `$NAME`: a failure posts one notification naming the agents that use the key, so an expired token is found before a run fails.
- **Every page in a window.** New layout Settings -> Appearance -> Layout -> *Windows*: the interface becomes a desktop, with a dock at the bottom instead of the sidebar and each page in its own window. Keep your sessions beside your agents, drag a window against an edge to give it half of the screen, minimize it into the dock. It is only a layout: the same pages, nothing loads again, every extension and setting works the same. The layout is now the first choice of Appearance, with a small drawing of each one; phones keep theirs.
- **Project spaces, folders and widgets on the desktop** (Windows layout). The top bar now has one button per project: pick one and your windows stay where they are while Sessions, Agents and Tasks show that project only (with the sessions you had open in it) and Files goes to its folder. The desktop shows your projects as folders (a project's topics in its space): double-click one to open it in Files. Any widget of the dashboard can be put on the desktop, moved and resized. The top bar also shows the processor, memory, disk and your Claude usage at all times.
- **Arrange the dashboard on the grid itself.** Drag a widget by its title to move it, pull its right edge to make it one, two or three columns wide: it is saved at once, no separate list any more. *Edit layout* adds the buttons to hide a widget, to move or resize it without a mouse, and shows the hidden ones under the grid.
- **Your computer lends Harness more than its screen.** Each device in Settings -> Devices now lends more: Screen and Browser exit as before, and three new functions for computers. **Terminal**: Claude runs commands and copies files on your computer (with your rights, every command shown in the Harness Link window), and you open a terminal on it from Harness. **Compute**: `maxxing video render` renders the video on your computer instead of the server. **Models**: the AI models of your computer (Ollama, LM Studio...) show in Local models and answer with its graphics card. Each device has three **modes**: **View only** (Claude looks), **Power** (Harness also uses the computer's models, renders and connection) and **Control** (Claude also clicks, types and uses the terminal). Everything is on in Harness Link while it runs; `harness-link deny terminal` turns a function off on the computer itself. On a phone, the Harness Link app gets switches for Screen and Browser exit. Update Harness Link on your computers to use them. [Show me](#show:device-functions)
- **Update Harness Link in one click.** When a newer Harness Link exists, the device's row in Settings -> Devices has an **Update** button: on a computer that is on, its Harness Link window asks you to type `update`, then installs the new version and restarts by itself (`harness-link update` does it from a terminal). A phone or an older version is added again instead.
- **Several screens: Harness Link follows your active window.** No more screen to pick in Settings -> Devices or in Watch: on a computer with several screens, Claude sees the screen of the active window, follows an app it opens on another screen, and can look at any other screen when it needs to. Its clicks go to the screen of the picture it just took, even if you move a window meanwhile. Watch shows the same screen as Claude while it works, and your active window otherwise. Needs Harness Link 0.2 (Update button); an older one keeps the Screen menu.
- **Faster renders on your computer.** `maxxing video render --device` sent the project file by file and waited for each one: on a distant computer most of the time went in waiting, not rendering. Harness now sends the project packed and compressed, only the files your computer does not have yet (Harness Link keeps them, at most 1 GB), several pieces at a time, and brings the video back the same way. Harness Link also downloaded the browser of the render again for every video: it now keeps one. A 5-second video that took 2 min 24 now takes about 10 seconds. A render cut by a lost connection no longer leaves files behind on the computer. Needs Harness Link 0.2 (Update button).
- **Livelier dashboard widgets.** Activity shows tiles with icons, today's tokens with a 14-day curve, each session with its project's emoji and colour and a moving *Running* pill. Tasks shows a ring of what you finished this week with a bar per day, the due date of each task (red when late) and its priority. **Server** and **Claude usage** become one card, **Server and usage**: the usage of the engine you use in round gauges (your Claude plan, your ChatGPT plan with Codex, the credits of an OpenRouter key), then CPU, memory and disk as bars. Memory backup and Telegram get tiles with icons. Extension widgets can use the same pieces (curves, rings, chips, pills).
- **The built-in Shopify widget is gone.** It only worked with Shopify and stayed hidden on most dashboards. Want your shop's sales on the dashboard (Shopify or any other platform)? Ask Harness for a widget: it builds one for your store. Shopify webhooks and notifications are not affected.
- **Devices: fewer screenshots in the context.** Each action on a device answers with a picture of the screen (about 1,400 tokens), and a long task filled the context in minutes. Claude may now skip the picture of an action when the next step is already known (a click followed by a wait, keys typed in a row); Harness refuses any click at a position until it looks again, any typing after a click it did not see, and more than three actions in a row without a picture.
- **You see when Harness compacts its context.** When the context filled up in the middle of a long task, Claude Code summarized it for up to a minute with nothing on screen but *Working…*. The thread now says *Compacting the context…* until it is done (and says so if the compaction fails); Harness's own summary between two messages shows the same line.
- **Agents keep working when something is missing.** A run that lacks a key, a site, the browser or a device asks you for it once (`maxxing agents need ... --why`: an Allow / Deny card with its reason, nothing changes until you allow), then does the rest of its work instead of stopping with *waiting for the owner*. Its next run is told your answer.
- **Agents come back later by themselves.** `maxxing agents later <agent> 20m "check the render"` schedules one run of the agent with that instruction (5 minutes to 7 days): for a video still rendering or an ad still under review. Pending follow-ups show under *When it works* on the agent's profile, with a button to cancel; budget, runs per hour and approvals apply as for any trigger.
- **Agents ask you to review their work.** An agent that made something you may want to see before it goes out (a video, a post, a mail draft, a design) runs `maxxing agents ask <itself> "Publish this?" --file out/video.mp4` and ends its run. You get a card in its thread, in Notifications and on Telegram with the files (pictures, video and audio players, the start of a text), its buttons (*Approve* / *Redo* or its own) and a comment box. Your answer starts its next run with your choice and comment, within its budget and limits. A request waits up to 7 days; at most 10 wait per agent; they count in its *waiting for you* badge.
- **Agents: their role changes in a traced way.** `maxxing agents teach <agent> "rule"` adds a dated rule of yours to an agent's role, from any session or from its conversation. Its runs can now propose a better role (`maxxing agents propose-role`): a card shows the reason and the lines changed, with Apply and Refuse; nothing is written until you apply it. Every change keeps the previous role (the last 20 versions, **History** on its Profile, `role-history` / `role-restore`). The daily memory compaction proposes a shorter role for agents whose role grew too long or contradicts itself.

Changed:
- **Jarvis has its own icon.** A hub linking three points (Jarvis in the middle, your sessions and agents around) replaces the sparkles, in the sidebar, the Jarvis page, mentions and chips.

Fixed:
- **Chromium on ARM servers (aarch64).** `maxxing deps update` said Chromium had failed although it was installed, and the Harness Browser and Remotion renders did not find it: the ARM build lives in another folder (`chrome-linux-arm64`), now found. A failed install in `maxxing deps` (Chromium, uv, Python, Node.js, Claude Code, Scrapling, Remotion) also shows the start of its output, not only its end (often a progress bar).
- **Files of a waiting message open in the viewer.** In the card of the messages waiting to be sent, the file paths of a message and its attached files (a picture, a video, a sound) are links that open the file viewer, like in the conversation. Before, the card only said "1 file".
- **Claude writes its short notes in your language.** The notes between two tool calls could come in English in a conversation held in another language.
- **A file that fails to upload now says why.** The "Upload failed" notice of a session or an agent now shows the reason given by the server (for example "Not enough free disk space on the server"), instead of only the file name.
- **Agents: the page no longer crashes on a filter.** Clicking a state filter of the agents list (*Active*, *Running*, *Unread*), or clearing it, could crash the page with "Minified React error #311".
- **Less CPU while sessions run, however many you keep.** The server used to re-check every saved session each time one of them changed and every 2 s while a turn ran, so its background work grew with your history (about 6 % of a core with 8,000 sessions). It now looks only at the sessions that changed and the ones running: about 1 %, and the same with 800 or 8,000 sessions.
- **Merge gate**: every new commit of a reviewed branch is reviewed again by itself (not only after changes were asked); a pull request that conflicts with its base is shown and held as such; caches left by tests (`__pycache__`, `.pytest_cache`, `node_modules`...) no longer make a folder "not clean" for the verification, and a folder with uncommitted changes is named instead of "no folder is on that commit"; review sessions leave the sessions list once they gave their verdict and their copies are always removed.
- **The browser line of a session closes for good.** Its **x** only hid *1 tab of this session open* in that page: the line came back on a reload or another device as long as the tab stayed open, and did nothing at all while Claude was using the browser. The x now closes the tabs of that session (your sign-ins stay); while Claude is using them it hides the line until Claude uses the browser again.
- **Zones: the session you place stays in sight.** Putting a session in a zone of a layout (its grip's picker, or a drop on the layouts bar) could leave it off screen when the sessions do not all fit: the strip now scrolls smoothly to show it.
- **Clearer message when an update is not signed yet.** `maxxing doctor` and `maxxing update` no longer point to `gpg --import` (the publishers' keys are SSH keys): they say your version keeps running and the update goes through once the publishers sign it.
- **Video tools: two known vulnerabilities closed.** The Remotion install now uses `ws` 8.23.1 (was 8.21.0, memory exhaustion through pong replies, GHSA-37g9-w4hg-h9qr) and `cross-spawn` 7.1.2 (was 7.0.6, command injection on Windows, GHSA-ghv9-86vm-4v8m). Remotion pins `ws` exactly, so the template overrides it until Remotion moves. Neither was reachable from outside on a Harness server; your server moves to the new versions by itself after the update.
- **Opening an agent reads its errors.** The red badge of an agent in the list (its alerts: a failed run, a memory change to check) stayed after you opened it, and even *Mark as read* left some of them. Opening the agent or one of its runs, its menu's *Mark as read* and *Mark all as read* now clear it; its requests still wait for your answer.

## 2.0.0 - 2026-12-02

First version out of alpha. From now on a fix raises the last number (2.0.1) and a new feature the middle one (2.1.0).

New:
- **Local models: your own AI models, with an API key, from anywhere.** A new *Local models* page (Settings -> Features, off by default) shows every model running on your server by use: text, vision, search (embeddings), images, dictation and voice, whatever runs them (Ollama, LocalAI, llama.cpp, LM Studio, vLLM..., and Harness's own Whisper and Piper). A session installs what is missing in one click, picking the engine and the models that suit your machine (slower without a graphics card, and the page says so), and the page gives one address and an API key that work from any app that speaks the OpenAI or Anthropic API, images, transcription and speech included: your laptop, your phone, n8n, a script. Free, and nothing leaves your server. Add a key per app and revoke it when you want; the default key is also in Settings -> Keys as `LOCAL_MODELS_API_KEY` for your sessions, jobs and scripts. `maxxing local-models` does the same from the terminal.
- **A color for each project in the sessions list.** Right-click a project in Sessions (or its **…**) -> **Style ›**: its emoji and its color (12 colors, hue and intensity, at random or none), applied at once while the menu stays open. The project gets a colored band and its topics a light tint, in three looks chosen in the same submenu or in Settings -> Appearance -> Layout (soft, band, edge); the Agents page uses the same colors. Folding and unfolding a project or a topic is now animated. Idea of g0shtj0sh (PR #192).
- **The menus of the sessions list, tidied up.** The **…** of a project, a topic or a session now has sections (*Project* / *Topic* / *Session*, then *Organize*, shown only when there is something in it). A topic's **Permissions ›** sets its permission mode in a submenu, applied at once. **Rename** edits the name of a project or a topic right in the list (Enter saves, Escape cancels). The options of an open session open in a small window under its **…** instead of the middle of the screen. On a phone, these submenus open as a sheet over the menu.
- **Your sessions can start again after the usage limit.** New option Settings -> Usage -> *Start again after the usage limit* -> *My sessions too* (off by default): when the usage limit of your Claude plan stops a turn in one of your sessions, the turn starts again by itself in the same session once the limit resets (plus 60 seconds by default), like the scheduled jobs and the agents already did. A line in the conversation says at what time; send a message before then and it is cancelled.
- **Choose your engine during setup.** The onboarding step **Connect Claude** now has **Use another engine**: look at Codex, OpenCode or another beta engine, install it, connect it and switch, without leaving the wizard. A provider's key can now be pasted right in Settings -> Providers (**Paste a key**): it is stored in Settings -> Keys under its usual name and selected. The installer still asks for Claude Code, Codex or OpenCode and says where the others are. Choosing Codex or OpenCode in the installer of a fresh server no longer stops at "npm not found": the engine gets Node.js itself when the server has none yet.
- **Engines: one engine for all of Harness, Codex and OpenCode in beta.** Settings -> Claude becomes **Settings -> Engine**, in a Settings group now called **AI & tools**: Claude Code stays the default, Codex (ChatGPT subscription or OpenAI key) and OpenCode (any model with a key: OpenRouter, Anthropic, OpenAI) are in beta. Look at each engine's tab without changing anything; **Switch all of Harness to …** moves the whole of Harness after listing what that engine would refuse, and why: every session (archived ones too), agent, Jarvis, scheduled job and Telegram message continues on the new engine at its next message, and the new engine reads what was said before from the conversation. What an engine cannot do (plan mode, side questions, Add to task, the Ask me mode and approvals...) stays in its place, greyed with the reason ("Not with …"), and is refused, never run on another engine behind your back. For an engine without its own sandbox, Harness puts it in its own, so the Sandbox mode and sandboxed agents work on Codex and OpenCode too, and that is where their rules hold (see the entry below on running them as they are); your skills and the MCP servers of Settings -> MCP are given to every engine (a sign-in that expired shows **To reconnect for …** in Settings -> MCP); Codex's cost is estimated at the public list prices, so agents' budgets work, and its context gauge fills like Claude Code's. Harness's sandbox keeps the engine away from the server's services and from what would run later outside it, and an engine only gets the key you chose for it. If an engine lost a conversation, the next message starts again from what Harness remembers instead of failing; its real error is shown, and a ChatGPT sign-in waiting for its code can be cancelled. Each engine has its own help page. New **Settings -> Providers**: your subscriptions and API keys, each key chosen among those of Settings -> Keys (one with the usual name is suggested, never taken by itself). Each engine has its default model, its small model for titles and summaries and its **favourite models**, offered in the chat's model menu; Claude Code and Codex can also run OpenRouter models. The sidebar shows the remaining quota or credits of the active engine's provider, and the installer asks which engine to use. Permission mode and protected secrets move to Settings -> Security, the context of conversations to Settings -> Memory. [Show me](#show:engines)
- **Every engine is a first-class engine.** Claude Code, Codex and OpenCode now go through the same path: what they do is shown the same way whatever the engine (the same icons, titles and Changes view for a command, a file written, a search, a tool of an MCP server), Codex and OpenCode no longer pretend to be Claude Code behind the scenes, and an engine's cost is the cost of each turn. A rule an engine cannot apply to an agent (a forbidden command, an agent's own rules) is refused before the turn starts, with the reason, instead of being silently ignored. The journal of your sessions takes about half the space; older sessions are read as before. If you ever go back to an older version, the sessions written since this one may look incomplete there.
- **Two more engines in beta: Kimi Code and DeepSeek Harness.** Moonshot AI's and DeepSeek's own coding agents can now run Harness, like Codex and OpenCode: install them in Settings -> Engine, select an OpenRouter key in Settings -> Providers, and switch. Each one's box *What changes with ...* says what differs: Kimi Code does not say what a turn costs (a budget is refused), DeepSeek Harness is a large program still in developer preview at DeepSeek (Harness downloads the Node.js it needs when the server's is older) and does not get MCP servers yet. Their own accounts and keys come later.
- **Five more engines in beta: Qwen Code, GitHub Copilot CLI, Mistral Vibe, Grok Build and Antigravity.** The coding agents of Alibaba, GitHub, Mistral AI, xAI and Google can now run Harness too: install one in Settings -> Engine, select its key in Settings -> Providers (an OpenRouter key; a Gemini API key for Antigravity, a new provider **Google Gemini API**), and switch. Each one's box *What changes with ...* says what differs, and their cost is an estimate from the tokens they report. They run with a key for now: their own subscriptions (Copilot, SuperGrok, Google AI Pro...) come later.
- **The vendors' own API keys.** Mistral Vibe, Grok Build, Qwen Code, Kimi Code and DeepSeek Harness can now be paid with a key of their own vendor (Mistral, xAI, Alibaba Cloud Model Studio, Moonshot AI, DeepSeek) instead of OpenRouter, and OpenCode accepts those keys too: choose the key in Settings -> Providers, then one of that provider's models in the engine's panel. Their costs are estimated at the vendor's own list prices. Three monthly plans work the same way, with the plan's key or token and no sign-in: **Kimi Code plan** (Kimi Code), **Alibaba Coding Plan** (Qwen Code) and **GitHub Copilot plan** (Copilot CLI, with a fine-grained GitHub token that has the *Copilot Requests* permission).
- **Settings -> Engine: one tile per engine.** With ten engines the row of tabs no longer fitted: each engine is now a tile that says who makes it and whether it is active, ready to use, to set up or not installed, and **Compare** is a button next to them (its table keeps the first column in view). In Settings -> Providers, a subscription that is already signed in now shows its account, with a green check and the date it was connected, and the keys in use come first. The box **What changes with …** of a beta engine is folded: it says the engine is in beta, links to the engines guide and says that pull requests improving its compatibility are welcome; open it to read what differs.
- **Add your own engine.** An engine is now one file: drop it in `engines/<id>/engine.py` of your workspace (a template is in `docs/dev/engine-template/`) and it appears in Settings -> Engine, with the same rules as the others. What an engine cannot do is said before you choose it (the table of Settings -> Engine now covers questions, the topic's agents and the voice mode) and refused with the reason when you ask for it, never ignored in silence; an engine that cannot be loaded is named with the reason in Settings -> Engine and `maxxing doctor`. The voice mode now talks through the active engine, and an agent's forbidden folders are real walls with OpenCode and Codex (Codex now needs bubblewrap, like OpenCode: the installer provides it).
- **Codex and OpenCode run as they are.** Harness no longer rewrites their settings to make them behave like Claude Code. What differs is said instead: both are marked *beta*, and Settings -> Engine lists what changes with them. Their rules (the deny rules, *Protect the secrets*, an agent's forbidden tools) hold inside the **Sandbox** only; outside it a plain session simply runs, with a note on its first message, and an agent that has rules of its own is refused with the reason (turn on its Sandbox, or use an engine that applies rules).
- **Several subscription accounts per engine.** In Settings -> Providers, add a second Claude (or ChatGPT) subscription account with **Add another account**, switch with **Use this account**, and tick **Switch account automatically when the usage limit is reached**: the message that was stopped runs again once on the next account, for sessions, agents and scheduled jobs. A turn already running keeps its account. Also `maxxing engines accounts`. See [Accounts](engine-accounts).
- **Honest answers from Codex and OpenCode.** A turn whose engine exits without finishing is now a failed turn, not an empty answer. A budget is refused when the cost cannot be known (a ChatGPT plan, a model without a list price). A Stop pressed just as a message starts is no longer lost. A start command with an unknown field is refused. In Sandbox mode, a turn can no longer create a file (`.mcp.json`, `agent.json`, a `.claude` folder...) that a later session outside the Sandbox would load.
- **Test an engine of your own with one command.** `maxxing engines test <id-or-folder>` runs the same checks as the shipped engines (a turn, a tool, a resume, an interrupt, a thread the engine forgot, the walls...) against your engine in a temporary workspace, one readable line per check, and says which ones do not apply and why. A second template, `docs/dev/engine-template-api/`, is for an engine with no external CLI: a small agent loop of your own that calls a model API. The guide starts with "Your first engine in 10 minutes".
- **Published versions are checked before they are installed.** A server that follows the published versions (branch `stable`) now installs a new version only when it is signed by one of the two publishers, checked against the keys shipped with the version already running; otherwise the update stops and nothing changes. Nothing to do on your side. `"update_verify_signature": false` in config.json turns the check off.
- **New webhooks are signed by default.** A new generic webhook (Settings -> Webhooks, an agent's webhook, `maxxing webhooks add`) gets a signing secret made for it, shown once: paste it in the service, which signs each call with `X-Signature: sha256=<HMAC of the body>`, and a call without the right signature is refused. For a service that cannot sign (IFTTT, UptimeRobot, Tally...), switch on *This service cannot sign its calls*. Your existing webhooks keep working as before; one without a secret now shows a warning with *Set the signing secret*.
- **A warning before your Claude plan is full.** Settings -> Usage -> Alerts has a new *Claude plan almost full* choice (80 % by default, or 50 to 95 %, or off): one notification the first time the 5-hour or the weekly window of your plan reaches it, with the time it resets, so you can slow down before jobs and agents are stopped.
- **The daily budget can stop your own messages too.** Settings -> Usage -> Daily budget has a new switch, *The daily budget also stops my messages* (off by default, so nothing changes unless you turn it on). Once the day's budget is reached, a message in a session (web, Telegram, `maxxing sessions send`), the first message of a new session, **Run now** and a message to an agent are refused until tomorrow, with a line that says how to lift it: raise the budget or switch the option off.
- **A spending cap per scheduled prompt.** A prompt job (Settings -> Crons) has a new *Budget per run* in dollars: Claude stops the run once it has spent that much, the notifications and the Telegram report say it was stopped by its budget, and it is not started again by itself. Empty (the default) means no cap; `maxxing cron list` shows the cap of each job.
- **Telegram answers as voice notes (off by default).** Settings -> Voice -> Spoken answers -> *Answer with a voice note on Telegram*: **After a voice note of mine** (you speak, the bot speaks back) or **Always**. The text answer arrives first as usual, then the voice note, without a second notification. A long answer is spoken from its start (about a minute and a half): the text has it all. Needs the voice of Settings -> Voice -> Voice mode; it uses its voice and speed, and the language of the answer.
- **Listen to an answer.** Right click an answer (a long press on a phone) and choose **Listen**: Harness reads it aloud with the voice of this server (Piper, free, private), in the language of the answer, starting after a second or two and going on while the rest is prepared. Code blocks and addresses are skipped, links are read as their text. A small card with **Stop** shows while it reads. If the voice (or the voice for that language) is not installed, a message offers to install it. Settings -> Voice -> Spoken answers turns the item off.
- **Voices in German, Spanish and Chinese (and a second English one).** The voice mode and the new Listen button can now speak German (Thorsten, Kerstin), Spanish (Dave, Ald), Chinese (Chaowen) and English (Joe, Kathleen) as well as French and English, each downloaded when you choose it (about 60 MB; Chinese also fetches its pinyin model, 150 MB). Every voice file is checked against a pinned checksum after download, and only voices whose licence allows commercial use were added. The voice is chosen from the language of the text it reads, so a reply in German is read by a German voice even in a call that started in French. There is no Japanese voice: the only one Piper offers forbids commercial use; Settings -> Voice says so.
- **A note on each quote.** Quote several passages of a reply and say something about each: while the quotes card is open, the message box writes the note of the quote shown, Previous / Next (or a swipe on a phone) goes to the other quotes and the box follows; each note is sent right under its quote. Fold the card (a click on its header) and the box writes your message again. The card shows one quote at a time, so it no longer takes half the session.
- **Old archived sessions clean themselves up.** An archived session nobody touched for 90 days goes to the trash during the night, where it can still be restored for 30 days; favorites, running sessions and separate copies stay. Settings -> Trash -> *Archived sessions* changes the delay (30 days to a year) or turns it off.
- **Who takes the processor: fewer words.** The window of the CPU gauge drops "Nothing is waiting..." and the long "99% is not a problem..." line; "Programs waiting: N% of the time" shows only when programs really wait.
- **Agents: mark a failed run as read.** An agent whose last run failed kept its red dot until a run worked. Its menu (right click, a long press on a phone) now has Mark as read, and Mark all as read at the top of the list clears the failed runs of every agent too; the "run failed" notification ends with it. Opening the agent still keeps the dot.

Fixed:
- **One menu at a time.** Two menus could stay open on top of each other (a **…**, then a right-click or a long press elsewhere): opening one now closes the other.
- **No flash of the list when you change page.** With the list of a page closed (Sessions, Files), clicking its entry in the sidebar showed the list over the page for a moment; it now shows only when you rest the mouse on the entry.
- **The loading logo is whole before it flies.** When Harness opens, the logo finishes building (its face and smile included) before it moves to its place in the sidebar, instead of finishing on the way.
- **A run stopped before its end is no longer counted for less than it cost.** When an agent's run was cut off (its time limit, a crash), Harness priced it on a partial count of what Claude had written and counted about half of the real cost, so the daily budgets and Stats ran behind. It now counts what the run wrote plus the reasoning Claude does not show: about three quarters of the real cost in our measures instead of a half, on average.
- **A session whose Claude conversation is gone starts again by itself.** When Claude no longer had the conversation of a session ("No conversation found with session ID…"), Harness started a new one, but recent versions of Claude Code report this differently: the session stopped on an error at every message. It now starts a new conversation again, with a note in the session.
- **Sessions list: the same text size as the rest of the sidebar.** On a computer its projects, topics and sessions were written a little smaller (13 px) than the menu and the other lists (Agents, Tasks, Files: 14 px); they now match. On a phone every list of the menu now has the larger rows of Sessions (15 px): the menu itself, Agents, Tasks, Team, Notifications, Git, Infra.
- **Phone, tabs view: the tabs come back when the keyboard goes.** They fold away while you type, and stayed hidden after you put the keyboard away (Android's back button, iOS's Done) as long as the message box kept the focus, so the other open sessions could not be seen. They now come back with the keyboard, the place row of the session too.
- **Claude sees the description of every skill.** Claude Code gives the list of skills (each name and its description) 1 % of the context: with a 200k model, the skills of Claude Code itself already take most of it and those of Harness came with their name only, so Claude picked them less reliably (13 times in 16 instead of 16 on our test). Harness now gives the list 3 % of the context, which fits them all; it costs nothing more when the list is short, and a `skillListingBudgetFraction` of your own in `~/.claude/settings.json` still wins. `maxxing doctor` now tells what the last session really got (the skills listed without their description, by name) instead of an estimate, no longer counts the skills only started with /name, and no longer advises hiding skills: hidden, Claude no longer finds them when you ask for them.
- **Phone: the message box stays above the keyboard when Claude needs you.** A "Claude needs you" card (browser or device request) squeezed its text into a narrow column and could take half the screen; with the keyboard up it pushed the message box under it. The text now takes the card's width, and while you type the cards take at most a fifth of the screen and scroll inside. Thanks to g0shtj0sh.
- **Phone: the browser's live view works with your fingers.** A tap clicks, a long press is a right click, dragging scrolls the page instead of selecting text, two fingers zoom the picture (*Fit* resets it), and a tap on a text field of the page opens the phone's keyboard (password and e-mail keyboards included) so you can sign in from your phone. The mouse is unchanged. Thanks to g0shtj0sh.

## 2.0.0-alpha.180 - 2026-12-01

Changed:
- **Mac and Windows installs follow the published versions.** The macOS installer and `install.ps1` now install the `stable` branch like Linux (they took the work in progress before); the Windows command now points to `.../stable/install.ps1`.
- **Windows: `uninstall.ps1`** removes Harness Maxxing from its WSL distribution, the "Harness Maxxing (WSL)" task and, only on your explicit yes and only if the installer created it, the distribution. `install.ps1` also accepts Fedora and Arch based distributions and downloads over HTTPS only.
- **`maxxing doctor` knows WSL** (systemd on, reminder of the task that keeps the distribution running), and its fixes are right on a Mac and without root (cron, time zone, disk).
- **Fedora: the installer closes what Fedora leaves open.** When it turns firewalld on, the services of the default zone other than SSH (cockpit on Fedora Server, mdns, samba-client...) are removed; an existing firewalld is still left alone.
- **Install fixes:** a missing bubblewrap or socat no longer stops an install without root, a missing fail2ban package is installed, the workspace of an install without root is private, `maxxing uninstall` removes the command on a Mac, and the installer says out loud when Arch needs a full `pacman -Syu`.
- **Mac: the docs say when it runs** (from sign-in, not boot; nothing runs while the Mac sleeps).

## 2.0.0-alpha.179 - 2026-11-30

Changed:
- **No more Browser line at the bottom of the sidebar.** Your browser opens from Ctrl+K ("Open my browser") or Settings -> Browser; its memory and the button that puts its tabs to sleep are in the status bar of its window. In a session, the browser line above the message box still closes with its x.
- **Dependencies updated** (minor and patch versions only): web (@codemirror/view 6.43.15 -> 6.44.2, @tanstack/react-query 5.108.3 -> 5.108.4, lucide-react 1.77.0 -> 1.84.0, react-router 8.5.2 -> 8.5.3, vite 8.3.8 -> 8.4.0, other @codemirror packages) and server (httpx 0.28.1 -> 0.29.0, uvicorn 0.54.0 -> 0.55.0, huggingface-hub 2.4.0 -> 2.5.0, filelock, packaging). **Tools updated:** Scrapling 0.5.2; your server moves to them by itself after the update.

## 2.0.0-alpha.178 - 2026-11-29

New:
- **Agents, Space view: the whole page is space, and the station builds itself.** The station now fills the whole page under its header (no frame, no margin) as far down as it goes, and opening the Office plays a short intro: each office opens, its agents beam in one by one, their desks form under them, then their name plates light up (about 2 seconds for a big station). Jarvis and Team arrive the same way: Jarvis's conversation, then its Work panel and cards; Team's chats one after the other, then the open chat. The header of the Office also stays on top however far it scrolls.
- **Agents cost less.** An agent can give its sub-agents - the searches it hands off - their own model (Settings of the agent -> Essentials -> **Model of its sub-agents**): an Opus agent whose searches run on Sonnet or Haiku pays a fraction for the same work, and an agent file's own `model:` line still wins. A run near its time limit is now told to save its work and answer (15 % of the limit before, at least 1 minute), instead of being cut with nothing to show for what it already cost. The budget cap given to Claude moves by steps of the day's budget, so a conversation with an agent keeps its Claude ready between two messages like a session.
- **Sub-agents on Sonnet by default.** When Claude splits up the work (the Agent tool), its sub-agents now run on Sonnet instead of the session's model: on our benchmark, four sub-agents on Sonnet did the same work as on Opus, as fast, for a third less. Settings -> Claude -> **Sub-agents model** changes it ("Same as the session" = as before); an agent's own **Model of its sub-agents** wins, a Haiku session keeps its own, and a sub-agent Claude starts with a model of its choice keeps it.
- **Harness Link is faster.** A screenshot of your computer travels smaller (lighter pictures, and compressed on the way with Harness Link 0.1.2), the live view steps aside while Claude uses the device instead of making it wait, and `wait` now answers with the new screen, which saves Claude a whole step after each wait: in the usage of this server that is about 2 seconds on most waits.
- **Settings -> Memory shows what Harness wrote by itself, and takes it back.** A new card, "Written by Harness", lists what the memory review wrote or proposes: the line, its memory file, why, the session it comes from, with **Undo** (or **Accept** / **Refuse** when you decide each one). Every line the review writes now ends with its date, so the newer of two lines is known, and the table of memory files shows when each one last changed.
- **macOS.** The same install command now works on a Mac (macOS 13 or later, Apple Silicon or Intel), without `sudo`: everything goes to your home folder, the service is a launchd agent that starts when you sign in, and uv, Node.js and Claude Code come as their macOS builds, each checked against its pinned sha256. No sandbox mode there (it needs Linux). See Installation -> macOS.
- **Windows, through WSL 2.** One PowerShell command (`install.ps1`) turns WSL on, installs an Ubuntu distribution with systemd, runs the usual installer inside it and adds a Windows task that starts it when you sign in and keeps it running. Harness Maxxing then answers on `http://localhost:8787` in the browser of the PC. See Installation -> Windows (WSL 2).
- **Fedora and Arch Linux.** The installer no longer needs apt: it also runs on Fedora (dnf) and Arch (pacman), as root or without root, with each system's own names and tools - `cronie` for scheduled jobs, firewalld on Fedora, dnf's automatic security updates, Caddy from the distribution. `maxxing doctor`, the disk cleanup and the PostgreSQL install of the Infra page follow. The sandbox tools (bubblewrap, socat) are now installed before the first start, so a new server gets the sandbox mode every time instead of only when the background packages happened to finish early. See Installation -> Fedora and Arch.
- **Hold the merges of a repository until verified and reviewed.** Off by default, turned on repository by repository (Changes view, under the verification command). Once on, merging a pull request of that repository from Harness, or a separate copy into its base, waits for three things on the commit to merge: green checks, the verification command passed, and a review by **another Claude model** than the one that wrote the code (a session in plan mode, on its own copy). Changes requested go back to the session that wrote the code and the new commit is reviewed again, three rounds at most. **Merge anyway** stays possible, behind a confirmation.
- **A verification command per repository.** In the Changes view, give a repository its command (tests, lint: `npm test`, `uv run pytest`, `make check`…); Harness proposes the ones the repository declares and you keep one. **Verify** runs it and shows whether it passed, on which state of the code, and the end of its output; **Fix** hands a failure to Claude. Push and Pull request from Harness run it first: a failure stops them with a warning, and **Push anyway** stays one click away.
- **Failed checks: read the log, run again, let Claude fix them.** In the Checks tab of a pull request, a failed job of GitHub Actions shows the end of its **log** (up to the error, without leaving Harness) and can be **run again**; a check from another service shows what it says of itself. **Fix the checks** sends the failed checks with the end of their logs to the session that works on the pull request - or starts one on it - and Claude reproduces the failure, fixes its cause and pushes. A task whose pull request has a failed check has the same button, and the automatic watch of a pull request now sends the log too instead of only the names.
- **A task, from the board to a merged pull request.** A task linked to a topic has a **Start a session** button: a new session opens in that topic with the task already typed in (nothing is sent before you send it) and, when the topic holds a repository, on its own branch. The task then follows that session by itself: its card shows the branch, the pull request and whether its checks pass, fail or still run. When the pull request is merged (or the copy is merged from the session), the task moves to Done and the copy is removed - kept when something in it was not saved.
- **Install without root.** Run the installer as a normal user, without `sudo`, on your own computer or on a server where you are not administrator: everything goes to your home folder (`~/.harness-maxxing`, `~/maxxing`), the service is yours (`systemctl --user status claude-maxxing`), it listens on this machine only, and nothing of the system is changed - no package, no firewall rule, no SSH setting. Missing system packages are named with the one line to give an administrator. Updates, the doctor, the tools and the uninstall work the same. An installation made as root is unchanged.
- **The guide shows the Browser and Devices.** The getting-started guide has a new step for the two tools that stay off until you want them: the Browser (Harness opens sites, signs in and fills in forms on your server) and Devices (your computer or Android phone). One button each to turn them on from the card; nothing is turned on by itself.
- **The community catalogue, in Settings.** Settings -> Community lists what other users shared, in three tabs: Extensions, Themes, Skills. **Check and install** downloads a listing at the commit that was reviewed, shows what it would do on your server (code that runs, hosts it calls, keys it reads) without running anything, and installs exactly that once you confirm; points in red have to be ticked as read first. The catalogue is read from harness-maxxing.com only when you open the page. Listings are reviewed and scanned as well as we can, but you remain responsible for what you install.
- **Share to Harness from any app (Android, installed app).** Tap Share on a photo, a file, a link or a text and pick Harness Maxxing: a new session opens with it already in the message box, in the topic you were in. Nothing is sent before you send the message. On an app installed before this version, Android adds the entry by itself, which can take a day; installing the app again does it at once.
- **Answer a request from the notification on your phone.** The devices of Settings → Alerts → Mobile notifications no longer ring only when a turn ends: a request waiting for your OK now arrives there with **Allow** and **Deny** in the notification (Android and computers; on an iPhone a tap opens it), and so do the warnings and errors of the Notifications feed - a job that failed, an unusual spend, a site down. *From the Notifications feed* chooses requests and alerts, requests only, or nothing. A request too long to be shown whole can only be denied from the notification.
- **Claude looks things up instead of forgetting them.** When a fact is not in its context (a past decision, a value, a path, what an earlier session did), Claude now runs `maxxing search "words"`: the search of the interface (past sessions, memory files, files, tasks), from the terminal, with the passage around each result. Every session is told to use it before reading old logs or saying it does not know; nothing to change in your CLAUDE.md.
- **Memory no longer depends on Claude thinking of it.** Once a day, Harness reads the sessions you worked in that are quiet now (3 turns or more since their last read) and writes what should stay - a decision, a rule you gave, a path, the state of the work - into the right `memory.md`, two lines at most for one session, each announced in Notifications with **Undo**. Same rules as the rest of the memory review: three writes a day for one folder, `"memory_review": "ask"` to accept each one yourself, `false` to turn it off.
- **Skills nobody uses.** A skill of yours with nothing in it, or that no session started in 30 days, gets a notification asking whether to remove it: **Accept** moves it to the Trash (it can be restored), **Refuse** keeps it and it is never asked again. Nothing is removed alone; the skills shipped with Harness are never concerned.
- **Memory compaction loses nothing.** What the daily compaction takes out of a `memory.md` now goes to a `memory-archive.md` next to it: never loaded into a session (the memory stays short), but found by the search when a session needs it.
- **What each agent costs.** Settings → Usage has an **Agent** tab: tokens, turns and cost of every agent, next to the ones per project, topic and session. An agent's profile shows the same total and its last 30 days under its budget.
- **Alerts when the spend leaves its usual range.** Without setting a budget first, the Notifications feed (and Telegram, by its rules) says when today costs 3 times a usual day - for the whole server, or for one agent that starts to run in a loop -, and when a turn kept failing (at least 8 failed tool calls, half of them or more). Settings → Usage → **Alerts** changes the factor, turns each one off, and adds an alert for a turn that costs more than an amount you choose. Nothing is stopped: budgets do that.
- **Usage as a file.** Under the table of Settings → Usage, **CSV** and **JSON** download the grouping shown, every row (the table stops at 50), and **Per day** the daily chart. From a script: `maxxing usage export --group agents --format csv`.
- **Search the logs.** Settings → System → Logs gets a search field, a level (every line, warnings and errors, errors only) and a period (15 minutes to 30 days); a Python error keeps its whole trace. In a terminal: `maxxing logs --since 24h --level error --grep telegram`, or `--session ID` for the lines about one session.
- **Turn details.** The ⚙ at the end of the line under an answer opens **Turn details**: each call to the model (how much context it read, how much came from the cache) and each tool, in order, with its duration and the ones that failed; the turn's tokens and cost; **JSON** downloads it. Nothing more is stored: it is read from the session's log (`maxxing sessions trace SESSION [TURN]`).
- **Metrics for a monitoring tool (off by default).** Settings → System can expose `/metrics` in the Prometheus format for a Grafana or another system you already run: tokens, cost and turns (in total, per project, per agent), the daily budget, plan usage, scheduled jobs, disk, memory, health. Read only with a secret token shown once; no session title, message or file is in it (`maxxing metrics on`).
- **The Harness Browser can go out through one of your devices.** Settings -> Browser -> **+ Add a connection** -> **One of my devices**: a computer or an Android phone already connected in Settings -> Devices carries the browser's pages, so sites see your home connection or the phone's 4G instead of the server's address. Nothing else to install and no account (Tailscale is no longer needed for this). It runs in the background: the device's screen, mouse and keyboard are not used, you keep working on it, and a device in View only can do it too. Harness Link itself refuses your home network and any private address. Needs Harness Link 0.1.2 on the device (install it again from Settings -> Devices).

Fixed:
- **Merge gate: the review of a stranger's pull request runs nothing of it.** A pull request from a fork or from someone outside the repository is now reviewed in a copy that gets no `.env`, no files of `.worktreeinclude` and no preparation command (`npm ci` runs the scripts of the pull request), and its verification command waits for a click on **Verify** instead of starting by itself - as when you work on such a pull request. Your own pull requests are still checked by themselves.
- **Videos start sooner in the file preview.** A video or a sound starts downloading as soon as its preview opens, not when you press Play, and the lighter copy of a heavy video is made right away: when the original struggles, the player switches to it without waiting.
- **Devices: the owner's computer always asks where it should.** An agent started by an outside event (an e-mail, a webhook) got the device and Browser tools without asking when its owner had turned "Ask me before risky actions" on: it now asks before each of them. A session in a topic whose mode is Ask, Sandbox, Accept edits or Default no longer clicks or types on a device without the same rule as for commands.
- **Devices: an action is never answered with another one's result, and never repeated blindly.** After the device reconnected, a late answer could complete the wrong request; a lost connection now tells Claude the action may have been done and to look before trying again. Two sessions can no longer mix their clicks on the same device, a device reporting a screen it does not have no longer breaks the tools, and a screen whose size changed is said with the next picture.
- **Devices: hardening.** What the device reports (its note, app names, screen elements, errors) reaches Claude marked as data; a device waiting for your OK can hold only one connection, and a device flooding its status no longer rewrites the devices file each time. In Harness Link 0.1.2 (desktop and Android): the server can no longer hide an action from the live log or write terminal codes into it, typed text is never shown or logged (only its length), View only is also enforced by the app, a request left over from a dropped connection is never run, a pairing link or file that points to another server asks first, and the Android app no longer unpairs before a new pairing succeeds, follows no redirect, and survives malformed or oversized messages.
- **Agents, Space view: offices side by side, a "+" on each.** The offices of the projects now sit next to each other when there is room (they were stacked one under the other), a narrow one shows fewer desks per row instead of spilling out, and the free desk is gone: a "+" at the top right of each office's sign creates an agent in that project.
- **Waiting messages in Zones.** With three zones or more, the card of a message waiting for the end of the task no longer pushes its buttons out of a narrow column: below a certain width they keep only their icon (their name stays in the tooltip), so the waiting message and **Steer** stay visible.
- **Checks**: the small pull request badge of the Changes view now counts the checks a CI posts as commit statuses too, as the pull request view already did.
- **Wide tables in Markdown files no longer look cut.** When a table is wider than the page, its right edge now fades while there is more to scroll sideways, and its headers wrap between words instead of widening the table. Reported by a user.
- **On a phone**: in E-mail, a tap just beside the small selection box of a message selects it instead of opening it; in Git, the branch labels of the history leave more room to the title of each commit; in Infra, the columns of *Where everything runs* no longer overlap in languages with longer words.

## 2.0.0-alpha.177 - 2026-11-29

New:
- **The next message answers sooner.** After a turn, Claude stays ready for 5 minutes instead of closing at once: the next message - typed or spoken - goes straight to it, without starting Claude again and reconnecting its MCP servers (often 1 to 3 seconds). The session shows as idle meanwhile. Three sessions at most keep their Claude (the one kept longest gives way), and Claude closes sooner when the server is short of memory (less than 20 % free), when a setting of the session changes (model, effort, permissions: the next message starts a new one), when the session is deleted or archived, and never stays after a scheduled job, an agent's run, a summary or a failed turn. `MAXXING_WARM_IDLE_S` changes the delay (`0` = off), `MAXXING_WARM_MIN_FREE` the memory threshold, `MAXXING_WARM_MAX` the number of sessions.

Fixed:
- **Browser and devices: the "needs you" card goes away once you hand back.** After you finished a sign-in or a payment in the browser and handed back, its card above the message box stayed on screen until the page was reloaded. It now disappears as soon as the request is answered, including after several requests in a row.
- **The Browser and Devices tools after a redirected message.** A message that joined a running Claude (a steer, a message sent while only background tasks ran) gave the turn a new access token that the Browser and Devices tools of that Claude did not have: their calls were refused until the next new Claude. It now keeps the token its tools were started with.

## 2.0.0-alpha.176 - 2026-11-28

New:
- **Four more languages.** The interface, the Telegram messages, the notifications and the agent templates now also exist in Spanish, German, Simplified Chinese and Japanese, next to English and French. Pick yours in Settings → General (or on the sign-in screen).

Fixed:
- **About ninety robustness and security fixes** from the continuous audit: a damaged or unexpected file (devices, feed, mail, approvals, separate copies, sign-ins, tabs of the browser) no longer breaks a page nor loses data; secrets redacted in the unfiltered system logs and in voice errors; sandboxed topics and agents stay inside their sandbox; two separate copies never share a folder, a branch or a port; renewing the recovery codes asks for the second factor; the copy bar is readable on a phone.

## 2.0.0-alpha.175 - 2026-11-27

New:
- **Sessions in the order you choose.** In the Sessions list, drag a session above or below another one of its topic: it keeps that place, on every device. New sessions come first, as before; a running session can change place too (only moving it to another topic waits for the end of its turn).
- **Signed versions (optional for now).** A published version can carry the signature of its publishers, and a server that follows the published versions (branch `stable`) can refuse any version without it: set `"update_verify_signature": "stable"` in config.json and `maxxing update` checks the signature before anything changes, against the keys of the version already installed. `true` asks for a signature on every branch. Off by default until every published version is signed.
- **Protections, at a glance.** Settings → Security starts with what protects this server (two-step sign-in, permission mode, how the secrets are stored, firewall and security updates, the address the interface listens on) and what is left to turn on.
- **A key only for the topics you choose.** In Settings → Keys, a key (or a secret file) given to Claude can be limited to some projects or topics: sessions and jobs elsewhere no longer receive it (`maxxing keys set NAME --topics projects/shop`). A key without a choice goes everywhere, as before.
- **Two-step sign-in with an authenticator app.** Settings → Security: an app (Aegis, 2FAS, Google Authenticator...) can give the sign-in code, with or without Telegram, and 10 recovery codes replace a code once each when your phone is out of reach. Telegram stays the default.
- **Signed-in devices.** Settings → Security lists the browsers signed in (last seen, address), with Disconnect for one and "Disconnect all the others". Nobody is signed out by the update.
- **Secrets sealed on disk (optional).** `maxxing keys encrypt` seals the server's secrets with the machine's key (systemd-creds, and the TPM when there is one); `maxxing keys decrypt` goes back. It protects a copy of the file, not someone who is already root on the server. Tools that read `secrets.json` directly must use `maxxing keys get NAME` once it is sealed.
- **What a shared package does, before it is installed.** `maxxing community check PATH` reads an extension, a skill or a theme coming from someone else and lists the code that would run on the server, the sites it calls, the keys it reads and the commands it starts, with file and line; `maxxing community install` installs exactly what was read (pinned by its sha256) and Settings shows where an installed package came from and whether its files changed since. A reading aid, not a verdict.
- **New installations work in the sandbox by default.** On a server installed from this version on, a session works freely inside its topic folder and asks before leaving it (an Allow / Deny request, with Full access in one click per topic); the `system` project keeps full access, so Harness still repairs and updates itself. Servers already installed keep the mode they have: nothing switches by itself, and `maxxing doctor` now shows which mode is in use.
- **The anonymous count is asked at the installation.** The installer asks one question instead of turning it on (`ANON_COUNT=1` or `0` answers in advance; without a terminal, nothing is sent). Servers already installed keep their choice.
- **Sandbox mode for a topic.** A new permission mode (topic menu -> Permissions, Settings -> Claude, a scheduled job): Claude works without asking inside the topic folder, and its commands can neither write elsewhere nor read the server's keys, the SSH keys or the rest of the home folder. What has to leave the topic (install a package, restart a service, another folder) is asked to you first, with a **Full access** button that allows it and gives the topic full access from its next message. Nothing changes for existing topics: `bypass` stays the default.
- **Agents and topics learn by themselves.** After a run, an agent adds one line to its own memory when the run taught something (a faster way a tool pointed to, what worked after a failure). Once a day, a topic where you asked for the same procedure three times gets a skill written from those sessions, and a correction you gave twice becomes a rule in its memory. Each one is written at once and shown in Notifications with **Undo**; at most three in 24 hours for one agent or topic, and a skill of yours is never replaced. `"memory_review": "ask"` in `config.json` makes each one wait for **Accept** / **Refuse** instead; `false` turns it off.

Changed:
- **Tools updated: Scrapling 0.5.1, Remotion 4.0.547, uv 0.13.10, Node.js 22.23.5.** Your server moves to them by itself after the update. With Scrapling 0.5, `scrapling extract fetch` uses the human-like browser (it can also pass a Cloudflare check with `--solve-cloudflare`); `extract stealthy-fetch` and `DynamicFetcher` are gone. A scraping script of yours that uses them needs the new name: Claude does it after the update.

Fixed:
- **Dragging a topic or a session in the list shown on hover.** When the sessions list was shown over the page (second sidebar closed), it went away as soon as a drag started, and the drag did nothing: it now stays until the drop.
- Git page and Changes view: a filter program added to a repository's configuration after its first listing could run on the server at the next listing. The filters are now read before every git call (reported by Anthony14FR).
- Restoring a backup on a server in use: an agent group keeps its own members, trust setting and limits, and a group that is new comes back without trust between its members (reported by Anthony14FR).
- A request to delete something sent as a file upload, without being signed in, was read in full before being refused. It is refused first (reported by Anthony14FR).
- **Terminals and live views close when a sign-in ends.** A terminal, a Browser or a Device view left open kept working after a sign-out or a password change; they now close with the sign-in they belonged to.
- **The secret key of a phone webhook is stored hashed.** Reading the server's files no longer gives the address that starts the webhook.
- **Security: 51 fixes from the audit of 24/11.** Among them: an agent no longer drives Jarvis, reads the address of a webhook or marks your notifications as read; a side question in an agent session keeps the agent's walls; an approval whose summary hides characters can no longer be allowed in one tap, shows every line of the file to write and says when an edit replaces every occurrence; an HTML attachment received by e-mail or Team opens without scripts or network; imported skills lose their hooks wherever they are; the update installs exactly the commit whose signature was checked; a Stripe event sent twice runs its action once; a restore on a server in use keeps its own backup list; unlinking Telegram forgets the trusted browsers; wrong sign-ins by strangers no longer block your password change; the Harness Browser refuses a tab of another browser, an exit that reaches its own address and names that never resolve; a diagram loads nothing from another site.
- **A link that pre-fills a prompt works from inside Harness only.** A `?new=1&prompt=` address opened from elsewhere (a pasted link, a new tab) opens the new session empty.
- **Team: selected text in your own messages is visible.** Selecting text in one of your bubbles (to copy it) showed no highlight, the selection colour being the bubble's.

## 2.0.0-alpha.174 - 2026-11-27

Fixed:
- **Dashboard: Jarvis's backstage sessions no longer count as Unread.** The Activity widget counted the sessions Jarvis keeps hidden from you; they could never be opened or read, so Unread never went back to 0 and went up with every backstage run. Reported by a user.

## 2.0.0-alpha.173 - 2026-11-26

Improved:
- **Agents, Jarvis, Team and Tasks open as smoothly as Sessions.** On the first visit, their lists rise in row by row like the Sessions list. Their data and Jarvis's page start loading as soon as the pointer is over the link, so the page shows up complete sooner.
- **The sidebar's active mark glides from the row you leave.**

Fixed:
- **Themes install safely.** A failed `--force` install puts the installed theme back, a killed install leaves no work folders, and theme cards are drawn in the mode they get once picked.
- **The getting-started guide survives a damaged `guide.json`** and ignores values of the wrong type.
- **Health:** two failing jobs with the same name are two issues, a CPU that could not be read shows a dash, and the sign-in-ending-soon issue opens Settings > Claude.
- **Mail:** wildcard senders over a public suffix are refused, a non-boolean trigger value is read as off, and a port corrected in the account dialog keeps its security.
- **Tasks quick add:** an `@` with no letters no longer picks the first project.
- **Security:** the browser relay strips cookies from more events and refuses odd DevTools ids; Team accepts only real group ids from other servers; HTML widgets never answer a foreign page.
- Smaller fixes: the resize handle, tooltips, dashboard charts near zero, agent group `stop @name`, the Extensions folder mark.

## 2.0.0-alpha.172 - 2026-11-25

Fixed:
- **Theme cards in Settings show up at once.** Every theme's card is now drawn from its own colors, like Solid and Glass, instead of loading its preview picture or its wallpaper (often several hundred KB each). The picture is still used for its Community listing.
- **Continue in Sessions opens one copy.** Two clicks at once (a double click, two tabs) no longer open two sessions on the same Claude thread.
- **Feedback works with a damaged setting or folder name.** A damaged registration section in the settings no longer breaks the Feedback window, a folder name that is not UTF-8 no longer skips the check before sending, and the three answer buttons wrap instead of overflowing the window.
- **The license background check keeps running** when one of its saved values is damaged.

## 2.0.0-alpha.171 - 2026-11-25

Changed:
- **The getting started guide no longer asks for your language**: it speaks the language of Harness (Settings -> General), and starts straight at *Beginner* or *Intermediate*.

## 2.0.0-alpha.170 - 2026-11-25

New:
- **Getting started guide.** Help (**?** at the bottom left) -> **Getting started guide**, also proposed once after this update or the installation (`?guide` in an address opens it too): choose your language, *Beginner* or *Intermediate*, then the *full tour* (about 5 minutes: sessions, Zones and Tabs, memory, agents on their page and in the sessions, scheduled jobs, phone, pages to switch on) or a *partial tour* (about 2 minutes) with only what you want to use, the recommended parts already ticked. Each step lights up the part of the screen it explains, with a tip, and Opus writes for you, as you go, one or two ready-to-send examples about your own projects (or what you imported from another agent), each following on from what you just did. **Try it** puts the example in a new session's message box, nothing is sent by itself; the guide waits on the right edge of the screen and picks up where you left off, on any device. A page that is off is switched on from the step.

Fixed:
- **Feedback: real bugs reach the team.** Your Harness, which reads a message before it is sent, now knows what your installation changed (customizations of the product, uncommitted changes, your extensions and themes): a bug there is answered here, any other bug report is sent unless your Harness can point to what explains it for sure. After an answer, **Send to the team anyway** is a real button, and a screenshot that cannot be read no longer makes Send do nothing silently.
- **A session no longer stays stuck in "Session ID … is already in use" after a server restart.** When a turn was killed with the server, every later message of that session failed; the stale claim left by the dead process is now cleared before the thread resumes, and a new thread that the killed turn had already created is resumed instead of being created again.
- **Mute one session on your phones.** Once a phone gets Mobile notifications, a session's **…** window has a *Mobile notifications* switch, and the new-session form a checkbox: off, that session never rings your phones; the others still do. (#185, suggested by bristouflex)
- **On a phone, the session tabs fold away while you type.** In the Tabs view, the tab bar under the session header stays on screen while you read and scroll, folds away when you tap the message box, and comes back when you leave it.
- **On a small phone, the message box stays two rows high during a turn.** Stop, microphone and Send are a little smaller on narrow screens, so they fit on the same row as the other buttons instead of a third row.
- **Restoring a backup no longer switches an agent back on.** On a server in use, an agent switched off here, or one of its triggers switched off here, stays off after a restore, like scheduled jobs and extensions already did.

## 2.0.0-alpha.169 - 2026-11-24

New:
- **Themes.** Settings -> Appearance now starts with the theme: *Solid* (the default) or *Glass*, and any theme Harness installed for you, each shown as a small preview. Below it, the options of that theme: dark or light mode, accent color, background and fonts; the layout of the device gets its own card. Ask Harness for a theme ("in the colors of my brand", "a warm glass with a wallpaper") or to install one from Community: it is a simple file of colors and sizes, checked before it is used, so a theme can never make the interface unreadable or break after an update; it can also bring its own logo, shown instead of the Harness one; what it leaves out keeps the Solid or Glass look. For what colors and sizes cannot do, a theme may add a few style rules of its own ("advanced CSS"): you can switch them off in the theme's options, and an update that changes the interface switches them off by itself until Harness has checked them again. [Show me](#show:themes)
- **Settings -> Extensions in the same four parts as Community.** Widgets, Pages, and now **Agents views** (the views of the Overview of the Agents page, until now mixed with the pages) and **Themes** (the installed themes, their state, and a button to ask Harness for a new one).

Fixed:
- **The Harness Browser no longer keeps a session's pages running after its turn.** 15 minutes after the turn ends, if no new turn uses them, the tabs it opened sleep (a 3D render left open kept the CPU busy). They are still listed and open again at the next turn.
- **Changing a mailbox's port now changes its security too.** In the mailbox dialog of the E-mail page, typing 465 or 993 picks SSL/TLS and 587, 25 or 143 picks STARTTLS (a security picked afterwards is kept). SSL/TLS on a port that expects STARTTLS now fails with "this port expects STARTTLS" instead of a bare TLS error.
- **A session change made twice in quick succession is no longer missed.** When a session was written twice within a few milliseconds, the server could take the second change for no change: its new state, a turn's end or a held message showed up late, or only at the next change.
- **Sending several files at once works up to the size limit of each file.** The limit used to apply to the whole sending; it now applies to each file, as it says.
- **A Team group only sends to the people really in it.** A group created by a contact could list one of your other contacts who was never invited; your messages in that group are no longer sent to them.
- **Tool lines in a session no longer open a popup on hover**: the line expands in place when you click it.
- **Search stays fast while you type** in a workspace with many sessions.

## 2.0.0-alpha.168 - 2026-11-24

New:
- **Webhooks and events: automations without AI.** Two new pages in Settings -> Automate. **Webhooks** gives your
  server URLs that other services call (Stripe, Shopify, GitHub, Tally, n8n, Zapier, a Shortcut on your phone that
  sends a photo and gets a link back); **Events** acts when something happens in Harness (a notification arrives, an
  agent or a cron job finishes or fails). Each one does one thing by itself, at once and for free: run a script (update
  a site after a push, restart a service when it is down), call a URL (Discord, Slack, ntfy, n8n), keep the data (a
  table of your sales, CSV, dashboard widgets) or post a notification. **New webhook** / **New event** opens a short
  form, as for a cron job; or ask Harness in a session: it writes the script, creates it, tests it and tells you where
  to paste the URL. The pages show the last calls with what was received, **Replay**, **Send a test** (marked *Test* in
  the list), the URL to copy and an on/off switch. Every webhook is there: your notification webhooks (same URL, now
  managed there) and those of your agents. With AI, it is still an agent. [Show me](#show:webhooks)
- **Settings, tidied up.** A new **Notifications** group: **Alerts** (what this browser and your phone do: a finished
  answer, Team messages, sound, badge, mobile notifications), **Feed** (the notifications feed: its sources, what goes
  to Telegram, server problems) and **Telegram**. **Automate** keeps Crons, Webhooks and Events; **Voice** moves to
  General. Old links to Settings -> Notifications open Alerts.
- **Send before the files are up.** Press send while attachments are still uploading: the message goes by itself as
  soon as the last file is up (press again to cancel; a failed file stops it and says why).
- **Agents come more alive.** They breathe and look around all the time (lists, headers, the office), not only while they work, at a slow and calm pace; a switched-off agent sleeps, breathing slowly with "z" floating above its head; three new faces (grin, cheeky, calm), nine new hairstyles (afro, ponytail, mohawk, buzz cut, bob, braids, pigtails, space buns, side swept) plus three special characters (a frog, a big brain, a giga chad) and a lightly matte skin; a random character now has a matte or lightly matte skin four times in five.

Changed:
- **Jarvis continues the sessions you already have, and tidies up after itself.** New work on the same subject
  now goes to a recent session of the topic it belongs to (active in the last 30 days, never one you wrote in during
  the last 30 minutes, never one of another topic) instead of a new one each time. And once a piece of work is done,
  the session Jarvis started for it goes to the Archives, unless you wrote in it; it comes back by itself if Jarvis
  follows the work up. Both are on by default, in the settings of Jarvis (gear icon).
  `maxxing sessions new` from Jarvis's conversation is refused while such a session exists, with the list, closest
  to the subject first; for another subject Jarvis starts one with a reason, shown on its card in the work board.
- **Only your own words look like your messages.** Everything else a session receives is folded into one small
  card that says who sent it: another session or Jarvis, an agent, a scheduled job, a group, an event, an e-mail, the
  command line or Harness itself. Jarvis's morning brief comes as a card of its backstage agent, the reports that
  come back to Jarvis say if the work answered, asks you or failed, and a click shows the message (only what is meant
  for you, not the instructions for Claude around it). Messages you type to an agent, on Telegram or by voice stay
  bubbles.
- **The video tools take about 90 MB less disk.** Remotion was installed with a second copy of its native parts,
  built for another kind of Linux and never used on yours: it is now left out (≈ 413 MB -> 325 MB).

Fixed:
- **`@Jarvis` in a message reaches Jarvis, once.** The `@` menu of a session showed each of Jarvis's daily
  conversations as a session; it now has a single **@Jarvis** line at the top, with its own icon, which always writes
  into its conversation of the moment.
- **"Let me do it" on a device hands it over.** Asked to let you take over a computer or a phone, Claude pointed to the Watch line above the message box, which is gone once its turn ends. It now hands the device over with a card that opens it.
- **No more message stuck on "Sending…".** Two messages sent close together (while Harness was summarizing a session, or before a turn starts) arrive as one: the first one stayed below the conversation as "Sending…" forever. Each message is now recognized by its id.
- **A long message no longer hides the end of the conversation.** As the message box grew line after line, the conversation above it (sessions, Jarvis) let go of the bottom and the last message slipped under the box. It now stays at the bottom while you type.

## 2.0.0-alpha.167 - 2026-11-24

Fixed:
- **Security: five holes closed.** An agent turn could run a command as root outside its sandbox by adding `-h` to
  `maxxing heavy`, or write any file as root with `maxxing agents export --output` (an agent turn now gets the text
  only). A git submodule with its own filter settings could run a command when the Git page or the Changes view was
  opened: status and diffs no longer look inside submodules. A backup restored on a server in use keeps this server's
  security settings of agents and topics (sandbox, permission mode, budget; a new agent comes back switched off), and
  never turns back on a scheduled job or an extension that is off here.

## 2.0.0-alpha.166 - 2026-11-23

Fixed:
- **The open sessions follow from the computer to the phone in Zones mode too.** Since the phone takes the mode of the
  computer, a computer in Zones stopped sharing its sessions with the phone: they now follow in both modes, in both
  directions.
- **A session opened from a link stays in front.** On the phone, the computer no longer brings back its own session
  in front; on the computer, reloading the page or opening a link no longer jumps back to the session that was in
  front before (or to the last column to load).

## 2.0.0-alpha.165 - 2026-11-23

New:
- **Harness Link 0.1.1: a new look for the Android app.** A terminal-style header with the LINK logo, one centered
  card per section, the Harness blue, a coloured status dot and full-width buttons. Phones get it from Settings ->
  Devices -> Add a device (it installs over 0.1.0); the computer apps are unchanged.
- **Download the Android app without the QR code**: Settings -> Devices -> Add a device -> Android now has a
  **Download the app (APK)** button under the code.
- **Your computer and your phone show the same sessions view.** The Tabs / Zones mode and the session in front follow
  the last device you chose them on: switch from the computer to the phone (or back) and you find the same view.
- **Jarvis: one assistant who runs Harness for you.** Turn it on in Settings -> Features -> Jarvis: it sits at the
  top of the sidebar. Say what you want; it picks or creates the right project and topic, hands the work to a session
  there, gets the answer back by itself when the session is done and tells you, in the same conversation. Its Work
  list shows what waits for you, what is in progress and what was answered; a morning brief opens each day, and a
  night pass tidies its memory so it always knows where everything is. It hands the work over rather than doing it
  itself, so it answers fast while sessions work side by side; it follows a piece of work through several rounds on
  its own, reads reports that arrive together in one turn, and a brief that fails is tried again, then reported.
  Full rights, "Ask me first" and its own compaction threshold are in its settings. [Show me](#show:jarvis)

- **Notifications on your phone, even with the app closed.** Settings -> Notifications -> *Mobile notifications*:
  turn on *Notify on this device* and every finished turn of yours rings there ("Harness has finished", the session and
  the start of the answer); a tap opens the session. No Telegram needed, nothing of the conversation goes through
  Google or Apple, and it adds no dependency.
- **Preview e-mail attachments and the files of a message being written.** A click on an attachment of a mail opens
  it in the file viewer, as in a conversation (documents, sheets, slides, PDF, pictures, videos, code...), ← / →
  between the attachments; Ctrl+click still downloads it. A file you just attached in a session, Team or an agent
  opens in the viewer with a click, before you send it.

Changed:
- **Scrolling up a long session no longer freezes the page.** Show earlier (and the automatic loading when you reach
  the top) now adds the older messages a few at a time instead of all at once: the page stays responsive, mostly
  felt on a phone.
- **Dependencies updated** (minor and patch versions only): web (@tanstack/react-query 5.108.0 -> 5.108.3, lucide-react 1.74.0 -> 1.77.0, react-router 8.5.1 -> 8.5.2, tailwind-merge 3.7.0 -> 3.7.1) and server (fastapi 0.163.2 -> 0.165.0, pydantic 2.14.3 -> 2.14.4, pyyaml 6.0.3 -> 6.0.4, certifi, filelock, ctranslate2, av).

Fixed:
- **On a phone, the Tabs / Zones switch is in every session.** It sits next to the ⋯ menu: Tabs shows the open sessions
  above the conversation (even when only one is open), Zones hides them.
- **On a phone, Settings -> Notifications shows the name of each source.** The rule menu took the room and the
  names were cut to two letters ("Cr…", "Sig…"): it now goes under the name when the screen is narrow.
- **On a phone, Settings -> Memory lists whole file paths.** Cut to one line, every row read
  "projects/…/topi…" and you could not tell which memory file was too long: the path now wraps on a narrow screen.
- **The "Harness has finished" notification now works on Android Chrome** when the app is open in the background (it
  was silently dropped: only the banner inside the app showed).

- **Usage reset times are on your clock.** The Claude usage card of the dashboard showed when the 5-hour and
  7-day windows reset (and the next reading) in the server's time, often UTC, instead of the time zone set in
  Settings.

## 2.0.0-alpha.164 - 2026-11-23

Fixed:
- **With several sessions open, a message no longer stays on "Sending…" (local or Tailscale access, plain HTTP).**
  Each open tab kept a live connection and the browser allows only six per server: the send waited for a free one and
  never left. Only the sessions on screen keep one now; a tab you come back to catches up at once.

## 2.0.0-alpha.163 - 2026-11-22

Fixed:
- **An agent stopped by a usage limit could pay for its retry again and again.** If saving its state failed right
  after the "carry on" message, every pass of the server sent it again; it is now marked sent at once.
- **Team: Summarize on a very long chat failed** (the whole history went to the model). The text sent is capped at
  100,000 characters, the oldest messages left out, and one summary of a chat runs at a time (no second paid call
  from another tab).
- **Team: files dropped while others were still uploading** left the first ones stuck on "…" and the message could
  not be sent.

Changed:
- Agents and Team: lighter code (about 1,100 lines less, same behaviour).

## 2.0.0-alpha.162 - 2026-11-22

Fixed:
- **Downloads in the iPhone / iPad app.** A file that took more than a moment to arrive opened inside the app,
  with no way to save it or go back. It now goes to the share sheet (Save to Files, AirDrop...): at once when it
  is quick, else from a **Save** button on a "File ready" notice.
- **Notices at the bottom on a phone.** They appeared at the top, over the buttons of the page; they now show at
  the bottom, within thumb reach. A tap on a notice no longer goes through to the file preview behind it, nor
  closes it.

## 2.0.0-alpha.161 - 2026-11-21

Changed:
- **Tool calls read in plain words.** Each card of a session says what Claude does ("Runs the tests", "Searches
  “useT”", "Reads app.py", "Restarts the service") with the real command in grey after it, instead of `Bash: cd … &&
  grep …`. A command that deletes or rewrites things for good carries a red **Deletes or rewrites** badge.
- **Reads in a row fold into one line.** Three files read and two searches in a row show as "Explored 3 files · 2
  searches"; a click lists them. Anything that writes or runs something keeps its own card.

## 2.0.0-alpha.160 - 2026-11-21

New:
- **Free up the video previews and thumbnails too.** Settings -> System -> Free up space has a new part, unticked
  by default, for the lighter video copies of the player and the file thumbnails (made again when shown).
- **Mark all sessions as read in one click.** The double tick at the top of the session list (as in Agents), and
  **Mark all as read** in the right-click menu of a project or a topic for its sessions only.
- **Comment a document, then send every comment to the session at once.** In the file viewer of a document opened
  from a session, select a passage and click **Comment**: as many as you want, they wait under the document like
  queued messages. **Send to the session** posts them as one message, each passage quoted with its comment.
- **Turn off the badge of any page.** Settings -> Features -> **Badges** has one switch per page with a counter in the
  sidebar (Home, Sessions, Team, Agents), all on by default: off, that page shows no number nor dot.

Changed:
- **Search answers faster while you type.** A common word or the first letters of one no longer slow the search
  palette down: the results come back several times sooner on a well-filled workspace.
- **A shorter bar in the file viewer.** Copy, download, Open in Files and Parent folder moved to its ⋮ menu,
  Preview / Source and Edit are icons: the file name has room again, on a phone too.
- **Shorter memory files by default: 100 lines (10 KB) instead of 200.** Every session reads the memory of its
  folder on each call, so the daily compaction now keeps them at half the size and long sessions cost fewer tokens.
  An installation that kept the default gets it at the next 05:00 compaction; Settings -> Memory sets another limit.
- **The Home badge turns red when a notification is an error,** as the Sessions badge does for a failed session.

Fixed:
- **Freeing up disk space no longer breaks a tool in use.** The download caches a running tool needs (an MCP
  server started with npx, for example) stay, and a cleanup that meets an update of the components waits for the
  next time instead of removing the version being installed.
- **A click anywhere in the message box now puts the cursor in it.** Its margins and the empty part of its bar
  used to leave the cursor outside, so what you typed went nowhere.
- **A file still uploading no longer vanishes when you go to another session or page.** The upload goes on and
  the file is back in the message box when you return. Same in the message box of an agent or a group.
- **After a compaction, Claude no longer answers its own summary.** A compacted session (automatic or **Compact
  context**) used to run one more turn in which Claude read the summary and summed it up again, so the same points
  came twice in a row. The summary now simply waits: your next message starts the fresh context with it, and that
  extra turn is no longer paid.
- **On a phone, the open sessions show as tabs in Zones mode too.** They were missing unless Tabs mode was on; a
  sideways swipe now goes from one to the next in both modes.

## 2.0.0-alpha.159 - 2026-11-19

New:
- **Free up disk space from Settings -> System.** A new **Disk space** card shows how full the disk is. **Free up
  space** lists what Harness can drop by itself with its size (old versions, download caches, system logs, apt
  packages, the trash), you untick what you want to keep; your projects and files are never touched. **Clean up
  with Claude** opens a session where Claude goes through every project, finds where the big folders come from
  and asks you before deleting anything.

Changed:
- **On a phone, an edit shown in a session wraps its long lines.** About 34 characters of a line fitted at 360 px,
  so every change made by Claude had to be scrolled sideways, line by line, to be read; each line now wraps in its
  column, next to its + / - mark. A computer shows the diff as before. Thanks to Anthony14FR.
- **On a phone, Settings opens on the list of its sections.** The 26 sections were only in a strip to swipe
  sideways (about six screens wide); they are now listed by group, one tap each. A computer still opens on General.
  Thanks to Anthony14FR.
- **On a phone, the Tasks page explains how to select on a touch screen.** The hint under the tasks no longer
  talks about Ctrl/⌘ + click there: it says to tap the round box. Thanks to Anthony14FR.

Fixed:
- **On a phone, the Files page opens on the folder.** It opened on an empty viewer asking to pick a file "on the
  left", with the folder hidden in the menu; the folder is now the page until you open a file.
- **On a phone, the Send button stays on the screen.** With many buttons under the message box (agent
  conversations, a running turn), the row now wraps instead of pushing Send off the right edge.

## 2.0.0-alpha.158 - 2026-11-19

New:
- **Jobs and agents start again right after the usage limit resets.** When a scheduled job or an agent run (started
  by hand, by a notification, by another agent or by its schedule) is stopped by the usage limit of your Claude plan,
  it starts again by itself one minute after the reset time Claude gave ("resets 4pm"), instead of trying every 30
  minutes. Settings -> Usage -> **Start again after the usage limit** (on by default) turns it off or changes the
  delay.
- **Mark all your agents as read.** On the Agents page, a **✓✓** button beside the chips of the list marks every
  agent and group with something to read as read at once, as if you had opened each of them (with a topic chip on,
  only that topic's). It shows only while something is unread. Thanks to Anthony14FR.

Changed:
- **Dependencies updated** (minor and patch versions only): Vite 8.3.8, React Router 8.5.1, TanStack Query 5.108,
  Zustand 5.1, Tailwind CSS 4.3.5, lucide-react 1.74, CodeMirror, FastAPI 0.163, Starlette 1.10, Pydantic 2.14.3,
  websockets 17.4 and their own dependencies. Thanks to Anthony14FR, who flagged them.
- **The session list loads about twice as fast on a busy server.** With thousands of sessions (scheduled jobs and
  agents add many), the list, the sidebar and the dashboard answer in half the time.
- **The Agents page loads faster when your agents have many runs.** The list of agents read the browser state once
  per run to count them; it now reads it once.
- **Mark a session as read or unread.** The menu of a session (right click, or a long press on a phone) in the
  session list and in the second sidebar has **Mark as read** / **Mark as unread**: the dot and the counters of its
  topic and project follow. A session marked unread stays so until you open it.
- **Hide the voice buttons you do not use.** Settings -> Voice -> **Buttons of the message box**: the mic button
  (dictation and voice messages) and the voice mode button can be turned off; they disappear from every message
  box, on every device.
- **A shorter toolbar in a narrow message box.** When the box is narrow (phone, side by side sessions), the model
  picker shows only its icon; its tooltip and its menu still name the model.
- **Clearer filters above the session list.** "All / Running / Unread" became an icon (all the sessions) and the
  two counters of the sidebar's Sessions entry, with the same colours: a click on a counter shows only those
  sessions, a second click shows them all again. A counter at zero is hidden.
- **Unread sessions are green on the dashboard too.** In the Activity card, a finished session you have not read
  yet has a green dot (it was orange), like in the session list; a failed one stays red.
- **Tasks open as a list on a phone.** The board shows one column at a time on a small screen: the Tasks page now
  opens on the list there, until you pick another view. Thanks to Anthony14FR.
- **More room to read a session on a phone.** With a single session open, the tabs bar is gone (it repeated the
  title under it); while you type, the tabs step aside like the place row; held sideways, the place rows are hidden
  so the thread keeps most of the screen. Thanks to Anthony14FR.

Fixed:
- **Sharp image previews in sessions.** A wide picture (a screenshot, a photo in landscape) looked blurry in
  the thumbnails of the thread, of the attachments and of the message box: its thumbnail is now high enough for its
  box.
- **Nothing you asked or typed is lost when you open another page.** A side question ("Question" on the waiting
  messages) and its answer were gone after a visit to Agents or any other page: they stay now, even after a reload.
  The text being written in a Team chat is kept per chat. A dictation still being transcribed, or a recording when
  you leave the page, lands in the draft of its box. Queued messages taken back ("Edit") while you leave go to the draft.
- **`maxxing agents list` answers several times faster when you have many agents.** It read every scheduled job
  again for each agent; it reads them once now (with 24 agents: about 290 ms down to 60 ms).
- **A diff keeps its line numbers in sight when scrolled sideways.** In the Changes view and the pull requests, a
  long line scrolled the numbers, the + / - and the `@@` headers off screen (often on a phone): they stay at the left
  edge now. Thanks to Anthony14FR.

## 2.0.0-alpha.157 - 2026-11-18

New:
- **A daily budget for the whole server.** Settings -> Usage has a **Daily budget** in dollars (0 = none, as
  before). You get a notification at 80 % and an alert when it is reached; from then on the scheduled jobs and the
  agents wait for the next day, while your own messages and **Run now** still run. The card shows what today cost
  so far (at the price Claude Code reports; on a subscription, what the same turns would cost with an API key).
- **Devices: Claude uses your own computers and phones.** Install the small Harness Link app on a Windows, Mac or
  Linux computer (one command to paste) or an Android phone (a QR code), accept it, and Claude can look at its
  screen, click, type and open apps, for what only exists there. Per device: **View only** (Claude looks and guides
  you) or **Control**, and which projects and agents may use it. Watch it live, take over at any time and hand it
  back with a word; Claude asks you for passwords, codes and captchas. On a computer, Harness Link runs only while
  you let it: type `harness-link` in a terminal, it shows there what Claude does, and Ctrl+C stops it. Off by
  default: Settings -> Features -> Devices. A computer with several screens: pick the one Claude uses in the device's
  row, and Claude switches screens by itself when it needs another one. [Show me](#show:devices)
- **Several sessions at once.** In the session list, click a session then Ctrl+click (Cmd on a Mac, or Shift) another:
  all the sessions in between are selected; Ctrl+click on a topic or a project selects all of its sessions. A bar
  then opens, closes, archives or deletes them in one go (Delete key to delete, Escape to let them go).
- **Confirm from the keyboard.** In a confirmation window (deleting a session...), Enter confirms at once, Escape
  cancels, the arrows move between the buttons.
- **Copy the text of a file.** The file viewer has a **Copy the text** button (in its "more" menu on a phone), and
  the Files page the same lines in the menu of a file. A Markdown or HTML file gives two choices: **Copy the
  source**, or **Copy as plain text** (the words as you read them, without the marks). A Word document copies as
  Markdown or as plain text, a workbook as cells that paste into a spreadsheet, a PDF as the text read in its pages,
  code, text and CSV files as they are.
- **Chain your agents.** An agent can now start by itself after another one: in its **When it works**, add **After
  another agent…**, pick the agent and which of its runs count (those that succeed, those that fail, or all), and,
  if you want, words its result must contain. Each automatic run of the first agent then hands its result to the
  next one: a researcher on a schedule, a writer after it, an editor after the writer. **Try with its last result**
  checks it at once. From a terminal: `maxxing agents after editor writer`.

Changed:
- **The HUD is gone.** The floating bar that showed one session over your other apps and shared your screen is
  replaced by Devices: add your computer in **View only** and Claude sees your screen and guides you, without ever
  clicking.
- **"Browser of my PC" is gone.** It was prepared but never downloadable; Devices does it and more (Claude uses
  the whole computer, not only a browser).

Fixed:
- **Tabs.** The shown tab is now an oval that glides from tab to tab, the other tabs lose their grey background,
  and the line that cut across the shown tab's border is gone. On a phone the tabs scroll from one edge of the screen
  to the other instead of being cut short of it.
- **A session that ended in error turns its counter red** (sidebar, ☰ button, project and topic of the list), instead
  of the green of a finished one.
- **The automatic update really updates.** "Update by itself when nobody is here" stopped for good at the first
  version that came with an upgrade note (about one version out of two), without saying why. A note no longer holds
  the update back: Harness updates, then tells you in the notifications that there are notes to apply (open the
  update topic and say "update"). Under the switch, Settings -> Updates now says when it last looked and what it
  found ("waiting, someone is on the interface", "a session is working", "up to date"...), and a busy server is
  looked at again after 5 minutes instead of 30.
- **Dependencies with a known vulnerability are updated.** The OpenTelemetry API used by the server
  (GHSA-mf5v-w3w3-f6cg) and Soup Sieve in the web scraping tools (GHSA-mmhr-3c5m-f64f), both could be slowed down by
  crafted input; uv 0.13.8 (it trusted a certificate authority that was revoked, GHSA-hq85-5cpj-mr62); fast-uri in the
  video tools (GHSA-333x-w4r6-6crp and three others). Scrapling and its browser stay on the same versions. Caddy is
  updated by the system (`apt upgrade caddy`, 2.11.5 or later fixes GHSA-8qx7-j2v2-x6q5).
- **The weekly "Check dependencies for vulnerabilities" job no longer shows "Failed" when it finds something.** The
  finding is in the notifications; "Failed" now only means the check itself could not run.

## 2.0.0-alpha.156 - 2026-11-15

New:
- **Voice mode: talk with Harness out loud.** The new button in the bar of a session (or in the box of an agent) starts a call: a voice
  answers you at once, hands real work to the session in your own words (the same Claude, files and tools), tells
  you now and then what it is doing and reads the outcome out when it is done; what you add while it works joins
  the work in progress, and "stop" stops it. Speak to cut the voice: it lowers its volume at once, stops when it is
  sure it is you, and says its sentence again if it was only noise or a "yeah"; what you add right after your
  sentence gets one answer for the whole. The pause before your sentence ends is yours to set; a short tone tells
  you when a call connects and when it ends. One language per call, yours.
  By default the voice runs on your server (free, private, several French and English voices and their speed); in
  Settings -> Voice you can switch to a realtime voice from OpenAI or Gemini on your own key, which Harness finds in
  the Keys vault; a long cloud call goes on by itself when the provider renews its connection.

Improved:
- **One message box everywhere.** Sessions, agents, agent groups and Team chats now share the same box: the same
  look, the same keys, the same file chips, Send in the same place. Each keeps its own tools: the model in a session or
  with an agent, the recipients in a group, polls in Team. With an agent, **Stop** and **New conversation** sit next to
  Send; replying to a run or to a Team message shows as a card on top of the box; Team gets dictation.
- **Compaction gauge.** Next to the model, in the message box of a session or an agent: how close the conversation is
  to its next automatic compaction (a bar with the tokens when there is room, a ring with the percentage on a phone
  or in a narrow column). It replaces the context gauge of the session header.
- **Clearer words for a message added to a running task**: the button is now **Add to task** and the message is
  marked *added to the running task*, with a tip saying what it means (it was "added to the plan").

## 2.0.0-alpha.155 - 2026-11-15

Fixed:
- **An app left open over an update reloads by itself.** Opening the phone app (or a tab left open) after the server
  was updated showed a red error asking to reload; it now loads the new version by itself, and when it cannot, a
  calm "Harness was updated" screen offers Reload.

## 2.0.0-alpha.154 - 2026-11-15

Added:
- **Claude: you are told before the sign-in of your server ends.** A sign-in made with `claude` then `/login` on
  the server now has an end date, and every session stops on that day. Ten days before, the bell (and Telegram)
  and `maxxing doctor` give the date and what to do: sign in again, or paste a long-lived token in Settings ->
  Claude. Needs Claude Code 2.1.318 or newer (it updates by itself); a token or an API key is not concerned.
- **Sub-agents can run at their own effort**: `CLAUDE_CODE_SUBAGENT_EFFORT` (Claude Code 2.1.316+) set on the
  service now reaches the sessions, like the other Claude tuning variables.

Fixed:
- **Agents: a turn cut short on Fable 5.2, Fable 5.1 or Sonnet 5.5 is counted at its real price.** The estimate
  used the price of the first Fable (10 $ / 50 $ per million tokens, cache reads 1 $) for every Fable: Fable 5.2
  costs 8 $ / 40 $ and its cache reads 0.20 $, so such a turn weighed up to five times too much on the agent's
  daily budget.
- Before the list of models is first read from Anthropic, the Fable offered is Fable 5.2.
- **Agents: no more false "The sandbox cannot run on this server" warning.** Since 2.0.0-alpha.152 the check ran
  inside the Harness service, whose own protections stop it, so every sandboxed agent showed the red banner
  ("Missing: user namespaces") while its runs worked. The check now runs where the runs do.

## 2.0.0-alpha.153 - 2026-11-15

Fixed:
- **Agents: your conversation with an agent is really free again.** An agent in **accept edits** or **default**
  (every Protected agent runs in accept edits) took that mode into your conversation too: its commands and its
  MCP tools were refused there, with nobody to ask, so it could not do what you had just asked. Your conversation
  now runs in the mode of the agent's topic, like any session of that topic, as intended; its runs keep their own
  mode, sandbox and approvals. The agent is also told, in your conversation, that what you ask needs no approval.
- **Sessions: a message sent while background work runs reaches the task, "Add to plan" works again there.** When
  the last background command or sub-agent of a turn ended, Claude started a short turn by itself - and sometimes
  new background work - but the task could no longer receive anything: a message waited until all of it was over,
  **Add to plan** did nothing or said the message "could not be added to the running turn", and **Steer** (or
  sending with it) stopped the task and its background work to start again. Same after such a stop: nothing could be
  added to the whole next turn. The message now goes to the running task in both cases, and the background work
  goes on.

## 2.0.0-alpha.152 - 2026-11-15

New:
- **Git: start a session from a repository, a branch or a commit.** Right click a repository in the list of the
  Git page, a branch label or a commit of a graph (long press on a phone; also in the ` ```git ` blocks of a
  conversation): **New session…** asks for the project and topic, then opens a session there with what you
  clicked already typed in the message box (the repository and where it is cloned on the server, the branch or
  the commit). Nothing is sent: you write what Claude should do. The topic of the clone is proposed when the
  clone is inside one, else the topic you picked last time. A repository of the list also has **Open on GitHub**
  and **Copy the GitHub link**.
- **CPU priorities: what you watch goes first.** When the processor is full (a video render, a big build, several
  sessions), the interface comes first, then your sessions and agents, then scheduled jobs and heavy work - which
  slows down a little, never stops. On by default (Settings -> System); nothing changes while the processor has room.
  Click the CPU meter at the bottom of the sidebar to see who takes the processor; it turns amber and says "waiting"
  when programs wait for it, and a processor full for 10 minutes becomes a health alert. [Show me](#show:cpu)
- **`maxxing heavy <command>` and `maxxing video render`.** Long renders, encodes and builds started this way run
  with the background priority, with the same output and exit code; Remotion videos render this way.
- **Harness Browser: a browser on your server for Claude and you.** For sites without an API, Claude opens pages,
  clicks and fills forms in a Chromium of your server, and you watch it live, take over for a captcha or a sign-in
  and hand back. Off until you turn it on (Settings -> Features -> Harness Browser); then every session has it (a project
  or a topic can say no: its menu -> **Browser...**) and an agent once you turn it on in its settings. **Settings -> Browser** has **your browser** (also
  opened from the sidebar's Browser line or Ctrl+K, in a window over any page), the **profiles** and the **connections**. **Each project has its own profile** (sign-ins, connection), made by
  itself: its sessions and its agents share it, so you sign in once for all of them; add more profiles to keep an
  agent apart. A profile's page shows its agents' browsers live (**Persistent**) and a journal of the browsers its
  sessions opened (**Temporary**, closed once the session no longer uses them); an agent's info panel shows its
  browser at the top, with its profile under it. Each browser only sees its own tabs. The **⋮** of the live view
  changes the profile, the connection, the search engine and the picture (smooth or sharp) without leaving the page.
  **Connections** send a profile's pages out by your phone (Tailscale), a rented proxy or a WireGuard box instead of
  the server's data-center address, which some sites block; the eye next to a profile's connection shows the address
  the sites see. When a connection is down, the profile waits and you get a notification - never the server's address
  behind your back - and Claude goes on once it is back. The address bar searches (Google, DuckDuckGo or Bing) what is not an address; copy, paste, the page's messages
  and its file buttons work from the live view; the browser speaks your language and keeps your time zone. The live
  view keeps up with a slow connection. It opens any public site, never your server or your local network; the runs of
  an agent in its sandbox open only its domains, the same as its commands, and a site they were refused comes as a
  notification with **Add this domain**. An asleep browser shows a small window in its
  project's colour. **My browser** shows its picture, its profile and its connection, and opens with a click. Ask a session to turn it on (`maxxing browser enable`) or why it has no browser: the skill `maxxing-browser` guides it. [Show me](#show:browser)

Changed:
- **Git: the repositories are in the list on the left.** The second sidebar of the Git page now lists the
  repositories themselves, one after the other, under **On this server** and under each GitHub account: one click
  opens a repository, and you go from one to the next without coming back to a page of cards (those pages are
  gone: nothing is shown beside the list until you pick a repository). Each line shows what there is to do
  (commits to push ↑ or to pull ↓, files changed, private, cloned here), the list's search filters it, and a
  click on **On this server** or on an account folds its repositories. The refresh button is in the head of the
  list.
- **Git: a commit links to GitHub.** In a graph (the Git page and the ` ```git ` blocks of a conversation), the
  short id of a commit that is on GitHub is a link to it, and the details of a commit of a server's clone have the
  **GitHub** link too (before, only a right click offered it).
- **Agents: when you talk with an agent, it is not limited and asks nothing.** Your conversation with an agent now
  runs like a session of its topic: no sandbox and no approvals, even when the agent is protected, because you just
  asked. Its runs (schedules, webhooks, e-mail, notifications, another agent, **Run now**) keep its sandbox, its
  domains and **Ask before risky actions**, as before. In the conversation it still sees only its own keys, never
  reads the vault, and a change of its safety settings still waits for your OK.

Fixed:
- **Agents: a long conversation is summarized from its first answer on, like a session.** The conversation with an
  agent (and an agent's part in a group) followed the compaction rules of Settings -> Claude only from your second
  message: a first answer that filled the context was not summarized. The runs of an agent (a schedule, a webhook)
  are still never summarized.
- **Agents: the summary of a long conversation no longer shows up as the agent's answer.** When Harness summarized
  a conversation with an agent, the summary (and a short reply to it) appeared in the agent's flow as two answers,
  and on Telegram when the agent writes there. They are now kept out, like in a session; their cost still counts in
  the agent's daily budget.
- **Code mode: closing a terminal right after opening it no longer risks stopping Harness.** In the first
  instant of a terminal, its shell is not yet apart from the server: closing or resizing it then could send the
  stop signal to the server too. It now goes to the shell alone until the terminal has its own group.
- **Agents: the sandbox is tried for real.** On recent Ubuntu versions, the system's own AppArmor profile over
  bubblewrap made every command of a Protected agent fail, while the agent page, `maxxing doctor` and `maxxing
  agents sandbox-setup` said the sandbox was ready. The check now starts it, says what is wrong, and `maxxing agents
  sandbox-setup` (as root) repairs it and prints how to undo it.
- **Memory: the project's and the workspace's memory are read again.** Claude Code only loaded the `memory.md` of
  the session's own folder: the memory of the levels above (project and workspace; the topic's too for an agent)
  was never read, in sessions as in agents' runs. Harness now passes it with each turn.
- **Agents: an agent in "accept edits" can work without the sandbox.** It could neither read its topic's files nor
  write in its writable folders. It now reads its topic, writes in its folder and its writable folders, and can hand
  work to another agent or post to the feed. A Protected agent reads its topic with Claude's own tools too, and a
  run started by outside text no longer asks for each file it reads there.
- **Agents: a run no longer gives itself rights.** A run that changed its own settings (`agent.json`: budget, keys,
  permissions) kept them for its next runs. The file is now put back as it was and the conversation says so;
  changes of its `.mcp.json` and `.claude/settings.json` are reported too. A run can no longer start a session or a
  scheduled job with your rights (`maxxing sessions new|send`, `maxxing cron run|restore`).
- **Agents: a run asked while another holds the budget waits.** `maxxing agents run`, **Run now** and work handed
  by another agent were refused ("the rest of today's budget is held by the run in progress"); they now wait and
  start when that run ends.
- **Agents: smaller fixes.** Deleting an agent removes its webhook (its URL kept answering); a task is 100,000
  characters at most (a huge text was sent, and paid, whole); an imported Claude Code agent file that asks for
  bypass is created in accept edits; the ready-made agents that only check or sum up (uptime, orders, sales, mail
  sorting) run on the small model, about 18 times cheaper per run; `maxxing agents create` warns about a key that
  is not in the vault.
- **Git: test repositories no longer fill "On this server".** A repository left in a `tmp`, `temp` or `scratch`
  folder (the trial clones a session or an audit makes) was listed like a project, at the top when it was the most
  recent: names like `r3` on `master` nobody recognised. They are no longer listed (a graph of such a
  repository still opens by its path), and an empty `.git` file, as some tools leave in their cache, no longer
  shows as a repository in error.
- **Git: the GitHub side of a repository stopped at about 100 commits, without "Show more".** The history of the
  default branch is now read as far as the page asks (200, then up to 1,000 with **Show more**).

## 2.0.0-alpha.151 - 2026-11-14

New:
- **Chips for names and commands.** When you pick someone from the `@` menu (a session, an agent, a Team contact or
  group), the name becomes a chip right in the box, and stays one in the sent message: a click opens that session or
  agent. A `/command` or skill at the start of a message is a chip too, in sessions and in an agent's conversation.
  The `@` of an agent group use the same chip.

Fixed:
- **Memory: a heavy memory.md no longer goes unnoticed, and sessions stop being summarized after almost every
  message because of it.** A `memory.md` is part of the instructions of every session of its folder, and Claude
  sends it again in full each time it changes. The nightly clean only counted lines: a file of 100 lines made of
  very long bullets (70 KB, about 30,000 tokens) stayed "under the limit", was added to the conversation again at
  each note written, and the session reached the automatic summary every two or three messages. The limit of
  Settings -> Memory now also weighs the file (1 KB for 10 lines: 200 lines = 20 KB): heavier files are shown in
  red, `maxxing memory` flags them, and the nightly clean (or **Clean now**) shortens their bullets. Claude is
  also told to write one or two lines per note. Nothing to do: tonight's clean shortens the files that are too
  heavy; **Clean now** does it right away.
- **Sessions: background tasks no longer look stopped when you send a message.** A message sent once the answer is
  written, while commands or agents still work in the background, goes to the same Claude: they keep running. The
  conversation showed them as "interrupted" all the same and took away the "N running in the background" bar. They
  now stay shown as running, with their bar, until they really end. They are only shown as interrupted when they
  were: after **Stop**, or when the message had to start a new Claude (the model, Plan mode or the permissions
  of the session changed in between, or the message names an MCP server that was not loaded).
- **Sessions: with "Load MCP servers only when a session needs them", background tasks were sometimes stopped
  for nothing.** The servers a message gets can change from one message to the next (another session of the topic
  used a new one, a server was named once and never used): that alone started a new Claude and stopped the
  commands and agents running in the background. Such a message now goes to the same Claude, and the new choice
  applies once that work is over. A new Claude is still started when your message names a server that is not
  loaded, or when Claude asked for one; the line in the conversation now says which server.
- **Agents: on a phone, Deny / Allow no longer go off screen while the agent works.** On an agent's page, a
  request waiting for your answer was drawn above the turn going on and its steps (up to 12 lines), so the two
  buttons were pushed out of view and the agent looked stuck. The request is now the last thing of the
  conversation, under the turn that asks.
- **Files: on an iPhone, a video no longer stays at 0:00 once the player's volume was lowered.** An iPhone does
  not let a page set the volume, so the player's slider sends the sound through the browser's audio engine. When
  that engine was not running (Harness installed on the Home Screen, back from the background), the video showed
  as playing and never moved; the same video played in Safari, where the volume was never touched. The sound now
  takes that path only once the engine really runs, and pressing play wakes it: until then the video plays at the
  level of the phone's buttons.

## 2.0.0-alpha.150 - 2026-11-13

New:
- **Files: Word, Excel, PowerPoint and OpenDocument files open in the viewer.** A `.docx`, `.pptx`, `.odt` or `.odp`
  shows as a page of text (headings, lists, tables, links, its pictures, one section per slide with its notes), a
  `.xlsx` or `.ods` as a table per sheet with the column letters, the row numbers, a filter and the sheets as tabs at
  the bottom - on the Files page and when a path is clicked in a conversation, with nothing to install. The words
  and numbers of the file, not its layout: **Download** gives the original. Old `.doc` / `.xls` / `.ppt` still
  download.
- **Files: a PDF reads on a phone.** Where the browser shows no PDF inside a page (most phones: an empty frame or
  the first page only), the PDF now opens page by page, as far as the last one: two fingers, a double tap or
  **− / +** zoom, pages load as you scroll and the bar shows the page you are on. On a computer the browser's own
  reader stays.
- **Glass material** (Settings -> Appearance -> Material): the bars, menus, dialogs and the search window become
  see-through and blurred over a soft backdrop in your accent color, in dark and light mode; cards, the message box,
  buttons and the selected row become liquid glass (a see-through fill with a bright edge and a sheen, the selection
  tinted by your accent). Menus and the message box stay nearly opaque so text reads easily, the folded list shown
  over the page is no longer see-through, the phone menu shows the backdrop too, and no accent outline around the
  message box. Solid stays the default.
- The highlight of the current page in the sidebar and of the chosen option in switches glides to the one you click.
- Extensions (pages and HTML widgets) follow the Glass material too: their cards, tiles and secondary buttons
  become liquid glass like the app's.
- The interface and the pages now appear top to bottom, in order: at startup, in the sessions list, in Settings and
  on the dashboard (a card's content after the card).


Changed:
- **Files: the viewer opens faster.** A file clicked in a conversation used to wait three times before anything
  showed: for the viewer itself, for a look at its folder, then for its date. The viewer is now ready before the
  click, and a file with a known extension asks for its content at once: on a connection of 8 Mbit/s, an image, a
  video, a Word or Excel file, a PDF or a file of code shows two to four times sooner (0.2 to 0.5 s instead of 0.5
  to 0.9 s). A big image no longer downloads its original on a light connection before you zoom, and a PDF read page
  by page asks each page once instead of twice.
- **Clearer backgrounds: you see at a glance what you are looking at.** The sidebar, the list beside it and the page
  no longer share the same background: the sidebar is the darkest (the lightest grey in light mode), the list is one
  step lighter, and the page sits in a panel with rounded corners; cards, menus and dialogs each come one step
  nearer. The same steps apply everywhere, with the neutral or tinted background and every accent color.
- **Sub-agents: one line instead of two.** The bubble above the message box that said "8 subagents running" is
  gone: the last line of the conversation says it (or adds "· 8 subagents" after what Claude is doing) and a click
  on it lists them, as the bubble did.
- **Hovered and selected rows look the same everywhere.** Light fills (hover, selection, quiet zones) are now three
  shades of the text color instead of a different grey on each screen, so a row reacts the same in the sidebar, a
  list, the page or a card.

## 2.0.0-alpha.149 - 2026-11-13

Changed:
- **Files: the preview loads in the shape of the file.** While a file opens (a path clicked in a conversation, the
  Files page), the viewer no longer shows the same grey bars for everything: a picture frame for an image, a page for
  a PDF, a page of text for Markdown, a table for a CSV, numbered lines for code, a player for a video or a sound, a
  card for the rest. A light band sweeps over it, and a file that opens at once no longer flashes a loader.

## 2.0.0-alpha.148 - 2026-11-13

New:
- **Separate copy: one session, one branch, one folder (Code mode).** A new session in a topic with a git repository
  can work on a **separate copy**: its own folder (`worktrees/` in the topic) and its own branch (`session/<title>`),
  so two sessions on the same repository never step on each other. A command per repository prepares each new copy
  (`npm ci`, `uv sync`…), the `.env` files and those named in a `.worktreeinclude` are copied, and each copy has
  10 ports of its own for its dev servers (`$MAXXING_PORT`). A bar above the composer shows the branch against `main` and
  ends it in one click: **Open a PR** on GitHub, **Merge into main** otherwise, or **Discard**; files left are committed
  first with a message Claude proposes, and a conflict is handed to Claude in the session. Once its PR is merged on
  GitHub, **Remove the copy** takes the copy and its branch.
- **Pull requests in Harness.** A pull request opens in Harness from the Git page (Open / To review / Closed) or from the
  badge of the Changes view: its conversation, its files with the same diff as the Changes view, comments on lines,
  checks; **Comment**, **Approve**, **Request changes**, **Merge**, **Close**. **Work on this PR** starts a session on a
  separate copy of its branch; **Ask Claude to review** starts one in plan mode that drafts the review as a card you
  publish yourself. A pull request from outside the repository is marked and its sessions start in plan mode; the
  copy of a pull request from a fork or from outside runs nothing by itself (no preparation command, no `.env`
  copied). A PR opened from Harness starts from the repository's pull request template.
- **Claude writes the PR and watches it.** **Open a PR** shows a title and a description Claude wrote from the
  conversation, the commits and the diff (you can change them). While the PR is open, a failed check, a conflict or a
  comment from someone of the repository wakes the session up: Claude fixes, pushes and says what it did - once per
  event, 4 times a day at most, never for comments from outside the repository. The eye beside the PR in the bar of
  the copy turns it off.
- **Big diffs shown whole.** A PR's files show their whole diff; a file too big for GitHub links to it; a minified
  line is cut until **Show all**.

Changed:
- **Session shortcuts list the new keys.** The shortcuts window of Sessions now shows `/` (commands at the start of
  a message), `@` (name a session, an agent or a contact), Ctrl/⌘+Shift+V (paste as text) and, with Code mode on,
  Ctrl+J (open or close the terminal).
- **`maxxing sessions new`: start a session from the command line.** `maxxing sessions new acme/blog "Write the
  newsletter"` starts a session in that topic with a first message (`--title`, `--model`, `--effort`, `--file`).
  Claude can use it from a session or from an agent that is not in its sandbox, like `maxxing sessions send`: the
  message says which session started it, and sends in a row stay limited to 3. Agents keep `maxxing agents create`,
  `run` and `send`, which a session can already use.
- **Agents: the message box works like a session's.** The microphone sends a voice message directly (Settings ->
  Voice -> Send voice messages right away, on by default): the recording shows at once in the conversation and its
  words under it once the server has transcribed them, instead of waiting for the transcript before sending. The
  model and the intelligence are picked under the box and change the current conversation (before, a model picked
  there only counted for the next new conversation). `/` opens the same menu as in a session: `/model`, `/effort`,
  `/new` (new conversation), `/compact` and the skills of the topic.
- **Sessions: compaction follows the model's context window.** The thresholds of Settings -> Claude (automatic
  compaction 300k, compact when you come back 200k, smart resume 100k) were the same for every model: on a model
  with a 200k window they were out of reach, so a long session was never summarized by Harness between two messages
  and Claude Code compacted it by itself in the middle of its turns, near the end of the window (measured on one
  server: 47 times in 3 days, about 75 s of waiting each). A threshold now counts as at most the model's window
  minus 70k (130k on a 200k model); the note of the compaction says so. Models with a 1M window: no change. An
  automatic compaction is also skipped when the context is mostly what every new thread loads anyway (CLAUDE.md,
  memory), like the two other rules.
- **Sessions: a turn that stops short says it in one card, with a button.** When Claude stops before the end
  (usage limit reached, Claude's servers down, a crash), the thread no longer shows Claude Code's raw sentence, a
  red technical line and the same line again above the message box: one card says what happened in plain words
  ("Usage limit reached"), with **Resume** (sends "Continue where you stopped."), the model of the next turn right
  beside it (to resume with another one), a link to the usage page when a limit is the cause, and the technical
  lines behind **Details**. Once you have resumed, the card stays as a trace, without its buttons.

Fixed:
- **Settings: `localtime` is no longer accepted as a time zone.** tzdata ships it as a link to `/etc/localtime`;
  written by `PUT /api/settings`, `maxxing init --timezone` or the installer, it made `/etc/localtime` point at
  itself: the server silently fell back to UTC, and every scheduled job then ran twice (once at the right time
  by the catch-up, once an hour or two later by cron). `maxxing doctor` already reports the mismatch (time zone
  line); the fix is `timedatectl set-timezone <zone> && systemctl restart cron`.
- **Scheduled jobs: no double run when the server's clock is not the configured time zone.** With the system
  zone changed or broken outside Harness (server clock on "follow"), cron fires on the system clock while the
  catch-up looked for missed runs in the configured zone: each job was "missed" at its displayed time, caught up
  a few minutes later, then started again by cron. The catch-up now follows the clock cron really fires on: the
  job runs once, at the system's time, until the zones are put back in line (`maxxing doctor`, time zone line).
- **Videos: going back on the bar goes back.** While a video played, a click earlier on its bar (at 0:07, back to
  0:01) could do nothing: the playback carried on from where it was. It happened when the player changed to the
  lighter copy at that very moment, more often on a slow connection. The player now goes where you clicked.

## 2.0.0-alpha.147 - 2026-11-13

New:
- **The sidebar says how the server is doing.** "All good" at the bottom of the sidebar (and of the phone menu) is
  now one short sentence in your language, about the most pressing thing only: a problem in plain words ("The backup
  is gathering dust."), "Running hot! CPU at 92%.", memory or disk filling up, more than ten unread notifications,
  finished sessions waiting, agents with news, sessions at work. For the Claude plan, a light forecast: at the pace
  of the current window, the quota runs out before its reset ("At this pace, 5-hour quota out by 16:40 (resets
  18:00)."), or it will hold. Two lines at most; a click leads where it is dealt with.
- **Sidebar: four icons on the last line.** Settings loses its name there: Settings, light / dark, presentation
  mode and Help are four icons in the middle of the line (names on hover), on a computer and in the phone menu.
- **Sessions: Tabs or Zones.** Two modes, one switch at the top right (Alt+T): **Tabs** shows one session at a
  time with the open ones as tabs above, **Zones** puts them side by side. The switch is one icon left of
  **New session**, no text, in the colour of the other icons of the bar: it draws the mode in use, and its bars move from one picture to the other when
  you change (tab heads drop into columns, columns go back up into tabs). A new browser starts in Tabs; a browser
  that already had its sessions keeps its mode.
- **Sessions: the change of mode moves.** Going from Tabs to Zones, every session comes down from its tab and
  unrolls into its column, one after the other; back to Tabs, the tabs rise from the columns and the session that
  stays glides to the middle. Nothing jumps any more (and nothing moves when reduced motion is asked for).
- **Sessions: Add to plan.** **Add now**, on the waiting messages, is now called **Add to plan**: it hands them to
  the running task without interrupting it, Claude reads them at its next step and goes on with them in mind.
  **Steer** remains the one that interrupts to be read at once. The message is marked *added to the plan* in the
  conversation.
- **Sessions: no more page title.** On a computer the title and its description are gone: one bar holds the tabs,
  the switch and the actions (the buttons keep only their icon when the tabs need the room).
- **Feedback: your own Harness reads the message first.** A question, a setting or something that already exists
  is answered in the window; a change specific to your installation (another model, a custom endpoint, another
  account, a tool of yours) gets a ready request and **Open a session**; only real bugs and general ideas go to the
  team. **Send it to the team anyway** is always there, and the check never holds a message back.
- **Import from Hermes or OpenClaw.** The prompt given to the old agent names the places these agents really use
  (Hermes: `SOUL.md`, `memories/`, its scheduled jobs, profiles; OpenClaw: the workspace files, its own skills, its
  job store), asks for your language, leaves out the stock skills and says how to zip without `zip`. A zip made one
  folder too high is read instead of being set aside whole, skills sorted in categories are imported one by one,
  `memories/MEMORY.md` and `USER.md` go to the root memory, and a new project or topic keeps its description.
  `maxxing import ZIP` prints the last step (the message that lets a session create the tasks, propose the scheduled
  jobs and list the keys).
- **Claude knows the code tools of a session.** Asked for a terminal, it points to Code mode (Ctrl+J, `/terminal`)
  instead of offering SSH; asked to undo a turn, to "Revert to before this message" and the Changes view. The help
  topic knows Tabs and Zones, the intelligence of a session, `/` commands, `@` and `maxxing team send`.

Fixed:
- **Sessions: a side question works while the session is on its first turn.** Asked during the first turn of a
  session, or during the first turn after its context was compacted, a side question was refused with "this session
  has not answered once", even with a whole conversation above. It is now answered from what the session has done
  so far.
- **Small fixes.** The icons of the sidebar's last line are bigger to the finger; a long chat name no longer pushes
  the Team message popup off screen; a WebFetch approval with a malformed address no longer breaks the list of
  approvals; `maxxing agents show` reads a role file that is not UTF-8, and `maxxing agents set` with a too deeply
  nested value says so instead of crashing.

Security:
- **Changes view: a diff no longer runs a program named by the repository.** A repository whose `.git/config`
  declares a `textconv` converter (with `.git/info/attributes`) had it run by the server when you opened a file's
  diff in Changes or asked for a commit message. Both now read the files as they are, like the Git page.

## 2.0.0-alpha.146 - 2026-11-13

New:
- **Code in a session.** When Claude changes files of a git repository, a button under its answer sums it up
  (**app · 3 files · +12 −4**). Click it: the changes open in the file viewer, one block per repository with its
  branch, its pull request and the checks. Pick **This turn**, **Whole session**, **Not committed** or **Whole
  branch**; click a file for its diff (← / → between files). **Undo this file** or **Undo all** without a
  confirmation (**Restore** for 10 seconds). **Commit** (leave the message empty and Claude proposes one), **Push**,
  **Open a pull request**, **New branch**. Click line numbers in a diff, then **Ask Claude**: the lines go into your
  next message. [Show me](#show:code)
- **Revert to before a message.** Right click (long press) one of your messages whose answer changed a repository:
  the files go back as they were just before it, with **Restore** for 10 seconds.
- **Code mode: a terminal under the conversation.** Settings -> Features -> Sessions -> **Code mode** (off by
  default, your password is asked to turn it on). Then **Ctrl+J**, **/terminal** or the session's options open a
  terminal in the session's repository, one tab per terminal, **Send the selection to Claude**; it survives a page
  reload, closes after 30 minutes without activity. Keys for a phone. Never for agents.
- `maxxing doctor` lists the programs started by hand that have been running for more than a week.

## 2.0.0-alpha.145 - 2026-11-12

New:
- **An Extensions folder in the sidebar.** The extension pages you pin no longer sit among the pages: they are in an
  **Extensions** folder at the end of them. Click it to unfold or fold it (it stays as you left it), drag a page in it
  to reorder. Folded sidebar: its icon opens the same list beside it; on a phone it is in the menu of the drawer.
  Which pages go in: Settings -> Pages (**In the sidebar**) or the pin of a page. The Extensions page is gone: every
  page, pinned or not, is in Settings -> Pages and in the search (Ctrl/⌘+K). A page you had placed between two pages
  moves into the folder.
- **Team: Open in a bubble.** A chat in the Team page has **Open in a bubble** at its top: it goes into a bubble at
  the bottom right and you are back where you were. The chat icon hidden in the sidebar's Team entry is gone; this
  button also brings the bubbles back after their × hid them.

## 2.0.0-alpha.144 - 2026-11-12

New:
- **A tidier session header.** The plan, bell and HUD buttons left the header: the **…** of a session (or a
  right-click on its header, a long press on a phone) opens a window with the *Plan mode* and *Notify me on
  Telegram* switches, then Compact, Summarise & restart, Open the folder, the HUD, the column actions (Detach,
  Stack, Layout) and Archive / Delete. A small checklist or bell next to the topic shows what is on. *Move left /
  right* (drag the grip) and *Copy ID* are gone. Plan mode is also `/plan` in the message box.

## 2.0.0-alpha.143 - 2026-11-12

New:
- **Every page with a list works the same way.** Agents, Team, Infra, E-mail, Files, Tasks, Notifications, Sessions
  and Git: the page's title is what you picked in its list (the page's name is at the top of the list), the 🔍
  facing the list's title filters the list, its filters sit on one line, one purple button with its label. Agents:
  the **Overview** (was the Office), **New group** in the ▾ of **New agent**. Team: one header. Files: the path under
  the title. Tasks: projects without an open task folded, and a search that finds tasks. E-mail: the real number of
  unread mails (no more 99+). Notifications: readable source names.
- **Git, simpler.** The list holds the sources: this server, then one line per GitHub account; each shows its
  repositories as cards. A repository opens its graph over the whole width, with a **Server | GitHub** switch when it
  has both.
- **Infra, calmer.** Colours tell a state only (down, to watch, fine); the places are grey. "How it works" and the
  tabs' notes open from the **?** of the header instead of coming back by themselves; the search is the list's, the
  project filter sits in the header.
- **Phone: one drawer.** ☰ at the top left opens the sidebar of the computer; a page with a list slides to its
  list, **‹** goes back to the menu. Search: the field at the top of the menu, and the 🔍 facing each list's title.
- **Sidebar's last line.** Settings, then light / dark, presentation mode and Help as icons. The health line opens
  the Notifications, or a window with one card per open problem (Open, Seen).
- **Commands with `/` in the composer**, as in Claude Code: type `/` and a menu lists the session's commands
  (`/model`, `/effort`, `/plan`, `/compact`, `/handoff`, `/new`, `/rename`) and the skills of the topic, with their
  description. Arrows to choose, Tab to complete, Enter to run.
- **Intelligence of a session.** The model menu of a session now also sets how much Claude thinks: Auto, Low,
  Medium, High, Extra high or Max (Claude Code's effort level). It is kept on the session and shown next to the model.
- **Team from a session.** Ask Claude "send Léa the summary above on Team" or "tell the Side project group the
  site is online": it runs `maxxing team send <name> "<message>"` (with `--file` for a file), and the message goes
  out in your name as if typed in Team. `maxxing team list` shows who you can write to. Nothing reads your chats.
- **Name someone with `@` in the composer.** Type `@` and pick one of your other sessions, an agent or a Team
  contact or group; then ask Claude: "summarize this and send it to @Shop opening", "ask @Lea if the site works
  for her". Claude writes to them (nothing goes out unless your message asks for it) and says what it sent. A
  session receives it as a message marked with the session that sent it. New command `maxxing sessions send
  <session> "<message>"` (and `sessions list`), usable from a script too.
- **Voice: choose the microphone.** Settings -> Voice has a **Microphone** line: pick the microphone that records
  on this device (headset, USB microphone, the built-in one) instead of the one the browser picks. The choice stays
  in this browser; if that microphone is unplugged, the default one records and the choice comes back with it.

- **The same sessions on your computer and your phone.** The sessions open on the computer are the tabs of the
  phone (tabs view on), and the other way round: open one on either, it appears on the other; close it anywhere, it
  closes everywhere. Each device keeps its own layout (columns or tabs, widths, the session in front). The first
  time, the phone takes the computer's sessions and keeps only the one on its screen. A session opened from another
  device no longer takes the keyboard from the one you are typing in.
- **Search: sessions first.** Search (Ctrl/⌘+K, the search icon on a phone) opens on your last sessions, and what
  you type finds sessions by their title first, at once, before pages, settings and commands.
- **Phone: a simpler sessions drawer.** All / Running / Unread sit on one line, full width; the view options and
  the New session button moved up beside the title.
- **Team: a new message pops up as a message.** Instead of a notice with an Open button, a message of a chat that is
  not on screen shows who wrote and what they wrote, with a box to answer on the spot; tapping it opens the chat.
  Chats that write at the same time share one popup; it leaves after a few seconds, never while you are writing.
- **Phone: Team opens on the chats.** The page is the list of chats itself (no more "Choose a chat" screen with a
  button that slid the list in); a chat has a back arrow to the list, and the phone's back gesture returns to it too.

Fixed:
- **Sessions: `maxxing sessions send` never writes into an agent's conversation** (an agent is reached with
  `maxxing agents send`, with its own guards), a Team name goes into Claude's prompt as plain text, and your own
  words merged with a message from another session are no longer introduced as that session's.
- **Phone: closing a tab no longer sweeps the tabs sideways.** In tabs view, closing or changing a tab restarted
  the row of tabs from its start and slid it across the screen.
- **Narrow phones (320-360 px)**: option groups too wide for the screen (theme, priority, Telegram) go on a second
  line instead of being cut; Settings -> Claude, MCP and System no longer spill out of their cards; a table in the
  docs or in an answer keeps readable columns and scrolls sideways; a page title with no room left is hidden
  rather than cut to two letters; Keyboard shortcuts is no longer offered in the search of a phone.
- **Sessions: a message no longer shows twice.** On a slow connection, the message you just sent could appear a
  second time under Claude's first steps, greyed with "Sending…", until the turn ended. It was sent only once.
- **Agents: a message you send is on screen.** When you had scrolled up in an agent's conversation (a long answer
  read from its start, on a phone above all), the message you sent stayed below the screen, as if it had not gone:
  the conversation now goes back to the bottom when you send.
- **Team: a message shows the moment you send it.** It waited for the server's answer and for the chat to be read
  again (slow on a phone connection); it is now in the chat at once, and goes back to the box if the send fails.

Security:
- **Agents: the ready-made jobs that read the web start Protected.** Sales of the day, Orders to handle, Watch, Blog
  writer and Site monitor (`maxxing agents create --template`) fetch pages without asking; a page can carry orders,
  as a webhook or a mail does. They now start in their sandbox, like the webhook and mail templates: their commands
  reach only their sites and no secret. Give Site monitor the host names it checks (its page -> Protection). Agents
  already made from these templates are not changed: switch them to **Protected** on their page.
- **Updated dependencies with known advisories**: certifi 2026.10.23 (a distrusted root certificate removed),
  filelock 4.2.10 (voice transcription), zod 4.6.7 (in the Remotion tools; they are reinstalled at the next update).

## 2.0.0-alpha.142 - 2026-11-12

Fixed:
- **Agents: the cost of a run cut short is counted once.** A run stopped by its time limit is counted from its log,
  and the next answer in the same conversation no longer counts it a second time; a run that ended abruptly (out of
  memory, a crash) no longer makes the next answer count 0 $.

## 2.0.0-alpha.141 - 2026-11-12

New:
- **Right click everywhere**: a right click (a long press on a phone) on a row or a card opens its menu where you
  clicked - settings lists, crons, notifications, mail, tasks, Team, an agent's triggers, a session's header. The
  browser's menu stays on selected text, fields and links.
- **Agents: edit and delete from the agent's menu.** Right click on an agent of the list or a desk of the Office, or
  the new **...** on its page and in the Office conversation panel: Edit role, Name and look (the character at its
  desk) and Delete (same confirmation as in its settings).
- **Sessions: Add now** on waiting messages sends them into the running task without interrupting it: Claude reads
  them at its next step instead of after the whole task (Steer still interrupts the current step).
- **Phone: search in one tap** - a magnifier in the top bar and a search field atop the left drawers.

Changed:
- **Sidebar**: a click on the open page's entry opens its list in the second sidebar and keeps it open; a page opened
  by a click shows its list at once.
- **Agents: a run stopped by its timeout counts in the daily budget** (its cost is estimated from its log; it used to
  count 0 $). A cron job's timeout no longer goes past the agent's own limit, runs are told to do one pass and never
  wait inside a run, and a group member's session is renewed after a long pause.

Fixed:
- **Phone**: the crons list fits the screen, trash rows keep their names, the notifications header keeps its title.
- **Bugs reported in #75** (each one proven by a failing test, thanks to its reporter):
  - **Telegram**: long replies full of emoji are split by the length Telegram counts (an emoji counts 2), so they are
    no longer refused for being over 4096.
  - **E-mail**: an HTML-only draft reopens with its text; the size shown for a quoted-printable attachment is no
    longer one byte too large per wrapped line.
  - **Infra**: installing PostgreSQL no longer reports success when the service did not start; a relative DNS name
    that only ends with the zone's text is shown under the zone; nginx regex locations that only serve files are no
    longer listed as paths of a site (a regex location that proxies still is).
  - **MCP**: a topic's own MCP server wins over a user server of the same name, as in Claude Code.
  - **Team**: an address with an IPv6 host keeps its brackets.
  - **Settings, Git page, Dashboard, uploads**: a files root or repository path with an unknown `~user`, a
    hand-edited dashboard layout of the wrong shape or an infinite upload limit give a clean answer or the default
    instead of a server error.
  - **Shopify card**: the time of the latest orders uses the configured timezone.
  - **CLI**: `maxxing pdf` on a page that never loads ends with "PDF failed"; `maxxing agents on|off|silent|loud` on
    a broken agent prints the error (exit code 2); `agents create --role … --mail` also allows the `maxxing mail`
    tool.
  - **Import**: `.claude/agents/` and `.claude/commands/` of a zip are never imported (they are Claude Code
    sub-agents and commands, not notes).
  - **Agents**: a sandboxed agent can no longer create its topic's `.mcp.json` with Write/Edit.
- **Office, Space view**: a right click (a long press on a phone) on a desk opens the agent's menu - Silent,
  Switched on, Run now, Properties - as in the list and the Grid view.
- **Memory backup**: a password noted by the name of its key ("password: SHOP_DB_PASS") no longer stops the
  nightly backup as a leaked secret.
- **Restoring a deleted scheduled job on a full disk no longer leaves it in the crontab.** If the job cannot be saved,
  the crontab goes back to what it was, as it already did when you create, change or delete a job.
- **Odd requests get a clean answer instead of a server error**: a trash item whose name is longer than a file name
  can be, "mark as read" for a notification source with a broken character, or a repository path on the
  Git page with a folder name longer than a file name can be.
- **Slow connection: the interface no longer loads twice after an update.** Opening or reloading Harness Maxxing
  after an update loaded the new version, then reloaded the page by itself a few seconds later (up to 20 s on a
  phone network), once its offline copy was ready. The page you just loaded is kept; a tab left open over an update
  still switches to the new version by itself.
- **Sessions: the dashed drop zone no longer stays on a session.** Dragging a session over the top or the bottom
  of another one shows where it would be stacked; when the drag was cancelled there (Escape, or a drop that did not
  happen), the dashed frame stayed over the conversation until the next drag.
- **Screen readers in French**: the close button of every window and side panel, the handles between session
  columns and the masks of the presentation mode are read in your language, no longer always in English.
- **Translations**: the "network error" message is now in your language, and the "Today" / "Yesterday" headings of
  the feed and two Settings rows (Team bubbles, Team messages) no longer show blank for a moment while their texts load.
- **`maxxing init`** refuses an unknown time zone or a malformed public URL instead of saving it.
- **CLI output**: `maxxing proxy status` shows the port in its hint when the address is on no interface;
  `maxxing deps check --json` and `maxxing import --json` print JSON, not a text line, when osv.dev is
  unreachable or the zip is missing or refused; a negative `--page` of `maxxing mail list` lists the first page.
- **CLI errors instead of tracebacks**: `maxxing deps verify|update` with an unknown name (`update` said nothing),
  `cron run --if-due` on a job with a broken schedule, `cron list` with a damaged run history, `pdf` into a folder that
  cannot be created and a failed `voice download` now print an error (on stderr) instead of a traceback;
  `cron run --detach` runs the job here when systemd refuses to start it.
- **Confirmations in Mail and Team use the app's own dialog**, in the app's theme, instead of the browser's. The
  session tab arrows no longer blur what is behind them.
- **A hand-edited setting of the wrong type no longer breaks the Settings, Extensions, Dashboard, Files, Git or Backup
  page**: the wrong value is ignored instead of a server error.
- **Renaming a project or topic to a name that is refused no longer saves the other changes sent with it** (its
  emoji, permission mode or allowed tools).
- **An invalid character no longer breaks saving.** A dashboard layout, a project emoji, the backup patterns or the
  public address holding an invalid character (such as half of an emoji) now gets a clear error, or is ignored in a
  dashboard layout, instead of a server error.
- **A new file name with a null byte no longer causes a server error.** Creating or moving a file or folder to such a
  name is refused with a clear message.

## 2.0.0-alpha.140 - 2026-11-11

Security:
- **Agents: an answer to outside text stays out of your conversation.** A run started by a webhook, a
  notification or another agent asks before any risky action. Its answer was then given as context to the next
  session of the agent, which asked nothing: what the outside text said could come back there. A new conversation
  with the agent no longer gets such an answer (it is still in the agent's page), and a run started by a script
  that gets it asks first too, unless the agent trusts outside events.

New:
- **Extensions in the sidebar while a page is not pinned**: an **Extensions** entry ends the list of pages (a tile of
  the ⊞ menu on a phone) as long as an extension page is not pinned: one click to the pages that are not in the
  sidebar. With every page pinned, or no extension, the sidebar stays as it is.

Fixed:
- **The Extensions page can be opened again**: Settings -> Pages -> **All pages**, or **Extensions** in the search
  (Ctrl K), lists every extension page, pinned or not; the guide said it was in the sidebar, which now shows only the
  pinned ones.
- **Tasks on a phone**: on a 393-412 px screen the view switch no longer pushes the menu button (⊞) off the screen: it
  sits under the header below 480 px. **Show more** in the notifications is easier to tap.
- **Forgetting the Telegram bot also forgets a message that was waiting for its topic.** Before, the "Where should
  this session go?" question and your message came back when you linked a bot again.
- **A skill whose description is written as a `|-` or `|+` block no longer starts with a stray dash or plus sign.**
  The Skills list now shows the text of these blocks as written.
- **A hand-edited agent file with a wrongly typed value no longer makes the agent fail to load.** A `triggers` that is
  not a list, or an avatar value that is not text, is ignored like any other invalid value.

- **Agents, after the 2.0.0-alpha.139 review**: a message you send while the agent works waits for its turn instead
  of being refused; **Run now** starts the agent's routine, not a message of the conversation; a Free agent that
  starts reading outside text (mail, webhook, feed) goes into its sandbox; a safety change you allow applies exactly
  what its card showed; a sandboxed agent never rewrites its topic settings; a very long answer is no longer lost;
  the agent's page keeps its place when older messages load and no longer reloads on every other session's turn;
  silent agents still answer you on Telegram; the settings show the model of the conversation; French texts say
  « vous ».
- **Folded sidebar on a low window**: every page stays reachable (compact rows, a fade where rows are hidden).
- **Agents**: a rule with an invalid character or a limit too big for a number is refused cleanly instead of an
  error.
- **Sessions**: a message sent after changing Plan mode, the model or the permissions starts a new process, so the
  change applies.
- **Phone**: typing a message, the first tap on Send is no longer lost.
- **Tasks** beside a wide second sidebar: the view switch leaves the header so **New task** stays on screen.
- **Agent settings**: a long domain or folder stays inside the sheet.
- **Infra**: a broken probe entry marks only its own server down.
- **Claude models**: a preview or variant name is no longer taken for a newer model.

## 2.0.0-alpha.139 - 2026-11-10

New:
- **Talk to an agent like in a chat**: your messages to an agent (its page, Telegram) now go on in one conversation
  instead of starting a new session each time. It remembers what you said and what it already did, answers faster
  and costs less; a message typed while it works waits for its turn. **New conversation** (under the box, or `/new`
  on Telegram) starts a fresh one, and so do 6 hours without a message (adjustable). Its schedules, webhooks,
  e-mails and other agents still start sessions of their own. Every agent works this way, existing ones too.
  Its page is now **one flow**, like a chat: your messages on the right, its answers on the left with its avatar,
  live while it works, with every command and file it used and what it changed of itself (its memory, its role, its
  settings) in green. What its schedules, webhooks, e-mails and other agents started shows in the same flow: what
  started each run, then its answer with its steps folded in one line (**Reply** goes on with that run). Your own
  messages no longer count in its runs per hour. Ask it to do its routine now and it starts a run of its own instead
  of doing the work in the conversation. Scroll up to load older messages.
- **Talk to an agent from the Office**: a click on its desk opens its conversation next to the Office (a sheet on a
  phone) instead of leaving it; its page is one click away. Office views made by an extension can open it too.
- **A new agent sets itself up**: **New agent** asks only for a name and a place, then opens its conversation. Tell
  it its job in one go (a four-line brief: my job, when, results, never without me): it sets itself up in the same
  answer - role, name, schedule in your time zone, its freedoms decided with simple rules - and asks only what it
  cannot guess. The ready-made agents show as ideas that put their brief in the box, to fill in and send. Asking for
  an agent in any session follows the same brief and rules. "Edit with Claude" is gone: ask the agent itself.
- **New agents are free, like a session**: no sandbox by default, so they just work. One that reads text from
  outside (a mailbox, a webhook, the feed) is better **Protected**: its settings say so, and it proposes it itself.
  Existing agents keep their setting. A change that only makes an agent safer no longer waits for your OK.
- **Simpler agent settings**: four sections - Essentials, Protection (Free or Protected), E-mail (once it has a
  mailbox) and Advanced, folded and grouped; shorter texts. Its profile is lighter: one **Add a trigger** menu,
  **Protection and budget** in plain words, a schedule shows its time zone when it is not your browser's.
- **Fewer requests in an agent's conversation**: in its sandbox, the agent no longer asks before reading files,
  searching the web or opening a page of its sites. It still asks to leave its sandbox, to open another site and to
  change a safety setting.
- **Ask an agent to change itself**: in its conversation, an agent can now rewrite its own role, update its memory,
  add, change or remove its schedules and triggers, and change its other settings, when you ask. A change to what
  keeps it safe (sandbox, sites, keys, approvals, budget...) shows up as a card with the change written out:
  **Allow** applies it. A command that needs more than its sandbox asks you first instead of failing. Its runs
  (schedules, webhooks, e-mails) still never change it. The conversation can use another model than its runs
  (the model picker in its box).

Fixed:
- **Agents**: an agent's conversation changes that agent only, whatever the order of its options; a run that
  stops without an answer (stopped, server restarted) shows its error in the flow, never the answer before it.
- **New agent**: a name without a letter from a to z or a digit says why it cannot be used.
- **Extension pages** no longer reload several times while they open.

## 2.0.0-alpha.138 - 2026-11-10

New:
- **New Claude models show up by themselves**: once a day Harness Maxxing asks Anthropic which models exist and
  lists the newest Opus, Sonnet, Haiku and Fable everywhere you pick a model (Settings, topics, jobs, agents,
  Telegram `/model`), without waiting for an update. If your default model is the newest of its family, it follows
  the next one; a model you chose on a topic, a job or an agent never changes. Short titles, the connection test and
  Team summaries always use the newest Haiku or Sonnet.

## 2.0.0-alpha.137 - 2026-11-10

Fixed:
- **Team**: a chat docked in a bubble notifies you again when the bubbles are hidden; no chat card goes off screen
  with the list open on a narrow window; the member list of a big group scrolls; on a phone, Team no longer opens a
  chat by itself (and marks it read), and Summarize is an icon in the chat header. Odd messages from another server
  (bad dates, polls without two real options, deeply nested data) are refused or shown safely instead of breaking the
  page; sharing your profile writes Team's data once instead of once per member.
- **Sessions**: a message sent while only background tasks run (a dev server…) goes to Claude at once instead of
  leaving the session "running"; the buttons of the queue and quote cards are easier to tap; the sidebar previews
  stay inside a narrow window.
- **Trash and search**: a file whose name is not valid UTF-8 no longer breaks a deletion, the Trash page or the
  search index; restoring an agent whose topic is in the trash asks to restore the topic first; a restore cut
  half-way leaves nothing behind.
- **Tasks** beside both sidebars: the header turns to icons and the board scrolls instead of being cut.
- **Ctrl/⌘+K** keeps the other chips while you refine the text on one; **New agent** is back on every Agents page.
- **Feedback**: presentation mode turns back off if the page reloads during a capture.
- **MCP**: clicking Connect again no longer cancels a login being finished; logins for unknown servers are refused.
- **E-mail and domains**: SPF lookups counted right, MX priorities and DNS providers read correctly, mail checks
  bounded in time; closing the compose box during a send no longer holds back the next update.
- **Customized interface**: a build cut half-way is put back; edited sources are checked without busy loops.
- Logged error traces hide secrets; voice transcription keeps its old model until the new one is downloaded;
  dependency checks are bounded in size and time; small fixes for the import plan, onboarding on touch, Shopify
  cards, Telegram headings, emoji data caching, two-factor waits and long file names.

## 2.0.0-alpha.136 - 2026-11-10

Fixed:
- **Writing on a phone keeps the answer in sight.** While you type in a session's message box on a phone or a tablet,
  the box takes at most a third of the screen (its text scrolls inside) and the project line of that session steps
  aside; held sideways, its header steps aside too, so the box and its send button stay above the keyboard.
  Everything comes back when the keyboard closes.

## 2.0.0-alpha.135 - 2026-11-09

Changed:
- **Agent preview on hover** is now off by default: switch it on in **Settings -> Features**, under Agents (kept in
  this browser). Its card draws the agent's room only when the Office is in the Space view; in Classic it shows just
  what the agent does now, its last run and its next start.

## 2.0.0-alpha.134 - 2026-11-09

This version also brings 2.0.0-alpha.129 to 132 (below), released until now only to testers.

Added:
- **Second bar** (computer): Sessions, Agents, Team, Tasks, Infra, Files and E-mail show their list in a full-height
  bar right next to the sidebar. One button opens or closes it for every page; closed, rest the mouse on the page's
  entry in the sidebar to show it over the page. Drag its edge to change its width. A new browser starts with the sidebar
  unfolded.
- **Page lists on a phone or a tablet**: ☰ at the top left opens the list of the page you are on, the same as the
  second bar (your sessions on Sessions; in the installed app, a swipe from the left edge too). It replaces the
  chip rows of Tasks and Infra and the folders sheet and mailbox picker of E-mail; on a phone, Agents opens on the
  Office and Team on the first chat. Pages without a list have no ☰.
- **Search (Ctrl+K)**: chips above the results narrow them to one type (sessions, agents, tasks, files, memory,
  settings, docs, commands) with the number found for each; Tab goes from one to the next. All shows a few lines of
  each type and **See the N…** opens the rest.
- **Team bubbles** (computer): Team no longer opens in a panel on the right but in chat bubbles at the bottom
  right of every page, Messenger style: the Team bubble opens the list, a chat opens in a small window docked at
  the bottom (up to three side by side), **Reduce** turns it into a round bubble with its unread count, and a new
  message brings it up; **Open in Team** opens the chat on the Team page. The × of the Team bubble hides them all;
  Settings -> Features, under Team, turns them off (Team then opens its page, as before).
- The bottom of the sidebar shows your Claude plan usage in a ring next to the server's CPU, memory and disk; the
  logo builds itself while the interface starts.
- **E-mail**: drag the right edge of the message list to change its width (kept in this browser, double-click for
  the default).

Changed:
- **Lighter page headers**: the unread notifications count shows on **Home** in the sidebar (and on the Home tile
  of the ⊞ menu on a phone). Agents: **New group** and **New agent** at the top
  right of the Office. Tasks: **Filters** (with chips for the active filters) and **New task** (quick add, key `N`)
  at the top right. The search fields of the session tree, the agents list and Tasks are gone: Ctrl/⌘+K finds sessions,
  agents, groups and tasks.
- **Notifications page**: sources in its list (All, To handle, then each source with its unread count),
  notifications grouped by day in roomier rows folded to three lines (Show more), All / Unread and Mark all as read
  at the top right; the view is kept in the address. With the second bar closed, rest the mouse on Home for the list.
- Sessions tabs: the session you switch to slides in from its tab's side.
- The emoji picker finds emoji by their English name too, accents ignored; Ctrl/⌘+K finds settings by French words.
- Dependency alerts point to Settings -> Updates; drafts about Harness open in a topic that exists.

Fixed:
- Profile photos: uploads and removals no longer step on each other, Team keeps photos only of people still
  known, and photo changes reach group members.
- The customized interface stays served while its sources are edited, until a new build replaces it; an update
  never fails because of the interface build.
- Extension pages built with the kit are centred like the app's own pages.

## 2.0.0-alpha.133 - 2026-11-09

Added:
- **Ask me** permission mode (Settings -> Claude, a topic, a job): a session waits for your Allow / Deny before a
  tool that is not pre-allowed, in the session, the notifications and Telegram. **Always allow** adds a narrow rule
  to the topic (one exact command, one file, one domain, one MCP tool), listed and removable in the topic's
  Permissions. The old "Default" is now called **Strict (refuse)**.
- **Feedback with a screenshot**: **Capture a zone** in the Feedback window takes a picture of the part of the
  screen you select (or the whole screen). With **Hide my data** checked (the default), presentation mode is on
  while it is taken, so names, numbers and messages come out as dots. You see it before sending; it goes only with
  your message.

Changed:
- **Steer no longer stops background work**: sending a new message with Steer interrupts the current answer only;
  background commands and sub-agents keep running.
- **Agents and groups**: the message box works like a session's (paste as a file, drafts kept on reload,
  dictation, keyboard shortcuts, quotes) and answers are drawn like session answers (file links open the viewer,
  pictures and videos, Copy menu). Previews and links only open files of the agent's own folders.

Fixed:
- Linking another Telegram chat asks for the password while two-step sign-in is on.
- Robustness fixes found by the Radar audit (Always allow rules, unusual file names, Settings links).

## 2.0.0-alpha.132 - 2026-11-08

Changed:
- **Settings in six blocks**: General (General, **Appearance**, Profile, Security, Features), Claude (Claude, Memory,
  **Skills**, MCP, Keys, Usage), Automate (Crons, Notifications, Telegram, Voice), Extensions (**Widgets**, **Pages**),
  Workspace (**Templates**, **Import**, Backup, Trash) and Server (System, **Updates**, About). Cards were retitled and
  merged so each setting has one place. Old links (Stats, License, Support, Docs, Starter pack, Projects,
  Extensions) open the new section.
- **Appearance** groups colours, layout and fonts. **Features** lists every page of the sidebar in its order:
  Dashboard, Sessions and Files are always there, the session options sit under Sessions.
- **Updates** has its own section (version, Update button, history). **About** shows the version, the links to the
  docs, GitHub and the community, the Enterprise license and the donations, with the switch that hides the Donate
  buttons.
- **Skills**: Settings -> Skills lists every skill Claude can use (shipped, yours, the workspace's, a project's or a
  topic's), to open, change with Claude or share.
- A link to the community at the bottom of Widgets, Pages and Skills.
- New installs start with the Agents page on and the plan usage shown; existing installs keep what they had. The
  first run has a step for the optional pages, and Git is offered when a GitHub key is added.
- `maxxing status` shows which optional pages are on (line **Pages**).
- The workspace instructions tell Claude to point to a setting first, to use a page Harness already has (and say
  how to switch it on) rather than build a substitute, and how to stay safe with shared extensions, skills and data.

Added:
- **Profile photo**: a picture (JPEG, PNG or WebP) or an emoji, picked in Settings -> Profile. It stays on your
  server and your Team contacts see it next to your messages.
- **Customize the interface itself**: Claude can now change the web interface's sources on your server. `maxxing
  custom build` builds it (served at once, no restart) and every update rebuilds it after replaying your
  customizations. If a new version no longer builds with them, the update still goes through on the standard
  interface and tells you, and the preview before an update says so first. Interface edits that older updates set
  aside are listed by `maxxing custom`: Claude can put them back properly.

Fixed:
- Settings paths named in the docs, the guided tour, the update and web server messages and the agent templates.

## 2.0.0-alpha.131 - 2026-11-08

Changed:
- **Automatic compaction at 300k tokens by default** (was 400k): measured over a week on a real server, the context
  re-read per call dropped by 12 % (about 10 % of the cost of re-reads) with no sign of lost context after a
  compaction. A value you set yourself in Settings -> Claude is kept.

Fixed:
- Security and robustness fixes found by the Radar audit: sign-in attempts, Telegram unlink with two-step sign-in,
  agent sandbox settings, e-mail agent messages, Infra, Crons, Import, Extensions and Feed (see the commits).
- Touch zoom, Infra on phones and the health popover.

## 2.0.0-alpha.130 - 2026-11-07

Changed:
- **Crons moved into Settings**: **Settings -> Crons** (same page, same jobs). Old links to the Crons page, in
  notifications, Telegram reports or bookmarks, still open it.
- **Your sidebar, your order**: drag the pages of the sidebar to reorder them (Settings stays at the bottom). The
  Extensions entry folds and unfolds your pinned pages, which you can drag among themselves too. Phones and tablets
  follow the same order in the ⊞ menu.
- **A cleaner bottom of the sidebar**: Feedback and Settings are rows like the pages; below them, the server status
  (click it for the issues, or "Nothing to report"), CPU / RAM / disk (opens Settings -> System), your Claude plan
  (opens Settings -> Stats), then presentation mode, the theme, the docs, the keyboard shortcuts and General
  settings. The button that folds the sidebar sits next to the logo.
- **The ⊞ menu on phones** is laid out the same way, with Install app next to the icons. The guided tour and the
  tutorial are in **Settings -> General**, Sign out in **Settings -> Security**.

## 2.0.0-alpha.129 - 2026-11-07

Changed:
- **Tasks is optional**: switch it on or off in **Settings -> Features -> Tasks**. It stays on if you already
  have it; a new install starts without it. Off hides the Tasks entry of the sidebar and the dashboard widget, and
  deletes nothing: your tasks are still there, and Claude can still read and change them.

## 2.0.0-alpha.128 - 2026-11-07

New:
- **Scheduled jobs catch up**: a daily or weekly job missed while the server was off runs once when it is back (only
  the most recent missed run of the last 24 hours). On by default; switch it off per job (**Catch up a missed run**).
- **Automatic retries**: a Claude job stopped by a temporary error (Claude overloaded, network, usage limit) tries
  again by itself, at most 3 times; after a usage limit it waits for the limit to reset. A shell job can be retried
  too (**Retries after a failure**). Telegram only gets the final outcome.
- **One-time jobs**: pick **Once** and a date in the editor; the job runs at that minute, then turns itself off (or
  deletes itself).
- **Nothing to report**: a job that reports every run may answer `[SILENT]` when nothing changed: no Telegram
  message, the run shows "Nothing to report".
- **Pinch to zoom** on phones and tablets: images, diagrams and text in the file viewer.

## 2.0.0-alpha.127 - 2026-11-07

New:
- **Community library**: extensions, widgets and skills made by other Harness Maxxing users, on
  [harness-maxxing.com/community](https://harness-maxxing.com/community). Install one by asking Claude; publish yours
  with a form, or let Claude do it with an API key (Page extensions, section 5).

Fixes:
- **Agents, safer sandbox**: an agent no longer sees the rest of your home folder nor the server's own secrets
  (SSH host keys, certificates, web server, databases, logs). Runs started from outside (a webhook, a notification,
  another agent) ask before every tool, even the ones you allowed without asking. Importing an agent file tells you
  which tools it would run without asking.
- **E-mail**: an agent's long message can only be sent once you have read it in full; changing a mailbox's server
  or user name asks for its password again.
- **Notifications**: a webhook can no longer take the name of a source Harness posts to itself.

## 2.0.0-alpha.126 - 2026-11-07

Everything tested since 2.0.0-alpha.113 arrives for everyone. Agents and E-mail are off until you switch them on
(Settings -> Features). The details are in the entries 2.0.0-alpha.113 to 2.0.0-alpha.122 (Settings -> Updates).

New:
- **Agents**: lasting helpers that work by themselves inside a topic (a blog writer, an order watcher, a support
  helper), started by a schedule, a webhook, a notification, Telegram or another agent, with a daily budget. They
  ask before risky actions (Allow / Deny on the page, in the Notifications or on Telegram), run in a sandbox, see
  only the keys you give them, and take files you attach. **Agent groups** put 2 to 6 of them in one conversation.
- **E-mail**: your mailboxes next to your sessions (any IMAP / SMTP provider), and a mailbox for an agent with only
  the rights it needs; what it sends waits for your OK by default. **Infra -> E-mail** shows where each address goes.
- **Notifications you can act on**: an agent's request, a failed run or a server problem lands there with its buttons.
- **Telegram modes**: Simple (one chat; reply to a message to continue its session), one thread per session, or
  threads with the web conversations. Your install keeps its current layout.
- **Secret files** in Settings -> Keys: a keystore, a service-account JSON or a certificate, never in the backup.
- **A clearer Infra page**, grouped by type and by place (see 2.0.0-alpha.125).

Fixes:
- **Docs**: the help index lists the Telegram modes, secret files, the Infra e-mail tab and e-mail for agents; a
  broken link of the Telegram page.

## 2.0.0-alpha.125 - 2026-11-07

New:
- **A clearer Infra page.** A bar on the left lists what you host (Sites, Databases, Buckets, Domains, E-mail) with
  their counts and what is down, then your servers and services. Each type is grouped by place: your servers first,
  then what is hosted elsewhere (Cloudflare, Vercel...), with a bar showing how it is spread and a chip per place.
  The overview gets a table of every type by place, and a domain now shows where it points. Presentation mode
  blurs the names, addresses and notes of the page.

## 2.0.0-alpha.124 - 2026-11-07

Fixes:
- **Updates**: an automatic and a manual update can no longer run at the same time, and an update that fails before
  touching the code no longer leaves a half-done mark behind.
- **PC browser**: pairing codes give one token each, parallel downloads and action logs no longer clash, and a dead
  browser process is replaced cleanly.
- **Backup**: a run no longer stops halfway on a stale git lock, a file it cannot write or a non-UTF-8 name; restore
  skips files over 5 MB.
- **Videos and thumbnails**: an unreadable file is no longer retried on every view.
- **Voice**: the Whisper model is installed at the pinned revision, and odd API keys or language codes give a clear
  error.
- **Installer and uninstall**: correct free-port search, and uninstall keeps your own cron lines.
- **Usage gauge**, **licence**, **MCP**, **Telegram settings**, **session history** and **long names on phones**:
  small fixes.
- **Extensions**: dropdown options follow the dark theme; the guide links a skill instead of copying it.

## 2.0.0-alpha.123 - 2026-11-06

Fixes:
- **Sessions**: a message sent while Harness Maxxing first writes a summary stays shown after a reload or in another
  window, instead of disappearing until its turn.
- **Installer**: `bash ./install.sh` from a downloaded copy installs that copy again.
- **Files**: the code editor keeps Windows (CRLF) line breaks, and a CSV preview shows at most 200 columns.
- **Touch screens**: larger tabs, CSV sort headers and command palette Cancel button.
- **Behind a proxy in Docker**, **MCP sign-in**, **Claude settings**, **Git blocks** and **chat formatting**: small
  fixes.
- **Docs**: how to share an extension with the community, and the risk of installing one.
## 2.0.0-alpha.122 - 2026-11-06

New:
- **Keys can now be files.** Keep a keystore, a service-account JSON or a certificate in the new Files section of
  Settings -> Keys, or with `maxxing keys put-file`, and expose its path to your sessions and jobs as an environment
  variable. Files stay on the server, never in the backup, and are never shown or downloadable in the browser.

## 2.0.0-alpha.121 - 2026-11-06

New:
- **Files for your agents and groups**: attach files to a message to an agent or to an agent group (paperclip, paste
  or drop, up to 10), as in a session: a photo, a PDF, a brief. The agent reads them; in a group, the members who
  answer get them. A message can be only files.
- **Agents in the search**: Ctrl/⌘+K opens any agent or agent group by its name, and finds what was said in the
  groups' conversations.

## 2.0.0-alpha.120 - 2026-11-05

New:
- **E-mail** (Settings -> Features, off by default): your mailboxes next to your sessions, from any provider with
  IMAP and SMTP (Gmail with an app password, OVH, o2switch, Purelymail...). Read, sort, search, flag, archive, move;
  write, reply, reply all and forward with attachments and your signature; drafts are kept in the mailbox. Messages
  leave through your mailbox's own server, at most 20 recipients a message and 100 a day: it is a mailbox, not a
  newsletter tool. In a session, Claude sorts your mail and prepares replies as drafts for you to send
  (`maxxing mail`).
- **E-mail for your agents**: give an agent one of your mailboxes, with only the rights it needs (read, write
  drafts, file, mark, send) and, if you like, only the mail of some senders, checked by your provider so a forged
  sender stays out. By default every message it wants to send waits for your OK in Notifications (or only the ones to
  new recipients, or none). It can start on each new mail; it never marks your mail read, and the page shows what it
  did ("seen by Mail sorter · filed in Invoices"). Ready-made agents: Mail sorter, Mail replies, Invoices. Mailboxes
  are checked every 10 minutes (or 5, 30, 60), Refresh checks now, and **All mailboxes** shows them together.
- **Infra -> E-mail**: where each of your addresses goes (Cloudflare Email Routing forwards, Hostinger e-mail plans),
  whether it ends in the E-mail page, and the DNS health of your mail domains (MX, SPF, DKIM, DMARC) with what to fix.
  It only reads.

## 2.0.0-alpha.119 - 2026-11-05

New:
- **Agent groups**: put 2 to 6 agents of a project in one conversation. You write; they answer in turn, read each
  other and hand work over with `@name` (a writer drafts, a reviewer checks, a publisher puts it online), each `@name`
  shown with the member's face. Name who answers (`@writer`, `@all`, or nobody: the lead), pause a member with
  `stop @name`, stop everything with one button. Each member keeps its own memory, budget and sandbox, and the group
  has a shared folder where all of them can write. Limits stop agents from talking in circles. On the Agents page, next to New agent. [Show me](#show:agent-groups)

## 2.0.0-alpha.118 - 2026-11-05

Fixes:
- **Behind a proxy in Docker**: the address opened by `maxxing proxy on` is harder to misuse: a connection must send
  its request within 10 s and at most 512 are open at once, only private addresses and real domain names are
  accepted, and `maxxing proxy on --new-secret` replaces the secret header. The installer uses Docker's real bridge
  address, no longer stops when Docker has no default bridge, and closes the address when you leave domain access.

## 2.0.0-alpha.117 - 2026-11-05

New:
- **Behind a proxy in Docker**: Harness Maxxing can run on the same server as Dokploy, Coolify or any Traefik in
  Docker, with its domain served by that Traefik. `maxxing proxy on` opens a second private address for it, guarded
  by a secret header, and writes the Traefik block to copy; the installer does it by itself when Docker holds ports
  80/443. Nothing changes on other servers.

Fixes:
- **Scheduled jobs**, **Files** and **Sessions**: small fixes.

## 2.0.0-alpha.116 - 2026-11-04

Changes:
- **Telegram: one chat to follow.** The new **Simple** mode (the default of new installations) keeps everything in one
  chat: write a message, choose its topic (or **↩ Continue** the last session), and the answer comes as a reply to
  your message; reply to any message of a session to continue it. The alerts land there too, with their buttons: the
  notifications you can act on (an agent's request with Allow / Deny, a failed run, the server's problems), sign-ins
  and failed jobs. Agents with the Telegram option keep their own thread. One thread per session (as before) and threads with the web
  conversations copied are the two other modes, in Settings -> Telegram -> Mode; an installation that already has
  threads keeps them, and choosing Simple deletes them from Telegram (the sessions stay).
- **Telegram: the bell of a session rings when you worked in the web UI**, also for a session started on the phone;
  replying to it continues the session.
- Telegram fixes: a reply to an agent's message in the main chat goes to the agent; an approval message is still
  updated after a restart; a voice note for an agent no longer holds up the other messages; *Ask Harness* answers at
  once.

## 2.0.0-alpha.115 - 2026-11-04

Changes:
- **Notifications you can act on.** What needs you now lands in the Notifications with its buttons: an agent waiting
  for your OK (Allow / Deny in one click), a failed run, an agent at its daily budget or its runs per hour. Once
  handled, the notification says how it ended. New **To handle** filter, and a red badge on the agent in the Agents list.
- **Server problems in the Notifications** (disk, services, Claude sign-in, backup), with **Seen**. On for new
  installs; for yours: Settings -> Notifications -> *Server problems in the notifications*.

## 2.0.0-alpha.114 - 2026-11-04

Changes:
- **Agents: answer a request where you see it.** When an agent waits for your OK, Allow and Deny are on the request
  in its thread, and a yellow "!" over its desk in the Office opens it in a window; the thread then says how it ended.

## 2.0.0-alpha.113 - 2026-11-04

Changes:
- **Agents: lasting helpers that work by themselves inside a topic.** A blog writer in `acme / blog`, an order
  handler in `acme / shop`, a feedback analyst: each agent has its role (what it does, how, what it must never do),
  its own memory and a little pixel character. It starts by hand, on a schedule, when a webhook arrives (Stripe,
  Shopify, GitHub or any tool), on a notification, from its own Telegram thread, or when another agent hands it work,
  and every start is a new session. Its page is a conversation: its results one after the other, **Reply** goes on
  with that result's session, **Continue in Sessions** takes a run over by hand. To create one, say in a sentence
  what it should do and when, and Claude prepares it with you, or start from a ready-made agent (customer support,
  sales of the day, orders, watch, pull request review, blog writer, site monitor, feedback). Safe by default: a daily
  budget (2 USD) that also stops a run midway, a number of runs per hour, text from outside treated as data and never
  as orders, runs started from outside that ask before acting, only the keys you give it, and for new agents
  Claude Code's sandbox (its commands write only in its folder and reach only the sites you list; on a server
  installed before this version, the agent's page tells you if `maxxing agents sandbox-setup` is needed). Approval
  requests can be answered from Telegram with Allow / Deny. An agent never changes its own role, settings or
  triggers: you do, from its page or with **Edit with Claude**, a session that applies what you ask. Agents also read and write Claude Code agent files, and a
  topic's agents show under it in the Sessions list. The Agents page lists them by project with a state filter, and its
  **Office** has two views: Classic (cards) and Space (a pixel office on a space station, one bay per project, a desk per agent), plus your own: **Create my custom view** asks Claude to build one; drag projects and agents to order them, and pick each project's color. **Off by default**: turn it on in Settings -> Features -> Agents.
  [Show me](#show:agents)

## 2.0.0-alpha.112 - 2026-11-04

Fixes:
- **Downloads**: the Download button starts the download at once, with the browser's progress, for every file.
  A picture used to be read whole first, with nothing on screen (up to a minute on a home connection). In the
  iPhone app, a file that takes more than a moment opens in the app at once instead of waiting for the share sheet.
- **Settings**, **Infra**, **sign-in** and `maxxing video new`: small fixes.

## 2.0.0-alpha.111 - 2026-11-04

Fixes:
- **Sessions**: a picture or a video that lands after its message (a render still running, a job that writes it
  after the answer) now shows up by itself, with no reload. A thumbnail that fails to load is tried again, and the
  viewer shows a file it could not find once the file is there.
- **Telegram**: inline code no longer leaks into link addresses, and odd code block languages stay short.
- **Files**: a copy of `backup.tar.gz` is named `backup (copy).tar.gz`; the sort buttons of a CSV table are easier
  to tap.
- Smaller fixes for uploads, downloads, tasks, Infra databases, session titles and Claude Code updates.

## 2.0.0-alpha.110 - 2026-11-04

Security:
- **Sign-in**: wrong passwords sent from many addresses no longer keep you out; a browser or address that signed in
  recently skips the wait.
- **Two-step sign-in**: turning it off from the web asks for your password, and turning it off or unlinking Telegram
  sends a notice in Telegram and the feed.
- **Answers**: a picture from another website in an answer loads only when you click it, and `//host` links open in
  a new tab.
- **Team**: someone holding an invitation can no longer post as a member of your groups.
- **Webhooks**: a captured signed webhook sent again no longer posts again.
- Thumbnails, path sites, the nightly database backup and page previews closed small holes.

Fixes:
- **Updates**: going back to the previous version keeps the customizations saved since; switching branch no longer
  fails on a customization the branch already has, nor brings back one you dropped; an update cut off midway is
  finished by the next one.
- **Scheduled jobs**: renaming a topic or project moves its jobs with it; daylight saving days run each job once
  and the right times show; clearer schedule texts; a run is no longer skipped as "already running".
- **Telegram**: "Ask Harness" answers in the new thread, an answer survives a server restart, an album with a file
  that cannot be saved still sends the others, and the last English-only bot replies follow your language.
- **Sessions**: two messages sent fast in a new session no longer make two sessions, a reload during the first send
  opens the session, a refused send keeps its attachments, two tabs no longer erase each other's draft, and leaving
  Maxxing mode keeps the session on screen.
- **Tasks**: edits Claude makes while the page saves are kept, hand-written values survive, an impossible due date no
  longer breaks the page, and cards land where they are dropped.
- **Keys**: Add key no longer replaces a key of the same name, and a pasted private key keeps its line breaks.
- **Files**: dragging a selected item moves the whole selection; dropped empty files are uploaded.
- **Search**: a session whose title matches no longer hides the others.
- **Settings**: saving a setting no longer freezes the other defaults, so future default changes reach you.
- Backup saves the files of a git worktree inside an extension or skill; import keeps two same-named projects apart;
  trash restores files named project-… as files.

Faster:
- Long sessions and pages over a sub-agent's work open faster; huge files written by Claude no longer go whole to
  the browser.
- Image previews and uploads no longer slow the server down; big Git repositories and huge commits open at once.
- Short searches, an idle server, the dashboard's slow cards, long threads and big task lists all do less work.

## 2.0.0-alpha.109 - 2026-11-04

Changed (dashboard):
- **Today's schedule** draws a job's runs as round dots only when they stay well apart. A job that runs more often
  (every 30 or 15 minutes) gets thin bars, one per run at its exact time, instead of dots that touch or a band that
  did not match the real times. A job that runs about every minute gets a band: done up to now, planned after.

## 2.0.0-alpha.108 - 2026-11-03

This version brings to every install the Team and session list changes of 2.0.0-alpha.103 and 2.0.0-alpha.104
(details below, under those versions).

New (Team, Settings -> Features -> Team):
- **Friends**, with who is online, pending requests and **Add a friend**; private chats and groups.
- **Reply, edit, delete** your messages, "Seen" and "writing…", notifications and **Mute**.
- **Send to a friend from a session**: right click (a long press on a phone) on a message, **Send to**.

Changed (Sessions):
- **One header for the session list**, the same on a computer and on a phone: filter, **All / Running / Unread**
  chips, and every display choice in one **Display** menu (the bottom bar is gone).
- Project and topic badges under the session title, and a resizable sidebar.

Fixes:
- Team: a long session title no longer pushes Sent off screen, larger buttons on touch screens, and a member can no
  longer hide another's message.
- Session list: filtering many sessions is faster again.

Faster:
- Team: opening a chat and sending a message do less work.

The other people need this version too to see your edits, "Seen", "writing…" and your presence.

## 2.0.0-alpha.107 - 2026-11-03

New:
- Sessions: a session can take half the screen, and up to three sessions can be stacked in a column. With four
  sessions or more, the layout picker offers half-screen and grid layouts.
- Sessions: a column can be widened up to 2000 px and its text widens with it. A short stacked session gets a slim
  one-line header.
- Sessions: nothing you type is lost on a reload. The text, the attached files and a message cut while being sent
  come back in the box. An automatic update waits until a send or an upload has finished.

Changed:
- Sessions: two stacked sessions each keep their message box. Only a stack of three folds them.
- Sessions: the strip stays where you scroll it, with no snapping to a column.

Fixes:
- Crons: an unreadable jobs.json is never overwritten and the schedule is kept.
- Tasks: a damaged tasks.json (odd numbers, odd characters, ids used twice, too deep) is repaired or reported
  instead of breaking the page.
- Keys: odd key names or values are refused cleanly, and long names wrap.
- Import: an encrypted or damaged zip gives a clear error, two imports at once never crash, and big archives are
  scanned once.
- Infra: two servers added at once with the same name both stay, and a bad port in infra.json no longer breaks the
  page.
- Dashboard: one broken card no longer breaks the others.
- Idle compaction: a malformed setting no longer makes the turn fail.
- Larger touch targets in Tasks and Import, and the Infra title stays visible on phones.

Faster:
- Sessions: fewer re-renders with many sessions open.

## 2.0.0-alpha.106 - 2026-10-31

Fixes:
- A malformed smart resume setting turns smart resume off instead of making every turn fail.
- MCP servers per session: a broken or very deep Claude Code config, or an odd character in a server name, no longer
  stops the turn; the list of servers left out is capped so it never bloats the prompt.

Faster:
- MCP servers per session read Claude Code's config once until it changes.

## 2.0.0-alpha.105 - 2026-10-31

New:
- **Smart resume.** When you come back to a big session after its cache expired (100k tokens of context by default,
  or 200k after a 5-minute pause), Claude first summarizes it for the message you just sent, keeping exactly what that
  message needs (files, commands, values, the plan in progress), then your message runs in a fresh, much smaller
  thread. Settings -> Claude.
- **MCP servers loaded per session** (Settings -> MCP, off by default). Each turn only loads the MCP servers its topic
  actually uses; Claude can load another one when it needs it and carries on by itself.
- **Drag content between sessions.** Drag a message, a selection or a file into another session's composer: it is
  quoted there, never sent. Drop a column on the upper part of another to stack it above.
- **Select several files.** Long press, Shift / Ctrl+click or Ctrl+A in the Files page and in the viewer's folder grid,
  with a right-click menu (download as zip, rename, delete). A folder, or several entries, download as one zip.
- **Pasted data becomes an attachment.** JSON, XML, CSV, logs or very long non-prose text pasted in the composer is
  attached as a file; "Paste as text" undoes it, Ctrl/Cmd+Shift+V always pastes text.
- **Video Auto quality follows your connection,** and vertical videos are named by their short side (1080p, not 1920p).
  The player remembers volume, speed and position, survives a lost connection and GIFs move in the chat.
- **Claude plans: Pro, Max and Ultra.** Ultra shows "no 5-hour limit".

Faster:
- The server keeps secrets, workspace files and session ids in memory, wakes streams with inotify instead of polling,
  and compacts session logs and the search index every night: about 5x less CPU with sessions open.
- Smaller first load of the UI; archived sessions load when their fold opens.
- The installer downloads and sets up in the background, keeps verified downloads for a re-run and clones only what it
  needs.

Fixes:
- `maxxing update` follows a history rewritten upstream, checks the signature before switching branch, and is no
  longer blocked by a customization that was merged upstream.
- The nightly log compaction never loses a line written meanwhile and skips a log when the disk is nearly full; a
  message sent during it waits instead of failing.
- An unreadable feed is set aside only when the file is really broken, not on a passing lock or a full disk.
- A cron job interrupted by a restart only cleans up its own processes.
- Downloads work on every device (safe file names, iOS share sheet).
- The session tree folds again while a search or a filter is on; no more counter on Extensions; the Tabs button is an
  icon.
- Many touch targets are now 40 px (media player, tasks, crons, infra, sign-in, settings, toasts).
- Crons, tasks, files, feed, backup, voice, MCP, Telegram, Git page, license and stats: dozens of inputs that caused a
  500, a broken page or a lost record are now handled cleanly.

Security:
- Team: group keys stay in their group, invitations never replace a contact, connections go to the checked public IP
  (no DNS rebinding) and a request signed before a restart is refused.
- Installer: system directories refused for every path, safer purge, firewall detection and downloads.
- Sign-in: setup link, cookie and device keys created under the config lock; two-step enable checks the session first.
- Zip downloads never follow a link or a FIFO swapped in during the download.
## 2.0.0-alpha.104 - 2026-10-28

Changed (Sessions):
- **One header for the session list**, the same on a computer and on a phone: the filter is always visible, with
  **All / Running / Unread** chips under it. Every display choice (group by projects or sessions, tree or one level
  at a time, sort, fold all, Favorites / Recent blocks, new project) is in one **Display** menu; the bottom bar is
  gone.
- Topic counters line up on the right, and the + / ⋯ buttons of a row no longer take room until you point at it.
- **Project and topic badges** under the session title; point at one to see what a project and a topic are, and
  where its folder is. The same badges explain the two words in the page subtitle.
- **Resizable sidebar**: drag its right edge (double-click: normal width). It is a little wider by default.

## 2.0.0-alpha.103 - 2026-10-26

New (Team, Settings -> Features -> Team):
- **Friends.** The list has two tabs, **Chats** and **Friends**: your friends with who is online, pending requests and
  **Add a friend**. One click opens the chat. **New chat** shows every friend at once: one = a private chat,
  several = a group.
- **Reply, edit, delete.** Reply to a message (quoted, click it to jump there); edit or delete your own messages,
  for everyone (Up arrow edits your last one).
- **Seen, writing, online.** "Seen" under your last message, "writing…" while someone types, and each friend's
  presence (online, or seen 5 min ago) in the list and the chat header, which shows the person, never a server
  address.
- **Notifications** for new Team messages of chats you are not looking at (Settings -> Notifications -> Team
  messages). **Mute** a chat to silence it.
- **Groups**: their creator renames them, adds friends and removes members; anyone can leave. The thread says who
  joined, was removed or left.
- **Send to a friend from a session.** Right click (a long press on a phone) on any message of a session: **Send
  to** a friend or a group. The text is shown first and you can edit it.
- The side panel can be resized (drag its left edge; double-click: normal width). A change of your name or avatar
  reaches your contacts. Links are clickable and long lines wrap instead of scrolling sideways.

Fixes:
- **Team is more robust against a misbehaving server.** Malformed data from another server (an invalid date, a
  group list you are not in, a wrong key) is refused instead of breaking the page or being retried for days.

The other people need this version too to see your edits, "Seen", "writing…" and your presence.

## 2.0.0-alpha.102 - 2026-10-26

New:
- **Telegram connects, or tells you why.** [Show me](#show:telegram-setup) The setup is complete as soon as your chat is
  linked: a bot without BotFather "Threaded Mode" gets a notice with a Retry button instead of a wizard stuck on a red
  error. Change bot, Link another chat and Disconnect are available at every stage, and after a revoked token the token
  field appears right away.

Fixes:
- **Cron reports in Telegram are readable.** A Claude job's report kept only the last 1,500 characters of its answer,
  so it started in the middle of a word, and its formatting showed as raw `**`, backticks and `|`. It now starts at the
  beginning, is formatted like a normal reply and is split over several messages when long. Successful reports no
  longer ring.
- **Tables are readable in Telegram.** They arrived as a grid of `|` that wrapped on a phone; each row is now a bullet
  with its first cell in bold and the other cells below it.
- **Notifications and "session finished" messages are formatted.** Their text showed raw markdown; the notification
  is now formatted and the finished-session preview is one clean line.
- **The live progress message no longer freezes.** If Telegram refused an update of it, it stayed on the old state; it
  now falls back to plain text.
- **Each Telegram message gets its own answer.** A message sent while a turn from the web was running received the web
  turn's answer, and its own answer was never sent; an automatic summary could also arrive as your reply. "Typing…" now
  stops as soon as a turn is stopped or steered, instead of lasting up to 3 hours.
- **Closing a thread no longer creates a duplicate.** The bot treated a closed thread as deleted and opened a new one
  (sessions, Crons, Alerts); it now reopens the same thread.
- **Server problems reach the Alerts thread.** A failed or rolled-back update, an available update, a known
  vulnerability, a failed Claude Code or dependency update and items held by a restore were silent, or only sent when
  cron reports were on.
- **Sessions started from the phone are more reliable.** Messages waiting for the "where?" buttons survive a restart, a
  failed start keeps them and says so, and a message typed while the session is being created goes to that session
  instead of starting a second one.
- **Telegram's flood limits no longer break things.** One limit during the first setup turned threads off for good, and
  bursts of reports lost parts; reports are now retried part by part, in order, and the cron job no longer waits for
  Telegram before its next run can start.
- **Commands work in the main chat.** `/sessions`, `/status`, `/stop` and the others answered "choose where first"
  without any buttons; pinned or renamed thread notices no longer get "not supported", and a session whose file is
  briefly unreadable keeps its thread.
- **Pressing Start too early no longer blocks the link.** A /start sent before the link existed, or an expired or wrong
  code, got "private assistant" and then silence. Old messages are now ignored and an expired link gets a clear "create
  a new link" reply. The link shows a countdown and a New link button, and survives leaving the page.
- **A bot already used elsewhere is detected.** Saving the token spots a webhook (with a one-click Remove the webhook)
  and another program reading the bot (n8n, Hermes, OpenClaw…), which used to take your messages.
- **Telegram checks look at the receiving side.** Send test, `maxxing telegram status|test` and `maxxing doctor` now say
  whether Harness receives your messages (poller running, last answer from Telegram, webhook). A thread sync no longer
  hides a receiving error.
- **Telegram keeps the context of what you send.** Claude now sees the part you reply to or quote, where a forwarded
  message comes from, and links hidden behind words.
- **Long texts and albums arrive whole and in order.** A long text that Telegram splits into several messages is sent to
  Claude as one message, and an album stays before what you send right after it.
- **Audio files are attachments.** Only voice notes and round video notes are transcribed; a music or mp3 file reaches
  Claude as a file. A photo captioned `/new` stays a photo, and `/model` accepts `opus`, `sonnet` or `haiku` and lists
  the valid choices on a typo.
- **The bot speaks your language.** Its replies and command menu follow the language of the web UI (English or
  French), and editing a sent message gets a short "send a new message" notice instead of silence.
- **Fewer "topic renamed" notices.** A new session's thread is named once its short title is known, and changing a
  project emoji no longer renames every thread.
- **Settings → Telegram:** sync errors are shown, the Notifications thread is labelled, and shortening "Keep a thread
  for" asks first and says how many threads it will delete.

## 2.0.0-alpha.101 - 2026-10-26

Changes:
- **New installs: the commits and pull requests Claude makes carry no AI credit** (no "Co-Authored-By" line, no
  "Generated with" signature): the work is yours. Set when Harness is installed, only if you had chosen nothing;
  existing installs keep their setting (Claude Code's `attribution` in `~/.claude/settings.json`).

## 2.0.0-alpha.100 - 2026-10-26

Changes:
- **Open pages switch to the new version by themselves after an update.** No more reload by hand: a page where
  you are typing waits until you leave the field or the tab.
- **Sessions: the mouse wheel over a session's title bar, or Shift + wheel anywhere, scrolls the sessions
  sideways.**
- **Video player on a phone or a tablet: the volume slider works with a finger** (tap the speaker to open it, tap
  again to mute), also on iPhone and iPad. In Auto quality, a video no longer jumps when you come back to it: the
  lighter copy only takes over when the playback stalls.
- **`maxxing update --branch` keeps your customizations** on the new branch.
- **Touch screens: bigger buttons** for the background agents pill, "Seen" on a server issue, the tabs view chips
  and their close button, the donate button and the profile colours. On a narrow phone with Maxxing mode on, the
  app bar keeps the logo instead of a cut name.
- **Fixes:** removing the license key now forgets all its details, and its hint shows only the last 4 characters;
  a damaged scheduled jobs file no longer empties the list of jobs; a long session with many agents opens much
  faster; a tab still on an older version gets a clear error instead of a broken page; feedback and license
  activation give a clear error when the network cuts; marking a server issue as seen no longer hides a similar one.

## 2.0.0-alpha.99 - 2026-10-25

Changes:
- **Team: chat with the people you work with, next to your sessions.** Turn it on in Settings -> Features: a
  **Team** page and a panel on the right (the icon next to Team in the sidebar) for direct messages and groups,
  with files, reactions and polls (round = one answer, square = several). **Summarize** asks Claude for a short
  summary of the messages you pick (or the last hour, 2 hours, 24 hours, since the last summary). **To a session**
  sends a message or a summary to one of your sessions, or starts a new one in any topic, after you edit the text:
  nothing written in a chat ever reaches Claude by itself. You connect with someone through a one-time invitation
  link, server to server, with no Harness server in between; both servers need a public address (domain mode, not
  Tailscale). Connect only with people you trust. [Show me](#show:team)

## 2.0.0-alpha.98 - 2026-10-24

Changes:
- **Tabs view on the Sessions page.** The **Tabs** button (Alt+T) shows one session at a time, full width, with your
  open sessions as chips above it: each chip shows whether its session is working, has an unread answer or stopped
  on an error. Click a chip, or the arrows on the edges of the session (Alt+← / Alt+→), to change session; its cross
  closes it, and **Waiting** jumps to the next session that waits for your answer. On a phone, swipe sideways on
  the session. Click **Tabs** again and your columns are back exactly as they were.

## 2.0.0-alpha.97 - 2026-10-24

Changes:
- **A scheduled job that disappears can be brought back.** Every job removed from the list, deleted from the Crons
  page or dropped when the jobs file was edited by hand, is kept: `maxxing cron deleted` lists them and
  `maxxing cron restore <id>` puts one back with its id, on or off as it was.
- **The CPU meter of the health dot no longer freezes.** After ten minutes without a look, it could stay stuck on its
  last value until the service restarted.

## 2.0.0-alpha.96 - 2026-10-23

Changes:
- **Claude's helper agents now run in the foreground.** Their results come back in the same turn (several agents
  still run side by side), instead of the turn waiting for agents sent to the background. The session stays busy
  while they work; `"background_agents": true` in config.json goes back to the old behavior, and you can always ask
  Claude for a background agent in your message.
- **Maxxing mode (beta), for many sessions at once.** Once turned on in **Settings -> Features**, a **⚡ Maxxing**
  switch on the Sessions page (Alt+M) brings each session that finishes to the front, alone and full width, so you
  type what comes next at once; a playful bar measures how busy you keep your sessions. Off by default.
- **On a phone, the plan mode button sits next to the session's name** instead of in the **…** menu.

## 2.0.0-alpha.95 - 2026-10-23

Changes:
- **Mark a server issue as seen.** In the list of the dot at the bottom of the sidebar, **Seen** stops an issue
  (a scheduled job that failed once, an old backup...) from counting in the dot; it comes back when it changes, or
  after 24 hours if it is still there.
- **Sideways scrolling glides to the nearest session** instead of jumping to it when you let go.
- **See the agents Claude runs in the background.** An agent's card (or a background command's) now spins until its
  work really ends, with how long it has been running; open it for its last action, the tools and tokens used, then
  its report. While some still run, a pill above the composer lists them (a click jumps to the card), and it is
  all still there after a reload or a lost connection.

## 2.0.0-alpha.94 - 2026-10-22

Changes:
- **The anonymous installation counter is on by default, and tells a bit more.** Once a day it sends a random
  number, the version, the system (for example Ubuntu 24.04, x86_64) and a few health codes (service up, Claude
  signed in, last update failed...): never a name, an email, an IP, a server name or any content. It now lives in
  **Settings -> Profile** only; the onboarding step About you just asks for an optional email. This update turns it
  on if nobody on this server had ever answered this choice; if you had left it unchecked, it stays off. Turn it off
  in Settings -> Profile, or for good with `MAXXING_NO_TELEMETRY=1` (or `DO_NOT_TRACK=1`) in the service environment.

## 2.0.0-alpha.93 - 2026-10-22

Changes:
- **Leftovers of the old paid model removed.** Harness Maxxing installs and updates from the public git repository;
  the code that downloaded signed archives with a license key, `maxxing license check`, `maxxing license ping` and
  `maxxing update --allow-downgrade` are gone. Servers installed with a key before 2.0.0a87 still switch to the git
  repository by themselves, customizations kept; an optional Enterprise key works as before (Settings -> License).
- **Third-party notices**: `THIRD_PARTY_NOTICES.md` lists the code and fonts shipped or installed with Harness
  Maxxing, with their licenses.

## 2.0.0-alpha.92 - 2026-10-22

Changes:
- **Donate gets a hand-and-heart icon in the app's accent colour** (no more pink). In the sidebar it is now a small
  icon next to the eye, the theme and the account, instead of a large button; **Settings -> Support** moves to the end
  of the Settings list, in the accent colour. **Settings -> Support -> Hide the Donate buttons** still removes them.

## 2.0.0-alpha.91 - 2026-10-22

Changes:
- **A visible Donate button** at the bottom of the sidebar (on a phone or a tablet: in the ⊞ menu); the small donation
  links of What's new, the Feedback window and Settings -> License are now Donate buttons too. The donation page
  (harness-maxxing.com/donation) now has one tab per way to pay: Lightning, Bitcoin. **Settings -> Support -> Hide the
  Donate buttons** still removes them all.

## 2.0.0-alpha.90 - 2026-10-22

Changes:
- **Settings -> Support**: Harness Maxxing is free, donations fund its development. A **Donate** button opens the
  donation page of harness-maxxing.com (Bitcoin or Lightning) in a new tab; a small "Support the project" link also
  shows at the bottom of What's new, after a Feedback is sent and in Settings -> License. They are only links: the app
  never talks to a payment service. **Hide the donation links** (Settings -> Support) removes the small links for
  every browser.

## 2.0.0-alpha.89 - 2026-10-22

Changes:
- **Feedback button at the bottom of the sidebar** (on a phone or a tablet: ⊞ -> Feedback): report a bug, suggest an
  idea or write anything to the Harness Maxxing team, straight from the app. Your email is required, so we can answer
  you; only your message, its type, the version and the language are sent.
- Settings -> License shows "enterprise" for an Enterprise key (it said "paid").

## 2.0.0-alpha.88 - 2026-10-22

Changes:
- **Settings -> License: an optional Enterprise key, for the companies that need one.** The page explains who needs
  a key (an organisation using Harness for its affiliates or clients, a paid offer built on it); nobody else has
  anything to do. A key can also be given in the onboarding step About you. It changes nothing in how Harness works:
  updates keep coming from GitHub.
- The installer no longer deals with license keys: every install comes from GitHub (`LICENSE=` still works and just
  records the key).
- `maxxing license status` says where updates come from; `maxxing license remove` forgets the key.

## 2.0.0-alpha.87 - 2026-10-22

Changes:
- **Servers installed with a license key now update from GitHub, like every other install.** A few minutes after
  this update the code follows the `stable` branch of the public repository, at the same version, with your
  customizations kept. Nothing to do; your key is kept (Settings -> System shows it).

## 2.0.0-alpha.86 - 2026-10-22

Changes:
- **Say hello to the authors, if you want.** A new onboarding step **About you** and a card **Harness Maxxing
  team** in Settings -> Profile: help count the installations (anonymous: a random number and the version, once a
  day), leave an email for security alerts and, if you like, the product news. Everything is optional;
  **Stop, don't contact me** ends it. An update never turns any of it on: an existing server sends nothing until
  you check something.

## 2.0.0-alpha.85 - 2026-10-22

Changes:
- **The code moved to `github.com/makushingu/harness-maxxing`.** The old address redirects; nothing to do.
- New installs follow the `stable` branch (published versions only) instead of `main`.

## 2.0.0-alpha.84 - 2026-10-22

Changes:
- **Harness can update itself while nobody uses it** (off by default): Settings -> System -> "Update by itself
  when nobody is here". It only does it when nobody is on the interface, nothing is running and the update does
  not touch your customizations; otherwise it waits and tells you in the notifications.
- **Chat: a Connect button when the agent asks to sign in to an MCP server.** The sign-in steps of Settings -> MCP
  open right in the conversation.
- **Delete dialog: click the name to fill the field, Enter to confirm.**
- **Sessions: the mouse wheel scrolls the columns sideways** when the pointer is between columns (on no session).
- Browser of my PC: the PC's browser tools are always there for a turn, even when Claude's own config lost them.

Fixes:
- Adding, renaming or removing an MCP server no longer erases a setting Claude Code saved at the same moment.
- A `~/.claude.json` that is a link to your dotfiles stays a link when Harness Maxxing updates it.
- Restoring a backup whose MCP list has a damaged entry skips that entry and restores the others, instead of stopping
  with an error.
- A very long MCP header or environment value can no longer freeze Harness Maxxing for seconds.
- Backup settings: a GitHub token typed with an accent or a space now says "not valid" instead of failing with a
  server error.
- A `.gitignore` inside a backed-up folder no longer silently leaves files out of the backup.
- Restoring a backup where a folder sits in place of a file now skips that file (and keeps the one you had) and
  restores everything else, instead of stopping half-way with an error.
- Harness PC: unpairing the PC while it reconnects no longer leaves it paired; a malformed message from the PC agent
  is ignored instead of cutting the link; the browser MCP endpoint answers a malformed call with a proper error.
- `maxxing update`: when it stops because your uncommitted changes cannot be saved, your edits of the web UI are put
  back in place instead of staying hidden in a git stash.

## 2.0.0-alpha.83 - 2026-10-22

Changes:
- **The cost shown under each answer is explained.** Hover (or tap) the amount: it is the price of the answer at
  Anthropic API prices. With a Claude subscription it is not billed, it only shows how much you used; with an API
  key it is billed to your account. The model, duration, tokens and cache share have their tooltip too.
- **Choose what the line under each answer shows** (model, duration, cost, tokens, cache share): ⚙ at the end of
  the line, or Settings -> General -> Line under each answer. Same choice on every device.

## 2.0.0-alpha.82 - 2026-10-22

Changes:
- **Harness Maxxing is now free and fair source.** The code is public on GitHub: anyone can install it, use it,
  modify it, fork it and share it for free. Selling it, offering it as a paid service or using its name for
  another product needs the owners' written consent; an organisation uses it for itself only. See Settings ->
  Docs -> License.
- **No license key needed any more.** `curl -fsSL https://get.harness-maxxing.com | bash` installs from the public
  git repository and `maxxing update` keeps it up to date from there. A license key you already have keeps
  working, with its signed updates (`LICENSE=HM-…`).
- **No more "no license on this server" warning** in `maxxing doctor` and `maxxing license status`: a server
  without a key is the normal case.

Fixes:
- Renaming a project or topic while one of its sessions is running now says to stop the session first, instead of
  "this name already exists".
- Phones and tablets: the *All / Running / Unread* chips of the Sessions panel are easier to tap.
- Phones and tablets: the *jump to the latest message* pill is easier to tap.
- Phones and tablets: the ⋯ button of a file row is easier to tap.
- A voice message transcript with a very long word or link now wraps inside its bubble instead of running off the screen.
- Phones and tablets: the play button of a voice message and the audio player buttons (play, mute, speed) are easier to tap.
- Settings → *My PC's browser* (pairing): on phones the install command is shortened and its Copy button stays on screen.
- Settings → *My PC's browser*, paired: on phones the idle-time choice scrolls inside the card and long recent URLs are shortened, instead of clipping the card.
- Settings → *System* on phones: the *check your extensions* link and the *Repair with Harness* button wrap instead of pushing the Version card off the screen.
- A voice message sent directly must be a file under an `attachments` folder of the workspace (its transcription rewrites the file).
- Settings → *MCP*: removing a project server only rewrites a `.mcp.json` inside the workspace.
- Restoring a backup checks its backup settings (patterns, schedule) like Settings does; a pattern that could freeze the backup is refused.
- Settings → *My PC's browser*: Claude can no longer reach the PC's own network through oddly written addresses (`http:/192.168.1.1`, `%31`, full-width digits) or names such as `127.0.0.1.nip.io`.
- `maxxing update --branch` only accepts the branch names the installer accepts.

## 2.0.0-alpha.81 - 2026-10-21

Changes:
- **A tidier conversation header on phones.** Three short lines: ☰, the app and ⊞ at the top; the session
  title; then the topic (tap it for its menu), the cost and a small ring showing how full the context is.
  [Show me](#show:mobile-header)
- **Menus and lists open as a panel from the bottom on phones and tablets**, easy to reach with the thumb; slide
  it down to close it. The session list bar (*Vertical*, *Collapse all*, *Options*, *New project*) sits right under
  the search.
- **Smoother on phones:** the Settings sections slide in and out, the help folds away with an animation, and
  opening the session list or a long conversation is lighter.

Fixes:
- **No more being sent back to the sign-in page for no reason.** When GitHub refused a token (expired or revoked),
  opening a session that shows a git graph signed you out. The graph now says the token was refused and you stay
  signed in. Same for an extension that answers "not allowed": it shows an error, it no longer signs you out.
- **A message no longer shows twice while Harness summarizes a session you come back to.** It appeared both as
  sent and as "1 message waiting"; it now only shows as sent.
- **A voice message sent after a quiet minute is always transcribed.** One sent at the exact moment the idle
  transcription worker stopped could wait forever and end as "transcription too long".
- **No more blank screen on phones when the sessions cannot be loaded.** While the server restarts or the
  connection drops, the Sessions page now keeps its menu and shows a Retry button.

## 2.0.0-alpha.80 - 2026-10-21

New:
- **Browser of my PC (prepared): Claude will be able to use a browser on your own computer.** The server side is in
  place; the card appears in Settings → MCP as soon as the small **Harness PC** program can be downloaded from your
  server. You will pick Windows, Mac or Linux and your browser (Brave, Chrome, Edge, Vivaldi, Opera, Chromium),
  download Harness PC (already linked to your server) and open it. Claude then opens sites you are signed in to,
  fills forms, reads pages and takes screenshots in a **separate profile** of your browser - your usual tabs,
  passwords and history are never touched. Nothing runs all the time: the browser opens at Claude's first action and
  closes after 10 minutes without one (5 to 60 min), or at once with **Stop now**. A new PC must be confirmed in
  Harness (its address is shown) before Claude can use it, Claude only opens sites on the internet (never your PC or
  your home network: router, NAS, localhost), and no file of your computer can be read or sent to a site.

Fixes:
- **Right-click → Open on GitHub only for GitHub repositories.** A clone whose remote is on another host (GitLab, a
  look-alike domain) with `github.com` somewhere in its address no longer offers a link to an unrelated GitHub
  repository.
- **Branch filter on the Git page works when a file has the branch's name.** A repository with a file called `main`
  at its root showed an error instead of the graph of `main`.
- **Two files with the same name sent at once on Telegram are both kept.** Sending `report.pdf` in two threads of the
  same topic at the same time could lose one file and save the other's content under its name.
- **Telegram no longer freezes on a huge line of Markdown.** A reply with one very long line full of `[`, `_` or `*`
  (a copied web page) could block the bot for seconds: no messages, no /stop. Lines over 2,000 characters are now
  sent as plain text.
- **Bigger Copy buttons on phones and tablets.** The Copy button of code blocks (docs, replies, Settings) is now
  easier to tap: 40 px instead of 36 px.

## 2.0.0-alpha.79 - 2026-10-21

Changes:
- **Voice messages look like voice messages.** No more file name and big player: one bubble with a round mic
  button (tap it to listen to the recording) and the transcript next to it.

## 2.0.0-alpha.78 - 2026-10-21

New:
- **Voice messages are sent right away, like on Telegram.** When you stop recording, the voice message appears
  in the conversation at once, with a player; the server transcribes it, shows the transcript under it and sends
  it to Claude. No more waiting for the transcription before you can go on: talk again or type while it works.
  Prefer to review the text first? Turn off **Settings → Voice → Send voice messages right away**.

## 2.0.0-alpha.77 - 2026-10-21

Changes:
- **No more zooming on phones and tablets.** Pinching or double-tapping no longer zooms the page: the app stays
  in place like a native app. Text sizes stay readable, and fields never make the iPhone zoom in.

Fixes:
- **No dashboard flash when the app opens on a phone.** The dashboard appeared for a split second before your
  last session; the session now shows right away.

## 2.0.0-alpha.76 - 2026-10-21

New:
- **A new layout for phones and tablets.** The conversation now fills the screen and the app opens on your last
  session. **☰** at the top left opens all your sessions: search, **New session**, the *All / Running / Unread*
  filters, then your projects and topics, in bigger rows that are easy to tap. **⊞** at the top right opens
  everything else: every page, notifications, extensions, the update waiting, server health, your Claude plan,
  theme, settings and help. The bar at the bottom is gone. Tablets get the same layout as phones; on a computer
  nothing changes. [Show me](#show:touch-nav)
- **Press and hold** a session, a topic or a project in the list to open its menu (rename, favorite, archive,
  delete...).
- **Bigger microphone and send buttons** on phones and tablets.
- In the installed app, **swipe from the left edge** to open your sessions, from the right edge to open the menu.
- **Settings → General → Layout**: *Auto* (touch layout on phones and tablets), *Touch* or *Desktop*, for each
  device - handy on a tablet with a keyboard. **When the app opens**: your last session or the dashboard.

## 2.0.0-alpha.75 - 2026-10-21

Fixes:
- **The dashboard loads faster with many extensions.** It read the extensions folder again for every widget;
  with 50 extensions a refresh took about 155 ms, now about 23 ms.
- **Text size buttons are easier to tap on a touch tablet.** In the file viewer, the text size button and its
  −, % and + buttons were 32 px high on a tablet; they are now 40 px, like on a phone.
- **The session title, its folder and "Thinking" are easier to tap on a phone.** Their touch areas were about
  20 px high; they are now about 40 px, without making the session header taller.
- **The Infra page is easier to use on a touch screen.** Its fields, buttons and links (Documentation, Create the
  token, Connect Cloudflare or Hostinger, site addresses) are now at least 40 px high on tablets and phones.
- **The feed's source filters are easier to tap.** They were 28 to 36 px high on touch screens; they are now 40 px.
- **The show password button is easier to tap on a tablet.** Sign-in and Settings → Security fields are 44 px
  high on touch screens, and so is their eye button.
- **The Settings menu is easier to tap.** Its section buttons were 36 px high on phones and touch tablets; they are now
  40 px.
- **With "reduce motion" on, the dashboard charts show at once.** Their dots, bars and lines still popped in one by
  one for up to 0.7 s.
- **The plan usage bars no longer vanish after a bad reading.** A broken value saved from a turn made the usage
  request fail until the next turn.
- **A restart no longer calls the plan usage service too early.** After the service asked to wait, a restart forgot it
  and asked again right away.
- **An archive listed during a slow moment is listed in full next time.** If the server was busy when you first opened
  a zip or tar, the list stayed cut short until the file changed.
- **Files whose name is not UTF-8 can be opened, renamed and deleted.** A name copied from an old zip or a Windows
  share showed up in the list but answered "not found".
- **A damaged reading position no longer stops a file from opening at the right place.** A bad value saved in the
  browser broke the restore.
- **One odd answer from the domain registry no longer breaks the Infra page.** An expiry date that was not a date
  stopped every refresh of the page.
- **A damaged line in a session log no longer hides the whole session.** The other messages show as usual.
- **Moving a session while a message is being sent is refused cleanly.** A message sent at the same moment could start
  in the old folder after the move.
- **Webhook sources created at the same time are all kept.** Two sources added at once could overwrite each other.
- **A notification with an odd character is no longer lost.** A webhook whose title held a broken character was
  refused with an error.
- **A webhook with a malformed body gets a clear refusal.** Some bodies made the server answer with an internal error.
- **Stripe deliveries with a forged timestamp are refused cleanly.** A crafted signature header made the server answer
  with an internal error.
- **Webhooks with an unexpected layout get a clear refusal.** A Stripe or GitHub delivery with a missing or odd field
  made the server answer with an internal error.
- **A webhook with a number where text is expected still shows up in the feed.** A Shopify, GitHub or Stripe delivery
  with such a field made the server answer with an internal error.
- **Scheduled job runs are no longer lost from the history.** When several jobs finished at the moment the history was
  being shortened, some runs disappeared.
- **Schedules with unusual digits are refused with a clear message.** A schedule typed with a superscript or Arabic
  digit caused an error or was saved as is.
- **A scheduled job with an odd timeout value still stops on time.** A timeout written as text in the jobs file let
  the job run with no limit.
- **An extension that calls sys.exit no longer disturbs the server.** Its page answers with an error and its widget
  shows one.
- **Installing the same pack twice at once makes two separate projects.** Two clicks in a row could mix both installs
  into one project with duplicate jobs.
- **A password with a broken character is refused with a clear message.** Setting it gave an internal error instead.

## 2.0.0-alpha.74 - 2026-10-20

New:

- **The Tasks page and its dashboard widget load faster on a big board.** With thousands of tasks the list
  is about six times faster and the widget is instant.

## 2.0.0-alpha.73 - 2026-10-20

Fixes:
- **`maxxing custom save` refuses every change of the web UI.** A file under `web/` whose name had a space or an
  accent slipped through and was saved as a customization; it is now refused like the others, and `maxxing update`
  sets it aside the same way.
- **`maxxing custom drop` needs a real id.** An empty id (or one or two characters) matched the first
  customization and removed it; it is now refused, and a prefix shared by several customizations asks for a longer one.
- **A huge priority in `tasks.json` no longer breaks the Tasks page.** A number like `1e999` made every request
  fail; it now counts as no priority.
- **An infinite order or date in `tasks.json` no longer breaks the Tasks page.** It is read as the default value.
- **A task project whose `workspace` is not a name no longer breaks the Tasks page.** The field is ignored.

## 2.0.0-alpha.72 - 2026-10-20

New:
- **Open a branch or a commit on GitHub from the git graph.** Right click a branch label or a commit (long press on a
  phone), in the chat or on the Git page, then **Open on GitHub**: it opens on github.com in a new tab. **Copy the
  GitHub link** and copy the branch name / commit SHA are there too; what is not pushed yet says so. [Show me](#show:git-branch-menu)
- **A dashboard that builds itself.** Every card now assembles smoothly: numbers count up to their value, lists
  and tables rise in row by row, chart bars grow and lines draw, progress bars fill, and **Today's schedule** opens
  each job's line and drops its runs on it from left to right. Cards further down wait until you scroll to them,
  and the cards slide to their new place when the notifications panel opens or closes. Nothing moves when your
  system asks for reduced motion. [Show me](#show:dashboard-motion)
- **Zoom for markdown and text files, and Harness remembers where you were in them.**
  [Show me](#show:text-zoom) A markdown preview or a text editor (Files page, full-screen viewer, file preview)
  has "− 100% +" in its toolbar (the **T** button when space is short): the text gets larger or smaller, the
  passage you are reading stays in place, and the size is kept in this browser. Ctrl/⌘ + wheel (or a trackpad
  pinch) over the text does the same. Switching between **Preview**, **Edit** and **Split**, or opening the file
  again (even after a reload), brings you back to the same passage instead of the top.

Fixes:
- **The plan usage bars stay in the sidebar.** With **Show plan usage** on, the 5-hour and week bars could vanish
  when you came back to a conversation after a break: Anthropic's usage endpoint asked to wait, and that answer hid
  the figures already read from Claude. Those figures now stay shown until new ones come.
- **Waiting messages show their text everywhere.** A message waiting behind a running turn was shown as
  "+ 1 from another device", without its text, after a reload or once the app came back from the background, even
  when you had typed it yourself. The waiting-messages card now shows every message with its text, wherever it was
  sent from; one from Telegram, a scheduled job or Harness itself says so.
- **Every settings section is reachable on a short window.** On a computer whose window is not very tall, the list of
  settings sections was cut after **Trash**: the last ones could not be seen or clicked. The list now scrolls on its
  own when it does not fit, and the section you open stays in view.
- **Speed and quality lists are readable again on a computer.** Opening the speed or quality picker of a video showed
  a white list where only the highlighted line could be read: the list now uses the theme colors, light or dark.
- **The trash opens again after deleting a file with a long accented or Asian name** (it failed with a server error).
- **Animated PNG pictures get a thumbnail again** in the file grid and the chat.
- **An MCP server whose keys could not be saved is not left half-added**: the addition is undone and says why.

Audit fixes (55: security, bugs, speed, phones and tablets):
- A turn killed because the server ran out of memory now says so again, instead of "server reboot or crash", on
  recent systemd versions.
- When the kernel kills Claude itself for lack of memory, the turn error now says it ran out of memory instead of
  "Claude exited with code -9".
- A shell job that leaves a background program running no longer leaves a defunct `cat` process behind on the server.
- Changing the password now always signs out every other browser, even if the disk fills up during the change (a
  failure used to leave the new password stored while old, possibly stolen, cookies still worked).
- A stray non-ASCII session cookie (for example one set by a sibling subdomain) or setup token no longer breaks the
  sign-in page with an error 500: it is simply refused.
- Signing out and two-step sign-in keep working when secrets.json holds a non-text cookie or device key (restored or
  edited by hand) instead of answering error 500.
- A thumbnail cut short by an ffmpeg timeout or a restart is no longer kept and shown broken forever: it is made again
  on the next request.
- Two requests for the same thumbnail at the same time (chat preloading and the file grid) no longer show a truncated
  image.
- Folders and searches that contain a file whose name is not UTF-8 (a Latin-1 name from a zip or an SMB copy) open
  again instead of failing with error 500; the odd characters show as �.
- The Infra page keeps refreshing when the public RDAP or DNS service sends an unexpected answer (a list, an
  incomplete registrar card, records without data) instead of failing on every refresh.
- A domain whose expiry date could not be read (RDAP service down or busy) is checked again after an hour instead
  of staying blank for a day.
- Files with very long names (240+ bytes) can be deleted to the trash and saved from the editor again, instead of
  failing with a server error.
- Deleted files ending in .json or .sessions now show up in the trash and can be restored, deleted or emptied
  (they used to vanish and never free their space).
- Half-written video copies left behind by a server restart are now cleaned up instead of filling the disk.
- Telegram: a voice note being transcribed (or a big file being downloaded) no longer freezes the bot; commands such
  as /stop in other threads answer right away, and messages of the same session keep their order. If Harness
  restarts while one is being handled, the bot asks you to send it again instead of losing it in silence.
- Telegram: the live "Working…" status no longer lists commands from earlier turns when a session's history is large.
- Telegram: a server restart while several messages were arriving no longer sends the already handled ones to Claude
  a second time.
- Telegram: replies whose bold and italic markers cross (`**a *b** c*`) keep their formatting instead of arriving as
  plain text.
- **Domain expiry lookups cannot hang a refresh.** The public expiry service is read with a size cap, a total time limit and only a few secure redirects.
- **Extensions and packs stay in their folder.** A widget or page file that is a link to a file elsewhere on the server is no longer shown, and installing a pack never writes through a link.
- **A broken extension stays off.** An extension shown in error no longer serves its page or its widget.
- **Thumbnails cannot show a file from elsewhere.** A crafted image or video (a playlist pretending to be a picture) can no longer make a thumbnail or a video preview read a file outside the files folder.
- **Changing the password over SSH cancels pending sign-ins.** `maxxing password`, `maxxing 2fa off` and `maxxing 2fa forget-browsers` now also cancel a two-step sign-in request already allowed in Telegram.
- **Page preview links serve pages only.** A preview link can only be made for an HTML page, and never serves a file inside a hidden folder.
- **Opening a trapped archive no longer stalls the server.** Listing an archive stops after a fixed amount of work and says the list is incomplete, even for an archive built to unpack to gigabytes.
- **Odd characters sent to the Telegram bot are refused cleanly.** While the bot waits for its link, a message with accented or other special characters from someone else gets the usual refusal instead of an error.
- **The Telegram bridge rests when nothing happens.** It no longer re-checks its threads every few seconds on an idle server.
- **Signing out or changing the password never freezes the interface.** These actions no longer make the rest of the app wait while secrets are written.
- **Settings → Stats opens faster.** Statistics no longer re-read every session from disk each time.
- **Dashboard widgets load lighter.** The shared style sheet of extensions is kept in memory and only re-downloaded when it changes.
- **Many open conversations cost less.** A conversation where Claude is working silently is checked a little less often; new messages still show up at once while it writes.
- **`maxxing doctor` is faster.** It no longer re-reads every installed tool from scratch on each run.
- **Phones use less data.** The plan usage bars of the sidebar (not shown on a phone) are no longer refreshed there every minute.
- **A server command with an unclosed quote is refused with a clear message.** Adding an MCP server whose command or arguments had an unbalanced quote failed with a generic server error.
- **A failed MCP server addition no longer leaves your keys visible to every session.** When Claude Code refused the new server, the keys it referenced stayed shared with all sessions; they are now hidden again.
- **A crafted file can no longer stall the memory backup.** A long run of "password:" labels made the secret scanner take minutes, holding the backup for as long; it now scans such a file in a split second.
- **Changing the backup repository or turning the backup off no longer breaks a backup in progress.** Both now wait until the running backup or restore ends ("try again in a minute") instead of deleting its working copy.
- **The MCP page opens faster on long-used servers.** Claude Code's settings file grows with every folder it has
  opened; it is now read again only when it changes, not on each refresh of the page.
- **Buttons that appear on mouse hover now show on touch tablets.** Message actions, the feed and session menus,
  the task selection circle and menus, the copy button of the info panel and diagram tools were invisible between
  768 and 1023 px on a touch screen (iPad portrait); they are always shown on touch screens now.
- **Tables in extension pages no longer overflow on phones.** A wide `ui-table` scrolls sideways instead of pushing
  the page; extensions can also wrap any table in `ui-table-wrap` to get that on every screen.
- **Long repository paths wrap on the Git page**, and the name/value fields of an MCP server get their own full-width
  line on small phones (under 400 px) instead of two cramped fields.
- **A long file name no longer hides the size and the ⋯ menu in the file list.** The name is shortened with "…" and
  the list stays the width of the screen (phones, tablets and computers).
- **The Copy button of code blocks shows on touch tablets** and is larger to tap (36 px).
- **Bigger buttons in the file viewer on phones and touch tablets.** Preview/Edit, Reload, Open in a new tab, the PDF
  buttons, the filter fields and the path "…" button were 28 px high; they are now at least 36 px on touch screens.
- **Buttons are easier to tap on touch tablets** (MCP, Backup and every settings page): they take the same 40-44 px
  height as on phones instead of 32-36 px.
- **Commits of the Git graph are easier to tap** on phones and touch tablets: each row is 40 px high instead of 30.
- **Branch labels of the Git graph stay readable on a phone**: when a commit carries several long branch names, each
  keeps its first characters instead of shrinking to its icon.
- **The MCP page hides short secrets in a server's command line too.** `--api-key=…`, `--token …`, a header such as
  `Authorization: Bearer …` and a key in the server address are now masked, whatever their length.
- **The memory backup no longer saves an MCP server's passwords.** A login written in an address
  (`DATABASE_URL=postgres://user:password@…`) or a short secret passed as `--token=…` is left out of the backup,
  like the other secrets; enter it again after a restore.
- **Adding an MCP server no longer shows its key to other users of the machine.** The key written in clear is no
  longer passed on the command line (visible in the process list) while the server is added or restored.
- **A restore on a server in use only writes what the backup is meant to hold.** Files outside your backup list
  (a `.mcp.json`, a script) are kept aside until you turn the restored items on, and the settings that run a command
  (status line, key helper, environment, project MCP servers) are held like hooks.
- **The backup's secret scanner knows more formats.** PGP private keys, `"password": "…"` in JSON, npm, Hugging Face
  and SendGrid tokens, passwords in addresses (`postgres://user:password@host`) and files saved in UTF-16 now stop
  the backup before anything is pushed.
- **The app opens faster.** It now downloads only the texts of the pages it shows: opening the dashboard or a
  conversation fetches about half as much text as before (the texts of the settings, tasks, servers and other pages
  come with those pages).
- The Git page shows an empty repository (or one whose current branch has no commit yet) instead of a cryptic git
  error.
- On the Git page, opening an id that is not a commit (a folder or file id) says "no such commit" instead of showing
  an empty, garbled commit.
- The Stats page no longer stays empty when one session holds a garbled number (hand edit, another tool): that
  value counts as zero.
- The plan usage bars no longer fail with an error when the usage service sends an invalid number.
- Refreshing the plan usage from several tabs at once makes a single request to Anthropic, so it is less likely to
  be put on hold for an hour.
- The "connection restored" pill no longer stays on screen when the connection blips again right after a restart.
- Tasks: on a touch screen the round selection buttons of the list and board (tasks, groups, columns) have a full
  finger-sized hit area and no longer overlap the done box.
- Tasks: on a touch screen the ⋯ buttons of cards and projects, the view switch and the project chips are
  finger-sized (the projects' ⋯ button also shows without hovering on a touch tablet).
- Tasks: on a phone, a gear chip at the end of the project chips opens Projects (it used to be reachable only from
  inside a task).
- Tasks: on a phone narrower than 400 px the view buttons move under the header, so the page title is no longer cut
  to "Tas…".
- Settings → Updates: the "Show me" links of the release notes are buttons that show the feature, as in What's new
  (they did nothing there), and they are finger-sized on touch screens in both places.

## 2.0.0-alpha.71 - 2026-10-19

Tasks, project by project:
- **Every workspace project now has its tasks.** The Tasks page gets a column of projects on the left (a row of
  chips on a phone): each project of Sessions appears there by itself, follows it when you rename it, and keeps its
  tasks in a free project if you delete it. Free projects (Personal, Admin...) and tasks without a project still
  work. Hide a project you do not use for tasks with its menu; the `system` project starts hidden.
  [Show me](#show:tasks)
- **Overview**: one card per project with its open tasks, progress, overdue and urgent tasks and next due date, the
  projects that need attention first. A project's header shows its progress and opens it in Sessions.
- **New views**: **Week** (overdue, today, the next six days: drag a task onto a day to set its due date),
  **Calendar** (the month, tasks on their due date) and **List by topic** inside a project. In All tasks, the board
  can show **one row per project**.
- Claude knows it too: "add a task to the blog project", "what is due this week in acme?".

## 2.0.0-alpha.70 - 2026-10-19

**IMPORTANT - security fixes and a clean, managed installation.** This release closes the issues of two external
audits (the server and a fresh install on Ubuntu) and of our own installer reviews. Update now (`maxxing update`);
nothing else to do, see the notes below for the few behavior changes.

Security:
- **Oversized requests are refused before they are read.** A browser that is not signed in can no longer send the
  server a huge request to fill its memory: it is turned away at once (the sign-in form itself takes at most 64 kB).
  Signed-in requests are capped too (1 MB, more for the file editor, messages to Claude and uploads). Live views
  (open conversations, dashboard updates) are capped as well: 24 per browser, 96 in total; past that a view simply
  retries a few seconds later. The web server also gets its own memory limit, so it cannot take the whole server
  down.
- **Signing out ends everything that sign-in opened.** Preview links stop working when you sign out (one browser or
  all of them), and the live views already open in a signed-out browser stop within 15 seconds.
- **HTML previews load only what a web page needs.** A page opened in the preview still loads its styles, scripts,
  pictures, fonts, audio and video, but no longer the notes, data or documents next to it (`.json`, `.csv`, `.txt`,
  `.md`, `.pdf`, `.xml`...). Put the data inside the page or in a `.js` file instead.
- **A restore can no longer run code before you said yes.** Extensions whose code a restore writes are turned off
  before the first file is written. A memory restore during the installation keeps jobs, extensions, Claude Code
  hooks, local MCP servers and saved customizations off until you explicitly turn them on.
- **The first sign-in link expires after one hour** and is no longer written to the system journal (run
  `maxxing setup-link` for a fresh one).
- **No going back to an old version with known holes:** the installer refuses a release older than this one, and
  `maxxing update` refuses a downgrade unless you ask for it (`--allow-downgrade`). Licenses are bound to the server
  they were activated on.
- **Scheduled jobs can no longer take the server down.** A job started by its schedule runs like "Run now": in its own
  unit, capped in memory, all jobs together sharing one memory budget (75 % of the RAM by default,
  `jobs_memory_max`). Past its timeout a job is stopped, then everything it started is killed 5 seconds later.
  On new installations, programs a job leaves running in the background end with it; existing installations keep
  their jobs running as before (`cron_keep_background`, see the Crons page).
- **Sessions and jobs of new installations get extra systemd protections** (`unit_hardening`, off on existing ones)
  that do not get in the way of administering the server (they
  cannot change the clock, the process personality or use realtime scheduling). They still run as root: running them
  as a dedicated user is a separate project.
- **Infra checks of your sites are light and bounded** (headers only, given up after 10 seconds), and **Garage (S3
  storage) is installed only if its download is the genuine one.**
- **Python 3.11 or newer is required** (the standard install uses 3.12); the doctor flags an older Python.

Installation:
- **No more `curl | sh`.** Every third-party program (uv, Python, Node.js, Claude Code, Caddy's key, Scrapling and its
  packages, the browser, Remotion, the voice models, Garage) has a pinned version and checksum in one list,
  `deps.toml`, shipped with each release. A download that does not match installs nothing. Claude Code comes from its
  pinned, checked build instead of a script fetched at install time (it keeps updating itself afterwards).
- **New `maxxing deps`** to see and manage these components: `list` (installed and expected versions), `verify`
  (checksums, and files that another user could replace), `update`, `remove <name>`, `clean` (caches, old
  versions, leftovers, oversized logs) and `check` (known vulnerabilities, from osv.dev). The doctor reports them.
- **Dependencies update themselves with Harness Maxxing:** each `maxxing update` moves them to the versions of the
  new release, installed next to the old ones and switched only once they work. Every week a job cleans old
  versions and leftovers, and another checks for known vulnerabilities and tells you (notifications, Telegram) -
  both created turned off on existing installations (Crons page). Your own tools stay yours: a `node` or a `uv` the
  server already had is neither replaced nor shadowed, the shared caches of uv / npm / pip are only emptied on request
  (`maxxing deps clean --caches`), and a working server Python is not moved during an update.
- **The system cleans up after itself:** nothing is left in `/tmp`, archives are not kept, and
  `maxxing uninstall --purge` removes everything the installer put on the server.
- **One browser instead of two:** Scrapling, video rendering and PDFs share the same Chromium (about 250 MB less).
- **Faster:** a fresh install has the web UI ready in about a minute; the heavy tools (browser, video, voice model)
  finish in the background (`maxxing deps list` shows them). A re-run only redoes what changed (about 10 seconds).
- **Install from a local copy of the code**, without a license or a download: `bash ./install.sh` in an unpacked
  archive (or `SOURCE_DIR=...`). Such an install says "updates unavailable" instead of failing every week.
- **Small servers:** on a fresh server, a 2 GB swap file is added under 4 GB of memory when there is none (`SWAP=0`
  to skip, `SWAP=1` to add it on a server already in use), and
  local voice transcription is off by default under 3 GB (asked if you set `VOICE=local`). The doctor warns under 4 GB
  without swap.
- More reliable on Ubuntu 22.04, 24.04, 26.04 and Debian 12: the packages the installer needs (python3, gnupg,
  openssh-client, python3-systemd) are installed in one pass, Ubuntu's universe component is turned on if an image
  shipped without it, and Python lives with Harness Maxxing's other files instead of `~/.local`.
- **SSH password logins are turned off - only when it cannot lock you out** (this session is proven to use a key;
  an interactive install asks first; `SSH_HARDEN=0` never touches SSH). fail2ban watches the ports SSH really
  listens on, and on a fresh server a protection the installer turns on that does not work stops the installation
  (`ALLOW_UNPROTECTED=1` to go on anyway; a re-run or a server already in use only warns). The SSH tunnel command shown at the end uses your real user, address
  and port.
- No failing job right after the install: "Memory compaction" starts once Claude is signed in at the end of the
  onboarding. Shipped skills name the real folders of your install.

Behavior changes to know: an HTML preview that loaded `.json` / `.csv` / `.md` files next to it no longer gets them;
open preview links must be reopened once; scripts posting more than 1 MB of JSON to a core route get "too large".

## 2.0.0-alpha.69 - 2026-10-18

- `maxxing update --branch <name>`: when the new branch does not start, the automatic rollback now really goes back
  to the branch and version that were running (it used to stay on the new, broken code), without rewriting the
  branch it had switched to.
- `maxxing update --rollback` after a `--branch` switch goes back to the branch that ran before, and no longer wipes
  changes you have not saved yet in the code directory: it stops, changes nothing and tells you how to put them
  aside and back.
- When an update stops on a conflict or is rolled back, the edits of the web UI it had set aside are put back in
  place, as "nothing changed" promises, and so are the unsaved changes it had saved after a `--branch` switch.
- A cleaner look where it stood out from the rest of the app: the **Make it yours** and **Activity** cards of the
  dashboard, the **Your pages** page and the starter projects (Settings -> Starter pack and the setup) now use the
  app's icons and cards instead of emoji.
- **Your pages and widgets look like the app**: the pages and HTML widgets Claude builds for you now get the app's
  own components (cards, buttons, fields, badges, tables, figures, icons), so they follow your theme, your accent color
  and the density, in dark and light, without extra work. Dashboard cards can show an icon in their lists too.
- Sessions: your pseudo no longer shows under each of your messages (it is still used when your web messages are
  copied to Telegram).

## 2.0.0-alpha.68 - 2026-10-18

- **Stop** and steering no longer get lost when you press them just as a turn starts: the turn now stops (or takes
  your message) instead of running to its end.
- Stop never signals a process that is not the session's: when a session's worker had died (out of memory, killed),
  Stop could hit an unrelated program that reused its number.
- **Hand off**: a message you type in the new session right away now waits for the summary of the old one and runs
  with it - it used to run first, in an empty conversation, and Claude did not know what you were talking about.
- Compact when you come back: **Stop** during the summary now cancels only the summary - the message you just
  sent stays and runs right after (it used to vanish). A session whose context is mostly what every new thread
  loads anyway (CLAUDE.md, memory) is no longer summarized: it would save nothing.
- A side question whose session you delete while Claude answers no longer shows an error.
- A turn that ends while Harness restarts (during an update, for instance) is no longer forgotten: its Telegram
  reply and its notification are sent once the server is back.
- Automatic Claude Code updates: a message sent while Claude Code is being updated now says so in the conversation
  ("Claude Code is being updated: this turn starts as soon as it is done") instead of looking stuck; it never waits
  more than 7 minutes.
- Only the installed server updates Claude Code: a second Harness Maxxing started on the same machine (development,
  tests) never updates the machine's Claude Code on its own.
- Git page, a repository with many branches stays readable: the lines of the graph squeeze on a narrow screen, each
  commit's text starts right after the lines of its own row, long branch names end with "…" (full name on hover)
  and never hide the commit message. On a phone or a tablet, a commit opens in a sheet from the bottom instead of
  under the whole graph; the filter and the refresh button share one line.
- Fixed: deleting the workspace folder from the Files page (with the default files root it is just one folder
  among others) sent your whole workspace - every project, topic and memory - to the trash. The workspace and the
  folders that hold it can no longer be moved or deleted there.
- Fixed: the Files page could move or delete a topic folder while one of its sessions was running; like the
  sidebar, it now asks you to stop the session first.
- Fixed: a few unusual paths (an invisible control character, a broken link, a file where a folder was expected)
  gave a server error instead of a clear message.
- Fixed: when Claude changed your tasks while you were editing one on the Tasks page, saving could erase
  Claude's change. Both are now kept: your edit is applied on top of the file as Claude left it.
- Fixed: a task written by hand with an unexpected field (notes as a list, a number as a title) stopped the search
  from finding anything new - files, memories or tasks - until the task was fixed. Such fields are now read as
  text.
- Fixed: an import could set a topic's permission mode (for example "bypass permissions") or the order of your
  projects through the folder settings files of the export. These files are now refused, like Claude Code
  settings already were.
- Fixed: an import could write outside your workspace by following a link already in a topic (a link to a
  repository, say). Such files are now skipped.
- Fixed: an import whose file landed where a folder already was (or the other way round) stopped half-way with a
  server error. That file is now skipped and listed in the report; the rest is imported.
- Fixed: restoring a project or topic with a very long name (48 characters) next to a new one of the same name
  brought it back under a name that was too long, so it did not show in the sidebar. The restored name is now
  shortened to make room for "-restored".
- A shell job that prints a lot (logs, a download progress bar) no longer writes its whole output to a temporary
  file first: only the end of the output is kept, as shown in the history, so a chatty job can no longer fill the
  server's memory or `/tmp`. A program the job leaves running in the background (`nohup app &`) keeps running.
- If the closing line of the Harness block in the crontab was deleted by hand, saving or syncing jobs no longer
  removes your own crontab lines that came after it.
- Notifications from Shopify and GitHub: someone who captured one signed delivery can no longer make it appear again
  and again by resending it with a new delivery number - a replayed event is recognized as a duplicate.
- Two copies of the same event arriving at the same moment (a service retrying) no longer make the second one fail
  with a server error: it is simply counted as a duplicate.
- Telegram: when the bot could not delete the thread of an archived session (Telegram asked to slow down, the
  connection dropped, missing rights), the thread stayed in the chat forever. It is now retried at the next sync.
- Telegram: a long notification whose text contains `&`, `<` or `>` near its 700th character could be refused by
  Telegram (a symbol cut in half). Notifications are now always cut cleanly.

## 2.0.0-alpha.67 - 2026-10-18

- **Edit a stopped message**: stopped Claude too early? Click the pencil under your message (or right click / long
  press -> Edit): its text, quotes and attachments come back in the message box, ready to fix and send again.
- **New session from a message**: right click any message - yours or a reply (long press on a phone) - then *New
  session from this message*: a new session of the same topic opens with it already typed.
  [Show me](#show:msg-actions)
- Instant queue: **Edit** on the waiting messages puts them back in the message box at once, and the **×** that
  empties the queue acts at once too. Many attachments sit in a small strip of two rows that scrolls.
- **Short session titles**: a new session is named in a few words from its first message (greetings and "can
  you…" removed) instead of its first 60 characters, for sessions started from Telegram too; a title you typed or
  a rename is never replaced. Settings -> Claude can also let Claude write them, naming the subject (one quick call
  to the smallest model per new session, counted in your Claude plan: off by default).
- Coming back to a very long session after a break is cheaper: Claude's cache only lasts a few minutes (up to an
  hour), so when you write to a session idle for more than an hour with a big context (200k tokens by default),
  Harness first summarizes it and your message continues in a fresh thread from the summary. Threshold or Off in
  Settings -> Claude. [Show me](#show:idle-compact)
- New switch **Update Claude Code automatically** (Settings -> Claude, off by default): the server then installs
  Claude Code's stable release by itself when nothing has run for 10 minutes - never during a conversation, a
  queued message or a scheduled job - and goes back to the previous version if the new one does not start.
  [Show me](#show:claude-auto-update)
- **A command that runs out of memory no longer kills the session**: a heavy render or build that fills the RAM is
  stopped alone, Claude sees it and can try a lighter way. Each session and scheduled job may use at most 75 % of
  the RAM (`unit_memory_max` in config.json). The video skill explains how to assemble long edits with ffmpeg
  without filling the memory.
- Previews follow the files: when Claude rewrites an image or a video under the same name, its thumbnail, the HUD
  and the viewer show the new version. Media player: the speed and quality buttons open your device's own list
  (never cut off on a phone, works in full screen); video quality **Auto** prepares its lighter copy once you press
  play (or right away when the browser cannot read the original, like iPhone HEVC videos).
- A part that fails to display (a widget, a message, the file viewer, the HUD) shows a small "could not be
  displayed" line instead of taking down the whole page. A tab left open across an update reloads itself once.
  The app opens even when the browser blocks site storage. Huge diffs and texts no longer freeze the page.
- Sturdier server: an extension that hangs or quits while loading no longer keeps Harness from starting, one that
  never answers no longer freezes the app, and many widgets at once wait their turn. A turn always ends, even when
  a program Claude started in the background keeps running. Search, Telegram and turn-end notices survive an
  error; settings, secrets and scheduled jobs are written safely (power cut, two programs at once).
- Lighter server while Claude works (live checks, model list, the first screen after a pause).
- Safety of the Git page: a repository on the server can no longer make git run a program while the page reads it,
  and GitHub's rate limit or an odd answer no longer breaks the page. Each repository is listed once: the extra
  working folders of a clone (`git worktree add`) are counted on it; a card names its branch only when it is not
  `main`/`master`.
- Safety of the Infra page: a server written by hand into `infra.json` can no longer run a command through ssh
  options (it is ignored, and kept in the file to fix); an app published on a path of your Harness address never
  receives your Harness cookies nor sets them (its own cookies and logins still work); published folders never
  serve hidden files and system folders cannot be published. One provider's outage no longer stops the refresh.
- HTML page previews serve only the page and what it loads - never `memory.md`, `CLAUDE.md`, code or settings next
  to it - and end when you sign out. *Ask Harness* on a notification opens the session in plan mode: Claude changes
  nothing until you approve a plan, whatever the webhook's text says.
- Restoring a backup on a server already in use brings its scheduled jobs and extension code back turned off,
  keeps local MCP servers and Claude Code hooks aside, and says so in a notification; on a new server (a move)
  everything comes back as before.
- Two-step sign-in is harder to get around: someone who knows your password can no longer try Telegram codes
  from many addresses (codes pause for an hour after 20 wrong ones on the server - the Allow button still works),
  can no longer fill the waiting list to keep you out, and an Allow pressed by mistake no longer lets them in once
  you changed the password.
- **Settings -> MCP** hides more secrets: a header or environment value written in clear, a password or the query
  values of an address show as `•••` (values that look like secrets are also left out of the memory backup).
  **Connect** never leaves a Claude Code process behind, and a broken MCP settings file no longer stops the page.
- Smaller fixes: webhook signatures with odd characters, notification links, the Infra page with an endless
  hosting answer or a mistyped international domain, the thumbnail cache stays under
  512 MB, video copies in line, `maxxing doctor`'s Caddy fix keeps a copy and puts it back if the new
  configuration is refused.

## 2.0.0-alpha.66 - 2026-10-18

- Smoother on a phone, above all as an installed app: panels that slide up from the bottom (menu, task, forms,
  confirmations) close with a **swipe down** and slide away instead of vanishing; in a session, a **swipe from
  the left edge** goes back to the list. The bottom bar is slimmer ("Home" instead of a cut-off "Dashboard"),
  steps aside while you type, and no longer stays a few pixels too high after the keyboard closes or when you come
  back to the app (iPhone). Forms in a panel stay above the keyboard.
- On a phone, the menu (logo at the top left) now opens the pages that have no room in the bottom bar: Git, Infra,
  Extensions and your pinned pages (Git and Infra when they are turned on).

## 2.0.0-alpha.65 - 2026-10-18

- On new installations the **Git & GitHub** page is off by default, like the Infra page: turn it on in
  Settings -> Features. Nothing changes on a server where it is already set up; the git graphs in conversations
  work either way.

## 2.0.0-alpha.64 - 2026-10-18

- New **Settings -> MCP**: every MCP server Claude uses (Google Ads, Notion, a database...) in one list, with where
  it applies - every session or one topic, with a link to it - and its state: connected, to connect, error.
  **Add a server** by its address or command, for every session or one topic, with its keys taken from
  Settings -> Keys; **Connect** signs in to services that need it, right from the browser; **Remove**. Claude can
  do the same when you ask it in a topic (`maxxing mcp`). Servers follow a renamed topic and are kept in the
  memory backup. [Show me](#show:mcp)

## 2.0.0-alpha.63 - 2026-10-18

- How much of your Claude plan is used, always in view: two small bars at the bottom of the sidebar, under the
  health indicator - the current 5-hour window and the week, in % used as on claude.ai (orange from 70 %, red from
  90 %). Hover them for the reset times. The figures come with every Claude answer, so nothing extra is asked of
  Anthropic; usage elsewhere (claude.ai, another computer) shows up at the next answer. Hidden with an API key.
- Fixed: the plan usage in Settings -> Stats could fail to show its reset times.

## 2.0.0-alpha.62 - 2026-10-18

- Infra reads your domains wherever they are, without any key: for every domain, its registrar, its expiry date,
  who serves its DNS (OVH, GoDaddy, Namecheap, IONOS, o2switch, Gandi...) and who hosts its address (one of your
  servers, Vercel, Netlify, GitHub Pages, Shopify, Cloudflare...). **Domains -> Add a domain** watches any other
  domain you own, with the same expiry alerts. [Show me](#show:infra-domains)
- New providers on the Infra page, in beta: **Vercel** (projects, deployments, domains), **Netlify** (sites,
  deployments, DNS), **Supabase** (each project's database, Storage buckets and Edge Functions) and **GitHub Pages**
  (with the GitHub keys you already have). Add their key in Settings -> Keys; the page links to where each token is
  created.
- Fixed: a domain whose DNS zone exists at Hostinger but whose name servers point elsewhere showed the wrong DNS
  provider; the public name servers now decide. The Infra page links to its documentation, which lists every
  supported provider and what to do when yours is not there.

## 2.0.0-alpha.61 - 2026-10-18

- Two-step sign-in with Telegram (Settings -> Security or Settings -> Telegram): after the password, a new browser
  waits for your approval - an **Allow** / **Deny** message in the Alerts thread of your bot, with the IP, the
  browser and a code to type if the buttons do not answer. Trusted browsers skip it for 30 days. Telegram does
  not answer? On the server, `maxxing 2fa off` turns it off. [Show me](#show:twofa)
- Fixed: cards in two-column lists (Git repositories, Infra) left uneven gaps when their contents differed.

## 2.0.0-alpha.60 - 2026-10-18

- Infra: your other servers connect from the page. A Hostinger VPS that already accepts a key of this server is
  connected by itself; otherwise one click on **Connect** adds Harness's key to the VPS through your Hostinger key,
  and its sites and databases appear. Any other server: **Add a server** (if no key works, the window gives the one
  line to run there). A Hostinger VPS is named "VPS Hostinger"; rename or disconnect any server from its panel.
  [Show me](#show:infra-servers)
- The Infra page explains itself: a "How it works" box, and **What Harness reads** lists each source with the next
  step when something is missing (a key, a right of the Cloudflare token, a VPS to connect). The Servers tab shows
  one card per server with memory, disk and CPU in use and what runs on it. The page fits a phone screen.

## 2.0.0-alpha.59 - 2026-10-18

- New optional **Infra** page (Settings -> Features, off by default): every site, database, bucket, domain and
  server you have - on this server, on your other servers (over SSH), on Cloudflare (Workers, Pages, R2, D1, DNS) and
  on Hostinger (domains, VPS) - with its status, its links (domain -> server -> site -> app -> repository) and the
  project it belongs to. Addresses and certificates are checked every 15 minutes; a site going down, a certificate or
  a domain about to expire shows up in your notifications. [Show me](#show:infra)
- Ask Claude "put this folder online", "create a database for my app", "create a bucket", "add my other server": it
  now follows one standard recipe (command `maxxing infra`). A small site goes online at once at
  `https://<your address>/<name>/`, isolated from Harness; a database is backed up every night; passwords go to Keys.
- Conversations show sites, databases and domains live when Claude talks about them (with the Infra page on).

## 2.0.0-alpha.58 - 2026-10-18

- Git page: every GitHub token of your keys is used, whatever its name, so the repositories of every connected
  account show (and of tokens limited to a few repositories). The connected accounts are listed at the top (click
  one to filter), each repository shows which keys see it, and a key GitHub refuses is pointed out without hiding
  the others.

## 2.0.0-alpha.57 - 2026-10-18

- Git & GitHub is now a regular page: **Git** in the sidebar (shortcut G then B), on by default, to hide in
  Settings -> Features. It no longer goes through the Extensions page, which is back to your own extensions only.

## 2.0.0-alpha.56 - 2026-10-18

- Git as pictures: when Claude talks about a repository (branches, commits, what is not pushed), the conversation
  shows the real graph of that repository, read live; click a commit to see the files it changed.
  [Show me](#show:git)
- New optional extension **Git & GitHub** (Extensions -> Added extensions -> Add): every repository of the server
  and of your GitHub account, with your rights on each; click one to see all its branches and commits as a graph,
  the details of each commit and the open pull requests. Read-only. GitHub needs a `GITHUB_TOKEN` key.
- Ready-made extensions are now simply part of the app: **Add** shows one, **Remove** hides it, and they are
  updated with Harness Maxxing (nothing is copied into your workspace any more).
- Fixed: turning an extension on or off showed no message when it failed.

## 2.0.0-alpha.55 - 2026-10-18

- The Extensions page has two parts: **Your pages** (the ones Claude made for you in your conversations, with a
  button to ask for a new one) and **Added extensions**: ready-made extensions shipped with Harness Maxxing, added
  in one click, updated when a new version comes, removed to the trash. The first ones arrive with the next
  updates. From the server: `maxxing extensions list|add|update|remove`.

## 2.0.0-alpha.54 - 2026-10-18

- Sidebar: pinned extension pages are aligned with the other entries, with their icon at full size.

## 2.0.0-alpha.53 - 2026-10-18

- Connexxion is removed: it was a test build, released by mistake in alpha.50. It no longer appears in the
  sidebar or in Settings, and the public `/api/peer/v1/*` address is gone. Your pseudo (Settings → Profile) stays.

## 2.0.0-alpha.52 - 2026-10-18

- Extension pages: a pin button at the top of each page adds it to the sidebar, right below
  Extensions (click again to unpin). The Extensions entry now stays visible even when every page is pinned.

## 2.0.0-alpha.51 - 2026-10-17

- Scheduled jobs: a shell job can call `claude -p` - it runs with the same Claude account and Claude Code
  folder as your sessions (before, a script calling Claude had no credentials).

## 2.0.0-alpha.50 - 2026-10-17

- Connexxion: what another server writes can no longer make Claude change a topic's Claude settings, MCP
  servers, CLAUDE.md or memory.md.

- **Connexxion**: connect your Harness Maxxing with someone else's. One of you invites (a one-time code
  `XXXX-XXXX-XXXX-XXXX` and this server's address), the other joins, the first accepts, and you both compare a
  fingerprint. Then you discuss in one thread, with proposals the other accepts or refuses, typing and online
  indicators. Turn it on in Settings → Connexxion.
- **Agree, then let the agents work**: the AI condenses the discussion or drafts a plan with tasks for each side;
  any edit makes a new version and both of you must accept the same one. Either of you can refuse or stop at any
  step.
- **Whose quota**: run the agreed plan on your Claude quota, on theirs (they accept first), or shared - two
  agents, one per server, split the tasks and coordinate with each other. Daily budgets per connection, usage of
  each side, a log of everything. No Claude token ever leaves a server, and the other side's messages are never
  instructions for your AI.
- Also in Connexxion: send files (accepted first, checked by hash), share a skill or an extension (you read every
  file before installing; extensions arrive disabled), hand over a session, groups of several connections,
  read-only observers, pause, cut, and connections closed by themselves after 60 idle days.
- Narrow conversation columns: the message box no longer squeezes when a model switch is pending and plan mode is
  on - it shows only the next model and the plan icon (the full labels come back when there is room).
- **Your pseudo**: Settings → Profile - a name, a color and an emoji shown on your messages instead of "You", in
  Connexxion and in Telegram mirrors.

## 2.0.0-alpha.49 - 2026-10-17

- **Video quality**: big videos (1440p screen recordings, AV1 rushes, heavy exports) start fast. The player has
  a quality button - Auto, Original, 1080p, 720p, 480p. The server makes the lighter copy once, the video keeps
  playing meanwhile and switches at the same moment when it is ready. Auto plays a 720p copy only when the
  original is heavy. [Show me](#show:video-quality)
- **Faster playback**: the speed button of the video and audio player now opens a list from 0.5× to 4×, and the
  < / > keys go one step slower or faster.
- **Download is instant** for pictures and PDFs you are looking at (viewer, Files, previews): the file already
  shown is saved straight away instead of being downloaded a second time. Videos and other files still use the
  browser's own download, with its progress.
- **Right click on a picture, a video or a file in a conversation** (long press on Android): Open, Download, Quote,
  Copy path. Quote adds the file to your next message as one short line (its path, shown with a thumbnail):
  Claude opens the file only if it needs to, so a picture does not fill the conversation's context.
  [Show me](#show:file-menu)

## 2.0.0-alpha.48 - 2026-10-17

**Costs and tokens**
- Claude starts faster and sends a shorter prompt: its update check, telemetry and feature-flag download are skipped
  when a turn starts (0.87 -> 0.52 s to the first event, about 900 fewer tokens on every call). The one-hour prompt
  cache of subscriptions is unchanged.
- `maxxing sessions token-report`: where the tokens of your sessions go (context size per call, cache rewritten
  after an idle hour, the tools whose outputs fill the context) and what each compaction threshold would have saved.
  On this server: compacting at 400k saves 43 % of the re-read context, 45 % when long turns are compacted too, 56 %
  at 300k.
- Switching the model of a session with a big context asks first: the new model re-reads the whole conversation
  without cache once (on one server: 2 switches = 1 million tokens rewritten).
- Automatic compaction also works inside one long turn (many tool calls in a row), near the same threshold, instead
  of letting that turn grow up to the model's limit.

**Speed**
- Replies show up sooner: while Claude works, new messages and tool rows appear about 70 ms after Claude writes
  them (117 ms before), and the end of a turn - the Telegram reply, the notification, a scheduled job's result - is
  picked up in 0.14 s instead of 0.57 s (median, measured).
- Settings -> Stats shows how fast turns start (Claude ready, first answer). Without a proxy in front (Tailscale or
  local access) the app page is sent compressed. `maxxing doctor` warns about a small server without swap.
- The first page is about 9 % lighter (226 -> 205 kB compressed): the English texts are no longer downloaded by
  an interface shown in French.

**Look**
- The sign-in page takes your colors: the theme, accent and background you last picked are kept by the server, so
  the sign-in page and a browser that never chose one (new phone, private window) show them instead of the default
  dark blue. [Show me](#show:look)

**Conversations**
- A diagram opens like a picture: click it and it fills the file viewer (zoom, fullscreen, drag to move, ← / → with
  the other files of the conversation, its code under **Source**). [Show me](#show:diagram)
- Audio files named in an answer, or sent as an attachment, get a small player right in the conversation.
- Messages no longer show a copy button on hover (select the text to copy it; code blocks and diagrams keep theirs).
- In the file viewer, images and diagrams zoom with the mouse wheel alone, 5 % per notch around the pointer, and a
  zoomed view is moved by dragging it with the hand.
- The **+** key zooms in again in the file viewer (it never did; **=** and **-** worked).

**Security**
- A topic can have its own permission mode (topic menu -> Permissions), and so can a scheduled Claude job: put the
  topics and jobs that read web pages, e-mails or forwarded messages in a stricter mode. [Show me](#show:topic-permissions)
- `maxxing doctor` spots a Caddy site written by an older installer: `X-Frame-Options DENY` (PDF previews in Files
  stayed blank) or a 500 MB body limit (the app allows 2 GB uploads); the fix command reloads Caddy. New installs
  allow 2 GB through Caddy.
- New passwords need at least 12 characters (an existing shorter one keeps working), and wrong current passwords in
  the password-change form are slowed down and blocked like wrong sign-ins.
- Every page now tells the browser that the app, its widgets and the files it shows may not use the camera,
  location, payments or USB devices (Permissions-Policy); the microphone stays allowed for voice messages.
- Files the server keeps in its state folder (settings, sign-in status, notifications, session logs) are readable by
  root only; older ones are fixed at the next start.
- `maxxing doctor` says when Claude Code is behind its latest release (its own auto-update can be off), how big the
  skill list sent with every prompt is, and with `--deps` looks up known vulnerabilities of every installed package
  (osv.dev).
- KaTeX (formulas in diagrams) updated to 0.18 for a published security fix (GHSA-238p-pmpm-9mq7, low severity).
- Video tools install exactly the versions that were checked (a lockfile for Remotion) instead of the newest ones.
- The backup's secret scanner also recognises Stripe keys and webhook secrets, Google API keys, JSON web tokens and
  a password written next to its label (`password: ...`, `mot de passe : ...`), for example in `accounts.md`.
- "Protect the secrets" (Settings -> Claude, on by default): Claude's tools refuse to read or edit the server's
  secrets and the SSH keys, whatever the permission mode.

## 2.0.0-alpha.47 - 2026-10-17

- **`maxxing keys`**: list, read, create or update the keys of Settings -> Keys from the command line. A
  script that renews a token (a 24-hour shop token, a webhook secret it just created) saves it with
  `printf %s "$TOKEN" | maxxing keys set NAME`; scripts read keys as environment variables.

## 2.0.0-alpha.46 - 2026-10-17

- **Search (Ctrl+K) in big workspaces**: every `memory.md` and `CLAUDE.md` is always found - one big project
  full of files used to take all the room, and the other projects had nothing in the search. Each topic now gets
  its fair share of the other files; data files (.json, .csv, .xml, .svg) are left out.
- Lighter on the server: the files are walked every 10 minutes instead of every 30 seconds, and the walk stops
  at its limit. The search index shrinks at the update (on a large server: 448 MB -> 58 MB).

## 2.0.0-alpha.45 - 2026-10-17

- Installer: when Claude Code is already used on the server, it asks whether Harness Maxxing gets **its own
  Claude Code folder** (recommended - your setup is not touched) or shares the existing one. Fresh servers get no
  extra question, and re-running the installer keeps the first choice.

## 2.0.0-alpha.44 - 2026-10-17

- **Install next to a Claude Code you already use**: `CLAUDE_DIR=/root/.claude-harness` before `bash` gives
  Harness Maxxing its own Claude Code folder (skills, global instructions, conversations, sign-in). Your
  `~/.claude` stays as it is, and you bring skills over when you need them. Also `maxxing init --claude-dir`.

## 2.0.0-alpha.43 - 2026-10-17

- **Settings -> Updates**: every version of Harness Maxxing, newest first, with a search (it replaces the
  "All updates" page of the docs). "What's new" links to it.

## 2.0.0-alpha.42 - 2026-10-17

- **Drag a session to another topic** in the session list: drop it on a topic, or on any session of that
  topic. Same as "Move to another topic" (its history moves with it). Sessions that are working cannot move
  until they finish.

## 2.0.0-alpha.41 - 2026-10-17

- Sessions: a sideways trackpad swipe really scrolls the columns now, wherever the pointer is - the columns'
  snapping used to pull each small move straight back.

## 2.0.0-alpha.40 - 2026-10-17

- Docs: new page **All updates** (Settings -> Docs, and the member area) - every version, newest first. It is
  this changelog itself, so it is always complete.

## 2.0.0-alpha.39 - 2026-10-17

- **Smart updates.** Settings -> System now shows what the next update does to *your* server before you
  click - tested on a throw-away copy, nothing changed: each of your code changes carries over, is now
  included in the product, or must be adapted; edits of the interface files and extensions the new version
  no longer supports are listed too.
  - All compatible: **Update** does it all, then your extensions and changes are checked automatically and
    Harness applies the version's workspace novelties in a session.
  - Something to adapt: **Update with Harness** opens a session that adapts each change from what it is
    for, tests, then updates. Your current version keeps running until everything works.
  - After an update: "your extensions and changes work", or what stopped working with **Fix with Harness**.
- Customizations can carry a check (`maxxing custom save ... --check "<command>"`, `maxxing custom check`),
  run after every update. New commands: `maxxing update --preflight` and `maxxing update --verify`.
- Edits of the interface files no longer block an update: they are set aside, and Harness rebuilds them as
  an extension.
- Extensions declare the contract version they use (`"api": 1` in `manifest.json`).

## 2.0.0-alpha.38 - 2026-10-17

- **A clearer dashboard**: a new install shows Activity, Server, Today's schedule, Tasks and **Make it yours** -
  no more cards full of zeros or "Not configured". Before your first session, Activity shows where to start
  (first session, tutorial, starter projects); an empty day shows the next scheduled run. The other cards are
  one click away in **Edit layout** (Shopify shows up by itself once connected).
- **Make it yours** (last card): click an example - Shopify sales, website visitors, Stripe revenue, uptime,
  customer reviews... - and a session opens with the request already typed. Send it: Harness builds the widget.
- **Your pages**: a new page under Extensions explains page extensions (client file, order tracker,
  invoices...) with the same one-click examples. Delete it when you no longer need it.

## 2.0.0-alpha.37 - 2026-10-17

- **Starter pack**: add a pack as many times as you like - each time it is a new project (`ecommerce-2` for a
  second store...), with its own scheduled jobs (disabled).
- **Default projects** card in Settings -> Starter pack: **Put back** re-creates `general/inbox` and the `system`
  topics you deleted, without overwriting anything (`maxxing packs add basics` on the server).

## 2.0.0-alpha.36 - 2026-10-17

- Settings -> System: **Version** (updates) is now the first card.

## 2.0.0-alpha.35 - 2026-10-17

- **Reorder the session tree**: drag a project above or below another, or a topic within its project. The
  order is saved on the server, so it is the same on every device.
- Sessions: a sideways trackpad swipe now scrolls the columns wherever the pointer is (it used to work only
  below them).
- Settings: **System** and **Stats** moved to the top of the list, right after General.

## 2.0.0-alpha.34 - 2026-10-17

- Settings: the starter projects section is now **Starter pack**, at the bottom of the list (before Docs).
- Settings -> Notifications: the "Sources" card no longer sticks to the card above it.

## 2.0.0-alpha.33 - 2026-10-17

- **Starter projects**: ready-made projects for your kind of work - online store (code, orders, ads, social),
  affiliate site (website, blog, affiliation, google), content creator (scripts, video, stats), apps (template,
  hosting, app-1 to app-3), second brain (journal, knowledge, reading, ideas) and freelance business (clients,
  proposals, prospecting, admin). Each topic already knows the job and asks you a few questions at its first
  session; no fake data. Pick them at the first sign-in (install all, choose, or none), any time in
  **Settings -> Starter pack**, by asking in `system/harness`, or with `maxxing packs add`. An existing project is never
  overwritten, and their scheduled jobs are created disabled.
- **A lighter start** (new installs): `general/inbox` for quick questions, tasks and subscriptions, and `system`
  with three topics - `tutorial` (the 4 lessons in one topic, it remembers where you stopped), `help` (the
  product and the server) and `harness` (updates, widgets and extensions, starter projects). Existing servers keep
  their projects and topics as they are.

## 2.0.0-alpha.32 - 2026-10-16

**Costs and tokens**
- **Costs are counted right**: Claude reports a running total for the whole conversation, and it was added on every
  turn, so the cost shown on each session was far too high (on one server: 9,768 USD shown for 492 USD really spent).
  Each turn now counts only its own cost, and existing sessions are recomputed from their logs at the first start.
- **Automatic compaction**: when a turn ends with more than 400k tokens of context, Harness summarizes the session
  and continues in a fresh thread seeded with the summary (like Compact), before your next message - a note says
  so. Long sessions stop re-sending their whole history: about half the tokens on long work. Settings -> Claude
  changes the threshold or turns it off.
- Shorter tool outputs: Claude keeps at most 15,000 characters of a command's output (instead of 30,000), and the
  workspace CLAUDE.md gets a short "Saving tokens" section (cut long outputs, grep logs, shrink screenshots).
- Opening a session loads its last 100 events instead of 200 (half the data, older ones still load on scroll).

**Security**
- The app page only runs its own scripts (Content-Security-Policy); HTML widgets keep working in their own sandbox.
- Signing out now really signs that browser out: the server refuses its cookie afterwards, even a copy of it. Your
  other browsers stay signed in; changing the password still signs every browser out. Cookies still last 30 days.
- The service can run in a systemd sandbox (no new privileges, read-only kernel settings, no kernel modules, at
  most 2048 processes): new installs get it, existing ones with `maxxing harden` (undo: `maxxing harden --undo`).
  Claude sessions are not limited by it.
- Links opened from an HTML page shown in Files keep that page's sandbox.
- Uploads are limited to 2 GB each and refused when they would leave less than 1 GB free on the disk ("Not enough
  free disk space"); both limits are settings in config.json (`upload_max_mb`, `upload_min_free_mb`).
- Stripe, Shopify and GitHub notification sources refuse every event until their signing secret is set (a warning
  appears in the feed). The Telegram bot answers only the account that linked it.
- Optional signed updates: with `update_verify_signature` on, `maxxing update` installs only versions signed by a
  key you trust.

**Speed**
- Faster server pages: services, Trash and the version card answer in 3-4 ms instead of 25-50 ms; the dashboard
  in about 14 ms instead of 40-50 ms.
- The `maxxing` command starts about 5x faster (`maxxing --help` 450 -> 90 ms; every cron run benefits).
- Session logs are about 25 % smaller (Claude's start-up lists and thinking progress lines are no longer stored);
  `maxxing sessions compact-logs` slims existing logs the same way. The search index no longer keeps a large
  write-ahead file.
- A new turn right after the previous one ended starts up to 0.5 s sooner.
- **Two sessions per column (grid)**: with several sessions open, the new grid button at the top of the Sessions
  page stacks them two by two (four sessions = a 2x2 grid), or drag a column onto the lower part of another, or use
  "Put under the column on the left" in its menu. Only the session you clicked shows its full message box; the
  others keep a slim "Write..." bar that opens it. Drag the line between two stacked sessions to share the height,
  double-click it to split evenly; the button (or "Give it its own column") puts them back side by side.
- **Conversations stay at the bottom**: when you are reading the latest message, it no longer slides under the
  message box when the box grows (several lines, waiting messages, a stacked session's box opening), when you move
  the line of the grid or resize the window, and a session that changes place (moved, stacked, a layout picked)
  no longer jumps to the top of its conversation. Only scrolling up yourself leaves the bottom.
- **Ready-made layouts**: with two sessions open or more, hold the mouse button down on the grip of a session (the
  dots left of its title): small layouts show up (side by side, 2x2, one big + two stacked...), click the zone
  where it should go and the others fill the rest. Or drag the session by its grip: a layouts bar slides down at
  the top, drop the session on a zone. Resting on the grid button at the top shows the same layouts for every open
  session; with the keyboard, **...** menu > **Layouts...**.
  Each layout is named (side by side, grid, main on the left / right...), every open session gets a place, and only
  the layouts that fit your screen are offered.
- **Delete a message that got no answer**: right-click a message you stopped before Claude answered (or use the
  bin next to it, also on a phone) and pick **Delete this message**: it leaves the conversation with its "Stopped."
  line, and **Undo** in the notice brings it back. Claude's own memory of the session is not changed.

## 2.0.0-alpha.31 - 2026-10-16

- **Buttons react instantly**: plan mode, notifications, favorite, archive, model and rename of a session, "mark all
  as read" in notifications, and the switches of Settings (extensions, keys, Telegram, Claude, voice,
  notifications) change as soon as you click; if the server refuses, they come back with the error message.
- **Claude plan usage works with the long-lived token**: the quota (dashboard widget, Settings -> Statistics) no
  longer says `no_oauth_credentials` on a server signed in with `claude setup-token`. When Anthropic asks to wait
  before the next reading, the last values stay shown with the time of the next reading, and every other case is
  explained in a sentence instead of an error code.
- **The logo follows your accent color everywhere**: the loading screen no longer fetches (and may flash) the blue
  logo first, and the installed app (its icon and launch screen), the iPhone home-screen icon, the "Claude
  finished" notifications and the offline page now use your accent instead of blue.
- **A sharp logo**: redrawn as a vector, it stays crisp at every size and on every screen (sidebar, loading screen,
  browser tab, installed app), with rounded corners everywhere except where the phone cuts its own shape (Android,
  iPhone home screen).
- **No more zoom on phones**: tapping a field (the sessions search, the file viewer filters, the cron editor's
  command, the code editor...) no longer zooms the page on an iPhone, double-tapping a button no longer zooms
  either (pinch-to-zoom still works), and on Android the keyboard resizes the page instead of covering it.
- **Easier to tap**: the small "×" buttons (attachments, task labels, backup patterns) and the task column
  selector have a larger touch area. Every page and its menus, dialogs and sheets were checked at four phone and
  tablet sizes: nothing overflows the screen.
- **Every page checked for speed**: each page now asks for its data as soon as you point at its link in the
  sidebar (or tap it), and while its code downloads instead of after. On a mid-range phone (measured with a 4x
  slower processor):
  - a folder of 1 500 files opens in 1.7 s instead of 4.5 s: the list shows its first rows at once and the
    next ones as you scroll;
  - **Settings -> General** opens in 1.2 s instead of 1.8 s (the font previews load one by one after the page
    is shown, and the time zone list is only built when you open it), and switching to Settings from another
    page takes half the time;
  - the dashboard shows its cards as soon as its data arrives, and the whole grid is in place in about half a
    second instead of more than one.
- **Shorter entrance animations**: dashboard cards, settings cards and the app's first appearance animate
  faster, and the sessions list does not replay its intro every time you come back to it.
- **A slow widget no longer holds the dashboard**: after 1.5 s the dashboard shows the other cards and that one
  fills in when it is ready. HTML widgets (games, canvases) no longer restart each time the dashboard refreshes.
- **Smoother conversations while Harness writes**: a running answer now only redraws the conversation, not the
  message box and the column around it, and the sessions list updates its counters at most every 2 seconds.
- **Fewer requests**: data the server already sends live (sessions, tasks, scheduled jobs...) is no longer
  reloaded every time you come back to the tab (only after a minute away), the notifications page makes one
  request instead of two, and the documentation search makes one request instead of 24.
- **Thumbnails can no longer slow everything down**: opening a folder full of new photos prepares at most 3
  thumbnails at a time, without delaying the rest of the app. Large folders also list faster on the server.
- **Extension pages open instantly the second time**: their code is downloaded once and reused until the file
  changes.

## 2.0.0-alpha.30 - 2026-10-15

- **Install the app from the account menu**: **Install app** (the person icon at the bottom of the sidebar) is
  always there now: one click in Chrome and Edge, and the exact steps for Safari on a Mac (Add to Dock),
  Firefox, iPhone and Android otherwise. **Settings -> General -> App** explains it too, with a QR code to open
  the app on your phone and add it to the home screen.
- **Faster app**: after each update the app downloads about 4 times less before it is ready (fonts,
  translations and code coloring now load only when needed), and open conversations and session lists put less
  load on the server. A font other than the default may show a plain font for a moment the first time it is used.
- **Conversations open sooner**: the app asks the server for the first screen while it is still starting, and a
  long conversation shows its last messages first, the earlier ones right after (on a mid-range phone, a
  300-message conversation shows in 3.0 s instead of 3.8 s). Session lists and folders answer up to twice as fast.
- **Lighter over Tailscale or local access**: the server now compresses its answers itself when no domain proxy
  does it (the sessions list: 175 kB -> 13 kB).
- **Sessions list: Projects / Sessions**: one small button at the top switches between the sessions grouped by
  project (as before) and every session in one list, most used first - one line each, the title and its topic.
  The old "Hidden" layout is that list now.
- **Lighter list header**: the filter hides behind a magnifier (click to search, Esc to close), and the
  Favorites block only shows once you have a favorite.
- **Smooth sessions list**: switching Projects / Sessions, opening the search and a Favorites block appearing
  are animated like the rest of the app.
- **Badges fade out**: a counter that reaches 0 (finished, running, notifications) shrinks and fades out instead of
  vanishing, and pops in when it appears.
- **A column left alone fills the page again**: close the other columns and the last one takes the whole width,
  even if it was resized; its width comes back when you open a second column.
- **Diagrams in answers**: Claude can explain with a small diagram (flowchart, sequence, states, timeline...)
  drawn right in the conversation, in the colors of the light or dark theme, with Enlarge, Show the code and
  Copy. The drawing library is only downloaded the first time a diagram appears.
- **Local files always clickable**: the workspace instructions now ask Claude to cite every local file, image or
  video by its full path (a link to the file viewer, with a thumbnail for media) and to keep the files it wants
  to show inside the files root rather than in `/tmp` (see the upgrade note).
- **The assistant is now called Harness** in the interface and on Telegram: "Ask Harness…", "Message Harness…",
  "Harness has finished", "Harness prompt" for scheduled jobs, the *Ask Harness* button under notifications.
  "Claude" stays where it means the underlying account and CLI (Settings -> Claude, sign-in, subscription usage).

## 2.0.0-alpha.29 - 2026-10-15

- **Security hardening: sign-in**: after 8 wrong passwords an address is blocked for 15 minutes, even with the
  right password. When many addresses fail at once, sign-in slows down for everyone (retry after a few seconds).
- **Security hardening: files**: files opened in the browser never run scripts (only images, audio, video and
  PDF are shown as they are). HTML page previews never reach hidden files; a page saved directly in the files
  root or the home folder is shown alone, without the files next to it - put it in its own folder.
- **Security hardening: the rest**: webhooks refuse requests over 1 MB right away, dashboard widgets only reach
  their own extension, imports skip Claude Code settings and hooks, more environment names are reserved for
  Keys, and the server sends its own security headers.
- **Quote Claude's answers**: select text in a reply and click **Quote** - the passage goes into a card above
  the composer (several quotes stack, each removable) and is sent as a quote before your message, then shown
  as a quote block in the conversation. Works in side-question answers and on phones too.
- **Finished badge in green**: the counter of finished sessions is no longer solid blue - it is a
  see-through green (the running one stays in your theme color).
- **Click a badge to see those sessions**: a click on the running or finished counter (sidebar, tab bar,
  or a project / topic of the session tree) shows only those sessions in the tree, unfolded, with
  **Open all** and **×** to come back to the whole tree. Your open columns stay as they are.
- **The column resize handle no longer covers the scrollbar**: it sits just past the right edge of each
  column, and only a thin line lights up when you point at it.

## 2.0.0-alpha.28 - 2026-10-15

- **Notifications feed**: one place for what happens, instead of chat messages - a panel next to the dashboard
  widgets (bell + unread count; a page with every event of the last 30 days, filters, mark all read).
  Cron runs (failures one by one, successes folded), updates and sign-ins arrive by themselves.
- **Webhooks**: connect Stripe (sales, refunds, failed payments), Shopify (orders, refunds, stock), GitHub
  (failed workflows, PRs, releases) or any tool sending JSON - Settings -> Notifications -> Add a webhook, with
  the steps for each service and signature checks.
- **From any script**: `maxxing feed post "Title" --level warning --source mail` - ask Claude "notify me when…"
  and it sets it up.
- **Telegram thread "Notifications"**: the bot posts there by itself (no Claude, instant), per-source rules
  (auto by level, off, silent, rings), with **Ask Claude** and **Open** buttons under each message.

## 2.0.0-alpha.27 - 2026-10-15

- **Documentation brought up to date**: the welcome page and the README list everything added lately (file
  viewer, plan mode, HUD, side questions, list layouts, favorites, project emoji, moving a session, looks).
- **The help topic knows every page**: `system/help` now also answers from Customizing, Import, Tools and
  License, with up-to-date summaries (the update refreshes its page list).

## 2.0.0-alpha.26 - 2026-10-15

- **Move a session**: click the project / topic under a session's title and pick another topic. The session
  moves in the list, keeps its conversation and continues in the new topic's folder (once Claude has finished).

## 2.0.0-alpha.25 - 2026-10-15

- **Project emoji next to the project name**, not instead of it: `🛒 acme/blog · Launch plan` in Telegram threads,
  `🛒 acme / blog` in the "Where?" buttons of a new Telegram chat and in the sessions list labels.

## 2.0.0-alpha.24 - 2026-10-15

- **An emoji per project**: the project's **…** menu -> *Set an emoji…*. It shows before the project in the
  sessions list, the labels of Favorites / Recent / Hidden, and in Telegram.
- **Telegram threads show the project**: `🛒 blog · Launch plan` with an emoji, `acme/blog · Launch plan`
  without. Existing threads are renamed once after the update (Telegram shows a small "renamed" line).

## 2.0.0-alpha.23 - 2026-10-15

- **List options**: the Favorites / Recent choices are clear checkboxes (an empty box when off); the same for
  every checkbox menu. The Hidden layout keeps one sort button (no separate reverse button).

## 2.0.0-alpha.22 - 2026-10-15

- **Three layouts for the sessions list** (button at the bottom of the list): **Vertical** (the tree, with
  Close all / Open all), **Horizontal** (projects, then a project's topics, then a topic's sessions, with a
  button back to the projects) and **Hidden** (only the sessions, labelled with their project / topic, sorted by
  recent activity, A → Z or creation date).
- **Favorites and Recent**: blocks at the top of the list, switched on in the list options. Add a session to
  your favorites from its **…** menu - favorites are the same on every device.

## 2.0.0-alpha.21 - 2026-10-15

- **Open in Files** (file viewer) now opens a new tab on a computer, like **Edit**; the viewer stays open.

## 2.0.0-alpha.20 - 2026-10-15

- **Edit from the file viewer**: text files (markdown, txt, code, CSV, HTML) have an **Edit** button that opens
  them in the Files page, straight in the editor - in a new tab on a computer.

## 2.0.0-alpha.19 - 2026-10-15

- **File viewer**: a folder written with a final slash (`.../report/`) stayed on a loading placeholder - it
  now opens. A path that does not exist, or is outside the files root, says so instead of loading forever.
## 2.0.0-alpha.18 - 2026-10-14

- **File viewer**: files clicked in a session open in a viewer you can put fullscreen. **← / →** (or a
  swipe on a phone) go through every file of the conversation - pictures, documents, code, anything.
  Folders open as a grid with thumbnails; *Parent folder* goes up.
- **More files shown as they are**: CSV / TSV as a sortable, filterable **table**, HTML as the **real page**
  (with its images and scripts, isolated from your session), **archives** (zip, tar, gz) list their
  contents, **fonts** show a specimen, **TIFF** pictures are converted, **PDF** thumbnails in the grid.
- **Files page**: ← / → now go to the previous / next file of any type; markdown, CSV and HTML have
  Preview / Edit / Split; a fullscreen button opens the viewer.
- With a domain, PDF previews showed a blank frame: fixed (the update adjusts your web server setting).

## 2.0.0-alpha.17 - 2026-10-14

- **Tinted background**: Settings -> General -> Background: keep neutral greys or take a shade of your accent
  color (dark + blue = a bluish dark, light + green = a soft green light...).
- **Many more fonts**: 23 interface fonts grouped by style (modern, with character, rounded, serif, easy to
  read, monospace) and 11 code fonts, all bundled and only loaded when chosen.

## 2.0.0-alpha.16 - 2026-10-14

- **Accent colors that match the logos**: each of the six accents now has the hue of its mascot (blue,
  orange, purple, green, yellow, red), tuned for readable buttons in the dark and light themes; the color
  names follow (Clay -> Orange, Violet -> Purple, Amber -> Yellow, Rose -> Red).

## 2.0.0-alpha.15 - 2026-10-14

- **Ask without interrupting**: a message sent while Claude works waits in its card; besides **Steer** and
  **Edit**, **Question** now asks it on the side - Claude answers about the session (where it is at, why it
  did something, what is left) without stopping its task. The answer opens in a larger panel above the
  composer that you close with its ×; it is not added to the conversation.

## 2.0.0-alpha.14 - 2026-10-14

- **Open all / Close all** shows "Close all" as soon as anything is open; "Open all" only when every
  project is folded.

## 2.0.0-alpha.13 - 2026-10-14

- **Plan mode**: Claude first explores and proposes a plan, and changes nothing - no file written, no
  command that modifies anything - until you validate it. Answer to adjust the plan as many times as
  you like, then click **Validate**. Turn it on with the plan button of a session header, or
  tick **Plan mode** when you start a new session. The HUD can validate the plan too.
- **Smoother Settings**: the highlight of the menu slides to the section you open, and its cards rise in one
  after the other.

## 2.0.0-alpha.12 - 2026-10-14

- **Settings -> Features**: every optional feature in one page - HUD mode, "notify me when a session
  finishes", web conversations in Telegram, the Claude plan usage widget and presentation mode by default.
- **Open all / Close all** at the bottom of the session tree: unfold or fold every project and topic at once.

## 2.0.0-alpha.11 - 2026-10-14

- **The logo takes your accent color**: six colors (blue, orange, violet, green, amber, rose), each with its
  own version of the mascot in the sidebar, on the sign-in page, the start-up screen and the browser tab.
  The teal and graphite accents are gone (if you used one, you are back on blue).
- **Choose your fonts**: Settings -> General -> Appearance -> Font (Inter, Geist, IBM Plex Sans, Nunito Sans,
  Atkinson Hyperlegible or your system font) and Code font (system, JetBrains Mono, Fira Code, Geist Mono).
  All fonts ship with the product: nothing is loaded from the internet.

## 2.0.0-alpha.10 - 2026-10-14

- **HUD mode**: a small floating window for one session - the prompt, the last three steps of Claude
  and its answer. In Chrome and Edge it stays on top of all your apps and you can move it
  anywhere (a second screen too); other browsers open it in a small window. **Share my screen** attaches
  a capture of your screen to each message you send from it, so Claude sees what you see - and can
  answer with that capture annotated (arrows, boxes) to show you where to look. While Claude works you
  see what it is doing; when it is done, its answer and its images (‹ › to go through them) appear right
  in the HUD. Turn it on in Settings → General, then click the HUD button of a session.
- **Smoother sessions page**: a new session slides into the list, a deleted or archived one fades away,
  and the others glide to their new place (also when the most recent session moves to the top). Opening,
  closing or moving a column works the same way: the other columns slide over instead of jumping.
- **Images open much faster**: a big image is shown at once from its thumbnail, then from a light version
  (a 4.6 MB photo: 0.1 s instead of 2.2 s on 4G, about 20x faster); the original loads quietly right after,
  so zooming stays instant. Media in a conversation are prepared by the server as soon as the message
  arrives, hovering a picture already starts loading it, and files you open again from the Files page
  come from the browser cache.
- **A real video and audio player** in the colors of your theme: poster image, big play button, progress
  bar with what is loaded, volume, speed (0.75x-2x), picture in picture, full screen and keyboard
  shortcuts once you click it (Space/K, arrows, J/L, 0-9, M, F).

## 2.0.0-alpha.9 - 2026-10-14

- **New logo**: the Harness Maxxing mascot (in the sidebar, sign-in page, start-up screen, browser tab,
  offline page and the installed app icon). The browser-tab icon no longer changes with the accent color.

## 2.0.0-alpha.8 - 2026-10-14

- **One search for everything**: Ctrl/⌘+K now searches the sessions (titles and messages), the memory,
  the tasks and the content of the workspace files, with the best matches first and the matched words
  highlighted. Words can be in any order, the start of a word is enough and accents do not matter -
  and it answers in a few milliseconds. The separate search button of the Sessions page is gone.
- **Steer Claude while it works**: a message sent during a turn waits in the queue; **Steer**
  interrupts the turn and gives it to Claude right away - it keeps what it has done and continues
  the task with your new instructions, without starting over. **Edit** puts the waiting messages back
  into the composer to change them first.
- **Fold buttons where you expect them**: the sidebar fold button is always at the bottom; the
  session tree folds from its top left corner and leaves a slim rail to unfold it.

## 2.0.0-alpha.7 - 2026-10-14

- **Safe on a server that is already in use**: the installer first looks at the server (other
  services reachable from outside, a web server on ports 80/443, an active firewall, Docker, other
  scheduled jobs, an older Node.js, an existing Claude Code setup, other Telegram bridges) and says
  what it will do differently before changing anything. `curl -fsSL https://get.harness-maxxing.com | bash -s -- --check`
  only shows that report. On such a server:
  - the firewall is not turned on when other services are exposed or Docker runs (an active ufw is
    kept, only the needed ports are added); `FIREWALL=1` forces it as before;
  - nginx / Apache keep ports 80/443: Caddy is not installed and the reverse-proxy block to paste is
    saved in `<state>/reverse-proxy.conf`;
  - **the server clock is never changed** (`system_clock = keep`): jobs still run at the times you
    pick in your own time zone (their crontab lines check the schedule in your zone, daylight saving
    included);
  - an older Node.js stays in place, Harness Maxxing gets its own in `<state>/tools/node`;
  - a busy port 8787 moves to the next free one; an existing fail2ban SSH jail and automatic-update
    settings are kept;
  - `maxxing uninstall` lists what the installer changed (firewall, time zone).
- **Faster interface on Windows and Mac**: the sign-in check starts in `index.html`, in parallel with the
  JavaScript download, and a logo splash is painted before any script runs; the command palette, shortcuts,
  install dialog and guided tour load when the browser is idle instead of before the first paint; the
  framework code is split into stable vendor chunks (a release that only touches app code keeps them cached);
  code highlighting ships 17 grammars instead of 37 (-25 % on the Markdown chunk); no more `backdrop-filter`
  blur anywhere (costly on Windows/Intel GPUs, soft text); live-update invalidations are batched; page chunks
  and the sessions list are prefetched when idle; long file lists skip off-screen
  rows (`content-visibility`); the conversation scroller is layout-isolated.
- **The browser-tab icon and the start-up logo take your accent color.**
- **Smaller downloads**: every JS/CSS file ships pre-compressed with Brotli (served to browsers that accept it,
  ~18 % smaller than the proxy's gzip) and the Inter font is preloaded.
- **No double start after an update**: a new version found waiting when the page loads is activated silently;
  the page used to reload a second time and replay its start-up.
- **Light animations**: on the first load the sidebar and its entries assemble themselves; pages fade in on
  navigation; dashboard widgets arrive one after the other; projects, topics and sessions in the tree rise in one after the other and unfold when opened;
  a session that opens cascades its last messages and new messages rise as they arrive. Transform/opacity
  only, switched off by the system "reduce motion" setting.
- **Change many tasks at once**: Ctrl/⌘ + click several cards (or tick the round box on a card, a
  column or a group) and use the bar that appears to set their status, priority, due date,
  project or labels, or to delete them. Drag a selected card to move the whole selection.
- **Know when Claude is done**: Settings -> Notifications turns on a notification when a session
  finishes (with an optional chime); unread counters are now round and can pulse.
- **Move files by drag and drop**: drop a file or folder onto another folder or onto the breadcrumb;
  files dropped from your computer onto a folder go straight into it.
- **Second brain cleaner**: Settings -> Memory sets a maximum length for every memory.md (200 lines
  by default) - the nightly clean-up and the new **Clean now** button compact and reorder the files
  above it; the page lists every memory file with its size.
- **Stats**: Settings -> Stats shows your Claude plan usage and the tokens of each
  project, topic and session, with a per-day chart.
- **Right context gauge**: the session gauge measures against the real context window of the model
  in use, as Claude reports it (1 million tokens for the current models instead of a fixed 200 000),
  so it no longer turns red too early - and when you switch a session to another model, it shows
  that model's window before you send.
- **What's new**: after each update, a short note tells you what changed (also in Settings -> System).
## 2.0.0-alpha.6 - 2026-10-14

- **Licenses**: install with `curl -fsSL https://get.harness-maxxing.com | bash` and the license key
  from your email - no GitHub account or token any more. Every version is a **signed archive**
  (ed25519, checked before anything is installed); `maxxing update` downloads it and installs it
  exactly as before (customizations carried over, rollback). New `maxxing license
  status|check|activate|release|ping`; Settings -> System shows the license; the doctor checks it.
  A license works on a set number of servers; `maxxing license release` frees one before moving.
  Installed servers keep working even when updates end. Once a day the server sends its version,
  whether the service runs and a few health codes (never files, prompts or keys) - see
  docs/user/23-license.md.

## 2.0.0-alpha.5

- **Renamed Harness Maxxing** (was Claude Maxxing, then briefly Agent Maxxing) everywhere you see it (UI, installer, CLI, Telegram, docs, skills).
  Technical names are unchanged: service `claude-maxxing`, `/opt/claude-maxxing`,
  `/var/lib/claude-maxxing`, the `maxxing` command.
- **Tools installed with the product**: zip, unzip, jq, ripgrep, ImageMagick, poppler-utils,
  Node.js 22 and **Remotion** (prepared once, shared by every video project; `install.sh --tools`
  re-runs it). New commands `maxxing video new|status` and `maxxing pdf IN.html OUT.pdf`.
- **Reliability fixes from an external audit** (thanks to FEUAZUR, PRs #1, #2 and #4 - integrated
  selectively): a damaged `config.json` / `secrets.json` no longer breaks the UI nor gets overwritten
  (a copy is kept, doctor reports it); atomic writes keep file permissions; the update token never
  appears in the process list; password checks no longer block the server; no update lost for a slow
  browser tab; uploads with the same name at the same time no longer collide; a refused message keeps
  its text and attachments, sending is blocked while an upload failed, drafts survive leaving the
  session; the task editor keeps an edit that failed to save; file names with `%` open; stale searches
  are cancelled; the trash shows load errors with Retry; more image/video/audio types previewed.
  Claude settings show "Claude Code default" when no model is chosen; the token tooltip details cache
  reads and writes; Claude tuning variables (effort, thinking, caching…) reach systemd-run turns.
- **Scrapling at install + skill `web-scraping`**: static, JavaScript and protected pages to
  Markdown / CSV / JSON (`scrapling extract …`, `scrapling-python script.py`), results saved in the
  topic, polite by default. No MCP server (it would cost context in every session).
- **Server hardened at install**: automatic security updates, fail2ban for SSH (1 h ban after 5
  failures) and a firewall (ufw) letting in only SSH (detected ports), 80/443 or Tailscale - a dev
  server Claude starts on 0.0.0.0 is no longer exposed. `FIREWALL=0` skips the firewall;
  `install.sh --secure` applies it to an existing server; `maxxing doctor` warns when missing.
- **New skills**: `video-motion-design` (Remotion videos), `pdf-document` (HTML -> PDF),
  `image-edit` (ImageMagick / ffmpeg recipes), `seo-audit` (real checks + prioritized report).
- **Import from another agent** (onboarding step 3, Settings -> Import, `maxxing import`): copy a
  prompt into Hermes, Claude Code, OpenClaw or any agent, drop the zip it makes - projects, topics,
  memory, skills, to-dos and recurring jobs arrive. Preview first; nothing is overwritten (memory
  merged in an "Imported" section, other files saved next to the existing ones); files with keys
  are refused; then Claude finishes the job (tasks, jobs, keys to add) in a session.
- **Trash with restore**: Settings -> Trash lists everything deleted - files, folders, topics and
  projects (with their sessions) and sessions - with **Restore** (back where it was, or next to it if
  the name is taken), *Delete forever* and *Empty the trash*; items older than 30 days are removed
  automatically. Deleting a session now moves it to the trash instead of erasing it.
- **Telegram threads = open sessions**: the bot chat now mirrors the Sessions page. Every open
  session (the ones you talk to - not cron runs - not archived, active in the last 30 days, at most
  50) has its own thread `<topic> · <title>`; renaming a session renames it, **archiving** a session
  deletes its thread (the conversation stays on the server), un-archiving brings it back, `/close`
  in a thread archives its session and deletes the thread (a thread deleted by hand comes back the
  next time the session is used). Write in the main chat (or create a thread) to
  start a new session: the bot asks which topic (default `general/inbox` after 5 minutes). `/new` in
  a session thread opens a sibling session with its own thread; `/sessions` lists the open ones.
  Kept in sync automatically (a few seconds after any change, and every 10 minutes) - no cron.
  Settings -> Telegram -> *Keep a thread for* (7 / 14 / 30 / 90 days). Existing chats are migrated on
  the first start: each topic's thread is kept for the session Telegram used there (history stays),
  the other topic threads and "General" are deleted.
- **Web conversations on Telegram**: what you write in the web UI and Claude's answers are copied
  into the session's thread, silently; the session's bell makes its answers ring on the phone
  (Settings -> Telegram -> *Show web conversations in Telegram*, off by default).
- The Telegram icon next to sessions is gone (every session is on Telegram now); the cron clock stays.
- Telegram live status: the final summary could be overwritten by a last "working…" update.
- Installer: Claude Code failed to install after `sudo -i` from a non-root account (Anthropic's
  installer refuses to run under sudo) - it is now installed for root on purpose, retried once, and
  a failure shows the installer's output and the likely cause (network, country, disk).

## 2.0.0-alpha.4 - 2026-10-12

- **Installed app on phones**: no more empty band under the bottom tabs (the home-indicator inset was
  added in full under a 60 px bar); the tab bar is a bit slimmer, its colour reaches the screen edge,
  and the mobile conversation view is anchored to both edges of the screen.
- **Today's schedule widget** (built in, on by default): the day of your scheduled jobs on a
  00:00 - 24:00 line - one row per job, runs done (green / red), runs still to come, the one running
  and a "now" line. Existing dashboards get it at the end (drag it where you like). New Card block
  `timeline` that extensions can use too (bookings, deliveries, shifts...).
- **Built-in Shopify widget**: connect a store with `SHOPIFY_STORE` + `SHOPIFY_ADMIN_TOKEN` (Settings ->
  Keys) to see revenue today and over 7 days (with the change vs the week before), orders today,
  orders to ship, a 14-day revenue chart and the latest orders (Admin GraphQL, read-only, cached 2 min).
- **Customizations kept by updates**: changes to the product code are recorded as customizations
  (`maxxing custom save "title" --why "reason"`, listed in `<workspace>/CUSTOMIZATIONS.md`, patches
  in `customizations/`, included in the backup and re-applied on a new server). `maxxing update` now
  auto-saves unsaved edits, replays customizations onto the new version, and on a conflict changes
  nothing (exit 3: Claude adapts them in `system/update`, then `maxxing update --resume`); a version
  that does not start is rolled back (exit 4); `maxxing update --rollback`. The code clone gets a local
  git identity and `core.editor=true`, so a rebase finished by Claude without a terminal just works. Settings -> System shows
  customizations and a pending update. New skill `maxxing-customize`, doc "Customizing".
- **HTML widgets**: a widget can be a free-form `widget.html` (games, canvas, custom drawings) drawn
  in a sandboxed frame (no access to the app, its cookies or its API), with a bridge to its own
  `api.py` (`maxxing.api`), `maxxing.resize`, the theme and its colours as CSS variables. Example:
  `examples/extensions/snake-widget/`. Docs and the `maxxing-extension` skill updated; Claude no
  longer sends users to the product's authors for things an extension can do.

## 2.0.0-alpha.3 - unreleased

- Page extensions in the sidebar: an **Extensions** entry opens the list of extension pages (`/x`);
  pin a page (Settings -> Extensions -> "In the sidebar", or the pin on that list) to give it its own
  sidebar entry. `PATCH /api/extensions/{id}` accepts `pinned`.
- Telegram status message made compact: one header line, then a quote with the current task
  (`◐ 2/5 …`) and the last 3 steps cut to their first 42 characters; the final summary folds the
  steps into an expandable quote.
- Web: no more "New version available" toast. A build waiting at page load is applied right away;
  otherwise a discreet line in the sidebar ("New version - reload" / "Update available") and a dot
  on the Settings tab on mobile.
- Onboarding / Settings -> Claude: the subscription token is generated over SSH on the server itself
  (Claude Code is already there) instead of installing Claude Code on another computer.
- `maxxing backup status` no longer lists the always-included patterns twice.
- **Fix: local voice transcription failed on every message** with Python 3.12+ (PyAV 19 removed an
  argument faster-whisper 1.2 uses). PyAV is pinned below 19 in the `voice` extra; a test now
  decodes real audio.
- `maxxing doctor` warns when the domain goes through the Cloudflare proxy (the server cannot see
  visitor IPs: sign-in alerts and login throttling). `HEAD` requests on UI pages answer 200 (uptime
  monitors).
- Fix: restarting the service (update, Settings -> System) took 90 s and ended with a SIGKILL
  whenever a browser tab was open - live connections kept the server waiting. Graceful shutdown is
  now limited to 3 s (`TimeoutStopSec=15` in the unit of new installs).
- **Security fix**: the server log (journal) contained the Telegram bot token - the HTTP client
  logged every Telegram API URL. HTTP client logs are now at warning level and every log line goes
  through a secret redaction filter (Telegram, Anthropic, GitHub, Groq/OpenAI formats).
- Web: while the server restarts (update, reboot) a pill says "The server is restarting -
  reconnecting…" then "Reconnected"; data requests are paused meanwhile instead of turning into
  errors with Retry buttons, and everything refreshes on reconnection.
- Fix: Settings -> System -> Version always said "Latest version unknown" on a private repository
  (the check did not use the update token). New **Check now** button and "checked … ago".
- Telegram: a live status message while Claude works - Claude's task list (☑ ◐ ☐) and each step
  (⋯ running, ✓ done, ✗ failed) with a timer, edited in place, then folded into a one-line summary
  with the steps in an expandable quote. Quick answers get no status message. New default reply
  mode `progress`, also on existing installs unless "Final answer" was explicitly chosen.
- Telegram: "typing…" is refreshed every 4 s (it used to blink) and falls back to the main chat
  when Telegram refuses chat actions in a thread (errors were silently ignored).

## 2.0.0-alpha.2 - unreleased

- Installer: new look (logo, live spinner and timer per step, one summary box with the setup
  link), fewer questions (voice is on with the local engine by default, the time zone is picked in
  the web onboarding), the repository token is asked up front, the DNS record is checked before
  installing, apt noise hidden.
- Fix: the Python version is pinned to 3.12 (`server/.python-version`): on servers without a system
  Python, uv picked the newest CPython, for which the local voice engine has no wheel yet.
- Fix: changing the time zone in the UI (onboarding or Settings) now also switches the server time
  zone, so scheduled jobs fire at the times shown.
- Default projects in every new workspace: `system` (topics `help`, `update`, `server`, `tasks`,
  `accounts`, `extensions` - each with precise instructions for Claude) and `tutorial` (four
  interactive 5-minute lessons). Templates are rendered with the code/workspace paths; a default
  project or topic you delete is never re-created by updates.
- `maxxing update --check` only checks now (installed vs latest version and the changelog in
  between, changes nothing); `--notify` sends a Telegram message when an update exists; `--json`.
- Workspace upgrade notes (`docs/upgrade/<version>.md`): instructions for Claude, applied in the
  topic `system/update` after an update; `maxxing update` lists the notes of the new versions.
- New default jobs: "Check for updates" (weekly), "Morning tasks" and "Renewal reminder" (disabled).
- Cron reports with notify "always" include the job's output (e.g. the answer of a Claude job).
- Backup includes `projects/*/topics/*/accounts.md` by default.
- Docs: "The system project", default projects, tutorial, `update --check/--notify`.

## 2.0.0-alpha.1 - unreleased

First alpha of Harness Maxxing 2.

- One-line installer: domain (Caddy + HTTPS), Tailscale or local access; never listens publicly;
  unattended mode; optional restore from a memory backup; re-runnable, `--update`, `--uninstall`.
- `maxxing` CLI: `init`, `doctor` (with `--json`), `update`, `status`, `uninstall`, `setup-link`,
  `password`, `cron`, `backup`, `telegram`.
- Guided web onboarding: password, Claude connection, first project, Telegram, backup.
- Sessions: projects -> topics -> persistent sessions, live streaming, attachments, message queue,
  model per session, compact and hand-off, archive, search, command palette.
- Files, Tasks (kanban on `tasks.json`), Crons managed from the UI (shell or Claude jobs).
- Built-in Telegram gateway: one thread per topic, same sessions as the web UI.
- Memory backup to a private GitHub repository with secret scanner and one-click restore.
- Dashboard with built-in widgets, extension widgets (JSON cards) and page extensions.
- Shipped Claude Code skills: memory, memory-compaction, maxxing-setup, maxxing-doctor,
  maxxing-telegram, maxxing-backup, maxxing-cron, maxxing-tasks, maxxing-extension.
- In-app documentation (English).
- Voice messages: mic button in the composer (tap or push-to-talk) and Telegram voice notes,
  transcribed on the server - local Whisper (faster-whisper, optional `voice` extra), Groq or OpenAI;
  Settings -> Voice with install/download progress and a recording test; `maxxing voice`.
