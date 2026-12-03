//go:build windows

package main

import (
	"os/exec"
	"strconv"
	"syscall"
)

// killTree kills c and its children when its context ends (taskkill /T), without a console window of its own.
func killTree(c *exec.Cmd) {
	c.SysProcAttr = &syscall.SysProcAttr{HideWindow: true}
	c.Cancel = func() error {
		if c.Process == nil {
			return nil
		}
		k := exec.Command("taskkill", "/T", "/F", "/PID", strconv.Itoa(c.Process.Pid))
		k.SysProcAttr = &syscall.SysProcAttr{HideWindow: true}
		if err := k.Run(); err != nil {
			return c.Process.Kill()
		}
		return nil
	}
	c.WaitDelay = killGrace
}
