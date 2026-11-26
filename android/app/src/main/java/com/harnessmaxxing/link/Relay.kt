package com.harnessmaxxing.link

import okhttp3.WebSocket
import okio.ByteString
import okio.ByteString.Companion.toByteString
import java.net.Inet4Address
import java.net.Inet6Address
import java.net.InetAddress
import java.net.InetSocketAddress
import java.net.Socket
import java.nio.ByteBuffer
import java.util.concurrent.ConcurrentHashMap
import java.util.concurrent.Executors
import java.util.concurrent.LinkedBlockingQueue
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicBoolean

/**
 * The phone as an exit of the Harness Browser (link/PROTOCOL.md, "relay"): the server asks
 * `{"t":"tcp","id","c","ip","port"}`, the phone connects to that address over its own network (Wi-Fi or mobile data)
 * and answers ok; then the bytes go both ways in binary frames: 1 byte op (0 data, 1 end, 2 ack) + uint32 big-endian c
 * + bytes (ack: uint32 big-endian, the bytes of one data frame handed over). Each side keeps at most WINDOW bytes /
 * WINDOW_FRAMES data frames of a connection not acked yet: the slow side slows the other down.
 *
 * Only addresses of the public internet, never port 25: the house's network, the phone itself and the networks it
 * is on cannot be reached, whatever the server asks. Paused: every connection ends.
 */
class Relay(
    private val socket: () -> WebSocket?,
    private val onUse: () -> Unit,
    private val paused: () -> Boolean = { false },
    private val ownNets: () -> List<Pair<ByteArray, Int>> = ::interfaceNets,
) {

    /** One connection, tied to the websocket it was opened on: its bytes never go on a newer one. */
    private class Conn(val c: Long, val sock: Socket, val ws: WebSocket) {
        val out = LinkedBlockingQueue<ByteArray>(QUEUE)
        val done = AtomicBoolean(false)
        val lock = Object()
        var unacked = 0L   // sent to the server, not acked yet (under lock)
        var frames = 0
    }

    private val conns = ConcurrentHashMap<Long, Conn>()
    private val pool = Executors.newCachedThreadPool()

    /** A "tcp" request that came on ws: answered on ws, on a thread of its own (never in the queue of the screen
     *  requests). A newer websocket numbers its requests and connections again: nothing of an old one goes on it. */
    fun open(ws: WebSocket, f: Protocol.Frame) {
        pool.execute {
            if (socket() !== ws) return@execute
            val c = f.num("c")?.toLong() ?: 0L
            val port = f.int("port") ?: 0
            val ip = f.str("ip") ?: ""
            val addr = publicAddress(ip)?.takeIf { a -> ownNets().none { (net, bits) -> inPrefix(a.address, net, bits) } }
            when {
                c <= 0L || port !in 1..65535 -> { ws.send(Protocol.err(f.id, Protocol.Err.BAD_REQUEST, "tcp needs c, ip and port")); return@execute }
                addr == null || port == 25 -> { ws.send(Protocol.err(f.id, Protocol.Err.REFUSED, "not a public internet address")); return@execute }
                conns.size >= MAX -> { ws.send(Protocol.err(f.id, Protocol.Err.BUSY, "too many connections")); return@execute }
            }
            val conn = Conn(c, Socket(), ws)
            // registered before connecting: an end from the server while connecting closes the socket
            if (conns.putIfAbsent(c, conn) != null) {
                ws.send(Protocol.err(f.id, Protocol.Err.BAD_REQUEST, "connection $c already open")); return@execute
            }
            // paused or reconnected meanwhile: closeAll may have run before it was registered
            if (paused() || socket() !== ws) {
                drop(conn, false)
                if (socket() === ws) ws.send(Protocol.err(f.id, Protocol.Err.PAUSED, "The person paused Harness Link on the phone"))
                return@execute
            }
            val sock = conn.sock
            try {
                sock.connect(InetSocketAddress(addr, port), DIAL_MS)
                sock.soTimeout = IDLE_MS
                sock.tcpNoDelay = true
            } catch (e: Exception) {
                drop(conn, false)
                if (socket() === ws) ws.send(Protocol.err(f.id, Protocol.Err.FAILED, "cannot connect: ${e.javaClass.simpleName}"))
                return@execute
            }
            if (paused()) drop(conn, false)
            if (conn.done.get() || socket() !== ws) {
                drop(conn, false)
                if (socket() === ws) ws.send(Protocol.err(f.id, Protocol.Err.FAILED, "ended"))
                return@execute
            }
            onUse()
            ws.send(Protocol.ok(f.id))
            pool.execute { toSite(conn) }
            fromSite(conn)
        }
    }

    private fun fromSite(conn: Conn) {
        val buf = ByteArray(CHUNK)
        try {
            val input = conn.sock.getInputStream()
            while (true) {
                val n = input.read(buf)
                if (n < 0) break
                if (n > 0) {
                    val ws = conn.ws
                    if (socket() !== ws || !waitRoom(conn, n)) break
                    // OkHttp queues without limit until 16 MB, then fails: wait while the way to the server is
                    // slower than the site (a fast download over a slow upload), whatever the connection
                    while (ws.queueSize() > HIGH_WATER && !conn.done.get()) Thread.sleep(10)
                    if (conn.done.get() || !ws.send(frame(OP_DATA, conn.c, buf, n))) break
                }
            }
        } catch (_: Exception) {}
        drop(conn, true)
    }

    private fun toSite(conn: Conn) {
        try {
            val output = conn.sock.getOutputStream()
            while (!conn.done.get()) {
                val b = conn.out.poll(1, TimeUnit.SECONDS) ?: continue
                if (b.isEmpty()) break
                output.write(b)
                output.flush()
                if (socket() !== conn.ws || !conn.ws.send(ack(conn.c, b.size))) break
            }
        } catch (_: Exception) {}
        drop(conn, true)
    }

    /** A binary frame of the server. */
    fun onFrame(bytes: ByteString) {
        if (bytes.size < 5) return
        val b = ByteBuffer.wrap(bytes.toByteArray())
        val op = b.get().toInt()
        val c = b.int.toLong() and 0xFFFFFFFFL
        val conn = conns[c] ?: return
        when (op) {
            OP_DATA -> {
                val data = ByteArray(b.remaining())
                b.get(data)
                if (data.isNotEmpty() && !conn.out.offer(data)) drop(conn, true)   // the site does not keep up
            }
            OP_END -> drop(conn, false)
            OP_ACK -> if (b.remaining() >= 4) {
                val n = b.int.toLong() and 0xFFFFFFFFL
                synchronized(conn.lock) {
                    conn.unacked = maxOf(0L, conn.unacked - n)
                    conn.frames = maxOf(0, conn.frames - 1)
                    conn.lock.notifyAll()
                }
            }
        }
    }

    /** Waits until n more bytes fit in the window; false = dropped, or no ack for ACK_WAIT_MS. */
    private fun waitRoom(conn: Conn, n: Int): Boolean = synchronized(conn.lock) {
        val until = System.currentTimeMillis() + ACK_WAIT_MS
        while (!conn.done.get() && (conn.frames >= WINDOW_FRAMES || (conn.unacked > 0 && conn.unacked + n > WINDOW))) {
            val left = until - System.currentTimeMillis()
            if (left <= 0) return false
            conn.lock.wait(left)
        }
        if (conn.done.get()) return false
        conn.unacked += n
        conn.frames++
        true
    }

    private fun drop(conn: Conn, tell: Boolean) {
        if (!conn.done.compareAndSet(false, true)) return
        conns.remove(conn.c, conn)   // never a newer connection with the same number
        conn.out.clear()
        conn.out.offer(ByteArray(0))
        synchronized(conn.lock) { conn.lock.notifyAll() }
        try { conn.sock.close() } catch (_: Exception) {}
        if (tell && socket() === conn.ws) conn.ws.send(frame(OP_END, conn.c, ByteArray(0), 0))
    }

    /** Every connection ends: the control link went down (tell = false), or the person paused (tell = true). */
    fun closeAll(tell: Boolean = false) {
        conns.values.toList().forEach { drop(it, tell) }
    }

    fun shutdown() {
        closeAll()
        pool.shutdownNow()
    }

    companion object {
        private const val OP_DATA = 0
        private const val OP_END = 1
        private const val OP_ACK = 2
        const val WINDOW = 1L shl 20
        const val WINDOW_FRAMES = 128
        private const val ACK_WAIT_MS = 300_000L   // the server's idle
        private const val CHUNK = 32 * 1024
        private const val HIGH_WATER = 1L shl 20
        private const val QUEUE = 256
        private const val MAX = 128
        private const val DIAL_MS = 10_000
        private const val IDLE_MS = 10 * 60_000

        fun frame(op: Int, c: Long, data: ByteArray, n: Int): ByteString {
            val b = ByteBuffer.allocate(5 + n)
            b.put(op.toByte())
            b.putInt(c.toInt())
            b.put(data, 0, n)
            return b.array().toByteString()
        }

        private val REFUSED_V4 = listOf(
            "0.0.0.0/8", "10.0.0.0/8", "100.64.0.0/10", "127.0.0.0/8", "169.254.0.0/16", "172.16.0.0/12",
            "192.0.0.0/24", "192.0.2.0/24", "192.88.99.0/24", "192.168.0.0/16", "198.18.0.0/15", "198.51.100.0/24",
            "203.0.113.0/24", "224.0.0.0/4", "240.0.0.0/4",
        )
        private val REFUSED_V6 = listOf(
            "::/128", "::1/128", "64:ff9b::/96", "64:ff9b:1::/48", "100::/64", "2001::/32", "2001:db8::/32",
            "2002::/16", "fc00::/7", "fe80::/10", "ff00::/8", "::ffff:0:0/96",
        )

        fun ack(c: Long, n: Int): ByteString {
            val b = ByteBuffer.allocate(9)
            b.put(OP_ACK.toByte())
            b.putInt(c.toInt())
            b.putInt(n)
            return b.array().toByteString()
        }

        /** The addresses of the phone's interfaces with their on-link prefix (Wi-Fi /64, the phone itself). */
        fun interfaceNets(): List<Pair<ByteArray, Int>> = try {
            java.net.NetworkInterface.getNetworkInterfaces()?.toList().orEmpty().flatMap { ni ->
                ni.interfaceAddresses.mapNotNull { ia -> ia.address?.address?.let { it to ia.networkPrefixLength.toInt() } }
            }
        } catch (_: Exception) { emptyList() }

        private fun inPrefix(a: ByteArray, prefix: String): Boolean =
            prefix.split("/").let { inPrefix(a, InetAddress.getByName(it[0]).address, it[1].toInt()) }

        fun inPrefix(a: ByteArray, net: ByteArray, bits: Int): Boolean {
            if (net.size != a.size || bits < 0 || bits > a.size * 8) return false
            for (i in 0 until bits) {
                val mask = 0x80 ushr (i % 8)
                if ((a[i / 8].toInt() and mask) != (net[i / 8].toInt() and mask)) return false
            }
            return true
        }

        /** The address if `ip` is a literal address of the public internet, else null (never a DNS lookup). */
        fun publicAddress(ip: String): InetAddress? {
            if (ip.isEmpty() || ip.contains('%') || !(ip.contains(':') || ip.matches(Regex("^\\d{1,3}(\\.\\d{1,3}){3}$")))) return null
            val a = try { InetAddress.getByName(ip) } catch (_: Exception) { return null }
            var raw = a.address
            // ::ffff:a.b.c.d: judged as the IPv4 address
            if (raw.size == 16 && (0 until 10).all { raw[it].toInt() == 0 } && raw[10].toInt() == -1 && raw[11].toInt() == -1) {
                raw = raw.copyOfRange(12, 16)
            }
            val refused = if (raw.size == 4) REFUSED_V4 else REFUSED_V6
            if (refused.any { inPrefix(raw, it) }) return null
            if (raw.size == 16 && (raw[0].toInt() and 0xE0) != 0x20) return null   // global unicast: 2000::/3
            return InetAddress.getByAddress(raw).let { if (it is Inet4Address || it is Inet6Address) it else null }
        }
    }
}
