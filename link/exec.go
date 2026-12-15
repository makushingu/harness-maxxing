package main

// The Terminal function: commands of Claude (`exec`), answered with their exit code and output. Each runs in the
// person's shell, with the person's rights (never more), stdin closed, at most execMax seconds; turning the function
// off (or Ctrl+C) kills them. The live log shows every command.

import (
	"bytes"
	"context"
	"errors"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"strings"
	"sync"
	"time"
)

const (
	workMax        = 8           // commands, file transfers and renders at once
	execDefault    = 120         // seconds
	execMax        = 3600        // seconds
	outKeepHead    = 64 << 10    // bytes of the beginning of an output kept
	outKeepTail    = 448 << 10   // bytes of its end kept
	maxCmd         = 32 << 10    // bytes of one command
	killGrace      = 3 * time.Second
	shownCmd       = 120 // characters of a command shown in the live log
)

// jobs counts the work running now and lets a function turned off kill its own.
type jobs struct {
	mu      sync.Mutex
	n       int
	cancels map[string]map[int]context.CancelFunc // kind -> running
	next    int
}

func newJobs() *jobs { return &jobs{cancels: map[string]map[int]context.CancelFunc{}} }

func (j *jobs) start() bool {
	j.mu.Lock()
	defer j.mu.Unlock()
	if j.n >= workMax {
		return false
	}
	j.n++
	return true
}

func (j *jobs) done() {
	j.mu.Lock()
	j.n--
	j.mu.Unlock()
}

// track registers a cancel func of kind ("exec", "job"); the returned func forgets it.
func (j *jobs) track(kind string, c context.CancelFunc) func() {
	j.mu.Lock()
	defer j.mu.Unlock()
	j.next++
	id := j.next
	if j.cancels[kind] == nil {
		j.cancels[kind] = map[int]context.CancelFunc{}
	}
	j.cancels[kind][id] = c
	return func() {
		j.mu.Lock()
		delete(j.cancels[kind], id)
		j.mu.Unlock()
	}
}

// cancel kills everything of kind running now.
func (j *jobs) cancel(kind string) {
	j.mu.Lock()
	l := j.cancels[kind]
	j.cancels[kind] = nil
	j.mu.Unlock()
	for _, c := range l {
		c()
	}
}

// stopAll kills the commands and renders still running when Harness Link stops (they run in a process group of
// their own: a Ctrl+C or the end of Link does not reach them), then waits for them to end (a few seconds at most).
func (j *jobs) stopAll() {
	j.cancel("exec")
	j.cancel("job")
	for end := time.Now().Add(killGrace + time.Second); time.Now().Before(end); time.Sleep(50 * time.Millisecond) {
		j.mu.Lock()
		n := j.n
		j.mu.Unlock()
		if n == 0 {
			return
		}
	}
}

// headTail keeps the beginning and the end of a long output.
type headTail struct {
	head, tail []byte
	total      int64
}

func (h *headTail) Write(p []byte) (int, error) {
	n0 := len(p)
	h.total += int64(n0)
	if room := outKeepHead - len(h.head); room > 0 {
		n := min(room, len(p))
		h.head = append(h.head, p[:n]...)
		p = p[n:]
	}
	if len(p) > 0 {
		h.tail = append(h.tail, p...)
		if len(h.tail) > outKeepTail {
			h.tail = append([]byte(nil), h.tail[len(h.tail)-outKeepTail:]...)
		}
	}
	return n0, nil
}

func (h *headTail) String() string {
	cut := h.total - int64(len(h.head)) - int64(len(h.tail))
	if cut <= 0 {
		return string(h.head) + string(h.tail)
	}
	return string(h.head) + fmt.Sprintf("\n[... %d bytes not kept ...]\n", cut) + string(h.tail)
}

func (h *headTail) truncated() bool { return h.total > int64(len(h.head)+len(h.tail)) }

// shellCommand is the person's shell running cmd: their login shell (its PATH: node, brew...) on Linux and macOS,
// PowerShell on Windows.
func shellCommand(ctx context.Context, cmd string) *exec.Cmd {
	if runtime.GOOS == "windows" {
		return exec.CommandContext(ctx, "powershell.exe", "-NoLogo", "-NonInteractive", "-Command", cmd)
	}
	sh := os.Getenv("SHELL")
	if sh == "" || !filepath.IsAbs(sh) {
		sh = "/bin/sh"
	}
	return exec.CommandContext(ctx, sh, "-lc", cmd)
}

// homeDir is where commands and the terminal start, and what relative paths are relative to.
func homeDir() string {
	if h, err := os.UserHomeDir(); err == nil && h != "" {
		return h
	}
	return "."
}

// expandPath resolves "~" and relative paths against the home folder.
func expandPath(p string) string {
	p = strings.TrimSpace(p)
	switch {
	case p == "" || p == "~":
		return homeDir()
	case strings.HasPrefix(p, "~/") || strings.HasPrefix(p, `~\`):
		return filepath.Join(homeDir(), p[2:])
	case !filepath.IsAbs(p):
		return filepath.Join(homeDir(), p)
	}
	return filepath.Clean(p)
}

func (a *agent) runExec(r request) (map[string]any, error) {
	cmd := strings.TrimSpace(r.Cmd)
	if cmd == "" || len(cmd) > maxCmd || strings.ContainsRune(cmd, 0) {
		return nil, badRequest("cmd: a command of at most %d bytes", maxCmd)
	}
	cwd := expandPath(r.Cwd)
	if st, err := os.Stat(cwd); err != nil || !st.IsDir() {
		return nil, &opError{"not_found", "no folder " + cwd}
	}
	secs := r.Timeout
	if secs <= 0 {
		secs = execDefault
	}
	secs = min(secs, execMax)
	ctx, cancel := context.WithTimeout(context.Background(), time.Duration(secs)*time.Second)
	defer cancel()
	forget := a.jobs.track("exec", cancel)
	defer forget()

	a.say(lAction, "Run "+shortText(cmd, shownCmd))
	c := shellCommand(ctx, cmd)
	c.Dir = cwd
	c.Env = append(os.Environ(), "HARNESS_LINK=1", "TERM=dumb", "NO_COLOR=1", "GIT_TERMINAL_PROMPT=0")
	var out, errb headTail
	c.Stdout, c.Stderr = &out, &errb
	killTree(c)
	t0 := time.Now()
	err := c.Run()
	took := time.Since(t0)
	code := 0
	var ee *exec.ExitError
	switch {
	case err == nil:
	case ctx.Err() == context.DeadlineExceeded:
		a.say(lActionFail, fmt.Sprintf("Command stopped after %d s (time limit)", secs))
		return map[string]any{"code": -1, "out": out.String(), "err": errb.String(), "timed_out": true,
			"truncated": out.truncated() || errb.truncated(), "ms": took.Milliseconds()}, nil
	case ctx.Err() == context.Canceled:
		a.say(lActionFail, "Command stopped (Terminal turned off)")
		return nil, &opError{"off", "the Terminal function was turned off on this computer: the command was stopped"}
	case errors.As(err, &ee):
		code = ee.ExitCode()
	default:
		a.say(lActionFail, "Command failed to start: "+shortErr(err))
		return nil, &opError{"failed", "cannot start the shell: " + shortErr(err)}
	}
	a.say(lInfo, fmt.Sprintf("Command done (exit %d, %s)", code, took.Round(100*time.Millisecond)))
	return map[string]any{"code": code, "out": out.String(), "err": errb.String(),
		"truncated": out.truncated() || errb.truncated(), "ms": took.Milliseconds()}, nil
}

// bytesTail is the end of b (for error messages).
func bytesTail(b []byte, n int) string {
	b = bytes.TrimSpace(b)
	if len(b) > n {
		b = b[len(b)-n:]
	}
	return string(b)
}
