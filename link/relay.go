package main

// The relay: this device as an exit of the Harness Browser. The server asks {"t":"tcp","id","c","ip","port"}; the app
// connects to that address (never a name: the server resolved and checked it) and answers ok, then the bytes go both
// ways in binary frames: 1 byte op (0 data, 1 end, 2 ack) + uint32 big-endian c + the bytes (ack: uint32 big-endian,
// the bytes of one data frame handed over). Each side keeps at most relayWindow bytes / relayWindowFrames data frames
// of a connection not acked yet: the slow side slows the other down.
//
// The boundary holds here, whatever the server says: only addresses of the public internet (never the house's
// network, this computer and its on-link networks, a VPN's private range), never port 25 (mail), and only while this
// computer is accepted. Nothing listens; the app only connects out.
//
// The same streams carry two more kinds (protocol v3, {"t":"stream","kind",...}), each only while its function is on
// on this computer (functions.go): `local` = a model server of this computer (127.0.0.1, only a port found by
// models.go), `pty` = an interactive terminal (the Terminal function, pty_*.go), resized by {"t":"pty_size"}.

import (
	"context"
	"encoding/binary"
	"errors"
	"io"
	"net"
	"net/netip"
	"strconv"
	"sync"
	"time"

	"github.com/coder/websocket"
)

const (
	relayOpData       = 0
	relayOpEnd        = 1
	relayOpAck        = 2
	relayWindow       = 1 << 20         // bytes sent to the server and not acked yet, per connection
	relayWindowFrames = 128             // data frames sent and not acked yet
	relayAckWait      = 5 * time.Minute // a full window without an ack for this long: the connection ends (the server's idle)
	relayChunk        = 32 << 10
	relayMax          = 128              // connections at once
	relayQueue        = 256              // frames from the server waiting for a slow site: more = that connection is cut
	relayDial         = 10 * time.Second // connect timeout (the server waits 12 s)
	relayIdle         = 10 * time.Minute // no byte either way for this long: closed
	relayQuietLog     = 5 * time.Minute  // the live log says "Browser exit" again after this long without a connection
	ptyIdle           = 30 * time.Minute // a terminal with no byte either way for this long: closed
)

// endpoint is the local side of a stream: a TCP connection or a terminal.
type endpoint interface {
	io.ReadWriteCloser
}

type resizer interface {
	Resize(cols, rows int) error
}

// refusedNets are not on the public internet, or reach something private through a translation.
var refusedNets = func() []netip.Prefix {
	var l []netip.Prefix
	for _, s := range []string{
		"0.0.0.0/8", "10.0.0.0/8", "100.64.0.0/10", "127.0.0.0/8", "169.254.0.0/16", "172.16.0.0/12",
		"192.0.0.0/24", "192.0.2.0/24", "192.88.99.0/24", "192.168.0.0/16", "198.18.0.0/15", "198.51.100.0/24",
		"203.0.113.0/24", "224.0.0.0/4", "240.0.0.0/4",
		"::/128", "::1/128", "64:ff9b::/96", "64:ff9b:1::/48", "100::/64", "2001::/32", "2001:db8::/32",
		"2002::/16", "fc00::/7", "fe80::/10", "ff00::/8",
	} {
		l = append(l, netip.MustParsePrefix(s))
	}
	return l
}()

// relayCheck is publicAddr minus this computer's own networks (tests let 127.0.0.1 through).
var relayCheck = func(ip string) (netip.Addr, bool) {
	a, ok := publicAddr(ip)
	if !ok || onOwnNetwork(a, ownNets()) {
		return netip.Addr{}, false
	}
	return a, true
}

// ownNets are the addresses of this computer's interfaces with their on-link prefix: with IPv6 the other machines of
// the house have public addresses of the same /64, and a public IPv4 can be on the interface itself.
var ownNets = func() []netip.Prefix {
	addrs, err := net.InterfaceAddrs()
	if err != nil {
		return nil
	}
	var l []netip.Prefix
	for _, x := range addrs {
		n, ok := x.(*net.IPNet)
		if !ok {
			continue
		}
		a, ok := netip.AddrFromSlice(n.IP)
		if !ok {
			continue
		}
		a = a.Unmap()
		ones, _ := n.Mask.Size()
		if a.Is4() && ones > 32 {
			ones -= 96
		}
		if p, err := a.Prefix(ones); err == nil {
			l = append(l, p)
		}
	}
	return l
}

// onOwnNetwork: a is one of nets (an address of this computer or of a network it is on).
func onOwnNetwork(a netip.Addr, nets []netip.Prefix) bool {
	for _, p := range nets {
		if p.Contains(a) {
			return true
		}
	}
	return false
}

// publicAddr is the address if it is on the public internet, else false.
func publicAddr(ip string) (netip.Addr, bool) {
	a, err := netip.ParseAddr(ip)
	if err != nil || a.Zone() != "" {
		return netip.Addr{}, false
	}
	a = a.Unmap()
	for _, p := range refusedNets {
		if p.Contains(a) {
			return netip.Addr{}, false
		}
	}
	if a.Is6() && a.As16()[0]&0xE0 != 0x20 { // IPv6 global unicast is 2000::/3 only
		return netip.Addr{}, false
	}
	return a, a.IsGlobalUnicast()
}

type relayConn struct {
	c    uint32
	kind string          // tcp, local or pty
	ws   *websocket.Conn // the control connection it was opened on: its bytes never go on a newer one
	tcp  endpoint        // the local side (a TCP connection, a terminal)
	in   chan []byte // from the server, to the site
	once sync.Once
	done chan struct{} // closed by drop
	room chan struct{} // an ack came
	last time.Time
	mu   sync.Mutex
	// sent to the server, not acked yet
	unacked int
	frames  int
}

// acked: the server handed one data frame (n bytes) to the browser.
func (rc *relayConn) acked(n int) {
	rc.mu.Lock()
	rc.unacked = max(0, rc.unacked-n)
	rc.frames = max(0, rc.frames-1)
	rc.mu.Unlock()
	select {
	case rc.room <- struct{}{}:
	default:
	}
}

// waitRoom waits until n more bytes fit in the window; false = dropped, or no ack for relayAckWait.
func (rc *relayConn) waitRoom(n int) bool {
	t := time.NewTimer(relayAckWait)
	defer t.Stop()
	for {
		rc.mu.Lock()
		full := rc.frames >= relayWindowFrames || (rc.unacked > 0 && rc.unacked+n > relayWindow)
		if !full {
			rc.unacked += n
			rc.frames++
		}
		rc.mu.Unlock()
		if !full {
			return true
		}
		select {
		case <-rc.room:
		case <-rc.done:
			return false
		case <-t.C:
			return false
		}
	}
}

func (rc *relayConn) touch() {
	rc.mu.Lock()
	rc.last = time.Now()
	rc.mu.Unlock()
}

func (rc *relayConn) idle() time.Duration {
	rc.mu.Lock()
	defer rc.mu.Unlock()
	return time.Since(rc.last)
}

type relay struct {
	a       *agent
	dial    func(ctx context.Context, network, addr string) (net.Conn, error)
	mu      sync.Mutex
	conns   map[uint32]*relayConn
	lastUse map[string]time.Time // kind -> its latest stream (the live log says it again after relayQuietLog)
}

func newRelay(a *agent) *relay {
	d := &net.Dialer{Timeout: relayDial}
	return &relay{a: a, dial: d.DialContext, conns: map[uint32]*relayConn{}, lastUse: map[string]time.Time{}}
}

func relayFrame(op byte, c uint32, data []byte) []byte {
	b := make([]byte, 5+len(data))
	b[0] = op
	binary.BigEndian.PutUint32(b[1:5], c)
	copy(b[5:], data)
	return b
}

// sendBytes writes one binary frame on conn, if it is still the current control connection.
func (r *relay) sendBytes(conn *websocket.Conn, b []byte) error {
	if conn == nil || conn != r.a.current() {
		return errors.New("not connected")
	}
	ctx, cancel := context.WithTimeout(context.Background(), writeWait)
	defer cancel()
	if err := conn.Write(ctx, websocket.MessageBinary, b); err != nil {
		conn.CloseNow()
		return err
	}
	return nil
}

// open answers a "tcp" request that came on ws (in its own goroutine: never in the queue of screen and input requests).
func (r *relay) open(ws *websocket.Conn, req request) {
	reply := func(err error) { // on ws only: ids start again on a new control connection
		if ws == nil || ws != r.a.current() {
			return
		}
		if err != nil {
			r.a.write(ws, errReply(req.ID, err))
		} else {
			r.a.write(ws, map[string]any{"t": "ok", "id": req.ID})
		}
	}
	if req.Kind == "" && req.T == "tcp" {
		req.Kind = "tcp"
	}
	if req.C == 0 {
		reply(badRequest("stream needs c"))
		return
	}
	var connect func() (endpoint, error)
	var said string
	switch req.Kind {
	case "tcp":
		if err := r.a.need("browser"); err != nil {
			reply(err)
			return
		}
		if req.Port <= 0 || req.Port > 65535 {
			reply(badRequest("tcp needs c, ip and port"))
			return
		}
		addr, ok := relayCheck(req.IP)
		if !ok || req.Port == 25 {
			r.a.logf("relay: refused %s:%d (not a public address)", req.IP, req.Port)
			reply(&opError{"refused", "not a public internet address"})
			return
		}
		said = "Browser exit: Harness Browser pages go out through this device's internet connection"
		connect = func() (endpoint, error) {
			ctx, cancel := context.WithTimeout(context.Background(), relayDial)
			defer cancel()
			return r.dial(ctx, "tcp", net.JoinHostPort(addr.String(), strconv.Itoa(req.Port)))
		}
	case "local":
		if err := r.a.need("models"); err != nil {
			reply(err)
			return
		}
		srv, ok := r.a.models.allowed(req.Port)
		if !ok {
			reply(&opError{"refused", "no model server of this computer on that port"})
			return
		}
		said = "Models: Harness uses " + srv.Name + " on this computer"
		connect = func() (endpoint, error) {
			ctx, cancel := context.WithTimeout(context.Background(), relayDial)
			defer cancel()
			return r.dial(ctx, "tcp", net.JoinHostPort(r.a.models.host, strconv.Itoa(srv.Port)))
		}
	case "pty":
		if err := r.a.need("terminal"); err != nil {
			reply(err)
			return
		}
		connect = func() (endpoint, error) {
			r.a.say(lClaude, "Terminal opened from Harness Maxxing")
			return startPty(clampSize(req.Cols, 100), clampSize(req.Rows, 30))
		}
	default:
		reply(&opError{"unsupported", "unknown stream kind " + strconv.Quote(req.Kind)})
		return
	}
	r.mu.Lock()
	if ws == nil || ws != r.a.current() { // the control connection it came on is gone: nobody waits for it
		r.mu.Unlock()
		return
	}
	if len(r.conns) >= relayMax {
		r.mu.Unlock()
		reply(&opError{"busy", "too many connections"})
		return
	}
	if _, dup := r.conns[req.C]; dup {
		r.mu.Unlock()
		reply(badRequest("connection %d already open", req.C))
		return
	}
	rc := &relayConn{c: req.C, kind: req.Kind, ws: ws, in: make(chan []byte, relayQueue), done: make(chan struct{}),
		room: make(chan struct{}, 1), last: time.Now()}
	r.conns[req.C] = rc // before dialing: an end from the server while connecting is seen
	first := time.Since(r.lastUse[req.Kind]) > relayQuietLog
	r.lastUse[req.Kind] = time.Now()
	r.mu.Unlock()
	if first && said != "" {
		r.a.say(lClaude, said)
	}

	tcp, err := connect()
	if err != nil {
		r.drop(rc, false)
		reply(&opError{"failed", "cannot connect: " + shortErr(err)})
		return
	}
	r.mu.Lock()
	still := r.conns[req.C] == rc
	if still {
		rc.tcp = tcp // under the lock: drop reads it under it
	}
	r.mu.Unlock()
	if !still { // ended by the server meanwhile
		tcp.Close()
		reply(&opError{"failed", "ended"})
		return
	}
	reply(nil)
	go safely(r.a.logf, "relay write", func() { r.toSite(rc) })
	go safely(r.a.logf, "relay read", func() { r.fromSite(rc) })
	if _, ok := tcp.(net.Conn); !ok {
		go safely(r.a.logf, "relay idle", func() { r.idleWatch(rc) })
	}
}

// idleWatch closes a stream without deadlines (a terminal) after ptyIdle with no byte either way.
func (r *relay) idleWatch(rc *relayConn) {
	t := time.NewTicker(time.Minute)
	defer t.Stop()
	for {
		select {
		case <-rc.done:
			return
		case <-t.C:
			if rc.idle() >= ptyIdle {
				r.a.say(lInfo, "Terminal closed (30 min without activity)")
				r.drop(rc, true)
				return
			}
		}
	}
}

// resize changes the size of a terminal stream.
func (r *relay) resize(c uint32, cols, rows int) {
	r.mu.Lock()
	rc := r.conns[c]
	var end endpoint
	if rc != nil {
		end = rc.tcp
	}
	r.mu.Unlock()
	if rz, ok := end.(resizer); ok {
		_ = rz.Resize(clampSize(cols, 100), clampSize(rows, 30))
	}
}

// closeKind ends every stream of a kind (its function was turned off on this computer).
func (r *relay) closeKind(kind string, tell bool) {
	r.mu.Lock()
	var l []*relayConn
	for _, rc := range r.conns {
		if rc.kind == kind {
			l = append(l, rc)
		}
	}
	r.mu.Unlock()
	for _, rc := range l {
		r.drop(rc, tell)
	}
}

// clampSize keeps a terminal size sane (1..1000), def when unset.
func clampSize(v, def int) int {
	if v <= 0 {
		return def
	}
	return min(v, 1000)
}

// fromSite carries the site's bytes to the server.
func (r *relay) fromSite(rc *relayConn) {
	buf := make([]byte, relayChunk)
	nc, isNet := rc.tcp.(net.Conn)
	for {
		if isNet {
			nc.SetReadDeadline(time.Now().Add(relayIdle))
		}
		n, err := rc.tcp.Read(buf)
		if n > 0 {
			rc.touch()
			if !rc.waitRoom(n) { // no ack for relayAckWait (or dropped meanwhile): the server is told
				r.drop(rc, true)
				return
			}
			if r.sendBytes(rc.ws, relayFrame(relayOpData, rc.c, buf[:n])) != nil {
				r.drop(rc, false)
				return
			}
		}
		if err != nil {
			var ne net.Error
			if errors.As(err, &ne) && ne.Timeout() && rc.idle() < relayIdle {
				continue // the other way was busy
			}
			r.drop(rc, true)
			return
		}
	}
}

// toSite writes the server's bytes to the site, in order.
func (r *relay) toSite(rc *relayConn) {
	nc, isNet := rc.tcp.(net.Conn)
	for b := range rc.in {
		if isNet {
			nc.SetWriteDeadline(time.Now().Add(relayIdle))
		}
		if _, err := rc.tcp.Write(b); err != nil {
			r.drop(rc, true)
			return
		}
		rc.touch()
		var n [4]byte
		binary.BigEndian.PutUint32(n[:], uint32(len(b)))
		if r.sendBytes(rc.ws, relayFrame(relayOpAck, rc.c, n[:])) != nil {
			r.drop(rc, false)
			return
		}
	}
}

// onFrame is a binary frame of the server.
func (r *relay) onFrame(b []byte) {
	if len(b) < 5 {
		return
	}
	op, c := b[0], binary.BigEndian.Uint32(b[1:5])
	r.mu.Lock()
	rc := r.conns[c]
	full := false
	if rc != nil && op == relayOpData && len(b) > 5 {
		select { // under the lock: drop closes rc.in under it too, after removing rc
		case rc.in <- append([]byte(nil), b[5:]...):
		default: // the site does not keep up
			full = true
		}
	}
	r.mu.Unlock()
	if rc == nil {
		return
	}
	switch {
	case full:
		r.drop(rc, true)
	case op == relayOpEnd:
		r.drop(rc, false)
	case op == relayOpAck && len(b) >= 9:
		rc.acked(int(binary.BigEndian.Uint32(b[5:9])))
	}
}

// drop ends one connection; tell = say "end" to the server.
func (r *relay) drop(rc *relayConn, tell bool) {
	rc.once.Do(func() {
		r.mu.Lock()
		if r.conns[rc.c] == rc {
			delete(r.conns, rc.c)
		}
		close(rc.in)
		close(rc.done)
		tcp := rc.tcp
		r.mu.Unlock()
		if tcp != nil {
			tcp.Close()
			if rc.kind == "pty" {
				r.a.say(lInfo, "Terminal closed")
			}
		}
		if tell {
			_ = r.sendBytes(rc.ws, relayFrame(relayOpEnd, rc.c, nil))
		}
	})
}

// closeAll ends every connection (the control link went down: tell = false; no longer accepted: tell = true).
func (r *relay) closeAll(tell bool) {
	r.mu.Lock()
	l := make([]*relayConn, 0, len(r.conns))
	for _, rc := range r.conns {
		l = append(l, rc)
	}
	r.mu.Unlock()
	for _, rc := range l {
		r.drop(rc, tell)
	}
}
