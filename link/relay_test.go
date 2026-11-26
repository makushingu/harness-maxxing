package main

import (
	"bytes"
	"context"
	"encoding/binary"
	"encoding/json"
	"net"
	"net/netip"
	"path/filepath"
	"testing"
	"time"

	"github.com/coder/websocket"
)

func TestPublicAddr(t *testing.T) {
	for _, ip := range []string{"1.1.1.1", "8.8.8.8", "2606:4700::1111", "::ffff:1.1.1.1"} {
		if _, ok := publicAddr(ip); !ok {
			t.Errorf("%s refused", ip)
		}
	}
	for _, ip := range []string{"10.0.0.1", "172.16.3.4", "192.168.1.1", "127.0.0.1", "169.254.169.254", "100.64.1.1",
		"0.0.0.0", "224.0.0.1", "255.255.255.255", "::1", "fe80::1", "fd12::1", "::ffff:192.168.1.1", "64:ff9b::c0a8:101",
		"2002:c0a8:101::1", "fe80::1%eth0", "fec0::1", "::1.1.1.1", "::ffff:0:1.1.1.1", "example.com", ""} {
		if _, ok := publicAddr(ip); ok {
			t.Errorf("%s allowed", ip)
		}
	}
}

func TestOwnNetworksAreRefused(t *testing.T) {
	nets := []netip.Prefix{netip.MustParsePrefix("2a01:e0a:1:2::/64"), netip.MustParsePrefix("198.51.7.7/32")}
	for _, ip := range []string{"2a01:e0a:1:2::1", "2a01:e0a:1:2:ffff::9", "198.51.7.7"} {
		if !onOwnNetwork(netip.MustParseAddr(ip), nets) {
			t.Errorf("%s not seen as own", ip)
		}
	}
	for _, ip := range []string{"2a01:e0a:1:3::1", "198.51.7.8", "1.1.1.1"} {
		if onOwnNetwork(netip.MustParseAddr(ip), nets) {
			t.Errorf("%s seen as own", ip)
		}
	}
	for _, p := range ownNets() { // this machine's loopback is among them, as a prefix
		if p.Contains(netip.MustParseAddr("127.0.0.1")) {
			return
		}
	}
	t.Error("loopback not in ownNets")
}

// readFrame reads the next message: a binary frame (op, c, data) or, for text, op 255.
func readFrame(t *testing.T, c *sconn) (byte, uint32, []byte, map[string]any) {
	t.Helper()
	ctx, cancel := context.WithTimeout(context.Background(), 10*time.Second)
	defer cancel()
	typ, b, err := c.c.Read(ctx)
	if err != nil {
		t.Fatalf("read: %v", err)
	}
	if typ == websocket.MessageBinary {
		return b[0], binary.BigEndian.Uint32(b[1:5]), b[5:], nil
	}
	m := map[string]any{}
	_ = json.Unmarshal(b, &m)
	return 255, 0, nil, m
}

func TestRelayCarriesBytesBothWays(t *testing.T) {
	ln, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	defer ln.Close()
	go func() {
		for {
			cn, err := ln.Accept()
			if err != nil {
				return
			}
			go func() {
				defer cn.Close()
				buf := make([]byte, 65536)
				for {
					n, err := cn.Read(buf)
					if n > 0 {
						cn.Write(bytes.ToUpper(buf[:n]))
					}
					if err != nil {
						return
					}
				}
			}()
		}
	}()
	old := relayCheck
	relayCheck = func(ip string) (netip.Addr, bool) {
		if ip == "127.0.0.1" {
			return netip.MustParseAddr(ip), true
		}
		return publicAddr(ip)
	}
	t.Cleanup(func() { relayCheck = old })

	fs := newFakeServer(t)
	dir := filepath.Join(t.TempDir(), "cfg")
	startAgent(t, dir, &Trailer{Server: fs.URL, Code: "GOOD"}, newFakeBackend())
	s := fs.next(t)
	if h := s.recv(t); h["t"] != "hello" {
		t.Fatalf("hello: %v", h)
	}
	port := ln.Addr().(*net.TCPAddr).Port

	// not accepted yet: refused whatever the address
	if m := s.call(t, map[string]any{"t": "tcp", "c": 3, "ip": "127.0.0.1", "port": port}); m["t"] != "err" || m["code"] != "refused" {
		t.Fatalf("not accepted but not refused: %v", m)
	}
	s.send(t, map[string]any{"t": "access", "ok": true, "mode": "view"})

	// a private address and port 25 are refused by the app itself
	for _, req := range []map[string]any{{"t": "tcp", "c": 1, "ip": "192.168.1.1", "port": 80},
		{"t": "tcp", "c": 2, "ip": "1.1.1.1", "port": 25}} {
		if m := s.call(t, req); m["t"] != "err" || m["code"] != "refused" {
			t.Fatalf("not refused: %v", m)
		}
	}
	if m := s.call(t, map[string]any{"t": "tcp", "c": 7, "ip": "127.0.0.1", "port": port}); m["t"] != "ok" {
		t.Fatalf("open: %v", m)
	}
	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()
	big := bytes.Repeat([]byte("abcdefgh"), 20000) // several chunks
	if err := s.c.Write(ctx, websocket.MessageBinary, relayFrame(relayOpData, 7, big)); err != nil {
		t.Fatal(err)
	}
	var got []byte
	for len(got) < len(big) {
		op, c, data, m := readFrame(t, s)
		if m != nil || op == relayOpAck {
			continue // a hello again, a log line, the acks of what the site got
		}
		if op != relayOpData || c != 7 {
			t.Fatalf("frame op %d c %d", op, c)
		}
		got = append(got, data...)
	}
	if !bytes.Equal(got, bytes.ToUpper(big)) {
		t.Fatal("bytes differ")
	}
	// the server ends it: the site sees the end, the app forgets it
	s.c.Write(ctx, websocket.MessageBinary, relayFrame(relayOpEnd, 7, nil))
	deadline := time.Now().Add(5 * time.Second)
	for {
		if m := s.call(t, map[string]any{"t": "tcp", "c": 7, "ip": "127.0.0.1", "port": port}); m["t"] == "ok" {
			break // the same number can be used again: the old one was dropped
		}
		if time.Now().After(deadline) {
			t.Fatal("connection 7 not dropped")
		}
		time.Sleep(50 * time.Millisecond)
	}
	// a site that closes: the app says end
	closer, _ := net.Listen("tcp", "127.0.0.1:0")
	defer closer.Close()
	go func() {
		if cn, err := closer.Accept(); err == nil {
			cn.Close()
		}
	}()
	if m := s.call(t, map[string]any{"t": "tcp", "c": 9, "ip": "127.0.0.1", "port": closer.Addr().(*net.TCPAddr).Port}); m["t"] != "ok" {
		t.Fatalf("open: %v", m)
	}
	for {
		op, c, _, m := readFrame(t, s)
		if m == nil && op == relayOpEnd && c == 9 {
			break
		}
	}
}

// TestRelayWaitsForAcks: a fast site and a server that does not take the bytes: the app stops at the window instead
// of piling up, and goes on with the acks. No longer accepted: every connection ends.
func TestRelayWaitsForAcks(t *testing.T) {
	ln, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	defer ln.Close()
	go func() {
		if cn, err := ln.Accept(); err == nil {
			defer cn.Close()
			cn.Write(bytes.Repeat([]byte("z"), 4<<20))
			time.Sleep(10 * time.Second)
		}
	}()
	old := relayCheck
	relayCheck = func(ip string) (netip.Addr, bool) { return netip.MustParseAddr(ip), true }
	t.Cleanup(func() { relayCheck = old })

	fs := newFakeServer(t)
	startAgent(t, filepath.Join(t.TempDir(), "cfg"), &Trailer{Server: fs.URL, Code: "GOOD"}, newFakeBackend())
	s := fs.next(t)
	s.recv(t)
	s.send(t, map[string]any{"t": "access", "ok": true, "mode": "control"})
	if m := s.call(t, map[string]any{"t": "tcp", "c": 5, "ip": "127.0.0.1", "port": ln.Addr().(*net.TCPAddr).Port}); m["t"] != "ok" {
		t.Fatalf("open: %v", m)
	}
	frames, got := 0, 0
	msgs := make(chan []byte, 1024) // binary frames, read by one goroutine (a timed-out Read closes the socket)
	go func() {
		for {
			typ, b, err := s.c.Read(context.Background())
			if err != nil {
				close(msgs)
				return
			}
			if typ == websocket.MessageBinary {
				msgs <- b
			}
		}
	}()
	read := func(d time.Duration) bool { // one data frame within d
		tm := time.After(d)
		for {
			select {
			case b, ok := <-msgs:
				if !ok {
					return false
				}
				if b[0] == relayOpData {
					frames++
					got += len(b) - 5
					return true
				}
			case <-tm:
				return false
			}
		}
	}
	for read(time.Second) {
	}
	if got > relayWindow || frames > relayWindowFrames || got == 0 {
		t.Fatalf("%d bytes in %d frames without an ack", got, frames)
	}
	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()
	var n [4]byte
	binary.BigEndian.PutUint32(n[:], uint32(got/frames))
	s.c.Write(ctx, websocket.MessageBinary, relayFrame(relayOpAck, 5, n[:]))
	if !read(5 * time.Second) {
		t.Fatal("no more bytes after an ack")
	}
	s.send(t, map[string]any{"t": "access", "ok": false, "mode": "view"})
	tm := time.After(5 * time.Second)
	for {
		select {
		case b, ok := <-msgs:
			if !ok {
				t.Fatal("closed before the end")
			}
			if b[0] == relayOpEnd && binary.BigEndian.Uint32(b[1:5]) == 5 {
				return
			}
		case <-tm:
			t.Fatal("no end after the access was taken back")
		}
	}
}
