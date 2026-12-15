package com.harnessmaxxing.link

import android.app.Notification
import android.app.PendingIntent
import android.app.Service
import android.content.Context
import android.content.Intent
import android.content.pm.ServiceInfo
import android.net.ConnectivityManager
import android.net.Network
import android.os.Build
import android.os.Handler
import android.os.HandlerThread
import android.os.IBinder
import android.os.SystemClock
import android.util.Log
import androidx.core.app.NotificationCompat
import androidx.core.app.NotificationManagerCompat
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.Response
import okhttp3.WebSocket
import okhttp3.WebSocketListener
import okio.ByteString
import org.json.JSONArray
import org.json.JSONObject
import java.util.concurrent.Executors
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicInteger

/**
 * Foreground service (type specialUse) that keeps the websocket to the Harness server open,
 * with the permanent notification and its Pause / Resume action. Commands run one at a time on
 * a worker thread and go to [LinkAccessibilityService].
 */
class LinkService : Service() {

    private lateinit var config: Config
    private val client: OkHttpClient = OkHttpClient.Builder()
        .pingInterval(30, TimeUnit.SECONDS)
        .connectTimeout(15, TimeUnit.SECONDS)
        .readTimeout(0, TimeUnit.MILLISECONDS)
        // A redirect would send the device token to another host.
        .followRedirects(false).followSslRedirects(false)
        // OkHttp always offers permessage-deflate and inflates a message without any size limit.
        // Not offering it keeps the server's frames uncompressed (no compression bomb); onMessage
        // still closes the socket on a message over Protocol.MAX_FRAME_CHARS.
        .addInterceptor { chain ->
            val req = chain.request()
            chain.proceed(
                if (req.header("Sec-WebSocket-Extensions") == null) req
                else req.newBuilder().removeHeader("Sec-WebSocket-Extensions").build()
            )
        }
        .build()
    private val worker = Executors.newSingleThreadExecutor()
    private lateinit var loopThread: HandlerThread
    private lateinit var loop: Handler   // connection state machine: all changes happen here
    private val backoff = Backoff()

    @Volatile private var ws: WebSocket? = null
    @Volatile private var generation = 0
    /** `(generation, may act)` from the last `access` frame of that connection; null = not told yet. */
    @Volatile private var access: Pair<Int, Boolean>? = null
    private var stopped = false
    private var connectedAt = 0L
    private var lastHello: String? = null
    private val waiting = AtomicInteger(0)
    /** The phone as an exit of the Harness Browser (Relay.kt): its own threads, outside the queue of commands. */
    private val relay = Relay({ ws }, { Log.i(TAG, "browser exit: a connection goes out through this phone") },
        { ::config.isInitialized && config.paused })
    private val reconnect = Runnable { connect() }
    /** The hello is sent again whenever it changes (rotation, accessibility, name, pause). */
    private val helloCheck = object : Runnable {
        override fun run() {
            sendHelloIfChanged()
            loop.postDelayed(this, 30_000)
        }
    }

    private val netCallback = object : ConnectivityManager.NetworkCallback() {
        override fun onAvailable(network: Network) {
            loop.post {
                if (ws == null && !stopped) {
                    loop.removeCallbacks(reconnect)
                    backoff.reset()
                    connect()
                }
            }
        }
    }

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onCreate() {
        super.onCreate()
        config = Config(this)
        loopThread = HandlerThread("link").also { it.start() }
        loop = Handler(loopThread.looper)
        goForeground()
        LinkState.observe(stateListener)
        try {
            getSystemService(ConnectivityManager::class.java).registerDefaultNetworkCallback(netCallback)
        } catch (_: Exception) {}
    }

    private val stateListener: () -> Unit = { updateNotification() }

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        goForeground()
        val action = intent?.action
        loop.post { handleAction(action) }
        return START_STICKY
    }

    private fun handleAction(action: String?) {
        if (!config.paired) { shutdown(null); return }
        stopped = false
        when (action) {
            ACTION_FUNCTIONS -> {                           // a switch of the app changed: the server is told now
                if (!config.browserOn) relay.closeAll(tell = true)
                sendHelloIfChanged()
            }
            ACTION_PAUSE -> setPaused(true)
            ACTION_RESUME -> setPaused(false)
            ACTION_FORGET -> { config.forget(); shutdown(null); return }
            ACTION_SWITCH -> {                              // another saved server was picked in the app
                closeSocket()
                loop.removeCallbacks(helloCheck)
                connectedAt = 0
                backoff.reset()
                connectSoon(0)
                return
            }
            ACTION_RECONNECT, ACTION_ACCESSIBILITY_CHANGED -> {
                if (ws != null && LinkState.conn == LinkState.Conn.CONNECTED) sendHelloIfChanged()
                else { backoff.reset(); connectSoon(0) }
                return
            }
        }
        if (ws == null && !loop.hasCallbacks(reconnect)) connect()
    }

    // ---- connection ----------------------------------------------------------------------

    private fun connect() {
        if (stopped) return
        val server = config.server
        val token = config.token
        if (server == null || token == null) { shutdown(null); return }
        val gen = ++generation
        ws?.cancel()                                        // a connection still being made is dropped, never left open
        LinkState.set(LinkState.Conn.CONNECTING)
        val req = Request.Builder().url(PairLink.wsUrl(server))
            .header("Authorization", "Bearer $token")
            .header("User-Agent", "HarnessLink-Android/${BuildConfig.VERSION_NAME}")
            .build()
        ws = client.newWebSocket(req, object : WebSocketListener() {
            override fun onOpen(webSocket: WebSocket, response: Response) = loop.post {
                if (gen != generation) { webSocket.close(1000, null); return@post }   // replaced meanwhile
                connectedAt = SystemClock.elapsedRealtime()
                LinkState.set(LinkState.Conn.CONNECTED)
                lastHello = hello()
                webSocket.send(lastHello!!)
                if (config.paused) webSocket.send(Protocol.paused(true))
                loop.removeCallbacks(helloCheck)
                loop.postDelayed(helloCheck, 30_000)
            }.let {}

            override fun onMessage(webSocket: WebSocket, text: String) {
                if (gen != generation) return
                if (text.length > Protocol.MAX_FRAME_CHARS) {
                    Log.w(TAG, "message of ${text.length} chars from the server: closing the socket")
                    webSocket.close(1009, "message too big")
                    return
                }
                val f = Protocol.parse(text) ?: return
                if (f.t == "tcp" && f.id != null) {
                    if (config.paused) webSocket.send(Protocol.err(f.id, Protocol.Err.PAUSED, "The person paused Harness Link on the phone"))
                    else if (!config.browserOn) webSocket.send(Protocol.err(f.id, Protocol.Err.OFF, "Browser exit is turned off on the phone"))
                    else relay.open(webSocket, f)
                    return
                }
                // Frames without a reply are handled here, so a full queue never drops them.
                when (f.t) {
                    "access" -> {
                        access = gen to (f.bool("ok") && f.str("mode") == "control")
                        return
                    }
                    "state" -> {
                        LinkState.setBusy(if (f.bool("busy")) f.str("by") ?: "claude" else null)
                        return
                    }
                    "unpair" -> {
                        loop.post { if (gen == generation) revoked(server) }
                        return
                    }
                }
                // Run one at a time, in order; at most 16 waiting, whatever the frame.
                if (waiting.get() >= MAX_WAITING) {
                    if (f.id != null) webSocket.send(Protocol.err(f.id, Protocol.Err.BUSY, "Too many requests waiting"))
                    return
                }
                val queuedAt = SystemClock.elapsedRealtime()
                waiting.incrementAndGet()
                worker.execute {
                    try { handle(webSocket, gen, queuedAt, f) } finally { waiting.decrementAndGet() }
                }
            }

            override fun onMessage(webSocket: WebSocket, bytes: ByteString) {
                // Binary frames carry the browser exit's data (Relay.kt); a huge one closes the socket.
                if (gen != generation) return
                if (bytes.size > Protocol.MAX_FRAME_CHARS) webSocket.close(1009, "message too big")
                else relay.onFrame(bytes)
            }

            fun closed(webSocket: WebSocket, code: Int) {
                loop.post { if (gen == generation && ws === webSocket) onDown(code == 4401 || code == 4403, "closed $code", server) }
            }

            override fun onClosing(webSocket: WebSocket, code: Int, reason: String) {
                webSocket.close(1000, null)
                closed(webSocket, code)
            }

            override fun onClosed(webSocket: WebSocket, code: Int, reason: String) = closed(webSocket, code)

            override fun onFailure(webSocket: WebSocket, t: Throwable, response: Response?) {
                val code = response?.code
                response?.close()
                loop.post {
                    if (gen != generation || ws !== webSocket) return@post
                    onDown(code == 401 || code == 403, if (code != null) "HTTP $code" else t.javaClass.simpleName, server)
                }
            }
        })
    }

    private fun onDown(revoked: Boolean, why: String, server: String) {
        generation++ // requests still queued from this connection are skipped (see handle)
        ws = null
        relay.closeAll()
        loop.removeCallbacks(helloCheck)
        // The backoff starts over only after a connection that lasted 30 s.
        if (connectedAt > 0 && SystemClock.elapsedRealtime() - connectedAt >= 30_000) backoff.reset()
        connectedAt = 0
        if (revoked) {
            Log.i(TAG, "token refused by the server ($why): forgetting the pairing")
            revoked(server)
            return
        }
        if (stopped) return
        LinkState.set(LinkState.Conn.OFFLINE, why)
        connectSoon(backoff.next())
    }

    /**
     * [server] (the one of the connection told) removed the phone: forget it, never the server picked since;
     * another saved server, if any, takes its place at once.
     */
    private fun revoked(server: String) {
        if (!config.forget(server)) { shutdown("revoked"); return }
        closeSocket()
        loop.removeCallbacks(helloCheck)
        connectedAt = 0
        backoff.reset()
        connectSoon(0)
    }

    private fun connectSoon(ms: Long) {
        loop.removeCallbacks(reconnect)
        loop.postDelayed(reconnect, ms)
    }

    private fun closeSocket() {
        generation++
        ws?.close(1000, null)
        ws = null
        relay.closeAll()
    }

    private fun sendHelloIfChanged() {
        val socket = ws ?: return
        if (LinkState.conn != LinkState.Conn.CONNECTED) return
        val h = hello()
        if (h != lastHello) {
            lastHello = h
            socket.send(h)
        }
    }

    private fun hello(): String {
        val size = Screen.realSize(this)
        val a11y = LinkAccessibilityService.enabled
        val note = when {
            !a11y -> "Accessibility is off: the phone cannot be seen or used until the person turns on the Harness Link accessibility service"
            config.paused -> "Paused on the phone"
            else -> ""
        }
        val caps = if (a11y) Protocol.CAPS else Protocol.CAPS_NO_A11Y
        return Protocol.hello(
            name = config.name,
            arch = Build.SUPPORTED_ABIS.firstOrNull() ?: "unknown",
            appVersion = BuildConfig.VERSION_NAME,
            model = Config.defaultName(),
            sdk = Build.VERSION.SDK_INT, caps = caps,
            screenW = size.w, screenH = size.h, scale = Screen.density(this),
            note = note, paused = config.paused, allow = config.allow,
        )
    }

    // ---- commands ------------------------------------------------------------------------

    private fun handle(socket: WebSocket, gen: Int, queuedAt: Long, f: Protocol.Frame) {
        // Queued on a connection that dropped: the server gave up on it (and may retry on the new
        // one), so running it now could click twice.
        if (gen != generation) return
        val limit = if (f.t in SHORT_WAIT) STALE_ACT_MS else STALE_MS
        if (SystemClock.elapsedRealtime() - queuedAt > limit) {
            if (f.id != null) socket.send(Protocol.err(f.id, Protocol.Err.BUSY, "The request waited over ${limit / 1000} s in the queue: not run"))
            return
        }
        val reply: String? = try {
            run(f, gen)
        } catch (e: CmdError) {
            Protocol.err(f.id, e.code, e.message ?: e.code)
        } catch (e: Exception) {
            // Never the text of a type / set_text request in the log: only the exception class.
            if (f.t == "set_text" || f.t == "input") Log.w(TAG, "command ${f.t} failed: ${e.javaClass.simpleName}")
            else Log.w(TAG, "command ${f.t} failed", e)
            Protocol.err(f.id, Protocol.Err.FAILED, "${e.javaClass.simpleName}: ${e.message ?: ""}".trim())
        }
        if (reply != null && gen == generation) socket.send(reply)
    }

    private fun svc(): LinkAccessibilityService = LinkAccessibilityService.instance
        ?: throw CmdError(Protocol.Err.PERMISSION, "The accessibility service of Harness Link is off: the person must turn it on in the app")

    /** Returns the reply frame, or null for messages without a reply. */
    private fun run(f: Protocol.Frame, gen: Int): String? {
        if (f.t !in COMMANDS) {
            return if (f.id != null) Protocol.err(f.id, Protocol.Err.UNSUPPORTED, "Unknown command: ${f.t}") else null
        }
        if (config.paused) throw CmdError(Protocol.Err.PAUSED, "The person paused Harness Link on the phone")
        if (!config.screenOn) throw CmdError(Protocol.Err.OFF, "The Screen function is turned off on the phone (Harness Link app)")
        // Defence in depth: the server checks the access too. Before any access frame: allowed.
        val a = access
        if (f.t in ACTING && a != null && a.first == gen && !a.second) {
            throw CmdError(Protocol.Err.DENIED, "This phone is \"view only\" in Harness Maxxing: it can be looked at, not used")
        }
        val extra: JSONObject? = when (f.t) {
            "shot" -> svc().shot(f.int("max_w"), f.int("quality"), f.obj("crop"), f.int("sw"), f.int("sh"))
            "input" -> { svc().input(f); null }
            "tree" -> svc().tree(f.int("sw"), f.int("sh"))
            "tap_node" -> { svc().tapNode(f.int("node")); null }
            "set_text" -> {
                svc().setText(f.int("node"), f.str("text") ?: throw CmdError(Protocol.Err.BAD_REQUEST, "missing text"))
                null
            }
            "apps" -> {
                val arr = JSONArray()
                Apps.list(this).forEach { arr.put(JSONObject().put("id", it.id).put("name", it.name)) }
                JSONObject().put("apps", arr)
            }
            "open" -> {
                svc().open(f.str("app") ?: throw CmdError(Protocol.Err.BAD_REQUEST, "missing app"))
                null
            }
            else -> null
        }
        return Protocol.ok(f.id, extra)
    }

    private fun setPaused(on: Boolean) {
        config.paused = on
        if (on) relay.closeAll(tell = true)      // paused: the browser exit stops too, not only new connections
        ws?.send(Protocol.paused(on))
        sendHelloIfChanged()
        LinkState.notifyChanged()
    }

    private fun shutdown(error: String?) {
        stopped = true
        loop.removeCallbacks(reconnect)
        closeSocket()
        LinkState.set(LinkState.Conn.NOT_PAIRED, error)
        stopForeground(STOP_FOREGROUND_REMOVE)
        stopSelf()
    }

    override fun onDestroy() {
        stopped = true
        LinkState.unobserve(stateListener)
        try {
            getSystemService(ConnectivityManager::class.java).unregisterNetworkCallback(netCallback)
        } catch (_: Exception) {}
        loop.post { closeSocket() }
        loopThread.quitSafely()
        worker.shutdownNow()
        relay.shutdown()
        if (LinkState.conn != LinkState.Conn.NOT_PAIRED) LinkState.set(LinkState.Conn.OFFLINE)
        super.onDestroy()
    }

    // ---- notification --------------------------------------------------------------------

    private fun goForeground() {
        val n = buildNotification()
        if (Build.VERSION.SDK_INT >= 34) {
            startForeground(NOTIFICATION_ID, n, ServiceInfo.FOREGROUND_SERVICE_TYPE_SPECIAL_USE)
        } else {
            startForeground(NOTIFICATION_ID, n)
        }
    }

    private fun updateNotification() {
        if (stopped) return
        try {
            NotificationManagerCompat.from(this).notify(NOTIFICATION_ID, buildNotification())
        } catch (_: SecurityException) {
            // Notifications not allowed (Android 13+): the service still runs.
        }
    }

    private fun buildNotification(): Notification {
        val paused = ::config.isInitialized && config.paused
        val text = getString(when {
            paused -> R.string.notif_paused
            LinkState.conn != LinkState.Conn.CONNECTED -> R.string.notif_connecting
            LinkState.busyBy == "claude" -> R.string.notif_claude
            LinkState.busyBy == "human" -> R.string.notif_human
            else -> R.string.notif_connected
        })
        val open = PendingIntent.getActivity(
            this, 0, Intent(this, MainActivity::class.java).addFlags(Intent.FLAG_ACTIVITY_SINGLE_TOP),
            PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT,
        )
        val toggle = PendingIntent.getService(
            this, 1, Intent(this, LinkService::class.java).setAction(if (paused) ACTION_RESUME else ACTION_PAUSE),
            PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT,
        )
        return NotificationCompat.Builder(this, LinkApp.CHANNEL)
            .setSmallIcon(R.drawable.ic_notification)
            .setContentTitle(getString(R.string.app_name))
            .setContentText(text)
            .setOngoing(true)
            .setOnlyAlertOnce(true)
            .setShowWhen(false)
            .setCategory(NotificationCompat.CATEGORY_SERVICE)
            .setForegroundServiceBehavior(NotificationCompat.FOREGROUND_SERVICE_IMMEDIATE)
            .setContentIntent(open)
            .addAction(0, getString(if (paused) R.string.resume else R.string.pause), toggle)
            .build()
    }

    companion object {
        private const val TAG = "HarnessLink"
        private const val NOTIFICATION_ID = 1
        const val ACTION_PAUSE = "com.harnessmaxxing.link.PAUSE"
        const val ACTION_FUNCTIONS = "com.harnessmaxxing.link.FUNCTIONS"
        const val ACTION_RESUME = "com.harnessmaxxing.link.RESUME"
        const val ACTION_FORGET = "com.harnessmaxxing.link.FORGET"
        const val ACTION_RECONNECT = "com.harnessmaxxing.link.RECONNECT"
        const val ACTION_SWITCH = "com.harnessmaxxing.link.SWITCH"
        const val ACTION_ACCESSIBILITY_CHANGED = "com.harnessmaxxing.link.ACCESSIBILITY"
        private const val MAX_WAITING = 16
        private val COMMANDS = setOf("shot", "input", "tree", "tap_node", "set_text", "apps", "open")
        /** Commands that act on the phone: refused while the server says "view only". */
        private val ACTING = setOf("input", "tap_node", "set_text", "open")
        /** A request still waiting after this long is not run (the server timed out: 15-20 s). */
        private const val STALE_MS = 20_000L
        /** These the server gives up on after 15 s (devices/hub.py): never run later (a second tap). */
        private val SHORT_WAIT = setOf("input", "tap_node", "set_text")
        private const val STALE_ACT_MS = 14_000L

        fun start(context: Context, action: String? = null) {
            val i = Intent(context, LinkService::class.java)
            if (action != null) i.action = action
            try {
                context.startForegroundService(i)
            } catch (e: Exception) {
                // Background start refused (Android 12+): the next app launch or accessibility bind retries.
                Log.w(TAG, "cannot start the link service now: ${e.javaClass.simpleName}")
            }
        }
    }
}
