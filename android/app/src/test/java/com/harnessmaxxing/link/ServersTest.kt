package com.harnessmaxxing.link

import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

class ServersTest {
    private val a = SavedServer("https://a.example.com", "da", "ta")
    private val b = SavedServer("https://b.example.com", "db", "tb")

    @Test fun roundTrip() {
        val list = listOf(a, b)
        assertEquals(list, Servers.decode(Servers.encode(list)))
    }

    @Test fun badOrEmptyInput() {
        assertTrue(Servers.decode(null).isEmpty())
        assertTrue(Servers.decode("not json").isEmpty())
        assertEquals(listOf(a), Servers.decode("""[{"server":"https://a.example.com","device_id":"da","token":"ta"},{"server":"x"},{"server":"https://a.example.com","token":"other"}]"""))
    }

    @Test fun useMovesFirstAndReplacesTheSameServer() {
        val a2 = a.copy(token = "ta2")
        assertEquals(listOf(b, a), Servers.use(listOf(a, b), b))
        assertEquals(listOf(a2, b), Servers.use(listOf(b, a), a2))
        assertEquals(listOf(b), Servers.remove(listOf(a, b), a.server))
    }
}
