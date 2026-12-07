// Which tabs a command of a chip's menu closes (Tabs.tsx): pure, so tests run it on its source.

export type TabCloseCommand = 'others' | 'right' | 'left'

/** The keys `cmd` closes, in bar order, for the chip `key` among `keys` (the bar's order); none when `key` is not there. */
export function tabsToClose(keys: readonly string[], key: string, cmd: TabCloseCommand): string[] {
  const i = keys.indexOf(key)
  if (i < 0) return []
  if (cmd === 'right') return keys.slice(i + 1)
  if (cmd === 'left') return keys.slice(0, i)
  return keys.filter((k) => k !== key)
}
