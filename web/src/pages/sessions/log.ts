// Per-session event log, shared by every view of a session in this tab.
// - first load: GET /events?tail=100 (TAIL_EVENTS) (the server reads the log backwards: a 500 MB log opens instantly);
// - older events on demand: GET /events?before=<start> ("Show earlier messages"), prepended;
// - then live: SSE /stream?from=<next> (re-evaluated on reconnect → no gap, no duplicate);
// - `reset` (log rewritten by `maxxing sessions compact-logs`): the tail is reloaded;
// - events are folded into render *items* incrementally (tool_use + tool_result = one item), so
//   existing items keep their identity and memoised rows never re-render on append.
// The cache survives column moves / remounts (no reload, no flash).
import * as React from 'react'
import { useQueryClient, type QueryClient } from '@tanstack/react-query'
import { fetchBefore, fetchTail, liveStreams, qk, setLogProbe, takeEarlyTail, TAIL_EVENTS, useSetSessionCache } from '@/lib/queries'
import { refreshFileStamps } from '@/lib/queries/files'
import { errorMessage } from '@/lib/api'
import { useEventSource } from '@/lib/sse'
import type { Session, SessionEvent, SessionStreamEvents, TaskEvent } from '@/lib/types'
import { usePending } from './store'
import { turnMs } from './turnTime'

type Ev<T extends SessionEvent['type']> = Extract<SessionEvent, { type: T }>

export type Item =
  | { kind: 'user'; key: string; ev: Ev<'user'>; /** Voice message sent directly: its transcript once it came. */ heard?: Ev<'voice_text'>; /** The turn it started changed repositories (its number: "Revert to before this message"). */ changed?: number }
  | { kind: 'request'; key: string; ev: Ev<'user'>; /** The summary Claude wrote for it: folded into the request, never shown as the last answer. */ summary?: string } // system-sourced prompt (compact / handoff summary)
  | { kind: 'assistant'; key: string; ev: Ev<'assistant'> }
  | { kind: 'thinking'; key: string; ev: Ev<'thinking'> }
  | { kind: 'tool'; key: string; use: Ev<'tool_use'>; result: Ev<'tool_result'> | null; /** The background work it started. */ task?: Task }
  | { kind: 'init'; key: string; ev: Ev<'init'> }
  | { kind: 'result'; key: string; ev: Ev<'result'>; /** What the turn changed in git repositories. */ changes?: Ev<'changes'>; /** The turn failed: shown as one card. */ cut?: Cut; /** The turn was stopped after this line (it waited on a background task...): not a clean end. */ stopped?: boolean; /** Time since the start of the turn (turnMs). */ ms?: number }
  | { kind: 'note'; key: string; ev: Ev<'note'>; /** The turn failed before any result line: shown as one card. */ cut?: Cut }
  /** Changes of a turn that ended without a result line (stopped): shown alone. */
  | { kind: 'changes'; key: string; ev: Ev<'changes'> }

/** How a failed turn ended, gathered for one card (Cut.tsx): what Claude Code wrote in place of an answer (`text`,
 *  with its reason `api`: rate_limit, server_error…) and the last lines of the process (`detail`). */
export type Cut = { text?: string; api?: string; detail?: string }

/** A task as the thread knows it: its `task` events merged. `interrupted`: a later turn started in a new Claude
 *  process while it was still running (it went with the old one; a later event of the same task clears it). */
export type Task = Omit<TaskEvent, 'type' | 'at'> & { started: number; updated: number; ended?: number; interrupted?: boolean }

export type LogState = {
  status: 'loading' | 'ready' | 'error'
  error: string | null
  items: Item[]
  next: number
  /** Number of events folded so far (stable keys). */
  count: number
  toolIdx: Record<string, number>
  lastModel: string | null
  /** `at` of the message that started the last turn (running timer, result lines); a message added to the running turn
   *  does not restart it. */
  lastUserAt: number | null
  deleted: boolean
  /** Byte offset of the first loaded log line; `moreBefore` = older events exist on the server. */
  start: number
  moreBefore: boolean
  loadingEarlier: boolean
  /** Number of older pages prepended (stable keys for prepended items). */
  batches: number
  /** Tool results whose tool_use is older than the loaded window (attached when it gets loaded). */
  orphans: Record<string, Ev<'tool_result'>>
  /** User messages hidden from the thread, by their `at` (`hide` events; the latest one wins). */
  hidden: Record<string, boolean>
  /** Background work (sub-agents, commands), by task id; tool items carry theirs too (`task`). */
  tasks: Record<string, Task>
  /** The task of each tool, by tool_use id (task id): found at once, not by a walk over every task. */
  taskOf: Record<string, string>
  /** A turn started and its `init` has not come yet: it tells whether the turn got a new Claude process. */
  turnOpen: boolean
  /** A turn of these events started in a new Claude process: what ran in the background before it was cut. */
  cut: boolean
  /** The first `init` of these events, when it came before any turn start: a new process? (`null`: a turn
   *  start came first; `undefined`: neither yet). It answers for a turn started at the end of the page before. */
  headNew?: boolean | null
  /** A transcript whose voice message is on an older page (attached when that page gets loaded). */
  heardBefore?: Ev<'voice_text'>
}

const EARLIER_EVENTS = 200

const INITIAL: LogState = {
  status: 'loading',
  error: null,
  items: [],
  next: 0,
  count: 0,
  toolIdx: {},
  lastModel: null,
  lastUserAt: null,
  deleted: false,
  start: 0,
  moreBefore: false,
  loadingEarlier: false,
  batches: 0,
  orphans: {},
  hidden: {},
  tasks: {},
  taskOf: {},
  turnOpen: false,
  cut: false,
}

const cache = new Map<string, LogState>()
const listeners = new Map<string, Set<() => void>>()
const loading = new Map<string, Promise<void>>()

setLogProbe((id) => cache.get(id)?.status === 'ready' || loading.has(id))

export function getLog(id: string): LogState {
  return get(id)
}
function get(id: string): LogState {
  return cache.get(id) || INITIAL
}
function put(id: string, st: LogState) {
  cache.set(id, st)
  listeners.get(id)?.forEach((l) => l())
}
/** A log nobody shows any more (its column closed) leaves memory after a while: a long session open once would
 *  otherwise stay in the tab until it is closed. Opened again, it loads its tail again. */
const EVICT_MS = 120_000
function subscribe(id: string, fn: () => void) {
  let set = listeners.get(id)
  if (!set) listeners.set(id, (set = new Set()))
  set.add(fn)
  return () => {
    set!.delete(fn)
    if (set!.size) return
    setTimeout(() => {
      if (listeners.get(id)?.size || loading.has(id)) return
      cache.delete(id)
      listeners.delete(id)
    }, EVICT_MS)
  }
}

/** A message that started a turn (one added to a running turn is part of that turn: its changes, its revert). */
const startsTurn = (it: Item): it is Extract<Item, { kind: 'user' }> => it.kind === 'user' && !it.ev.injected

/** Fold raw events into items (returns a new state; untouched items keep their identity). */
function fold(st: LogState, evs: SessionEvent[], next: number, sid: string, keyPrefix = 'e', settlePending = true): LogState {
  if (!evs.length) return next === st.next ? st : { ...st, next }
  const items = st.items.slice()
  // the index of the tools and the hidden messages are copied once, when this fold first changes them: a batch of
  // text or thinking (most live batches) no longer copies them, each batch cost grew with the whole history
  let toolIdx = st.toolIdx
  let ownIdx = false
  let orphans = st.orphans
  let hidden = st.hidden
  let ownHidden = false
  let tasks = st.tasks
  let ownTasks = false // copy st.tasks once, on the first change of this fold
  let taskOf = st.taskOf
  let ownTaskOf = false
  let { count, lastModel, lastUserAt, turnOpen, cut, headNew, heardBefore } = st
  const setTask = (tk: Task) => {
    if (!ownTasks) {
      tasks = { ...tasks }
      ownTasks = true
    }
    tasks[tk.id] = tk
    if (tk.tool_use_id && taskOf[tk.tool_use_id] !== tk.id) {
      if (!ownTaskOf) {
        taskOf = { ...taskOf }
        ownTaskOf = true
      }
      taskOf[tk.tool_use_id] = tk.id
    }
    const i = tk.tool_use_id ? toolIdx[tk.tool_use_id] : undefined
    const it = i != null ? items[i] : undefined
    if (it && it.kind === 'tool') items[i!] = { ...it, task: tk }
  }
  const settle = settlePending ? usePending.getState().settle : () => {}
  for (const ev of evs) {
    const key = `${keyPrefix}${count++}`
    switch (ev.type) {
      case 'user':
        if ((ev.source as string) === 'system') items.push({ kind: 'request', key, ev })
        else {
          items.push({ kind: 'user', key, ev })
          settle(sid, ev.text, ev.client_ids)
        }
        // A turn starts (a message added to a running turn does not): its `init` says in which process.
        if (!ev.injected) {
          lastUserAt = ev.at
          turnOpen = true
          if (headNew === undefined) headNew = null
        }
        break
      case 'task':
        setTask(mergeTask(tasks[ev.id], ev))
        break
      case 'assistant': {
        // The answer of a summary turn (compaction, handoff) folds into its request: the answer before it stays the last one.
        let req = -1
        for (let i = items.length - 1; i >= 0; i--) {
          const k = items[i].kind
          if (k === 'user') break
          if (k === 'request') {
            req = i
            break
          }
        }
        const r = req >= 0 ? items[req] : undefined
        // only a summary turn's: the answer to another message of Harness (a check to fix, a review) is a real answer
        if (r?.kind === 'request' && r.ev.kind && !ev.error) items[req] = { ...r, summary: [r.summary, ev.text].filter(Boolean).join('\n\n') }
        else items.push({ kind: 'assistant', key, ev })
        break
      }
      case 'thinking':
        items.push({ kind: 'thinking', key, ev })
        break
      case 'tool_use':
        if (!ownIdx) {
          toolIdx = { ...toolIdx }
          ownIdx = true
        }
        toolIdx[ev.id] = items.length
        items.push({ kind: 'tool', key, use: ev, result: null, task: taskOfTool(tasks, taskOf, ev.id) })
        break
      case 'tool_result': {
        const i = toolIdx[ev.tool_use_id]
        const it = i != null ? items[i] : undefined
        if (it && it.kind === 'tool') items[i] = { ...it, result: ev }
        else orphans = { ...orphans, [ev.tool_use_id]: ev } // its tool_use is in an older page
        break
      }
      case 'init':
        // A turn in a new Claude process: what the last one left running in the background is gone. In the same
        // process (a message sent while only background tasks ran, a steer), they run on.
        if (turnOpen) {
          turnOpen = false
          if (!ev.same) {
            cut = true
            for (const tk of Object.values(tasks)) if (tk.state === 'running' && !tk.interrupted) setTask({ ...tk, interrupted: true })
          }
        } else if (headNew === undefined) headNew = !ev.same
        // Only show the model row when it changes (first turn, or a different model).
        if (ev.model && ev.model !== lastModel) items.push({ kind: 'init', key, ev })
        if (ev.model) lastModel = ev.model
        break
      case 'result': {
        // A call the API refused: the line written in place of an answer belongs to the card of the failed turn.
        const said = items[items.length - 1]
        const ms = turnMs(ev.duration_ms, ev.at, lastUserAt)
        if (!ev.ok && said?.kind === 'assistant' && said.ev.error) items[items.length - 1] = { kind: 'result', key, ev, ms, cut: { text: said.ev.text, api: said.ev.error } }
        else items.push({ kind: 'result', key, ev, ms })
        break
      }
      case 'note': {
        // The end of a failed turn joins what the turn already said about it (one card, not three rows).
        const end = items[items.length - 1]
        // A turn stopped after its result line (a background task it waited on, a restart): that line is no clean end.
        // A turn started by Harness (a compaction summary: a request) is a turn too: the one before it ended cleanly.
        if (ev.stopped) {
          for (let i = items.length - 1; i >= 0; i--) {
            const it = items[i]
            if (it.kind === 'user' || it.kind === 'request') break
            if (it.kind === 'result') {
              items[i] = { ...it, stopped: true }
              break
            }
          }
        }
        // "Compacting…" then "Compacted" (or "Compaction failed"): one row, the outcome.
        if (!ev.failed && end?.kind === 'note' && end.ev.compacting && !ev.compacting) items[items.length - 1] = { kind: 'note', key, ev }
        else if (!ev.failed) items.push({ kind: 'note', key, ev })
        else if (end?.kind === 'result' && !end.ev.ok) items[items.length - 1] = { ...end, cut: { ...end.cut, detail: ev.text } }
        else if (end?.kind === 'assistant' && end.ev.error) items[items.length - 1] = { kind: 'note', key, ev, cut: { text: end.ev.text, api: end.ev.error, detail: ev.text } }
        else items.push({ kind: 'note', key, ev, cut: { detail: ev.text } })
        break
      }
      case 'changes': {
        // On the turn's result line (written just before), and its message offers "Revert to before this message".
        let placed = false
        for (let i = items.length - 1; i >= 0; i--) {
          const it = items[i]
          if (it.kind === 'result' && !placed) {
            items[i] = { ...it, changes: ev }
            placed = true
          } else if (startsTurn(it)) {
            items[i] = { ...it, changed: ev.n }
            break
          }
        }
        if (!placed) items.push({ kind: 'changes', key, ev })
        break
      }
      case 'hide':
        if (!ownHidden) {
          hidden = { ...hidden }
          ownHidden = true
        }
        hidden[String(ev.ref)] = ev.hidden
        break
      case 'voice_text': {
        // The transcript belongs to the last voice message (written by the runner right after it).
        let i = items.length - 1
        for (; i >= 0; i--) {
          const it = items[i]
          if (it.kind !== 'user') continue
          if (it.ev.voice?.length && !it.heard) items[i] = { ...it, heard: ev }
          break
        }
        if (i < 0 && !heardBefore) heardBefore = ev // its message is on an older page
        break
      }
    }
  }
  return { ...st, items, toolIdx, orphans, hidden, tasks, taskOf, count, lastModel, lastUserAt, next, turnOpen, cut, headNew, heardBefore }
}

function mergeTask(cur: Task | undefined, ev: TaskEvent): Task {
  const { type: _t, at, ...fields } = ev
  const base: Task = cur ?? { id: ev.id, started: at, updated: at }
  const tk: Task = { ...base, ...fields, updated: at, interrupted: false }
  if (ev.state && ev.state !== 'running') tk.ended = at
  else if (ev.state === 'running') delete tk.ended
  return tk
}

function taskOfTool(tasks: Record<string, Task>, taskOf: Record<string, string>, toolUseId: string): Task | undefined {
  const id = taskOf[toolUseId]
  return id != null ? tasks[id] : undefined
}

/** Tasks the thread shows (a live line, the bar above the composer): sub-agents, and commands sent to the
 *  background; a command run in the foreground is already its own tool line. */
export function isShownTask(tk: Task | undefined): tk is Task {
  return !!tk && (tk.kind === 'agent' || (tk.kind === 'shell' && !!tk.background))
}

export type TaskStatus = 'running' | 'completed' | 'failed' | 'stopped' | 'interrupted'
/** What a task shows: one still "running" after its session stopped (or a newer turn started in a new Claude
 *  process) was interrupted. */
export function taskStatus(tk: Task, sessionRunning: boolean): TaskStatus {
  if (tk.state && tk.state !== 'running') return tk.state
  return tk.interrupted || !sessionRunning ? 'interrupted' : 'running'
}

/** Prepend an older page (events strictly before `st.start`): existing items keep their identity. */
function foldBefore(st: LogState, evs: SessionEvent[], start: number, moreBefore: boolean, sid: string): LogState {
  const base = { ...st, start, moreBefore, loadingEarlier: false }
  if (!evs.length) return base
  const older = fold({ ...INITIAL, status: 'ready' }, evs, 0, sid, `b${st.batches}-`, false)
  const orphans = { ...older.orphans }
  // Results already loaded whose tool_use only arrives now.
  // Tasks: the newer events win, field by field; one the older page left running was interrupted when the newer
  // page holds a later turn in a new Claude process (also the turn the older page ends on, whose `init` is the
  // first of the newer page).
  const newerTurn = st.cut || (older.turnOpen && st.headNew === true)
  const tasks: Record<string, Task> = {}
  for (const tk of Object.values(older.tasks)) tasks[tk.id] = newerTurn && tk.state === 'running' ? { ...tk, interrupted: true } : tk
  for (const tk of Object.values(st.tasks)) {
    const old = tasks[tk.id]
    if (!old) tasks[tk.id] = tk
    else {
      const merged: Task = { ...old, ...tk, started: old.started }
      if (tk.state === 'running') delete merged.ended
      tasks[tk.id] = merged
    }
  }
  const taskOf: Record<string, string> = {}
  for (const tk of Object.values(tasks)) if (tk.tool_use_id && !(tk.tool_use_id in taskOf)) taskOf[tk.tool_use_id] = tk.id
  const relink = (it: Item): Item => {
    if (it.kind !== 'tool') return it
    const tk = taskOfTool(tasks, taskOf, it.use.id)
    return tk && tk !== it.task ? { ...it, task: tk } : it
  }
  const head = older.items.map((it) => {
    if (it.kind !== 'tool' || it.result) return relink(it)
    const r = st.orphans[it.use.id]
    return relink(r ? { ...it, result: r } : it)
  })
  for (const [id, r] of Object.entries(st.orphans)) if (!(id in older.toolIdx)) orphans[id] = r
  // A transcript of the newer page whose voice message is on this one (fold's case 'voice_text').
  let heardBefore = st.heardBefore
  for (let i = heardBefore ? head.length - 1 : -1; i >= 0; i--) {
    const u = head[i]
    if (u.kind !== 'user') continue
    if (u.ev.voice?.length && !u.heard) head[i] = { ...u, heard: heardBefore }
    heardBefore = undefined
    break
  }
  let tail = st.items
  // The model row is only shown when the model changes: drop the first one if the older page ends on it.
  const firstInit = tail.findIndex((it) => it.kind === 'init')
  if (firstInit >= 0 && older.lastModel) {
    const it = tail[firstInit]
    if (it.kind === 'init' && it.ev.model === older.lastModel) tail = tail.filter((_, i) => i !== firstInit)
  }
  tail = tail.map((it) => (it.kind === 'tool' && it.task && tasks[it.task.id] !== it.task ? { ...it, task: tasks[it.task.id] } : it))
  // A turn cut in two by the page limit is joined as fold joins it in one page. A card of the newer page that
  // already holds an API error's text (two errors in a row) is not joined: fold keeps the first one apart too.
  const end = head[head.length - 1]
  const first = tail[0]
  if (end && first && !(first.kind === 'result' || first.kind === 'note' ? first.cut?.text : false)) {
    if (end.kind === 'assistant' && end.ev.error && first.kind === 'result' && !first.ev.ok) {
      head[head.length - 1] = { ...first, cut: { text: end.ev.text, api: end.ev.error, ...first.cut } }
      tail = tail.slice(1)
    } else if (first.kind === 'note' && first.ev.failed && end.kind === 'result' && !end.ev.ok) {
      head[head.length - 1] = { ...end, cut: { ...end.cut, detail: first.ev.text } }
      tail = tail.slice(1)
    } else if (first.kind === 'note' && first.ev.failed && end.kind === 'assistant' && end.ev.error) {
      head[head.length - 1] = { ...first, cut: { text: end.ev.text, api: end.ev.error, detail: first.ev.text } }
      tail = tail.slice(1)
    }
  }
  if (tail[0]?.kind === 'changes') {
    // its turn's result is on the older page: the changes go there (fold's case 'changes')
    const ch = tail[0].ev
    for (let i = head.length - 1; i >= 0; i--) {
      const it = head[i]
      if (startsTurn(it)) break
      if (it.kind === 'result') {
        head[i] = { ...it, changes: ch }
        tail = tail.slice(1)
        break
      }
    }
  }
  // The changes of a turn whose message is on the older page (on a result, or a card of their own when the turn
  // has no result, as fold leaves them): that message offers "Revert to before this message".
  let changed: number | undefined
  for (let i = head.length - 1; i >= 0 && !startsTurn(head[i]) && changed == null; i--) {
    const it = head[i]
    if (it.kind === 'result' && it.changes) changed = it.changes.n
    else if (it.kind === 'changes') changed = it.ev.n
  }
  for (const it of tail) {
    if (changed != null || startsTurn(it)) break
    if (it.kind === 'result' && it.changes) changed = it.changes.n
    else if (it.kind === 'changes') changed = it.ev.n
  }
  if (changed != null) {
    for (let i = head.length - 1; i >= 0; i--) {
      const u = head[i]
      if (u.kind !== 'user' || u.ev.injected) continue
      if (u.changed !== changed) head[i] = { ...u, changed }
      break
    }
  }
  const items = [...head, ...tail]
  const toolIdx: Record<string, number> = {}
  items.forEach((it, i) => {
    if (it.kind === 'tool') toolIdx[it.use.id] = i
  })
  return {
    ...base,
    items,
    toolIdx,
    orphans,
    hidden: { ...older.hidden, ...st.hidden },           // the newer hide events win
    tasks,
    taskOf,
    cut: older.cut || newerTurn,
    headNew: older.headNew !== undefined ? older.headNew : st.headNew,
    heardBefore: heardBefore ?? older.heardBefore,
    batches: st.batches + 1,
    lastModel: st.lastModel ?? older.lastModel,
    lastUserAt: st.lastUserAt ?? older.lastUserAt,
  }
}

export function loadLog(id: string, force = false): Promise<void> {
  const cur = cache.get(id)
  // a load under way first: a caller waits for its events (a log still loading is not ready yet)
  const running = loading.get(id)
  if (running) return running
  if (!force && cur && cur.status !== 'error') return Promise.resolve()
  if (!cur || force) put(id, { ...INITIAL })
  const p = ((!force && takeEarlyTail(id)) || fetchTail(id, TAIL_EVENTS))
    .then((page) => {
      const st = fold({ ...INITIAL, status: 'ready' }, page.events, page.next, id)
      put(id, { ...st, status: 'ready', start: page.start, moreBefore: page.more_before })
    })
    .catch((e) => {
      put(id, { ...INITIAL, status: 'error', error: errorMessage(e), deleted: (e as { status?: number })?.status === 404 })
    })
    .finally(() => loading.delete(id))
  loading.set(id, p)
  return p
}

/** Load the previous page of events (before the first loaded line) and prepend it. */
export function loadEarlier(id: string): Promise<void> {
  const cur = get(id)
  if (cur.status !== 'ready' || !cur.moreBefore || cur.loadingEarlier) return Promise.resolve()
  put(id, { ...cur, loadingEarlier: true })
  return fetchBefore(id, cur.start, EARLIER_EVENTS)
    .then((page) => {
      const now = get(id)
      if (now.status !== 'ready' || now.start !== cur.start) return // reloaded meanwhile
      if (page.reset) return void loadLog(id, true)
      put(id, foldBefore(now, page.events, page.start, page.more_before, id))
    })
    .catch(() => {
      const now = get(id)
      if (now.loadingEarlier) put(id, { ...now, loadingEarlier: false })
    })
}

export function forgetLog(id: string) {
  cache.delete(id)
}

/** Subscribe to a session log; loads it and keeps it live while `live` is true. Re-renders on every new event:
 *  a view that only needs the stream open uses useSessionStream (+ useLogSelect for a field). */
export function useSessionLog(id: string | null, live = true): LogState {
  const st = React.useSyncExternalStore(
    React.useCallback((fn) => (id ? subscribe(id, fn) : () => {}), [id]),
    () => (id ? get(id) : INITIAL),
  )
  useSessionStream(live ? id : null)
  React.useEffect(() => {
    if (id) void loadLog(id)
  }, [id])
  return st
}

/** One value derived from a session log (a primitive): re-renders only when it changes. */
export function useLogSelect<T>(id: string | null, select: (st: LogState) => T): T {
  return React.useSyncExternalStore(
    React.useCallback((fn) => (id ? subscribe(id, fn) : () => {}), [id]),
    () => select(id ? get(id) : INITIAL),
  )
}

let refreshTimer = 0
function refreshSoon(qc: QueryClient) {
  if (refreshTimer) return
  refreshTimer = window.setTimeout(() => {
    refreshTimer = 0
    void refreshFileStamps(qc)
  }, 800)
}

/** Loads a session log and keeps it live (SSE), without re-rendering the caller on each event (`live` false: loaded
 *  only, its stream closed until it is true again). */
export function useSessionStream(id: string | null, live = true) {
  React.useEffect(() => {
    if (id) void loadLog(id)
  }, [id])
  const setSession = useSetSessionCache()
  const qc = useQueryClient()
  const ready = useLogSelect(id, (st) => st.status === 'ready' && !st.deleted)
  const status = useEventSource(
    id && ready && live ? () => `/api/sessions/${encodeURIComponent(id!)}/stream?from=${get(id!).next}` : null,
    {
      events: (data: SessionStreamEvents) => {
        if (!id || !data || typeof data.next !== 'number') return
        const cur = get(id)
        if (data.next <= cur.next) return // already have it (reconnect overlap)
        put(id, fold(cur, data.events || [], data.next, id))
        // A tool result or the end of a turn: files may have been written - previews on screen re-check theirs.
        // The end of a turn also refreshes the folder listings on screen (Files page, folder in the viewer).
        const evs = data.events || []
        if (evs.some((e) => e?.type === 'result')) void qc.invalidateQueries({ queryKey: ['files', 'list'] })
        if (evs.some((e) => e?.type === 'tool_result' || e?.type === 'result')) refreshSoon(qc)
      },
      // The log was rewritten under us (compact-logs) or our offset is stale: reload the tail.
      reset: () => {
        if (id) void loadLog(id, true)
      },
      state: (s: Session | null) => {
        if (!id) return
        if (s === null) {
          put(id, { ...get(id), deleted: true })
          qc.invalidateQueries({ queryKey: qk.sessions.all })
          return
        }
        setSession(s)
      },
    },
    { key: id }, // another session: a new stream (the url is a function, read on each connection)
  )
  // While the stream is open, its `state` frames keep the Session fresh: the global bus does not refetch it.
  React.useEffect(() => {
    if (!id || status !== 'open') return
    const open = liveStreams.sessions
    open.set(id, (open.get(id) || 0) + 1)
    return () => {
      const n = (open.get(id) || 1) - 1
      if (n) open.set(id, n)
      else open.delete(id)
    }
  }, [id, status])
}

/** A brand-new session has an empty log: mark it ready so its column renders without a skeleton. */
export function seedEmptyLog(id: string) {
  if (!cache.has(id)) put(id, { ...INITIAL, status: 'ready' })
}

/** Hide (or show again) a user message at once, before the server's `hide` event comes back. */
export function setHiddenLocal(sid: string, at: number, hidden: boolean) {
  const st = cache.get(sid)
  if (st) put(sid, { ...st, hidden: { ...st.hidden, [String(at)]: hidden } })
}

/** The thread without its hidden messages: a hidden user message takes its whole turn with it (the rows up to the
 *  next message). */
export function withoutHidden(items: Item[], hidden: Record<string, boolean>): Item[] {
  if (!Object.values(hidden).some(Boolean)) return items
  const out: Item[] = []
  let skipping = false
  for (const it of items) {
    if (it.kind === 'user' || it.kind === 'request') skipping = it.kind === 'user' && !!hidden[String(it.ev.at)]
    if (!skipping) out.push(it)
  }
  return out
}

/** Key of the failed turn the thread ends on (nothing was sent since), else null: its card offers to resume. */
export function endingCut(items: Item[]): string | null {
  for (let i = items.length - 1; i >= 0; i--) {
    const it = items[i]
    if ((it.kind === 'result' || it.kind === 'note') && it.cut) return it.key
    if (it.kind !== 'note' && it.kind !== 'changes') return null
  }
  return null
}

/** Keys of the user messages that got no answer (their turn was stopped or failed before Claude wrote anything):
 *  those can be deleted from the thread. While the session runs, nothing after the last finished turn (the running
 *  turn may still answer them, a steered message included). */
export function unanswered(items: Item[], running: boolean): Set<string> {
  const out = new Set<string>()
  let end = items.length
  if (running) {
    end = 0
    for (let i = items.length - 1; i >= 0; i--)
      if (items[i].kind === 'result') {
        end = i + 1
        break
      }
  }
  let cur: string | null = null
  let answered = false
  for (let i = 0; i < end; i++) {
    const it = items[i]
    if (it.kind === 'user' || it.kind === 'request') {
      if (cur && !answered) out.add(cur)
      cur = it.kind === 'user' ? it.key : null
      answered = false
    } else if (it.kind === 'assistant' || it.kind === 'thinking' || it.kind === 'tool') answered = true
  }
  if (cur && !answered) out.add(cur)
  return out
}

/** The keys of a message's turn (the message and the rows up to the next message). */
export function turnKeys(items: Item[], key: string): string[] {
  const i = items.findIndex((it) => it.key === key)
  if (i < 0) return []
  const out = [key]
  for (let j = i + 1; j < items.length && items[j].kind !== 'user' && items[j].kind !== 'request'; j++) out.push(items[j].key)
  return out
}
