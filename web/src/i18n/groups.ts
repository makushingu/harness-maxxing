// Dictionary groups. A key's namespace is its first segment (`infra.site.add` -> `infra`). Every namespace listed
// here leaves the core dictionary: its group is a separate chunk per language (built by `i18nSplit` in
// vite.config.ts), loaded with the routes that declare it in routes.tsx, else on the first key asked from it.
// A namespace not listed stays in the core, which main.tsx waits for before the first render: list here only
// namespaces the shell (sidebar, tab bar, palette, dialogs) and the dashboard do not show.
export const GROUPS = {
  settings: [
    'mcp', 'system', 'stats', 'keys', 'memory', 'trash', 'features', 'security', 'profile', 'fonts', 'accent',
    'density', 'tint', 'backup', 'import', 'telegram', 'packs', 'license', 'register', 'cdef',
    'keyfiles', 'about', 'appearance', 'layout', 'skills', 'emoji', 'push', 'pkg', 'msg',
  ],
  auth: ['onb', 'setup', 'login', 'pw', 'twofa'],
  // the desktop of the Windows layout (Settings -> Appearance -> Layout): loaded with it
  desktop: ['desktop'],
  // the home page's edit mode (pages/dashboard): loaded when it is asked
  dashx: ['dashx'],
  infra: ['infra'],
  // a topic run on another server (the topic menu of Sessions -> Run on a server): on its first text asked
  remote: ['remote'],
  git: ['git'],
  team: ['team'],
  agents: ['agents', 'groups'],
  mail: ['mail'],
  // the Harness Browser (Settings -> Features, topic menu, agent settings, live view)
  browser: ['browser'],
  // Devices (Settings -> Devices, the session line, the live view window, an agent's devices)
  devices: ['devices'],
  // Engines (Settings -> Engine, its switch in Features, the engine of a new session)
  engines: ['engines', 'providers'],
  // what the active engine cannot do, as the chat says it (greyed buttons, a favourite without its key): with the
  // sessions page, a few lines
  engoff: ['engoff'],
  // the engines listed in the model menu of a session (shown with two engines ready): when that menu first opens
  engpick: ['engpick'],
  // the Local models page (/local-models)
  local: ['local'],
  // the Accounts page (/accounts: the Hub)
  accounts: ['accounts'],
  // Jarvis's page (Settings -> Features -> Jarvis)
  jarvis: ['jarvis'],
  // Settings -> Webhooks and Events (features/webhooks), the link of Settings -> Notifications
  webhooks: ['webhooks'],
  tasks: ['tasks', 'crons'],
  files: ['files', 'viewer'],
  // the media player: on the first player shown (a conversation shows one only for an audio file or in the viewer)
  media: ['media'],
  // the project / topic cards of a session header: loaded on the first hover
  where: ['where'],
  show: ['show'],
  feedback: ['feedback'],
  // the Screenshot tool (sidebar button, off by default): with its overlay
  shot: ['shot'],
  // the Apps panel (the Apps row of the sidebar): on its first opening
  apps: ['apps'],
  // Maxxing mode (beta, off by default): its texts load only once its controls show
  maxxing: ['maxxing'],
  // dragging content from one session into another: loaded when a drag starts
  drag: ['drag'],
  // the card of a failed turn (pages/sessions/Cut.tsx): loaded when a thread shows one
  cut: ['cut'],
  // a pasted text that became a file: loaded on that paste
  paste: ['paste'],
  // extra words of the Settings sections for the command palette: loaded on its first search
  skw: ['skw'],
  // the showcases and the getting-started guide: loaded with their chunks (tour/Tour.tsx, guide/Guide.tsx); their
  // entry points (menu, palette) use help.*
  tour: ['tour', 'guide'],
  // the composer's / and @ menus, the intelligence (effort) level, the compaction gauge's tooltip and the rows of the
  // session shortcuts window (pages/sessions/index.tsx): loaded on their first text asked
  composer: ['slash', 'mention', 'effort', 'kbd', 'cgauge'],
  // the Changes view of a session (features/code): loaded when it opens
  code: ['code', 'copy', 'pr'],
  // the terminal drawer and its setting (features/terminal)
  term: ['term'],
  // "Copy the text" of a file (features/files/copyText.tsx): with the Files page, else on the first file shown in the viewer
  ctext: ['ctext'],
  sel: ['sel'],
  // the `sandbox` permission mode (Settings -> Engine, a topic's Permissions, a job): on its first text asked
  pbox: ['pbox'],
  // project colors: the ⋯ menu entry and dialog of a project, the rows of Settings -> Appearance (features/pcolor)
  pcolor: ['pcolor'],
  // "Mark as read / unread" of a session's menu (pages/sessions/Tree.tsx): on its first text asked
  rmark: ['rmark'],
  // the quotes card above the message box (pages/sessions/Composer.tsx): on its first text asked
  qcard: ['qcard'],
  // Office documents and the page-by-page PDF reader (features/files/docs.tsx, pdfPages.tsx): on the first one opened
  docs: ['doc'],
  // the sentences of the status line (components/shell/mood.ts): fetched once the shell shows, not before it
  mood: ['mood'],
  // who takes the processor (the CPU meter's window, components/shell/HealthIndicator.tsx): loaded when it opens
  cpuwho: ['cpuwho'],
  // the hands-free voice mode of a session (features/voice/VoiceCall.tsx, its card in Settings -> Voice): on its first text asked
  vmode: ['vmode'],
  // "Listen" (the voice reading an answer, Settings -> Voice -> Spoken answers): on its first text asked
  listen: ['listen'],
  // "Turn details" of the line under an answer (pages/sessions/TurnDetails.tsx): when that menu is reached
  trace: ['trace'],
  // the plain-language titles of tool calls in a thread (pages/sessions/toolLabel.ts): on the first title shown
  tlabel: ['tl'],
  // rarely shown, on their first text asked: the install dialog of the app (pwa/), the donation links, a diagram's
  // and a presentation's controls, the side question panel of a session
  pwa: ['pwa'],
  donation: ['donation'],
  diagram: ['diagram', 'presentation'],
  aside: ['aside'],
} as const satisfies Record<string, readonly string[]>

export type Group = keyof typeof GROUPS
