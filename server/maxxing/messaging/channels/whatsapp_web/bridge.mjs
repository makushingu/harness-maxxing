// Harness Maxxing - WhatsApp linked-device bridge (mode "web" of channels/whatsapp.py).
//
// Runs Baileys (an unofficial WhatsApp Web client) and speaks JSON lines with the Python adapter:
//   stdout events : {"type":"qr","qr"} {"type":"ready","me","lid","name"} {"type":"message",...}
//                   {"type":"closed","reason","code"} {"type":"result","id",...} {"type":"log","msg"}
//   stdin commands: {"cmd":"send","id","to","text","quoted"?} {"cmd":"send_file","id","to","path","mime","name",
//                   "caption","voice","quoted"?} {"cmd":"download","id","msg","path"} {"cmd":"typing","id"?,"to"}
// stdout carries ONLY these lines (console.* goes to stderr: libsignal prints to stdout otherwise). The bridge never
// reconnects by itself: it reports "closed" and exits, the adapter restarts it (with a backoff).
// Usage: node bridge.mjs <auth folder>
import fs from 'node:fs'
import path from 'node:path'
import readline from 'node:readline'

for (const k of ['log', 'info', 'debug', 'warn']) console[k] = (...a) => process.stderr.write(a.map(String).join(' ') + '\n')

const out = (obj) => process.stdout.write(JSON.stringify(obj) + '\n')
const authDir = process.argv[2]
if (!authDir) { out({ type: 'closed', reason: 'error', error: 'no auth folder' }); process.exit(2) }

const baileys = await import('@whiskeysockets/baileys')
const pino = (await import('pino')).default
const makeWASocket = baileys.makeWASocket || baileys.default
const { useMultiFileAuthState, DisconnectReason, downloadMediaMessage, fetchLatestBaileysVersion,
  generateMessageIDV2, jidNormalizedUser, Browsers } = baileys

const logger = pino({ level: process.env.MAXXING_WA_LOG || 'silent' }, pino.destination(2))
const DOWNLOAD_MAX = 100 * 1024 * 1024  // a file is downloaded into memory in one piece
const CACHE = 300                      // recent messages kept: quoting and media download need the full object
const cache = new Map()
const ownIds = new Set()               // ids this bridge sent: never reported back as typed by the user
const remember = (m) => {
  if (!m?.key?.id) return
  cache.delete(m.key.id); cache.set(m.key.id, m)
  while (cache.size > CACHE) cache.delete(cache.keys().next().value)
}

const { state, saveCreds } = await useMultiFileAuthState(authDir)
let version
try { ({ version } = await fetchLatestBaileysVersion()) } catch { version = undefined }

const sock = makeWASocket({
  auth: state,
  logger,
  version,
  browser: Browsers ? Browsers.appropriate('Harness Maxxing') : ['Harness Maxxing', 'Chrome', '1.0'],
  markOnlineOnConnect: false,          // the phone keeps getting its notifications
  syncFullHistory: false,
  emitOwnEvents: false,                // our own sends are not echoed back as new messages
  generateHighQualityLinkPreview: false,
  getMessage: async (key) => cache.get(key.id)?.message,
})
sock.ev.on('creds.update', saveCreds)

let closing = false
sock.ev.on('connection.update', (u) => {
  if (u.qr) out({ type: 'qr', qr: u.qr })
  if (u.connection === 'open') {
    out({ type: 'ready', me: sock.user?.id || '', lid: sock.user?.lid || '', name: sock.user?.name || '' })
  }
  if (u.connection === 'close' && !closing) {
    closing = true
    const code = u.lastDisconnect?.error?.output?.statusCode || 0
    const reason = code === DisconnectReason.loggedOut ? 'logged_out'
      : code === DisconnectReason.restartRequired ? 'restart' : 'closed'
    out({ type: 'closed', reason, code, error: String(u.lastDisconnect?.error?.message || '').slice(0, 300) })
    setTimeout(() => process.exit(0), 200)
  }
})

const textOf = (m) => {
  if (!m) return ''
  const inner = m.ephemeralMessage?.message || m.viewOnceMessage?.message || m.viewOnceMessageV2?.message || m
  return inner.conversation || inner.extendedTextMessage?.text || inner.imageMessage?.caption
    || inner.videoMessage?.caption || inner.documentMessage?.caption || inner.documentWithCaptionMessage?.message?.documentMessage?.caption || ''
}
const MEDIA = { imageMessage: 'image', videoMessage: 'video', audioMessage: 'audio', documentMessage: 'document', stickerMessage: 'sticker' }
const mediaOf = (m) => {
  if (!m) return null
  const inner = m.ephemeralMessage?.message || m.viewOnceMessage?.message || m.viewOnceMessageV2?.message
    || m.documentWithCaptionMessage?.message || m
  for (const [k, kind] of Object.entries(MEDIA)) {
    const x = inner[k]
    if (x) return { kind, mime: x.mimetype || '', name: x.fileName || '', size: Number(x.fileLength || 0), voice: kind === 'audio' && !!x.ptt }
  }
  return null
}
const ctxOf = (m) => {
  if (!m) return null
  const inner = m.ephemeralMessage?.message || m
  for (const v of Object.values(inner)) if (v && typeof v === 'object' && v.contextInfo) return v.contextInfo
  return null
}

// not something the user wrote: the phone's messages to its linked devices (history sync, app state keys), edits,
// deletions, reactions, poll votes, group key exchanges. Reported, they each got an "unsupported message" answer.
const SYSTEM = new Set(['protocolMessage', 'reactionMessage', 'encReactionMessage', 'senderKeyDistributionMessage',
  'messageContextInfo', 'pollUpdateMessage', 'keepInChatMessage', 'pinInChatMessage', 'editedMessage'])
const isSystem = (m) => {
  const inner = m.ephemeralMessage?.message || m
  return Object.keys(inner).every((k) => SYSTEM.has(k) || inner[k] == null)
}

sock.ev.on('messages.upsert', ({ messages, type }) => {
  for (const m of messages || []) {
    if (!m?.key?.id || !m.message || isSystem(m.message)) continue
    remember(m)
    const ctx = ctxOf(m.message)
    out({
      type: 'message', upsert: type, id: m.key.id, chat: m.key.remoteJid || '', from_me: !!m.key.fromMe,
      own: ownIds.has(m.key.id), participant: m.key.participant || '', push_name: m.pushName || '',
      ts: Number(m.messageTimestamp || 0), text: textOf(m.message), media: mediaOf(m.message),
      quoted: ctx?.stanzaId || '', quoted_text: textOf(ctx?.quotedMessage),
    })
  }
})

const send = async (to, content, quotedId) => {
  const messageId = generateMessageIDV2(sock.user?.id)
  ownIds.add(messageId)
  if (ownIds.size > 2000) ownIds.delete(ownIds.values().next().value)
  const quoted = quotedId ? cache.get(quotedId) : undefined
  const sent = await sock.sendMessage(jidNormalizedUser(to) || to, content, { messageId, ...(quoted ? { quoted } : {}) })
  remember(sent)
  return sent?.key?.id || messageId
}

const handle = async (c) => {
  switch (c.cmd) {
    case 'send':
      return { msg_id: await send(c.to, { text: String(c.text || '') }, c.quoted) }
    case 'send_file': {
      const mime = c.mime || 'application/octet-stream'
      let content
      if (c.voice) content = { audio: { url: c.path }, ptt: true, mimetype: mime.startsWith('audio/ogg') ? 'audio/ogg; codecs=opus' : mime }
      else if (mime === 'image/jpeg' || mime === 'image/png') content = { image: { url: c.path }, caption: c.caption || undefined }
      else content = { document: { url: c.path }, mimetype: mime, fileName: c.name || path.basename(c.path), caption: c.caption || undefined }
      return { msg_id: await send(c.to, content, c.quoted) }
    }
    case 'download': {
      const m = cache.get(c.msg)
      if (!m) throw new Error('message no longer available')
      if ((mediaOf(m.message)?.size || 0) > DOWNLOAD_MAX) throw new Error('the file is too big')
      const buf = await downloadMediaMessage(m, 'buffer', {}, { logger, reuploadRequest: sock.updateMediaMessage })
      fs.writeFileSync(c.path, buf, { mode: 0o600 })
      return { path: c.path, size: buf.length, mime: mediaOf(m.message)?.mime || '' }
    }
    case 'typing':
      await sock.sendPresenceUpdate('composing', jidNormalizedUser(c.to) || c.to)
      return {}
    default:
      throw new Error(`unknown command ${c.cmd}`)
  }
}

const rl = readline.createInterface({ input: process.stdin })
rl.on('line', async (line) => {
  let c
  try { c = JSON.parse(line) } catch { return }
  try {
    const res = await handle(c)
    if (c.id != null) out({ type: 'result', id: c.id, ok: true, ...res })
  } catch (e) {
    if (c.id != null) out({ type: 'result', id: c.id, ok: false, error: String(e?.message || e).slice(0, 300) })
  }
})
// the adapter closed stdin (stop): a moment for the last credentials write, a cut one unlinks the device
rl.on('close', () => { closing = true; try { sock.end(undefined) } catch {} ; setTimeout(() => process.exit(0), 500) })
