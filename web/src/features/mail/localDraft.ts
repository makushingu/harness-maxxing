// What this browser keeps of the E-mail page between two loads:
// - the messages being written (one slot each: `mx-mail-compose:<slot>` in localStorage, its new files in IndexedDB
//   `mx-mail` under `compose:<slot>`): a reload, a tab closed or a Back gesture no longer loses one; it opens again
//   on the next visit of the page. Each tab writes and forgets its own slot only: two tabs writing two messages keep
//   both. A copy from an older build (`mx-mail-compose`, files under `compose`) is read as one more slot;
// - for a reply saved as a draft, the message it answers (`mx-mail-replies`): the draft holds no trace of it, and
//   sending it later must still flag that message "answered".
// Signing out clears both (lib/drafts.ts forgetAllDrafts).
// The dialog writing a slot holds a Web Lock (`mx-mail-compose:<slot>`) and says so in `mx-mail-compose-live:<slot>`:
// another tab does not open the same message again (it could be sent twice); a tab that opens a left message takes
// its lock first, so two tabs never both get it. A lock lasts as long as the tab, even a background tab whose timers
// the browser slows down to once a minute; a closed or crashed tab loses it at once, and its message opens again.
// Without Web Locks the dialog says so every few seconds, and only a message not heard of for a long while (more
// than a throttled background tab's minute) counts as left.
import type { MailAttachment } from '@/lib/types'
import type { ComposeInit } from './Compose'

const KEY = 'mx-mail-compose'
const LIVE = 'mx-mail-compose-live'
const LIVE_MS = 5_000
// no Web Locks (or no recent view of them): a holder not heard of for this long is gone
const STALE_MS = 90_000
const REPLIES = 'mx-mail-replies'
const DB = 'mx-mail'
const MAX_AGE = 30 * 86400_000
const MAX_REPLIES = 200

/** The message being written: a ComposeInit with what the user changed, plus what only the open dialog had. */
type LocalCompose = ComposeInit & { at: number; showCc: boolean; kept: MailAttachment[]; files: number }

/** A new slot, for a dialog that starts a message ('' is the slot of an older build). */
export const newSlot = () => Math.random().toString(36).slice(2) + Date.now().toString(36)
const slotKey = (slot: string) => (slot ? `${KEY}:${slot}` : KEY)
const liveKey = (slot: string) => `${LIVE}:${slot}`
const filesKey = (slot: string) => (slot ? `compose:${slot}` : 'compose')
const lockName = (slot: string) => `${KEY}:${slot}`

const read = (k: string): unknown => {
  try {
    return JSON.parse(localStorage.getItem(k) || 'null')
  } catch {
    return undefined /* not JSON */
  }
}
const drop = (k: string) => {
  try {
    localStorage.removeItem(k)
  } catch {
    /* private mode */
  }
}

// ------------------------------------------------------------------ who holds a message (Web Locks)

const locks = (): LockManager | undefined => (typeof navigator !== 'undefined' ? navigator.locks : undefined)
// the locks held or asked for in this browser, as last seen (`at`: when the question was asked)
let seen: { at: number; names: Set<string> } | null = null
function lookAtLocks() {
  const l = locks()
  if (!l) return
  const at = Date.now()
  l.query()
    .then((s) => {
      const names = new Set([...(s.held || []), ...(s.pending || [])].map((x) => x.name || ''))
      if (!seen || at >= seen.at) seen = { at, names }
    })
    .catch(() => {})
}
if (locks()) {
  lookAtLocks()
  window.setInterval(lookAtLocks, LIVE_MS)
  window.addEventListener('storage', (e) => {
    if (e.key?.startsWith(LIVE)) lookAtLocks()
  })
  document.addEventListener('visibilitychange', lookAtLocks)
}

// the slots this tab left a copy of (saveCompose): another tab may open that copy while this page is away
const written = new Set<string>()
// the slots this tab holds (a dialog open on them); `ok`: its lock is held (a left message is written to only then)
const mine = new Map<string, { n: number; unlock: () => void; ok: boolean }>()

/** A dialog (of this tab or another one) holds `slot` right now. */
function held(slot: string): boolean {
  if (mine.has(slot)) return true
  const v = read(liveKey(slot)) as { at?: number } | null | undefined
  const at = typeof v?.at === 'number' ? v.at : 0
  // an older build said so in `mx-mail-compose-live` ({tab, at}), without a lock
  if (!slot) {
    const old = read(LIVE) as { at?: number } | null | undefined
    if (typeof old?.at === 'number' && Date.now() - old.at < STALE_MS) return true
  }
  // the locks seen lately: held (or being taken) = alive; not held and seen after the dialog spoke = gone
  if (seen && Date.now() - seen.at < LIVE_MS * 3) return seen.names.has(lockName(slot)) || (!!at && at >= seen.at)
  return Date.now() - at < STALE_MS
}

// the slot loadCompose gave last (its files are read by loadFiles)
let loaded: string | null = null

/** The message given by loadCompose is held by another tab right now (it took it meanwhile). */
export function composeHeldElsewhere(): boolean {
  lookAtLocks()
  return loaded !== null && !mine.has(loaded) && held(loaded)
}

/** The dialog writing `slot` holds it while it is open; returns the function that gives it up. `restored`: the slot
 *  was left by another dialog and is taken now; `lost` is called when another tab took it first (or it is gone). */
export function holdCompose(slot: string, restored = false, lost?: () => void): () => void {
  let gone = false
  const beat = () => {
    if (gone) return
    try {
      localStorage.setItem(liveKey(slot), JSON.stringify({ at: Date.now() }))
    } catch {
      /* private mode */
    }
  }
  const take = () => {
    const m = mine.get(slot)
    if (m) {
      m.n++
      return
    }
    let unlock = () => {}
    const p = new Promise<void>((r) => (unlock = r))
    const l = locks()
    // read once: `back` sets `restored` again right after this call, before the lock callback runs
    const wasRestored = restored
    // without Web Locks, another tab that took the message says so in its live mark
    const elsewhere = wasRestored && !l && held(slot)
    const entry = { n: 1, unlock, ok: !wasRestored || !l }
    mine.set(slot, entry)
    if (!l) {
      let there = true
      try {
        there = !wasRestored || (!elsewhere && !!localStorage.getItem(slotKey(slot)))
      } catch {
        /* private mode */
      }
      if (!there) {
        mine.delete(slot)
        gone = true
        lost?.()
      }
      return
    }
    // a left message: taken only if no other tab holds it, and only if it is still there (sent or dropped meanwhile)
    void l
      .request(lockName(slot), { ifAvailable: wasRestored }, (lock) => {
        let ok = !!lock
        try {
          ok = ok && (!wasRestored || !!localStorage.getItem(slotKey(slot)))
        } catch {
          /* private mode */
        }
        if (!ok) {
          if (mine.get(slot) === entry) mine.delete(slot)
          gone = true
          lost?.()
          return
        }
        entry.ok = true
        return p
      })
      .catch(() => {})
  }
  const release = () => {
    const m = mine.get(slot)
    if (!m || --m.n > 0) return
    mine.delete(slot)
    m.unlock()
    drop(liveKey(slot))
  }
  // a page left (pagehide) gave its message up: another tab may have opened its copy meanwhile, so coming back (Back
  // gesture, page kept in the browser's cache) takes it again as a left message - only if nobody holds it and the
  // copy is still there (not sent nor dropped), else `lost`
  let left = false
  const hide = () => {
    left = true
    release()
  }
  const back = () => {
    if (gone) return
    restored = restored || (left && written.has(slot))
    left = false
    take()
    restored = false
    beat()
  }
  back()
  const id = window.setInterval(beat, LIVE_MS)
  window.addEventListener('pagehide', hide)
  window.addEventListener('pageshow', back)
  return () => {
    window.clearInterval(id)
    window.removeEventListener('pagehide', hide)
    window.removeEventListener('pageshow', back)
    gone = true
    release()
  }
}

const strings = (v: unknown) => Array.isArray(v) && v.every((x) => typeof x === 'string')
const attachments = (v: unknown) =>
  Array.isArray(v) &&
  v.every((a) => !!a && typeof a === 'object' && typeof a.size === 'number' && typeof a.filename === 'string')
const place = (v: unknown) => v === undefined || (!!v && typeof v === 'object' && typeof (v as { uid?: unknown }).uid === 'number')
const valid = (v: LocalCompose | null): v is LocalCompose =>
  !!v &&
  typeof v === 'object' &&
  typeof v.acc === 'string' &&
  typeof v.mode === 'string' &&
  strings(v.to) &&
  strings(v.cc) &&
  strings(v.bcc) &&
  typeof v.subject === 'string' &&
  typeof v.text === 'string' &&
  attachments(v.kept) &&
  place(v.reply) &&
  place(v.draft) &&
  place(v.source) &&
  (v.source === undefined || attachments(v.source.attachments))

/** The last message left by a dialog no tab holds (with its `slot`), or null. A copy of another shape (written by
 *  hand, an older build, cut by a full storage) is dropped: opened as is it would break the page on every visit; so
 *  is a copy older than a month, and a "live" mark nobody refreshes. `accounts`: the mailboxes of the page; the copy of
 *  a mailbox removed since is passed over (it would win every visit and hide the others). */
export function loadCompose(accounts?: string[]): LocalCompose | null {
  loaded = null
  let best: LocalCompose | null = null
  try {
    const keys: string[] = []
    for (let i = 0; i < localStorage.length; i++) {
      const k = localStorage.key(i)
      if (k) keys.push(k)
    }
    for (const k of keys) {
      if (k === LIVE) {
        const old = read(k) as { at?: number } | null | undefined
        if (!(typeof old?.at === 'number' && Date.now() - old.at < STALE_MS)) drop(k)
        continue
      }
      if (k.startsWith(`${LIVE}:`)) {
        const slot = k.slice(LIVE.length + 1)
        if (!keys.includes(slotKey(slot)) && !held(slot)) drop(k)
        continue
      }
      if (k !== KEY && !k.startsWith(`${KEY}:`)) continue
      const slot = k === KEY ? '' : k.slice(KEY.length + 1)
      const v = read(k) as LocalCompose | null
      if (!valid(v) || Date.now() - (v.at || 0) > MAX_AGE) {
        if (held(slot)) continue
        drop(k)
        void saveFiles(slot, [])
        continue
      }
      if (held(slot) || (accounts && !accounts.includes(v.acc)) || (best && best.at >= v.at)) continue
      best = { ...v, slot }
    }
  } catch {
    /* private mode */
  }
  if (best) loaded = best.slot!
  return best
}
// a left message being taken: written only once this tab has it (another tab may be writing it)
const waiting = (slot: string) => mine.get(slot)?.ok === false

export function saveCompose(slot: string, c: Omit<LocalCompose, 'at' | 'slot'>) {
  if (waiting(slot)) return
  try {
    localStorage.setItem(slotKey(slot), JSON.stringify({ ...c, at: Date.now() }))
    written.add(slot)
  } catch {
    // private mode, full storage: the dialog still works, only the copy is missing. An older copy must not stay:
    // opened after a reload it would pass for the message as it was last written. Nor is it a left message any more:
    // back from the browser's cache, the dialog keeps it instead of finding no copy and closing
    written.delete(slot)
    drop(slotKey(slot))
  }
}
/** The dialog is done with the message of `slot` (sent, saved, thrown away): its copy and files go, no other one. */
export function forgetCompose(slot: string) {
  written.delete(slot)
  drop(slotKey(slot))
  void saveFiles(slot, [])
}

// ------------------------------------------------------------------ the attached files (Blobs: IndexedDB only)

function db(): Promise<IDBDatabase | null> {
  return new Promise((resolve) => {
    try {
      const r = indexedDB.open(DB, 1)
      r.onupgradeneeded = () => r.result.createObjectStore('files')
      r.onsuccess = () => resolve(r.result)
      r.onerror = () => resolve(null)
    } catch {
      resolve(null)
    }
  })
}
export async function saveFiles(slot: string, files: File[]): Promise<void> {
  if (waiting(slot)) return
  const d = await db()
  if (!d) return
  await new Promise<void>((resolve) => {
    try {
      const tx = d.transaction('files', 'readwrite')
      if (files.length) tx.objectStore('files').put(files, filesKey(slot))
      else tx.objectStore('files').delete(filesKey(slot))
      tx.oncomplete = tx.onerror = tx.onabort = () => resolve()
    } catch {
      resolve()
    }
  })
  d.close()
}
/** The files of the message loadCompose gave last. */
export async function loadFiles(): Promise<File[]> {
  if (loaded === null) return []
  const key = filesKey(loaded)
  const d = await db()
  if (!d) return []
  const out = await new Promise<File[]>((resolve) => {
    try {
      const r = d.transaction('files').objectStore('files').get(key)
      r.onsuccess = () => resolve(Array.isArray(r.result) ? r.result.filter((f): f is File => f instanceof File) : [])
      r.onerror = () => resolve([])
    } catch {
      resolve([])
    }
  })
  d.close()
  return out
}

// ------------------------------------------------------------------ reply drafts -> the message they answer

type Ref = { folder: string; uid: number }
const replyKey = (acc: string, d: Ref) => `${acc}|${d.folder}|${d.uid}`

function replies(): Record<string, Ref & { at: number }> {
  let v: unknown
  try {
    v = JSON.parse(localStorage.getItem(REPLIES) || '{}')
  } catch {
    return {}
  }
  // a damaged value (an array, `null` entries, an older shape) never stops a reply from being saved
  const out: Record<string, Ref & { at: number }> = {}
  if (!v || typeof v !== 'object' || Array.isArray(v)) return out
  for (const [k, r] of Object.entries(v as Record<string, unknown>)) {
    const e = r as Partial<Ref & { at: number }> | null
    if (e && typeof e === 'object' && typeof e.folder === 'string' && typeof e.uid === 'number' && typeof e.at === 'number')
      out[k] = { folder: e.folder, uid: e.uid, at: e.at }
  }
  return out
}
/** A reply was saved as `draft`: remember the message it answers (the previous version of the draft is dropped). */
export function rememberReply(acc: string, draft: Ref, reply: Ref, previous?: Ref) {
  const all = replies()
  if (previous) delete all[replyKey(acc, previous)]
  all[replyKey(acc, draft)] = { folder: reply.folder, uid: reply.uid, at: Date.now() }
  const keys = Object.keys(all).sort((a, b) => all[b].at - all[a].at)
  for (const k of keys.slice(MAX_REPLIES)) delete all[k]
  try {
    localStorage.setItem(REPLIES, JSON.stringify(all))
  } catch {
    /* private mode */
  }
}
export function replyOf(acc: string, draft: Ref): Ref | undefined {
  const r = replies()[replyKey(acc, draft)]
  return r ? { folder: r.folder, uid: r.uid } : undefined
}
export function forgetReply(acc: string, draft: Ref) {
  const all = replies()
  if (!all[replyKey(acc, draft)]) return
  delete all[replyKey(acc, draft)]
  try {
    localStorage.setItem(REPLIES, JSON.stringify(all))
  } catch {
    /* private mode */
  }
}
