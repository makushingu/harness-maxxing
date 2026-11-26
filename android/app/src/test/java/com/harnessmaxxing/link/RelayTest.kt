package com.harnessmaxxing.link

import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Assert.assertFalse
import java.net.InetAddress
import org.junit.Test

class RelayTest {
    @Test
    fun publicAddressesOnly() {
        for (ip in listOf("1.1.1.1", "8.8.8.8", "2606:4700::1111", "::ffff:1.1.1.1")) {
            assertNotNull(ip, Relay.publicAddress(ip))
        }
        for (ip in listOf("10.0.0.1", "172.16.3.4", "192.168.1.1", "127.0.0.1", "169.254.169.254", "100.64.1.1",
            "0.0.0.0", "224.0.0.1", "255.255.255.255", "::1", "fe80::1", "fd12::1", "::ffff:192.168.1.1",
            "64:ff9b::c0a8:101", "2002:c0a8:101::1", "fe80::1%wlan0", "fec0::1", "example.com", "1.2.3", "", "::")) {
            assertNull(ip, Relay.publicAddress(ip))
        }
    }

    @Test
    fun frames() {
        val f = Relay.frame(0, 0xFFFFFFFEL, byteArrayOf(1, 2, 3), 2).toByteArray()
        assertEquals(listOf<Byte>(0, -1, -1, -1, -2, 1, 2), f.toList())
    }

    @Test
    fun ackFrame() {
        assertEquals(listOf<Byte>(2, 0, 0, 0, 7, 0, 0, -128, 0), Relay.ack(7, 32768).toByteArray().toList())
    }

    @Test
    fun ownNetworks() {
        val net = InetAddress.getByName("2a01:e0a:1:2::").address
        assertTrue(Relay.inPrefix(InetAddress.getByName("2a01:e0a:1:2:ffff::9").address, net, 64))
        assertFalse(Relay.inPrefix(InetAddress.getByName("2a01:e0a:1:3::9").address, net, 64))
        assertFalse(Relay.inPrefix(InetAddress.getByName("1.1.1.1").address, net, 64))
        assertFalse(Relay.inPrefix(net, net, 129))
        assertTrue(Relay.interfaceNets().any { (a, bits) -> Relay.inPrefix(InetAddress.getByName("127.0.0.1").address, a, bits) })
    }
}
