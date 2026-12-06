---
name: maxxing-avatar
description: Draw a special character for the agents of Harness Maxxing - a pixel-art head (robot, animal, alien, mascot, pumpkin...) that replaces the whole head of an agent's character, saved as data in <workspace>/avatars/<id>.json and kept on this server (`maxxing agents special`). Use when the user asks for a new special character / special skin / custom avatar for their agents, sends the request made by the + of the character editor (Name and look -> Special), or wants one changed or removed.
---

# Special characters

A special character replaces the whole head of an agent's pixel character: its hair, face and accessory are not
drawn; the outfit, the breathing, the blink, the glance and the sleep stay. Built-in ones: frog, big brain, giga chad.
The ones you make live in `<workspace>/avatars/<id>.json` (the workspace: kept by updates and by the memory backup)
and appear at once in **Name and look -> Special** of every agent (after a refresh of the editor). Data only, never
code: the server checks every file and leaves out a wrong one.

## The file

```json
{"schema": 1, "name": "Robot",
 "colors": {"p": "#9aa3b5", "P": "#5d6577", "l": "#ff4d4d"},
 "body":   {"y": 1, "rows": ["......PP", "....pppp", "...ppppp", "...ppppp", "...ppppp", "...ppppp", "...ppppp", "...ppppp", "...pPPPP", "....pppp", "......pp"]},
 "eyes":   {"y": 6, "rows": ["....ll..", "....ll.."]},
 "blink":  {"y": 7, "rows": ["....ll.."]}}
```

- The grid is 16 x 16, row 0 at the top. **`body` = the head: rows 0-11 only** (the head nods on its own: a pixel at
  row 12 or lower is refused). The shirt (rows 12-15, the agent's outfit colour) is drawn under it; `bust`
  (optional, `y` >= 12) paints over the shirt and stays still.
- A row has **16 characters, or 8 = the left half, mirrored** (a symmetric head in half the text).
- `.` = nothing. A letter = a colour of `colors` (max 12, one letter each, `#rrggbb`) or a built-in role: `k` ink,
  `w` white, `r` red, `y`/`Y` gold, `g`/`G` greys, `s` skin, `b` cheek, `h`/`j` hair, `c`/`C` outfit (light/dark).
  `s`, `h` and `c` follow the skin, hair colour and outfit picked for the agent: use them for parts that should.
  Your own letters may not reuse a built-in letter (`kwrgGsbhjcCaAyYfFemMdn`) nor `o` (the ink outline, added by
  itself around the silhouette): free ones are `i l p q t u v x z` and most capitals.
- `eyes` = the open eyes (hidden during the blink; they glance one pixel left/right when they land on the main colour
  of the head); `blink` (optional) = the eyes closed, shown a moment every 8 s; `asleep` (optional) = the eyes of an
  agent switched off (default: `blink`). Put them inside the head, with a free pixel around them.
- `name`: 1-40 characters, shown in the editor. File name = the id: lowercase letters, digits, dashes
  (`robot.json`, `pumpkin-head.json`), not `frog`, `bigbrain`, `chad` nor `none`.

## How to make one

1. Read the user's description; pick an id and 3-6 colours. Look at the built-in characters for the style (flat
   colours, no shading, readable at 16 px): `SPECIALS` in `{{CODE_DIR}}/web/src/features/agents/pixels.ts`.
2. Write `<workspace>/avatars/<id>.json`, then `maxxing agents special check <id> --show`: it says what is wrong, or
   prints the character as letters (head + shirt) to check the shape. Fix until OK.
3. Tell the user it is in **Name and look -> Special** of any agent (reopen the editor), and that it stays on this
   server. The user picks it for an agent there: do not change an agent's look yourself.

`maxxing agents special list` lists them (and the files left out, with why); `maxxing agents special remove <id>`
deletes one (agents wearing it get their own head back). Never write anything else in `avatars/`.
