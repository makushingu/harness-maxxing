package com.harnessmaxxing.link

import android.content.Context
import android.os.Build

/** Pairing and settings, in the app's private preferences (never backed up, see the manifest). */
class Config(context: Context) {
    private val prefs = context.getSharedPreferences("link", Context.MODE_PRIVATE)

    val server: String? get() = prefs.getString("server", null)
    val token: String? get() = prefs.getString("token", null)
    val paired: Boolean get() = !server.isNullOrEmpty() && !token.isNullOrEmpty()

    var name: String
        get() = prefs.getString("name", null)?.takeIf { it.isNotBlank() } ?: defaultName()
        set(v) = prefs.edit().putString("name", v.trim().take(64)).apply()

    var paused: Boolean
        get() = prefs.getBoolean("paused", false)
        set(v) = prefs.edit().putBoolean("paused", v).apply()

    /** Functions the person allows on this phone (protocol v3, hello `allow`), remembered; on by default. */
    var screenOn: Boolean
        get() = prefs.getBoolean("fn_screen", true)
        set(v) = prefs.edit().putBoolean("fn_screen", v).apply()

    var browserOn: Boolean
        get() = prefs.getBoolean("fn_browser", true)
        set(v) = prefs.edit().putBoolean("fn_browser", v).apply()

    val allow: List<String> get() = listOfNotNull("screen".takeIf { screenOn }, "browser".takeIf { browserOn })

    /**
     * Every Harness Maxxing this phone is paired with, the one in use first. A phone paired before the list
     * existed has only the server / token keys: it is the list's only entry.
     */
    val servers: List<SavedServer>
        get() {
            val saved = Servers.decode(prefs.getString("servers", null))
            val s = server
            val t = token
            if (s.isNullOrEmpty() || t.isNullOrEmpty()) return saved
            return Servers.use(saved, SavedServer(s, prefs.getString("device_id", null).orEmpty(), t))
        }

    /** A new pairing: added to the list (the other servers stay) and used from now on. */
    fun savePairing(server: String, deviceId: String, token: String) = use(SavedServer(server, deviceId, token))

    /** Connect to this saved server from now on (the service reconnects with ACTION_SWITCH). */
    fun use(s: SavedServer) = write(s, Servers.use(servers, s), resume = true)

    /** [resume]: the person chose a server (a pause ends); a server forgotten on its own keeps the pause. */
    private fun write(s: SavedServer, list: List<SavedServer>, resume: Boolean) {
        val e = prefs.edit().putString("server", s.server).putString("device_id", s.deviceId)
            .putString("token", s.token).putString("servers", Servers.encode(list))
        if (resume) e.putBoolean("paused", false)
        e.commit()
    }

    /**
     * Forget [which], by default the server in use (Forget button, revoked token, `unpair`: the server of that
     * connection, which may no longer be the one in use). The name is kept. When other servers are saved, the
     * next one (or the one in use, when another was forgotten) is used and this returns true.
     */
    fun forget(which: String? = server): Boolean {
        val left = servers.let { l -> which?.let { Servers.remove(l, it) } ?: l }
        if (left.isNotEmpty()) {
            write(left[0], left, resume = false)   // not use(): `servers` still holds the one being forgotten
            return true
        }
        prefs.edit().remove("server").remove("device_id").remove("token").remove("paused").remove("servers")
            .remove("fn_screen").remove("fn_browser").commit()
        return false
    }

    companion object {
        fun defaultName(): String {
            val model = Build.MODEL ?: "Android"
            val maker = Build.MANUFACTURER ?: ""
            return if (maker.isNotEmpty() && !model.lowercase().startsWith(maker.lowercase())) {
                "${maker.replaceFirstChar { it.uppercase() }} $model"
            } else model
        }
    }
}
