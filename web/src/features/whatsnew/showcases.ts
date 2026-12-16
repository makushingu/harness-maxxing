// "Show me" in What's new: CHANGELOG.md bullets ending with `[Show me](#show:<id>)` get a button that plays the
// showcase <id> below with the guided tour's spotlight (tour/Tour.tsx), then leaves the user there to try it.
// A new important feature = one entry here + its `show.<id>.*` texts + the link in CHANGELOG.md. A link whose id
// is not here (an older build) is dropped from the text.
import { showDiagram } from '@/components/ui/diagram'
import { sessionsList, type TourStep } from '@/tour/steps'
import { useTouchNav } from '@/components/shell/TouchNav'

const DEMO_DIAGRAM = `flowchart LR
  A[Question] --> B{Claude}
  B -->|reads| C[Files]
  B -->|runs| D[Tools]
  C --> E[Answer]
  D --> E`

const SHOWCASES: Record<string, TourStep[]> = {
  themes: [{ id: 'themes', targets: ['themes'], title: 'show.themes.title', body: 'show.themes.body', route: (c) => (c.pathname === '/settings/appearance' ? null : '/settings/appearance') }],
  look: [{ id: 'look', targets: ['accent'], title: 'show.look.title', body: 'show.look.body', route: (c) => (c.pathname === '/settings/appearance' ? null : '/settings/appearance') }],
  diagram: [{ id: 'diagram', targets: [], title: 'show.diagram.title', body: 'show.diagram.body', cta: 'show.try', after: () => showDiagram(DEMO_DIAGRAM) }],
  'text-zoom': [{ id: 'text-zoom', targets: [], title: 'show.textZoom.title', body: 'show.textZoom.body' }],
  'file-menu': [{ id: 'file-menu', targets: [], title: 'show.fileMenu.title', body: 'show.fileMenu.body' }],
  'msg-actions': [{ id: 'msg-actions', targets: [], title: 'show.msgActions.title', body: 'show.msgActions.body' }],
  'video-quality': [{ id: 'video-quality', targets: [], title: 'show.videoQuality.title', body: 'show.videoQuality.body' }],
  'git-branch-menu': [{ id: 'git-branch-menu', targets: [], title: 'show.gitBranchMenu.title', body: 'show.gitBranchMenu.body' }],
  'dashboard-motion': [{ id: 'dashboard-motion', targets: [], title: 'show.dashMotion.title', body: 'show.dashMotion.body', route: (c) => (c.pathname === '/' ? null : '/') }],
  git: [{ id: 'git', targets: [], title: 'show.git.title', body: 'show.git.body', route: (c) => (c.pathname === '/git' ? null : '/git') }],
  accounts: [{ id: 'accounts', targets: [], title: 'show.accounts.title', body: 'show.accounts.body', route: (c) => (c.pathname === '/settings/features' ? null : '/settings/features') }],
  team: [{ id: 'team', targets: [], title: 'show.team.title', body: 'show.team.body', route: (c) => (c.pathname === '/settings/features' ? null : '/settings/features') }],
  agents: [{ id: 'agents', targets: [], title: 'show.agents.title', body: 'show.agents.body', route: (c) => (c.pathname === '/settings/features' ? null : '/settings/features') }],
  browser: [{ id: 'browser', targets: ['browser-feature'], title: 'show.browser.title', body: 'show.browser.body', route: (c) => (c.pathname === '/settings/features' ? null : '/settings/features') }],
  'agent-groups': [{ id: 'agent-groups', targets: ['group-new'], title: 'show.agentGroups.title', body: 'show.agentGroups.body', route: (c) => (c.pathname === '/agents' ? null : '/agents') }],
  mailserver: [{ id: 'mailserver', targets: [], title: 'show.mailserver.title', body: 'show.mailserver.body', route: (c) => (c.pathname === '/mail/server' ? null : '/mail/server') }],
  apps: [{ id: 'apps', targets: ['nav-apps'], title: 'show.apps.title', body: 'show.apps.body' }],
  cpu: [{ id: 'cpu', targets: ['health'], title: 'show.cpu.title', body: 'show.cpu.body' }],
  code: [{ id: 'code', targets: [], title: 'show.code.title', body: 'show.code.body', route: (c) => (c.pathname === '/settings/features' ? null : '/settings/features') }],
  infra: [{ id: 'infra', targets: [], title: 'show.infra.title', body: 'show.infra.body', route: (c) => (c.pathname === '/settings/features' ? null : '/settings/features') }],
  'infra-servers': [{ id: 'infra-servers', targets: [], title: 'show.infraServers.title', body: 'show.infraServers.body', route: (c) => (c.pathname === '/infra' ? null : '/infra?tab=servers') }],
  twofa: [{ id: 'twofa', targets: [], title: 'show.twofa.title', body: 'show.twofa.body', route: (c) => (c.pathname === '/settings/security' ? null : '/settings/security') }],
  'infra-domains': [{ id: 'infra-domains', targets: [], title: 'show.infraDomains.title', body: 'show.infraDomains.body', route: (c) => (c.pathname === '/infra' ? null : '/infra?tab=domains') }],
  mcp: [{ id: 'mcp', targets: [], title: 'show.mcp.title', body: 'show.mcp.body', route: (c) => (c.pathname === '/settings/mcp' ? null : '/settings/mcp') }],
  'idle-compact': [{ id: 'idle-compact', targets: ['idle-compact'], title: 'show.idleCompact.title', body: 'show.idleCompact.body', route: (c) => (c.pathname === '/settings/memory' ? null : '/settings/memory') }],
  engines: [{ id: 'engines', targets: ['engines'], title: 'show.engines.title', body: 'show.engines.body', route: (c) => (c.pathname === '/settings/engine' ? null : '/settings/engine') }],
  'claude-auto-update': [{ id: 'claude-auto-update', targets: ['claude-auto-update'], title: 'show.claudeAutoUpdate.title', body: 'show.claudeAutoUpdate.body', route: (c) => (c.pathname === '/settings/engine' && c.search.get('engine') === 'claude-code' ? null : '/settings/engine?engine=claude-code') }],
  tasks: [{ id: 'tasks', targets: ['tasks-projects'], title: 'show.tasks.title', body: 'show.tasks.body', route: (c) => (c.pathname === '/tasks' ? null : '/tasks?project=overview') }],
  'telegram-setup': [{ id: 'telegram-setup', targets: [], title: 'show.telegramSetup.title', body: 'show.telegramSetup.body', route: (c) => (c.pathname === '/settings/telegram' ? null : '/settings/telegram') }],
  'topic-permissions': [{ id: 'topic-permissions', targets: ['tree'], title: 'show.permissions.title', body: 'show.permissions.body', route: sessionsList, before: (c) => c.mobile && useTouchNav.getState().setPanel('sessions') }],
  jarvis: [{ id: 'jarvis', targets: [], title: 'show.jarvis.title', body: 'show.jarvis.body', route: (c) => (c.pathname === '/settings/features' ? null : '/settings/features') }],
  'device-functions': [{ id: 'device-functions', targets: ['device-functions'], title: 'show.deviceFunctions.title', body: 'show.deviceFunctions.body', route: (c) => (c.pathname === '/settings/devices' ? null : '/settings/devices') }],
  devices: [{ id: 'devices', targets: ['devices-feature'], title: 'show.devices.title', body: 'show.devices.body', route: (c) => (c.pathname === '/settings/features' ? null : '/settings/features') }],
  'mobile-header': [{ id: 'mobile-header', targets: [], title: 'show.mobileHeader.title', body: 'show.mobileHeader.body' }],
  webhooks: [{ id: 'webhooks', targets: ['webhooks-new'], title: 'show.webhooks.title', body: 'show.webhooks.body', route: (c) => (c.pathname === '/settings/webhooks' ? null : '/settings/webhooks') }],
  'touch-nav': [{ id: 'touch-nav', targets: ['touch-tabbar', 'nav'], title: 'show.touchNav.title', body: 'show.touchNav.body', before: (c) => c.mobile && useTouchNav.getState().setPanel(null) }],
  'tab-bar': [{ id: 'tab-bar', targets: ['touch-tabbar'], title: 'show.tabBar.title', body: 'show.tabBar.body', before: (c) => c.mobile && useTouchNav.getState().setPanel(null) }],
}

const SHOW_HREF = '#show:'
/** `[label](#show:<id>)` links of a changelog body: labelled in the UI language, removed when the showcase does
 *  not exist here. */
export const showLinks = (md: string, label: string) =>
  md.replace(/\s*\[[^\]\n]*\]\(#show:([\w-]+)\)/g, (_m, id: string) => (SHOWCASES[id] ? ` [${label}](${SHOW_HREF}${id})` : ''))
/** Markdown classes that draw those links as pills (40 px high on touch screens). */
export const SHOW_LINK_CLASS = "[&_a[href^='#show:']]:ml-1 [&_a[href^='#show:']]:inline-flex [&_a[href^='#show:']]:h-6 [&_a[href^='#show:']]:items-center [&_a[href^='#show:']]:rounded-full [&_a[href^='#show:']]:bg-primary/12 [&_a[href^='#show:']]:px-2.5 [&_a[href^='#show:']]:text-xs [&_a[href^='#show:']]:font-medium [&_a[href^='#show:']]:text-primary [&_a[href^='#show:']]:no-underline [&_a[href^='#show:']]:transition-colors [&_a[href^='#show:']:hover]:bg-primary/20 pointer-coarse:[&_a[href^='#show:']]:h-10"
/** `Markdown` onLink for those links: `before` runs first (closing a dialog), then the spotlight starts. */
export const showcaseLink = (start: (steps: TourStep[]) => void, before?: () => void) => (href: string) => {
  const steps = href.startsWith(SHOW_HREF) ? SHOWCASES[href.slice(SHOW_HREF.length)] : undefined
  if (!steps) return null
  return () => {
    before?.()
    setTimeout(() => start(steps), before ? 200 : 0)
  }
}
