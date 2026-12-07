---
section: Extending
---
# Videos, PDFs and images

The installer prepares the tools Claude needs for everyday work, so you can ask for a video, a PDF
or a batch of images in any session - no setup.

| Installed | Used for |
|---|---|
| Node.js 22 + **Frame Maxxing** | videos, music and sound effects made in code, on request: the `fm` command (skill `frame-maxxing`); videos are made with Remotion by default |
| **Remotion** | motion design videos written in React, when you ask for it (skill `video-motion-design`) |
| Chromium (one for everything) | HTML -> PDF (`maxxing pdf`, skill `pdf-document`), video renders and Scrapling share the same browser |
| ImageMagick, ffmpeg | resize, convert, compress, thumbnails (skill `image-edit`) |
| poppler-utils | read and preview PDFs (`pdftotext`, `pdftoppm`) |
| **Scrapling** + Chromium | web scraping: static, JavaScript and protected pages -> Markdown, CSV, JSON (skill `web-scraping`) |
| zip, unzip, jq, ripgrep | archives (exports, imports), JSON, fast search |

## Videos

Ask "make a 20-second vertical video announcing our summer sale". Claude creates a **Remotion** (React) project
(`maxxing video new <topic>/videos/<name>`), checks key frames, renders an MP4 in the project's `out/` folder and
gives you its path. Remotion is installed once in `/var/lib/claude-maxxing/tools/remotion`; each project links to
it, so it takes a second to create and weighs a few MB.

**Frame Maxxing** is there when you ask for it by name, or `maxxing video new --fm DIR` (the same as `fm new`):
the film is one HTML page, with its music (written as a score), sound effects, a voice and
captions if you want them. Claude checks it (`fm check`, key frames), renders an MP4 in the project's `out/`
folder, measures it (loudness, flashes, black frames, cuts) and gives you its path. Each finished render also
lands in the **Notifications** feed ("Video rendered: …", its size, length and loudness), with a link that opens
it in Files. It also edits your own footage: drop the silences, cut to 9:16, add captions.

Frame Maxxing is installed in `/var/lib/claude-maxxing/tools/frame-maxxing` (a copy of its public repository at
the version this release pins, no package to download) and renders with the server's Chromium. Its skill comes
with it, so it follows the same version. A file of this copy changed by hand is reported by `maxxing deps verify`
and put back by `maxxing deps update frame-maxxing`.

`maxxing video render DIR` renders either kind of project with the background priority.

## PDFs

Ask "make a PDF quote for …" or "turn this report into a nice PDF": Claude writes an HTML page and
prints it with `maxxing pdf page.html page.pdf` (A4, backgrounds, your fonts).

## Web scraping

Ask "collect the name and price of every product on this site into a CSV" or "tell me every morning
if this page changes". Claude uses Scrapling: `scrapling extract get|fetch URL out.md`
for one page (plain HTTP, or a real browser for JavaScript pages), or a short Python script run with
`scrapling-python` for structured data over several pages. Results land in the topic (`data/`),
with the script, so the job can be re-run or scheduled. It respects `robots.txt` and goes slowly by
default; personal or login-protected data only with your explicit say-so. No MCP server is added
(it would cost context in every session): Claude calls the command line.
Installed in `/var/lib/claude-maxxing/tools/scrapling` (every package pinned with its checksum) and `tools/browsers` (Chromium, shared with videos and PDFs), ~750 MB.

## Images and SEO

`image-edit` covers resizing, webp conversion, compression, crops, thumbnails and contact sheets,
one file or whole folders. `seo-audit` checks a website for real (robots.txt, sitemap, titles,
descriptions, headings, canonical, Open Graph, Core Web Vitals through PageSpeed) and writes a
prioritized report in the topic.

## Check or repair

```bash
maxxing video status                          # Node.js, Frame Maxxing (fm doctor), Remotion, headless browser, Scrapling
maxxing deps list                             # versions of every component
maxxing deps update                           # (re)install the tools, as root
```
`maxxing doctor` warns (never fails) when they are missing.
