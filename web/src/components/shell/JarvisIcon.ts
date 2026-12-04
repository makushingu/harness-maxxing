import { createLucideIcon } from 'lucide-react'

/** Jarvis: a hub that links three posts (Jarvis in the middle, sessions and agents around). */
export const JarvisIcon = createLucideIcon('jarvis-hub', [
  ['circle', { cx: '12', cy: '12', r: '3', key: 'hub' }],
  ['circle', { cx: '12', cy: '3.5', r: '1.8', key: 'top' }],
  ['circle', { cx: '4.5', cy: '18.5', r: '1.8', key: 'left' }],
  ['circle', { cx: '19.5', cy: '18.5', r: '1.8', key: 'right' }],
  ['path', { d: 'M12 9V5.3M9.4 13.5l-3.4 3.6M14.6 13.5l3.4 3.6', key: 'links' }],
])
