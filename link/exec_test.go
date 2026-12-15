//go:build !windows

package main

import (
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"syscall"
	"testing"
	"time"
)

// A command still running when Harness Link stops is killed with it (it runs in a process group of its own).
func TestCommandsEndWithLink(t *testing.T) {
	a := newAgent(&Config{Server: "https://a.example.com"}, newFakeBackend(), testLog)
	pidf := filepath.Join(t.TempDir(), "pid")
	a.jobs.start()
	go func() {
		defer a.jobs.done()
		a.runExec(request{Cmd: "echo $$ > " + pidf + "; exec sleep 30", Timeout: 60})
	}()
	var pid int
	for end := time.Now().Add(10 * time.Second); pid == 0 && time.Now().Before(end); time.Sleep(20 * time.Millisecond) {
		b, _ := os.ReadFile(pidf)
		pid, _ = strconv.Atoi(strings.TrimSpace(string(b)))
	}
	if pid == 0 {
		t.Fatal("the command did not start")
	}
	a.jobs.stopAll()
	if err := syscall.Kill(pid, 0); err == nil {
		syscall.Kill(pid, syscall.SIGKILL)
		t.Fatal("the command survived Harness Link")
	}
}
