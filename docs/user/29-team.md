---
section: Using Harness Maxxing
---
# Team

Chat with the people you work with - a colleague, a partner, a client who also uses Harness Maxxing - right next
to your sessions: direct messages and groups, files, polls, and a summary by Claude when you want one.

Turn it on in **Settings -> Features -> Team**. The **Team** entry appears in the sidebar, and on a computer a round
**Team bubble** sits at the bottom right of every page, with the number of unread messages. Click it for the list of
chats; a chat opens in a small window docked at the bottom of the page (up to three side by side), like Messenger.
**–** minimizes it into a round head above the bubble (with its unread count; hover it for the name, **×** to close
it), and a new message brings its chat's head up. **Open in Team** (⤢, next to **–**) opens that chat in the Team
page and closes its window; the same icon in the list of chats opens the Team page. The other way round, **Open in a
bubble** at the top of a chat in the Team page puts that chat in a bubble and takes you back where you were.
The **×** of the Team bubble (on hover) hides all the bubbles; **Open in a bubble** in the Team page, or a chat opened
from a notification, brings them back. To do without bubbles, turn off **Settings -> Features -> Team bubbles**, under
Team (per browser): Team then opens its own page.

On the Team page, on a computer, the chats sit in the second bar next to the sidebar (see
[Sessions](04-sessions.md#layout)); the newest chat opens by itself. On a phone too:
**☰** at the top left shows the chats over the chat open, tap one to switch. The list has two tabs: **Chats** and **Friends** (your contacts, who is online, pending requests, **Add a friend**).

## Connecting with someone

Every Harness talks straight to the other one, server to server: no Harness Maxxing server in between, ours
included.

1. **Team -> Friends -> Add a friend -> Create an invitation**: a link `https://ui.example.com#...`, valid 15 minutes, usable
   once. Send it to the person through a channel you trust (a message, a call...).
2. They paste it under **Join**, in **Add a friend** on their Harness, and click **Send the request**.
3. You see their request with a fingerprint like `7F3A-91C2`; they see the same one. Check it with them (by
   phone or another app), then **Accept**.

> **Connect only with people you trust.** A contact can send you messages and files, and see your name and avatar (the pseudo, photo, color and emoji of Settings -> Profile; a photo stays on your server, their server asks it with a signed request and keeps a copy).
> Nothing they write ever reaches Claude by itself, but read what you forward to a session.

Both servers need a **public address** (Harness installed with a domain, `https://`). Team does not work through
Tailscale nor on a local network: the other server could not reach yours. **Add a friend** shows why when it is not
ready. **Remove this contact** in a friend's menu: their server is told and can no longer write to you. To connect
again with someone who is still a contact (a reinstalled server, for example), they remove you first, then use a
new invitation: an invitation never replaces an existing contact.

## Chats and groups

- **New chat** (the **+** of the list): pick one friend for a private chat, several for a group. A group
  has no host: each member's server sends straight to the others, so it keeps working when its creator is offline.
  Members of a group who are not your contacts can still talk in the group; their name shows **not a contact**:
  the group's creator vouches for who they are (it hands out the keys), so it could also write in their name.
- **Files**: the paperclip, drag and drop or paste. Up to the upload limit of your server (2 GB by default). A file
  stays on the sender's server until the others download it.
- **Polls**: the poll button of the message box. Round options = one answer; tick **Several answers allowed** for square
  options. Click again to take your vote back.
- **Reactions**, **Reply** on hover of a message. Your own messages can be **edited** or **deleted** for everyone
  (Up arrow in an empty message box edits your last one).
- **Pinned messages**: **Pin** in the menu of a message (its **…** or a right click) keeps it at hand in a bar under
  the chat's name, for every member, as in Telegram. The bar shows the latest pin with its author and a counter
  (1/3): a click scrolls to the message and moves to the next pin; its list button shows them all, with **Unpin**.
  Anyone in the chat can pin or unpin; a deleted message leaves the pins. A friend whose Harness is older does not
  see your pins until they update.
- **The message box** is the same as in a session: the message you reply to or edit shows as a card on top of it
  (Esc cancels), the microphone dictates at the cursor, Enter sends (a new line on a phone, where the button sends),
  Shift+Enter goes to a new line.
- **Seen** under your last message, **writing…** while someone types, and each friend's presence (online, or seen
  5 min ago): it shows while their Harness is open in a browser.
- **New messages** of the chats you are not looking at pop up as messages: who wrote, what they wrote, and a box to
  answer on the spot (tap the message to open its chat); several chats share one popup, and it leaves by itself
  unless you are writing. With Harness in the background, a system notification instead. Settings -> Alerts
  -> Team messages turns it off. **Mute** a chat (its menu) to silence it.
- **Groups**: their creator renames them, adds friends and removes members; anyone can **leave** (final). The
  thread says who joined, was removed or left.
- A small clock on a message: not delivered yet to someone (their server is off); Harness retries for 7 days.

## Summarize

**Summarize** (top of a chat) lets you pick messages: click them (Shift = a range) or use **Last hour**, **Last 2
hours**, **Last 24 hours**, **Since the last summary** or **Everything**. Claude writes a short summary (decisions, to do,
open questions) in the language of the chat; it is posted in the chat for everyone. One call to Claude without any
tool, about a cent.

## To a session

On hover of any message or summary, **To a session** sends it to one of your sessions or starts a new session in
the topic you choose. The text is shown first and you can edit it; the message's files are attached. Nothing is
ever sent to a session without that click.

## From a session to a friend

Right click (a long press on a phone) on any message of a session, yours or Claude's: **Send to** lists your friends
and groups. The text is shown first and you can edit it; a private chat is created if you had none. Only the text
goes, not the message's attachments.

## From a session, by asking Claude

In any session, ask Claude: "send FEU the summary above on Team", "tell the Side project group the site is online",
"send Léa the PDF". Claude runs the command:

```
maxxing team send Lea "The site is online: https://shop.example.com"
maxxing team send "Side project" "Here is the report" --file /root/maxxing/projects/acme/topics/blog/report.pdf
maxxing team list
```

- **Who**: the name of a contact or a group, as shown in Team. Case and accents do not matter and a unique beginning
  is enough (`lea`, `side`); a contact's address works too. A private chat is created if you had none. If two names
  match, the command lists them and sends nothing.
- **What**: the message goes out in your name, exactly like one you typed in Team (Claude is not shown as the author).
  `--file` attaches a file of the server (repeat it for several, 10 at most); `-` as the message reads it from the
  standard input (a long text from a script). A text over 8,000 characters is refused, not cut.
- `maxxing team list` shows the contacts and groups you can write to.
- It only sends: no command reads your chats, so what people write still never reaches Claude unless you send it to a
  session yourself. Agents in the sandbox cannot use it; a free agent can, like a session.

