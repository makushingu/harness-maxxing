//go:build !windows

package main

import (
	"os/exec"
	"syscall"
)

// killTree makes c run in its own process group, killed whole when its context ends (a command's children too).
func killTree(c *exec.Cmd) {
	c.SysProcAttr = &syscall.SysProcAttr{Setpgid: true}
	c.Cancel = func() error {
		if c.Process == nil {
			return nil
		}
		return syscall.Kill(-c.Process.Pid, syscall.SIGKILL)
	}
	c.WaitDelay = killGrace
}
