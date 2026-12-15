package main

import (
	"context"
	"encoding/base64"
	"encoding/binary"
	"fmt"
	"net"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"runtime"
	"strings"
	"testing"
	"time"

	"github.com/coder/websocket"
)

func TestFunctionsAreRememberedPerServer(t *testing.T) {
	dir := t.TempDir()
	f := newFunctions(dir, "https://a.example.com")
	if fmt.Sprint(f.list()) != "[screen browser models compute terminal]" {
		t.Fatalf("defaults %v", f.list())
	}
	if ch, err := f.set([]string{"models"}, false); err != nil || fmt.Sprint(ch) != "[models]" {
		t.Fatalf("set %v %v", ch, err)
	}
	if st, _ := os.Stat(filepath.Join(dir, functionsName)); runtime.GOOS != "windows" && st.Mode().Perm() != 0o600 {
		t.Fatalf("mode %v", st.Mode())
	}
	g := newFunctions(dir, "https://a.example.com")
	if fmt.Sprint(g.list()) != "[screen browser compute terminal]" {
		t.Fatalf("remembered %v", g.list())
	}
	if h := newFunctions(dir, "https://b.example.com"); fmt.Sprint(h.list()) != "[screen browser models compute terminal]" {
		t.Fatalf("another server keeps the defaults: %v", h.list())
	}
	// several servers: the choices of each one stay its own when the other one is used
	{
		d := t.TempDir()
		a := newFunctions(d, "https://a.example.com")
		a.set([]string{"terminal"}, false)
		b := newFunctions(d, "https://b.example.com")
		b.set([]string{"screen"}, false)
		if l := fmt.Sprint(newFunctions(d, "https://a.example.com").list()); l != "[screen browser models compute]" {
			t.Fatalf("a after b: %v", l)
		}
		if l := fmt.Sprint(newFunctions(d, "https://b.example.com").list()); l != "[browser models compute terminal]" {
			t.Fatalf("b: %v", l)
		}
	}
	// another `harness-link deny` is seen by reload
	time.Sleep(10 * time.Millisecond)
	if code := cliFunctions(dir, "deny", []string{"shell,render"}); code != 0 {
		t.Fatalf("cli %d", code)
	}
	if ch := g.reload(); fmt.Sprint(ch) != "[compute terminal]" || g.allowed("terminal") {
		t.Fatalf("reload %v", ch)
	}
	if _, err := parseFunctions([]string{"nope"}); err == nil {
		t.Fatal("unknown function accepted")
	}
	if ids, _ := parseFunctions([]string{"all"}); len(ids) != len(functionIDs) {
		t.Fatalf("all %v", ids)
	}
}

func TestSafeArgsAndJobPaths(t *testing.T) {
	for _, ok := range []string{"render", "out.mp4", "-c:v", "libx264", "scale=1280:720", "--concurrency=4", "Main"} {
		if err := safeArg(ok); err != nil {
			t.Errorf("%q refused: %v", ok, err)
		}
	}
	for _, bad := range []string{"/etc/passwd", `..\x`, "a/../b", "C:x", "~root", "http://x", "ladspa=file=x",
		"--config=remotion.config.ts", "--browser-executable=x", "movie=../a"} {
		if err := safeArg(bad); err == nil {
			t.Errorf("%q accepted", bad)
		}
	}
	t.Setenv("HARNESS_LINK_WORK_DIR", t.TempDir())
	if _, err := inJob("j1", "bundle/index.html"); err != nil {
		t.Fatal(err)
	}
	for _, bad := range []string{"../x", "/abs", "a/../../x", "C:/x", ""} {
		if _, err := inJob("j1", bad); err == nil {
			t.Errorf("path %q accepted", bad)
		}
	}
	if _, err := inJob("../j", "x"); err == nil {
		t.Error("bad job id accepted")
	}
	for _, bad := range []string{".env", "remotion.config.ts", "a/package.json", "node_modules/x"} {
		if !jobFileRefused(bad) {
			t.Errorf("%q not refused", bad)
		}
	}
}

// callW sends a request and returns its answer, skipping hellos and binary frames meanwhile.
func callW(t *testing.T, s *sconn, req map[string]any) map[string]any {
	t.Helper()
	id := fmt.Sprintf("w%d", time.Now().UnixNano())
	req["id"] = id
	s.send(t, req)
	for {
		_, _, _, m := readFrame(t, s)
		if m != nil && m["id"] == id {
			return m
		}
	}
}

func (c *sconn) sendBin(t *testing.T, b []byte) {
	t.Helper()
	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()
	if err := c.c.Write(ctx, websocket.MessageBinary, b); err != nil {
		t.Fatalf("send: %v", err)
	}
}

// readBin reads frames until a binary one of stream c (text frames are returned too, as a map).
func readBin(t *testing.T, s *sconn) (byte, uint32, []byte, map[string]any) {
	return readFrame(t, s)
}

func TestFunctionsOverTheProtocol(t *testing.T) {
	if runtime.GOOS == "windows" {
		t.Skip("shell commands of the test are POSIX")
	}
	home := t.TempDir()
	t.Setenv("HOME", home)
	t.Setenv("SHELL", "/bin/sh")
	t.Setenv("HARNESS_LINK_WORK_DIR", t.TempDir())
	old := functionsReload
	functionsReload = 100 * time.Millisecond
	t.Cleanup(func() { functionsReload = old })

	// a model server of this computer
	ms := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.Write([]byte(`{"models":[]}`))
	}))
	defer ms.Close()
	_, port, _ := net.SplitHostPort(ms.Listener.Addr().String())
	var p int
	fmt.Sscan(port, &p)
	oldKnown := knownModelServers
	knownModelServers = []modelServer{{"ollama", p, "/api/tags"}}
	t.Cleanup(func() { knownModelServers = oldKnown })

	fs := newFakeServer(t)
	dir := filepath.Join(t.TempDir(), "cfg")
	if err := saveFunctions(dir, fs.URL, map[string]bool{"screen": true, "browser": true}); err != nil {
		t.Fatal(err) // turned off on the device first: the person turns them on one by one below
	}
	startAgent(t, dir, &Trailer{Server: fs.URL, Code: "GOOD"}, newFakeBackend())
	s := fs.next(t)
	if h := s.recv(t); fmt.Sprint(h["allow"]) != "[screen browser]" {
		t.Fatalf("hello %v", h)
	}
	s.send(t, map[string]any{"t": "access", "ok": true, "mode": "control"})

	if r := callW(t, s, map[string]any{"t": "exec", "cmd": "echo hi"}); r["code"] != "off" {
		t.Fatalf("terminal off: %v", r)
	}
	if r := callW(t, s, map[string]any{"t": "stream", "kind": "pty", "c": 7}); r["code"] != "off" {
		t.Fatalf("pty off: %v", r)
	}
	if r := callW(t, s, map[string]any{"t": "file_read", "path": "x"}); r["code"] != "off" {
		t.Fatalf("files off: %v", r)
	}

	// the person turns functions on in another terminal: a new hello says so
	cliFunctions(dir, "allow", []string{"terminal", "models"})
	var h map[string]any
	for deadline := time.Now().Add(5 * time.Second); time.Now().Before(deadline); {
		h = s.recv(t)
		if h["t"] == "hello" && strings.Contains(fmt.Sprint(h["allow"]), "terminal") && h["models"] != nil &&
			strings.Contains(fmt.Sprint(h["models"]), "ollama") {
			break
		}
	}
	if !strings.Contains(fmt.Sprint(h["allow"]), "terminal") {
		t.Fatalf("hello after allow: %v", h)
	}

	r := callW(t, s, map[string]any{"t": "exec", "cmd": "echo hi; echo oops >&2; exit 3"})
	if r["t"] != "ok" || r["code"] != float64(3) || r["out"] != "hi\n" || r["err"] != "oops\n" {
		t.Fatalf("exec: %v", r)
	}
	if r := callW(t, s, map[string]any{"t": "exec", "cmd": "sleep 5", "timeout": 1}); r["timed_out"] != true {
		t.Fatalf("timeout: %v", r)
	}

	data := base64.StdEncoding.EncodeToString([]byte("hello file"))
	if r := callW(t, s, map[string]any{"t": "file_write", "path": "~/sub/a.txt", "data": data, "truncate": true}); r["t"] != "ok" {
		t.Fatalf("write: %v", r)
	}
	if b, _ := os.ReadFile(filepath.Join(home, "sub", "a.txt")); string(b) != "hello file" {
		t.Fatalf("file %q", b)
	}
	if r := callW(t, s, map[string]any{"t": "file_read", "path": "sub/a.txt", "offset": 6, "len": 100}); r["data"] != base64.StdEncoding.EncodeToString([]byte("file")) || r["eof"] != true {
		t.Fatalf("read: %v", r)
	}
	if r := callW(t, s, map[string]any{"t": "file_info", "path": "nope"}); r["exists"] != false {
		t.Fatalf("info: %v", r)
	}
	if r := callW(t, s, map[string]any{"t": "job", "job": "j1", "kind": "ffmpeg", "args": []string{"-i", "x"}}); r["code"] != "off" {
		t.Fatalf("compute off: %v", r)
	}
	if r := callW(t, s, map[string]any{"t": "file_write", "job": "j1", "path": "remotion.config.ts", "data": data}); r["code"] != "bad_request" {
		t.Fatalf("config in a job: %v", r)
	}

	// a model server of this computer, through a local stream; any other port is refused
	if r := callW(t, s, map[string]any{"t": "stream", "kind": "local", "c": 3, "port": p + 1}); r["code"] != "refused" {
		t.Fatalf("other port: %v", r)
	}
	if r := callW(t, s, map[string]any{"t": "stream", "kind": "local", "c": 3, "port": p}); r["t"] != "ok" {
		t.Fatalf("local: %v", r)
	}
	s.sendBin(t, relayFrame(relayOpData, 3, []byte("GET /api/tags HTTP/1.0\r\nHost: 127.0.0.1\r\n\r\n")))
	var got []byte
	for !strings.Contains(string(got), `{"models":[]}`) {
		op, c, b, m := readBin(t, s)
		if m != nil {
			continue
		}
		if c == 3 && op == relayOpData {
			got = append(got, b...)
			var n [4]byte
			binary.BigEndian.PutUint32(n[:], uint32(len(b)))
			s.sendBin(t, relayFrame(relayOpAck, 3, n[:]))
		}
		if op == relayOpEnd {
			break
		}
	}
	if !strings.Contains(string(got), `{"models":[]}`) {
		t.Fatalf("local answer %q", got)
	}

	// an interactive terminal
	if r := callW(t, s, map[string]any{"t": "stream", "kind": "pty", "c": 9, "cols": 80, "rows": 24}); r["t"] != "ok" {
		t.Fatalf("pty: %v", r)
	}
	s.send(t, map[string]any{"t": "pty_size", "c": 9, "cols": 120, "rows": 40})
	s.sendBin(t, relayFrame(relayOpData, 9, []byte("echo mark$((40+2))\n")))
	got = nil
	for deadline := time.Now().Add(10 * time.Second); !strings.Contains(string(got), "mark42") && time.Now().Before(deadline); {
		op, c, b, m := readBin(t, s)
		if m != nil || c != 9 || op != relayOpData {
			continue
		}
		got = append(got, b...)
		var n [4]byte
		binary.BigEndian.PutUint32(n[:], uint32(len(b)))
		s.sendBin(t, relayFrame(relayOpAck, 9, n[:]))
	}
	if !strings.Contains(string(got), "mark42") {
		t.Fatalf("pty output %q", got)
	}

	// turned off by a typed command in the window: the terminal stream ends, commands are refused again
	cliFunctions(dir, "deny", []string{"terminal"})
	ended := false
	for deadline := time.Now().Add(5 * time.Second); !ended && time.Now().Before(deadline); {
		op, c, _, _ := readBin(t, s)
		ended = op == relayOpEnd && c == 9
	}
	if !ended {
		t.Fatal("the terminal did not end when Terminal was turned off")
	}
	if r := callW(t, s, map[string]any{"t": "exec", "cmd": "echo hi"}); r["code"] != "off" {
		t.Fatalf("terminal off again: %v", r)
	}
	cliFunctions(dir, "deny", []string{"screen"})
	time.Sleep(300 * time.Millisecond)
	if r := callW(t, s, map[string]any{"t": "shot"}); r["code"] != "off" {
		t.Fatalf("screen off: %v", r)
	}
}

func TestTypedCommands(t *testing.T) {
	dir := t.TempDir()
	var said []string
	a := newAgent(&Config{Server: "https://a.example.com"}, newFakeBackend(), testLog)
	a.say = func(_ lineKind, m string) { said = append(said, m) }
	a.fn = newFunctions(dir, "https://a.example.com")
	a.fn.set([]string{"models", "compute", "terminal"}, false)
	a.typedCommands(context.Background(), strings.NewReader("allow terminal\nfoo\n\ndeny screen,browser\nfunctions\nallow nope\n"))
	if !a.fn.allowed("terminal") || a.fn.allowed("screen") || a.fn.allowed("browser") {
		t.Fatalf("functions %v", a.fn.list())
	}
	all := strings.Join(said, "\n")
	for _, want := range []string{"Turned on: Terminal", "Turned off: Screen", `Type "allow <function>"`, "ON   terminal",
		`unknown function "nope"`} {
		if !strings.Contains(all, want) {
			t.Errorf("live log lacks %q:\n%s", want, all)
		}
	}
	if g := newFunctions(dir, "https://a.example.com"); fmt.Sprint(g.list()) != "[terminal]" {
		t.Fatalf("not saved: %v", g.list())
	}
}

// allow / deny reach the running app even when another server was picked since it started (`use`).
func TestDenyActsOnTheServerOfTheRunningApp(t *testing.T) {
	dir := t.TempDir()
	a := &Config{Server: "https://a.example.com", DeviceID: "a", Token: "ta"}
	b := &Config{Server: "https://b.example.com", DeviceID: "b", Token: "tb"}
	usePairing(dir, a)
	unlock, err := lockInstance(filepath.Join(dir, lockName)) // the app runs, connected to a
	if err != nil {
		t.Fatal(err)
	}
	defer unlock()
	os.WriteFile(filepath.Join(dir, runningName), []byte(a.Server+"\n"), 0o600)
	usePairing(dir, b) // `harness-link use 2` while it runs
	if cliFunctions(dir, "deny", []string{"terminal"}) != 0 {
		t.Fatal("deny failed")
	}
	if newFunctions(dir, a.Server).allowed("terminal") || !newFunctions(dir, b.Server).allowed("terminal") {
		t.Fatal("deny did not reach the server of the running app")
	}
}

// A copy with a part never touches the file until its last chunk: cut in the middle, the old file stays whole.
func TestFileWriteWithAPartReplacesTheFileOnlyAtTheEnd(t *testing.T) {
	a := bundleAgent(t)
	dest := filepath.Join(t.TempDir(), "notes.txt")
	os.WriteFile(dest, []byte("old content"), 0o755)
	put := func(off int64, data string, done bool) {
		t.Helper()
		_, err := a.serveFile(request{T: "file_write", Path: dest, Offset: off, Truncate: off == 0, Part: "p1", Done: done,
			Data: base64.StdEncoding.EncodeToString([]byte(data))})
		if err != nil {
			t.Fatal(err)
		}
	}
	put(0, "new ", false)
	if b, _ := os.ReadFile(dest); string(b) != "old content" {
		t.Fatalf("file changed before the end of the copy: %q", b)
	}
	put(4, "text", true)
	b, _ := os.ReadFile(dest)
	st, _ := os.Stat(dest)
	if string(b) != "new text" || (runtime.GOOS != "windows" && st.Mode().Perm() != 0o755) {
		t.Fatalf("after the copy: %q %v", b, st.Mode())
	}
	if left, _ := filepath.Glob(filepath.Join(filepath.Dir(dest), ".*.part")); len(left) != 0 {
		t.Fatalf("part left: %v", left)
	}
}
