package com.harnessmaxxing.link

import org.json.JSONArray
import org.json.JSONObject

/** One Harness Maxxing this phone is paired with. */
data class SavedServer(val server: String, val deviceId: String, val token: String)

/** The list of every pairing (one per server, the one in use first), kept as JSON in the preferences. */
object Servers {
    fun decode(s: String?): List<SavedServer> {
        if (s.isNullOrEmpty()) return emptyList()
        val arr = runCatching { JSONArray(s) }.getOrNull() ?: return emptyList()
        val out = mutableListOf<SavedServer>()
        for (i in 0 until arr.length()) {
            val o = arr.optJSONObject(i) ?: continue
            val server = o.optString("server")
            val token = o.optString("token")
            if (server.isEmpty() || token.isEmpty() || out.any { it.server == server }) continue
            out += SavedServer(server, o.optString("device_id"), token)
        }
        return out
    }

    fun encode(list: List<SavedServer>): String = JSONArray().apply {
        for (s in list) put(JSONObject().put("server", s.server).put("device_id", s.deviceId).put("token", s.token))
    }.toString()

    /** [s] first (the one in use), the other servers after it; a new pairing of the same server replaces the old. */
    fun use(list: List<SavedServer>, s: SavedServer): List<SavedServer> = listOf(s) + list.filter { it.server != s.server }

    fun remove(list: List<SavedServer>, server: String): List<SavedServer> = list.filter { it.server != server }
}
